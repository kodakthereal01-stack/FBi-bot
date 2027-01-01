"""The website dashboard. Runs inside the bot, so it changes the same settings /dashboard does.

Log in: an administrator presses "Open website" in /dashboard and gets a personal link that works once.
"""
import json
import os
import re
import secrets
import time

import discord
from aiohttp import web

import access as access_page
import applications
import builder
import cards
import core
import designs
import pics
import pings
import promotions
import shifts
import tickets
import welcome

PORT = int(os.getenv("PORT") or 8080)
PUBLIC = os.getenv("DASHBOARD_URL") or (os.getenv("RAILWAY_PUBLIC_DOMAIN")
                                        and f"https://{os.getenv('RAILWAY_PUBLIC_DOMAIN')}")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
LINK_LIFE, SESSION_LIFE = 600, 12 * 3600
links, sessions = {}, {}  # secret -> (guild, user, expires). In memory: a restart logs everyone out.


def login_link(guild_id, user_id):
    for store in (links, sessions):
        for key in [k for k, v in store.items() if v[2] < time.time()]:
            del store[key]
    token = secrets.token_urlsafe(32)
    links[token] = (guild_id, user_id, time.time() + LINK_LIFE)
    return f"{(PUBLIC or f'http://localhost:{PORT}').rstrip('/')}/login?token={token}"


class Invalid(Exception):
    pass


# ---------- Checking what the browser sends ----------
def text(value, limit, name, required=False):
    if not isinstance(value, str):
        raise Invalid(f"{name} is missing.")
    value = value.replace("\r\n", "\n").strip()
    if len(value) > limit:
        raise Invalid(f"{name} can be at most {limit} characters.")
    if required and not value:
        raise Invalid(f"{name} can't be empty.")
    return value


def color(value, required=False):
    value = text(value, 7, "Color", required).lstrip("#")
    if value and not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        raise Invalid("Color must be hex, e.g. 0B2A5B.")
    return value


def picture(value):
    value = text(value or "", 500, "Picture")
    if value and value != "{avatar}" and not pics.url(value):
        raise Invalid("A picture must be an uploaded file or an https:// link.")
    return value


def emoji(value):
    value = text(value or "", 60, "Emoji")
    if not core.good_emoji(value):
        raise Invalid(f"“{value}” is not an emoji. Use a real emoji or leave it empty.")
    return value


def style(value):
    return value if value in tickets.STYLES else "blue"


def pick(value, objects, name):
    """The ID of one of these roles or channels, or None."""
    if value in (None, ""):
        return None
    found = next((o for o in objects if str(o.id) == str(value)), None)
    if not found:
        raise Invalid(f"{name}: that no longer exists. Reload the page.")
    return found.id


def picks(values, objects, name, limit=50):
    if not isinstance(values, list) or len(values) > limit:
        raise Invalid(f"{name}: choose at most {limit}.")
    return [pick(v, objects, name) for v in values if v]


def real_roles(guild):
    return [r for r in guild.roles if not r.is_default()]


def mode(value):
    return "dropdown" if value == "dropdown" else "buttons"


def numbered(items, old_next):
    """Keep the IDs of existing buttons (posted panels point at them) and number new ones."""
    next_id, seen, out = old_next, set(), []
    for item in items:
        key = item.get("id")
        if not isinstance(key, int) or not 0 < key < next_id or key in seen:
            key, next_id = next_id, next_id + 1
        seen.add(key)
        out.append((key, item))
    return out, next_id


# ---------- Reading ----------
def state(guild):
    g = guild.id
    c = core.config(g)
    me_top = guild.me.top_role
    roles = [{"id": str(r.id), "name": r.name, "color": f"{r.color.value:06x}", "mentionable": r.mentionable,
              "hoist": r.hoist, "editable": not r.managed and r < me_top}
             for r in sorted(real_roles(guild), key=lambda r: r.position, reverse=True)]

    def ids(value):
        """Discord IDs are too big for JavaScript numbers, so they travel as text."""
        if isinstance(value, dict):
            return {k: ids(v) for k, v in value.items()}
        if isinstance(value, list):
            return [ids(v) for v in value]
        return str(value) if type(value) is int and value > 2 ** 32 else value

    return ids({
        "guild": {"name": guild.name, "icon": str(guild.icon.url) if guild.icon else ""},
        "roles": roles,
        "channels": [{"id": str(x.id), "name": x.name} for x in guild.text_channels],
        "categories": [{"id": str(x.id), "name": x.name} for x in guild.categories],
        "modules": core.MODULES,
        "general": {**{k: c[k] for k in ("agent_role", "command_role", "loa_channel", "log_channel", "color",
                                         "footer")}, "modules": c["modules"].split(",")},
        "designs": {key: {**designs.load(g, key), "name": d["name"], "hint": d["hint"],
                          "panel": key in designs.PANELS,
                          "controls": {a: dict(zip(("label", "emoji", "style"),
                                                   designs.control_info(designs.load(g, key), key, a)))
                                       for a in designs.CONTROLS.get(key, {})}}
                    for key, d in designs.DEFAULTS.items()},
        "tickets": tickets.load(g),
        "applications": applications.load(g),
        "shifts": shifts.settings(g),
        "promotions": {k: v for k, v in promotions.settings(g).items() if k != "last"},
        "deploy": core.get_data(g, "deploy", {"ping": None}),
        "welcome": welcome.settings(g),
        "access": core.rules(g),
    })


# ---------- Saving ----------
def save_general(guild, body):
    roles, channels = real_roles(guild), guild.text_channels
    modules = [m for m in core.MODULES if m in body["modules"]]
    values = {"modules": ",".join(modules),
              "agent_role": pick(body["agent_role"], roles, "Agent role"),
              "command_role": pick(body["command_role"], roles, "Command role"),
              "loa_channel": pick(body["loa_channel"], channels, "LOA channel"),
              "log_channel": pick(body["log_channel"], channels, "Shift log channel"),
              "color": color(body["color"], True), "footer": text(body["footer"], 100, "Footer")}
    core.config(guild.id)
    core.db_write(f"UPDATE settings SET {','.join(f'{k}=?' for k in values)} WHERE guild=?",
                  *values.values(), guild.id)


def save_design(guild, key, body):
    if key not in designs.DEFAULTS:
        raise Invalid("Unknown message.")
    if body.get("reset"):
        core.db_write("DELETE FROM store WHERE guild=? AND key=?", guild.id, f"design:{key}")
        return
    new = {**designs.load(guild.id, key),
           "title": text(body["title"], 256, "Title"), "text": text(body["text"], 4000, "Text"),
           "color": color(body["color"]), "footer": text(body["footer"], 200, "Footer"),
           **{k: picture(body.get(k)) for k in ("banner", "image", "thumbnail")}}
    if not any(new[k] for k in ("title", "text", "banner", "image")):
        raise Invalid("A message needs a title, text or picture.")
    if key == "promotion" and "{list}" not in new["text"]:
        raise Invalid("Keep {list} in the text, or the names won't show.")
    if key in designs.PANELS:
        new["mode"] = mode(body.get("mode"))
    if key in designs.CONTROLS:
        new["buttons"] = {a: {"label": text(b["label"], 80, "Button name", True), "emoji": emoji(b["emoji"]),
                              "style": style(b["style"])}
                          for a, b in body.get("controls", {}).items() if a in designs.CONTROLS[key]}
    designs.save(guild.id, key, new)


def save_tickets(guild, body):
    old = tickets.load(guild.id)
    if len(body["options"]) > 10:
        raise Invalid("Maximum 10 ticket options.")
    options, next_id = numbered(body["options"], old["next"])
    tickets.save(guild.id, {
        **old, "title": text(body["title"], 100, "Title", True),
        "description": text(body["description"], 2000, "Description", True), "color": color(body["color"], True),
        "placeholder": text(body["placeholder"], 100, "Dropdown text", True),
        "welcome": text(body["welcome"], 2000, "Message inside new tickets", True), "mode": mode(body["mode"]),
        "staff": pick(body["staff"], real_roles(guild), "Staff role"),
        "category": pick(body["category"], guild.categories, "Ticket category"),
        "log": pick(body["log"], guild.text_channels, "Log channel"),
        **{k: picture(body.get(k)) for k in ("banner", "image", "thumbnail", "inside_banner")},
        "next": next_id,
        "options": [{"id": n, "label": text(o["label"], 80, "Option name", True), "emoji": emoji(o["emoji"]),
                     "description": text(o["description"], 100, "Option description"), "style": style(o["style"])}
                    for n, o in options]})


def save_applications(guild, body):
    old = applications.load(guild.id)
    if len(body["types"]) > 10:
        raise Invalid("Maximum 10 positions.")
    types, next_id = numbered(body["types"], old["next"])
    roles = real_roles(guild)

    def questions(values):
        found = [text(q, 45, "Each question") for q in values]
        found = [q for q in found if q]
        if not 1 <= len(found) <= 15:
            raise Invalid("Each position needs 1-15 questions.")
        return found

    applications.save(guild.id, {
        **old, "title": text(body["title"], 100, "Title", True),
        "description": text(body["description"], 2000, "Description", True), "color": color(body["color"], True),
        "placeholder": text(body["placeholder"], 100, "Dropdown text", True),
        "accept": text(body["accept"], 1000, "Accepted message", True),
        "deny": text(body["deny"], 1000, "Denied message", True), "mode": mode(body["mode"]),
        "channel": pick(body["channel"], guild.text_channels, "Review channel"),
        "reviewer": pick(body["reviewer"], roles, "Reviewer role"),
        **{k: picture(body.get(k)) for k in ("banner", "image", "thumbnail")},
        "next": next_id,
        "types": [{"id": n, "label": text(t["label"], 80, "Position name", True), "emoji": emoji(t["emoji"]),
                   "description": text(t["description"], 100, "Position description"), "style": style(t["style"]),
                   "role": pick(t["role"], roles, "Role given"), "open": bool(t["open"]),
                   "questions": questions(t["questions"])} for n, t in types]})


def save_shifts(guild, body):
    quota = body["quota"]
    if not isinstance(quota, int) or not 1 <= quota <= 10080:
        raise Invalid("The quota is a number of minutes, from 1 to 10080.")
    core.put_data(guild.id, "shifts", {
        **shifts.settings(guild.id), "quota": quota,
        "role": pick(body["role"], real_roles(guild), "On-duty role"),
        "start_channel": pick(body["start_channel"], guild.text_channels, "Start channel"),
        "end_channel": pick(body["end_channel"], guild.text_channels, "End channel")})


def save_promotions(guild, body):
    roles = real_roles(guild)
    clock = shifts.parse_time(str(body["time"]))
    if not clock or body["day"] not in range(7):
        raise Invalid("Use a day and a time like 20:00.")
    old = promotions.settings(guild.id)
    promotions.put(guild.id, ranks=picks(body["ranks"], roles, "Ranks"),
                   handpick_from=pick(body["handpick_from"], roles, "Handpicked from"),
                   channel=pick(body["channel"], guild.text_channels, "Promotion channel"),
                   day=body["day"], time=clock, line=text(body["line"], 200, "Line", True),
                   handpick_title=text(body["handpick_title"], 100, "Heading", True),
                   handpick_line=text(body["handpick_line"], 200, "Handpick line", True),
                   empty=text(body["empty"], 200, "Empty text", True))
    if (old["day"], old["time"]) != (body["day"], clock):  # don't run for the past
        promotions.put(guild.id, last=shifts.week_start(guild.id, int(time.time())))


def save_deploy(guild, body):
    core.put_data(guild.id, "deploy", {"ping": pick(body["ping"], real_roles(guild), "Deployment ping role")})


def save_welcome(guild, body):
    roles = picks(body["roles"], real_roles(guild), "Join roles", 10)
    bad = [r.name for r in map(guild.get_role, roles) if not r.is_assignable() or r.permissions.administrator]
    if bad:
        raise Invalid(f"Can't give on join: {', '.join(bad)}. It must be below the bot's role and not an admin role.")
    core.put_data(guild.id, "welcome", {"channel": pick(body["channel"], guild.text_channels, "Welcome channel"),
                                        "roles": roles, "dm": bool(body["dm"])})


def save_access(guild, body, names):
    roles = real_roles(guild)
    commands = {n: picks(v, roles, f"/{n}", 5) for n, v in body["commands"].items() if n in names}
    core.put_data(guild.id, "access", {"certified": pick(body["certified"], roles, "Certified role"),
                                       "commands": {n: v for n, v in commands.items() if v}})


# ---------- Sending ----------
async def send_embed(guild, member, body):
    if not core.module_on(guild.id, "embeds"):
        raise Invalid("Embeds are turned off. Turn them on in Server settings.")
    channel = guild.get_channel(pick(body["channel"], guild.text_channels, "Channel") or 0)
    if not channel:
        raise Invalid("Choose a channel.")
    content = pings.link(guild, text(body["content"], 2000, "Message"))
    design = {"title": text(body["title"], 256, "Title"), "text": text(body["text"], 4000, "Text"),
              "color": color(body["color"]), "footer": text(body["footer"], 200, "Footer"),
              **{k: picture(body.get(k)) for k in ("banner", "image", "thumbnail")}}
    out = pings.Out()
    if any(design[k] for k in ("title", "text", "banner", "image", "thumbnail")):
        out = designs.embeds(guild.id, design)
    fields = body.get("fields", [])
    if len(fields) > 10:
        raise Invalid("Maximum 10 fields.")
    for f in fields:
        if not out:
            raise Invalid("Give the embed a title or text before adding fields.")
        out[-1].add_field(name=text(f["name"], 256, "Field name", True),
                          value=pings.link(guild, text(f["value"], 1024, "Field text", True)),
                          inline=bool(f.get("inline")))
    if sum(len(e) for e in out) > 6000:
        raise Invalid("The embed is longer than Discord allows (6000 characters).")
    if not (content or out):
        raise Invalid("Write something first.")
    roles = picks(body["pings"], real_roles(guild), "Pings", 20)
    written = [content] + [f.value for e in out for f in e.fields]
    out = pings.Out(out, roles + getattr(out, "pings", []) + [r for t in written for r in pings.found(t)])
    if len(content) + 25 * len(out.pings) > 2000:
        raise Invalid("The message is too long together with the pings.")

    items = []
    if len(body.get("items", [])) > 10:
        raise Invalid("Maximum 10 buttons.")
    for item in body.get("items", []):
        action, error = builder.parse_action(guild, member, text(item["action"], 1000, "Button action", True))
        if error:
            raise Invalid(error)
        items.append({**action, "label": text(item["label"], 80, "Button name", True),
                      "emoji": emoji(item["emoji"]), "style": style(item["style"])})
    view, nr = None, None
    if items:
        nr = core.db_write("INSERT INTO store VALUES(?,?,?)", guild.id, f"extra:web{secrets.token_hex(8)}",
                           json.dumps({"items": items})).lastrowid
        view = builder.extras_view(nr, items, mode(body.get("mode")))
    try:
        await channel.send(**cards.send(out, view, content or None, core.NO_PINGS))
    except discord.HTTPException:
        if nr:
            core.db_write("DELETE FROM store WHERE rowid=?", nr)
        raise Invalid("Discord refused it. Check the bot can post in that channel.")
    return f"Sent to #{channel.name}."


async def send_panel(guild, body):
    which = body["which"]
    channel = guild.get_channel(pick(body["channel"], guild.text_channels, "Channel") or 0)
    if not channel:
        raise Invalid("Choose a channel.")
    g = guild.id
    if which == "ticket":
        c = tickets.load(g)
        if not c["options"]:
            raise Invalid("Add a ticket option first, then save.")
        out, view = tickets.panel_embeds(c, guild), tickets.panel_view(c)
    elif which == "application":
        c = applications.load(g)
        if not c["types"] or not c["channel"]:
            raise Invalid("Choose a review channel and add a position first, then save.")
        out = tickets.with_pictures(c, applications.embed(c), guild=guild)
        view = applications.panel_view(c)
    elif which in ("shift_panel", "callsign_panel"):
        out = designs.render(g, which, quota=core.duration(shifts.settings(g)["quota"] * 60))
        view = designs.controls(g, which)
    else:
        raise Invalid("Unknown panel.")
    try:
        await channel.send(**cards.send(out, view))
    except discord.HTTPException:
        raise Invalid("Discord refused it. Check emojis and that the bot can post in that channel.")
    return f"Panel posted in #{channel.name}."


# ---------- Server roles ----------
async def change_role(guild, who, action, body):
    """Name, colour and display only. Permissions are never changed from the website."""
    reason = f"Website dashboard ({who})"
    role = None
    if action != "create":
        role = guild.get_role(pick(body.get("id"), real_roles(guild), "Role") or 0)
        if not role or role.managed or not role < guild.me.top_role:
            raise Invalid("The bot can't change that role. Move the bot's role above it.")
        if who.id != guild.owner_id and not role < who.top_role:
            raise Invalid("You can only change roles below your own.")
    try:
        if action == "delete":
            await role.delete(reason=reason)
            return "Role deleted."
        values = {"name": text(body["name"], 100, "Role name", True),
                  "colour": discord.Colour(int(color(body["color"]) or "0", 16)),
                  "hoist": bool(body["hoist"]), "mentionable": bool(body["mentionable"])}
        if action == "create":
            await guild.create_role(**values, permissions=discord.Permissions.none(), reason=reason)
            return "Role created."
        await role.edit(**values, reason=reason)
        return "Role saved."
    except discord.HTTPException:
        raise Invalid("Discord refused it. The bot needs the Manage Roles permission.")


# ---------- Invites ----------
INVITE_LIFE = (1800, 3600, 86400, 604800, 0)  # seconds; 0 never expires


async def create_invite(guild, who, body):
    channel = guild.get_channel(pick(body["channel"], guild.text_channels, "Channel") or 0)
    if not channel:
        raise Invalid("Choose a channel.")
    age, uses = body["max_age"], body["max_uses"]
    if age not in INVITE_LIFE or uses not in range(101):
        raise Invalid("Choose how long it lasts, and 0 to 100 uses.")
    try:
        invite = await channel.create_invite(max_age=age, max_uses=uses, unique=True,
                                             reason=f"Website dashboard ({who})")
    except discord.HTTPException:
        raise Invalid("Discord refused it. The bot needs the Create Invite permission in that channel.")
    return invite.url


# ---------- Web server ----------
SAVERS = {"general": save_general, "tickets": save_tickets, "applications": save_applications,
          "shifts": save_shifts, "promotions": save_promotions, "deploy": save_deploy, "welcome": save_welcome}
HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}


def make_app(bot, demo=None):
    """`demo` is a (guild_id, user_id) that is logged in without a link. Only devweb.py uses it."""

    async def who(request):
        """The logged in administrator, checked again on every request."""
        session = demo or sessions.get(request.cookies.get("session", ""))
        if not demo and (not session or session[2] < time.time()):
            raise web.HTTPUnauthorized(text="Open the website from /dashboard in Discord.")
        guild = bot.get_guild(session[0])
        try:
            member = guild and (guild.get_member(session[1]) or await guild.fetch_member(session[1]))
        except discord.HTTPException:
            member = None
        if not member or not member.guild_permissions.administrator:
            raise web.HTTPUnauthorized(text="You are no longer an administrator of that server.")
        core.config(guild.id)
        return guild, member

    async def index(request):
        return web.FileResponse(os.path.join(STATIC, "index.html"), headers=HEADERS)

    async def login(request):
        # a button press, so that nothing which only previews the link can use it up
        token = request.query.get("token", "")
        if request.method == "GET":
            return web.Response(content_type="text/html", headers=HEADERS, text=(
                "<meta name=viewport content='width=device-width'><body style='font:16px system-ui;background:#1e1f22;"
                "color:#fff;display:grid;place-items:center;height:90vh'><form method=post><button style='font:inherit;"
                "padding:12px 28px;border:0;border-radius:6px;background:#5865f2;color:#fff'>Open dashboard</button>"
                "</form>"))
        found = links.pop(token, None)
        if not found or found[2] < time.time():
            raise web.HTTPUnauthorized(text="That link was used or is too old. Get a new one with /dashboard.")
        key = secrets.token_urlsafe(32)
        sessions[key] = (found[0], found[1], time.time() + SESSION_LIFE)
        response = web.HTTPSeeOther("/")
        response.set_cookie("session", key, max_age=SESSION_LIFE, httponly=True, samesite="Lax",
                            secure=bool(PUBLIC and PUBLIC.startswith("https")))
        return response

    async def get_state(request):
        guild, _ = await who(request)
        names = access_page.command_names(bot.tree)
        return web.json_response({**state(guild), "commands": names, "demo": bool(demo)}, headers=HEADERS)

    async def post(request):
        guild, member = await who(request)
        # a page on another site can't set this header, so it can't act as a logged in admin
        if request.headers.get("X-Dashboard") != "1":
            raise web.HTTPForbidden()
        what = request.match_info["what"]
        try:
            if what == "upload":
                return web.json_response({"value": await upload(request)})
            body = await request.json()
            if what == "invite":
                return web.json_response({"value": await create_invite(guild, member, body),
                                          "message": "Invite created."})
            message = "Saved."
            if what in SAVERS:
                SAVERS[what](guild, body)
            elif what == "access":
                save_access(guild, body, access_page.command_names(bot.tree))
            elif what.startswith("design:"):
                save_design(guild, what[7:], body)
            elif what == "embed":
                message = await send_embed(guild, member, body)
            elif what == "panel":
                message = await send_panel(guild, body)
            elif what in ("role:create", "role:edit", "role:delete"):
                message = await change_role(guild, member, what[5:], body)
            else:
                raise web.HTTPNotFound()
        except Invalid as error:
            return web.json_response({"error": str(error)}, status=400)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            print("Dashboard error:", repr(error))
            return web.json_response({"error": "Something was filled in wrong."}, status=400)
        return web.json_response({"message": message})

    async def upload(request):
        part = await (await request.multipart()).next()
        kind = part and part.headers.get("Content-Type", "").split(";")[0]
        if kind not in pics.TYPES:
            raise Invalid("Use a PNG, JPG, GIF or WEBP picture.")
        data = bytearray()
        while chunk := await part.read_chunk():
            data += chunk
            if len(data) > pics.LIMIT:
                raise Invalid("Pictures can be up to 8 MB.")
        os.makedirs(pics.FOLDER, exist_ok=True)
        name = f"{secrets.token_hex(16)}.{pics.TYPES[kind]}"
        with open(os.path.join(pics.FOLDER, name), "wb") as f:
            f.write(data)
        return f"file:{name}"

    async def uploaded(request):
        await who(request)
        path = os.path.join(pics.FOLDER, os.path.basename(request.match_info["name"]))
        if not os.path.isfile(path):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})

    app = web.Application(client_max_size=pics.LIMIT + 65536)
    app.add_routes([web.get("/", index), web.get("/login", login), web.post("/login", login),
                    web.get("/api/state", get_state), web.post("/api/{what}", post),
                    web.get("/pictures/{name}", uploaded)])
    return app


async def start(bot, demo=None):
    runner = web.AppRunner(make_app(bot, demo), access_log=None)  # no access log: links carry login tokens
    await runner.setup()
    try:
        # without a public address (running on your own PC) only this computer can open it
        await web.TCPSite(runner, "0.0.0.0" if PUBLIC else "127.0.0.1", PORT).start()
    except OSError as error:
        print("Website not started:", error)
    return runner
