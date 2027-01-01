"""Try the website without Discord: `python devweb.py` shows it with a made-up server. Nothing is posted."""
import asyncio
import os
import tempfile

os.environ["RAILWAY_VOLUME_MOUNT_PATH"] = os.getenv("DEMO_DATA") or tempfile.mkdtemp(prefix="demo-")
os.environ.setdefault("DASHBOARD_URL", "http://localhost:8080")

import discord  # noqa: E402

import bot as app  # noqa: E402
import web  # noqa: E402

GUILD, USER = 900000000000000001, 900000000000000002


class Role:
    def __init__(self, guild, nr, name, color=0, position=1, managed=False):
        self.guild, self.id, self.name, self.position, self.managed = guild, nr, name, position, managed
        self.color, self.hoist, self.mentionable = discord.Colour(color), False, False
        self.permissions, self.mention = discord.Permissions.none(), f"<@&{nr}>"

    def is_default(self):
        return self.position == 0

    def is_assignable(self):
        return self < self.guild.me.top_role and not self.managed

    def __lt__(self, other):
        return self.position < other.position

    async def edit(self, name, colour, hoist, mentionable, reason):
        self.name, self.color, self.hoist, self.mentionable = name, colour, hoist, mentionable

    async def delete(self, reason):
        self.guild.roles.remove(self)


class Channel:
    def __init__(self, nr, name):
        self.id, self.name = nr, name

    async def send(self, **kwargs):
        print(f"[demo] would post in #{self.name}: content={kwargs.get('content')!r}")

    async def create_invite(self, **kwargs):
        return type("Invite", (), {"url": "https://discord.gg/demo-invite"})


class Member:
    def __init__(self, guild):
        self.id, self.guild, self.top_role = USER, guild, Role(guild, 1, "Owner", position=100)
        self.guild_permissions = discord.Permissions.all()


class Guild:
    id, name, icon, owner_id = GUILD, "FBI Roleplay (demo)", None, USER

    def __init__(self):
        names = [("Director", 0xE74C3C), ("Deputy Director", 0xE67E22), ("Supervisory Agent", 0xF1C40F),
                 ("Senior Special Agent", 0x2ECC71), ("Special Agent", 0x1ABC9C), ("Probationary Agent", 0x3498DB),
                 ("Cadet", 0x9B59B6), ("On Duty", 0x57F287), ("Certified FBI", 0x5865F2), ("Command", 0xEB459E),
                 ("Agent", 0x607D8B), ("SWAT", 0x95A5A6), ("HRT", 0x11806A), ("Training Staff", 0x206694),
                 ("Internal Affairs", 0x992D22), ("Deployment Ping", 0x7289DA), ("Civilian", 0)]
        self.roles = [Role(self, GUILD, "@everyone", position=0)]
        self.roles += [Role(self, GUILD + 100 + n, name, c, 40 - n) for n, (name, c) in enumerate(names)]
        self.member = Member(self)
        self.me = type("Me", (), {"top_role": Role(self, 2, "Bot", position=50)})()
        channels = ["announcements", "general", "tickets-here", "shift-log", "loa", "promotions", "applications"]
        self.text_channels = [Channel(GUILD + 500 + n, name) for n, name in enumerate(channels)]
        self.categories = [Channel(GUILD + 600, "Tickets")]

    def get_role(self, nr):
        return next((r for r in self.roles if r.id == nr), None)

    def get_channel(self, nr):
        return next((c for c in self.text_channels + self.categories if c.id == nr), None)

    def get_member(self, nr):
        return self.member if nr == USER else None

    async def create_role(self, name, colour, hoist, mentionable, permissions, reason):
        role = Role(self, max(r.id for r in self.roles) + 1, name, colour.value, 1)
        role.hoist, role.mentionable = hoist, mentionable
        self.roles.append(role)


async def main():
    guild = Guild()
    bot = app.make_bot()
    bot.add_commands()
    bot.get_guild = lambda nr: guild
    await web.start(bot, demo=(GUILD, USER))
    print("Demo dashboard on http://localhost:8080", flush=True)
    await asyncio.Event().wait()


asyncio.run(main())
