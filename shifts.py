"""Shift manager: start, break, resume, end, weekly quota."""
import time

import discord
from discord import app_commands

import callsigns
import core
import designs
import pics
from tickets import AdminView, TextModal

DEFAULT = {"quota": 180}  # minutes per week


def setup():
    core.db.execute("CREATE TABLE IF NOT EXISTS shifts(id INTEGER PRIMARY KEY, guild INT, user INT, start INT, stop INT)")
    columns = [r[1] for r in core.db.execute("PRAGMA table_info(shifts)")]
    with core.db:
        if "break_start" not in columns:
            core.db.execute("ALTER TABLE shifts ADD COLUMN break_start INT")
        if "break_total" not in columns:
            core.db.execute("ALTER TABLE shifts ADD COLUMN break_total INT DEFAULT 0")


def settings(guild):
    return core.get_data(guild, "shifts", DEFAULT)


def week_start(now):
    """Monday 00:00 UTC (1 January 1970 was a Thursday)."""
    return now - (now + 3 * 86400) % (7 * 86400)


def active(guild, user):
    r = core.db_read("SELECT * FROM shifts WHERE guild=? AND user=? AND stop IS NULL", guild, user)
    return r[0] if r else None


def worked(row, now):
    end = row["stop"] or now
    pause = row["break_total"] or 0
    if row["break_start"] and not row["stop"]:
        pause += now - row["break_start"]
    return max(0, end - row["start"] - pause)


def week_total(guild, user, now):
    rows = core.db_read("SELECT * FROM shifts WHERE guild=? AND user=? AND start>=?", guild, user, week_start(now))
    return sum(worked(r, now) for r in rows)


def bar(done, goal):
    filled = min(10, done * 10 // goal) if goal else 10
    return "🟩" * filled + "⬜" * (10 - filled)


def status_embed(guild, user):
    now = int(time.time())
    row = active(guild, user)
    total, goal = week_total(guild, user, now), settings(guild)["quota"] * 60
    core.config(guild)
    lines = []
    if not row:
        lines.append("**Off duty**")
    elif row["break_start"]:
        lines.append(f"⏸️ **On break** since <t:{row['break_start']}:R>")
        lines.append(f"This shift: **{core.duration(worked(row, now))}**")
    else:
        # Discord counts this up live: the start time moved forward by the breaks taken
        lines.append(f"🟢 **On duty**, started <t:{row['start'] + (row['break_total'] or 0)}:R>")
        lines.append(f"This shift: **{core.duration(worked(row, now))}**")
    lines.append(f"\nThis week: **{core.duration(total)}** of {core.duration(goal)}\n{bar(total, goal)}")
    if total >= goal:
        lines.append("✅ Quota reached")
    else:
        lines.append(f"**{core.duration(goal - total)}** left")
        if row and not row["break_start"]:
            lines.append(f"You reach quota <t:{now + goal - total}:R> (<t:{now + goal - total}:t>)")
    return core.make_embed("⏱️ Your shift", "\n".join(lines))


async def act(i, action, announce=False):
    """start, break, resume, end or status."""
    if not await core.allowed(i, "shifts"):
        return
    guild, user, now = i.guild_id, i.user.id, int(time.time())
    row = active(guild, user)
    values = {"user": i.user.mention, "callsign": callsigns.tag(guild, user), "time": f"<t:{now}:t>"}
    error = None
    if action == "start":
        if row:
            error = "You are already on shift."
        else:
            core.db_write("INSERT INTO shifts(guild,user,start,break_total) VALUES(?,?,?,0)", guild, user, now)
    elif action != "status" and not row:
        error = "You are not on shift."
    elif action == "break":
        if row["break_start"]:
            error = "You are already on break."
        else:
            core.db_write("UPDATE shifts SET break_start=? WHERE id=?", now, row["id"])
    elif action == "resume":
        if not row["break_start"]:
            error = "You are not on break."
        else:
            values["break"] = core.duration(now - row["break_start"])
            core.db_write("UPDATE shifts SET break_total=break_total+?, break_start=NULL WHERE id=?",
                          now - row["break_start"], row["id"])
    elif action == "end":
        pause = now - row["break_start"] if row["break_start"] else 0
        core.db_write("UPDATE shifts SET stop=?, break_total=break_total+?, break_start=NULL WHERE id=?",
                      now, pause, row["id"])
        total, goal = week_total(guild, user, now), settings(guild)["quota"] * 60
        values.update(worked=core.duration(worked(row, now)), week=core.duration(total), quota=core.duration(goal),
                      left="✅ Quota reached" if total >= goal else f"{core.duration(goal - total)} left")
    if error:
        return await i.response.send_message(error, ephemeral=True)
    card = [status_embed(guild, user)]
    if action != "status":
        public = designs.render(guild, f"shift_{action}", **values)
        card = public + card
        if public:
            await core.log(i.guild, *public)
            if announce:
                return await i.response.send_message(embeds=public, files=pics.files(public),
                                                     allowed_mentions=core.NO_PINGS)
    await i.response.send_message(embeds=card, files=pics.files(card), view=designs.controls(guild, "shift_panel"),
                                  ephemeral=True)


for _action in designs.CONTROLS["shift_panel"]:
    designs.HANDLERS["shift_panel", _action] = lambda i, arg, a=_action: act(i, a)


shift = app_commands.Group(name="shift", description="Shift system", guild_only=True)


@shift.command(name="start", description="Start your shift")
async def shift_start(i: discord.Interaction):
    await act(i, "start", announce=True)


@shift.command(name="break", description="Start a break")
async def shift_break(i: discord.Interaction):
    await act(i, "break", announce=True)


@shift.command(name="resume", description="End your break")
async def shift_resume(i: discord.Interaction):
    await act(i, "resume", announce=True)


@shift.command(name="end", description="End your shift")
async def shift_end(i: discord.Interaction):
    await act(i, "end", announce=True)


@shift.command(name="time", description="Your shift timer and quota")
async def shift_time(i: discord.Interaction):
    await act(i, "status")


@shift.command(name="panel", description="Post the shift manager in this channel")
@core.access("shifts", True)
async def shift_panel(i: discord.Interaction):
    quota = core.duration(settings(i.guild_id)["quota"] * 60)
    out = designs.render(i.guild_id, "shift_panel", quota=quota)
    await i.channel.send(embeds=out, files=pics.files(out), view=designs.controls(i.guild_id, "shift_panel"))
    await i.response.send_message("Shift panel posted.", ephemeral=True)


@shift.command(name="active", description="See who is on duty")
@core.access("shifts")
async def shift_active(i: discord.Interaction):
    r = core.db_read("SELECT * FROM shifts WHERE guild=? AND stop IS NULL ORDER BY start", i.guild_id)
    text = "\n".join(f"<@{v['user']}>{callsigns.tag(i.guild_id, v['user'])} "
                     + ("on break" if v["break_start"] else f"since <t:{v['start']}:R>") for v in r[:40])
    await i.response.send_message(embed=core.make_embed("Agents on duty", text or "Nobody is on duty."))


@shift.command(name="leaderboard", description="Total shift time")
@core.access("shifts")
async def shift_top(i: discord.Interaction):
    r = core.db_read("SELECT user, SUM(stop-start-IFNULL(break_total,0)) AS total FROM shifts "
                     "WHERE guild=? AND stop IS NOT NULL GROUP BY user ORDER BY total DESC LIMIT 10", i.guild_id)
    text = "\n".join(f"**{n}.** <@{v['user']}>: {core.duration(v['total'])}" for n, v in enumerate(r, 1))
    await i.response.send_message(embed=core.make_embed("🏆 Top 10 shift time", text or "No shifts yet."))


class Dashboard(AdminView):
    @discord.ui.button(label="Weekly quota")
    async def quota(self, i, button):
        async def done(i, v):
            try:
                hours = float(v["hours"].replace(",", "."))
                if not 0 < hours <= 168:
                    raise ValueError
            except ValueError:
                return await i.response.send_message("Type a number of hours, e.g. 3 or 2.5.", ephemeral=True)
            core.put_data(i.guild_id, "shifts", {"quota": round(hours * 60)})
            await i.response.send_message(f"Quota is now {core.duration(round(hours * 60))} per week.", ephemeral=True)
        current = f"{settings(i.guild_id)['quota'] / 60:g}"
        await i.response.send_modal(TextModal("Weekly quota", [("hours", "Hours per week", current, 5, True)], done))

    @discord.ui.button(label="Edit shift messages")
    async def messages(self, i, button):
        keys = [k for k in designs.DEFAULTS if k.startswith("shift_")]
        await i.response.send_message("Which message?", view=designs.Picker(keys), ephemeral=True)
