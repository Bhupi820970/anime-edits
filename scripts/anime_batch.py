"""Render every new clip from release tg-dialogue (downloaded into dl/) into anime Shorts in out/. Coded logs only."""
import glob, json, os, random, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drive_scripts, qa
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEDGER = os.path.join(ROOT, "config", "anime_rendered.json")
done = json.load(open(LEDGER)) if os.path.exists(LEDGER) else []
songs = sorted(glob.glob(os.path.join(ROOT, "music", "*.mp3")))
os.makedirs("out", exist_ok=True)
TG = bool(os.environ.get("TG_SESSION"))
def song_for(it, k):
    """Plan song first ({"genre","title"} or a title string), from this repo's Telegram Songs group, then Common Songs, then music/."""
    sg = it.get("song") or {}; ed = it.get("edit") or {}
    if isinstance(sg, str): sg = {"title": sg}
    genre = sg.get("genre") or ed.get("genre") or ("Phonk" if it.get("style") == "dialogue_pov" else "Slowed" if it.get("style") == "music_story" else "")
    if TG:
        f = f"song_{k}.mp3"
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "tg_songs.py"), "pick", f, genre, sg.get("title", "")])
        if r.returncode == 0 and os.path.exists(f): return f
    return random.choice(songs)
def post_final(path, it):
    if TG: subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "tg_songs.py"), "final", path, it.get("title", "")])
limit = int(os.environ.get("COUNT", "3")); n = 0
for man in sorted(glob.glob("dl/*.json")):            # publish pending ids so Gemini/Grok app can write top lines in Drive
    for it in json.load(open(man)):
        if it.get("file") and it["file"] not in done:
            drive_scripts.request(os.path.splitext(it["file"])[0], {"movie": it.get("title", ""), "dialogue": [l.get("t", "") for l in it.get("lines", [])]})
for man in sorted(glob.glob("dl/*.json")):
    for i, it in enumerate(json.load(open(man))):
        clip = os.path.join("dl", it.get("file", ""))
        if n >= limit or it.get("file") in done or not os.path.exists(clip): continue
        out = f"out/anime-{len(done)+1:04d}.mp4"
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "tg_edit.py"), man, str(i), clip, song_for(it, n), out])
        if r.returncode == 0:                                   # quality gate: never post a bad edit (BiBi Dec 16)
            bad = qa.check(out, float(os.environ.get("MIN_SEC", "15")))
            if bad == ["silent"] and songs:                     # song problem only: make it again with another song
                r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "tg_edit.py"), man, str(i), clip, random.choice(songs), out])
                bad = qa.check(out) if r.returncode == 0 else ["fail"]
            if bad:
                print("L:qa", ",".join(bad), flush=True)
                for f in (out, out + ".json", out + ".ass"):
                    if os.path.exists(f): os.remove(f)
                done.append(it["file"]); continue               # bad source: ledgered so it is never retried
        print({0: "L:ok", 3: "L:rej"}.get(r.returncode, "L:fail"), flush=True)
        if r.returncode in (0, 3): drive_scripts.done(os.path.splitext(it["file"])[0])
        if r.returncode == 0: done.append(it["file"]); n += 1; post_final(out, it)
        elif r.returncode == 3: done.append(it["file"])   # not romantic: never retry
json.dump(done, open(LEDGER, "w"), indent=1)
print("L:made", n)
