"""Shared database, settings and permission helpers."""
import json
import os
import re
import sqlite3
from contextvars import ContextVar

import discord
from discord import app_commands

BLUE = 0x0B2A5B
NO_PINGS = discord.AllowedMentions.none()
MODULES = {"shifts": "Shifts", "warrants": "Warrants", "loa": "LOA", "say": "Messages", "embeds": "Embeds",
           "callsigns": "Callsigns", "tickets": "Tickets", "applications": "Applications",
           "deployments": "Deployments", "welcome": "Welcome & join roles", "promotions": "Promotions"}

DB_PATH = os.path.join(os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or os.path.dirname(os.path.abspath(__file__)),
                       "fbi_v2.db")
db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row
current = ContextVar("current_settings", default=None)


def db_write(sql, *args):
    with db:
        return db.execute(sql, args)


def db_read(sql, *args):
    return db.execute(sql, args).fetchall()


def config(guild):
    db_write("INSERT OR IGNORE INTO settings(guild) VALUES(?)", guild)
    c = db_read("SELECT * FROM settings WHERE guild=?", guild)[0]
    current.set(c)
    return c


def module_on(guild, module):
    return module in config(guild)["modules"].split(",")


def has_role(user, *roles):
    perms = getattr(user, "guild_permissions", None)
    return bool(perms and perms.administrator) or any(r.id in roles for r in getattr(user, "roles", []))


def is_command(i):
    return has_role(i.user, config(i.guild_id)["command_role"])


def is_staff(i, command_only=False):
    c = config(i.guild_id)
    return has_role(i.user, *([c["command_role"]] if command_only else [c["command_role"], c["agent_role"]]))


async def allowed(i, module, command_only=False):
    """Same rule as access(), for buttons and dropdowns."""
    if not module_on(i.guild_id, module):
        await i.response.send_message(f"{MODULES[module]} is turned off in the dashboard.", ephemeral=True)
    elif not is_staff(i, command_only):
        await i.response.send_message("You do not have access to this.", ephemeral=True)
    else:
        return True
    return False


def access(module, command_only=False):
    def check(i):
        if not module_on(i.guild_id, module):
            raise app_commands.CheckFailure(f"{MODULES[module]} is turned off in the dashboard.")
        return is_staff(i, command_only)
    return app_commands.check(check)


def duration(sek):
    return f"{sek // 3600}h {sek % 3600 // 60}m"


def make_embed(titel, text=None):
    c = current.get()
    e = discord.Embed(title=titel, description=text, color=int(c["color"], 16) if c else BLUE,
                      timestamp=discord.utils.utcnow())
    e.set_footer(text=c["footer"] if c else "FBI Roleplay")
    return e


def good_url(url):
    return bool(re.fullmatch(r"https?://[^\s/]+\.[^\s]+", url or ""))


def good_emoji(text):
    return not text or bool(re.fullmatch(r"<a?:\w+:\d+>", text)) or (len(text) <= 8 and not text.isascii())


async def log(guild, *embeds):
    import pics  # pics imports this module
    channel = guild.get_channel(config(guild.id)["log_channel"] or 0)
    if channel:
        try:
            await channel.send(embeds=list(embeds), files=pics.files(embeds))
        except discord.HTTPException as error:
            print("Log error:", error)


def setup_store():
    db.execute("CREATE TABLE IF NOT EXISTS store(guild INT, key TEXT, data TEXT, PRIMARY KEY(guild, key))")


def get_data(guild, key, default=None):
    r = db.execute("SELECT data FROM store WHERE guild=? AND key=?", (guild, key)).fetchone()
    return {**(default or {}), **(json.loads(r[0]) if r else {})}


def put_data(guild, key, data):
    db_write("INSERT OR REPLACE INTO store VALUES(?,?,?)", guild, key, json.dumps(data))
