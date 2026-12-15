"""Optional scripts written by BiBi's Gemini/Grok into a public-read Google Doc (one JSON object per line).
GitHub publishes pending ids in config/script_requests.json; render code calls get(id) first and falls back to the API.
Doc id comes from config/channel.json "script_doc". Coded logs only."""
import json, os, re, urllib.request
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQ = os.path.join(ROOT, "config", "script_requests.json")
_cache = None

def _doc_id():
    try: return json.load(open(os.path.join(ROOT, "config", "channel.json"))).get("script_doc", "")
    except Exception: return ""

def load():
    global _cache
    if _cache is not None: return _cache
    _cache = {}
    did = _doc_id()
    if not did: return _cache
    try:
        txt = urllib.request.urlopen(f"https://docs.google.com/document/d/{did}/export?format=txt", timeout=30).read().decode("utf-8", "ignore")
    except Exception:
        print("D:x", flush=True); return _cache
    txt = txt.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'").replace("\ufeff", "")
    for m in re.finditer(r"\{.*?\}(?=\s*(?:\{|$))", txt, re.S | re.M):
        try:
            o = json.loads(m.group(0))
            if isinstance(o, dict) and o.get("id") and o["id"] != "<id>": _cache[str(o["id"])] = o
        except Exception: continue
    print(f"D:{len(_cache)}", flush=True)
    return _cache

def get(cid):
    o = load().get(str(cid))
    if o: print("D:hit", flush=True)
    return o

def request(cid, info):
    """Add/refresh a pending script request (info = what Gemini/Grok needs: dialogue, source url, length...)."""
    try: r = json.load(open(REQ))
    except Exception: r = {"note": "Pending script requests. Write answers into the channel's Google Doc as one JSON line per id.", "pending": {}}
    r.setdefault("pending", {})[str(cid)] = info
    json.dump(r, open(REQ, "w"), indent=1, ensure_ascii=False)

def done(cid):
    try: r = json.load(open(REQ))
    except Exception: return
    if r.get("pending", {}).pop(str(cid), None) is not None: json.dump(r, open(REQ, "w"), indent=1, ensure_ascii=False)
