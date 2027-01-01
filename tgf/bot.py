"""Discord side: the gateway Core talks through, the buttons, the events and the slash commands."""
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import LEVELS, PERMISSIONS, SETTINGS, TEMPLATES
from core import KINDS, RECRUIT_STATUS, Problem

STYLES = {"green": discord.ButtonStyle.success, "red": discord.ButtonStyle.danger,
          "grey": discord.ButtonStyle.secondary, "blue": discord.ButtonStyle.primary}
PINGS = discord.AllowedMentions(users=True, roles=True, everyone=False)


def to_embed(e):
    if not e:
        return None
    out = discord.Embed(title=e["title"] or None, description=e["description"] or None,
                        color=int(e["color"].lstrip("#"), 16), timestamp=discord.utils.utcnow())
    if e["footer"]:
        out.set_footer(text=e["footer"])
    if e["image"]:
        out.set_image(url=e["image"])
    if e["thumbnail"]:
        out.set_thumbnail(url=e["thumbnail"])
    return out


def to_view(buttons):
    view = discord.ui.View(timeout=None)
    for b in buttons:
        if "select" in b:
            view.add_item(discord.ui.Select(custom_id=b["select"], placeholder=b["label"], options=[
                discord.SelectOption(label=label, value=value) for label, value in b["options"]]))
        else:
            view.add_item(discord.ui.Button(label=b["label"], emoji=b.get("emoji"), url=b.get("url"),
                                            custom_id=b.get("id"),
                                            style=discord.ButtonStyle.link if b.get("url")
                                            else STYLES[b.get("style", "grey")]))
    return view


def kwargs(message):
    out = {"content": message["content"] or None, "embed": to_embed(message["embed"])}
    if message["buttons"]:
        out["view"] = to_view(message["buttons"])
    return out


class Gateway:
    """Everything Core needs from Discord, for one server."""

    def __init__(self, bot, guild_id):
        self.bot, self.guild_id = bot, guild_id

    @property
    def guild(self):
        g = self.bot.get_guild(self.guild_id)
        if not g:
            raise Problem("The bot isn't connected to the server yet. Try again in a moment.")
        return g

    @staticmethod
    def as_dict(m):
        return {"id": m.id, "name": m.display_name, "avatar": m.display_avatar.url, "bot": m.bot,
                "roles": [r.id for r in m.roles], "joined": int(m.joined_at.timestamp()) if m.joined_at else 0}

    def members(self):
        return [self.as_dict(m) for m in self.guild.members]

    def member(self, uid):
        m = self.guild.get_member(uid)
        return self.as_dict(m) if m else None

    def is_owner(self, uid):
        return self.guild.owner_id == uid

    def roles(self):
        return [{"id": r.id, "name": r.name, "position": r.position,
                 "assignable": r.is_assignable() and not r.permissions.administrator}
                for r in self.guild.roles if not r.is_default()]

    def channels(self):
        return [{"id": c.id, "name": c.name} for c in self.guild.text_channels]

    async def dm(self, uid, message, react=None):
        try:
            user = self.guild.get_member(uid) or await self.bot.fetch_user(uid)
            sent = await user.send(**kwargs(message), allowed_mentions=PINGS)
        except discord.HTTPException:
            return None
        if react:
            try:
                await sent.add_reaction(react)
            except discord.HTTPException:
                pass
        return sent.id

    async def post(self, channel, message):
        c = self.guild.get_channel(channel)
        if not c:
            return None
        try:
            return (await c.send(**kwargs(message), allowed_mentions=PINGS)).id
        except discord.HTTPException as error:
            print("Post failed:", error)

    async def edit(self, channel, msg, message):
        c = self.guild.get_channel(channel or 0)
        if c and msg:
            try:
                await c.get_partial_message(msg).edit(embed=to_embed(message["embed"]),
                                                      view=to_view(message["buttons"]))
            except discord.HTTPException as error:
                print("Edit failed:", error)

    async def _role(self, uid, role, reason, add):
        m, r = self.guild.get_member(uid), self.guild.get_role(role)
        if not m or not r:
            return False
        try:
            await (m.add_roles if add else m.remove_roles)(r, reason=reason)
        except discord.HTTPException:
            return False
        return True

    async def add_role(self, uid, role, reason):
        return await self._role(uid, role, reason, True)

    async def remove_role(self, uid, role, reason):
        return await self._role(uid, role, reason, False)

    async def kick(self, uid, reason):
        try:
            await self.guild.kick(discord.Object(id=uid), reason=reason)
        except discord.HTTPException:
            return False
        return True


# ---------- replying ----------
async def say(i, text):
    send = i.followup.send if i.response.is_done() else i.response.send_message
    await send(text[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def attempt(i, action):
    """Run a Core call and show its result, or why it was refused."""
    if not i.response.is_done():
        await i.response.defer(ephemeral=True, thinking=True)
    try:
        result = action()
        if hasattr(result, "__await__"):
            result = await result
        if result is not None:
            await say(i, str(result))
    except Problem as error:
        await say(i, str(error))
    except Exception as error:
        print("Error:", repr(error))
        await say(i, "Something went wrong. Check the bot's permissions and try again.")


class Form(discord.ui.Modal):
    def __init__(self, title, fields, done):
        """fields: (key, label, default, paragraph, required)"""
        super().__init__(title=title[:45])
        self.done, self.inputs = done, {}
        for key, label, default, long, required in fields:
            box = discord.ui.TextInput(label=label[:45], default=(default or "")[:4000] or None, required=required,
                                       style=discord.TextStyle.paragraph if long else discord.TextStyle.short)
            self.inputs[key] = box
            self.add_item(box)

    async def on_submit(self, i):
        await self.done(i, {k: v.value for k, v in self.inputs.items()})


EMBED_FIELDS = [("title", "Title", "", False, False), ("description", "Text", "", True, False),
                ("color", "Colour (hex, empty = family colour)", "", False, False),
                ("image", "Image URL", "", False, False),
                ("extra", "thumbnail / footer / button: see hint", "", True, False)]


def split_extra(values):
    """Lines like 'thumbnail: url', 'footer: text', 'button: Label | url'."""
    buttons = []
    for line in values.pop("extra", "").splitlines():
        key, _, rest = line.partition(":")
        key, rest = key.strip().lower(), rest.strip()
        if key in ("thumbnail", "footer"):
            values[key] = rest
        elif key == "button" and "|" in rest:
            buttons.append(tuple(rest.split("|", 1)))
        elif line.strip():
            raise Problem("Extra lines must start with thumbnail:, footer: or button: Label | link")
    return values, buttons


# ---------- buttons that survive restarts ----------
class Bot(commands.Bot):
    def __init__(self, core, guild_id, public_url):
        intents = discord.Intents.default()
        intents.members = True  # Server Members Intent, needed to DM the whole family
        super().__init__(command_prefix="!", intents=intents)
        self.core, self.guild_id, self.public_url = core, guild_id, public_url
        self.voice_since = {}
        core.gw = Gateway(self, guild_id)

    async def setup_hook(self):
        guild = discord.Object(id=self.guild_id)
        register(self)
        self.tree.copy_global_to(guild=guild)
        self.tree.clear_commands(guild=None)
        await self.tree.sync(guild=guild)
        self.timer.start()

    async def on_ready(self):
        perms = discord.Permissions(view_channel=True, send_messages=True, embed_links=True, manage_roles=True,
                                    kick_members=True, read_message_history=True, add_reactions=True,
                                    mention_everyone=True)
        print("TGF bot online. Invite:", discord.utils.oauth_url(
            self.user.id, permissions=perms, scopes=("bot", "applications.commands")))

    @tasks.loop(seconds=60)
    async def timer(self):
        try:
            await self.core.tick()
        except Exception as error:
            print("Timer error:", repr(error))

    @timer.before_loop
    async def before_timer(self):
        await self.wait_until_ready()

    async def on_message(self, message):
        if message.guild and message.guild.id == self.guild_id and not message.author.bot:
            self.core.count(message.author.id, messages=1)

    async def on_voice_state_update(self, member, before, after):
        if member.guild.id != self.guild_id or member.bot:
            return
        if after.channel and not before.channel:
            self.voice_since[member.id] = time.time()
        elif before.channel and not after.channel and member.id in self.voice_since:
            self.core.count(member.id, voice=int((time.time() - self.voice_since.pop(member.id)) // 60))

    async def on_member_join(self, member):
        if member.guild.id == self.guild_id:
            await self.core.joined(member.id)

    async def on_raw_reaction_add(self, payload):
        """✅ on a deployment DM counts as acknowledging it."""
        if payload.guild_id or str(payload.emoji) != "✅" or payload.user_id == self.user.id:
            return
        row = self.core.db.one("SELECT dep FROM recipients WHERE uid=? AND dm_msg=?",
                               payload.user_id, payload.message_id)
        if not row:
            return
        try:
            text = await self.core.acknowledge(payload.user_id, row["dep"])
        except Problem as error:
            text = str(error)
        await self.core.gw.dm(payload.user_id, {"content": text, "embed": None, "buttons": []})

    async def on_interaction(self, i):
        """All buttons and menus carry 'tgf:<what>:<numbers>', so they keep working after a restart."""
        custom = (i.data or {}).get("custom_id", "")
        if i.type != discord.InteractionType.component or not custom.startswith("tgf:"):
            return
        core, uid = self.core, i.user.id
        _, what, *nums = custom.split(":")
        number = int(nums[0]) if nums else 0
        if what == "ack":
            await attempt(i, lambda: core.acknowledge(uid, number))
        elif what in ("yes", "no"):
            await attempt(i, lambda: core.vote(uid, number, what))
        elif what == "verify":
            await attempt(i, lambda: core.verify(uid))
        elif what == "excuse":
            async def done(i, v):
                await attempt(i, lambda: core.excuse(uid, number, v["reason"]))
            await i.response.send_modal(Form("Why can't you attend?", [("reason", "Reason", "", True, True)], done))
        elif what == "pick":
            member = int(i.data["values"][0])

            def show():
                core.can_review(uid, number)
            try:
                show()
            except Problem as error:
                return await say(i, str(error))
            view = to_view([{"label": label, "style": style, "id": f"tgf:{code}:{number}:{member}"}
                            for label, style, code in (("Infract", "red", "infracted"), ("Exempt", "green", "exempt"),
                                                       ("Dismiss", "grey", "dismissed"))])
            r = core.db.one("SELECT excuse FROM recipients WHERE dep=? AND uid=?", number, member)
            note = f"\nTheir reason: {r['excuse']}" if r and r["excuse"] else ""
            await i.response.send_message(f"**{core.name(member)}**{note}", view=view, ephemeral=True)
        elif what in ("infracted", "exempt", "dismissed"):
            member = int(nums[1])

            async def done(i, v):
                async def run():
                    result = await core.review(uid, number, member, what, v["reason"])
                    left = len(core.unanswered(number))
                    return f"{result} {left} left to review." if left else f"{result} Review complete."
                await attempt(i, run)
                try:  # refresh the list in the host's DM
                    await self.refresh_review(uid, number)
                except Problem:
                    pass
            await i.response.send_modal(Form(
                f"{what.title()}: {core.name(member)}",
                [("reason", "Reason" + (" (optional)" if what == "dismissed" else ""), "", True,
                  what != "dismissed")], done))

    async def refresh_review(self, uid, dep):
        if self.core.deployment(dep)["host"] != uid:
            return
        user = self.get_user(uid) or await self.fetch_user(uid)
        channel = user.dm_channel or await user.create_dm()
        async for message in channel.history(limit=20):
            ids = [c.custom_id for row in message.components for c in getattr(row, "children", [])]
            if message.author == self.user and f"tgf:pick:{dep}" in ids:
                new = self.core.review_message(dep)
                await message.edit(embed=to_embed(new["embed"]), view=to_view(new["buttons"]))
                return


# ---------- slash commands ----------
def register(bot):
    core, tree = bot.core, bot.tree
    choice = app_commands.Choice

    def command(name, description, parent=None):
        def wrap(fn):
            return (parent or tree).command(name=name, description=description)(fn)
        return wrap

    def pick(table, sql, label):
        """Autocomplete for a record number."""
        async def complete(i, current):
            rows = core.db.all(sql)
            names = [(r["id"], f"#{r['id']} {label(r)}"[:100]) for r in rows]
            return [choice(name=n, value=v) for v, n in names if current.lower() in n.lower()][:25]
        return complete

    open_deps = pick("deployments", "SELECT * FROM deployments WHERE status='open' ORDER BY id DESC",
                     lambda r: r["title"])
    all_deps = pick("deployments", "SELECT * FROM deployments ORDER BY id DESC LIMIT 100",
                    lambda r: f"{r['title']} ({r['status']})")
    live_ops = pick("operations", "SELECT * FROM operations WHERE status IN ('planned','active') ORDER BY id DESC",
                    lambda r: f"{r['name']} ({r['status']})")
    live_rallies = pick("rallies", "SELECT * FROM rallies WHERE status!='ended' ORDER BY id DESC",
                        lambda r: r["title"])

    def page(title, lines):
        return {"embed": to_embed(core.embed({"title": title, "description": "\n".join(lines)[:4000] or "Nothing."})),
                "ephemeral": True}

    async def show(i, title, action, build):
        try:
            if action:
                core.require(i.user.id, action)
            await i.response.send_message(**page(title, build()))
        except Problem as error:
            await say(i, str(error))

    # --- messages ---
    @command("message", "Send a plain message to a channel")
    async def message_(i: discord.Interaction, channel: discord.TextChannel, text: app_commands.Range[str, 1, 2000]):
        await attempt(i, lambda: core.send(i.user.id, channel.id, {"content": text, "embed": None, "buttons": []}))

    async def embed_form(i, title, send):
        async def done(i, v):
            async def run():
                values, buttons = split_extra(v)
                return await send(values, buttons)
            await attempt(i, run)
        await i.response.send_modal(Form(title, EMBED_FIELDS, done))

    @command("embed", "Design an embed and send it. Extra lines: thumbnail:, footer:, button: Label | link")
    async def embed_(i: discord.Interaction, channel: discord.TextChannel):
        await embed_form(i, "Embed", lambda v, b: core.send(i.user.id, channel.id, core.custom(v, b)))

    @command("announcement", "Post an announcement in the announcements channel")
    async def announcement(i: discord.Interaction, ping_family: bool = False):
        await embed_form(i, "Announcement",
                         lambda v, b: core.announcement(i.user.id, v, ping_family, b))

    @command("dm", "DM one member through the bot")
    async def dm(i: discord.Interaction, member: discord.Member, text: app_commands.Range[str, 1, 2000]):
        await attempt(i, lambda: core.dm(i.user.id, member.id, text))

    @command("broadcast", "DM every Greco Family member")
    async def broadcast(i: discord.Interaction, title: app_commands.Range[str, 1, 200],
                        text: app_commands.Range[str, 1, 2000]):
        await attempt(i, lambda: core.broadcast(i.user.id, title, text))

    # --- deployments ---
    deployment = app_commands.Group(name="deployment", description="Deployments")

    @command("create", "Host a deployment: every family member gets a DM", deployment)
    async def dep_create(i: discord.Interaction, title: str, details: str, starts: str, deadline: str = ""):
        async def run():
            dep = await core.create_deployment(i.user.id, title, details, starts, deadline)
            return f"Deployment #{dep} created. DMs are going out to {core.deployment_counts(dep)['invited']} members."
        await attempt(i, run)

    @command("edit", "Edit a deployment; members are told", deployment)
    @app_commands.autocomplete(number=open_deps)
    async def dep_edit(i: discord.Interaction, number: int, title: str = "", details: str = "", starts: str = "",
                       deadline: str = ""):
        async def run():
            await core.edit_deployment(i.user.id, number, title, details, starts, deadline)
            return "Deployment updated."
        await attempt(i, run)

    @command("cancel", "Cancel a deployment", deployment)
    @app_commands.autocomplete(number=open_deps)
    async def dep_cancel(i: discord.Interaction, number: int):
        async def run():
            await core.cancel_deployment(i.user.id, number)
            return "Deployment cancelled."
        await attempt(i, run)

    @command("end", "End a deployment and review who didn't acknowledge", deployment)
    @app_commands.autocomplete(number=open_deps)
    async def dep_end(i: discord.Interaction, number: int):
        async def run():
            left = await core.end_deployment(i.user.id, number)
            return (f"Ended. {left} member(s) to review; the host has the list in DMs." if left
                    else "Ended. Everyone is accounted for.")
        await attempt(i, run)

    @command("review", "Send yourself the review list for an ended deployment", deployment)
    @app_commands.autocomplete(number=all_deps)
    async def dep_review(i: discord.Interaction, number: int):
        async def run():
            if core.can_review(i.user.id, number)["status"] != "ended":
                raise Problem("End the deployment first.")
            sent = await core.gw.dm(i.user.id, core.review_message(number))
            return "Check your DMs." if sent else "Open your DMs and try again, or use the dashboard."
        await attempt(i, run)

    @command("remind", "Remind everyone who hasn't acknowledged", deployment)
    @app_commands.autocomplete(number=open_deps)
    async def dep_remind(i: discord.Interaction, number: int):
        async def run():
            return f"Reminding {await core.remind_now(i.user.id, number)} member(s)."
        await attempt(i, run)

    @command("stats", "Acknowledgments for a deployment, or participation overall", deployment)
    @app_commands.autocomplete(number=all_deps)
    async def dep_stats(i: discord.Interaction, number: int = None):
        def build():
            if number:
                d = core.deployment(number)
                return [f"**{d['title']}** ({d['status']})"] + [f"{k.title()}: {v}" for k, v in
                                                               core.deployment_counts(number).items()]
            return [f"<@{r['uid']}>: {r['acked']}/{r['invited']} ({r['rate']}%)" for r in core.participation()[:40]]
        await show(i, "Deployment statistics", "deployment", build)

    @command("history", "Past deployments", deployment)
    async def dep_history(i: discord.Interaction):
        await show(i, "Deployment history", "deployment", lambda: [
            f"**#{d['id']}** {d['title']} · {d['status']} · <t:{d['starts']}:d> · host <@{d['host']}>"
            for d in core.db.all("SELECT * FROM deployments ORDER BY id DESC LIMIT 25")])
    tree.add_command(deployment)

    # --- operations and rallies ---
    def operation_lines(where):
        return [f"**#{o['id']}** {o['name']} · {o['status']} · <t:{o['starts']}:F> · <@{o['host']}>"
                for o in core.db.all(f"SELECT * FROM operations {where} ORDER BY id DESC LIMIT 20")]

    @command("operations", "Operation history")
    async def operations(i: discord.Interaction):
        await show(i, "Operations", None, lambda: operation_lines(""))

    @command("operation-board", "Planned and running operations")
    async def board(i: discord.Interaction):
        await show(i, "Operation board", None, lambda: operation_lines("WHERE status IN ('planned','active')"))

    @command("operation-create", "Plan an operation")
    async def op_create(i: discord.Interaction, name: str, details: str, starts: str):
        async def run():
            return f"Operation #{await core.create_operation(i.user.id, name, details, starts)} created."
        await attempt(i, run)

    @command("operation-edit", "Edit an operation")
    @app_commands.autocomplete(number=live_ops)
    async def op_edit(i: discord.Interaction, number: int, name: str = "", details: str = "", starts: str = ""):
        await attempt(i, lambda: core.set_operation(i.user.id, number, None, name, details, starts))

    def op_command(name, description, status):
        @command(name, description)
        @app_commands.autocomplete(number=live_ops)
        async def run(i: discord.Interaction, number: int):
            await attempt(i, lambda: core.set_operation(i.user.id, number, status))
    op_command("operation-start", "Start an operation", "active")
    op_command("operation-end", "End an operation", "ended")
    op_command("operation-cancel", "Cancel an operation", "cancelled")

    @command("rally-start", "Announce a rally and open voting")
    async def rally_start(i: discord.Interaction, title: str, details: str,
                          needed: app_commands.Range[int, 1, 500] = 5):
        async def run():
            return f"Rally #{await core.start_rally(i.user.id, title, details, needed)} is open."
        await attempt(i, run)

    @command("rally-vote", "Vote on a rally")
    @app_commands.autocomplete(number=live_rallies)
    @app_commands.choices(vote=[choice(name="I'm in", value="yes"), choice(name="Can't", value="no")])
    async def rally_vote(i: discord.Interaction, number: int, vote: str):
        await attempt(i, lambda: core.vote(i.user.id, number, vote))

    @command("rally-end", "End a rally")
    @app_commands.autocomplete(number=live_rallies)
    async def rally_end(i: discord.Interaction, number: int):
        await attempt(i, lambda: core.end_rally(i.user.id, number))

    # --- ranks and discipline ---
    @command("promote", "Promote one rank, or to a chosen rank")
    async def promote(i: discord.Interaction, member: discord.Member, reason: str = "", rank: discord.Role = None):
        await attempt(i, lambda: core.change_rank(i.user.id, member.id, True, reason, rank and rank.id))

    @command("demote", "Demote one rank, or to a chosen rank")
    async def demote(i: discord.Interaction, member: discord.Member, reason: str = "", rank: discord.Role = None):
        await attempt(i, lambda: core.change_rank(i.user.id, member.id, False, reason, rank and rank.id))

    def record_command(name, kind):
        @command(name, f"Give a member a {kind}")
        async def run(i: discord.Interaction, member: discord.Member, reason: app_commands.Range[str, 1, 500]):
            await attempt(i, lambda: core.add_record(i.user.id, member.id, kind, reason))
    record_command("infraction", "infraction")
    record_command("warn", "warning")
    record_command("strike", "strike")

    @command("infractions", "Active infractions, warnings and strikes")
    async def infractions(i: discord.Interaction, member: discord.Member = None):
        member = member or i.user
        await show(i, f"Record: {member.display_name}", None if member.id == i.user.id else "records_view", lambda: [
            f"**#{r['id']}** {r['kind']} · <t:{r['at']}:d> · {r['reason']} (by <@{r['by']}>)"
            for r in core.active_records(member.id)])

    @command("remove-infraction", "Remove an infraction, warning or strike by its number")
    async def remove(i: discord.Interaction, number: int):
        await attempt(i, lambda: core.remove_record(i.user.id, number))

    @command("rank", "A member's rank and rank history")
    async def rank(i: discord.Interaction, member: discord.Member = None):
        member = member or i.user
        current = core.rank_of(member.id)
        await show(i, f"Rank: {member.display_name}", None, lambda: [
            f"Current: {'<@&%s>' % current['id'] if current else 'no rank'}", ""] + [
            f"<t:{r['at']}:d> {'<@&%s>' % r['old'] if r['old'] else 'no rank'} → <@&{r['new']}> by <@{r['by']}>"
            for r in core.db.all("SELECT * FROM ranklog WHERE uid=? ORDER BY id DESC LIMIT 20", member.id)])

    @command("profile", "Member profile")
    async def profile(i: discord.Interaction, member: discord.Member = None):
        member = member or i.user

        def build():
            r = core.rank_of(member.id)
            p = core.participation(member.id)
            counts = {k: len(core.active_records(member.id, k)) for k in KINDS}
            awards = core.db.all("SELECT name FROM awards WHERE uid=?", member.id)
            return [f"**Rank:** {r['name'] if r else 'none'}",
                    f"**Deployments:** {p[0]['acked']}/{p[0]['invited']}" if p else "**Deployments:** none yet",
                    "**Records:** " + ", ".join(f"{v} {k}(s)" for k, v in counts.items()),
                    "**This week:** " + ", ".join(f"{d}/{g} {k}" for k, (d, g) in core.quota(member.id).items() if g),
                    "**Awards:** " + (", ".join(a["name"] for a in awards) or "none")]
        await show(i, member.display_name, None if member.id == i.user.id else "records_view", build)

    # --- people ---
    loa = app_commands.Group(name="loa", description="Leave of absence")

    @command("request", "Request leave, dates like 31-01-2027", loa)
    async def loa_request(i: discord.Interaction, start: str, end: str, reason: str):
        await attempt(i, lambda: core.request_leave(i.user.id, start, end, reason))

    @command("pending", "Requests waiting for a decision", loa)
    async def loa_pending(i: discord.Interaction):
        await show(i, "Pending leave", "loa_decide", lambda: [
            f"**#{x['id']}** <@{x['uid']}> <t:{x['start']}:d> → <t:{x['end']}:d>: {x['reason']}"
            for x in core.db.all("SELECT * FROM loa WHERE status='pending' LIMIT 20")])

    @command("decide", "Approve or deny leave", loa)
    async def loa_decide(i: discord.Interaction, number: int, approve: bool):
        await attempt(i, lambda: core.decide_leave(i.user.id, number, approve))
    tree.add_command(loa)

    blacklist = app_commands.Group(name="blacklist", description="Blacklist database")

    @command("add", "Blacklist a user (works with IDs of people not in the server)", blacklist)
    async def bl_add(i: discord.Interaction, user: discord.User, reason: str, evidence: str = ""):
        await attempt(i, lambda: core.blacklist_add(i.user.id, user.id, reason, evidence))

    @command("remove", "Remove from the blacklist", blacklist)
    async def bl_remove(i: discord.Interaction, user: discord.User):
        await attempt(i, lambda: core.blacklist_remove(i.user.id, user.id))

    @command("check", "Is someone blacklisted?", blacklist)
    async def bl_check(i: discord.Interaction, user: discord.User):
        def build():
            e = core.blacklisted(user.id)
            return [f"⛔ Blacklisted <t:{e['at']}:d>: {e['reason']}" if e else "Not blacklisted."]
        await show(i, user.display_name, "blacklist_view", build)
    tree.add_command(blacklist)

    @command("note", "Add a staff note about a member")
    async def note(i: discord.Interaction, member: discord.Member, text: str):
        await attempt(i, lambda: core.add_note(i.user.id, member.id, text))

    @command("recruit", "Track a recruit")
    @app_commands.choices(status=[choice(name=s.title(), value=s) for s in RECRUIT_STATUS])
    async def recruit(i: discord.Interaction, user: discord.User, status: str, notes: str = ""):
        await attempt(i, lambda: core.recruit(i.user.id, user.id, status, notes))

    @command("award", "Give a member an award")
    async def award(i: discord.Interaction, member: discord.Member, name: str, reason: str = ""):
        await attempt(i, lambda: core.give_award(i.user.id, member.id, name, reason))

    @command("role", "Add or remove a member's role")
    async def role(i: discord.Interaction, member: discord.Member, role: discord.Role, add: bool = True):
        await attempt(i, lambda: core.toggle_role(i.user.id, member.id, role.id, add))

    @command("verify-panel", "Post the verification button")
    async def verify_panel(i: discord.Interaction, channel: discord.TextChannel):
        message = core.render("verify", buttons=[{"label": "Verify", "emoji": "✅", "style": "green",
                                                  "id": "tgf:verify"}], family=core.setting("family_name"))
        await attempt(i, lambda: core.send(i.user.id, channel.id, message, action="settings"))

    # --- setup: the same things the dashboard edits ---
    @command("dashboard", "Link to the web dashboard")
    async def dashboard(i: discord.Interaction):
        ok = core.can(i.user.id, "dashboard")
        await say(i, (bot.public_url or "The dashboard has no address yet.") if ok else "Staff only.")

    async def setting_names(i, current):
        return [choice(name=v[0][:100], value=k) for k, v in SETTINGS.items()
                if current.lower() in v[0].lower()][:25]

    @command("settings", "View or change a setting (mention roles and channels in value)")
    @app_commands.autocomplete(name=setting_names)
    async def settings(i: discord.Interaction, name: str = "", value: str = None):
        if name and value is not None:
            def run():
                core.set_setting(i.user.id, name, value, "discord")
                return "Saved."
            return await attempt(i, run)

        def shown(key):
            v = core.setting(key)
            kind = SETTINGS[key][1]
            if kind in ("role", "roles"):
                return " ".join(f"<@&{x}>" for x in (v if kind == "roles" else [v]) if x) or "not set"
            if kind == "channel":
                return f"<#{v}>" if v else "not set"
            return str(v) or "not set"
        await show(i, "Settings", "settings", lambda: [f"**{v[0]}:** {shown(k)}" for k, v in SETTINGS.items()])

    async def template_names(i, current):
        return [choice(name=k, value=k) for k in TEMPLATES if current.lower() in k][:25]

    @command("template", "Edit the wording and look of a message the bot sends")
    @app_commands.autocomplete(name=template_names)
    async def template(i: discord.Interaction, name: str):
        if name not in TEMPLATES or not core.can(i.user.id, "templates"):
            return await say(i, "Unknown message, or you may not edit messages.")
        t = core.template(name)

        async def done(i, v):
            def run():
                core.set_template(i.user.id, name, v, "discord")
                return "Saved."
            await attempt(i, run)
        await i.response.send_modal(Form(f"Edit {name}", [
            ("title", "Title", t["title"], False, False),
            ("description", "Text. Words in {braces} fill in", t["description"], True, False),
            ("color", "Colour (empty = family colour)", t["color"], False, False),
            ("image", "Image URL", t["image"], False, False),
            ("footer", "Footer (empty = family footer)", t["footer"], False, False)], done))

    async def permission_names(i, current):
        return [choice(name=v[0], value=k) for k, v in PERMISSIONS.items()
                if current.lower() in v[0].lower()][:25]

    @command("permission", "Set the level needed for an action")
    @app_commands.autocomplete(action=permission_names)
    @app_commands.choices(level=[choice(name=n, value=k) for k, n in LEVELS.items()])
    async def permission(i: discord.Interaction, action: str, level: int):
        def run():
            core.set_permission(i.user.id, action, level, "discord")
            return "Saved."
        await attempt(i, run)
