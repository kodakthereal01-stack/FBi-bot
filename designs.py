"""Editable messages (text, color, pictures) and panel controls (buttons or dropdown)."""
import re

import discord

import core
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
}

# control id -> (label, emoji, color)
CONTROLS = {
    "shift_panel": {"start": ("Start shift", "🟢", "green"), "break": ("Start break", "⏸️", "grey"),
                    "resume": ("End break", "▶️", "blue"), "end": ("End shift", "🔴", "red"),
                    "status": ("My time", "⏱️", "grey")},
    "callsign_panel": {"set": ("Set callsign", "📟", "blue"), "list": ("Callsign list", "📋", "grey"),
                       "remove": ("Remove mine", "🗑️", "red")},
    "deploy_vote": {"yes": ("I'm attending", "✅", "green"), "no": ("Not attending", "✖️", "grey"),
                    "start": ("Start deployment", "🚨", "blue"), "cancel": ("Cancel vote", "🛑", "red")},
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
    if core.good_url(banner):
        out.append(discord.Embed(color=color).set_image(url=banner))
    title, text = fill(design.get("title"), values)[:256], fill(design.get("text"), values)[:4096]
    if title or text or core.good_url(image) or core.good_url(thumb):
        e = discord.Embed(title=title or None, description=text or None, color=color)
        footer = design.get("footer") or c["footer"]
        if footer and (title or text):
            e.set_footer(text=fill(footer, values)[:2048])
        if core.good_url(image):
            e.set_image(url=image)
        if core.good_url(thumb):
            e.set_thumbnail(url=thumb)
        out.append(e)
    return out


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
        if self.panel != "deploy_vote" and not i.message.flags.ephemeral:
            await i.message.edit(view=controls(i.guild_id, self.panel, self.arg))


def controls(guild, panel, arg=0):
    design = load(guild, panel)
    view = discord.ui.View(timeout=None)
    if design.get("mode") == "dropdown":
        options = []
        for action in CONTROLS[panel]:
            label, emoji, _ = control_info(design, panel, action)
            options.append(discord.SelectOption(label=label, value=action, emoji=emoji or None))
        view.add_item(ControlSelect(panel, arg, discord.ui.Select(
            custom_id=f"ctlsel:{panel}:{arg}", placeholder="Choose an action...", options=options)))
    else:
        for action in CONTROLS[panel]:
            view.add_item(Control(panel, action, arg, *control_info(design, panel, action)))
    return view


# ---------- Editor ----------
def text_fields(d):
    return [("title", "Title", d.get("title", ""), 256, False), ("text", "Text", d.get("text", ""), 4000, False),
            ("color", "Color (hex, empty = server color)", d.get("color", ""), 7, False),
            ("footer", "Footer (empty = server footer)", d.get("footer", ""), 200, False)]


def picture_fields(d):
    return [("banner", "Picture ABOVE the text (image link)", d.get("banner", ""), 1000, False),
            ("image", "Picture UNDER the text (image link)", d.get("image", ""), 1000, False),
            ("thumbnail", "Small corner picture (image link)", d.get("thumbnail", ""), 1000, False)]


def check(values):
    """Return an error message, or None and normalise the color."""
    color = values.get("color", "").lstrip("#")
    if color and not re.fullmatch(r"[0-9a-fA-F]{6}", color):
        return "Color must be hex, e.g. 0B2A5B."
    if "color" in values:
        values["color"] = color
    for key in ("banner", "image", "thumbnail", "inside_banner"):
        if values.get(key) and values[key] != "{avatar}" and not core.good_url(values[key]):
            return "Pictures must be a link starting with https://"
    return None


def preview_text(key):
    d = DEFAULTS[key]
    return f"**Editing: {d['name']}**" + (f"\nYou can use: {d['hint']}" if d["hint"] else "")


class Editor(AdminView):
    def __init__(self, guild, key):
        super().__init__(timeout=900)
        self.key = key
        if key not in CONTROLS:
            self.remove_item(self.mode)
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
            return await i.response.send_message("A message needs a title, text or picture.", ephemeral=True)
        save(i.guild_id, self.key, new)
        try:
            await i.response.edit_message(content=preview_text(self.key), view=Editor(i.guild_id, self.key),
                                          embeds=embeds(i.guild_id, load(i.guild_id, self.key)))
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
        await self.form(i, "Pictures", picture_fields(load(i.guild_id, self.key)))

    @discord.ui.button(label="Buttons / Dropdown", row=0)
    async def mode(self, i, button):
        mode = load(i.guild_id, self.key).get("mode")
        await self.update(i, mode="buttons" if mode == "dropdown" else "dropdown")

    @discord.ui.button(label="Reset", style=discord.ButtonStyle.danger, row=0)
    async def reset(self, i, button):
        core.db_write("DELETE FROM store WHERE guild=? AND key=?", i.guild_id, f"design:{self.key}")
        await self.update(i)


async def open_editor(i, key):
    await i.response.send_message(preview_text(key), embeds=embeds(i.guild_id, load(i.guild_id, key)),
                                  view=Editor(i.guild_id, key), ephemeral=True)


class Picker(AdminView):
    """Dropdown of messages to edit."""
    def __init__(self, keys=tuple(DEFAULTS)):
        super().__init__(timeout=900)
        pick = discord.ui.Select(placeholder="Choose a message to edit", options=[
            discord.SelectOption(label=DEFAULTS[k]["name"], value=k) for k in keys])
        pick.callback = lambda i: open_editor(i, pick.values[0])
        self.add_item(pick)
