"""Callsigns: set for yourself or others, list, and a panel."""
import sqlite3

import discord
from discord import app_commands

import core
import designs
import pics
from tickets import TextModal

PAGE = 25


def get_callsign(guild, user):
    r = core.db_read("SELECT callsign FROM callsigns WHERE guild=? AND user=?", guild, user)
    return r[0]["callsign"] if r else None


def tag(guild, user):
    """Callsign shown next to a name in the shift system."""
    name = get_callsign(guild, user)
    return f" [{discord.utils.escape_markdown(name)}]" if name and core.module_on(guild, "callsigns") else ""


async def rename(i, member, nick):
    """Change the member's server nickname (None puts their own name back)."""
    try:
        await member.edit(nick=nick, reason="Callsign")
    except discord.HTTPException:
        await i.followup.send("I couldn't change their server name. I need the **Manage Nicknames** permission, my "
                              "role must be above theirs, and Discord never lets a bot rename the server owner.",
                              ephemeral=True)


async def unassign(i, member):
    old = get_callsign(i.guild_id, member.id)
    core.db_write("DELETE FROM callsigns WHERE guild=? AND user=?", i.guild_id, member.id)
    await i.response.send_message("Callsign removed." if old else "No callsign to remove.", ephemeral=True)
    if old and member.nick == old:
        await rename(i, member, None)


async def assign(i, member, name):
    if member.id != i.user.id and not core.is_command(i):
        return await i.response.send_message("Only command staff can change others' callsigns.", ephemeral=True)
    name = name.strip()[:20]
    if not name:
        return await i.response.send_message("Type a callsign.", ephemeral=True)
    try:
        core.db_write("INSERT INTO callsigns(guild,user,callsign) VALUES(?,?,?) "
                      "ON CONFLICT(guild,user) DO UPDATE SET callsign=excluded.callsign", i.guild_id, member.id, name)
    except sqlite3.IntegrityError:
        return await i.response.send_message("That callsign is already taken.", ephemeral=True)
    out = designs.render(i.guild_id, "callsign_set", user=member.mention, by=i.user.mention,
                         callsign=discord.utils.escape_markdown(name))
    await i.response.send_message(embeds=out, files=pics.files(out), allowed_mentions=core.NO_PINGS)
    await rename(i, member, name)


def list_embeds(guild, search="", page=0):
    r = core.db_read("SELECT * FROM callsigns WHERE guild=? AND callsign LIKE ? ORDER BY callsign",
                     guild, f"%{search}%")
    pages = max(1, (len(r) + PAGE - 1) // PAGE)
    page %= pages
    text = "\n".join(f"**{discord.utils.escape_markdown(c['callsign'])}** <@{c['user']}>"
                     for c in r[page * PAGE:(page + 1) * PAGE])
    out = designs.render(guild, "callsign_list", list=text or "None found.", total=len(r))
    return out, pages


class Pages(discord.ui.View):
    def __init__(self, search="", page=0):
        super().__init__(timeout=600)
        self.search, self.page = search, page

    async def turn(self, i, step):
        self.page += step
        out = list_embeds(i.guild_id, self.search, self.page)[0]
        await i.response.edit_message(embeds=out, attachments=pics.files(out), view=self)

    @discord.ui.button(label="Previous", emoji="◀️")
    async def previous(self, i, button):
        await self.turn(i, -1)

    @discord.ui.button(label="Next", emoji="▶️")
    async def next(self, i, button):
        await self.turn(i, 1)


async def show_list(i, search="", private=False):
    out, pages = list_embeds(i.guild_id, search)
    extra = {"view": Pages(search)} if pages > 1 else {}
    await i.response.send_message(embeds=out, files=pics.files(out), ephemeral=private, **extra)


def ask_name(member):
    async def done(i, v):
        if await core.allowed(i, "callsigns"):
            await assign(i, member, v["name"])
    return TextModal("Set callsign", [("name", "Callsign, e.g. A-12",
                                       get_callsign(member.guild.id, member.id) or "", 20, True)], done)


async def panel_set(i, arg):
    if not await core.allowed(i, "callsigns"):
        return
    if not core.is_command(i):
        return await i.response.send_modal(ask_name(i.user))
    view = discord.ui.View(timeout=300)
    pick = discord.ui.UserSelect(placeholder="Who gets the callsign?")

    async def chosen(x):
        member = pick.values[0]
        if not isinstance(member, discord.Member):
            return await x.response.send_message("That person is not in the server.", ephemeral=True)
        await x.response.send_modal(ask_name(member))
    pick.callback = chosen
    view.add_item(pick)
    await i.response.send_message("Choose a member:", view=view, ephemeral=True)


async def panel_list(i, arg):
    if await core.allowed(i, "callsigns"):
        await show_list(i, private=True)


async def panel_remove(i, arg):
    if await core.allowed(i, "callsigns"):
        await unassign(i, i.user)


designs.HANDLERS.update({("callsign_panel", "set"): panel_set, ("callsign_panel", "list"): panel_list,
                         ("callsign_panel", "remove"): panel_remove})

callsign = app_commands.Group(name="callsign", description="Callsign system", guild_only=True)


@callsign.command(name="set", description="Set your callsign (command staff can set for others)")
@core.access("callsigns")
async def callsign_set(i: discord.Interaction, name: app_commands.Range[str, 1, 20], member: discord.Member = None):
    await assign(i, member or i.user, name)


@callsign.command(name="remove", description="Remove a callsign")
@core.access("callsigns")
async def callsign_remove(i: discord.Interaction, member: discord.Member = None):
    member = member or i.user
    if member.id != i.user.id and not core.is_command(i):
        return await i.response.send_message("Only command staff can remove others' callsigns.", ephemeral=True)
    await unassign(i, member)


@callsign.command(name="list", description="See all callsigns")
@core.access("callsigns")
async def callsign_list(i: discord.Interaction, search: str = ""):
    await show_list(i, search)


@callsign.command(name="panel", description="Post the callsign panel in this channel")
@core.access("callsigns", True)
async def callsign_panel(i: discord.Interaction):
    out = designs.render(i.guild_id, "callsign_panel")
    await i.channel.send(embeds=out, files=pics.files(out), view=designs.controls(i.guild_id, "callsign_panel"))
    await i.response.send_message("Callsign panel posted.", ephemeral=True)
