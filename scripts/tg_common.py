"""Tiny helpers for the channel Telegram source. Public repo: logs stay coded, no titles/bot names."""
import os, re, random, asyncio, unicodedata
NOTES = []
def log(code): print(code, flush=True)
def note(**kw): NOTES.append(kw)
def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()
async def nap(lo=20, hi=60): await asyncio.sleep(random.uniform(lo, hi))
async def flood(fn, tries=3):
    from telethon.errors import FloodWaitError
    for _ in range(tries):
        try: return await fn()
        except FloodWaitError as e:
            log(f"W:{e.seconds}"); await asyncio.sleep(e.seconds + 3)
    raise RuntimeError("flood")


# ---------------- Gemini (shared) ----------------
# Old models (2.0/2.5 flash) return 404 for these keys now; try current models in order, every key, two passes.
GEMINI_MODELS = [m for m in os.environ.get("GEMINI_MODELS", "gemini-3.5-flash,gemini-flash-latest,gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m]

def gemini_json(prompt, temperature=0.4, timeout=100, images=None):
    raise RuntimeError("api off")   # no API in this repo: everything comes from the Drive plan files
    import json as _j, random as _r, re as _re, time as _t, urllib.request as _u
    keys = [os.environ[k] for k in sorted(os.environ) if _re.fullmatch(r"GEMINI_API_KEY(_\d+)?", k) and os.environ[k]]
    _r.shuffle(keys)
    import base64 as _b
    parts = [{"inline_data": {"mime_type": "image/jpeg", "data": _b.b64encode(open(im, "rb").read()).decode()}} for im in (images or [])]
    body = _j.dumps({"contents": [{"parts": parts + [{"text": prompt}]}],
                     "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"}}).encode()
    for attempt in range(2):
        for model_name in GEMINI_MODELS:
            for k in keys:
                try:
                    req = _u.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={k}",
                                     data=body, headers={"Content-Type": "application/json"})
                    with _u.urlopen(req, timeout=timeout) as r: d = _j.loads(r.read())
                    txt = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought"))
                    txt = _re.sub(r"^```(?:json)?\s*|\s*```$", "", txt.strip())
                    return _j.loads(txt)
                except Exception as e:
                    log("G:x"); note(gem_err=f"{model_name}: {str(e)[:120]}")
                    if getattr(e, "code", 0) == 404: break      # model gone for all keys -> next model
        _t.sleep(30)
    raise RuntimeError("gemini failed")
