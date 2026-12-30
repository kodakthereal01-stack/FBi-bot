"""/infract: record an infraction, move the member one rank down and announce it."""
import time

import discord
from discord import app_commands

import cards
import core
import designs
import promotions

TYPES = ("Warning", "Strike", "Suspension", "Demotion", "Termination")


def setup():
    core.db.execute("CREATE TABLE IF NOT EXISTS infractions(id INTEGER PRIMARY KEY, guild INT, user INT, "
                    "type TEXT, reason TEXT, issued_by INT, time INT)")


async def demote(member):
    """One rank down on the /dashboard > Promotions ladder. Returns the text for the announcement."""
    ranks = promotions.ladder(member.guild)
    n = promotions.rank_of(member, ranks)
    if not ranks:
        return "Unchanged (no ranks set in the dashboard)"
    if n is None:
        return "Unchanged (they have no rank)"
    if n == 0:
        return f"{ranks[0].mention} (already the lowest rank)"
    old, new = ranks[n], ranks[n - 1]
    try:
        # the lower rank first, so a failure never leaves someone without a rank
        await member.add_roles(discord.Object(id=new.id), reason="Infraction")
        await member.remove_roles(discord.Object(id=old.id), reason="Infraction")
    except discord.HTTPException:
        return "⚠️ Could not be changed. My role must be above the ranks."
    return f"{old.mention} → **{new.mention}**"


@app_commands.command(name="infract", description="Give a member an infraction")
@app_commands.guild_only()
@app_commands.rename(kind="type")
@app_commands.choices(kind=[app_commands.Choice(name=t, value=t) for t in TYPES])
@core.access("infractions", True)
async def infract(i: discord.Interaction, member: discord.Member, kind: str,
                  reason: app_commands.Range[str, 1, 1000]):
    if not i.user.guild_permissions.administrator and (
            member.id == i.user.id or member.top_role >= i.user.top_role):
        return await i.response.send_message("You can only infract members ranked below you.", ephemeral=True)
    await i.response.defer()  # changing roles can take longer than Discord waits
    rank = await demote(member)
    nr = core.db_write("INSERT INTO infractions(guild,user,type,reason,issued_by,time) VALUES(?,?,?,?,?,?)",
                       i.guild_id, member.id, kind, reason, i.user.id, int(time.time())).lastrowid
    total = core.db_read("SELECT COUNT(*) FROM infractions WHERE guild=? AND user=?", i.guild_id, member.id)[0][0]
    out = designs.render(i.guild_id, "infraction", number=nr, user=member.mention, type=kind, reason=reason,
                         by=i.user.mention, total=total, rank=rank)
    await i.followup.send(**cards.send(
        out, content=member.mention,
        allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False)))
