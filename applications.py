"""Applications: custom types and questions, review with accept/deny. Set up in /dashboard."""
import json
import re

import discord

import designs
import pics
from tickets import STYLES, AdminView, TextModal, with_pictures

DEFAULT = {"title": "📋 FBI Applications", "description": "Choose a position to apply for.", "color": "0B2A5B",
           "placeholder": "Choose a position...", "accept": "Congratulations, your application was accepted!",
           "deny": "Unfortunately your application was denied.", "mode": "buttons", "channel": None, "banner": "", "image": "", "thumbnail": "",
           "reviewer": None, "next": 2,
           "types": [{"id": 1, "label": "Special Agent", "emoji": "🕵️", "description": "Join the FBI",
                      "style": "blue", "role": None, "open": True,
                      "questions": ["Your name and age (in character)?", "Previous experience?",
                                    "Why do you want to join?"]}]}
db = None
enabled = None
drafts = {}  # (guild, user, type) -> answers so far


def setup(connection, is_enabled):
    global db, enabled
    db, enabled = connection, is_enabled
    db.executescript("""
    CREATE TABLE IF NOT EXISTS app_config(guild INTEGER PRIMARY KEY, data TEXT);
    CREATE TABLE IF NOT EXISTS applications(id INTEGER PRIMARY KEY, guild INT, user INT, type INT,
      status TEXT DEFAULT 'Pending');
    """)
    if "answers" not in [r[1] for r in db.execute("PRAGMA table_info(applications)")]:
        with db:
            db.execute("ALTER TABLE applications ADD COLUMN answers TEXT")


def load(guild):
    r = db.execute("SELECT data FROM app_config WHERE guild=?", (guild,)).fetchone()
    return {**json.loads(json.dumps(DEFAULT)), **(json.loads(r[0]) if r else {})}


def save(guild, c):
    with db:
        db.execute("INSERT OR REPLACE INTO app_config VALUES(?,?)", (guild, json.dumps(c)))


def find(c, key):
    return next((t for t in c["types"] if t["id"] == key), None)


def pending(guild, user, key):
    return db.execute("SELECT 1 FROM applications WHERE guild=? AND user=? AND type=? AND status='Pending'",
                      (guild, user, key)).fetchone()


# ---------- Applying ----------
async def start(i, key, page=0):
    c = load(i.guild_id)
    t = find(c, key)
    if not enabled(i.guild_id) or not t or not t["open"]:
        return await i.response.send_message("Applications for this position are closed.", ephemeral=True)
    if pending(i.guild_id, i.user.id, key):
        return await i.response.send_message("You already have a pending application.", ephemeral=True)
    await i.response.send_modal(Questions(i, t, page))


class Questions(discord.ui.Modal):
    def __init__(self, i, t, page):
        super().__init__(title=f"{t['label'][:35]} ({page + 1}/{(len(t['questions']) + 4) // 5})")
        self.t, self.page, self.who = t, page, (i.guild_id, i.user.id, t["id"])
        if page == 0:
            drafts[self.who] = []
        self.boxes = [discord.ui.TextInput(label=q, style=discord.TextStyle.paragraph, max_length=300)
                      for q in t["questions"][page * 5:page * 5 + 5]]
        for box in self.boxes:
            self.add_item(box)

    async def on_submit(self, i):
        answers = drafts.get(self.who)
        if answers is None or len(answers) != self.page * 5:
            return await i.response.send_message("Please start the application again.", ephemeral=True)
        answers += [(b.label, b.value) for b in self.boxes]
        if len(self.t["questions"]) > len(answers):
            view = discord.ui.View(timeout=None)
            button = discord.ui.Button(label="Continue", style=discord.ButtonStyle.primary)
            button.callback = lambda x: start(x, self.t["id"], self.page + 1)
            view.add_item(button)
            return await i.response.send_message("Saved. Continue to the next page.", view=view, ephemeral=True)
        await submit(i, self.t, drafts.pop(self.who))


def review_card(guild, nr, position, user, answers):
    c = load(guild)
    out = designs.render(guild, "app_review", number=nr, position=position, user=user)
    if not out or not (out[-1].title or out[-1].description):
        out = [pics.Card(title=f"Application #{nr}: {position}"[:100], color=int(c["color"], 16))]
    for question, answer in answers:
        out[-1].add_field(name=question, value=answer, inline=False)
    return out


async def submit(i, t, answers):
    c = load(i.guild_id)
    channel = i.guild.get_channel(c["channel"] or 0)
    if not channel:
        return await i.response.send_message("An admin must choose a review channel in /dashboard.", ephemeral=True)
    if pending(i.guild_id, i.user.id, t["id"]):
        return await i.response.send_message("You already have a pending application.", ephemeral=True)
    await i.response.defer(ephemeral=True)
    with db:
        nr = db.execute("INSERT INTO applications(guild,user,type,answers) VALUES(?,?,?,?)",
                        (i.guild_id, i.user.id, t["id"], json.dumps(answers))).lastrowid
    out = review_card(i.guild_id, nr, t.get("label", "Application"), i.user.mention, answers)
    view = discord.ui.View(timeout=None)
    view.add_item(Review("accept", nr, i.guild_id))
    view.add_item(Review("deny", nr, i.guild_id))
    try:
        await channel.send(**pics.message(out, view))
    except discord.HTTPException:
        with db:
            db.execute("DELETE FROM applications WHERE id=?", (nr,))
        return await i.followup.send("Could not send your application. Contact an admin.", ephemeral=True)
    await i.followup.send("✅ Your application has been sent.", ephemeral=True)


def can_review(i):
    return i.user.guild_permissions.administrator or any(r.id == load(i.guild_id)["reviewer"] for r in i.user.roles)


class Review(discord.ui.DynamicItem[discord.ui.Button], template=r"app:(?P<what>accept|deny):(?P<nr>\d+)"):
    def __init__(self, what, nr, guild=None):
        self.what, self.nr = what, nr
        label, emoji, style = (designs.control_info(designs.load(guild, "app_review"), "app_review", what)
                               if guild else designs.CONTROLS["app_review"][what])
        super().__init__(discord.ui.Button(label=label, emoji=emoji or None, style=STYLES[style],
                                           custom_id=f"app:{what}:{nr}"))

    @classmethod
    async def from_custom_id(cls, i, item, match: re.Match):
        return cls(match["what"], int(match["nr"]))

    async def callback(self, i):
        if not can_review(i):
            return await i.response.send_message("Only reviewers can do that.", ephemeral=True)
        message = i.message

        async def done(i, v):
            await decide(i, message, self.what, self.nr, v["reason"])
        await i.response.send_modal(TextModal(self.what.title(), [("reason", "Reason (optional)", "", 500, False)], done))


async def decide(i, message, what, nr, reason):
    status = "Accepted" if what == "accept" else "Denied"
    await i.response.defer(ephemeral=True)
    row = db.execute("SELECT user, type, answers FROM applications WHERE id=? AND guild=?", (nr, i.guild_id)).fetchone()
    with db:
        changed = db.execute("UPDATE applications SET status=? WHERE id=? AND guild=? AND status='Pending'",
                             (status, nr, i.guild_id)).rowcount
    if not changed:
        return await i.followup.send("Already handled.", ephemeral=True)
    c = load(i.guild_id)
    t = find(c, row[1]) or {}
    notes = []
    try:
        member = await i.guild.fetch_member(row[0])
        if what == "accept" and t.get("role"):
            try:
                await member.add_roles(discord.Object(id=t["role"]))
            except discord.HTTPException:
                notes.append("Role not given: move the bot's role above it.")
        try:
            await member.send(f"**{i.guild.name}**: {c[what]}" + (f"\nReason: {reason}" if reason else ""))
        except discord.HTTPException:
            notes.append("Could not DM the applicant.")
    except discord.HTTPException:
        notes.append("The applicant is no longer in the server.")
    if message.flags.components_v2:
        out = review_card(i.guild_id, nr, t.get("label", "Application"), f"<@{row[0]}>", json.loads(row[2] or "[]"))
    else:
        out = pics.restore(message.embeds)
    e = out[-1]
    e.title = f"{e.title or 'Application'} [{status}]"[:256]
    e.set_footer(text=f"{status} by {i.user.display_name}" + (f": {reason}" if reason else "")[:150])
    try:
        await message.edit(**pics.update(message, out))
    except discord.HTTPException:
        # embed too long with the decision added: just remove the buttons
        if not message.flags.components_v2:
            await message.edit(view=None)
    await i.followup.send(" ".join([f"{status}."] + notes), ephemeral=True)


# ---------- Panel ----------
class Apply(discord.ui.DynamicItem[discord.ui.Button], template=r"app:open:(?P<key>\d+)"):
    def __init__(self, key, t=None):
        t = t or {}
        self.key = key
        super().__init__(discord.ui.Button(label=t.get("label", "Apply"), emoji=t.get("emoji") or None,
                                           style=STYLES[t.get("style", "blue")], custom_id=f"app:open:{key}"))

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(int(match["key"]))

    async def callback(self, i):
        await start(i, self.key)


class ApplySelect(discord.ui.DynamicItem[discord.ui.Select], template=r"app:select"):
    def __init__(self, c=None, item=None):
        super().__init__(item or discord.ui.Select(
            custom_id="app:select", placeholder=c["placeholder"],
            options=[discord.SelectOption(label=t["label"], value=str(t["id"]), emoji=t["emoji"] or None,
                                          description=t["description"] or None) for t in c["types"]]))

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(item=item)

    async def callback(self, i):
        await start(i, int(self.item.values[0]))


def embed(c):
    return discord.Embed(title=c["title"], description=c["description"], color=int(c["color"], 16))


def panel_view(c):
    view = discord.ui.View(timeout=None)
    if c["mode"] == "dropdown":
        view.add_item(ApplySelect(c))
    else:
        for t in c["types"]:
            view.add_item(Apply(t["id"], t))
    return view


# ---------- Dashboard ----------
def status(c):
    e = embed(c)
    e.add_field(name="Type", value=c["mode"])
    e.add_field(name="Review channel", value=f"<#{c['channel']}>" if c["channel"] else "Not set")
    e.add_field(name="Reviewer role", value=f"<@&{c['reviewer']}>" if c["reviewer"] else "Admins only")
    for t in c["types"]:
        role = f"<@&{t['role']}>" if t["role"] else "none"
        e.add_field(name=f"{t['emoji']} {t['label']}"[:256], inline=False,
                    value=f"{'Open' if t['open'] else 'Closed'}, {len(t['questions'])} questions, role: {role}")
    return e


class AppDashboard(AdminView):
    def __init__(self, guild):
        super().__init__(timeout=None)
        c = load(guild)
        channel = discord.ui.ChannelSelect(channel_types=[discord.ChannelType.text], placeholder="Review channel", row=0)
        channel.callback = lambda i: self.change(i, channel=channel.values[0].id)
        role = discord.ui.RoleSelect(placeholder="Reviewer role", row=1)
        role.callback = lambda i: self.change(i, reviewer=role.values[0].id)
        self.add_item(channel)
        self.add_item(role)
        if c["types"]:
            pick = discord.ui.Select(placeholder="Edit a position (questions, role...)", row=2, options=[
                discord.SelectOption(label=t["label"], value=str(t["id"])) for t in c["types"]])
            pick.callback = lambda i: self.open_type(i, int(pick.values[0]))
            self.add_item(pick)

    async def change(self, i, **values):
        c = {**load(i.guild_id), **values}
        save(i.guild_id, c)
        await i.response.edit_message(embed=status(c), view=AppDashboard(i.guild_id))

    async def open_type(self, i, key):
        await i.response.send_message("Editing position:", view=TypeEditor(i.guild_id, key), ephemeral=True)

    @discord.ui.button(label="Edit text", row=3)
    async def text(self, i, button):
        c = load(i.guild_id)

        async def done(i, v):
            v["color"] = v["color"].lstrip("#")
            if not re.fullmatch(r"[0-9a-fA-F]{6}", v["color"]):
                v["color"] = c["color"]
            await self.change(i, **v)
        await i.response.send_modal(TextModal("Panel text", [
            ("title", "Title", c["title"], 100, True), ("description", "Description", c["description"], 2000, True),
            ("color", "Color (hex)", c["color"], 7, True),
            ("accept", "DM when accepted", c["accept"], 1000, True),
            ("deny", "DM when denied", c["deny"], 1000, True)], done))

    @discord.ui.button(label="Add position", row=3)
    async def add(self, i, button):
        c = load(i.guild_id)
        if len(c["types"]) >= 10:
            return await i.response.send_message("Maximum 10 positions.", ephemeral=True)
        t = {**DEFAULT["types"][0], "id": c["next"], "label": f"New position {c['next']}", "emoji": "📋"}
        await self.change(i, types=c["types"] + [t], next=c["next"] + 1)

    @discord.ui.button(label="Buttons / Dropdown", row=3)
    async def mode(self, i, button):
        await self.change(i, mode="dropdown" if load(i.guild_id)["mode"] == "buttons" else "buttons")

    @discord.ui.button(label="Pictures", emoji="🖼️", row=3)
    async def pictures(self, i, button):
        async def done(i, changed):
            save(i.guild_id, {**load(i.guild_id), **changed})
            await i.followup.send("Pictures saved. Send the panel again to show them.", ephemeral=True)
        await i.response.send_modal(pics.Upload(("banner", "image", "thumbnail"), load(i.guild_id), done))

    @discord.ui.button(label="Send panel here", style=discord.ButtonStyle.success, row=3)
    async def send(self, i, button):
        c = load(i.guild_id)
        if not c["types"] or not c["channel"]:
            return await i.response.send_message("Choose a review channel and add a position first.", ephemeral=True)
        try:
            out = with_pictures(c, embed(c))
            await i.channel.send(**pics.message(out, panel_view(c)))
        except discord.HTTPException:
            return await i.response.send_message("Could not send. Check emojis and permissions.", ephemeral=True)
        await i.response.send_message("Panel sent.", ephemeral=True)


class TypeEditor(AdminView):
    def __init__(self, guild, key):
        super().__init__(timeout=None)
        self.key = key
        role = discord.ui.RoleSelect(placeholder="Role given when accepted", min_values=0, row=0)
        role.callback = lambda i: self.change(i, role=role.values[0].id if role.values else None)
        self.add_item(role)

    async def change(self, i, **values):
        c = load(i.guild_id)
        t = find(c, self.key)
        if not t:
            return await i.response.send_message("That position was deleted.", ephemeral=True)
        t.update(values)
        save(i.guild_id, c)
        await i.response.send_message("Saved.", ephemeral=True)

    @discord.ui.button(label="Name & look", row=1)
    async def look(self, i, button):
        t = find(load(i.guild_id), self.key) or DEFAULT["types"][0]

        async def done(i, v):
            v["style"] = v["style"].lower() if v["style"].lower() in STYLES else "blue"
            await self.change(i, **v)
        await i.response.send_modal(TextModal("Position", [
            ("label", "Name", t["label"], 80, True), ("emoji", "Emoji", t["emoji"], 60, False),
            ("description", "Dropdown description", t["description"], 100, False),
            ("style", "Button color: blue, grey, green, red", t["style"], 5, False)], done))

    @discord.ui.button(label="Questions", row=1)
    async def questions(self, i, button):
        t = find(load(i.guild_id), self.key) or DEFAULT["types"][0]

        async def done(i, v):
            lines = [q.strip() for q in v["q"].splitlines() if q.strip()]
            if not 1 <= len(lines) <= 15 or any(len(q) > 45 for q in lines):
                return await i.response.send_message("Use 1-15 questions, max 45 characters each.", ephemeral=True)
            await self.change(i, questions=lines)
        await i.response.send_modal(TextModal("Questions", [
            ("q", "One per line (max 15, 45 chars each)", "\n".join(t["questions"]), 700, True)], done))

    @discord.ui.button(label="Open / Close", row=1)
    async def toggle(self, i, button):
        t = find(load(i.guild_id), self.key) or {"open": False}
        await self.change(i, open=not t["open"])

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.danger, row=1)
    async def delete(self, i, button):
        c = load(i.guild_id)
        c["types"] = [t for t in c["types"] if t["id"] != self.key]
        save(i.guild_id, c)
        await i.response.edit_message(content="Position deleted.", view=None)
