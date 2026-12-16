"""Render one channel Short from a tg-dialogue exchange.
Style: punchline cold-open (first ~1.6 s), then the full exchange; savage hook line on top; big word-by-word
highlighted captions; song soft under dialogue that rises right after the punchline; clean loop cut at the end.
Usage: python scripts/tg_edit.py <manifest.json> <index> <clip.mp4> <song.mp3> <out.mp4>"""
import os, re, sys, json, random, subprocess, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_DIR = os.path.join(ROOT, "fonts")
W, H = 1080, 1920

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qa

def sh(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode: raise RuntimeError(r.stderr[-600:])
    return r.stdout

def dur(p): return float(sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p]).strip())

def gemini(prompt):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from tg_common import gemini_json
    try: return gemini_json(prompt, 0.9, 120)
    except Exception: return {}

def savage_hook(item):
    if item.get("from_plan") and len(str(item.get("hook","")).split()) >= 3: return item["hook"].strip()   # written by Gemini/Grok app plan
    talk = " / ".join(l["t"] for l in item["lines"])
    r = gemini(f"""Write the on-screen hook for a viral YouTube Short of this scene from "{item['title']}".
Dialogue: {talk}
Rules: ONE savage, bold English sentence, 8-14 words, that makes viewers stop scrolling (flex, threat, roast, shock or
curiosity). No spoilers of the punchline, no emojis, no hashtags, no quotes, no movie name. Return JSON {{"hook": "..."}}""")
    h = (r.get("hook") or item.get("hook") or "").strip().strip('"')
    return h if len(h.split()) >= 6 else (item.get("hook") or h)

def ass_time(t):
    t = max(0, t); h = int(t // 3600); m = int(t % 3600 // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"

def esc(t): return t.replace("\\", "").replace("{", "(").replace("}", ")")

def wrap(text, n=22):
    out, cur = [], ""
    for w in text.split():
        if len(cur) + len(w) + 1 > n and cur: out.append(cur); cur = w
        else: cur = (cur + " " + w).strip()
    if cur: out.append(cur)
    return "\\N".join(out)

def build_ass(hook, words, total, path, cap_y=None):
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hook,Anton,78,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,1,0,1,6,2,8,60,60,250,1
Style: Cap,Anton,96,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,1,0,1,7,3,2,60,60,520,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = [f"Dialogue: 1,{ass_time(0)},{ass_time(total)},Hook,,0,0,0,,{{\\fad(150,0)}}{wrap(esc(hook.upper()), 20)}"]
    chunks, cur = [], []
    for w in words:                      # groups of up to 3 words, split on sentence ends / pauses
        if cur and (len(cur) == 3 or w["s"] - cur[-1]["e"] > 0.45 or re.search(r"[.!?]$", cur[-1]["w"])):
            chunks.append(cur); cur = []
        cur.append(w)
    if cur: chunks.append(cur)
    for ci, ch in enumerate(chunks):
        nxt = chunks[ci + 1][0]["s"] if ci + 1 < len(chunks) else total
        for j, w in enumerate(ch):
            st = w["s"]; en = ch[j + 1]["s"] if j + 1 < len(ch) else min(w["e"] + 0.25, nxt)
            txt = " ".join(("{\\c&H00F5FF&\\fscx108\\fscy108}" + esc(x["w"].upper()) + "{\\c&HFFFFFF&\\fscx100\\fscy100}") if k == j else esc(x["w"].upper())
                           for k, x in enumerate(ch))
            pos = f"{{\\an5\\pos({W // 2},{cap_y})}}" if cap_y else ""      # inside the picture, off the faces (BiBi Dec 15)
            ev.append(f"Dialogue: 0,{ass_time(st)},{ass_time(en)},Cap,,0,0,0,,{pos}{txt}")
    open(path, "w").write(head + "\n".join(ev) + "\n")

NEON = ["&H00FFD000&", "&H003C3CFF&", "&H00B469FF&", "&H0000F0FF&", "&H00FF6AB0&", "&H0050FF7A&"]   # ASS BGR: cyan red pink yellow purple green

def fg_box(clip, top_bar=False):
    """Where the full landscape picture sits on the 1080x1920 frame: (top, height). Captions live inside it (BiBi Dec 15)."""
    w, h = [int(x) for x in sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", clip]).strip().split(",")[:2]]
    fh = int(round(1080 * h / w / 2) * 2); top = (H - fh) // 2 + (60 if top_bar else -40)
    return top, fh

def build_ass_pov(pov, words, total, path, ed, box=(656, 608), clip=None):
    """dialogue_pov (ref: The Fable edit): POV text in a white top bar, captions near the faces, 2-3 words at a time,
    every chunk its own neon glow colour, current word filled with that colour."""
    top, fh = box
    cap_y = qa.cap_y(clip, top, fh, "anime") if clip else top + fh - 70   # lower strip of the picture, moved if faces sit there
    bar_h = 190
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Pov,Anton,66,&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,1,0,1,0,0,5,50,50,0,1
Style: Glow,Anton,62,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,&H00000000,0,0,0,0,100,100,2,0,1,6,0,5,70,70,0,1
Style: Cap,Anton,62,&H00FFFFFF,&H00FFFFFF,&H00101010,&H00000000,0,0,0,0,100,100,2,0,1,2,0,5,70,70,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    if pov: ev.append(f"Dialogue: 3,{ass_time(0)},{ass_time(total)},Pov,,0,0,0,,{{\\pos({W // 2},{top - bar_h // 2})}}{wrap(esc(pov.upper()), 30)}")
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) == 3 or w["s"] - cur[-1]["e"] > 0.45 or re.search(r"[.!?,]$", cur[-1]["w"])):
            chunks.append(cur); cur = []
        cur.append(w)
    if cur: chunks.append(cur)
    pos = f"\\pos({W // 2},{cap_y})"
    for ci, ch in enumerate(chunks):
        col = NEON[ci % len(NEON)]
        nxt = chunks[ci + 1][0]["s"] if ci + 1 < len(chunks) else total
        for j, w in enumerate(ch):
            st = w["s"]; en = ch[j + 1]["s"] if j + 1 < len(ch) else min(w["e"] + 0.3, nxt)
            txt = " ".join(("{\\c" + col + "}" + esc(x["w"].upper()) + "{\\c&HFFFFFF&}") if k == j else esc(x["w"].upper())
                           for k, x in enumerate(ch))
            plain = " ".join(esc(x["w"].upper()) for x in ch)
            ev.append(f"Dialogue: 1,{ass_time(st)},{ass_time(en)},Glow,,0,0,0,,{{{pos}\\3c{col}\\blur9\\alpha&H40&}}{plain}")
            ev.append(f"Dialogue: 2,{ass_time(st)},{ass_time(en)},Cap,,0,0,0,,{{{pos}}}{txt}")
    open(path, "w").write(head + "\n".join(ev) + "\n")

def grade(ed):
    g = (ed.get("grade") or "").lower()
    if g == "night_blue": return ",colorbalance=bs=0.12:bm=0.06:rs=-0.05,eq=saturation=1.15:contrast=1.06"
    if g == "warm": return ",colorbalance=rs=0.06:rm=0.04:bs=-0.04,eq=saturation=1.08"
    return ",eq=saturation=1.06:contrast=1.03"

def frame(ed, top_bar=False):
    y = "(H-h)/2+60" if top_bar else "(H-h)/2-40"
    return ("[0:v]scale=1080:-2,setsar=1[src];[src]split=2[a][b];"
            f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=28:2,eq=brightness=-0.12[bg];"
            f"[b]scale=1080:-2{grade(ed)}[fg];[bg][fg]overlay=(W-w)/2:{y}")

def main_story(item, clip, song, out):
    """music_story: shots already cut on the beat by tg_source; song at full volume, original audio muted, no captions."""
    ed = item.get("edit") or {}; d = dur(clip); total = d
    v = frame(ed) + "[vert]"
    hook = (item.get("hook") or "").strip()
    if hook and ed.get("show_hook", True):
        ass = os.path.abspath(out + ".ass"); build_ass(hook, [], total, ass)
        v += f";[vert]subtitles='{ass}':fontsdir='{FONT_DIR}',format=yuv420p[vout]"
    else:
        v += ";[vert]format=yuv420p[vout]"
    v += f";[1:a]atrim=0:{total},asetpts=PTS-STARTPTS,afade=t=in:d=0.2,afade=t=out:st={total - 0.6}:d=0.6,loudnorm=I=-14:TP=-1.5[aout]"
    ss = ed.get("song_start")
    if ss in (None, "") and ed.get("ref_audio"):            # exact copy: same part of the song as the reference
        try:
            import refmatch as RM; ss, corr = RM.song_offset(song, ed["ref_audio"]); print(f"song_offset {ss} corr {corr}")
        except Exception as e: print("song_offset err", e); ss = None
    ss = str(ss if ss not in (None, "") else qa.drop(song, total, qa.peak(clip)))   # else drop lands on the strongest scene
    sh(["ffmpeg", "-y", "-v", "error", "-i", clip, "-ss", ss, "-i", song, "-filter_complex", v, "-map", "[vout]", "-map", "[aout]",
        "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-r", "30", "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", out])
    json.dump({"style": "music_story", "hook": hook, "seconds": round(total, 2), "title": item["title"], "shots": item.get("shots")},
              open(out + ".json", "w"), indent=1)
    print("OK", out)

def main_pov(item, clip, song, out):
    """dialogue_pov: whole scene with its real dialogue, POV top bar, neon word captions, song soft underneath."""
    ed = item.get("edit") or {}; d = dur(clip); tail = 0.8; total = d + tail
    words, off = [], 0.0                     # clip = the plan lines back to back; word times are per line
    for l in item["lines"]:
        words += [{"w": w["w"], "s": w["s"] + off, "e": w["e"] + off} for w in l["words"] if w["w"]]
        off += l["end"] - l["start"]
    pov = (ed.get("pov_text") or "").strip() if "pov_text" in ed else (item.get("hook") or "").strip()
    box = fg_box(clip, top_bar=bool(pov))
    ass = os.path.abspath(out + ".ass"); build_ass_pov(pov, words, total, ass, ed, box, clip)
    v = frame(ed, top_bar=bool(pov)) + "[vert]"
    if pov: v += f";[vert]drawbox=x=0:y={box[0] - 190}:w=iw:h=190:color=white:t=fill[vert2]"
    else: v += ";[vert]null[vert2]"
    v += f";[vert2]tpad=stop_mode=clone:stop_duration={tail},subtitles='{ass}':fontsdir='{FONT_DIR}',format=yuv420p[vout]"
    vol = max(0.2, float(ed.get("song_volume") or 0.2))   # song clearly heard from the first second
    v += (f";[1:a]atrim=0:{total + 0.5},asetpts=PTS-STARTPTS,volume='if(lt(t,1.0),0.5-0.3*t,if(lt(t,{d - 0.05}),{vol},0.85))':eval=frame,"
          f"afade=t=out:st={total - 0.35}:d=0.35[mus];[0:a]apad=pad_dur={tail},loudnorm=I=-14:TP=-1.5[dl];"
          "[dl][mus]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]")
    ss = str(ed.get("song_start") or qa.drop(song, total, d))   # drop hits when the song swells after the last line
    sh(["ffmpeg", "-y", "-v", "error", "-i", clip, "-ss", ss, "-i", song, "-filter_complex", v, "-map", "[vout]", "-map", "[aout]",
        "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-r", "30", "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", out])
    json.dump({"style": "dialogue_pov", "pov": pov, "seconds": round(total, 2), "title": item["title"], "lines": [l["t"] for l in item["lines"]]},
              open(out + ".json", "w"), indent=1)
    print("OK", out)

def main(man, idx, clip, song, out):
    item = json.load(open(man))[int(idx)]
    if item.get("style") == "music_story": return main_story(item, clip, song, out)
    if item.get("style") == "dialogue_pov": return main_pov(item, clip, song, out)
    lines = item["lines"]; clip_d = dur(clip)
    # line positions inside the clip (clip = lines concatenated)
    pos, t = [], 0.0
    for l in lines: pos.append(t); t += l["end"] - l["start"]
    pl_start = pos[-1]; pl_len = min(1.6, clip_d - pl_start)
    cold = len(lines) > 1 and pl_len >= 0.8
    tail = 1.2
    words = []
    off = pl_len if cold else 0.0
    if cold:   # cold open words = first words of punchline
        words += [{"w": w["w"], "s": w["s"], "e": min(w["e"], pl_len)} for w in lines[-1]["words"] if w["s"] < pl_len - 0.15]
    for l, p0 in zip(lines, pos):
        words += [{"w": w["w"], "s": w["s"] + p0 + off, "e": w["e"] + p0 + off} for w in l["words"] if w["w"]]
    main_d = clip_d + off; total = main_d + tail
    hook = savage_hook(item); print("HOOK:", hook)
    top, fh = fg_box(clip)
    ass = os.path.abspath(out + ".ass"); build_ass(hook, words, total, ass, qa.cap_y(clip, top, fh, "anime"))
    # video graph: [cold open punchline] + [full exchange] + [freeze tail], vertical with blurred fill
    v = ("[0:v]scale=1080:-2,setsar=1[src];"
         "[src]split=2[a][b];"
         f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=28:2,eq=brightness=-0.12[bg];"
         "[b]scale=1080:-2[fg];"   # whole landscape picture, nothing cut (BiBi Dec 15)
         "[bg][fg]overlay=(W-w)/2:(H-h)/2-40[vert]")
    parts = []
    if cold:
        v += f";[vert]split=2[v1][v2];[v1]trim={pl_start}:{pl_start + pl_len},setpts=PTS-STARTPTS[cv];[v2]setpts=PTS-STARTPTS[mv]"
        v += f";[0:a]asplit=2[a1][a2];[a1]atrim={pl_start}:{pl_start + pl_len},asetpts=PTS-STARTPTS[ca];[a2]asetpts=PTS-STARTPTS[ma]"
        v += ";[cv][ca][mv][ma]concat=n=2:v=1:a=1[cat][dlg]"
    else:
        v += ";[vert]null[cat];[0:a]anull[dlg]"
    v += f";[cat]tpad=stop_mode=clone:stop_duration={tail},subtitles='{ass}':fontsdir='{FONT_DIR}',format=yuv420p[vout]"
    # music: soft (-20 dB) under dialogue, rises to full right after the punchline, short fade at the very end
    v += (f";[1:a]atrim=0:{total + 0.5},asetpts=PTS-STARTPTS,"
          f"volume='if(lt(t,1.0),0.5-0.3*t,if(lt(t,{main_d - 0.05}),0.2,0.85))':eval=frame,afade=t=out:st={total - 0.35}:d=0.35[mus]"
          f";[dlg]apad=pad_dur={tail},loudnorm=I=-14:TP=-1.5[dl];[dl][mus]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]")
    ss = str(qa.drop(song, total, main_d))   # song drop right after the punchline
    sh(["ffmpeg", "-y", "-v", "error", "-i", clip, "-ss", ss, "-i", song, "-filter_complex", v, "-map", "[vout]", "-map", "[aout]",
        "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-r", "30", "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", out])
    json.dump({"hook": hook, "seconds": round(total, 2), "title": item["title"], "lines": [l["t"] for l in lines]},
              open(out + ".json", "w"), indent=1)
    print("OK", out)

if __name__ == "__main__":
    main(*sys.argv[1:6])
