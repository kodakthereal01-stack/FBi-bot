"""Runs the Discord bot and the web dashboard in one process, sharing one database."""
import asyncio
import os

from aiohttp import web
from dotenv import load_dotenv

import demo
from bot import Bot
from core import Core
from db import DB
from web import Site


async def main():
    load_dotenv()
    token, guild = os.getenv("TGF_DISCORD_TOKEN"), os.getenv("TGF_GUILD_ID", "")
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN")
    public_url = os.getenv("PUBLIC_URL") or (f"https://{domain}" if domain else "")
    # Demo mode shows made-up data in memory. It can never run next to a real bot token.
    is_demo = os.getenv("TGF_DEMO") == "1" and not token
    if is_demo:
        core = Core(DB(":memory:"), demo.FakeGateway(), dm_delay=0)
        await demo.seed(core)
        bot = None
    else:
        core = Core(DB())
        bot = Bot(core, int(guild or 0), public_url) if token and guild.isdigit() else None
        if not bot:
            from demo import FakeGateway

            class Offline(FakeGateway):
                def __init__(self):
                    super().__init__()
                    self.people, self.role_list = {}, []

                def is_owner(self, uid):
                    return False
            core.gw = Offline()
            print("Bot not started: set TGF_DISCORD_TOKEN and TGF_GUILD_ID.")

    site = Site(core, is_demo, public_url, os.getenv("TGF_CLIENT_ID", ""), os.getenv("TGF_CLIENT_SECRET", ""))
    runner = web.AppRunner(site.app())
    await runner.setup()
    port = int(os.getenv("PORT", 8080))
    await web.TCPSite(runner, "0.0.0.0", port).start()
    print(f"Dashboard on port {port}" + (" (demo)" if is_demo else ""))
    if bot:
        async with bot:
            await bot.start(token)
    else:
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
