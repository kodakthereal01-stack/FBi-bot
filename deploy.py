"""Deployment votes, start and end."""
import discord
from discord import app_commands

import core
import designs
import pics
from tickets import AdminView

DEFAULT = {"ping": None}


def setup():
    core.db.executescript("""
    CREATE TABLE IF NOT EXISTS votes(id INTEGER PRIMARY KEY, guild INT, host INT, needed INT, info TEXT,
      status TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS voters(vote INT, user INT, PRIMARY KEY(vote, user));
    """)


def find(guild, nr):
    r = core.db_read("SELECT * FROM votes WHERE id=? AND guild=?", nr, guild)
    return r[0] if r else None


def voters(nr):
    return [r[0] for r in core.db_read("SELECT user FROM voters WHERE vote=?", nr)]


def vote_embeds(guild, v):
    people = voters(v["id"])
    names = " ".join(f"<@{u}>" for u in people[:60]) + (" …" if len(people) > 60 else "")
    return designs.render(guild, "deploy_vote", host=f"<@{v['host']}>", info=v["info"], votes=len(people),
                          needed=v["needed"], voters=names)


async def announce(channel, guild, key, people=(), **values):
    """Post a start/end message, pinging the ping role and the voters."""
    role = guild.get_role(core.get_data(guild.id, "deploy", DEFAULT)["ping"] or 0)
    mentions = [role.mention] if role else []
    mentions += [f"<@{u}>" for u in people]
    content = " ".join(mentions)
    if len(content) > 2000:
        content = content[:2000].rsplit(" ", 1)[0]
    out = designs.render(guild.id, key, **values)
    await channel.send(content or None, embeds=out, files=pics.files(out),
                       allowed_mentions=discord.AllowedMentions(users=True, roles=[role] if role else False,
                                                                everyone=False))


async def attend(i, nr, yes):
    if not core.module_on(i.guild_id, "deployments"):
        return await i.response.send_message("Deployments are turned off.", ephemeral=True)
    v = find(i.guild_id, nr)
    if not v or v["status"] != "open":
        return await i.response.send_message("This vote is closed.", ephemeral=True)
    if yes:
        core.db_write("INSERT OR IGNORE INTO voters VALUES(?,?)", nr, i.user.id)
    else:
        core.db_write("DELETE FROM voters WHERE vote=? AND user=?", nr, i.user.id)
    out = vote_embeds(i.guild_id, v)
    await i.response.edit_message(embeds=out, attachments=pics.files(out),
                                  view=designs.controls(i.guild_id, "deploy_vote", nr))


async def close(i, nr, status):
    """Start or cancel an open vote (command staff)."""
    if not await core.allowed(i, "deployments", True):
        return
    v = find(i.guild_id, nr)
    cur = core.db_write("UPDATE votes SET status=? WHERE id=? AND guild=? AND status='open'", status, nr, i.guild_id)
    if not v or not cur.rowcount:
        return await i.response.send_message("This vote is closed.", ephemeral=True)
    await i.response.edit_message(view=None)
    if status == "started":
        people = voters(nr)
        await announce(i.channel, i.guild, "deploy_start", people, host=i.user.mention, info=v["info"],
                       votes=len(people))
    else:
        await i.followup.send("Vote cancelled.", ephemeral=True)


async def on_yes(i, nr):
    await attend(i, nr, True)


async def on_no(i, nr):
    await attend(i, nr, False)


async def on_start(i, nr):
    await close(i, nr, "started")


async def on_cancel(i, nr):
    await close(i, nr, "cancelled")


designs.HANDLERS.update({("deploy_vote", "yes"): on_yes, ("deploy_vote", "no"): on_no,
                         ("deploy_vote", "start"): on_start, ("deploy_vote", "cancel"): on_cancel})

deployment = app_commands.Group(name="deployment", description="Deployments", guild_only=True)


@deployment.command(name="vote", description="Start a deployment vote")
@core.access("deployments", True)
async def vote(i: discord.Interaction, votes_needed: app_commands.Range[int, 1, 100] = 5,
               info: app_commands.Range[str, 1, 1000] = ""):
    nr = core.db_write("INSERT INTO votes(guild,host,needed,info) VALUES(?,?,?,?)",
                       i.guild_id, i.user.id, votes_needed, info).lastrowid
    role = i.guild.get_role(core.get_data(i.guild_id, "deploy", DEFAULT)["ping"] or 0)
    out = vote_embeds(i.guild_id, find(i.guild_id, nr))
    await i.response.send_message(role.mention if role else None, embeds=out, files=pics.files(out),
                                  view=designs.controls(i.guild_id, "deploy_vote", nr),
                                  allowed_mentions=discord.AllowedMentions(roles=[role] if role else False,
                                                                           users=False, everyone=False))


@deployment.command(name="start", description="Announce that a deployment has started")
@core.access("deployments", True)
async def start(i: discord.Interaction, info: app_commands.Range[str, 1, 1000] = ""):
    await i.response.send_message("Announcing the deployment.", ephemeral=True)
    await announce(i.channel, i.guild, "deploy_start", host=i.user.mention, info=info, votes=0)


@deployment.command(name="end", description="Announce that the deployment has ended")
@core.access("deployments", True)
async def end(i: discord.Interaction, info: app_commands.Range[str, 1, 1000] = ""):
    await i.response.send_message("Announcing the end.", ephemeral=True)
    out = designs.render(i.guild_id, "deploy_end", host=i.user.mention, info=info)
    await i.channel.send(embeds=out, files=pics.files(out),
                         allowed_mentions=core.NO_PINGS)


class Dashboard(AdminView):
    def __init__(self):
        super().__init__(timeout=900)
        role = discord.ui.RoleSelect(placeholder="Role to ping for deployments", min_values=0, row=0)

        async def chosen(i):
            core.put_data(i.guild_id, "deploy", {"ping": role.values[0].id if role.values else None})
            await i.response.send_message("Saved.", ephemeral=True)
        role.callback = chosen
        self.add_item(role)

    @discord.ui.button(label="Edit deployment messages", row=1)
    async def messages(self, i, button):
        keys = [k for k in designs.DEFAULTS if k.startswith("deploy_")]
        await i.response.send_message("Which message?", view=designs.Picker(keys), ephemeral=True)
