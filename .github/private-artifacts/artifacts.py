#!/usr/bin/env python3
"""Encrypt workflow artifacts before uploading them from public repositories."""
import os, sys, glob, subprocess, tempfile, tarfile, hmac, hashlib, struct, shutil, zipfile, threading
from pathlib import Path, PurePosixPath

MAGIC = b"PRIVART1"

def run(args, data=None):
    p = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode:
        raise RuntimeError("openssl failed: " + p.stderr.decode(errors="replace")[-1000:])
    return p.stdout

def collect(patterns):
    ws = Path(os.environ.get("GITHUB_WORKSPACE") or os.getcwd()).resolve()
    found = {}
    roots = []
    for raw in patterns:
        raw = raw.strip()
        if not raw:
            continue
        p = raw if os.path.isabs(raw) else str(ws / raw)
        for match in sorted(glob.glob(p, recursive=True)):
            m = Path(match)
            if m.is_file():
                if m.name.startswith("."):
                    continue
                ap = Path(os.path.abspath(m))
                found[str(ap)] = ap
                roots.append(str(ap.parent))
            elif m.is_dir():
                root = Path(os.path.abspath(m))
                roots.append(str(root))
                for base, dirs, files in os.walk(root):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    for f in sorted(files):
                        if f.startswith("."):
                            continue
                        fp = Path(base) / f
                        if fp.is_file():
                            found[str(fp)] = fp
    files = [found[k] for k in sorted(found)]
    if not files:
        return []
    roots = [r for r in roots if any(str(f).startswith(r.rstrip("/") + "/") for f in files)]
    common = os.path.commonpath(roots)
    return [(f, os.path.relpath(f, common).replace(os.sep, "/")) for f in files]

def cipher_env(key):
    env = dict(os.environ)
    env["PRIVATE_ARTIFACT_ONCE"] = key.hex()
    return env

def encrypt(outdir):
    outdir = Path(outdir)
    if outdir.exists():
        shutil.rmtree(outdir)
    outdir.mkdir(parents=True)
    files = collect(os.environ.get("PRIVATE_ARTIFACT_PATHS", "").splitlines())
    if not files:
        print("No artifact files found.")
        return
    pub = Path(__file__).with_name("public-key.txt")
    key = os.urandom(64)
    enc_key, mac_key = key[:32], key[32:]
    wrapped = run(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", str(pub),
                   "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
                   "-pkeyopt", "rsa_mgf1_md:sha256"], key)
    target = outdir / "data.enc"
    mac = hmac.new(mac_key, digestmod=hashlib.sha256)
    proc = subprocess.Popen(
        ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "10000", "-salt",
         "-pass", "env:PRIVATE_ARTIFACT_ONCE"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=cipher_env(enc_key))
    errors = []
    try:
        with open(target, "wb") as out:
            header = MAGIC + struct.pack(">I", len(wrapped)) + wrapped
            out.write(header)
            mac.update(header)

            def pump():
                try:
                    while True:
                        b = proc.stdout.read(1024 * 1024)
                        if not b:
                            break
                        out.write(b)
                        mac.update(b)
                except Exception as e:
                    errors.append(e)

            t = threading.Thread(target=pump)
            t.start()
            try:
                with tarfile.open(fileobj=proc.stdin, mode="w|", dereference=True) as tar:
                    for f, name in files:
                        tar.add(str(f), arcname=name, recursive=False)
            finally:
                proc.stdin.close()
                t.join()
            err = proc.stderr.read()
            rc = proc.wait()
            if rc or errors:
                raise RuntimeError("Encryption failed: " + err.decode(errors="replace")[-1000:])
            out.write(mac.digest())
    except Exception:
        if proc.poll() is None:
            proc.kill()
        if target.exists():
            target.unlink()
        raise
    print(f"Encrypted {len(files)} artifact file(s).")

def private_key(tmp):
    value = os.environ.get("PRIVATE_ARTIFACT_KEY")
    if value:
        p = Path(tmp) / "key.pem"
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(value)
        return str(p)
    for p in [os.environ.get("PRIVATE_ARTIFACT_KEY_FILE", ""),
              "/workspace/.keys/private_artifacts.pem",
              "/cursor/stores/store-fc37e6a7-bed2-4195-98d4-900693b17561/private-artifacts/private_artifacts.pem"]:
        if p and os.path.isfile(p):
            return p
    raise RuntimeError("Decryption key not found.")

def decrypt_file(src, dest):
    src, dest = Path(src), Path(dest)
    with tempfile.TemporaryDirectory() as tmp:
        priv = private_key(tmp)
        size = src.stat().st_size
        with open(src, "rb") as f:
            if f.read(len(MAGIC)) != MAGIC:
                raise RuntimeError(f"Not an encrypted artifact: {src}")
            n = struct.unpack(">I", f.read(4))[0]
            if n > 4096:
                raise RuntimeError("Invalid encrypted artifact.")
            wrapped = f.read(n)
            start = f.tell()
            end = size - 32
            if end < start:
                raise RuntimeError("Truncated encrypted artifact.")
            key = run(["openssl", "pkeyutl", "-decrypt", "-inkey", priv,
                       "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
                       "-pkeyopt", "rsa_mgf1_md:sha256"], wrapped)
            enc_key, mac_key = key[:32], key[32:]
            mac = hmac.new(mac_key, digestmod=hashlib.sha256)
            f.seek(0)
            remaining = end
            while remaining:
                b = f.read(min(1024 * 1024, remaining))
                if not b:
                    raise RuntimeError("Truncated encrypted artifact.")
                mac.update(b)
                remaining -= len(b)
            if not hmac.compare_digest(mac.digest(), f.read(32)):
                raise RuntimeError("Encrypted artifact failed integrity check.")
            f.seek(start)
            plain = Path(tmp) / "plain.tar"
            proc = subprocess.Popen(
                ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "10000",
                 "-pass", "env:PRIVATE_ARTIFACT_ONCE", "-out", str(plain)],
                stdin=subprocess.PIPE, stderr=subprocess.PIPE, env=cipher_env(enc_key))
            try:
                remaining = end - start
                while remaining:
                    b = f.read(min(1024 * 1024, remaining))
                    if not b:
                        raise RuntimeError("Truncated encrypted artifact.")
                    proc.stdin.write(b)
                    remaining -= len(b)
            finally:
                proc.stdin.close()
            err = proc.stderr.read()
            if proc.wait():
                raise RuntimeError("Decryption failed: " + err.decode(errors="replace")[-1000:])
        dest.mkdir(parents=True, exist_ok=True)
        with tarfile.open(plain, "r:") as tar:
            for member in tar:
                rel = PurePosixPath(member.name)
                if not member.isfile() or rel.is_absolute() or ".." in rel.parts:
                    raise RuntimeError("Unsafe path in encrypted artifact.")
                target = dest.joinpath(*rel.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with tarfile_source(tar, member) as inp, open(target, "wb") as out:
                    shutil.copyfileobj(inp, out, 1024 * 1024)

def tarfile_source(tar, member):
    f = tar.extractfile(member)
    if f is None:
        raise RuntimeError("Could not read archived file.")
    return f

def decrypt(src, dest=None):
    src = Path(src)
    with tempfile.TemporaryDirectory() as tmp:
        if src.is_file() and zipfile.is_zipfile(src):
            # GitHub downloads artifacts as ZIP files.
            with zipfile.ZipFile(src) as z:
                names = [n for n in z.namelist() if PurePosixPath(n).name == "data.enc"]
                if not names:
                    raise RuntimeError("ZIP does not contain an encrypted artifact.")
                for i, n in enumerate(names):
                    p = Path(tmp) / str(i) / "data.enc"
                    p.parent.mkdir()
                    with z.open(n) as inp, open(p, "wb") as out:
                        shutil.copyfileobj(inp, out, 1024 * 1024)
                    base = Path(dest) if dest else src.with_suffix("")
                    parent = PurePosixPath(n).parent
                    if parent.is_absolute() or ".." in parent.parts:
                        raise RuntimeError("Unsafe path in ZIP.")
                    decrypt_file(p, base.joinpath(*parent.parts))
            return
        if src.is_file():
            decrypt_file(src, Path(dest) if dest else src.parent / "decrypted")
            return
        encrypted = sorted(src.rglob("data.enc"))
        for p in encrypted:
            with open(p, "rb") as f:
                if f.read(len(MAGIC)) != MAGIC:
                    continue
            if dest:
                target = Path(dest) / p.parent.relative_to(src)
            else:
                target = p.parent
            decrypt_file(p, target)
            if not dest:
                p.unlink()

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "encrypt":
        encrypt(sys.argv[2])
    elif len(sys.argv) in (3, 4) and sys.argv[1] == "decrypt":
        decrypt(*sys.argv[2:])
    else:
        sys.exit("Usage: artifacts.py encrypt OUTPUT_DIR | decrypt INPUT [OUTPUT_DIR]")
