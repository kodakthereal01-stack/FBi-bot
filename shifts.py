"""Shift manager: start, break, resume, end, weekly quota."""
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands

import callsigns
import core
import designs
import pics
from tickets import AdminView, TextModal

# quota is in minutes per week
DEFAULT = {"quota": 180, "role": None, "start_channel": None, "end_channel": None}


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


TZ = ZoneInfo("Europe/Copenhagen")
DAY, TIME = 4, "20:00"  # Friday: the quota week and the promotions turn over together


def parse_time(text):
    m = re.fullmatch(r"([01]?\d|2[0-3])[:.]([0-5]\d)", text.strip())
    return f"{int(m[1]):02}:{m[2]}" if m else None


def week_start(guild, now, weeks=0):
    """The last weekly turnover (Copenhagen time), or `weeks` turnovers away from it."""
    c = core.get_data(guild, "promotions", {"day": DAY, "time": TIME})
    hour, minute = map(int, c["time"].split(":"))
    local = datetime.fromtimestamp(now, TZ)
    start = (local - timedelta(days=(local.weekday() - c["day"]) % 7)).replace(hour=hour, minute=minute, second=0,
                                                                               microsecond=0)
    if start.timestamp() > now:
        start -= timedelta(days=7)
    # whole days in local time, so it stays at the same clock time across summer time
    return int((start + timedelta(weeks=weeks)).timestamp())


def previous_week_start(guild, now):
    return week_start(guild, now, -1)


def next_week_start(guild, now):
    return week_start(guild, now, 1)


def active(guild, user):
    r = core.db_read("SELECT * FROM shifts WHERE guild=? AND user=? AND stop IS NULL", guild, user)
    return r[0] if r else None


def worked(row, now):
    end = row["stop"] or now
    pause = row["break_total"] or 0
    if row["break_start"] and not row["stop"]:
        pause += now - row["break_start"]
    return max(0, end - row["start"] - pause)


def total_between(guild, user, since, until):
    """Time on duty inside a window. A shift crossing the edge is split between both weeks."""
    rows = core.db_read("SELECT * FROM shifts WHERE guild=? AND user=? AND start<? AND (stop IS NULL OR stop>?)",
                        guild, user, until, since)
    total = 0
    for r in rows:
        end = r["stop"] or until
        inside = min(end, until) - max(r["start"], since)
        if end > r["start"] and inside > 0:
            total += worked(r, until) * inside // (end - r["start"])
    return total


def week_total(guild, user, now):
    return total_between(guild, user, week_start(guild, now), now)


def bar(done, goal):
    filled = min(10, done * 10 // goal) if goal else 10
    return "🟩" * filled + "⬜" * (10 - filled)


def status_embeds(guild, member):
    now = int(time.time())
    row = active(guild, member.id)
    total, goal = week_total(guild, member.id, now), settings(guild)["quota"] * 60
    if not row:
        state = "**Off duty**"
    elif row["break_start"]:
        state = f"⏸️ **On break** since <t:{row['break_start']}:R>\nThis shift: **{core.duration(worked(row, now))}**"
    else:
        # Discord counts this up live: the start time moved forward by the breaks taken
        state = (f"🟢 **On duty**, started <t:{row['start'] + (row['break_total'] or 0)}:R>\n"
                 f"This shift: **{core.duration(worked(row, now))}**")
    if total >= goal:
        left = "✅ Quota reached"
    else:
        left = f"**{core.duration(goal - total)}** until you reach the quota"
        if row and not row["break_start"]:
            left += f"\nYou reach quota <t:{now + goal - total}:R> (<t:{now + goal - total}:t>)"
    return designs.render(guild, "shift_status", user=member.mention, callsign=callsigns.tag(guild, member.id),
                          state=state, week=core.duration(total), quota=core.duration(goal), bar=bar(total, goal),
                          left=left, resets=f"<t:{next_week_start(guild, now)}:F>")


def channel_for(guild, action):
    """Start and end can each have their own channel. Everything else goes to the shift log channel."""
    chosen = settings(guild.id).get(f"{action}_channel") if action in ("start", "end") else None
    return guild.get_channel(chosen or core.config(guild.id)["log_channel"] or 0)


async def post(channel, out):
    if not channel or not out:
        return False
    try:
        await channel.send(embeds=out, files=pics.files(out), allowed_mentions=core.NO_PINGS)
        return True
    except discord.HTTPException as error:
        print("Shift log error:", error)
        return False


async def duty_role(i, on_duty):
    role_id = settings(i.guild_id)["role"]
    if not role_id:
        return
    change = i.user.add_roles if on_duty else i.user.remove_roles
    try:
        await change(discord.Object(id=role_id), reason="Shift")
    except discord.HTTPException:
        await i.followup.send("I couldn't change your on-duty role. My role needs **Manage Roles** and must be "
                              "above the on-duty role.", ephemeral=True)


async def act(i, action, card=0):
    """start, break, resume, end or status.

    The shift manager is a normal message in the channel. `card` is the member it belongs to (0 for the shared
    panel and slash commands, which post a new one). The owner's clicks update it in place.
    """
    if card and card != i.user.id:
        return await i.response.send_message("That is someone else's shift. Use `/shift manage` for yours.",
                                             ephemeral=True)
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
                      started=f"<t:{row['start']}:t>", breaks=core.duration((row["break_total"] or 0) + pause),
                      left="✅ Quota reached" if total >= goal else f"{core.duration(goal - total)} left")
    if error:
        return await i.response.send_message(error, ephemeral=True)

    on_break = bool((r := active(guild, user)) and r["break_start"])
    channel = channel_for(i.guild, action) if action != "status" else None
    out = status_embeds(guild, i.user)
    if action != "status" and not channel:
        # no channel chosen for posts: show what happened on the card itself
        out = designs.render(guild, f"shift_{action}", **values) + out
    view = designs.controls(guild, "shift_panel", user, on_break=on_break)
    if card:
        await i.response.edit_message(embeds=out, attachments=pics.files(out), view=view)
    else:
        await i.response.send_message(embeds=out, files=pics.files(out), view=view, allowed_mentions=core.NO_PINGS)
    if channel:
        key = f"shift_log_{action}" if action in ("start", "end") else f"shift_{action}"
        await post(channel, designs.render(guild, key, **values))
    if action in ("start", "end"):
        await duty_role(i, action == "start")


for _action in designs.CONTROLS["shift_panel"]:
    designs.HANDLERS["shift_panel", _action] = lambda i, arg, a=_action: act(i, a, arg)


shift = app_commands.Group(name="shift", description="Shift system", guild_only=True)


@shift.command(name="start", description="Start your shift")
async def shift_start(i: discord.Interaction):
    await act(i, "start")


@shift.command(name="break", description="Start a break")
async def shift_break(i: discord.Interaction):
    await act(i, "break")


@shift.command(name="resume", description="End your break")
async def shift_resume(i: discord.Interaction):
    await act(i, "resume")


@shift.command(name="end", description="End your shift")
async def shift_end(i: discord.Interaction):
    await act(i, "end")


@shift.command(name="manage", description="Your shift manager, timer and quota")
async def shift_manage(i: discord.Interaction):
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
    out = designs.render(i.guild_id, "shift_active", list=text or "Nobody is on duty.")
    await i.response.send_message(embeds=out, files=pics.files(out))


@shift.command(name="leaderboard", description="Total shift time")
@core.access("shifts")
async def shift_top(i: discord.Interaction):
    r = core.db_read("SELECT user, SUM(stop-start-IFNULL(break_total,0)) AS total FROM shifts "
                     "WHERE guild=? AND stop IS NOT NULL GROUP BY user ORDER BY total DESC LIMIT 10", i.guild_id)
    text = "\n".join(f"**{n}.** <@{v['user']}>: {core.duration(v['total'])}" for n, v in enumerate(r, 1))
    out = designs.render(i.guild_id, "shift_top", list=text or "No shifts yet.")
    await i.response.send_message(embeds=out, files=pics.files(out))


class Dashboard(AdminView):
    def __init__(self, guild):
        super().__init__(timeout=900)
        c = settings(guild)
        kinds = discord.SelectDefaultValueType
        for row, (key, label) in enumerate((("role", "On-duty role"), ("start_channel", "Channel for shift STARTS"),
                                            ("end_channel", "Channel for shift ENDS"))):
            extra = {"placeholder": label, "min_values": 0, "row": row}
            if c[key]:
                extra["default_values"] = [discord.SelectDefaultValue(
                    id=c[key], type=kinds.role if key == "role" else kinds.channel)]
            item = (discord.ui.RoleSelect(**extra) if key == "role"
                    else discord.ui.ChannelSelect(channel_types=[discord.ChannelType.text], **extra))
            item.callback = lambda i, k=key, s=item: self.choose(i, k, s.values[0] if s.values else None)
            self.add_item(item)

    async def choose(self, i, key, value):
        if key == "role" and value and (not value.is_assignable() or value.permissions.administrator):
            return await i.response.send_message(
                "I can't use that role. It must be below the bot's role and not an admin role.", ephemeral=True)
        core.put_data(i.guild_id, "shifts", {**settings(i.guild_id), key: value.id if value else None})
        await i.response.send_message("Saved.", ephemeral=True)

    @discord.ui.button(label="Weekly quota", row=3)
    async def quota(self, i, button):
        async def done(i, v):
            try:
                hours = float(v["hours"].replace(",", "."))
                if not 0 < hours <= 168:
                    raise ValueError
            except ValueError:
                return await i.response.send_message("Type a number of hours, e.g. 3 or 2.5.", ephemeral=True)
            core.put_data(i.guild_id, "shifts", {**settings(i.guild_id), "quota": round(hours * 60)})
            await i.response.send_message(f"Quota is now {core.duration(round(hours * 60))} per week.", ephemeral=True)
        current = f"{settings(i.guild_id)['quota'] / 60:g}"
        await i.response.send_modal(TextModal("Weekly quota", [("hours", "Hours per week", current, 5, True)], done))

    @discord.ui.button(label="Edit shift messages", row=3)
    async def messages(self, i, button):
        keys = [k for k in designs.DEFAULTS if k.startswith("shift_")]
        await i.response.send_message("Which message?", view=designs.Picker(keys), ephemeral=True)
