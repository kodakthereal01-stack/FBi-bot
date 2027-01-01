"""Editable messages (text, color, pictures) and panel controls (buttons or dropdown)."""
import re
import time

import discord

import cards
import core
import pics
import pings
from tickets import STYLES, AdminView, TextModal

FIELDS = ("title", "text", "color", "footer", "banner", "image", "thumbnail")


def message(name, title, text, hint="", **extra):
    return {"name": name, "hint": hint, "title": title, "text": text, "color": "", "footer": "",
            "banner": "", "image": "", "thumbnail": "", **extra}


DEFAULTS = {
    "shift_panel": message("Shift panel", "🕒 Shift Manager",
                           "Use the controls below to manage your shift.\nQuota: **{quota}** per week.", "{quota}"),
    "shift_start": message("Shift started", "🟢 Shift started", "{user}{callsign} went on duty {time}", "{user} {callsign} {time}"),
    "shift_break": message("Break started", "⏸️ Break started", "{user}{callsign} is on break since {time}", "{user} {callsign} {time}"),
    "shift_resume": message("Break ended", "▶️ Back on duty", "{user}{callsign} is back after a {break} break",
                            "{user} {callsign} {break}"),
    "shift_end": message("Shift ended", "🔴 Shift ended",
                         "{user}{callsign} was on duty for **{worked}**\nThis week: **{week}** of {quota}\n{left}",
                         "{user} {callsign} {worked} {week} {quota} {left}"),
    "callsign_panel": message("Callsign panel", "📟 Callsigns", "Set a callsign or look up the list."),
    "callsign_set": message("Callsign set", "📟 Callsign assigned", "{user} now has callsign **{callsign}**",
                            "{user} {callsign} {by}"),
    "callsign_list": message("Callsign list", "📋 Callsign list", "{list}\n\n{total} callsigns", "{list} {total}"),
    "deploy_vote": message("Deployment vote", "🗳️ Deployment vote",
                           "{host} wants to start a deployment.\n{info}\n\nAttending: **{votes}/{needed}**\n{voters}",
                           "{host} {info} {votes} {needed} {voters}"),
    "deploy_start": message("Deployment start", "🚨 Deployment started",
                            "Host: {host}\n{info}\nReport for duty now.", "{host} {info} {votes}"),
    "deploy_end": message("Deployment end", "🏁 Deployment ended", "{host} ended the deployment. Thank you.\n{info}",
                          "{host} {info}"),
    "welcome": message("Welcome message", "👋 Welcome to {server}", "Welcome {user}! You are member #{count}.",
                       "{user} {name} {server} {count}. Thumbnail can be {avatar}", thumbnail="{avatar}"),
    "shift_log_start": message("Channel post: shift started", "🟢 Shift started",
                               "{user}{callsign} started a shift at {time}", "{user} {callsign} {time}"),
    "shift_log_end": message("Channel post: shift ended", "🔴 Shift ended",
                             "{user}{callsign} ended their shift\nStarted: {started}\nOn duty: **{worked}** (breaks: {breaks})\n"
                             "This week: **{week}** of {quota}",
                             "{user} {callsign} {time} {started} {worked} {breaks} {week} {quota} {left}"),
    "shift_status": message("Shift manager (timer card)", "⏱️ Shift manager",
                            "{user}{callsign}\n{left}\n\n{state}\n\nThis week: **{week}** of {quota}\n{bar}\n"
                            "New week {resets}",
                            "{user} {callsign} {state} {week} {quota} {bar} {left} {resets}"),
    "shift_active": message("On duty list", "Agents on duty", "{list}", "{list}"),
    "shift_top": message("Shift leaderboard", "🏆 Top 10 shift time", "{list}", "{list}"),
    "warrant": message("Warrant", "🚨 Warrant #{number}: {suspect}",
                       "**Charge:** {charge}\n**Details:** {details}\n**Priority:** {priority}\n**Status:** {status}\n"
                       "**Issued by:** {issuer} {date}",
                       "{number} {suspect} {charge} {details} {priority} {status} {issuer} {date}"),
    "warrant_list": message("Warrant list", "Active warrants", "{list}", "{list}"),
    "loa_request": message("LOA request", "📅 LOA request #{number}",
                           "{user}\n**From:** {from}\n**To:** {to}\n**Reason:** {reason}",
                           "{number} {user} {from} {to} {reason}"),
    "loa_list": message("LOA list", "LOA", "{list}", "{list}"),
    "ticket_close": message("Closing a ticket", "🔒 Closing ticket", "Closing in 5 seconds..."),
    "app_review": message("Application to review", "Application #{number}: {position}", "{user}",
                          "{number} {position} {user}"),
    "promotion": message("Weekly promotion list", "🎖️ Weekly promotions", "{list}",
                         "{list} {total} {week}. Keep {list} in the text"),
    "promotion_single": message("Single promotion", "🎖️ Promotion",
                                "{user} has been promoted\n{old} → **{new}**\nBy {by}", "{user} {old} {new} {by}"),
    "infraction": message("Infraction", "⚠️ {type} #{number}",
                          "{user} has been infracted\n{old} → **{new}**\n**Reason:** {reason}\nBy {by}\n"
                          "Infractions on record: {total}",
                          "{user} {old} {new} {reason} {by} {type} {number} {total}"),
}
PANELS = ("shift_panel", "callsign_panel", "deploy_vote")  # these can be buttons or a dropdown

# control id -> (label, emoji, color)
CONTROLS = {
    "shift_panel": {"start": ("Start shift", "🟢", "green"), "break": ("Start break", "⏸️", "grey"),
                    "resume": ("End break", "▶️", "blue"), "end": ("End shift", "🔴", "red"),
                    "status": ("My time", "⏱️", "grey")},
    "callsign_panel": {"set": ("Set callsign", "📟", "blue"), "list": ("Callsign list", "📋", "grey"),
                       "remove": ("Remove mine", "🗑️", "red")},
    "deploy_vote": {"yes": ("I'm attending", "✅", "green"), "no": ("Not attending", "✖️", "grey"),
                    "start": ("Start deployment", "🚨", "blue"), "cancel": ("Cancel vote", "🛑", "red")},
    "loa_request": {"yes": ("Approve", "", "green"), "no": ("Deny", "", "red")},
    "ticket_close": {"close": ("Close ticket", "🔒", "red")},
    "app_review": {"accept": ("Accept", "", "green"), "deny": ("Deny", "", "red")},
}
HANDLERS = {}  # (panel, action) -> async function(interaction, arg)


def load(guild, key):
    return core.get_data(guild, f"design:{key}", DEFAULTS[key])


def save(guild, key, design):
    core.put_data(guild, f"design:{key}", {k: v for k, v in design.items() if k not in ("name", "hint")})


def fill(text, values):
    return re.sub(r"\{(\w+)\}", lambda m: str(values[m[1]]) if m[1] in values else m[0], text or "")


def embeds(guild, design, values=None):
    """A picture above the text is its own embed; Discord only puts images under text."""
    values = values or {}
    c = core.config(guild)
    color = int((design.get("color") or c["color"]).lstrip("#"), 16)
    out = []
    banner, image, thumb = (fill(design.get(k), values) for k in ("banner", "image", "thumbnail"))
    banner, image, thumb = pics.url(banner), pics.url(image), pics.url(thumb)
    if banner:
        out.append(discord.Embed(color=color).set_image(url=banner))
    written = pings.link(pings.guild_of(guild), design.get("text"))  # before filling in what members typed
    title, text = fill(design.get("title"), values)[:256], fill(written, values)[:4096]
    if title or text or image or thumb:
        e = discord.Embed(title=title or None, description=text or None, color=color)
        # with pictures, only a footer written for this message is shown, not the server's default one
        footer = design.get("footer") or ("" if banner or image else c["footer"])
        if footer and (title or text):
            e.set_footer(text=fill(footer, values)[:2048])
        if image:
            e.set_image(url=image)
        if thumb:
            e.set_thumbnail(url=thumb)
        out.append(e)
    return pings.Out(out, pings.found(written))


def render(guild, key, **values):
    return embeds(guild, load(guild, key), values)


# ---------- Panel controls ----------
def control_info(design, panel, action):
    label, emoji, style = CONTROLS[panel][action]
    custom = design.get("buttons", {}).get(action, {})
    return custom.get("label") or label, custom.get("emoji", emoji), custom.get("style") or style


async def run(i, panel, action, arg):
    handler = HANDLERS.get((panel, action))
    if handler:
        await handler(i, arg)


class Control(discord.ui.DynamicItem[discord.ui.Button],
              template=r"ctl:(?P<panel>[a-z_]+):(?P<action>[a-z]+):(?P<arg>\d+)"):
    def __init__(self, panel, action, arg, label=None, emoji=None, style="grey"):
        self.panel, self.action, self.arg = panel, action, arg
        super().__init__(discord.ui.Button(label=label or action, emoji=emoji or None, style=STYLES[style],
                                           custom_id=f"ctl:{panel}:{action}:{arg}"))

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(match["panel"], match["action"], int(match["arg"]))

    async def callback(self, i):
        await run(i, self.panel, self.action, self.arg)


class ControlSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"ctlsel:(?P<panel>[a-z_]+):(?P<arg>\d+)"):
    def __init__(self, panel, arg, item):
        self.panel, self.arg = panel, arg
        super().__init__(item)

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(match["panel"], int(match["arg"]), item)

    async def callback(self, i):
        await run(i, self.panel, self.item.values[0], self.arg)
        if self.panel != "deploy_vote" and not self.arg and not i.message.flags.ephemeral:
            await i.message.edit(**cards.swap(i.message, controls(i.guild_id, self.panel, self.arg)))


def controls(guild, panel, arg=0, on_break=False):
    design = load(guild, panel)
    # "End break" is only offered to someone who is on break
    actions = [a for a in CONTROLS[panel] if on_break or (panel, a) != ("shift_panel", "resume")]
    view = discord.ui.View(timeout=None)
    if design.get("mode") == "dropdown":
        options = []
        for action in actions:
            label, emoji, _ = control_info(design, panel, action)
            options.append(discord.SelectOption(label=label, value=action, emoji=emoji or None))
        view.add_item(ControlSelect(panel, arg, discord.ui.Select(
            custom_id=f"ctlsel:{panel}:{arg}", placeholder="Choose an action...", options=options)))
    else:
        for action in actions:
            view.add_item(Control(panel, action, arg, *control_info(design, panel, action)))
    return view


# ---------- Previews ----------
def samples(i):
    """Example values, so a preview looks like the real message."""
    now = int(time.time())
    me = i.user.mention
    return {"user": me, "name": i.user.display_name, "server": i.guild.name, "count": i.guild.member_count,
            "avatar": i.user.display_avatar.url, "callsign": " [A-12]", "by": me, "host": me, "issuer": me,
            "time": f"<t:{now}:t>", "started": f"<t:{now - 7500}:t>", "date": f"<t:{now}:d>", "break": "0h 10m",
            "breaks": "0h 10m", "worked": "1h 55m", "week": "1h 55m", "quota": "3h 0m", "left": "1h 5m left",
            "bar": "🟩🟩🟩🟩🟩🟩⬜⬜⬜⬜", "state": f"🟢 **On duty**, started <t:{now - 6900}:R>",
            "info": "SSU at the main station", "votes": 3, "needed": 5, "voters": me, "number": 12,
            "suspect": "John Doe", "charge": "Bank robbery", "details": "Last seen downtown", "priority": "High",
            "status": "Active", "from": "01-01-2027", "to": "07-01-2027", "reason": "Vacation",
            "position": "Special Agent", "list": f"**A-12** {me}", "total": 1, "old": "Cadet", "new": "Agent",
            "resets": f"<t:{now + 200000}:F>", "type": "Strike"}


def me_line(i):
    return f"{i.user.mention} Cadet → **Agent** (3h 20m)"


def sample_embeds(i, key):
    values = samples(i)
    if key == "promotion":
        values.update(list=me_line(i), week=f"<t:{int(time.time())}:D>")
    if key == "callsign_set":
        values["callsign"] = "A-12"
    return embeds(i.guild_id, load(i.guild_id, key), values)


def mock(view):
    """A copy of a view that looks the same but does nothing when used."""
    copy = discord.ui.View(timeout=900)

    async def answer(i):
        await i.response.send_message("This is only a preview.", ephemeral=True)
    for child in view.children:
        item = getattr(child, "item", child)
        if isinstance(item, discord.ui.Button):
            new = discord.ui.Button(label=item.label, emoji=item.emoji, url=item.url,
                                    style=item.style)
        else:
            new = discord.ui.Select(placeholder=item.placeholder, options=list(item.options))
        if not getattr(new, "url", None):
            new.callback = answer
        copy.add_item(new)
    return copy


async def show(i, content, out, view=None):
    extra = {"view": mock(view)} if view and view.children else {}
    if not (content or out or extra):
        content = "Nothing to show yet."
    await i.response.send_message(**cards.send(out, extra.get("view"), content, core.NO_PINGS), ephemeral=True)


async def preview(i, key):
    await show(i, None, sample_embeds(i, key), controls(i.guild_id, key) if key in CONTROLS else None)


# ---------- Editor ----------
def text_fields(d):
    return [("title", "Title", d.get("title", ""), 256, False), ("text", "Text", d.get("text", ""), 4000, False),
            ("color", "Color (hex, empty = server color)", d.get("color", ""), 7, False),
            ("footer", "Footer (empty = server footer)", d.get("footer", ""), 200, False)]


def check(values):
    """Return an error message, or None and normalise the color."""
    color = values.get("color", "").lstrip("#")
    if color and not re.fullmatch(r"[0-9a-fA-F]{6}", color):
        return "Color must be hex, e.g. 0B2A5B."
    if "color" in values:
        values["color"] = color
    return None


def preview_text(key):
    d = DEFAULTS[key]
    return f"**Editing: {d['name']}**" + (f"\nYou can use: {d['hint']}" if d["hint"] else "")


class Editor(AdminView):
    def __init__(self, guild, key):
        super().__init__(timeout=900)
        self.key = key
        if key not in PANELS:
            self.remove_item(self.mode)
        if key not in CONTROLS:
            return
        design = load(guild, key)
        pick = discord.ui.Select(placeholder="Rename or recolor a button", row=1, options=[
            discord.SelectOption(label=control_info(design, key, a)[0], value=a) for a in CONTROLS[key]])
        pick.callback = lambda i: self.edit_control(i, pick.values[0])
        self.add_item(pick)

    async def update(self, i, **values):
        old = load(i.guild_id, self.key)
        new = {**old, **values}
        if not any(new.get(k) for k in ("title", "text", "banner", "image")):
            send = i.followup.send if i.response.is_done() else i.response.send_message
            return await send("A message needs a title, text or picture.", ephemeral=True)
        save(i.guild_id, self.key, new)
        try:
            await pics.edit(i, **cards.edit(i.message, sample_embeds(i, self.key), Editor(i.guild_id, self.key),
                                            preview_text(self.key), controls_inside=False))
        except discord.HTTPException:
            save(i.guild_id, self.key, old)
            await i.followup.send("Discord rejected that. Check the picture links and emoji.", ephemeral=True)

    async def form(self, i, title, fields):
        async def done(i, v):
            error = check(v)
            if error:
                return await i.response.send_message(error, ephemeral=True)
            await self.update(i, **v)
        await i.response.send_modal(TextModal(title, fields, done))

    async def edit_control(self, i, action):
        label, emoji, style = control_info(load(i.guild_id, self.key), self.key, action)

        async def done(i, v):
            if not core.good_emoji(v["emoji"]):
                return await i.response.send_message("Use a real emoji, or leave it empty.", ephemeral=True)
            v["style"] = v["style"].lower() if v["style"].lower() in STYLES else style
            buttons = load(i.guild_id, self.key).get("buttons", {})
            await self.update(i, buttons={**buttons, action: v})
        await i.response.send_modal(TextModal("Button", [
            ("label", "Name", label, 80, True), ("emoji", "Emoji", emoji, 60, False),
            ("style", "Color: blue, grey, green, red", style, 5, False)], done))

    @discord.ui.button(label="Edit text", row=0)
    async def text(self, i, button):
        await self.form(i, "Message text", text_fields(load(i.guild_id, self.key)))

    @discord.ui.button(label="Pictures", emoji="🖼️", row=0)
    async def pictures(self, i, button):
        async def done(i, changed):
            await self.update(i, **changed)
        await i.response.send_modal(pics.Upload(("banner", "image", "thumbnail"), load(i.guild_id, self.key), done))

    @discord.ui.button(label="Buttons / Dropdown", row=0)
    async def mode(self, i, button):
        mode = load(i.guild_id, self.key).get("mode")
        await self.update(i, mode="buttons" if mode == "dropdown" else "dropdown")

    @discord.ui.button(label="Reset", style=discord.ButtonStyle.danger, row=0)
    async def reset(self, i, button):
        core.db_write("DELETE FROM store WHERE guild=? AND key=?", i.guild_id, f"design:{self.key}")
        await self.update(i)

    @discord.ui.button(label="Preview", emoji="👁️", style=discord.ButtonStyle.success, row=0)
    async def look(self, i, button):
        await preview(i, self.key)


async def open_editor(i, key):
    out = sample_embeds(i, key)
    await i.response.send_message(**cards.send(out, Editor(i.guild_id, key), preview_text(key), core.NO_PINGS,
                                               controls_inside=False), ephemeral=True)


class Picker(AdminView):
    """Dropdown of messages to edit."""
    def __init__(self, keys=tuple(DEFAULTS)):
        super().__init__(timeout=900)
        for start in range(0, len(keys), 25):  # Discord allows 25 options per dropdown
            pick = discord.ui.Select(placeholder="Choose a message to edit" if not start else "More messages", options=[
                discord.SelectOption(label=DEFAULTS[k]["name"], value=k) for k in keys[start:start + 25]])
            pick.callback = lambda i, s=pick: open_editor(i, s.values[0])
            self.add_item(pick)
