"""Reference shot fingerprints <-> source episode. No API, no reference footage in the output.
fingerprint(): run locally on a reference video -> per shot {dur, tpl: [32x32 gray thumbnails, base64]} stored in the plan file.
locate(): on GitHub, finds each reference shot's exact start time in the downloaded episode with normalized
cross-correlation template matching over positions and zooms (robust to the ref's crop, zoom and colour grade)."""
import subprocess, base64, numpy as np, cv2

T = 32            # template side
SH = 40           # source frames are scaled to this height
QS = (0.35, 0.65) # where inside a ref shot the thumbnails are taken
ZOOMS = (1.0, 1.15, 1.3, 1.5)

def _probe(p):
    w, h = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=width,height", "-of", "csv=p=0", p], text=True).strip().split(",")[:2]
    return int(w), int(h)

def _frames(path, a=None, d=None, fps=4, size=(64, 36)):
    vf = f"fps={fps},scale={size[0]}:{size[1]}:flags=area,format=gray"
    cmd = ["ffmpeg", "-v", "error"] + (["-ss", f"{a:.3f}"] if a is not None else []) + ["-i", path] + \
          (["-t", f"{d:.3f}"] if d else []) + ["-an", "-vf", vf, "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    n = len(raw) // (size[0] * size[1])
    return np.frombuffer(raw[:n * size[0] * size[1]], np.uint8).reshape(n, size[1], size[0])

def fingerprint(ref, cuts):
    """Ref frame -> largest centered square -> inner 80 % (drops watermarks/borders) -> 32x32 gray."""
    W, H = _probe(ref); s = min(W, H)
    shots = []
    for a, b in zip(cuts, cuts[1:]):
        tpl = []
        for q in QS:
            f = _frames(ref, a + (b - a) * q, 0.05, fps=25, size=(W // 4 * 2, H // 4 * 2))
            if not len(f): continue
            f = f[0]; h, w = f.shape; ss = min(h, w); y0, x0 = (h - ss) // 2, (w - ss) // 2; m = ss // 10
            sq = f[y0 + m:y0 + ss - m, x0 + m:x0 + ss - m]
            tpl.append(base64.b64encode(cv2.resize(sq, (T, T), interpolation=cv2.INTER_AREA).tobytes()).decode())
        shots.append({"dur": round(b - a, 3), "tpl": tpl})
    return shots

def locate(src, shots, fps=4, min_score=0.6):
    """-> list of (start_sec or None, score). One decode of the whole episode at fps x (?x40)."""
    W, H = _probe(src); size = (max(SH, int(round(SH * W / H / 2)) * 2), SH)
    fr = _frames(src, fps=fps, size=size)
    # each template is matched at several zooms: ref square covers SH*0.8/zoom source pixels
    tpls = []
    for si, sh in enumerate(shots):
        for qi, b in enumerate(sh.get("tpl") or []):
            t = np.frombuffer(base64.b64decode(b), np.uint8).reshape(T, T)
            for z in ZOOMS:
                k = int(round(SH * 0.8 / z))
                if k >= 8: tpls.append((si, qi, cv2.resize(t, (k, k), interpolation=cv2.INTER_AREA)))
    best = [(-1.0, None)] * len(shots)
    for i, f in enumerate(fr):
        if f.std() < 4: continue          # black/flat frames match everything
        for si, qi, t in tpls:
            if t.shape[0] > f.shape[0] or t.shape[1] > f.shape[1]: continue
            sc = float(cv2.matchTemplate(f, t, cv2.TM_CCOEFF_NORMED).max())
            if sc > best[si][0]:
                best[si] = (sc, max(0.0, i / fps - shots[si]["dur"] * QS[qi]))
    return [(t if sc >= min_score else None, round(sc, 3)) for sc, t in best]

# ---------- song start: where in the song file does the reference's music begin ----------
AR = 8000; HOP = 800                       # 10 frames per second

def _bands(path, a=None, d=None):
    cmd = ["ffmpeg", "-v", "error"] + (["-ss", f"{a:.2f}"] if a is not None else []) + ["-i", path] + \
          (["-t", f"{d:.2f}"] if d else []) + ["-vn", "-ac", "1", "-ar", str(AR), "-f", "s16le", "-"]
    x = np.frombuffer(subprocess.run(cmd, capture_output=True).stdout, np.int16).astype(np.float32)
    n = len(x) // HOP - 1
    if n < 4: return np.zeros((0, 12), np.float32)
    win = np.hanning(HOP * 2)
    fr = np.stack([x[i * HOP:i * HOP + HOP * 2] * win for i in range(n)])
    sp = np.abs(np.fft.rfft(fr, axis=1))
    edges = np.geomspace(60, AR / 2 - 1, 13); f = np.fft.rfftfreq(HOP * 2, 1 / AR)
    B = np.stack([sp[:, (f >= edges[j]) & (f < edges[j + 1])].sum(1) for j in range(12)], 1)
    B = np.log1p(B); B = np.diff(B, axis=0, prepend=B[:1])          # spectral flux per band (loudness-independent)
    return B

def audio_fp(ref):
    B = _bands(ref); q = np.clip(B / (np.abs(B).max() + 1e-6) * 127, -127, 127).astype(np.int8)
    return {"rate": AR // HOP, "n": int(len(q)), "b": base64.b64encode(q.tobytes()).decode()}

def song_offset(song, fp, min_corr=0.35):
    """-> (seconds into the song where the reference music starts, corr) or (None, corr)."""
    R = np.frombuffer(base64.b64decode(fp["b"]), np.int8).astype(np.float32).reshape(fp["n"], 12)
    S = _bands(song)
    if len(S) <= len(R) // 2: return None, 0.0
    R = (R - R.mean(0)) / (R.std(0) + 1e-6); S = (S - S.mean(0)) / (S.std(0) + 1e-6)
    L = min(len(R), len(S)); R = R[:L]
    best = (-1, 0)
    for o in range(0, len(S) - L + 1):
        c = float((S[o:o + L] * R).mean())
        if c > best[0]: best = (c, o)
    return (round(best[1] / fp["rate"], 2) if best[0] >= min_corr else None), round(best[0], 3)
