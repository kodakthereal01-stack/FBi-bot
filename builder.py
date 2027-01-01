"""Embed maker: send to a channel or DM, with buttons or a dropdown underneath."""
import discord
from discord import app_commands

import cards
import core
import designs
import pics
import pings
from tickets import STYLES, TextModal

DANGEROUS = discord.Permissions(administrator=True, manage_guild=True, manage_roles=True, manage_channels=True,
                                manage_messages=True, manage_webhooks=True, kick_members=True, ban_members=True,
                                moderate_members=True, mention_everyone=True)


def safe_role(role):
    return bool(role) and role.is_assignable() and not role.permissions.value & DANGEROUS.value


def stored(nr):
    return core.db_read("SELECT guild, data FROM store WHERE rowid=? AND key LIKE 'extra:%'", nr)


async def use(i, nr, index):
    """A button or dropdown choice under a sent message was used."""
    r = stored(nr)
    items = core.json.loads(r[0]["data"])["items"] if r else []
    if index >= len(items):
        return await i.response.send_message("This no longer works.", ephemeral=True)
    item = items[index]
    if item["kind"] != "role":
        return await i.response.send_message(item["value"], ephemeral=True, allowed_mentions=core.NO_PINGS)
    await i.response.defer(ephemeral=True)
    guild = i.client.get_guild(r[0]["guild"])
    role = guild and guild.get_role(int(item["value"]))
    if not safe_role(role):
        return await i.followup.send("That role can't be given. Tell an admin.", ephemeral=True)
    try:
        member = await guild.fetch_member(i.user.id)
        if member.get_role(role.id):
            await member.remove_roles(role)
            text = f"Removed **{role.name}**."
        else:
            await member.add_roles(role)
            text = f"You got **{role.name}**."
    except discord.HTTPException:
        text = "I couldn't change your role."
    await i.followup.send(text, ephemeral=True)


class Extra(discord.ui.DynamicItem[discord.ui.Button], template=r"extra:(?P<nr>\d+):(?P<index>\d+)"):
    def __init__(self, nr, index, item=None):
        item = item or {}
        self.nr, self.index = nr, index
        super().__init__(discord.ui.Button(label=item.get("label", "Button"), emoji=item.get("emoji") or None,
                                           style=STYLES[item.get("style", "blue")], custom_id=f"extra:{nr}:{index}"))

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(int(match["nr"]), int(match["index"]))

    async def callback(self, i):
        await use(i, self.nr, self.index)


class ExtraSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"extrasel:(?P<nr>\d+)"):
    def __init__(self, nr, item):
        self.nr = nr
        super().__init__(item)

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(int(match["nr"]), item)

    async def callback(self, i):
        await use(i, self.nr, int(self.item.values[0]))
        if not i.message.flags.ephemeral:
            r = stored(self.nr)
            if r:
                view = extras_view(self.nr, core.json.loads(r[0]["data"])["items"], "dropdown")
                await i.message.edit(**cards.swap(i.message, view))


def extras_view(nr, items, mode):
    view = discord.ui.View(timeout=None)
    if mode == "dropdown":
        view.add_item(ExtraSelect(nr, discord.ui.Select(
            custom_id=f"extrasel:{nr}", placeholder="Choose...", options=[
                discord.SelectOption(label=x["label"], value=str(n), emoji=x["emoji"] or None)
                for n, x in enumerate(items)])))
    else:
        for n, x in enumerate(items):
            if x["kind"] == "link":
                view.add_item(discord.ui.Button(label=x["label"], emoji=x["emoji"] or None, url=x["url"]))
            else:
                view.add_item(Extra(nr, n, x))
    return view


def parse_action(guild, author, text):
    """'https://...' is a link, 'role:Name' gives a role, anything else is a private reply."""
    if core.good_url(text) and len(text) <= 512:
        return {"kind": "link", "value": text, "url": text}, None
    if text.lower().startswith("role:"):
        wanted = text[5:].strip().lstrip("@")
        role = discord.utils.find(lambda r: r.name.lower() == wanted.lower() or f"<@&{r.id}>" == wanted
                                  or str(r.id) == wanted, guild.roles)
        if not safe_role(role):
            return None, "Role not found, has staff permissions, or is above the bot's role."
        if not author.guild_permissions.administrator and role >= author.top_role:
            return None, "You can only use roles below your own."
        return {"kind": "role", "value": str(role.id)}, None
    return {"kind": "reply", "value": text}, None


class Builder(discord.ui.View):
    def __init__(self, author, channel=None, member=None):
        super().__init__(timeout=1800)
        self.author, self.channel, self.member = author, channel, member
        self.design = {k: "" for k in designs.FIELDS}
        self.content, self.items, self.mode = "", [], "buttons"
        self.roles = []  # picked in the ping list

    async def interaction_check(self, i):
        return i.user.id == self.author.id

    def summary(self):
        to = self.member.mention if self.member else self.channel.mention if self.channel else "not chosen"
        names = ", ".join(x["label"] for x in self.items) or "none"
        under = "dropdown" if self.mode == "dropdown" else "buttons"
        ping = " ".join(f"<@&{r}>" for r in self.roles) or "none"
        return f"**Embed maker** (send to: {to})\nPing: {ping}\nUnder the message ({under}): {names}\n\n{self.content}"[:2000]

    def preview(self, guild):
        d = self.design
        return designs.embeds(guild, d) if any(d[k] for k in ("title", "text", "banner", "image", "thumbnail")) else []

    async def refresh(self, i):
        out = self.preview(i.guild_id)
        kwargs = cards.edit(i.message, out, self, self.summary(), controls_inside=False)
        await pics.edit(i, **{**kwargs, "allowed_mentions": core.NO_PINGS})

    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text],
                       placeholder="Send to a channel...", row=0)
    async def to_channel(self, i, select):
        self.channel, self.member = i.guild.get_channel(select.values[0].id), None
        await self.refresh(i)

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="...or DM a member", row=1)
    async def to_member(self, i, select):
        self.member, self.channel = select.values[0], None
        await self.refresh(i)

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Roles to ping...", min_values=0, max_values=10, row=4)
    async def to_ping(self, i, select):
        refused = [r.mention for r in select.values if not pings.allowed(i.user, r.id)]
        self.roles = [r.id for r in select.values if pings.allowed(i.user, r.id)]
        await self.refresh(i)
        if refused:
            await i.followup.send(f"You can't ping {' '.join(refused)}.", ephemeral=True,
                                  allowed_mentions=core.NO_PINGS)

    async def form(self, i, title, fields, apply):
        async def done(i, v):
            error = designs.check(v)
            if error:
                return await i.response.send_message(error, ephemeral=True)
            apply(v)
            await self.refresh(i)
        await i.response.send_modal(TextModal(title, fields, done))

    @discord.ui.button(label="Say (plain text)", emoji="💬", row=2)
    async def say(self, i, button):
        await self.form(i, "Message", [("content", "Text outside the embed", self.content, 1900, False)],
                        lambda v: setattr(self, "content", v["content"]))

    @discord.ui.button(label="Embed text", emoji="📝", row=2)
    async def text(self, i, button):
        await self.form(i, "Embed text", designs.text_fields(self.design), self.design.update)

    @discord.ui.button(label="Pictures", emoji="🖼️", row=2)
    async def pictures(self, i, button):
        async def done(i, changed):
            self.design.update(changed)
            await self.refresh(i)
        await i.response.send_modal(pics.Upload(("banner", "image", "thumbnail"), self.design, done))

    @discord.ui.button(label="Add button/option", emoji="➕", row=3)
    async def add(self, i, button):
        if len(self.items) >= 10:
            return await i.response.send_message("Maximum 10.", ephemeral=True)

        async def done(i, v):
            item, error = parse_action(i.guild, i.user, v["action"])
            if not error and not core.good_emoji(v["emoji"]):
                error = "Use a real emoji, or leave it empty."
            if error:
                return await i.response.send_message(error, ephemeral=True)
            style = v["style"].lower() if v["style"].lower() in STYLES else "blue"
            self.items.append({**item, "label": v["label"], "emoji": v["emoji"], "style": style})
            await self.refresh(i)
        await i.response.send_modal(TextModal("New button or option", [
            ("label", "Name", "", 80, True), ("emoji", "Emoji", "", 60, False),
            ("action", "Link, role:RoleName, or a private reply", "", 1000, True),
            ("style", "Color: blue, grey, green, red", "blue", 5, False)], done))

    @discord.ui.button(label="Remove last", row=3)
    async def remove(self, i, button):
        if self.items:
            self.items.pop()
        await self.refresh(i)

    @discord.ui.button(label="Buttons / Dropdown", row=3)
    async def switch(self, i, button):
        self.mode = "buttons" if self.mode == "dropdown" else "dropdown"
        await self.refresh(i)

    @discord.ui.button(label="Preview", emoji="👁️", row=3)
    async def look(self, i, button):
        view = extras_view(0, self.items, self.mode) if self.items else None
        await designs.show(i, self.content or None, self.preview(i.guild_id), view)

    @discord.ui.button(label="Send", emoji="📨", style=discord.ButtonStyle.success, row=3)
    async def send(self, i, button):
        if not await core.allowed(i, "embeds", "embed", True):
            return
        target = self.member or self.channel
        content, out = self.content or None, self.preview(i.guild_id)
        if not target or not (content or out or self.roles):
            return await i.response.send_message("Choose where to send it and write something first.", ephemeral=True)
        await i.response.defer(ephemeral=True)
        if self.channel and not self.member:  # roles can't be pinged in a DM
            content = pings.link(i.guild, content)
            roles = self.roles + pings.found(content) + getattr(out, "pings", [])
            out = pings.Out(out, [r for r in roles if pings.allowed(i.user, r)])
        else:
            out = list(out)
        view, nr = None, None
        if self.items:
            nr = core.db_write("INSERT INTO store VALUES(?,?,?)", i.guild_id, f"extra:{i.id}",
                               core.json.dumps({"items": self.items})).lastrowid
            view = extras_view(nr, self.items, self.mode)
        try:
            await target.send(**cards.send(out, view, content, core.NO_PINGS))
        except discord.HTTPException:
            if nr:
                core.db_write("DELETE FROM store WHERE rowid=?", nr)
            return await i.followup.send("Could not send. Their DMs may be closed, or I lack access there.",
                                         ephemeral=True)
        await i.followup.send(f"Sent to {target.mention}.", ephemeral=True)


@app_commands.command(name="embed", description="Embed maker: send to a channel or DM someone")
@app_commands.guild_only()
@core.access("embeds", True)
async def embed_cmd(i: discord.Interaction, channel: discord.TextChannel = None, member: discord.Member = None):
    view = Builder(i.user, channel, member)
    await i.response.send_message(view.summary(), view=view, ephemeral=True)


@app_commands.command(name="say", description="Send a message as the bot to a channel or in DM")
@app_commands.guild_only()
@core.access("say", True)
async def say(i: discord.Interaction, text: app_commands.Range[str, 1, 2000], channel: discord.TextChannel = None,
              member: discord.Member = None):
    target = member or channel or i.channel
    await i.response.defer(ephemeral=True)
    mentions = core.NO_PINGS
    if not member:
        text = pings.link(i.guild, text)
        mentions = discord.AllowedMentions(
            everyone=False, users=False,
            roles=[discord.Object(r) for r in dict.fromkeys(pings.found(text)) if pings.allowed(i.user, r)])
    try:
        await target.send(text, allowed_mentions=mentions)
    except discord.HTTPException:
        return await i.followup.send("Could not send. Their DMs may be closed, or I lack access there.", ephemeral=True)
    await i.followup.send(f"Sent to {target.mention}", ephemeral=True)
