"""Songs live in Telegram (BiBi Dec 15): "<PREFIX> Songs" forum group, one topic per genre, plus shared "Common Songs".
  add:  python tg_songs.py add <dir>      posts every <Genre>__<Title>.mp3 into its genre topic (skips ones already there);
                                          COMMON=1 also posts into Common Songs
  final: python tg_songs.py final <video.mp4> [caption]   posts a finished edit into "<PREFIX> Final 4K"
  pick: python tg_songs.py pick <out.mp3> [genre] [title words]
        exact title match first, else a random song of that genre from this repo's group, then Common Songs.
        Exit 2 when nothing found (caller then uses the local music/ folder). Coded logs only."""
import asyncio, glob, os, random, re, sys
from telethon import TelegramClient, functions
from telethon.sessions import StringSession
P = os.environ.get("PREFIX", "")

def norm(t): return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()

async def group(c, name):
    for d in await c.get_dialogs():
        if d.is_channel and d.name == name: return d.entity
    return None

async def topics(c, g):
    r = await c(functions.messages.GetForumTopicsRequest(peer=g, offset_date=None, offset_id=0, offset_topic=0, limit=100))
    return {t.title.lower(): t.id for t in r.topics if getattr(t, "title", None)}

async def songs_in(c, g, tid):
    out = []
    async for m in c.iter_messages(g, reply_to=tid, limit=500):
        if m.audio or (m.document and (m.file.mime_type or "").startswith("audio")): out.append(m)
    return out

async def add(c, d):
    targets = [f"{P} Songs"] + (["Common Songs"] if os.environ.get("COMMON") == "1" else [])
    for name in targets:
        g = await group(c, name)
        if not g: print("SG:nogroup"); continue
        tp = await topics(c, g)
        for f in sorted(glob.glob(os.path.join(d, "*__*.mp3"))):
            genre, title = os.path.basename(f)[:-4].split("__", 1); title = title.replace("_", " ")
            tid = tp.get(genre.lower())
            if not tid: print("SG:notopic"); continue
            have = {norm(m.message) for m in await songs_in(c, g, tid)}
            if norm(title) in have: print("SG:have"); continue
            await c.send_file(g, f, reply_to=tid, caption=title, attributes=None); print("SG:add")
            await asyncio.sleep(2)

async def pick(c, out, genre="", words=""):
    pools = []
    for name in (f"{P} Songs", "Common Songs"):
        g = await group(c, name)
        if not g: continue
        tp = await topics(c, g); allm, gm = [], []
        for t, tid in tp.items():
            ms = await songs_in(c, g, tid); allm += ms
            if t == genre.lower(): gm += ms
        pools.append((allm, gm))
    w = norm(words)
    if w:                                                   # the exact song the plan asked for, anywhere
        for allm, _ in pools:
            hit = [m for m in allm if w in norm(m.message)]
            if hit: await c.download_media(hit[0], out); print("SG:pickx"); return 0
    for allm, gm in pools:                                  # else a song of that mood
        pool = gm or ([] if genre else allm)
        if pool: await c.download_media(random.choice(pool), out); print("SG:pickr"); return 0
    print("SG:none"); return 2

async def main():
    c = TelegramClient(StringSession(os.environ["TG_SESSION"]), int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"])
    await c.connect()
    try:
        if sys.argv[1] == "add": await add(c, sys.argv[2]); return 0
        if sys.argv[1] == "final":                          # finished edit -> "<PREFIX> Final 4K" channel
            g = await group(c, f"{P} Final 4K")
            if not g: print("SG:nofinal"); return 2
            await c.send_file(g, sys.argv[2], caption=(sys.argv[3] if len(sys.argv) > 3 else ""), supports_streaming=True); print("SG:final"); return 0
        return await pick(c, sys.argv[2], *(sys.argv[3:5]))
    finally: await c.disconnect()

if __name__ == "__main__": sys.exit(asyncio.run(main()))
