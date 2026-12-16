"""Channel Telegram source + automatic dialogue finder.

One run = one title (movie or one anime/series episode):
 1. find the full 1080p English file in this channel's OWN private vault channel (never tg-edit-factory channels),
    else ask the filter bot and keep a copy in the vault;
 2. pick the English audio track (dual-audio safe) and confirm it is English with Whisper language detect;
 3. Whisper word-timestamp transcript;
 4. Gemini picks standalone hooky lines and stitches 2-3 lines (any scenes) into setup -> reply -> punchline;
 5. code cuts on word boundaries, rejects silent/clipped/duplicate lines (line bank), renders 1080p clips;
 6. clips + manifest go to the GitHub release `tg-dialogue`; state/line bank committed.
Logs are coded only (public repo)."""
import os, re, sys, json, time, glob, random, asyncio, hashlib, subprocess, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tg_common import log, note, norm, flood
import tg_fetchlib as F

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TITLES = os.path.join(ROOT, "config", "tg_titles.json")
STATE = os.path.join(ROOT, "config", "tg_source_state.json")
_CH = json.load(open(os.path.join(ROOT, "config", "channel.json")))
VAULT_NAME = _CH["vault"]   # this channel's OWN private vault (never shared)
DATA_NAME = _CH["data"]     # this channel's OWN used-scenes ledger
DM_PER_DAY = int(os.environ.get("DM_PER_DAY", "100"))   # filter-bot requests per day (anti-ban cap)
MAX_VISITS = int(os.environ.get("MAX_VISITS", "6"))      # how many separate edit batches one title may give
REVISIT_DAYS = int(os.environ.get("REVISIT_DAYS", "8"))  # wait before taking new scenes from the same title
F.DM_MAX = DM_PER_DAY
WORK = os.path.join(ROOT, "tgwork"); os.makedirs(WORK, exist_ok=True)
MAX_EXCHANGES = int(os.environ.get("MAX_EXCHANGES", "6"))
MIN_CONF = float(os.environ.get("MIN_CONF", "0.35"))

def jload(p, d):
    try: return json.load(open(p))
    except Exception: return d

def sh(cmd, timeout=None):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0: raise RuntimeError(f"{cmd[0]} rc={r.returncode}: {r.stderr[-400:]}")
    return r.stdout

def key_of(t, ep):
    return norm(t["title"]) + (f"|s{int(t.get('season') or 1)}e{int(ep)}" if ep is not None else f"|{t.get('year','')}")

def pick_title(state):
    """Fresh titles first; a used title comes back after REVISIT_DAYS for NEW scenes only (up to MAX_VISITS)."""
    want = os.environ.get("ONLY_TITLE", "").strip().lower()
    cat = jload(TITLES, {"titles": []})["titles"]
    random.shuffle(cat); cat.sort(key=lambda t: -int(t.get("priority", 0)))
    now = time.time(); fresh, again = [], []
    for t in cat:
        if want and want not in t["title"].lower(): continue
        eps = t.get("episodes") if t.get("type") != "movie" else [None]
        for ep in (eps or [None]):
            k = key_of(t, ep); d = state["done"].get(k)
            if state["fail"].get(k, 0) >= 3 and not want: continue     # manual run always retries
            if not d: fresh.append((t, ep, k)); continue
            if d.get("visits", 1) < MAX_VISITS and now - d.get("ts", 0) > REVISIT_DAYS * 86400 and not d.get("exhausted"):
                again.append((t, ep, k))
    for pool in (fresh, again):
        if pool: return pool[0]
    return None, None, None

# ---------------- Telegram ----------------
async def tg():
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    import logging; logging.disable(logging.CRITICAL)
    c = TelegramClient(StringSession(os.environ["TG_SESSION"]), int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"])
    await c.connect()
    if not await c.is_user_authorized(): log("E:auth"); raise RuntimeError("tg auth")
    return c

async def own_vault(c):
    from telethon import functions
    async for d in c.iter_dialogs():
        if d.is_channel and d.name == VAULT_NAME: return d.entity
    r = await flood(lambda: c(functions.channels.CreateChannelRequest(title=VAULT_NAME, about="private", broadcast=True)))
    log("V:created"); return r.chats[0]

async def own_channel(c, name, about):
    """If duplicate channels with this name exist, always use the one holding the most messages (never an empty copy)."""
    from telethon import functions
    found = []
    async for d in c.iter_dialogs():
        if d.is_channel and d.name == name: found.append(((d.message.id if d.message else 0), d.entity))
    if found:
        if len(found) > 1: log("V:dup")
        return max(found, key=lambda x: x[0])[1]
    r = await flood(lambda: c(functions.channels.CreateChannelRequest(title=name, about=about, broadcast=True)))
    log("V:created"); return r.chats[0]

async def ledger_restore(state):
    """If the repo copy is missing/older, pull the newest ledger file from this channel's Data channel."""
    c = await tg(); ch = await own_channel(c, DATA_NAME, "private")
    async for m in c.iter_messages(ch, limit=20):
        if m.document and (m.file.name or "").startswith("tg_source_state"):
            p = os.path.join(WORK, "ledger.json"); await m.download_media(file=p)
            remote = jload(p, {})
            if remote.get("rev", 0) > state.get("rev", 0):
                state.clear(); state.update(remote); log("L:restored")
            break
    await c.disconnect()

def tkey(k): return "tr_" + hashlib.sha1(k.encode()).hexdigest()[:16]

async def transcript_get(k):
    c = await tg(); ch = await own_channel(c, DATA_NAME, "private"); got = None
    async for m in c.iter_messages(ch, limit=400):
        if m.document and (m.file.name or "").startswith(tkey(k)):
            p = os.path.join(WORK, "tr.json.gz"); await m.download_media(file=p)
            import gzip; got = json.loads(gzip.open(p).read()); break
    await c.disconnect(); return got

async def transcript_put(k, obj):
    import gzip
    p = os.path.join(WORK, tkey(k) + ".json.gz"); gzip.open(p, "wb").write(json.dumps(obj).encode())
    c = await tg(); ch = await own_channel(c, DATA_NAME, "private")
    await flood(lambda: c.send_file(ch, p, caption="t", force_document=True)); await c.disconnect()

async def ledger_backup():
    c = await tg(); ch = await own_channel(c, DATA_NAME, "private")
    await flood(lambda: c.send_file(ch, STATE, caption="ledger " + time.strftime("%Y-%m-%d %H:%M"), force_document=True))
    log("L:backup"); await c.disconnect()

async def fetch_file(t, ep, state, name="src"):
    plan = {"title": t["title"], "year": t.get("year"), "season": t.get("season") or 1,
            "content_type": "movie" if t.get("type") == "movie" else "series", "search_queries": t.get("search_queries") or []}
    c = await tg(); vault = await own_channel(c, VAULT_NAME, "private")
    st = state.setdefault("tg", {}); today = time.strftime("%Y-%m-%d")
    if st.get("day") != today: st.update(day=today, dms=0, joins=0)
    st.setdefault("vault_index", {}); st.setdefault("vault_eng_ids", [])
    st["vault_ver"] = 2; st.pop("_hit_cap", None)
    mid, k = await F.from_vault(c, vault, plan, ep, st)
    if mid: log("V:hit")
    else:
        log("V:miss"); mid = await F.from_bot(c, vault, plan, ep, st)
        if mid:
            st["vault_index"][k] = mid; st["vault_eng_ids"] = sorted(set(st["vault_eng_ids"]) | {mid})[-1000:]
    st.pop("_hit_cap", None)
    if not mid: await c.disconnect(); return None
    st["last_mid"] = mid; st["last_key"] = k
    m = await c.get_messages(vault, ids=mid)
    path = os.path.join(WORK, name + os.path.splitext(F.vinfo(m)["name"] or "x.mkv")[1][:5])
    log("D:start"); t0 = time.time()
    import fastdl; await fastdl.fast_download(c, m, path); log(f"D:ok{int(time.time() - t0)}s")
    await c.disconnect(); return path

# ---------------- media checks ----------------
def probe(path):
    return json.loads(sh(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path]))

def english_track(info):
    auds = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    if not auds: return None, []
    def tag(s): return ((s.get("tags") or {}).get("language", "") + " " + (s.get("tags") or {}).get("title", "")).lower()
    eng = [i for i, s in enumerate(auds) if re.search(r"\b(eng|en|english)\b", tag(s))]
    order = eng + [i for i in range(len(auds)) if i not in eng and not re.search(r"\b(hin|hindi|tam|tel|mal|kan|ben|urd|jpn|japanese|kor|spa|fre|ger|ita|rus|chi)\b", tag(s := auds[i]))]
    return order, auds

def extract_wav(path, ai, out, start=0, dur=None):
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", str(start), "-i", path]
    if dur: cmd += ["-t", str(dur)]
    sh(cmd + ["-map", f"0:a:{ai}", "-ac", "1", "-ar", "16000", out])

# ---------------- Whisper ----------------
_model = None
def model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        _model = WhisperModel(os.environ.get("WHISPER_MODEL", "small"), device="cpu", compute_type="int8")
    return _model

# ---------------- Groq Whisper (fast, cloud) with local fallback ----------------
def _groq_keys():
    return []          # no API in this repo: local Whisper only

_GROQ_DEAD = set()
def groq_transcribe(path, lang=None):
    """One audio file (<25MB) -> verbose_json with word + segment timestamps. Rotates keys on 429. None on failure."""
    import uuid
    data = open(path, "rb").read(); bnd = uuid.uuid4().hex
    fields = [("model", "whisper-large-v3-turbo"), ("response_format", "verbose_json"), ("temperature", "0"),
              ("timestamp_granularities[]", "word"), ("timestamp_granularities[]", "segment")]
    if lang: fields.append(("language", lang))
    body = b"".join(f"--{bnd}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode() for k, v in fields)
    body += f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.flac\"\r\nContent-Type: audio/flac\r\n\r\n".encode() + data + f"\r\n--{bnd}--\r\n".encode()
    for tries in range(3):
        for k in _groq_keys():
            if k in _GROQ_DEAD: continue
            try:
                req = urllib.request.Request("https://api.groq.com/openai/v1/audio/transcriptions", data=body,
                                             headers={"Authorization": f"Bearer {k}", "Content-Type": f"multipart/form-data; boundary={bnd}",
                                                      "User-Agent": "sky/1.0"})
                with urllib.request.urlopen(req, timeout=300) as r: return json.loads(r.read())
            except Exception as e:
                log("Q:x"); note(groq_err=str(e)[:160])
                if getattr(e, "code", 0) in (401, 403): _GROQ_DEAD.add(k)
        if all(k in _GROQ_DEAD for k in _groq_keys()): return None
        time.sleep(20)
    return None

def to_flac(path, ai, out, start=0, dur=None):
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", str(start), "-i", path]
    if dur: cmd += ["-t", str(dur)]
    sh(cmd + ["-map", f"0:a:{ai}", "-ac", "1", "-ar", "16000", "-c:a", "flac", out])

def is_english(path, ai, dur):
    probe_f = os.path.join(WORK, f"lang{ai}.flac")
    to_flac(path, ai, probe_f, start=max(60, dur * 0.3), dur=60)
    r = groq_transcribe(probe_f)
    if r and r.get("language"):
        lang = str(r["language"]).lower(); note(lang=lang, src="groq")
        return lang.startswith("en")
    probe_wav = os.path.join(WORK, f"lang{ai}.wav")
    extract_wav(path, ai, probe_wav, start=max(60, dur * 0.3), dur=60)
    _, inf = model().transcribe(probe_wav, beam_size=1, without_timestamps=True)
    note(lang=inf.language, p=round(inf.language_probability, 2))
    return inf.language == "en" and inf.language_probability >= 0.7

def _groq_to_segs(r, off):
    import math
    words = [{"w": " " + w["word"].strip(), "s": round(w["start"] + off, 3), "e": round(w["end"] + off, 3)} for w in (r.get("words") or [])]
    out = []
    for sg in r.get("segments") or []:
        a, b = sg["start"] + off, sg["end"] + off
        p = round(min(1.0, math.exp(float(sg.get("avg_logprob") or -1))), 3)
        if float(sg.get("no_speech_prob") or 0) > 0.6: continue
        ws = [dict(w, p=p) for w in words if w["s"] >= a - 0.05 and w["s"] < b - 0.01]
        if ws: out.append({"s": ws[0]["s"], "e": ws[-1]["e"], "t": sg["text"].strip(), "words": ws, "conf": p})
    return out

def _local_segs(wav, off):
    segs, _ = model().transcribe(wav, language="en", beam_size=5, word_timestamps=True, vad_filter=True,
                                 vad_parameters={"min_silence_duration_ms": 400}, condition_on_previous_text=False)
    out = []
    for s in segs:
        ws = [{"w": w.word, "s": round(w.start + off, 3), "e": round(w.end + off, 3), "p": round(w.probability, 3)} for w in (s.words or [])]
        if ws: out.append({"s": ws[0]["s"], "e": ws[-1]["e"], "t": s.text.strip(), "words": ws,
                           "conf": round(sum(w["p"] for w in ws) / len(ws), 3)})
    return out

CHUNK = 600
def transcribe_fast(path, ai, dur):
    """10-min chunks -> Groq (seconds each); any chunk Groq can't do falls back to local Whisper."""
    out, n_g, n_l = [], 0, 0
    for i in range(int(dur // CHUNK) + 1):
        off = i * CHUNK
        if off >= dur: break
        fl = os.path.join(WORK, f"c{i}.flac"); to_flac(path, ai, fl, start=off, dur=CHUNK)
        r = groq_transcribe(fl, lang="en") if _groq_keys() else None
        if r is not None: out += _groq_to_segs(r, off); n_g += 1
        else:
            wv = os.path.join(WORK, f"c{i}.wav"); extract_wav(path, ai, wv, start=off, dur=CHUNK)
            out += _local_segs(wv, off); n_l += 1; os.remove(wv)
        os.remove(fl)
    out.sort(key=lambda x: x["s"])
    for j, sg in enumerate(out): sg["i"] = j
    log(f"T:g{n_g}l{n_l}"); return out

# ---------------- Gemini ----------------
def gemini(prompt):
    from tg_common import gemini_json
    return gemini_json(prompt, 0.4)

PROMPT = """You are picking dialogue for viral YouTube Shorts from the full English transcript of "{title}".
Segments are listed as [id] start-end: text. Pick up to {n} EXCHANGES. Each exchange = 2 or 3 segment ids, in the
order they should play, forming a tiny standalone story: setup -> reply -> punchline (or one iconic line + reaction).
Lines MAY come from different scenes/times of the film if they connect naturally and make sense together.
Rules:
- Prefer famous/iconic quotes of this title (what fans quote online), threats, comebacks, emotional or funny punchlines.
- Each chosen segment must be a COMPLETE sentence or thought (no cut-off words), 1.5-12 s long, clearly spoken.
- Whole exchange 6-28 s. Must make sense to someone who never saw the film. No narration, no songs, no background chatter.
- Never reuse a segment id across exchanges. Skip anything in this banned list of already-used lines: {banned}
Return JSON: {{"exchanges":[{{"ids":[..],"hook":"SAVAGE on-screen hook: one full punchy English sentence, 8-14 words, makes people stop scrolling","why":"short","score":1-10}}]}}
Transcript:
{lines}"""

def pick_exchanges(title, segs, bank):
    lines = "\n".join(f"[{s['i']}] {s['s']:.1f}-{s['e']:.1f}: {s['t']}" for s in segs if s["t"])
    banned = json.dumps(list(bank)[-150:])
    res = gemini(PROMPT.format(title=title, n=MAX_EXCHANGES + 4, banned=banned, lines=lines[:900000]))
    ex = sorted(res.get("exchanges") or [], key=lambda x: -float(x.get("score") or 0))
    return ex

# ---------------- cutting ----------------
def bounds(segs, i):
    s = segs[i]; ws = s["words"]
    prev_end = segs[i - 1]["words"][-1]["e"] if i > 0 else 0
    next_start = segs[i + 1]["words"][0]["s"] if i + 1 < len(segs) else ws[-1]["e"] + 1
    a = max(ws[0]["s"] - 0.18, (prev_end + ws[0]["s"]) / 2)
    b = min(ws[-1]["e"] + 0.30, (ws[-1]["e"] + next_start) / 2)
    return round(a, 3), round(b, 3)

def line_why(seg):
    """'' if usable, else a short coded reason (logged so rejects are never a mystery)."""
    t = seg["t"]
    if seg["conf"] < MIN_CONF: return "c"            # Groq conf = exp(avg_logprob): 0.35 ~ clear speech
    if len(t.split()) < 3: return "w"
    if not re.search(r"[.!?…\"')\]]\s*$", t): return "p"   # must end like a full sentence
    if re.search(r"[♪♫]", t): return "m"
    d = seg["e"] - seg["s"]
    return "" if 1.2 <= d <= 13 else "d"

def line_ok(seg): return not line_why(seg)

def loud_enough(path, ai, a, b):
    out = subprocess.run(["ffmpeg", "-v", "info", "-ss", str(a), "-t", str(b - a), "-i", path, "-map", f"0:a:{ai}",
                          "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
    m = re.search(r"mean_volume:\s*(-?[\d.]+)", out)
    return bool(m) and float(m.group(1)) > -38

def cut(path, ai, a, b, out):
    sh(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-i", path, "-t", f"{b - a:.3f}", "-map", "0:v:0", "-map", f"0:a:{ai}",
        "-vf", "scale=-2:1080:flags=lanczos,fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-af", "afade=t=in:d=0.04,areverse,afade=t=in:d=0.06,areverse",
        "-movflags", "+faststart", out])

def concat(parts, out):
    lst = out + ".txt"; open(lst, "w").write("".join(f"file '{p}'\n" for p in parts))
    sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", "-movflags", "+faststart", out])

def lkey(t): return hashlib.sha1(norm(t).encode()).hexdigest()[:12]

# ---------------- plan mode (Gemini/Grok app plan file in Drive) ----------------
def transcribe_windows(path, ai, wins):
    out = []
    for a, b in wins:
        off = a
        while off < b:
            d = min(CHUNK, b - off); fl = os.path.join(WORK, "w.flac"); to_flac(path, ai, fl, start=off, dur=d)
            r = groq_transcribe(fl, lang="en") if _groq_keys() else None
            if r is not None: out += _groq_to_segs(r, off)
            else:
                wv = os.path.join(WORK, "w.wav"); extract_wav(path, ai, wv, start=off, dur=d); out += _local_segs(wv, off); os.remove(wv)
            os.remove(fl); off += d
    out.sort(key=lambda x: x["s"])
    for j, sg in enumerate(out): sg["i"] = j
    return out

# ---------------- fast line finder: subtitles inside the file (like tg-edit-factory) ----------------
def _parse_srt(fp):
    txt = open(fp, encoding="utf-8", errors="ignore").read().replace("\r", "")
    out = []
    for m in re.finditer(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)[^\n]*\n(.*?)(?:\n\n|\Z)", txt, re.S):
        g = m.groups()
        a = int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 1000
        b = int(g[4]) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7]) / 1000
        t = re.sub(r"<[^>]+>|\{[^}]*\}", "", g[8]).replace("\n", " ").strip()
        if t: out.append({"s": a, "e": b, "t": t})
    return out

def _match_lines(segs, lines, thr=0.6):
    """Find plan lines in order; a line the plan wrote differently from the movie is skipped, not fatal.
    Returns (kept_lines, ids, worst_score) or (None, None, best_missing_score) when too few lines are real."""
    import plan_mode as PM
    kept, ids, after, miss = [], [], -1, []
    for l in lines:
        i, j, sc = PM.find(segs, l["text"], after)
        if i is None or sc < thr: miss.append(sc or 0); continue
        kept.append(l); ids.append((i, j)); after = segs[j]["e"]
    need = 1 if len(lines) == 1 else max(2, -(-len(lines) * 5 // 10))
    if len(kept) < need: return None, None, max(miss or [0])
    if miss: log(f"P:skip{len(miss)}")
    return kept, ids, 1.0

def sub_windows(path, info, p, pad=25):
    """Find WHERE each plan line is from the file's own English subtitle track (instant, no API).
    Returns small windows around the lines; exact caption timing still comes from the real audio
    of those windows (transcribe_windows), so captions stay in sync with the speech."""
    tc = ("subrip", "ass", "ssa", "mov_text", "webvtt", "text")
    subs = [x for x in info["streams"] if x.get("codec_type") == "subtitle" and x.get("codec_name") in tc]
    if not subs or not p.get("lines"): log("S:nosub"); return None
    def tg(x): return json.dumps(x.get("tags") or {}).lower()
    subs.sort(key=lambda x: (0 if re.search(r"\b(eng|en|english)\b", tg(x)) else 1, 1 if "forced" in tg(x) else 0))
    import plan_mode as PM
    for st in subs[:3]:
        fp = os.path.join(WORK, "subs.srt")
        try: sh(["ffmpeg", "-y", "-v", "error", "-i", path, "-map", f"0:{st['index']}", "-f", "srt", fp])
        except Exception: continue
        cues = _parse_srt(fp)
        if len(cues) < 20: continue
        kept, ids, _ = _match_lines(cues, p["lines"])
        if not kept: continue
        wins = [[max(0.0, cues[i]["s"] - pad), cues[j]["e"] + pad] for i, j in ids]
        wins.sort(); merged = [wins[0]]
        for a, b in wins[1:]:
            if a <= merged[-1][1]: merged[-1][1] = max(merged[-1][1], b)
            else: merged.append([a, b])
        log(f"S:sub{len(merged)}"); return merged
    log("S:nosubmatch"); return None

def sub_segs(path, info):
    """English subtitle cues as caption segments (words spread evenly over each cue)."""
    tc = ("subrip", "ass", "ssa", "mov_text", "webvtt", "text")
    subs = [x for x in info["streams"] if x.get("codec_type") == "subtitle" and x.get("codec_name") in tc]
    def tg(x): return json.dumps(x.get("tags") or {}).lower()
    subs = [x for x in subs if re.search(r"\b(eng|en|english)\b", tg(x)) or not (x.get("tags") or {}).get("language")]
    subs.sort(key=lambda x: (1 if "forced" in tg(x) or "sign" in tg(x) else 0))
    for st in subs[:3]:
        fp = os.path.join(WORK, "subs.srt")
        try: sh(["ffmpeg", "-y", "-v", "error", "-i", path, "-map", f"0:{st['index']}", "-f", "srt", fp])
        except Exception: continue
        cues = _parse_srt(fp)
        if len(cues) < 30: continue
        out = []
        for c2 in cues:
            ws = c2["t"].split(); d = max(0.2, c2["e"] - c2["s"]) / max(1, len(ws))
            out.append({"i": len(out), "s": c2["s"], "e": c2["e"], "t": c2["t"], "conf": 1.0,
                        "words": [{"w": w, "s": c2["s"] + q * d, "e": c2["s"] + (q + 1) * d} for q, w in enumerate(ws)]})
        return out
    return None

def _lang_ok(path):
    """English audio (or, for anime, English subtitles) present in this file?"""
    info = probe(path); dur = float(info["format"].get("duration") or 0)
    order, auds = english_track(info)
    if any(is_english(path, i, dur) for i in (order or [])): return True
    return bool(sub_segs(path, info))

def _refetch_noeng(t, ep, state, path):
    st = state.setdefault("tg", {}); mid = st.get("last_mid")
    if mid:
        st["vault_noeng"] = sorted(set(st.get("vault_noeng") or []) | {mid})[-500:]
        st.get("vault_index", {}).pop(st.get("last_key"), None)
    log("V:noeng")
    try: os.remove(path)
    except OSError: pass
    p2 = asyncio.run(fetch_file(t, ep, state)); json.dump(state, open(STATE, "w"), indent=1)
    return p2 if p2 and _lang_ok(p2) else None

def run_plan(state, p):
    os.environ["PLAN_RUN"] = "1"                            # a plan is an explicit ask: no 3-day bot cooldown
    import plan_mode as PM
    t, ep = PM.as_title(p); k = key_of(t, ep)
    d = state["done"].get(k)
    if d and time.time() - d.get("ts", 0) < REVISIT_DAYS * 86400 and not p.get("redo"):   # redo = remake of a rejected demo
        log("P:wait"); return "wait"                       # same title used < 8 days ago: plan waits, not lost
    bank = set(state["line_bank"])
    if any(lkey(l["text"]) in bank for l in (p.get("lines") or [])): log("P:dupline"); return "bad"
    slug = re.sub(r"[^a-z0-9]+", "", t["title"].lower())[:24] + (f"s{int(t['season'])}e{int(ep):02d}" if ep is not None else "")
    path = asyncio.run(fetch_file(t, ep, state)); json.dump(state, open(STATE, "w"), indent=1)
    if path and not (p.get("ref_shots") or p.get("style") == "music_story") and not _lang_ok(path):
        path = _refetch_noeng(t, ep, state, path)          # vault copy has no English audio/subs: only then ask the bot
    if not path:
        if state.get("tg", {}).get("dms", 0) >= DM_PER_DAY: log("P:cap"); return "wait"   # daily bot cap: not the plan's fault
        log("E:nomedia"); return "fail"
    info = probe(path); dur = float(info["format"].get("duration") or 0)
    if p.get("ref_shots"): return _cut_ref(state, p, t, ep, k, slug, path, dur)
    if p.get("style") == "music_story": return _cut_story(state, p, t, ep, k, slug, path, dur)
    order, auds = english_track(info)
    ai = next((i for i in (order or []) if is_english(path, i, dur)), None)
    if ai is None:                                          # Japanese audio: timing from the file's English subtitles
        cues = sub_segs(path, info)
        if not cues: log("E:noenglish"); return "fail"
        log(f"A:sub{len(cues)}"); ai = 0
        kept, ids, sc = _match_lines(cues, p["lines"])
        if not kept: log(f"P:nofind{int(sc*100)}"); return "fail"
        p["lines"] = kept
        return _cut_plan(state, p, t, ep, k, slug, path, ai, cues, ids)
    wins = sub_windows(path, info, p) or PM.windows(p, dur)   # subtitle first (fast), plan time hint second
    segs = transcribe_windows(path, ai, wins if wins else [[0, dur]]); log(f"T:{len(segs)}")
    kept, ids, sc = _match_lines(segs, p["lines"])
    if not kept:
        if wins:                                            # time hint wrong -> search whole file once
            segs = transcribe_windows(path, ai, [[0, dur]]); return _retry_full(state, p, t, ep, k, slug, path, ai, segs)
        log(f"P:nofind{int(sc*100)}"); return "fail"
    p["lines"] = kept
    return _cut_plan(state, p, t, ep, k, slug, path, ai, segs, ids)

def _retry_full(state, p, t, ep, k, slug, path, ai, segs):
    import plan_mode as PM
    kept, ids, sc = _match_lines(segs, p["lines"])
    if not kept: log(f"P:nofind{int(sc*100)}"); return "fail"
    p["lines"] = kept
    return _cut_plan(state, p, t, ep, k, slug, path, ai, segs, ids)

def _cut_plan(state, p, t, ep, k, slug, path, ai, segs, ids):
    bs = [(bounds(segs, i)[0], bounds(segs, j)[1]) for i, j in ids]
    pov = p.get("style") == "dialogue_pov"
    if pov and (p.get("edit") or {}).get("continuous", True):                                                  # one continuous scene from the first to the last plan line
        bs = [(bs[0][0], max(b for a, b in bs))]; ids = [(ids[0][0], max(j for i, j in ids))]
    total = sum(b - a for a, b in bs)
    if not ((8 <= total <= 100) if pov else (3 <= total <= 45)): log("L:rt"); return "fail"
    os.makedirs(os.path.join(WORK, "out"), exist_ok=True)
    n = int(time.time()) % 100000; parts = []
    for q, (a, b) in enumerate(bs):
        pp = os.path.join(WORK, "out", f"{slug}-p{n}-{q}.mp4"); cut(path, ai, a, b, pp); parts.append(pp)
    final = os.path.join(WORK, "out", f"tg-{slug}-p{n}.mp4"); concat(parts, final)
    for pp in parts: os.remove(pp)
    lines = []
    for (i, j), (a, b) in zip(ids, bs):
        ws = [w for s2 in segs[i:j + 1] for w in s2["words"]]
        lines.append({"t": " ".join(s2["t"] for s2 in segs[i:j + 1]), "start": a, "end": b,
                      "words": [{"w": w["w"].strip(), "s": round(w["s"] - a, 3), "e": round(w["e"] - a, 3)} for w in ws]})
    hook = str(p.get("hook") or p.get("top") or "").strip()
    item = {"file": os.path.basename(final), "title": t["title"], "type": t["type"], "season": t.get("season"), "episode": ep,
            "hook": hook[:90], "from_plan": bool(hook), "plan_id": p["_id"], "song": p.get("song"), "lines": lines,
            "style": p.get("style") or "classic", "edit": p.get("edit") or {},
            "seconds": round(total, 2), "audio_track": ai, "status": "ready", "made": time.strftime("%Y-%m-%dT%H:%M:%S")}
    json.dump([item], open(os.path.join(WORK, "out", f"tg-{slug}-p{n}.json"), "w"), indent=1)
    prev = state["done"].get(k) or {}
    state["done"][k] = {"made": prev.get("made", 0) + 1, "visits": prev.get("visits", 0) + 1, "ts": time.time(),
                        "at": time.strftime("%Y-%m-%d"), "ranges": prev.get("ranges", []) + [list(r) for r in bs]}
    state["line_bank"] = sorted(set(state["line_bank"]) | {lkey(l["text"]) for l in (p.get("lines") or [])})[-5000:]
    json.dump(state, open(STATE, "w"), indent=1); log("X:plan"); return "done"

def _motion(path, a, b):
    """Per-frame (time, brightness, change) at 6 fps for [a, b]."""
    def run(vf):
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{a:.2f}", "-i", path, "-t", f"{b - a:.2f}", "-an", "-vf", vf, "-f", "null", "-"],
                           capture_output=True, text=True)
        return [float(x) for x in re.findall(r"lavfi\.signalstats\.YAVG=([\d.]+)", r.stdout + r.stderr)]
    base = "fps=6,scale=160:-2,format=yuv420p"
    br = run(base + ",signalstats,metadata=print:file=-")
    df = run(base + ",tblend=all_mode=difference,signalstats,metadata=print:file=-")
    n = min(len(br), len(df) + 1)
    return [(a + i / 6, br[i], df[i - 1] if i else 0.0) for i in range(n)]

def _fill(path, dur, c, ln, used):
    """Best bright, cut-free window of length ln within +-12 s of c that does not touch used ranges (never fails)."""
    fr = _motion(path, max(0, c - 12), min(dur, c + 12)); w = max(2, int(ln * 6)); best = None
    for q in range(0, max(1, len(fr) - w), 2):
        win = fr[q:q + w]
        if not win: continue
        st = win[0][0]; pen = 0
        if min(x[1] for x in win) < 22: pen += 50
        if any(x[2] > 28 for x in win[1:]): pen += 30
        if any(st < e and st + ln > s0 for s0, e in used): pen += 100
        sc = sum(x[2] for x in win) / len(win) - pen - abs(st - c) * 0.3
        if best is None or sc > best[0]: best = (sc, st)
    return best[1] if best else max(0.0, min(c, dur - ln))

def _cut_ref(state, p, t, ep, k, slug, path, dur):
    """Exact copy of a reference edit. Every ref shot in the plan says where it comes from (season/episode/at) and
    carries its frame fingerprint; the userbot downloads each episode, refmatch finds the exact second, the shot is cut
    with the reference's own length, in the reference's order. A shot that cannot be matched is taken from its plan
    time (or nearest similar moment) in the same episode, so the run always finishes."""
    import refmatch as RM, plan_mode as PM
    shots = p["ref_shots"]
    def ek(sh): return (int(sh.get("season") or t.get("season") or 1), sh.get("episode", ep))
    srcs = {ek({}): (path, dur)}
    for sh in shots:
        key = ek(sh)
        if key in srcs: continue
        t2 = dict(t, season=key[0]); fp = None
        try: fp = asyncio.run(fetch_file(t2, key[1], state, name=f"src_{key[0]}_{key[1]}"))
        except Exception as e: note(ref_dl=str(e)[:160])
        json.dump(state, open(STATE, "w"), indent=1)
        if fp: srcs[key] = (fp, float(probe(fp)["format"].get("duration") or 0)); log(f"D:ref{key}")
        else: log(f"E:refdl{key}")
    found = {}
    for key, (fp, d) in srcs.items():                      # every downloaded episode is searched for every shot
        for i, (st, sc) in enumerate(RM.locate(fp, shots)):
            if st is not None and sc > found.get(i, (None, None, -1))[2]: found[i] = (key, st, sc)
    log(f"R:{len(found)}/{len(shots)}"); note(ref_found=f"{len(found)}/{len(shots)}")
    picks, used = [], {}
    for i, sh in enumerate(shots):
        ln = float(sh["dur"])
        if i in found: key, st, _ = found[i]
        else:
            key = ek(sh) if ek(sh) in srcs else ek({})
            fp, d = srcs[key]; at = PM._ts(sh.get("at"))
            if at is None:                                 # between the matched neighbours of the same episode
                nb = [found[j][1] for j in range(len(shots)) if j in found and found[j][0] == key]
                at = min(nb, key=lambda x: abs(x - (nb[0] if nb else d / 2))) if nb else d / 2
                prv = next((found[j][1] for j in range(i - 1, -1, -1) if j in found and found[j][0] == key), None)
                nxt = next((found[j][1] for j in range(i + 1, len(shots)) if j in found and found[j][0] == key), None)
                if prv is not None or nxt is not None: at = ((prv if prv is not None else nxt) + (nxt if nxt is not None else prv)) / 2
            st = _fill(fp, d, at, ln, used.get(key, []))
        fp, d = srcs[key]; st = min(st, max(0.0, d - ln))
        picks.append((fp, st, ln)); used.setdefault(key, []).append((st, st + ln))
    os.makedirs(os.path.join(WORK, "out"), exist_ok=True)
    n = int(time.time()) % 100000; parts = []
    for q, (fp, a, ln) in enumerate(picks):
        pp = os.path.join(WORK, "out", f"{slug}-r{n}-{q}.mp4")
        sh(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-i", fp, "-t", f"{ln:.3f}", "-map", "0:v:0", "-an",
            "-vf", "scale=-2:1080:flags=lanczos,fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", pp])
        parts.append(pp)
    final = os.path.join(WORK, "out", f"tg-{slug}-r{n}.mp4"); concat(parts, final)
    for pp in parts: os.remove(pp)
    ed = dict(p.get("edit") or {}); ed.setdefault("song_start", p.get("song_start"))
    if p.get("ref_audio"): ed["ref_audio"] = p["ref_audio"]
    total = sum(ln for _, _, ln in picks); hook = str(p.get("hook") or "").strip()
    item = {"file": os.path.basename(final), "title": t["title"], "type": t["type"], "season": t.get("season"), "episode": ep,
            "hook": hook[:90], "from_plan": bool(hook), "plan_id": p["_id"], "song": p.get("song"), "lines": [],
            "style": "music_story", "edit": ed, "shots": len(picks), "seconds": round(total, 2), "status": "ready",
            "ref_copy": True, "made": time.strftime("%Y-%m-%dT%H:%M:%S")}
    json.dump([item], open(os.path.join(WORK, "out", f"tg-{slug}-r{n}.json"), "w"), indent=1)
    prev = state["done"].get(k) or {}
    state["done"][k] = {"made": prev.get("made", 0) + 1, "visits": prev.get("visits", 0) + 1, "ts": time.time(),
                        "at": time.strftime("%Y-%m-%d"), "ranges": prev.get("ranges", []) + [[a, a + ln] for _, a, ln in picks]}
    json.dump(state, open(STATE, "w"), indent=1); log(f"X:ref{len(picks)}"); return "done"

def _cut_story(state, p, t, ep, k, slug, path, dur):
    """music_story (ref: Firefly Wedding edit): no dialogue, hard cuts on the beat, story order = plan moments order.
    Around each moment pick the most alive, not-dark shots (no shot reused), each cut_sec long."""
    import plan_mode as PM
    ed = p.get("edit") or {}
    cs = float(ed.get("cut_sec") or 1.3); target = float(ed.get("duration") or 45)
    ms = [PM._ts(m.get("approx_time")) for m in (p.get("moments") or [])]; ms = [m for m in ms if m is not None and m < dur]
    if len(ms) < 2: log("E:moments"); return "fail"
    picks = []
    per = max(1, round(target / cs / len(ms)))
    for c in ms:
        fr = _motion(path, max(0, c - 20), min(dur, c + 20))
        cand = []
        for q in range(0, max(0, len(fr) - int(cs * 6)), 3):
            win = fr[q:q + int(cs * 6)]
            if not win or min(x[1] for x in win) < 22: continue          # skip dark / black frames
            cuts = sum(1 for x in win[1:] if x[2] > 28)                     # a scene change inside the shot looks messy
            if cuts: continue
            cand.append((sum(x[2] for x in win) / len(win), win[0][0]))
        cand.sort(reverse=True); chosen = []
        for sc, st in cand:
            if all(abs(st - o) >= cs * 1.5 for o in chosen + [x for x, _ in picks]): chosen.append(st)
            if len(chosen) >= per: break
        picks += [(st, cs) for st in sorted(chosen)]
    if len(picks) < 6: log("E:fewshots"); return "fail"
    os.makedirs(os.path.join(WORK, "out"), exist_ok=True)
    n = int(time.time()) % 100000; parts = []
    for q, (a, ln) in enumerate(picks):
        pp = os.path.join(WORK, "out", f"{slug}-s{n}-{q}.mp4")
        sh(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-i", path, "-t", f"{ln:.3f}", "-map", "0:v:0", "-an",
            "-vf", "scale=-2:1080:flags=lanczos,fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", pp])
        parts.append(pp)
    final = os.path.join(WORK, "out", f"tg-{slug}-s{n}.mp4"); concat(parts, final)
    for pp in parts: os.remove(pp)
    total = sum(ln for _, ln in picks); hook = str(p.get("hook") or "").strip()
    item = {"file": os.path.basename(final), "title": t["title"], "type": t["type"], "season": t.get("season"), "episode": ep,
            "hook": hook[:90], "from_plan": bool(hook), "plan_id": p["_id"], "song": p.get("song"), "lines": [],
            "style": "music_story", "edit": ed, "shots": len(picks), "seconds": round(total, 2), "status": "ready",
            "made": time.strftime("%Y-%m-%dT%H:%M:%S")}
    json.dump([item], open(os.path.join(WORK, "out", f"tg-{slug}-s{n}.json"), "w"), indent=1)
    prev = state["done"].get(k) or {}
    state["done"][k] = {"made": prev.get("made", 0) + 1, "visits": prev.get("visits", 0) + 1, "ts": time.time(),
                        "at": time.strftime("%Y-%m-%d"), "ranges": prev.get("ranges", []) + [[a, a + ln] for a, ln in picks]}
    json.dump(state, open(STATE, "w"), indent=1); log(f"X:story{len(picks)}"); return "done"

def plans_first(state):
    """Returns True if at least one Drive plan was made into a clip this run (then no automatic pick)."""
    import plan_mode as PM, drive_plans as DP
    made = 0
    for p in DP.pending(PM.validate):
        if made >= int(os.environ.get("PLANS_PER_RUN", "3")): break
        try: r = run_plan(state, p)
        except Exception as e: note(plan_err=str(e)[:200]); r = "fail"
        DP.mark(p["_id"], r)
        made += r == "done"
        for f in glob.glob(os.path.join(WORK, "src*")): os.remove(f)
    return made > 0

# ---------------- main ----------------
def main():
    state = jload(STATE, {})
    try: asyncio.run(ledger_restore(state))
    except Exception as e: note(ledger_restore=str(e)[:200]); log("L:rx")
    state.setdefault("done", {}); state.setdefault("fail", {}); state.setdefault("line_bank", [])
    if plans_first(state): return 0
    log("E:noplan"); return 0          # plan files only (Gemini/Grok app). No automatic picks, no API.
    t, ep, k = pick_title(state)
    if not t: log("E:notitles"); return 0
    slug = re.sub(r"[^a-z0-9]+", "", t["title"].lower())[:24] + (f"s{int(t.get('season') or 1)}e{int(ep):02d}" if ep is not None else "")
    def fail(code):
        state["fail"][k] = state["fail"].get(k, 0) + 1; log(code); json.dump(state, open(STATE, "w"), indent=1); return 1
    path = asyncio.run(fetch_file(t, ep, state))
    json.dump(state, open(STATE, "w"), indent=1)
    if not path: return fail("E:nomedia")
    info = probe(path); dur = float(info["format"].get("duration") or 0)
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), {})
    if (v.get("height") or 0) < 1000 and (v.get("width") or 0) < 1800: return fail("E:lowres")
    cached = None
    try: cached = asyncio.run(transcript_get(k))
    except Exception as e: note(tr_get=str(e)[:160])
    if cached and cached.get("dur") and abs(cached["dur"] - dur) < 5:
        ai, segs = cached["ai"], cached["segs"]; log(f"T:cache{len(segs)}")
    else:
        order, auds = english_track(info)
        ai = next((i for i in (order or []) if is_english(path, i, dur)), None)
        if ai is None: return fail("E:noenglish")
        log(f"A:{ai}/{len(auds)}")
        segs = transcribe_fast(path, ai, dur); log(f"T:{len(segs)}")
        if len(segs) >= 30:
            try: asyncio.run(transcript_put(k, {"ai": ai, "dur": dur, "segs": segs}))
            except Exception as e: note(tr_put=str(e)[:160])
    if len(segs) < 30: return fail("E:fewlines")
    bank = set(state["line_bank"])
    prev = state["done"].get(k) or {}
    used_rng = [tuple(r) for r in prev.get("ranges", [])]          # scenes already used from THIS title
    taken = {s2["i"] for s2 in segs for us, ue in used_rng if s2["s"] < ue + 20 and s2["e"] > us - 20}
    exs = pick_exchanges(t["title"], [s2 for s2 in segs if s2["i"] not in taken], bank)
    os.makedirs(os.path.join(WORK, "out"), exist_ok=True)
    made, used_ids = [], set()
    for x in exs:
        if len(made) >= MAX_EXCHANGES: break
        ids = [int(i) for i in (x.get("ids") or []) if str(i).lstrip("-").isdigit() and 0 <= int(i) < len(segs)]
        if not (1 <= len(ids) <= 3) or used_ids & set(ids): continue
        why = next((line_why(segs[i]) or ("b" if lkey(segs[i]["t"]) in bank else "") for i in ids if line_why(segs[i]) or lkey(segs[i]["t"]) in bank), "")
        if why: log(f"L:r{why}"); note(rej=why, conf=[segs[i]["conf"] for i in ids], dur=[round(segs[i]["e"] - segs[i]["s"], 1) for i in ids]); continue
        bs = [bounds(segs, i) for i in ids]
        if any(a < ue + 20 and b > us - 20 for a, b in bs for us, ue in used_rng): log("L:scene"); continue
        total = sum(b - a for a, b in bs)
        if not (5 <= total <= 30): log("L:rt"); note(rej="t", total=round(total, 1)); continue
        if any(not loud_enough(path, ai, a, b) for a, b in bs): log("L:rv"); continue
        n = len(made) + 1; parts = []
        try:
            for j, (a, b) in enumerate(bs):
                p = os.path.join(WORK, "out", f"{slug}-x{n}-p{j}.mp4"); cut(path, ai, a, b, p); parts.append(p)
            final = os.path.join(WORK, "out", f"tg-{slug}-x{n}.mp4"); concat(parts, final)
        except Exception as e:
            note(cut_err=str(e)[:200]); log("C:x"); continue
        for p in parts: os.remove(p)
        used_ids |= set(ids); bank |= {lkey(segs[i]["t"]) for i in ids}; used_rng += [(a, b) for a, b in bs]
        made.append({"file": os.path.basename(final), "title": t["title"], "type": t.get("type"), "season": t.get("season"),
                     "episode": ep, "hook": (x.get("hook") or "")[:60], "score": x.get("score"),
                     "lines": [{"t": segs[i]["t"], "start": a, "end": b,
                                "words": [{"w": w["w"].strip(), "s": round(w["s"] - a, 3), "e": round(w["e"] - a, 3)} for w in segs[i]["words"]]}
                               for i, (a, b) in zip(ids, bs)],
                     "seconds": round(total, 2), "audio_track": ai, "status": "ready", "made": time.strftime("%Y-%m-%dT%H:%M:%S")})
    log(f"X:{len(made)}")
    if not made:
        if prev:
            prev["exhausted"] = True; state["done"][k] = prev; json.dump(state, open(STATE, "w"), indent=1)
        return fail("E:noexchange")
    man = os.path.join(WORK, "out", f"tg-{slug}.json"); json.dump(made, open(man, "w"), indent=1)
    state["done"][k] = {"made": prev.get("made", 0) + len(made), "visits": prev.get("visits", 0) + 1, "ts": time.time(),
                        "at": time.strftime("%Y-%m-%d"), "ranges": [list(r) for r in used_rng]}
    state["line_bank"] = sorted(bank)[-5000:]
    json.dump(state, open(STATE, "w"), indent=1)
    return 0

def save_and_backup():
    st = jload(STATE, None)
    if st is None: return
    st["rev"] = st.get("rev", 0) + 1; json.dump(st, open(STATE, "w"), indent=1)
    try: asyncio.run(ledger_backup())
    except Exception as e: note(ledger_backup=str(e)[:200]); log("L:bx")

if __name__ == "__main__":
    try: rc = main()
    except Exception as e:
        note(error=f"{type(e).__name__}: {str(e)[:300]}"); log("E:crash"); rc = 1
    save_and_backup()
    from tg_common import NOTES
    json.dump(NOTES, open(os.path.join(WORK, "notes.json"), "w"), indent=1, default=str)
    sys.exit(rc)
