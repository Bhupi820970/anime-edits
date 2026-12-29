"""Filter-bot/vault fetch helpers (copied from tg-edit-factory userbot/fetch.py, main() removed). channel uses its OWN vault channel."""
import os, sys, re, json, time, random, asyncio, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tg_common import log, note, norm, nap, flood
from telethon import types, functions
from telethon.errors import ChatForwardsRestrictedError
from telethon.helpers import add_surrogate, del_surrogate

PRIMARY_BOT = os.environ.get("PRIMARY_FILTER_BOT", "")  # primary bot username (secret)
BOT = os.environ.get("FILTER_BOT", "")                  # fallback bot username (secret)
MIN_MOVIE, MIN_EP = 300 * 1024 ** 2, 50 * 1024 ** 2
MAX_PREF, MAX = 3 * 1024 ** 3, 8 * 1024 ** 3
QRE = re.compile(r"(1080p|2160p|4k|uhd)", re.I)
BAD = re.compile(r"\b(cam|hdcam|camrip|hdts|ts|telesync|sample|trailer|screener|scr|dvdrip|360p|480p|540p|560p|576p|720p)\b", re.I)
DM_MAX, JOIN_MAX = 60, 12

def ep_tag(plan, ep):
    return f"S{int(plan.get('season') or 1):02d}E{int(ep):02d}"

def vinfo(m):
    d = m.document
    if not d: return None
    name = next((a.file_name for a in d.attributes if isinstance(a, types.DocumentAttributeFilename)), "") or ""
    if not ((d.mime_type or "").startswith("video") or name.lower().endswith((".mkv", ".mp4", ".avi", ".mov", ".webm"))): return None
    va = next((a for a in d.attributes if isinstance(a, types.DocumentAttributeVideo)), None)
    return {"name": name, "size": d.size, "caption": (m.message or "")[:200], "w": getattr(va, "w", 0) or 0, "h": getattr(va, "h", 0) or 0}

def _is_1080_ok(vi):
    if not vi: return False
    if BAD.search((vi.get("name") or "") + " " + (vi.get("caption") or "")): return False
    w, h = vi.get("w") or 0, vi.get("h") or 0
    # Telegram's w/h attribute is uploader preview metadata (often 1280x720 on real 1080p files);
    # a 1080p/2160p tag in the filename wins, and the downloaded file is still ffprobe-checked later.
    if QRE.search((vi.get("name") or "") + " " + (vi.get("caption") or "")): return True
    if (w or h) and not (h >= 1000 or w >= 1800): return False
    return True

def _is_hd_ok(vi):
    if not vi: return False
    if BAD.search((vi.get("name") or "") + " " + (vi.get("caption") or "")): return False
    w, h = vi.get("w") or 0, vi.get("h") or 0
    if (w or h) and not (h >= 700 or w >= 1200): return False
    return True

NOISE = re.compile(r"\b(movie|film|full|hd|uhd|4k|1080p|2160p|720p|hindi|dubbed|dual audio|english|subbed|download|watch|official|chapter|part|the|a|an|of|and)\b", re.I)
NOISE_Q = re.compile(r"\b(movie|film|full|hd|uhd|4k|1080p|2160p|720p|hindi dubbed|hindi|dubbed|dual audio|download|watch online|official)\b", re.I)
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
EP_IN_TITLE_RE = re.compile(r"\bs0?\d+\s*(?:e|ep|episode)\s*0?\d+\b", re.I)

def clean_title(t):
    t = re.sub(r"[\(\[\{<].*?[\)\]\}>]", " ", t or "")
    t = NOISE_Q.sub(" ", t)
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]|_", " ", t)).strip()

def _with_tag(base, tag):
    if not tag: return base
    if EP_IN_TITLE_RE.search(base): return base
    return f"{base} {tag}".strip()

def query_variants(plan, ep):
    """Clean title first (never duplicating SxxExx), then sensible fallbacks. Max 5 tries."""
    yr = f" {plan['year']}" if plan.get("year") and plan["content_type"] == "movie" else ""
    tag = ep_tag(plan, ep) if ep is not None else ""
    ct = clean_title(plan["title"])
    base_ct = re.sub(r"\s+", " ", EP_IN_TITLE_RE.sub(" ", ct)).strip() or ct
    core = re.sub(r"\s+", " ", NOISE.sub(" ", base_ct)).strip()
    w = base_ct.split()
    cand = []
    if ep is not None:
        s_num = int(plan.get("season") or 1); e_num = int(ep)
        cand.append(f"{base_ct} {tag} 1080p")      # bot searches filenames: ask for 1080p directly
        if NEED_ENG: cand.append(f"{base_ct} {tag} dual")   # dual-audio preferred when the bot has it
        cand.append(f"{base_ct} {tag}")
        cand.append(f"{base_ct} S{s_num}E{e_num:02d}")
        for sq in (plan.get("search_queries") or []):
            csq = clean_title(sq)
            if csq: cand.append(_with_tag(csq, tag))
        cand.append(f"{base_ct} Season {s_num} Episode {e_num}")
        if core and norm(core) != norm(base_ct):
            cand.append(f"{core} {tag}")
    else:
        cand.append(base_ct + yr + " 1080p")       # bot searches filenames: ask for 1080p directly
        cand.append(base_ct + " 1080p")
        cand.append(base_ct + yr)
        cand.append(base_ct)
        if core and norm(core) != norm(base_ct):
            cand.append(core + yr)
            cand.append(core)
        for sq in (plan.get("search_queries") or []):
            csq = clean_title(sq)
            if csq: cand.append(csq)
        if len(w) > 3:
            cand.append(" ".join(w[:3]) + yr)
        cand.append(plan["title"] + yr)
    out, seen = [], set()
    for q in cand:
        k = norm(q)
        if k and k not in seen: seen.add(k); out.append(q.strip())
    return out[:3]   # max 3 DMs per title (anti-spam)

def ep_matches(plan, n, ep, loose=False):
    s_num = int(plan.get("season") or 1); e_num = int(ep)
    if re.search(rf"\bs0?{s_num}\s*(?:e|ep|episode)\s*0?{e_num}\b", n): return True
    if re.search(rf"\bseason\s*0?{s_num}\b.*\b(?:e|ep|episode)\s*0?{e_num}\b", n): return True
    if ep_tag(plan, ep).lower() in n.replace(" ", ""): return True
    if loose and re.search(rf"\b(?:e|ep|episode)\s*0?{e_num}\b", n): return True
    return False

def matches(plan, name, ep, loose=False):
    n = norm(name)
    base_title = re.sub(r"\s+", " ", EP_IN_TITLE_RE.sub(" ", clean_title(plan["title"]))).strip() or plan["title"]
    toks = norm(base_title).split()
    if loose:    # drop filler words (chapter/part/the/movie...) so "John Wick 3 Parabellum" still matches "...Chapter 3..."
        toks = [t for t in norm(NOISE.sub(" ", base_title)).split()] or toks
    if not all(t in n.split() or t in n for t in toks): return False
    if plan.get("year") and plan["content_type"] == "movie":
        y = int(plan["year"])
        yrs = [int(x) for x in YEAR_RE.findall(n)]
        if loose:
            if yrs and not any(abs(x - y) <= 1 for x in yrs): return False
        else:
            if str(y) not in n: return False
    if ep is not None and not ep_matches(plan, n, ep, loose=loose): return False
    return True

def rank(line, year=None):
    has_q = 1 if QRE.search(line) else 0
    res = 2160 if re.search(r"2160p|4k|uhd", line, re.I) else (1080 if re.search(r"1080p", line, re.I) else 0)
    codec = 0 if re.search(r"\bav1\b", line, re.I) else 1
    m = re.search(r"(\d+(?:\.\d+)?)\s*(GB|MB)", line, re.I)
    sz = int(float(m.group(1)) * (1024 ** 3 if m.group(2).upper() == "GB" else 1024 ** 2)) if m else 0
    yr_hit = 1 if (year and str(year) in line) else 0
    pref_sz = 1 if (not sz or sz <= MAX_PREF) else 0
    eng_hit = 1 if ENG_TAG.search(line) else 0
    return (has_q, eng_hit, yr_hit, res, codec, pref_sz, sz), sz

HINDI_ONLY = re.compile(r"\b(hindi|hin|tamil|tam|telugu|tel|malayalam|kannada|punjabi|bengali|bhojpuri|urdu)\b", re.I)
ENG_TAG = re.compile(r"\b(eng|english|dual|dub|dubbed|multi)\b", re.I)
NEED_ENG = os.environ.get("NEED_ENG_TAG", "1") == "1"   # anime: Japanese-only files are useless (English only rule)

def _is_hindi_only(text):
    t = text or ""
    return bool(HINDI_ONLY.search(t)) and not bool(ENG_TAG.search(t))

NAV_BTN = re.compile(r"^(?:next|back|prev|previous|pages?\b|send\s*all|language|quality|season|episode|year|close|cancel|help|home|backup|join|updates|how\s*to)", re.I)

def _result_links(m):
    """Extract (line, action) pairs from start= TextUrl/URL buttons OR Kakashi-style inline callback file buttons."""
    out = []
    sg = add_surrogate(m.message or "")
    for e in (m.entities or []):
        if isinstance(e, types.MessageEntityTextUrl) and "start=" in (e.url or ""):
            ls = sg.rfind("\n", 0, e.offset) + 1
            le = sg.find("\n", e.offset)
            le = len(sg) if le < 0 else le
            out.append((del_surrogate(sg[ls:le]), ("url", e.url)))
    for ri, row in enumerate(m.buttons or []):
        for ci, bt in enumerate(row):
            txt = (getattr(bt, "text", "") or "").strip()
            u = getattr(bt, "url", None) or ""
            if "start=" in u:
                out.append((txt, ("url", u)))
            elif getattr(bt, "data", None) and txt and not NAV_BTN.match(re.sub(r"^[^\w]+", "", txt)):
                if re.search(r"\d+(?:\.\d+)?\s*(?:GB|MB)|\b(?:mkv|mp4|1080p|2160p|4k)\b", txt, re.I):
                    out.append((txt, ("cb", (ri, ci))))
    return out

def _is_searching(m):
    t = norm(m.message or "")
    return t.startswith("searching") or "searching for" in t

def _is_not_found(m):
    t = norm(m.message or "")
    return any(p in t for p in ("not found", "no results", "couldn t find", "could not find", "not available", "check spelling", "no files", "sorry"))

async def from_vault(c, vault, plan, ep, state):
    key = norm(plan["title"]) + "|" + str(plan.get("year") or "") + "|" + (ep_tag(plan, ep) if ep is not None else "")
    if state.get("vault_ver") != 2:
        state["vault_index"] = {}
        state["vault_ver"] = 2
    idx = state.setdefault("vault_index", {})
    eng_ids = set(state.get("vault_eng_ids") or [])
    if key in idx and idx[key] in eng_ids and idx[key] not in set(state.get("vault_noeng") or []):
        return idx[key], key
    # whole vault (not just the newest 300). A file already in the vault is ALWAYS used before asking the bot:
    # English-tagged/verified first, then any untagged non-Hindi file (original-language releases carry no "English" tag).
    # Only files proven to have no English audio and no English subtitles (vault_noeng) are skipped.
    bad = set(state.get("vault_noeng") or []); second = None
    async for m in c.iter_messages(vault, limit=None):
        i = vinfo(m)
        if not i or m.id in bad: continue
        lbl = i["name"] + " " + i["caption"]
        if _is_hindi_only(lbl): continue
        if not matches(plan, lbl, ep, loose=True): continue
        if m.id in eng_ids or ENG_TAG.search(lbl):
            idx[key] = m.id; return m.id, key
        if second is None: second = m.id
    if second is not None:
        idx[key] = second; return second, key
    return None, key

async def ask_bot(c, bot, q, plan, ep, state, loose):
    """One DM to the filter bot; waits for actual start= result links (ignores 'Searching...' placeholders)."""
    last = await c.get_messages(bot, limit=1); base = last[0].id if last else 0
    await asyncio.sleep(random.uniform(5, 12))
    await flood(lambda: c.send_message(bot, q)); state["dms"] += 1; log("B:dm")
    reply = None; end = time.time() + 90
    searching_at = None; not_found_at = None; other_at = None
    while time.time() < end and reply is None:
        await asyncio.sleep(4)
        async for m in c.iter_messages(bot, min_id=base, limit=15):
            if m.out: continue
            if _result_links(m):
                reply = m; break
            if _is_not_found(m):
                not_found_at = not_found_at or time.time()
            elif _is_searching(m):
                searching_at = searching_at or time.time()
            else:
                other_at = other_at or time.time()
        if reply is None:
            now = time.time()
            if not_found_at and now - not_found_at > 8: break
            if searching_at and now - searching_at > 40: break
            if other_at and not searching_at and now - other_at > 20: break
    if reply is None:
        log("B:notfound" if not_found_at else "B:noreply")
        return None
    min_sz = MIN_EP if ep is not None else MIN_MOVIE
    cands, fallback = [], []
    rej = []   # coded reasons only (no titles) so a 0-result reply can be diagnosed
    links = _result_links(reply)
    for line, action in links:
        qt = (re.search(r"2160p|4k|uhd|1080p|720p|480p", line, re.I) or [""])[0].lower()
        if BAD.search(line): rej.append(("bad", qt, BAD.search(line).group(0).lower())); continue
        if _is_hindi_only(line): rej.append(("hin", qt)); continue
        if not matches(plan, line, ep, loose): rej.append(("nomatch", qt)); continue
        k, sz = rank(line, plan.get("year"))
        if NEED_ENG and ep is not None and ENG_TAG.search(line): k = (1,) + tuple(k if isinstance(k, tuple) else (k,))   # dual/dub first
        elif NEED_ENG and ep is not None: k = (0,) + tuple(k if isinstance(k, tuple) else (k,))
        if sz and not (min_sz <= sz <= MAX): rej.append(("size", qt, round(sz / 1024 ** 3, 1))); continue
        if QRE.search(line): cands.append((k, line, action, reply))
        else: fallback.append((k, line, action, reply))   # bot truncates filenames at ~55 chars so '1080p' can be cut off
    cands.sort(key=lambda x: x[0], reverse=True)
    fallback.sort(key=lambda x: x[0], reverse=True)
    pool = cands + fallback
    note(stage="fetch", bot_lines=len(cands), fallback_lines=len(fallback), loose=loose, links=len(links), rej=rej[:25])
    if not pool: log("B:c0"); return None
    return pool[:6]


LANG_NON_EN = re.compile(r"\b(hin|hindi|tam|tamil|tel|telugu|mal|kan|ben|urd|mar|guj|pan|jpn|ja|japanese|kor|ko|spa|es|fre|fra|fr|ger|deu|de|ita|it|rus|ru|chi|zho|zh|por|pt|ara|tha|ind|vie|tur|pol)\b", re.I)
LANG_EN = re.compile(r"\b(eng|en|english)\b", re.I)

async def _lang_check(c, msg):
    """Userbot-side language check right when the bot sends a file: reads only the first few MB
    (MKV/MP4 headers hold the track list), never the whole file.
    'eng' = English audio or English subtitles inside; 'no' = every track tagged with another language; 'unk' = untagged."""
    import subprocess, json as _j
    tmp = "lang_head.bin"
    try:
        with open(tmp, "wb") as fh:
            n = 0
            async for ch in c.iter_download(msg.media, request_size=512 * 1024):
                fh.write(ch); n += len(ch)
                if n >= 8 * 1024 * 1024: break
        out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", tmp], capture_output=True, text=True, timeout=60).stdout
        ss = _j.loads(out or "{}").get("streams") or []
    except Exception:
        ss = []
    finally:
        try: os.remove(tmp)
        except OSError: pass
    def tag(s): return ((s.get("tags") or {}).get("language", "") + " " + (s.get("tags") or {}).get("title", "")).lower()
    auds = [tag(s) for s in ss if s.get("codec_type") == "audio"]
    subs = [tag(s) for s in ss if s.get("codec_type") == "subtitle"]
    if any(LANG_EN.search(t) for t in auds + subs): return "eng"
    if auds and all(LANG_NON_EN.search(t) for t in auds): return "no"
    nm = ((getattr(getattr(msg, "file", None), "name", "") or "") + " " + (msg.message or "")).replace(".", " ").replace("_", " ")
    if re.search(r"\b(hindi|hin|tamil|telugu|malayalam|kannada|bengali|marathi|punjabi|urdu)\b", nm, re.I) and not re.search(r"\b(eng|english|multi|dual)\b", nm, re.I):
        return "no"                              # Hindi/other-language-only release: blocked for good
    return "unk"

async def from_bot(c, vault, plan, ep, state):
    # Strictly use Kakashi (PRIMARY_BOT) when configured; never fall back to old Hindi bot
    src_bots = PRIMARY_BOT if PRIMARY_BOT.strip() else BOT
    bots = [b.strip() for b in src_bots.split(",") if b.strip()]
    # cooldown ledger: a title the bot could not give us is NOT asked again for 3 days (stops repeat requests)
    akey = norm(plan["title"]) + "|" + str(plan.get("year") or "") + "|" + (ep_tag(plan, ep) if ep is not None else "")
    asked = state.setdefault("asked", {}); today = datetime.date.today()
    last = asked.get(akey)
    if last and (today - datetime.date.fromisoformat(last)).days < 3 and not os.environ.get("ONLY_TITLE") and not os.environ.get("PLAN_RUN"):   # manual + plan runs skip cooldown
        log("B:cool"); return None
    for bname in bots:
        res = await _from_one_bot(c, vault, plan, ep, state, bname)
        if res: asked.pop(akey, None); return res
        if state.get("_hit_cap"): return None
    asked[akey] = today.isoformat()
    if len(asked) > 2000: state["asked"] = dict(sorted(asked.items(), key=lambda kv: kv[1])[-2000:])
    return None

async def _from_one_bot(c, vault, plan, ep, state, bname):
    if state["dms"] >= DM_MAX:
        state["_hit_cap"] = True; log("B:cap"); return None
    try:
        bot = await c.get_entity(bname)
    except Exception:
        log("B:nobot"); return None
    cands = None
    for i, q in enumerate(query_variants(plan, ep)):
        if state["dms"] >= DM_MAX:
            state["_hit_cap"] = True; log("B:cap"); break
        if i: log(f"B:retry{i}"); await asyncio.sleep(random.uniform(25, 50))     # polite gap between tries
        note(stage="fetch", query=q)                                               # encrypted report only
        cands = await ask_bot(c, bot, q, plan, ep, state, loose=i > 0)
        if cands: break
    if not cands: return None
    msg = None; best_hd = None
    for _, line, action, reply_msg in cands[:3]:   # max 3 file requests per title
        note(stage="fetch", pick=line)
        last2 = await c.get_messages(bot, limit=1); base2 = max(reply_msg.id, last2[0].id if last2 else 0)
        await asyncio.sleep(random.uniform(5, 12))
        kind, val = action
        if kind == "url":
            m_pay = re.search(r"start=([\w-]+)", val)
            if not m_pay: continue
            await flood(lambda: c.send_message(bot, "/start " + m_pay.group(1))); log("B:st")
        else:
            ri, ci = val
            try:
                res = await flood(lambda: reply_msg.click(ri, ci)); log("B:cb")
                ru = getattr(res, "url", None) or ""
                if "start=" in ru:
                    m_pay = re.search(r"start=([\w-]+)", ru)
                    if m_pay:
                        await asyncio.sleep(random.uniform(3, 7))
                        await flood(lambda: c.send_message(bot, "/start " + m_pay.group(1))); log("B:st")
            except Exception:
                log("B:cbx"); continue
        end = time.time() + 120; got = None
        while time.time() < end and got is None:
            await asyncio.sleep(5)
            async for m in c.iter_messages(bot, min_id=base2, limit=10):
                if not m.out and vinfo(m): got = m; break
        if got is None: log("B:nofile"); continue
        vi = vinfo(got)
        if _is_1080_ok(vi):
            lc = await _lang_check(c, got); log(f"B:lang:{lc}")
            if lc == "no":                       # no English audio and no English subtitles: try the next file, never store it
                note(stage="fetch", rejected_noeng=vi.get("name")); continue
            msg = got; break
        log("B:lowres"); note(stage="fetch", rejected_lowres={"w": vi.get("w"), "h": vi.get("h")})
    if msg is None: return None
    await nap()
    try:
        r = await flood(lambda: c.forward_messages(vault, msg)); log("F:ok")
        return (r[0] if isinstance(r, list) else r).id
    except ChatForwardsRestrictedError:
        log("F:x"); path = await msg.download_media(file="dl_tmp.bin"); log("D:ok"); await nap()
        r = await flood(lambda: c.send_file(vault, path, supports_streaming=True, caption=""))
        os.remove(path); log("U:ok"); return r.id

