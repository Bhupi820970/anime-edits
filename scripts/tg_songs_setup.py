"""Create this repo's own Telegram song + output homes once (BiBi Dec 15):
  "<PREFIX> Songs"  private forum group, one topic per genre (code picks the song for the video mood from here)
  "Common Songs"    shared forum group, same genres (fallback for every repo); made only if missing
  "<PREFIX> Final 4K" private channel: every finished edit is posted here
Code finds them by exact name at run time (same account), so no ids are stored anywhere. Second admin added if ADMIN_USER is set. Coded logs only."""
import asyncio, os, random
from telethon import TelegramClient, functions
from telethon.sessions import StringSession
from telethon.tl.types import ChatAdminRights
GENRES = ["Phonk", "Slowed", "Sad", "Romantic", "Epic", "Hype", "Chill", "Dark"]
P = os.environ["PREFIX"]

async def ensure(c, have, name, forum):
    if name in have: print("S:exists"); return have[name]
    r = await c(functions.channels.CreateChannelRequest(title=name, about="private", megagroup=forum or None, broadcast=None if forum else True, forum=forum or None))
    ch = r.chats[0]; print("S:new")
    if forum:
        for g in GENRES:
            await c(functions.messages.CreateForumTopicRequest(peer=ch, title=g, random_id=random.getrandbits(63)))
            await asyncio.sleep(1.5)
    return ch

async def main():
    c = TelegramClient(StringSession(os.environ["TG_SESSION"]), int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"])
    await c.connect()
    have = {d.name: d.entity for d in await c.get_dialogs() if d.is_channel}
    out = {"SONGS_ID": await ensure(c, have, f"{P} Songs", True),
           "COMMON_SONGS_ID": await ensure(c, have, "Common Songs", True),
           "FINAL_ID": await ensure(c, have, f"{P} Final 4K", False)}
    adm = os.environ.get("ADMIN_USER", "").strip().lstrip("@")
    rights = ChatAdminRights(change_info=True, post_messages=True, edit_messages=True, delete_messages=True, ban_users=True,
                             invite_users=True, pin_messages=True, add_admins=True, manage_call=True, other=True, manage_topics=True)
    for key, ch in out.items():
        if adm and getattr(ch, "creator", True):
            try: await c(functions.channels.EditAdminRequest(channel=ch, user_id=adm, admin_rights=rights, rank="admin2")); print("AD:ok")
            except Exception as e: print("AD:x:" + type(e).__name__)
    await c.disconnect()
asyncio.run(main())
