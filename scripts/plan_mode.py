"""Plan mode for tg_source: Gemini/Grok app already chose title + exact lines (+ approx time) -> fetch only that file,
transcribe only small windows around the given times, find the lines, cut. No full-episode transcript, no Gemini pick."""
import os, re, json, time, difflib
import drive_plans as DP

def _ts(s):
    if s in (None, ""): return None
    if isinstance(s, (int, float)): return float(s)
    p = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", str(s))]
    if not p: return None
    while len(p) < 3: p.insert(0, 0.0)
    return p[-3] * 3600 + p[-2] * 60 + p[-1]

def _w(t): return re.findall(r"[a-z0-9']+", t.lower())

def validate(p):
    if not str(p.get("title", "")).strip(): return "title"
    if p.get("style") == "music_story":                    # no dialogue: shots picked around these moments, cut on the beat
        ms = p.get("moments")
        rs = p.get("ref_shots")
        if isinstance(rs, list) and 3 <= len(rs) <= 80 and all(isinstance(x, dict) and float(x.get("dur") or 0) > 0 and x.get("tpl") for x in rs):
            pass                                            # exact reference copy: shots found by frame matching
        elif not isinstance(ms, list) or not (2 <= len(ms) <= 14) or any(_ts((m or {}).get("approx_time")) is None for m in ms): return "moments"
        if p.get("type") == "series" and p.get("episode") in (None, ""): return "ep"
        return ""
    ls = p.get("lines")
    mx = 20 if p.get("style") == "dialogue_pov" else 4         # pov edits carry a whole talk (ref: Hell's Paradise edit)
    if not isinstance(ls, list) or not (1 <= len(ls) <= mx): return "lines"
    if any(len(_w(str((l or {}).get("text", "")))) < 2 for l in ls): return "text"
    if p.get("type") == "series" and p.get("episode") in (None, ""): return "ep"
    return ""

def as_title(p):
    t = {"title": p["title"].strip(), "year": p.get("year"), "type": "series" if p.get("type") == "series" else "movie",
         "season": p.get("season") or 1, "search_queries": p.get("search_queries") or []}
    ep = int(p["episode"]) if t["type"] == "series" else None
    return t, ep

def windows(p, dur, pad=240):
    ws = []
    for l in p["lines"]:
        c = _ts(l.get("approx_time"))
        if c is None or c > dur: return None              # no usable time -> caller transcribes whole file
        ws.append([max(0, c - pad), min(dur, c + pad)])
    ws.sort(); out = []
    for a, b in ws:
        if out and a <= out[-1][1]: out[-1][1] = max(out[-1][1], b)
        else: out.append([a, b])
    return out

def find(segs, text, after=-1):
    """Best run of 1-4 consecutive segments matching the plan line. Returns (i, j, score)."""
    want = " ".join(_w(text)); best = (None, None, 0.0)
    for i in range(len(segs)):
        if segs[i]["s"] < after: continue
        acc = ""
        for j in range(i, min(i + 4, len(segs))):
            acc = (acc + " " + " ".join(_w(segs[j]["t"]))).strip()
            r = difflib.SequenceMatcher(None, want, acc).ratio()
            if r > best[2]: best = (i, j, r)
            if len(acc) > len(want) * 1.6: break
    return best
