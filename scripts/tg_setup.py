"""Create this channel's own private Telegram Vault + Data channels once and save their ids as repo secrets.
Never touches any other channel. Coded logs only."""
import asyncio, json, os, subprocess
from telethon import TelegramClient, functions
from telethon.sessions import StringSession
CFG = json.load(open("config/channel.json"))
async def main():
    c = TelegramClient(StringSession(os.environ["TG_SESSION"]), int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"])
    await c.connect()
    have = {d.name: d.id for d in await c.get_dialogs() if d.is_channel}
    for key, name in (("VAULT_ID", CFG["vault"]), ("DATA_ID", CFG["data"])):
        if name in have: cid = have[name]; print(f"S:{key}:exists")
        else:
            r = await c(functions.channels.CreateChannelRequest(title=name, about=CFG["about"], megagroup=False))
            cid = int(f"-100{r.chats[0].id}"); print(f"S:{key}:new")
        subprocess.run(["gh", "secret", "set", key, "-R", os.environ["GITHUB_REPOSITORY"], "--body", str(cid)], check=True)
    await c.disconnect()
asyncio.run(main())
