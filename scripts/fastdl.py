"""Parallel Telegram download: N byte-range streams at once on one client (several times faster than download_media)."""
import asyncio, os
CH = 1024 * 1024

async def fast_download(c, msg, path, parts=8):
    try: return await _fast(c, msg, path, parts)
    except Exception as e:
        print("D:fastx", flush=True); await msg.download_media(file=path); return path   # safe fallback

async def _fast(c, msg, path, parts):
    size = getattr(getattr(msg, "file", None), "size", 0) or 0
    if size < 64 * CH:                                      # small file: normal download is fine
        await msg.download_media(file=path); return path
    with open(path, "wb") as f: f.truncate(size)
    n_ch = (size + CH - 1) // CH; per = (n_ch + parts - 1) // parts
    async def part(k):
        first = k * per; cnt = min(per, n_ch - first)
        if cnt <= 0: return
        for attempt in range(4):
            try:
                pos = first * CH
                with open(path, "r+b") as f:
                    f.seek(pos)
                    async for chunk in c.iter_download(msg.media, offset=pos, request_size=CH, limit=cnt):
                        f.write(chunk)
                return
            except Exception:
                if attempt == 3: raise
                await asyncio.sleep(3 + attempt * 5)
    await asyncio.gather(*(part(k) for k in range(parts)))
    if os.path.getsize(path) != size: raise RuntimeError("fastdl size")
    return path
