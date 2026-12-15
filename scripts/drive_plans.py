"""Edit plans written by BiBi's Gemini / Grok app into this channel's PUBLIC Drive folder (config/channel.json "plan_folder").
One file = one video. Read with no login (public folder view + public download). Plans are data only, never executed.
State: config/plan_state.json  {file_id: {"st": done|bad|wait|fail, "n": attempts, "at": date}}. Logs coded only."""
import os, re, json, time, html, urllib.request
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "config", "plan_state.json")
SKIP = ("readme", "example", "template", "instructions", "notes", "prompt")

def log(c): print(c, flush=True)
def _get(url, t=40):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=t).read().decode("utf-8", "ignore")
def _folder():
    try: return json.load(open(os.path.join(ROOT, "config", "channel.json"))).get("plan_folder")
    except Exception: return None
def state():
    try: return json.load(open(STATE))
    except Exception: return {}
def save(st): json.dump(st, open(STATE, "w"), indent=1)

def list_files():
    fid = _folder()
    if not fid: return []
    try: page = _get(f"https://drive.google.com/embeddedfolderview?id={fid}")
    except Exception: log("P:x"); return []
    out = []
    for m in re.finditer(r'href="https://(docs|drive)\.google\.com/(document|file)/d/([\w-]+)[^"]*".*?flip-entry-title">([^<]+)<', page, re.S):
        kind, did, name = m.group(2), m.group(3), html.unescape(m.group(4)).strip()
        if name.lower().startswith(SKIP) or name.lower().endswith("_scripts"): continue
        out.append({"id": did, "name": name, "doc": kind == "document"})
    return out

def _parse(txt):
    txt = txt.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'").replace("\ufeff", "")
    txt = re.sub(r"```(?:json)?", "", txt)
    a, b = txt.find("{"), txt.rfind("}")
    if a < 0 or b <= a: return None
    try: return json.loads(txt[a:b + 1])
    except Exception: return None

def fetch(f):
    url = (f"https://docs.google.com/document/d/{f['id']}/export?format=txt" if f["doc"]
           else f"https://drive.google.com/uc?export=download&id={f['id']}")
    try: return _parse(_get(url))
    except Exception: return None

def pending(validate, limit=20):
    """Plans not yet done/bad, oldest listing first. validate(plan)->'' or reason."""
    st = state(); out = []
    for f in list_files():
        e = st.get(f["id"], {})
        if e.get("st") in ("done", "bad") or e.get("n", 0) >= 3: continue
        if e.get("st") == "wait" and time.time() - e.get("ts", 0) < 12 * 3600: continue   # cooldown/cap: look again later
        p = fetch(f)
        if p is None: st[f["id"]] = {"st": "bad", "why": "json", "at": time.strftime("%Y-%m-%d")}; log("P:badjson"); continue
        why = validate(p)
        if why: st[f["id"]] = {"st": "bad", "why": why, "at": time.strftime("%Y-%m-%d")}; log(f"P:bad:{why}"); continue
        p["_id"] = f["id"]; out.append(p)
        if len(out) >= limit: break
    save(st); log(f"P:{len(out)}"); return out

def mark(pid, status, why=""):
    st = state(); e = st.get(pid, {})
    e.update(st=status, at=time.strftime("%Y-%m-%d"), ts=int(time.time()), n=e.get("n", 0) + (status == "fail"))
    if why: e["why"] = why
    st[pid] = e; save(st)
