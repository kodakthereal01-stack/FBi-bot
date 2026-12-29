import os
import re
import sqlite3
import time
from contextvars import ContextVar
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

import applications
import tickets

os.chdir(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(".env")
TOKEN = os.getenv("DISCORD_TOKEN")
BLUE = 0x0B2A5B
NO_PINGS = discord.AllowedMentions.none()
MODULES = {"shifts": "Shifts", "warrants": "Warrants", "loa": "LOA", "say": "Messages", "embeds": "Embeds", "callsigns": "Callsigns", "tickets": "Tickets", "applications": "Applications"}

db = sqlite3.connect(os.path.join(os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "."), "fbi_v2.db"))
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS shifts(id INTEGER PRIMARY KEY, guild INT, user INT, start INT, stop INT);
CREATE TABLE IF NOT EXISTS warrants(id INTEGER PRIMARY KEY, guild INT, suspect TEXT, charge TEXT,
  details TEXT, priority TEXT, active INT DEFAULT 1, issued_by INT, time INT, closed_by INT);
CREATE TABLE IF NOT EXISTS loa(id INTEGER PRIMARY KEY, guild INT, user INT, date_from TEXT, date_to TEXT,
  reason TEXT, status TEXT DEFAULT 'Pending', handled_by INT);
CREATE TABLE IF NOT EXISTS settings(guild INTEGER PRIMARY KEY,
  modules TEXT DEFAULT 'shifts,warrants,loa,say,embeds,callsigns,tickets,applications',
  agent_role INT, command_role INT, loa_channel INT, log_channel INT);
CREATE TABLE IF NOT EXISTS callsigns(guild INT, user INT, callsign TEXT COLLATE NOCASE,
  PRIMARY KEY(guild, user), UNIQUE(guild, callsign));
""")
# one-time upgrade: turn callsigns on for servers that already have settings
if db.execute("PRAGMA user_version").fetchone()[0] < 1:
    with db:
        db.execute("UPDATE settings SET modules=modules||',callsigns' WHERE modules NOT LIKE '%callsigns%'")
        db.execute("PRAGMA user_version=1")
if db.execute("PRAGMA user_version").fetchone()[0] < 2:
    with db:
        db.execute("UPDATE settings SET modules=modules||',tickets' WHERE modules NOT LIKE '%tickets%'")
        db.execute("ALTER TABLE settings ADD COLUMN color TEXT DEFAULT '0B2A5B'")
        db.execute("ALTER TABLE settings ADD COLUMN footer TEXT DEFAULT 'FBI Roleplay'")
        db.execute("PRAGMA user_version=2")
if db.execute("PRAGMA user_version").fetchone()[0] < 3:
    with db:
        db.execute("UPDATE settings SET modules=modules||',applications' WHERE modules NOT LIKE '%applications%'")
        db.execute("PRAGMA user_version=3")
applications.setup(db, lambda g: "applications" in config(g)["modules"].split(","))
current = ContextVar("current_settings", default=None)
tickets.setup(db, lambda g: "tickets" in config(g)["modules"].split(","))


def db_write(sql, *args):
    with db:
        return db.execute(sql, args)


def db_read(sql, *args):
    return db.execute(sql, args).fetchall()


# ---------- Settings and access ----------
def config(guild):
    db_write("INSERT OR IGNORE INTO settings(guild) VALUES(?)", guild)
    c = db_read("SELECT * FROM settings WHERE guild=?", guild)[0]
    current.set(c)
    return c


def has_role(user, *roles):
    return user.guild_permissions.administrator or any(r.id in roles for r in user.roles)


def is_command(i):
    return has_role(i.user, config(i.guild_id)["command_role"])


def access(module, command_only=False):
    def check(i):
        c = config(i.guild_id)
        if module not in c["modules"].split(","):
            raise app_commands.CheckFailure(f"{MODULES[module]} is turned off in the dashboard.")
        roles = [c["command_role"]] if command_only else [c["command_role"], c["agent_role"]]
        return has_role(i.user, *roles)
    return app_commands.check(check)


def duration(sek):
    return f"{sek // 3600}h {sek % 3600 // 60}m"


def make_embed(titel, text=None):
    e = discord.Embed(title=titel, description=text, color=int(current.get()["color"], 16) if current.get() else BLUE, timestamp=discord.utils.utcnow())
    e.set_footer(text=current.get()["footer"] if current.get() else "FBI Roleplay")
    return e


async def log(guild, embed):
    channel = guild.get_channel(config(guild.id)["log_channel"] or 0)
    if channel:
        try:
            await channel.send(embed=embed)
        except discord.HTTPException as error:
            print("Log error:", error)


# ---------- Callsigns ----------
callsign = app_commands.Group(name="callsign", description="Callsign system", guild_only=True)


def tag(guild, user):
    """Callsign shown next to a name in the shift system."""
    name = get_callsign(guild, user)
    on = "callsigns" in config(guild)["modules"].split(",")
    return f" [{discord.utils.escape_markdown(name)}]" if name and on else ""


def get_callsign(guild, user):
    r = db_read("SELECT callsign FROM callsigns WHERE guild=? AND user=?", guild, user)
    return r[0]["callsign"] if r else None


@callsign.command(name="set", description="Set your callsign (command staff can set for others)")
@access("callsigns")
async def callsign_set(i: discord.Interaction, name: app_commands.Range[str, 1, 20], member: discord.Member = None):
    member = member or i.user
    if member.id != i.user.id and not is_command(i):
        return await i.response.send_message("Only command staff can change others' callsigns.", ephemeral=True)
    try:
        db_write("INSERT INTO callsigns(guild,user,callsign) VALUES(?,?,?) "
                 "ON CONFLICT(guild,user) DO UPDATE SET callsign=excluded.callsign", i.guild_id, member.id, name)
    except sqlite3.IntegrityError:
        return await i.response.send_message("That callsign is already taken.", ephemeral=True)
    await i.response.send_message(f"✅ {member.mention} now has callsign **{discord.utils.escape_markdown(name)}**",
                                  allowed_mentions=NO_PINGS)


@callsign.command(name="remove", description="Remove a callsign")
@access("callsigns")
async def callsign_remove(i: discord.Interaction, member: discord.Member = None):
    member = member or i.user
    if member.id != i.user.id and not is_command(i):
        return await i.response.send_message("Only command staff can remove others' callsigns.", ephemeral=True)
    cur = db_write("DELETE FROM callsigns WHERE guild=? AND user=?", i.guild_id, member.id)
    await i.response.send_message("Callsign removed." if cur.rowcount else "No callsign to remove.", ephemeral=True)


@callsign.command(name="list", description="See all callsigns")
@access("callsigns")
async def callsign_list(i: discord.Interaction, search: str = ""):
    r = db_read("SELECT * FROM callsigns WHERE guild=? AND callsign LIKE ? ORDER BY callsign",
                i.guild_id, f"%{search}%")
    text = "\n".join(f"**{discord.utils.escape_markdown(c['callsign'])}** <@{c['user']}>" for c in r[:40])
    if len(r) > 40:
        text += f"\n…and {len(r) - 40} more. Use search."
    await i.response.send_message(embed=make_embed("Callsigns", text or "None found."))


# ---------- Shifts ----------
shift = app_commands.Group(name="shift", description="Shift system", guild_only=True)


def active_shift(i):
    r = db_read("SELECT * FROM shifts WHERE guild=? AND user=? AND stop IS NULL", i.guild_id, i.user.id)
    return r[0] if r else None


@shift.command(name="start", description="Start your shift")
@access("shifts")
async def shift_start(i: discord.Interaction):
    if active_shift(i):
        return await i.response.send_message("You are already on shift.", ephemeral=True)
    now = int(time.time())
    db_write("INSERT INTO shifts(guild,user,start) VALUES(?,?,?)", i.guild_id, i.user.id, now)
    e = make_embed("🟢 Shift started", f"{i.user.mention}{tag(i.guild_id, i.user.id)} went on duty <t:{now}:t>")
    await i.response.send_message(embed=e)
    await log(i.guild, e)


@shift.command(name="end", description="End your shift")
@access("shifts")
async def shift_end(i: discord.Interaction):
    v = active_shift(i)
    if not v:
        return await i.response.send_message("You are not on shift.", ephemeral=True)
    now = int(time.time())
    db_write("UPDATE shifts SET stop=? WHERE id=?", now, v["id"])
    e = make_embed("🔴 Shift ended", f"{i.user.mention} was on duty for **{duration(now - v['start'])}**")
    await i.response.send_message(embed=e)
    await log(i.guild, e)


@shift.command(name="active", description="See who is on duty")
@access("shifts")
async def shift_active(i: discord.Interaction):
    r = db_read("SELECT * FROM shifts WHERE guild=? AND stop IS NULL ORDER BY start", i.guild_id)
    text = "\n".join(f"<@{v['user']}>{tag(i.guild_id, v['user'])} since <t:{v['start']}:R>" for v in r[:40])
    await i.response.send_message(embed=make_embed("Agents on duty", text or "Nobody is on duty."))


@shift.command(name="leaderboard", description="Total shift time")
@access("shifts")
async def shift_top(i: discord.Interaction):
    r = db_read("SELECT user, SUM(stop-start) AS total FROM shifts WHERE guild=? AND stop IS NOT NULL "
             "GROUP BY user ORDER BY total DESC LIMIT 10", i.guild_id)
    text = "\n".join(f"**{n}.** <@{v['user']}>: {duration(v['total'])}" for n, v in enumerate(r, 1))
    await i.response.send_message(embed=make_embed("🏆 Top 10 shift time", text or "No shifts yet."))


# ---------- Warrants ----------
warrant = app_commands.Group(name="warrant", description="Warrant system", guild_only=True)


@warrant.command(name="create", description="Issue a warrant")
@app_commands.choices(priority=[app_commands.Choice(name=p, value=p) for p in ("Low", "Medium", "High")])
@access("warrants")
async def warrant_create(i: discord.Interaction, suspect: app_commands.Range[str, 1, 100],
                        charge: app_commands.Range[str, 1, 200], priority: str,
                        details: app_commands.Range[str, 1, 1000] = "None"):
    cur = db_write("INSERT INTO warrants(guild,suspect,charge,details,priority,issued_by,time) VALUES(?,?,?,?,?,?,?)",
              i.guild_id, suspect, charge, details, priority, i.user.id, int(time.time()))
    await i.response.send_message(embed=warrant_embed(i.guild_id, cur.lastrowid))


def warrant_embed(guild, nr):
    r = db_read("SELECT * FROM warrants WHERE id=? AND guild=?", nr, guild)
    if not r:
        return None
    w = r[0]
    e = make_embed(f"🚨 Warrant #{w['id']}: {w['suspect']}")
    e.add_field(name="Charge", value=w["charge"], inline=False)
    e.add_field(name="Details", value=w["details"], inline=False)
    e.add_field(name="Priority", value=w["priority"])
    e.add_field(name="Status", value="Active" if w["active"] else f"Closed by <@{w['closed_by']}>")
    e.add_field(name="Issued by", value=f"<@{w['issued_by']}> <t:{w['time']}:d>")
    return e


@warrant.command(name="view", description="View a warrant")
@access("warrants")
async def warrant_view(i: discord.Interaction, number: int):
    e = warrant_embed(i.guild_id, number)
    if not e:
        return await i.response.send_message("Warrant not found.", ephemeral=True)
    await i.response.send_message(embed=e)


@warrant.command(name="list", description="List active warrants")
@access("warrants")
async def warrant_list(i: discord.Interaction, search: str = ""):
    r = db_read("SELECT * FROM warrants WHERE guild=? AND active=1 AND suspect LIKE ? ORDER BY id DESC",
             i.guild_id, f"%{search}%")
    text = "\n".join(f"**#{w['id']}** {w['suspect']}: {w['charge'][:80]} ({w['priority']})" for w in r[:15])
    if len(r) > 15:
        text += f"\n…and {len(r) - 15} more. Use search."
    await i.response.send_message(embed=make_embed("Active warrants", text or "None found."))


@warrant.command(name="close", description="Close a warrant")
@access("warrants")
async def warrant_close(i: discord.Interaction, number: int):
    cur = db_write("UPDATE warrants SET active=0, closed_by=? WHERE id=? AND guild=? AND active=1",
              i.user.id, number, i.guild_id)
    reply = f"✅ Warrant #{number} is now closed." if cur.rowcount else "No active warrant with that number."
    await i.response.send_message(reply, ephemeral=not cur.rowcount)


# ---------- LOA ----------
loa = app_commands.Group(name="loa", description="Leave of absence", guild_only=True)


class LoaButton(discord.ui.DynamicItem[discord.ui.Button], template=r"loa:(?P<choice>yes|no):(?P<nr>\d+)"):
    def __init__(self, choice: str, nr: int):
        self.choice, self.nr = choice, nr
        super().__init__(discord.ui.Button(
            label="Approve" if choice == "yes" else "Deny",
            style=discord.ButtonStyle.success if choice == "yes" else discord.ButtonStyle.danger,
            custom_id=f"loa:{choice}:{nr}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["choice"], int(match["nr"]))

    async def callback(self, i: discord.Interaction):
        if not is_command(i):
            return await i.response.send_message("Command staff only.", ephemeral=True)
        status = "Approved" if self.choice == "yes" else "Denied"
        cur = db_write("UPDATE loa SET status=?, handled_by=? WHERE id=? AND guild=? AND status='Pending'",
                  status, i.user.id, self.nr, i.guild_id)
        if not cur.rowcount:
            return await i.response.send_message("Already handled.", ephemeral=True)
        e = i.message.embeds[0]
        e.add_field(name="Decision", value=f"{status} by {i.user.mention}", inline=False)
        await i.response.edit_message(embed=e, view=None)


@loa.command(name="request", description="Request leave (dates: DD-MM-YYYY)")
@access("loa")
async def loa_request(i: discord.Interaction, date_from: str, date_to: str, reason: app_commands.Range[str, 1, 1000]):
    try:
        start, end_date = (datetime.strptime(d, "%d-%m-%Y") for d in (date_from, date_to))
        if end_date < start:
            raise ValueError
    except ValueError:
        return await i.response.send_message("Invalid dates. Use DD-MM-YYYY.", ephemeral=True)
    channel = i.guild.get_channel(config(i.guild_id)["loa_channel"] or 0)
    if not channel:
        return await i.response.send_message("No LOA channel set. An admin can set it in /dashboard.", ephemeral=True)
    nr = db_write("INSERT INTO loa(guild,user,date_from,date_to,reason) VALUES(?,?,?,?,?)",
             i.guild_id, i.user.id, date_from, date_to, reason).lastrowid
    e = make_embed(f"📅 LOA request #{nr}", f"{i.user.mention}\n**From:** {date_from}\n**To:** {date_to}\n**Reason:** {reason}")
    view = discord.ui.View(timeout=None)
    view.add_item(LoaButton("yes", nr))
    view.add_item(LoaButton("no", nr))
    await channel.send(embed=e, view=view)
    await i.response.send_message("Your request has been sent.", ephemeral=True)


@loa.command(name="view", description="View LOA (yours, or all for command staff)")
@access("loa")
async def loa_view(i: discord.Interaction):
    show_all = is_command(i)
    r = db_read("SELECT * FROM loa WHERE guild=? AND (? OR user=?) ORDER BY id DESC LIMIT 15",
             i.guild_id, show_all, i.user.id)
    text = "\n".join(f"**#{x['id']}** <@{x['user']}> {x['date_from']} → {x['date_to']}: {x['status']}" for x in r)
    await i.response.send_message(embed=make_embed("LOA", text or "No LOA."), ephemeral=True)


# ---------- Messages and embeds ----------
@app_commands.command(name="say", description="Send a message as the bot")
@app_commands.guild_only()
@access("say", True)
async def say(i: discord.Interaction, channel: discord.TextChannel, text: app_commands.Range[str, 1, 2000]):
    await channel.send(text, allowed_mentions=NO_PINGS)
    await i.response.send_message(f"Sent in {channel.mention}", ephemeral=True)


class EmbedModal(discord.ui.Modal, title="Create embed"):
    titel = discord.ui.TextInput(label="Title", max_length=256)
    text = discord.ui.TextInput(label="Text", style=discord.TextStyle.paragraph, max_length=4000)
    farve = discord.ui.TextInput(label="Color (hex, e.g. 0B2A5B)", required=False, max_length=7)
    billede = discord.ui.TextInput(label="Image URL", required=False)

    def __init__(self, channel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, i: discord.Interaction):
        e = make_embed(self.titel.value, self.text.value)
        if re.fullmatch(r"#?[0-9a-fA-F]{6}", self.farve.value):
            e.color = int(self.farve.value.lstrip("#"), 16)
        if self.billede.value.startswith("https://"):
            e.set_image(url=self.billede.value)
        await self.channel.send(embed=e)
        await i.response.send_message("Embed sent.", ephemeral=True)


@app_commands.command(name="embed", description="Build and send an embed")
@app_commands.guild_only()
@access("embeds", True)
async def embed_cmd(i: discord.Interaction, channel: discord.TextChannel):
    await i.response.send_modal(EmbedModal(channel))


# ---------- Dashboard ----------
def dashboard_embed(guild):
    c = config(guild)
    on = c["modules"].split(",")
    status = "\n".join(f"{'🟢' if k in on else '🔴'} {v}" for k, v in MODULES.items())
    e = make_embed("⚙️ FBI Dashboard", status)
    for name, key, fmt in (("Agent role", "agent_role", "<@&{}>"), ("Command role", "command_role", "<@&{}>"),
                           ("LOA channel", "loa_channel", "<#{}>"), ("Shift log", "log_channel", "<#{}>")):
        e.add_field(name=name, value=fmt.format(c[key]) if c[key] else "Not set")
    return e


class Dashboard(discord.ui.View):
    def __init__(self, guild):
        super().__init__(timeout=600)
        c = config(guild)
        on = c["modules"].split(",")
        modules = discord.ui.Select(
            placeholder="Features turned on", min_values=0, max_values=len(MODULES), row=0,
            options=[discord.SelectOption(label=v, value=k, default=k in on) for k, v in MODULES.items()])
        modules.callback = lambda i: self.save(i, "modules", ",".join(modules.values))
        self.add_item(modules)
        kinds = discord.SelectDefaultValueType
        for row, (key, label, cls, kind) in enumerate((
                ("agent_role", "Agent role", discord.ui.RoleSelect, kinds.role),
                ("command_role", "Command role", discord.ui.RoleSelect, kinds.role),
                ("loa_channel", "LOA channel", discord.ui.ChannelSelect, kinds.channel),
                ("log_channel", "Shift log channel", discord.ui.ChannelSelect, kinds.channel)), 1):
            extra = {"channel_types": [discord.ChannelType.text]} if cls is discord.ui.ChannelSelect else {}
            if c[key]:
                extra["default_values"] = [discord.SelectDefaultValue(id=c[key], type=kind)]
            item = cls(placeholder=label, min_values=0, row=row, **extra)
            item.callback = lambda i, k=key, s=item: self.save(i, k, s.values[0].id if s.values else None)
            self.add_item(item)

    async def save(self, i, column, value):
        if not i.user.guild_permissions.administrator:
            return await i.response.send_message("Administrators only.", ephemeral=True)
        config(i.guild_id)
        db_write(f"UPDATE settings SET {column}=? WHERE guild=?", value, i.guild_id)
        await i.response.edit_message(embed=dashboard_embed(i.guild_id), view=Dashboard(i.guild_id))


class Home(tickets.AdminView):
    @discord.ui.button(label="Features & roles", emoji="⚙️")
    async def features(self, i, button):
        await i.response.send_message(embed=dashboard_embed(i.guild_id), view=Dashboard(i.guild_id), ephemeral=True)

    @discord.ui.button(label="Ticket panel", emoji="🎫")
    async def ticket(self, i, button):
        await i.response.send_message(embed=tickets.status(tickets.load(i.guild_id)),
                                      view=tickets.TicketDashboard(i.guild_id), ephemeral=True)

    @discord.ui.button(label="Applications", emoji="📋")
    async def apps(self, i, button):
        await i.response.send_message(embed=applications.status(applications.load(i.guild_id)),
                                      view=applications.AppDashboard(i.guild_id), ephemeral=True)

    @discord.ui.button(label="Appearance", emoji="🎨")
    async def look(self, i, button):
        c = config(i.guild_id)

        async def done(i, v):
            color = v["color"].lstrip("#")
            if not re.fullmatch(r"[0-9a-fA-F]{6}", color):
                return await i.response.send_message("Color must be hex, e.g. 0B2A5B.", ephemeral=True)
            db_write("UPDATE settings SET color=?, footer=? WHERE guild=?", color, v["footer"], i.guild_id)
            await i.response.send_message("Appearance saved.", ephemeral=True)
        await i.response.send_modal(tickets.TextModal("Appearance", [
            ("color", "Embed color (hex)", c["color"], 7, True),
            ("footer", "Footer text", c["footer"], 100, True)], done))


@app_commands.command(name="dashboard", description="Turn features on/off and set up the bot")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.check(lambda i: i.user.guild_permissions.administrator)
async def dashboard(i: discord.Interaction):
    await i.response.send_message("**⚙️ FBI Dashboard**: what do you want to change?", view=Home(), ephemeral=True)


# ---------- Bot ----------
class FBIBot(commands.Bot):
    async def setup_hook(self):
        self.add_dynamic_items(LoaButton)
        for c in (shift, warrant, loa, say, embed_cmd, dashboard, callsign):
            self.tree.add_command(c)
        self.add_dynamic_items(tickets.OpenButton, tickets.OpenSelect, applications.Apply,
                               applications.ApplySelect, applications.Review)
        self.add_view(tickets.CloseView())
        await self.http.bulk_upsert_global_commands(self.application_id, [])

    async def sync_to(self, guild):
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def on_ready(self):
        for guild in self.guilds:
            await self.sync_to(guild)
        perms = discord.Permissions(view_channel=True, send_messages=True, embed_links=True, attach_files=True,
                                    read_message_history=True, manage_channels=True, manage_roles=True, mention_everyone=True)
        print("Bot is online! Invite link:", discord.utils.oauth_url(self.user.id, permissions=perms))

    async def on_guild_join(self, guild):
        await self.sync_to(guild)


bot = FBIBot(command_prefix="!", intents=discord.Intents.default())


@bot.tree.error
async def on_error(i: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        text = str(error) if "dashboard." in str(error) else "You do not have access to this command."
    else:
        print("Fejl:", repr(error))
        text = "Something went wrong. Check the bot can access the channel."
    send = i.followup.send if i.response.is_done() else i.response.send_message
    await send(text, ephemeral=True)


if __name__ == "__main__":
    if not TOKEN:
        TOKEN = input("Paste your bot token and press Enter: ").strip()
        with open(".env", "w") as f:
            f.write(f"DISCORD_TOKEN={TOKEN}\n")
    bot.run(TOKEN)
