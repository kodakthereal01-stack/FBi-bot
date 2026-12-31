"""Weekly promotions: everyone who reached the quota moves up one rank. Higher ranks are handpicked."""
import time

import discord
from discord import app_commands

import cards
import core
import designs
import shifts
from tickets import AdminView, TextModal

DEFAULT = {"ranks": [], "handpick_from": None, "channel": None, "day": shifts.DAY, "time": shifts.TIME,
           "last": None,
           "line": "{user} {old} → **{new}** ({time})",
           "handpick_line": "{user} {old} ({time})",
           "handpick_title": "**Reached quota, waiting to be handpicked**",
           "empty": "Nobody was promoted this week."}
INFRACTION_TYPES = ("Warning", "Strike", "Suspension", "Demotion", "Termination")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def settings(guild):
    return core.get_data(guild, "promotions", DEFAULT)


def put(guild, **values):
    core.put_data(guild, "promotions", {**settings(guild), **values})


def ladder(guild):
    """The chosen ranks, lowest first, in the order of the server's role list."""
    roles = [guild.get_role(r) for r in settings(guild.id)["ranks"]]
    return sorted((r for r in roles if r), key=lambda r: r.position)


def rank_of(member, ranks):
    held = {r.id for r in member.roles}
    return max((n for n, r in enumerate(ranks) if r.id in held), default=None)


def handpick_index(guild, ranks):
    """Members at this rank or higher are never promoted automatically."""
    wanted = settings(guild.id)["handpick_from"]
    return next((n for n, r in enumerate(ranks) if r.id == wanted), len(ranks))


async def candidates(guild, since, until):
    """(automatic, handpick): lists of (member, old role, new role or None, seconds)."""
    ranks = ladder(guild)
    goal = shifts.settings(guild.id)["quota"] * 60
    limit = handpick_index(guild, ranks)
    users = core.db_read("SELECT DISTINCT user FROM shifts WHERE guild=? AND start<? AND (stop IS NULL OR stop>?)",
                         guild.id, until, since)
    auto, handpick = [], []
    for row in users:
        seconds = shifts.total_between(guild.id, row["user"], since, until)
        if seconds < goal:
            continue
        try:
            member = await guild.fetch_member(row["user"])
        except discord.HTTPException:
            continue  # left the server
        n = rank_of(member, ranks)
        if n is None:
            continue  # not on the rank ladder
        if n >= limit:
            handpick.append((member, ranks[n], None, seconds))
        elif n + 1 < len(ranks):
            auto.append((member, ranks[n], ranks[n + 1], seconds))
    for found in (auto, handpick):
        found.sort(key=lambda x: -x[3])
    return auto, handpick


async def move(member, old, new, reason="Promotion"):
    """Give the new rank first, so a failure never leaves someone without a rank."""
    try:
        await member.add_roles(discord.Object(id=new.id), reason=reason)
    except discord.HTTPException:
        return False
    if old:
        try:
            await member.remove_roles(discord.Object(id=old.id), reason=reason)
        except discord.HTTPException:
            print(f"Could not remove old rank {old.id} from {member.id}")
    return True


def line(template, member, old, new, seconds):
    return designs.fill(template, {
        "user": member.mention, "name": discord.utils.escape_markdown(member.display_name),
        "old": old.mention if old else "no rank", "new": new.mention if new else "",
        "time": core.duration(seconds)})[:300]


def pages(guild, auto, handpick, failed=()):
    """Split a long list into several messages: [(members to ping, embeds)]."""
    c = settings(guild.id)
    rows = [(m, line(c["line"], m, old, new, s)) for m, old, new, s in auto]
    if not rows:
        rows = [(None, c["empty"])]
    if handpick:
        rows.append((None, "\n" + c["handpick_title"]))
        rows += [(m, line(c["handpick_line"], m, old, new, s)) for m, old, new, s in handpick]
    if failed:
        rows.append((None, "\n⚠️ Could not change roles for: " + " ".join(m.mention for m in failed[:30])))
    chunks = [[]]
    for member, text in rows:
        if chunks[-1] and (len(chunks[-1]) >= 40 or sum(len(t) + 1 for _, t in chunks[-1]) + len(text) > 3000):
            chunks.append([])
        chunks[-1].append((member, text))
    design = designs.load(guild.id, "promotion")
    out = []
    for n, chunk in enumerate(chunks):
        values = {"list": "\n".join(t for _, t in chunk), "total": len(auto), "week": f"<t:{int(time.time())}:D>"}
        shown = design if n == 0 else {**design, "title": "", "text": "{list}", "banner": "", "thumbnail": ""}
        out.append(([m for m, _ in chunk if m], designs.embeds(guild.id, shown, values)))
    return out


async def run(guild, since, until):
    c = settings(guild.id)
    channel = guild.get_channel(c["channel"] or 0)
    if not channel or len(ladder(guild)) < 2:
        return
    auto, handpick = await candidates(guild, since, until)
    done, failed = [], []
    for found in auto:
        if await move(found[0], found[1], found[2]):
            done.append(found)
        else:
            failed.append(found[0])
    for people, out in pages(guild, done, handpick, failed):
        try:
            await channel.send(**cards.send(
                out, content=" ".join(m.mention for m in people) or None,
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False)))
        except discord.HTTPException as error:
            print("Promotion post error:", error)


async def tick(guild, now=None):
    """Run once when the weekly time has passed (also after the bot was offline)."""
    now = int(time.time()) if now is None else now
    since, until = shifts.previous_week_start(guild.id, now), shifts.week_start(guild.id, now)
    last = settings(guild.id)["last"]
    if last == until:
        return
    ready = (core.module_on(guild.id, "promotions") and settings(guild.id)["channel"]
             and len(ladder(guild)) >= 2)
    put(guild.id, last=until)  # saved first, so nobody is ever promoted twice for one week
    # last is None on a new setup: wait for the next time instead of promoting straight away
    if last is not None and until > last and ready:
        await run(guild, since, until)


# ---------- Handpicking ----------
promotion = app_commands.Group(name="promotion", description="Promotions", guild_only=True)


@promotion.command(name="handpick", description="Promote someone yourself (one rank up, or pick the rank)")
@core.access("promotions", True)
async def handpick(i: discord.Interaction, member: discord.Member, rank: discord.Role = None):
    ranks = ladder(i.guild)
    n = rank_of(member, ranks)
    old = ranks[n] if n is not None else None
    if rank is None:
        nxt = 0 if n is None else n + 1
        rank = ranks[nxt] if nxt < len(ranks) else None
    error = None
    if not ranks:
        error = "No ranks chosen yet. Set them in /dashboard > Promotions."
    elif rank is None:
        error = "They already have the highest rank."
    elif rank not in ranks:
        error = "That role is not one of the ranks."
    elif old == rank:
        error = "They already have that rank."
    elif not i.user.guild_permissions.administrator and (
            member.id == i.user.id or rank >= i.user.top_role):
        error = "You can only promote others, to ranks below your own."
    if error:
        return await i.response.send_message(error, ephemeral=True)
    await i.response.defer(ephemeral=True)
    if not await move(member, old, rank):
        return await i.followup.send("I couldn't change their role. My role must be above the ranks.", ephemeral=True)
    await announce(i, member, "promotion_single", "Promoted", old=old.mention if old else "no rank", new=rank.mention)


async def announce(i, member, design, done, **values):
    """Post the rank change in the promotion channel (or here) and tell the person who did it."""
    channel = i.guild.get_channel(settings(i.guild_id)["channel"] or 0) or i.channel
    out = designs.render(i.guild_id, design, user=member.mention, by=i.user.mention, **values)
    try:
        await channel.send(**cards.send(
            out, content=member.mention,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False)))
    except discord.HTTPException:
        return await i.followup.send(f"{done}, but I can't post in the promotion channel.", ephemeral=True)
    await i.followup.send(f"{done}.", ephemeral=True)


async def step(i, member, up, reason=None, kind=None):
    """Move someone exactly one rank up (/promote) or down (/infract)."""
    ranks = ladder(i.guild)
    n = rank_of(member, ranks)
    old = new = None
    if n is not None:
        old = ranks[n]
        target = n + 1 if up else n - 1
        new = ranks[target] if 0 <= target < len(ranks) else None
    error = None
    if not ranks:
        error = "No ranks chosen yet. Set them in /dashboard > Promotions."
    elif old is None:
        error = "They don't have a rank yet. Use /promotion handpick to give them one."
    elif new is None:
        error = f"They already have the {'highest' if up else 'lowest'} rank."
    elif not i.user.guild_permissions.administrator and (
            member.id == i.user.id or (new if up else old) >= i.user.top_role):
        error = f"You can only {'promote' if up else 'infract'} others, with ranks below your own."
    elif not (old.is_assignable() and new.is_assignable()):
        error = "I couldn't change their role. My role must be above the ranks."
    if error:
        return await i.response.send_message(error, ephemeral=True)
    await i.response.defer(ephemeral=True)
    if not await move(member, old, new, "Promotion" if up else "Infraction"):
        return await i.followup.send("I couldn't change their role. My role must be above the ranks.", ephemeral=True)
    values = {"old": old.mention, "new": new.mention}
    if up:
        return await announce(i, member, "promotion_single", "Promoted", **values)
    nr = core.db_write("INSERT INTO infractions(guild,user,type,reason,issued_by,time) VALUES(?,?,?,?,?,?)",
                       i.guild_id, member.id, kind, reason, i.user.id, int(time.time())).lastrowid
    total = core.db_read("SELECT COUNT(*) FROM infractions WHERE guild=? AND user=?", i.guild_id, member.id)[0][0]
    await announce(i, member, "infraction", "Infracted", reason=reason, type=kind, number=nr, total=total, **values)


@app_commands.command(name="promote", description="Move someone one rank up")
@app_commands.guild_only()
@core.access("promotions", True)
async def promote(i: discord.Interaction, member: discord.Member):
    await step(i, member, True)


@app_commands.command(name="infract", description="Give an infraction: move someone one rank down")
@app_commands.guild_only()
@app_commands.rename(kind="type")
@app_commands.choices(kind=[app_commands.Choice(name=t, value=t) for t in INFRACTION_TYPES])
@core.access("promotions", True)
async def infract(i: discord.Interaction, member: discord.Member,
                  reason: app_commands.Range[str, 1, 500] = "No reason given", kind: str = "Strike"):
    await step(i, member, False, reason, kind)


# ---------- Dashboard ----------
def status(guild):
    c = settings(guild.id)
    ranks = ladder(guild)
    upcoming = shifts.next_week_start(guild.id, int(time.time()))
    lines = [f"Every **{DAYS[c['day']]} at {c['time']}** Copenhagen time. Next: <t:{upcoming}:F>",
             f"Channel: {'<#%s>' % c['channel'] if c['channel'] else '**Not set**'}",
             f"Ranks (lowest first): {' → '.join(r.mention for r in ranks) or '**Not set**'}",
             "Handpicked from: " + (f"<@&{c['handpick_from']}> and above" if c["handpick_from"] else "nobody (all automatic)"),
             "", "Rank order follows your server's role list. The quota week restarts at the same time."]
    return core.make_embed("🎖️ Weekly promotions", "\n".join(lines))


class Dashboard(AdminView):
    def __init__(self, guild):
        super().__init__(timeout=900)
        c = settings(guild.id)
        role_type = discord.SelectDefaultValueType.role

        ranks = discord.ui.RoleSelect(placeholder="Rank roles (choose all of them)", min_values=0, max_values=25, row=0,
                                      default_values=[discord.SelectDefaultValue(id=r.id, type=role_type)
                                                      for r in ladder(guild)])

        async def chose_ranks(i):
            bad = [r.name for r in ranks.values if not r.is_assignable() or r.permissions.administrator]
            if bad:
                return await i.response.send_message(
                    f"I can't use: {', '.join(bad)}. Ranks must be below the bot's role and not admin roles.",
                    ephemeral=True)
            await self.change(i, ranks=[r.id for r in ranks.values])
        ranks.callback = chose_ranks

        extra = {}
        if c["handpick_from"] and guild.get_role(c["handpick_from"]):
            extra["default_values"] = [discord.SelectDefaultValue(id=c["handpick_from"], type=role_type)]
        cut = discord.ui.RoleSelect(placeholder="Handpicked from this rank and up", min_values=0, row=1, **extra)

        async def chose_cut(i):
            role = cut.values[0] if cut.values else None
            if role and role.id not in settings(i.guild_id)["ranks"]:
                return await i.response.send_message("Choose one of your rank roles.", ephemeral=True)
            await self.change(i, handpick_from=role.id if role else None)
        cut.callback = chose_cut

        extra = {}
        if c["channel"]:
            extra["default_values"] = [discord.SelectDefaultValue(id=c["channel"],
                                                                  type=discord.SelectDefaultValueType.channel)]
        channel = discord.ui.ChannelSelect(channel_types=[discord.ChannelType.text], placeholder="Promotion channel",
                                           min_values=0, row=2, **extra)
        channel.callback = lambda i: self.change(i, channel=channel.values[0].id if channel.values else None)
        for item in (ranks, cut, channel):
            self.add_item(item)

    async def change(self, i, **values):
        put(i.guild_id, **values)
        await i.response.edit_message(embed=status(i.guild), view=Dashboard(i.guild))

    @discord.ui.button(label="Day & time", emoji="📅", row=3)
    async def when(self, i, button):
        c = settings(i.guild_id)

        async def done(i, v):
            day = next((n for n, d in enumerate(DAYS) if v["day"] and d.lower().startswith(v["day"].lower())), None)
            clock = shifts.parse_time(v["time"])
            if day is None or len(v["day"]) < 3 or not clock:
                return await i.response.send_message("Use a day like Friday and a time like 20:00.", ephemeral=True)
            put(i.guild_id, day=day, time=clock)
            put(i.guild_id, last=shifts.week_start(i.guild_id, int(time.time())))  # don't run for the past
            await i.response.edit_message(embed=status(i.guild), view=Dashboard(i.guild))
        await i.response.send_modal(TextModal("When (Copenhagen time)", [
            ("day", "Day", DAYS[c["day"]], 9, True), ("time", "Time, e.g. 20:00", c["time"], 5, True)], done))

    @discord.ui.button(label="List format", emoji="✏️", row=3)
    async def lines(self, i, button):
        c = settings(i.guild_id)

        async def done(i, v):
            put(i.guild_id, **v)
            await i.response.send_message("Saved. Use **Preview list** to see it.", ephemeral=True)
        await i.response.send_modal(TextModal("Use {user} {name} {old} {new} {time}", [
            ("line", "Line for each promotion", c["line"], 200, True),
            ("handpick_title", "Heading for handpicked", c["handpick_title"], 100, True),
            ("handpick_line", "Line for each handpick candidate", c["handpick_line"], 200, True),
            ("empty", "Text when nobody is promoted", c["empty"], 200, True)], done))

    @discord.ui.button(label="Edit messages", row=3)
    async def messages(self, i, button):
        await i.response.send_message("Which message?", view=designs.Picker(("promotion", "promotion_single", "infraction")),
                                      ephemeral=True)

    @discord.ui.button(label="Preview list", emoji="👁️", style=discord.ButtonStyle.success, row=3)
    async def preview(self, i, button):
        """What would happen if the week ended now. Changes nothing."""
        await i.response.defer(ephemeral=True)
        now = int(time.time())
        auto, handpick = await candidates(i.guild, shifts.week_start(i.guild_id, now), now)
        for _, out in pages(i.guild, auto, handpick)[:3]:
            await i.followup.send(**cards.send(out, content="Preview only, nobody is promoted or pinged.",
                                              allowed_mentions=core.NO_PINGS), ephemeral=True)
