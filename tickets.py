"""Ticket panel: buttons or dropdown, fully editable from /dashboard."""
import asyncio
import json
import re

import discord

STYLES = {"blue": discord.ButtonStyle.primary, "grey": discord.ButtonStyle.secondary,
          "green": discord.ButtonStyle.success, "red": discord.ButtonStyle.danger}
DEFAULT = {"title": "🎫 FBI Support", "description": "Choose a category to open a ticket.", "color": "0B2A5B",
           "placeholder": "Choose a category...", "welcome": "Describe your case and an agent will help you.",
           "mode": "buttons", "staff": None, "banner": "", "image": "", "thumbnail": "", "inside_banner": "", "category": None, "log": None, "next": 3,
           "options": [{"id": 1, "label": "General Support", "emoji": "❓", "description": "Questions", "style": "blue"},
                       {"id": 2, "label": "Report", "emoji": "🚨", "description": "Report a person", "style": "red"}]}
db = None          # set by setup()
enabled = None     # function(guild_id) -> bool
opening = set()    # stops double clicks creating two tickets


def setup(connection, is_enabled):
    global db, enabled
    db, enabled = connection, is_enabled
    db.executescript("""
    CREATE TABLE IF NOT EXISTS ticket_config(guild INTEGER PRIMARY KEY, data TEXT);
    CREATE TABLE IF NOT EXISTS tickets(channel INTEGER PRIMARY KEY, guild INT, user INT);
    """)


def load(guild):
    r = db.execute("SELECT data FROM ticket_config WHERE guild=?", (guild,)).fetchone()
    return {**json.loads(json.dumps(DEFAULT)), **(json.loads(r[0]) if r else {})}


def save(guild, data):
    with db:
        db.execute("INSERT OR REPLACE INTO ticket_config VALUES(?,?)", (guild, json.dumps(data)))


def panel_embed(c):
    return discord.Embed(title=c["title"], description=c["description"], color=int(c["color"], 16))


def with_pictures(c, main, banner="banner", guild=None):
    """A picture above the text is its own embed; the other pictures sit on the main embed."""
    import pics  # pics -> core only, imported late to keep this module first
    import pings
    main.description = pings.link(guild, main.description)
    out = []
    if pics.url(c.get(banner)):
        out.append(discord.Embed(color=main.color).set_image(url=pics.url(c[banner])))
    if banner == "banner":
        if pics.url(c.get("image")):
            main.set_image(url=pics.url(c["image"]))
        if pics.url(c.get("thumbnail")):
            main.set_thumbnail(url=pics.url(c["thumbnail"]))
    return pings.Out(out + [main], pings.found(main.description))


def panel_embeds(c, guild=None):
    return with_pictures(c, panel_embed(c), guild=guild)


# ---------- Panel ----------
class OpenButton(discord.ui.DynamicItem[discord.ui.Button], template=r"ticket:open:(?P<key>\d+)"):
    def __init__(self, key, option=None):
        o = option or {}
        self.key = key
        super().__init__(discord.ui.Button(label=o.get("label", "Ticket"), emoji=o.get("emoji") or None,
                                           style=STYLES[o.get("style", "blue")], custom_id=f"ticket:open:{key}"))

    @classmethod
    async def from_custom_id(cls, i, item, match: re.Match):
        return cls(int(match["key"]))

    async def callback(self, i):
        await open_ticket(i, self.key)


class OpenSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"ticket:select"):
    def __init__(self, c=None, item=None):
        super().__init__(item or discord.ui.Select(
            custom_id="ticket:select", placeholder=c["placeholder"],
            options=[discord.SelectOption(label=o["label"], value=str(o["id"]), emoji=o["emoji"] or None,
                                          description=o["description"] or None) for o in c["options"]]))

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(item=item)

    async def callback(self, i):
        await open_ticket(i, int(self.item.values[0]))


def panel_view(c):
    view = discord.ui.View(timeout=None)
    if c["mode"] == "dropdown":
        view.add_item(OpenSelect(c))
    else:
        for o in c["options"]:
            view.add_item(OpenButton(o["id"], o))
    return view


async def open_ticket(i, key):
    c = load(i.guild_id)
    option = next((o for o in c["options"] if o["id"] == key), None)
    if not enabled(i.guild_id) or not option:
        return await i.response.send_message("This option is not available.", ephemeral=True)
    staff = i.guild.get_role(c["staff"] or 0)  # without one, only the opener and administrators see the ticket
    for row in db.execute("SELECT channel FROM tickets WHERE guild=? AND user=?", (i.guild_id, i.user.id)).fetchall():
        if i.guild.get_channel(row[0]):
            return await i.response.send_message(f"You already have a ticket: <#{row[0]}>", ephemeral=True)
    who = (i.guild_id, i.user.id)
    if who in opening:
        return await i.response.send_message("Your ticket is being created.", ephemeral=True)
    opening.add(who)
    try:
        await i.response.defer(ephemeral=True)
        see = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                                          attach_files=True)
        overwrites = {i.guild.default_role: discord.PermissionOverwrite(view_channel=False),
                      i.user: see, i.guild.me: see}
        if staff:
            overwrites[staff] = see
        channel = await i.guild.create_text_channel(
            f"ticket-{i.user.name}", category=i.guild.get_channel(c["category"] or 0),
            overwrites=overwrites)
        with db:
            db.execute("INSERT INTO tickets VALUES(?,?,?)", (channel.id, i.guild_id, i.user.id))
        e = discord.Embed(title=option["label"], description=c["welcome"], color=int(c["color"], 16))
        import cards
        out = with_pictures(c, e, "inside_banner", i.guild)
        await channel.send(**cards.send(out, CloseView(i.guild_id),
                                        f"{i.user.mention} {staff.mention}" if staff else i.user.mention,
                                        discord.AllowedMentions(users=True, roles=True)))
        await i.followup.send(f"Ticket created: {channel.mention}", ephemeral=True)
    finally:
        opening.discard(who)


class CloseView(discord.ui.View):
    def __init__(self, guild=None):
        super().__init__(timeout=None)
        if guild:
            import designs  # designs imports this module
            label, emoji, style = designs.control_info(designs.load(guild, "ticket_close"), "ticket_close", "close")
            self.close.label, self.close.emoji, self.close.style = label, emoji or None, STYLES[style]

    @discord.ui.button(label="Close ticket", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="ticket:close")
    async def close(self, i, button):
        c = load(i.guild_id)
        row = db.execute("SELECT user FROM tickets WHERE channel=?", (i.channel_id,)).fetchone()
        staff = i.user.guild_permissions.administrator or any(r.id == c["staff"] for r in i.user.roles)
        if not row or not (staff or i.user.id == row[0]):
            return await i.response.send_message("You cannot close this ticket.", ephemeral=True)
        import cards
        import designs
        out = designs.render(i.guild_id, "ticket_close")
        await i.response.send_message(**cards.send(out))
        log = i.guild.get_channel(c["log"] or 0)
        if log:
            await log.send(f"🔒 #{i.channel.name}: opened by <@{row[0]}>, closed by {i.user.mention}",
                           allowed_mentions=discord.AllowedMentions.none())
        await asyncio.sleep(5)
        await i.channel.delete()
        with db:
            db.execute("DELETE FROM tickets WHERE channel=?", (i.channel_id,))


# ---------- Dashboard ----------
class AdminView(discord.ui.View):
    async def interaction_check(self, i):
        return i.user.guild_permissions.administrator


class TextModal(discord.ui.Modal):
    def __init__(self, title, fields, done):
        super().__init__(title=title)
        self.done, self.inputs = done, {}
        for key, label, value, limit, required in fields:
            box = discord.ui.TextInput(label=label, default=value, max_length=limit, required=required,
                                       style=discord.TextStyle.paragraph if limit > 100 else discord.TextStyle.short)
            self.inputs[key] = box
            self.add_item(box)

    async def on_submit(self, i):
        await self.done(i, {k: v.value.strip() for k, v in self.inputs.items()})


def status(c):
    names = ", ".join(o["label"] for o in c["options"]) or "none"
    e = panel_embed(c)
    e.add_field(name="Type", value=c["mode"])
    e.add_field(name="Staff role", value=f"<@&{c['staff']}>" if c["staff"] else "Not set")
    e.add_field(name="Ticket category", value=f"<#{c['category']}>" if c["category"] else "Not set")
    e.add_field(name="Log channel", value=f"<#{c['log']}>" if c["log"] else "Not set")
    e.add_field(name="Options", value=names, inline=False)
    return e


class TicketDashboard(AdminView):
    def __init__(self, guild):
        super().__init__(timeout=900)
        c = load(guild)
        for row, (key, label, types) in enumerate((("staff", "Staff role", None),
                ("category", "Ticket category", [discord.ChannelType.category]),
                ("log", "Ticket log channel", [discord.ChannelType.text]))):
            item = (discord.ui.ChannelSelect(channel_types=types, placeholder=label, row=row) if types
                    else discord.ui.RoleSelect(placeholder=label, row=row))
            item.callback = lambda i, k=key, s=item: self.change(i, **{k: s.values[0].id})
            self.add_item(item)
        if c["options"]:
            pick = discord.ui.Select(placeholder="Edit or delete an option", row=3, options=[
                discord.SelectOption(label=o["label"], value=str(o["id"])) for o in c["options"]])
            pick.callback = lambda i: self.edit_option(i, int(pick.values[0]))
            self.add_item(pick)

    async def change(self, i, **values):
        c = {**load(i.guild_id), **values}
        save(i.guild_id, c)
        await i.response.edit_message(embed=status(c), view=TicketDashboard(i.guild_id))

    @discord.ui.button(label="Edit text", row=4)
    async def text(self, i, button):
        c = load(i.guild_id)

        async def done(i, v):
            if not re.fullmatch(r"#?[0-9a-fA-F]{6}", v["color"]):
                v["color"] = c["color"]
            v["color"] = v["color"].lstrip("#")
            await self.change(i, **v)
        await i.response.send_modal(TextModal("Panel text", [
            ("title", "Title", c["title"], 100, True), ("description", "Description", c["description"], 2000, True),
            ("color", "Color (hex)", c["color"], 7, True), ("placeholder", "Dropdown text", c["placeholder"], 100, True),
            ("welcome", "Message inside new tickets", c["welcome"], 2000, True)], done))

    async def edit_option(self, i, key):
        c = load(i.guild_id)
        o = next((o for o in c["options"] if o["id"] == key), {})

        async def done(i, v):
            c = load(i.guild_id)
            options = c["options"]
            old = next((x for x in options if x["id"] == key), None)
            if not v["label"]:
                options = [x for x in options if x["id"] != key]
            else:
                v["style"] = v["style"].lower() if v["style"].lower() in STYLES else "blue"
                if old:
                    old.update(v)
                elif len(options) < 10:
                    options.append({"id": c["next"], **v})
                    c["next"] += 1
            await self.change(i, options=options, next=c["next"])
        await i.response.send_modal(TextModal("Ticket option", [
            ("label", "Name (leave empty to delete)", o.get("label", ""), 80, False),
            ("emoji", "Emoji", o.get("emoji", "🎫"), 60, False),
            ("description", "Dropdown description", o.get("description", ""), 100, False),
            ("style", "Button color: blue, grey, green, red", o.get("style", "blue"), 5, False)], done))

    @discord.ui.button(label="Add option", row=4)
    async def add(self, i, button):
        await self.edit_option(i, 0)

    @discord.ui.button(label="Buttons / Dropdown", row=4)
    async def mode(self, i, button):
        await self.change(i, mode="dropdown" if load(i.guild_id)["mode"] == "buttons" else "buttons")

    @discord.ui.button(label="Pictures", emoji="🖼️", row=4)
    async def pictures(self, i, button):
        import pics

        async def done(i, changed):
            save(i.guild_id, {**load(i.guild_id), **changed})
            await i.followup.send("Pictures saved. Send the panel again to show them.", ephemeral=True)
        await i.response.send_modal(pics.Upload(("banner", "image", "thumbnail", "inside_banner"),
                                                load(i.guild_id), done))

    @discord.ui.button(label="Send panel here", style=discord.ButtonStyle.success, row=4)
    async def send(self, i, button):
        c = load(i.guild_id)
        if not c["options"] or not c["staff"]:
            return await i.response.send_message("Choose a staff role and add an option first.", ephemeral=True)
        try:
            import cards
            await i.channel.send(**cards.send(panel_embeds(c, i.guild), panel_view(c)))
        except discord.HTTPException:
            return await i.response.send_message("Could not send. Check emojis and bot permissions.", ephemeral=True)
        await i.response.send_message("Panel sent.", ephemeral=True)
