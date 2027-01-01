import os
import re
import time
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

os.chdir(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(".env")

import access as access_page
import applications
import builder
import callsigns
import cards
import core
import deploy
import designs
import preview
import promotions
import shifts
import tickets
import web
import welcome
from core import (MODULES, access, config, db, db_read, db_write, is_command, make_embed)

TOKEN = os.getenv("DISCORD_TOKEN")

db.executescript("""
CREATE TABLE IF NOT EXISTS warrants(id INTEGER PRIMARY KEY, guild INT, suspect TEXT, charge TEXT,
  details TEXT, priority TEXT, active INT DEFAULT 1, issued_by INT, time INT, closed_by INT);
CREATE TABLE IF NOT EXISTS loa(id INTEGER PRIMARY KEY, guild INT, user INT, date_from TEXT, date_to TEXT,
  reason TEXT, status TEXT DEFAULT 'Pending', handled_by INT);
CREATE TABLE IF NOT EXISTS settings(guild INTEGER PRIMARY KEY,
  modules TEXT DEFAULT 'shifts,warrants,loa,say,embeds,callsigns,tickets,applications,deployments,welcome,promotions',
  agent_role INT, command_role INT, loa_channel INT, log_channel INT);
CREATE TABLE IF NOT EXISTS callsigns(guild INT, user INT, callsign TEXT COLLATE NOCASE,
  PRIMARY KEY(guild, user), UNIQUE(guild, callsign));
CREATE TABLE IF NOT EXISTS infractions(id INTEGER PRIMARY KEY, guild INT, user INT, type TEXT, reason TEXT,
  issued_by INT, time INT);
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
if db.execute("PRAGMA user_version").fetchone()[0] < 4:
    with db:
        db.execute("UPDATE settings SET modules=modules||',deployments,welcome' WHERE modules NOT LIKE '%deployments%'")
        db.execute("PRAGMA user_version=4")
if db.execute("PRAGMA user_version").fetchone()[0] < 5:
    with db:
        db.execute("UPDATE settings SET modules=modules||',promotions' WHERE modules NOT LIKE '%promotions%'")
        db.execute("PRAGMA user_version=5")
core.setup_store()
shifts.setup()
deploy.setup()
applications.setup(db, lambda g: core.module_on(g, "applications"))
tickets.setup(db, lambda g: core.module_on(g, "tickets"))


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
    await reply(i, warrant_embeds(i.guild_id, cur.lastrowid))


def warrant_embeds(guild, nr):
    r = db_read("SELECT * FROM warrants WHERE id=? AND guild=?", nr, guild)
    if not r:
        return None
    w = r[0]
    return designs.render(guild, "warrant", number=w["id"], suspect=w["suspect"], charge=w["charge"],
                          details=w["details"], priority=w["priority"], issuer=f"<@{w['issued_by']}>",
                          status="Active" if w["active"] else f"Closed by <@{w['closed_by']}>",
                          date=f"<t:{w['time']}:d>")


async def reply(i, out, **kwargs):
    await i.response.send_message(**cards.send(out), **kwargs)


@warrant.command(name="view", description="View a warrant")
@access("warrants")
async def warrant_view(i: discord.Interaction, number: int):
    out = warrant_embeds(i.guild_id, number)
    if not out:
        return await i.response.send_message("Warrant not found.", ephemeral=True)
    await reply(i, out)


@warrant.command(name="list", description="List active warrants")
@access("warrants")
async def warrant_list(i: discord.Interaction, search: str = ""):
    r = db_read("SELECT * FROM warrants WHERE guild=? AND active=1 AND suspect LIKE ? ORDER BY id DESC",
             i.guild_id, f"%{search}%")
    text = "\n".join(f"**#{w['id']}** {w['suspect']}: {w['charge'][:80]} ({w['priority']})" for w in r[:15])
    if len(r) > 15:
        text += f"\n…and {len(r) - 15} more. Use search."
    await reply(i, designs.render(i.guild_id, "warrant_list", list=text or "None found."))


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
    def __init__(self, choice: str, nr: int, guild: int = None):
        self.choice, self.nr = choice, nr
        label, emoji, style = (designs.control_info(designs.load(guild, "loa_request"), "loa_request", choice)
                               if guild else designs.CONTROLS["loa_request"][choice])
        super().__init__(discord.ui.Button(label=label, emoji=emoji or None, style=tickets.STYLES[style],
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
        out, content = cards.read(i.message)
        out[-1].add_field(name="Decision", value=f"{status} by {i.user.mention}", inline=False)
        await i.response.edit_message(**cards.edit(i.message, out, content=content))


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
    out = designs.render(i.guild_id, "loa_request", number=nr, user=i.user.mention, reason=reason,
                         **{"from": date_from, "to": date_to})
    view = discord.ui.View(timeout=None)
    view.add_item(LoaButton("yes", nr, i.guild_id))
    view.add_item(LoaButton("no", nr, i.guild_id))
    await channel.send(**cards.send(out, view))
    await i.response.send_message("Your request has been sent.", ephemeral=True)


@loa.command(name="view", description="View LOA (yours, or all for command staff)")
@access("loa")
async def loa_view(i: discord.Interaction):
    show_all = is_command(i)
    r = db_read("SELECT * FROM loa WHERE guild=? AND (? OR user=?) ORDER BY id DESC LIMIT 15",
             i.guild_id, show_all, i.user.id)
    text = "\n".join(f"**#{x['id']}** <@{x['user']}> {x['date_from']} → {x['date_to']}: {x['status']}" for x in r)
    await reply(i, designs.render(i.guild_id, "loa_list", list=text or "No LOA."), ephemeral=True)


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
    @discord.ui.button(label="Open website", emoji="🌐", style=discord.ButtonStyle.primary, row=2)
    async def website(self, i, button):
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Website dashboard", url=web.login_link(i.guild_id, i.user.id)))
        note = "" if web.PUBLIC else "\nNo public address is set, so it only opens on the computer running the bot."
        await i.response.send_message(f"Your personal link. It works once, for 10 minutes. Don't share it.{note}",
                                      view=view, ephemeral=True)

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

    @discord.ui.button(label="Messages & pictures", emoji="🖼️", row=1)
    async def messages(self, i, button):
        await i.response.send_message("Every message the bot posts:", view=designs.Picker(), ephemeral=True)

    @discord.ui.button(label="Shifts & quota", emoji="🕒", row=1)
    async def shift_setup(self, i, button):
        await i.response.send_message("Shift setup. Post the panel with `/shift panel`.",
                                      view=shifts.Dashboard(i.guild_id), ephemeral=True)

    @discord.ui.button(label="Welcome & join roles", emoji="👋", row=1)
    async def welcome_setup(self, i, button):
        await i.response.send_message(embed=welcome.status(i.guild_id, i.client.intents.members),
                                      view=welcome.Dashboard(i.guild_id), ephemeral=True)

    @discord.ui.button(label="Deployments", emoji="🚨", row=1)
    async def deploy_setup(self, i, button):
        await i.response.send_message("Deployment setup. Use `/deployment vote`.",
                                      view=deploy.Dashboard(), ephemeral=True)

    @discord.ui.button(label="Preview", emoji="👁️", style=discord.ButtonStyle.success, row=1)
    async def look_all(self, i, button):
        await i.response.send_message("What do you want to see?", view=preview.Menu(), ephemeral=True)

    @discord.ui.button(label="Promotions", emoji="🎖️", row=2)
    async def promotion_setup(self, i, button):
        await i.response.send_message(embed=promotions.status(i.guild), view=promotions.Dashboard(i.guild),
                                      ephemeral=True)

    @discord.ui.button(label="Command access", emoji="🔒", row=2)
    async def command_access(self, i, button):
        names = access_page.command_names(i.client.tree)
        await i.response.send_message(embed=access_page.status(i.guild_id, names),
                                      view=access_page.Dashboard(i.guild_id, names), ephemeral=True)


@app_commands.command(name="dashboard", description="Turn features on/off and set up the bot")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.check(lambda i: i.user.guild_permissions.administrator)
async def dashboard(i: discord.Interaction):
    await i.response.send_message("**⚙️ FBI Dashboard**: what do you want to change?", view=Home(), ephemeral=True)


# ---------- Bot ----------
class FBIBot(commands.Bot):
    website = None

    def add_commands(self):
        for c in (shifts.shift, warrant, loa, builder.say, builder.embed_cmd, dashboard, callsigns.callsign,
                  deploy.deployment, promotions.promotion, promotions.promote, promotions.infract):
            self.tree.add_command(c)

    async def close(self):
        if self.website:
            await self.website.cleanup()
        await super().close()

    async def setup_hook(self):
        self.add_commands()
        self.website = await web.start(self)
        self.add_dynamic_items(LoaButton)
        self.add_dynamic_items(designs.Control, designs.ControlSelect, builder.Extra, builder.ExtraSelect)
        self.add_dynamic_items(tickets.OpenButton, tickets.OpenSelect, applications.Apply,
                               applications.ApplySelect, applications.Review)
        self.add_view(tickets.CloseView())
        await self.http.bulk_upsert_global_commands(self.application_id, [])
        self.weekly.start()

    @tasks.loop(seconds=60)
    async def weekly(self):
        for guild in self.guilds:
            try:
                await promotions.tick(guild)
            except Exception as error:  # one server's problem must not stop the timer
                print("Promotion error:", repr(error))

    @weekly.before_loop
    async def before_weekly(self):
        await self.wait_until_ready()

    async def sync_to(self, guild):
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def on_ready(self):
        for guild in self.guilds:
            await self.sync_to(guild)
        perms = discord.Permissions(view_channel=True, send_messages=True, embed_links=True, attach_files=True,
                                    read_message_history=True, manage_channels=True, manage_roles=True, mention_everyone=True,
                                    manage_nicknames=True, create_instant_invite=True)
        print("Bot is online! Invite link:", discord.utils.oauth_url(self.user.id, permissions=perms))

    async def on_guild_join(self, guild):
        await self.sync_to(guild)

    async def on_member_join(self, member):
        await welcome.on_join(member)


async def on_error(i: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        text = str(error) if "dashboard." in str(error) else "You do not have access to this command."
    else:
        print("Fejl:", repr(error))
        text = "Something went wrong. Check the bot can access the channel."
    send = i.followup.send if i.response.is_done() else i.response.send_message
    await send(text, ephemeral=True)


def make_bot(members=True):
    intents = discord.Intents.default()
    intents.members = members  # needed for welcome messages and join roles
    bot = FBIBot(command_prefix="!", intents=intents)
    bot.tree.error(on_error)
    core.client = bot
    return bot


if __name__ == "__main__":
    if not TOKEN:
        TOKEN = input("Paste your bot token and press Enter: ").strip()
        with open(".env", "w") as f:
            f.write(f"DISCORD_TOKEN={TOKEN}\n")
    try:
        make_bot().run(TOKEN)
    except discord.PrivilegedIntentsRequired:
        print("Server Members Intent is off in the Developer Portal: welcome messages and join roles are disabled.")
        make_bot(members=False).run(TOKEN)
