"""The web dashboard. Pages are lists of blocks (stats, forms, tables) drawn by templates/page.html.
Every button posts to /do/<action>, which calls the same Core method the Discord command uses."""
import os
import secrets
from datetime import datetime
from urllib.parse import urlencode

import aiohttp
import jinja2
from aiohttp import web

from config import LEVELS, PERMISSIONS, SETTINGS, TEMPLATES
from core import KINDS, RECRUIT_STATUS, Problem
from db import now

HERE = os.path.dirname(os.path.abspath(__file__))
env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.join(HERE, "templates")), autoescape=True)
NAV = [("/", "Overview", "dashboard"), ("/members", "Members", "dashboard"),
       ("/promotions", "Promotions", "dashboard"), ("/infractions", "Infractions", "records_view"),
       ("/deployments", "Deployments", "deployment"), ("/operations", "Operations", "operation"),
       ("/leave", "Leave", "dashboard"), ("/blacklist", "Blacklist", "blacklist_view"),
       ("/recruitment", "Recruitment", "recruit"), ("/activity", "Activity & quotas", "activity_view"),
       ("/embeds", "Embed builder", "message"), ("/messages", "Bot messages", "templates"),
       ("/logs", "Audit log", "logs"), ("/settings", "Settings", "settings"),
       ("/permissions", "Permissions", "permissions")]


# ---------- blocks ----------
def field(name, label, kind="text", value="", options=None, required=False):
    return {"name": name, "label": label, "kind": kind, "value": "" if value is None else value,
            "options": options or [], "required": required}


def form(action, title, fields, button="Save", **hidden):
    return {"type": "form", "action": action, "title": title, "fields": fields, "button": button, "hidden": hidden}


def button(action, label, style="", **hidden):
    return {"action": action, "label": label, "style": style, "hidden": hidden}


def table(title, columns, rows, empty="Nothing here yet."):
    return {"type": "table", "title": title, "columns": columns, "rows": rows, "empty": empty}


def stats(*items):
    return {"type": "stats", "items": items}


def link(text, href):
    return {"text": text, "href": href}


class Site:
    def __init__(self, core, demo=False, public_url="", client_id="", client_secret=""):
        self.core, self.demo = core, demo
        self.public_url, self.client_id, self.client_secret = public_url.rstrip("/"), client_id, client_secret
        self.secure = self.public_url.startswith("https")

    # ---------- helpers ----------
    def when(self, ts):
        return datetime.fromtimestamp(ts, self.core.tz()).strftime("%d %b %Y %H:%M") if ts else ""

    def person(self, uid):
        return link(self.core.name(uid), f"/members/{uid}") if uid else "System"

    def members(self):
        return sorted((m for m in self.core.gw.members() if not m["bot"]), key=lambda m: m["name"].lower())

    def member_field(self, name="uid", label="Member"):
        return field(name, label, "select", options=[(m["id"], m["name"]) for m in self.members()], required=True)

    def role_options(self):
        return [(r["id"], r["name"]) for r in sorted(self.core.gw.roles(), key=lambda r: -r["position"])]

    def channel_options(self):
        return [(c["id"], "#" + c["name"]) for c in self.core.gw.channels()]

    # ---------- sessions and sign-in ----------
    def session(self, request):
        return self.core.db.one("SELECT * FROM sessions WHERE token=? AND expires>?",
                                request.cookies.get("tgf", ""), now())

    def start_session(self, uid):
        token = secrets.token_urlsafe(32)
        self.core.db.run("DELETE FROM sessions WHERE expires<?", now())
        self.core.db.insert("sessions", token=token, uid=uid, csrf=secrets.token_urlsafe(24), expires=now() + 43200)
        response = web.HTTPFound("/")
        response.set_cookie("tgf", token, max_age=43200, httponly=True, secure=self.secure, samesite="Lax")
        return response

    def page(self, request, title, blocks, status=200, **extra):
        session = request.get("session")
        uid = session and session["uid"]
        nav = [(href, label) for href, label, action in NAV if uid and self.core.can(uid, action)]
        message = request.cookies.get("tgf_msg", "")
        html = env.get_template("page.html").render(
            title=title, blocks=blocks, nav=nav, path=request.path, csrf=session and session["csrf"],
            family=self.core.setting("family_name"), accent=self.core.setting("color"),
            logo=self.core.setting("logo"), demo=self.demo, message=message,
            me=uid and (self.core.name(uid), LEVELS[self.core.level(uid)]), search=request.query.get("q"), **extra)
        response = web.Response(text=html, content_type="text/html", status=status)
        if message:
            response.del_cookie("tgf_msg")
        return response

    async def login(self, request):
        if self.demo:
            if request.method == "POST":
                return self.start_session(int((await request.post()).get("uid", 0)))
            people = [(m["id"], f"{m['name']} ({LEVELS[self.core.level(m['id'])]})") for m in self.members()
                      if self.core.level(m["id"])]
            return self.page(request, "Demo sign-in", [], login={"demo": people})
        missing = [n for n, v in (("TGF_CLIENT_ID", self.client_id), ("TGF_CLIENT_SECRET", self.client_secret),
                                  ("a public address", self.public_url)) if not v]
        return self.page(request, "Sign in", [], login={"missing": ", ".join(missing),
                                                        "redirect": self.public_url + "/callback"})

    async def discord_login(self, request):
        if self.demo or not (self.client_id and self.client_secret and self.public_url):
            raise web.HTTPFound("/login")
        state = secrets.token_urlsafe(24)
        response = web.HTTPFound("https://discord.com/oauth2/authorize?" + urlencode({
            "client_id": self.client_id, "response_type": "code", "scope": "identify", "state": state,
            "redirect_uri": self.public_url + "/callback"}))
        response.set_cookie("tgf_state", state, max_age=600, httponly=True, secure=self.secure, samesite="Lax")
        return response

    async def callback(self, request):
        state, code = request.query.get("state", ""), request.query.get("code")
        if self.demo or not code or not state or not secrets.compare_digest(state, request.cookies.get("tgf_state", "")):
            raise web.HTTPFound("/login")
        async with aiohttp.ClientSession() as http:
            async with http.post("https://discord.com/api/oauth2/token", data={
                    "grant_type": "authorization_code", "code": code, "redirect_uri": self.public_url + "/callback"},
                    auth=aiohttp.BasicAuth(self.client_id, self.client_secret)) as r:
                token = (await r.json()).get("access_token")
            if not token:
                raise web.HTTPFound("/login")
            async with http.get("https://discord.com/api/users/@me",
                                headers={"Authorization": f"Bearer {token}"}) as r:
                uid = int((await r.json())["id"])
        if not self.core.can(uid, "dashboard"):
            return self.page(request, "No access", [], status=403, login={"denied": True})
        self.core.log(uid, "signed in", "dashboard", "", "web")
        return self.start_session(uid)

    async def logout(self, request):
        data = await request.post()
        session = self.session(request)
        if session and secrets.compare_digest(str(data.get("csrf", "")), session["csrf"]):
            self.core.db.run("DELETE FROM sessions WHERE token=?", session["token"])
        raise web.HTTPFound("/login")

    # ---------- pages ----------
    def overview(self, uid, q):
        db, core = self.core.db, self.core
        count = lambda sql, *a: db.one(sql, *a)["n"]
        blocks = [stats(
            ("Family members", len(core.family())),
            ("Open deployments", count("SELECT COUNT(*) n FROM deployments WHERE status='open'")),
            ("Active operations", count("SELECT COUNT(*) n FROM operations WHERE status='active'")),
            ("Active infractions", len(core.active_records(kind="infraction"))),
            ("Active strikes", len(core.active_records(kind="strike"))),
            ("Pending leave", count("SELECT COUNT(*) n FROM loa WHERE status='pending'")),
            ("Blacklisted", count("SELECT COUNT(*) n FROM blacklist WHERE removed_at IS NULL")))]
        if not core.setting("family_role"):
            blocks.insert(0, {"type": "note", "text": "Start in Settings: choose the Greco Family role, the command "
                                                      "roles, rank roles and channels."})
        waiting = db.all("SELECT d.id, d.title, d.host, COUNT(*) n FROM recipients r JOIN deployments d ON d.id=r.dep "
                         "WHERE d.status='ended' AND r.status='pending' AND r.review IS NULL GROUP BY d.id")
        blocks.append(table("Waiting for a host's decision", ["Deployment", "Host", "Members"], [
            [link(w["title"], f"/deployments/{w['id']}"), self.person(w["host"]), w["n"]] for w in waiting],
            "No reviews waiting."))
        if core.can(uid, "logs"):
            blocks.append(self.log_table("Latest activity", db.all("SELECT * FROM audit ORDER BY id DESC LIMIT 10")))
        return "Overview", blocks

    def members_page(self, uid, q):
        rows = []
        for m in self.members():
            rank = self.core.rank_of(m["id"])
            if q in f"{m['name']} {m['id']} {rank['name'] if rank else ''}".lower():
                rows.append([self.person(m["id"]), rank["name"] if rank else "-", LEVELS[self.core.level(m["id"])],
                             "Yes" if self.core.setting("family_role") in m["roles"] else "No", str(m["id"])])
        return "Members", [table("Members", ["Name", "Rank", "Access", "Family", "Discord ID"], rows[:500])]

    def member_page(self, uid, target):
        core, db = self.core, self.core.db
        m = core.member(target)
        rank = core.rank_of(target)
        part = core.participation(target)
        view = core.can(uid, "records_view") or uid == target
        blocks = [stats(("Rank", rank["name"] if rank else "-"),
                        ("Acknowledged", f"{part[0]['acked']}/{part[0]['invited']}" if part else "-"),
                        *[(f"{k.title()}s", len(core.active_records(target, k))) for k in KINDS if view],
                        ("Weekly quota", "Met" if core.quota_met(target) else "Not met"))]
        entry = core.blacklisted(target)
        if entry and core.can(uid, "blacklist_view"):
            blocks.insert(0, {"type": "note", "text": f"⛔ Blacklisted: {entry['reason']}"})
        if m and core.can(uid, "promote"):
            ranks = [("", "Next rank")] + [(r["id"], r["name"]) for r in core.ladder()]
            blocks.append(form("rank", "Promote or demote", [
                field("direction", "Direction", "select", options=[("up", "Promote"), ("down", "Demote")]),
                field("rank", "To", "select", options=ranks), field("reason", "Reason")], "Apply", uid=target))
        kinds = [(k, k.title()) for k in KINDS if core.can(uid, {"warning": "warn"}.get(k, k))]
        if kinds:
            blocks.append(form("record", "Warn, infract or strike", [
                field("kind", "Type", "select", options=kinds), field("reason", "Reason", required=True)],
                "Issue", uid=target))
        if m and core.can(uid, "dm"):
            blocks.append(form("dm", "Send a DM", [field("text", "Message", "textarea", required=True)], "Send",
                               uid=target))
        if m and core.can(uid, "roles"):
            blocks.append(form("role", "Roles", [
                field("role", "Role", "select", options=self.role_options()),
                field("add", "Action", "select", options=[("1", "Add"), ("", "Remove")])], "Apply", uid=target))
        if core.can(uid, "award"):
            blocks.append(form("award", "Give an award", [field("name", "Award", required=True),
                                                          field("reason", "Reason")], "Give", uid=target))
        if view:
            blocks.append(self.record_table(uid, db.all("SELECT * FROM records WHERE uid=? ORDER BY id DESC", target)))
        blocks.append(table("Rank history", ["When", "From", "To", "By", "Reason"], [
            [self.when(r["at"]), self.role_name(r["old"]), self.role_name(r["new"]), self.person(r["by"]),
             r["reason"]] for r in db.all("SELECT * FROM ranklog WHERE uid=? ORDER BY id DESC", target)]))
        blocks.append(table("Awards", ["Award", "Reason", "When", ""], [
            [a["name"], a["reason"], self.when(a["at"]),
             [button("award_remove", "Remove", "danger", id=a["id"])] if core.can(uid, "award") else ""]
            for a in db.all("SELECT * FROM awards WHERE uid=? ORDER BY id DESC", target)]))
        if core.can(uid, "notes"):
            blocks.append(form("note", "Add a staff note", [field("text", "Note", "textarea", required=True)],
                               "Save note", uid=target))
            blocks.append(table("Staff notes", ["When", "By", "Note"], [
                [self.when(n["at"]), self.person(n["by"]), n["text"]]
                for n in db.all("SELECT * FROM notes WHERE uid=? ORDER BY id DESC", target)]))
        return core.name(target), blocks

    def role_name(self, rid):
        return next((r["name"] for r in self.core.gw.roles() if r["id"] == rid), "-" if not rid else str(rid))

    def record_table(self, uid, records, title="Infractions, warnings and strikes"):
        rows = []
        for r in records:
            state = "removed" if r["removed_at"] else "expired" if r["expires"] and r["expires"] < now() else "active"
            remove = state == "active" and self.core.can(uid, "record_remove")
            rows.append([f"#{r['id']}", self.person(r["uid"]), r["kind"], r["reason"], self.person(r["by"]),
                         self.when(r["at"]), state,
                         [button("record_remove", "Remove", "danger", id=r["id"])] if remove else ""])
        return table(title, ["#", "Member", "Type", "Reason", "By", "When", "State", ""], rows)

    def infractions_page(self, uid, q):
        records = [r for r in self.core.db.all("SELECT * FROM records ORDER BY id DESC LIMIT 2000")
                   if q in f"{self.core.name(r['uid'])} {r['uid']} {r['kind']} {r['reason']}".lower()]
        blocks = []
        kinds = [(k, k.title()) for k in KINDS if self.core.can(uid, {"warning": "warn"}.get(k, k))]
        if kinds:
            blocks.append(form("record", "New record", [self.member_field(), field(
                "kind", "Type", "select", options=kinds), field("reason", "Reason", required=True)], "Issue"))
        return "Infractions", blocks + [self.record_table(uid, records[:300], "All records")]

    def promotions_page(self, uid, q):
        blocks = []
        if self.core.can(uid, "promote"):
            blocks.append(form("rank", "Promote or demote", [
                self.member_field(), field("direction", "Direction", "select",
                                           options=[("up", "Promote"), ("down", "Demote")]),
                field("rank", "To", "select", options=[("", "Next rank")] +
                      [(r["id"], r["name"]) for r in self.core.ladder()]), field("reason", "Reason")], "Apply"))
        ladder = self.core.ladder()
        blocks.append(table("Rank ladder (highest first)", ["Rank", "Members"], [
            [r["name"], sum((self.core.rank_of(m["id"]) or {}).get("id") == r["id"] for m in self.members())]
            for r in reversed(ladder)], "Choose the rank roles in Settings."))
        rows = [[self.when(r["at"]), self.person(r["uid"]), self.role_name(r["old"]), self.role_name(r["new"]),
                 self.person(r["by"]), r["reason"]]
                for r in self.core.db.all("SELECT * FROM ranklog ORDER BY id DESC LIMIT 1000")
                if q in f"{self.core.name(r['uid'])} {r['reason']}".lower()]
        return "Promotions", blocks + [table("History", ["When", "Member", "From", "To", "By", "Reason"], rows)]

    def deployments_page(self, uid, q):
        core = self.core
        rows = []
        for d in core.db.all("SELECT * FROM deployments ORDER BY id DESC LIMIT 500"):
            if q in f"{d['title']} {d['details']} {core.name(d['host'])} {d['status']}".lower():
                c = core.deployment_counts(d["id"])
                rows.append([f"#{d['id']}", link(d["title"], f"/deployments/{d['id']}"), self.person(d["host"]),
                             self.when(d["starts"]), d["status"], f"{c['acknowledged']}/{c['invited']}"])
        blocks = [form("deployment_create", "Host a deployment", [
            field("title", "Title", required=True), field("details", "Details", "textarea", required=True),
            field("starts", "Start (20:00, 31-01-2027 20:00 or: in 2h)", required=True),
            field("deadline", "Deadline to acknowledge (optional)")], "Create and DM the family"),
            table("Deployment history", ["#", "Title", "Host", "Starts", "Status", "Acknowledged"], rows),
            table("Participation", ["Member", "Acknowledged", "Invited", "Rate", "Confirmed misses"], [
                [self.person(p["uid"]), p["acked"], p["invited"], f"{p['rate']}%", p["missed"]]
                for p in core.participation()])]
        return "Deployments", blocks

    def deployment_page(self, uid, dep):
        core = self.core
        d = core.deployment(dep)
        counts = core.deployment_counts(d["id"])
        blocks = [{"type": "note", "text": f"{d['status'].upper()} · host {core.name(d['host'])} · starts "
                                           f"{self.when(d['starts'])} · deadline {self.when(d['deadline'])}\n\n"
                                           f"{d['details']}"},
                  stats(*[(k.title(), v) for k, v in counts.items()])]
        manage = d["host"] == uid or core.level(uid) >= 2
        if d["status"] == "open" and manage:
            blocks.append({"type": "buttons", "buttons": [
                button("deployment_end", "End deployment", "primary", id=dep),
                button("deployment_remind", "Send reminders now", id=dep),
                button("deployment_cancel", "Cancel deployment", "danger", id=dep)]})
            blocks.append(form("deployment_edit", "Edit", [
                field("title", "Title", value=d["title"]), field("details", "Details", "textarea", d["details"]),
                field("starts", "New start (leave empty to keep)"),
                field("deadline", "New deadline (leave empty to keep)")], "Save changes", id=dep))
        reviewer = d["status"] == "ended" and (d["host"] == uid or core.can(uid, "deployment_review"))
        if reviewer:
            for r in core.unanswered(d["id"]):
                note = "Could not be DMed. " if r["dm_failed"] or not r["dm_msg"] else ""
                note += f"Their reason: {r['excuse']}" if r["excuse"] else "No reason given."
                blocks.append(form("review", f"Review: {core.name(r['uid'])}", [
                    field("decision", "Decision", "select", required=True, options=[
                        ("", "Choose…"), ("infracted", "Issue infraction"), ("exempt", "Exempt"),
                        ("dismissed", "Dismiss")]),
                    field("reason", "Reason (required unless dismissed)")], "Confirm", id=dep, uid=r["uid"]) |
                    {"note": note})
        rows = [[self.person(r["uid"]), {"ack": "Acknowledged", "leave": "On leave", "pending": "No answer"}[r["status"]],
                 self.when(r["acked_at"]), r["reminders"], "Failed" if r["dm_failed"] else
                 "Sent" if r["dm_msg"] else "Not sent", r["excuse"] or "", r["review"] or "", r["review_reason"] or ""]
                for r in core.db.all("SELECT * FROM recipients WHERE dep=? ORDER BY status", d["id"])]
        blocks.append(table("Members", ["Member", "Response", "When", "Reminders", "DM", "Excuse", "Review",
                                        "Review reason"], rows))
        return f"Deployment #{dep}: {d['title']}", blocks

    def operations_page(self, uid, q):
        core = self.core
        ops, rallies = [], []
        for o in core.db.all("SELECT * FROM operations ORDER BY id DESC LIMIT 300"):
            if q not in f"{o['name']} {o['details']} {o['status']}".lower():
                continue
            actions = []
            if o["status"] == "planned":
                actions.append(button("operation_status", "Start", "primary", id=o["id"], status="active"))
            if o["status"] == "active":
                actions.append(button("operation_status", "End", "primary", id=o["id"], status="ended"))
            if o["status"] in ("planned", "active"):
                actions.append(button("operation_status", "Cancel", "danger", id=o["id"], status="cancelled"))
            ops.append([f"#{o['id']}", o["name"], o["details"], self.person(o["host"]), self.when(o["starts"]),
                        o["status"], actions])
        for r in core.db.all("SELECT * FROM rallies ORDER BY id DESC LIMIT 100"):
            yes, no = core.tally(r["id"])
            rallies.append([f"#{r['id']}", r["title"], self.person(r["host"]), f"{yes}/{r['needed']}", no, r["status"],
                            [button("rally_end", "End", "danger", id=r["id"])] if r["status"] != "ended" else ""])
        live = [(o["id"], f"#{o['id']} {o['name']}") for o in core.db.all(
            "SELECT * FROM operations WHERE status IN ('planned','active')")]
        blocks = [form("operation_create", "Plan an operation", [
            field("name", "Name", required=True), field("details", "Details", "textarea"),
            field("starts", "Time (20:00, 31-01-2027 20:00 or: in 2h)", required=True)], "Create and announce")]
        if live:
            blocks.append(form("operation_edit", "Edit an operation", [
                field("id", "Operation", "select", options=live), field("name", "New name"),
                field("details", "New details", "textarea"), field("starts", "New time")], "Save changes"))
        blocks += [table("Operations", ["#", "Name", "Details", "Host", "Time", "Status", ""], ops),
                   form("rally_start", "Start a rally vote", [
                       field("title", "Title", required=True), field("details", "Details", "textarea"),
                       field("needed", "Votes needed", "number", 5)], "Announce rally"),
                   table("Rallies", ["#", "Title", "Host", "Yes", "No", "Status", ""], rallies)]
        return "Operations", blocks

    def leave_page(self, uid, q):
        core = self.core
        rows = []
        for x in core.db.all("SELECT * FROM loa ORDER BY status='pending' DESC, id DESC LIMIT 500"):
            mine = x["uid"] == uid or core.can(uid, "loa_decide")
            if mine and q in f"{core.name(x['uid'])} {x['reason']} {x['status']}".lower():
                actions = [button("leave_decide", "Approve", "primary", id=x["id"], approve="1"),
                           button("leave_decide", "Deny", "danger", id=x["id"], approve="")] \
                    if x["status"] == "pending" and core.can(uid, "loa_decide") else ""
                rows.append([f"#{x['id']}", self.person(x["uid"]), self.when(x["start"]), self.when(x["end"]),
                             x["reason"], x["status"], actions])
        return "Leave of absence", [
            form("leave_request", "Request your own leave", [
                field("start", "From", "date", required=True), field("end", "To", "date", required=True),
                field("reason", "Reason", required=True)], "Send request"),
            table("Requests", ["#", "Member", "From", "To", "Reason", "Status", ""], rows)]

    def blacklist_page(self, uid, q):
        core = self.core
        blocks = []
        if core.can(uid, "blacklist"):
            blocks.append(form("blacklist_add", "Blacklist someone", [
                field("uid", "Discord user ID", required=True), field("reason", "Reason", required=True),
                field("evidence", "Evidence (link or text)")], "Blacklist"))
        rows = [[b["name"], str(b["uid"]), b["reason"], b["evidence"], self.person(b["by"]), self.when(b["at"]),
                 "removed" if b["removed_at"] else "active",
                 [button("blacklist_remove", "Remove", "danger", uid=b["uid"])]
                 if not b["removed_at"] and core.can(uid, "blacklist") else ""]
                for b in core.db.all("SELECT * FROM blacklist ORDER BY id DESC")
                if q in f"{b['name']} {b['uid']} {b['reason']}".lower()]
        return "Blacklist", blocks + [table("Database", ["Name", "ID", "Reason", "Evidence", "By", "When", "State", ""],
                                            rows)]

    def recruitment_page(self, uid, q):
        db = self.core.db
        rows = [[r["name"], str(r["uid"]), self.person(r["recruiter"]), r["status"], r["notes"], self.when(r["at"]),
                 self.when(r["updated"])] for r in db.all("SELECT * FROM recruits ORDER BY updated DESC")
                if q in f"{r['name']} {r['uid']} {r['status']} {r['notes']} {self.core.name(r['recruiter'])}".lower()]
        top = db.all("SELECT recruiter, COUNT(*) n, SUM(status='accepted') a FROM recruits GROUP BY recruiter "
                     "ORDER BY a DESC")
        return "Recruitment", [
            form("recruit", "Add or update a recruit", [
                field("uid", "Discord user ID", required=True),
                field("status", "Status", "select", options=[(s, s.title()) for s in RECRUIT_STATUS]),
                field("notes", "Notes")]),
            table("Recruits", ["Name", "ID", "Recruiter", "Status", "Notes", "Added", "Updated"], rows),
            table("Recruiters", ["Recruiter", "Recruits", "Accepted"],
                  [[self.person(t["recruiter"]), t["n"], t["a"]] for t in top])]

    def activity_page(self, uid, q):
        rows = []
        for m in self.core.family():
            if q in m["name"].lower():
                quota = self.core.quota(m["id"])
                rows.append([self.person(m["id"]), *[f"{done}/{goal}" if goal else done
                                                     for done, goal in quota.values()],
                             "Met" if self.core.quota_met(m["id"]) else "Not met"])
        return "Activity & quotas", [table("This week (from Monday)", ["Member", "Deployments", "Messages",
                                                                      "Voice minutes", "Quota"], rows)]

    def embeds_page(self, uid, q):
        fields = [field("title", "Title"), field("description", "Text", "textarea"),
                  field("color", "Colour", value=self.core.setting("color")), field("image", "Image URL"),
                  field("thumbnail", "Thumbnail URL"), field("footer", "Footer")]
        for n in (1, 2, 3):
            fields += [field(f"label{n}", f"Button {n} text"), field(f"url{n}", f"Button {n} link")]
        target = [("", "Announcements channel (as announcement)")] + self.channel_options()
        fields = [field("channel", "Send to", "select", options=target),
                  field("ping", "Ping the family", "select", options=[("", "No"), ("1", "Yes")])] + fields
        blocks = [form("embed", "Embed builder", fields, "Send") | {"preview": True}]
        if self.core.can(uid, "message"):
            blocks.append(form("message", "Plain message", [
                field("channel", "Channel", "select", options=self.channel_options()),
                field("text", "Message", "textarea", required=True)], "Send"))
        if self.core.can(uid, "broadcast"):
            blocks.append(form("broadcast", "Broadcast by DM to the whole family", [
                field("title", "Title", required=True), field("text", "Message", "textarea", required=True)],
                "Broadcast"))
        if self.core.can(uid, "settings"):
            blocks.append(form("verify_panel", "Post the verification button", [
                field("channel", "Channel", "select", options=self.channel_options())], "Post"))
        return "Embed builder", blocks

    def messages_page(self, uid, q):
        blocks = [{"type": "note", "text": "Words in {braces} are filled in when the message is sent. "
                                           "Empty colour and footer use the family's."}]
        for name, (_, _, places) in TEMPLATES.items():
            if q not in name:
                continue
            t = self.core.template(name)
            blocks.append(form("template", name.replace("_", " ").title(), [
                field("title", "Title", value=t["title"]), field("description", "Text", "textarea", t["description"]),
                field("color", "Colour", value=t["color"]), field("image", "Image URL", value=t["image"]),
                field("thumbnail", "Thumbnail URL", value=t["thumbnail"]),
                field("footer", "Footer", value=t["footer"])], "Save", name=name) |
                {"note": "Available: " + " ".join("{%s}" % p for p in places.split()), "collapsed": True,
                 "extra": button("template_reset", "Reset to default", name=name)})
        return "Bot messages", blocks

    def settings_page(self, uid, q):
        groups = {}
        for key, (label, kind, _, group) in SETTINGS.items():
            value = self.core.setting(key)
            options = []
            if kind in ("role", "roles"):
                options = ([("", "Not set")] if kind == "role" else []) + self.role_options()
                kind = "select" if kind == "role" else "multi"
            elif kind == "channel":
                options, kind = [("", "Not set")] + self.channel_options(), "select"
            elif kind == "bool":
                options, kind, value = [("", "No"), ("1", "Yes")], "select", "1" if value else ""
            elif kind != "number":
                kind = "text"
            groups.setdefault(group, []).append(field(key, label, kind, value, options))
        return "Settings", [form("settings", group, fields, "Save", group=group) for group, fields in groups.items()]

    def permissions_page(self, uid, q):
        fields = [field(k, label, "select", self.core.needed(k), [(n, name) for n, name in LEVELS.items()])
                  for k, (label, _) in PERMISSIONS.items()]
        return "Permissions", [{"type": "note", "text": "The lowest level that may do each thing. Higher levels can "
                                                        "always do it. Which Discord roles count as each level is set "
                                                        "in Settings."},
                               form("permissions", "Permission levels", fields, "Save permissions")]

    def log_table(self, title, rows):
        return table(title, ["When", "Who", "Action", "Target", "Detail", "From"], [
            [self.when(a["at"]), a["actor_name"], a["action"], a["target"], a["detail"], a["source"]] for a in rows])

    def logs_page(self, uid, q):
        like = f"%{q}%"
        rows = self.core.db.all("SELECT * FROM audit WHERE lower(actor_name||' '||action||' '||target||' '||detail) "
                                "LIKE ? ORDER BY id DESC LIMIT 500", like)
        return "Audit log", [self.log_table("Every action, newest first (500 shown; search for older)", rows)]

    async def view(self, request):
        uid = request["session"]["uid"]
        path = request.path
        q = request.query.get("q", "").strip().lower()
        pages = {"/": self.overview, "/members": self.members_page, "/promotions": self.promotions_page,
                 "/infractions": self.infractions_page, "/deployments": self.deployments_page,
                 "/operations": self.operations_page, "/leave": self.leave_page, "/blacklist": self.blacklist_page,
                 "/recruitment": self.recruitment_page, "/activity": self.activity_page, "/embeds": self.embeds_page,
                 "/messages": self.messages_page, "/logs": self.logs_page, "/settings": self.settings_page,
                 "/permissions": self.permissions_page}
        if path in pages:
            action = next(a for href, _, a in NAV if href == path)
            self.core.require(uid, action)
            title, blocks = pages[path](uid, q)
        elif "member" in request.match_info:
            target = int(request.match_info["member"])
            if target != uid:
                self.core.require(uid, "dashboard")
            title, blocks = self.member_page(uid, target)
        else:
            self.core.require(uid, "deployment")
            title, blocks = self.deployment_page(uid, int(request.match_info["dep"]))
        searchable = path in pages and path not in ("/", "/embeds", "/settings", "/permissions")
        return self.page(request, title, blocks, searchable=searchable)

    # ---------- actions ----------
    async def do(self, request):
        uid = request["session"]["uid"]
        data = await request.post()
        action = request.match_info["action"]
        v = lambda k, d="": str(data.get(k, d))
        num = lambda k: int(v(k)) if v(k).strip().isdigit() else 0
        core, w = self.core, "web"

        def target():
            if not num("uid"):
                raise Problem("Enter a member or a numeric Discord user ID.")
            return num("uid")

        async def run():
            if action == "rank":
                return await core.change_rank(uid, target(), v("direction") == "up", v("reason"), num("rank") or None, w)
            if action == "record":
                return await core.add_record(uid, target(), v("kind"), v("reason"), w)
            if action == "record_remove":
                return await core.remove_record(uid, num("id"), w)
            if action == "dm":
                return await core.dm(uid, target(), v("text"), w)
            if action == "role":
                return await core.toggle_role(uid, target(), num("role"), bool(v("add")), w)
            if action == "award":
                return await core.give_award(uid, target(), v("name"), v("reason"), w)
            if action == "award_remove":
                return await core.remove_award(uid, num("id"), w)
            if action == "note":
                return await core.add_note(uid, target(), v("text"), w)
            if action == "deployment_create":
                dep = await core.create_deployment(uid, v("title"), v("details"), v("starts"), v("deadline"), w)
                return f"Deployment #{dep} created. DMs are going out."
            if action == "deployment_edit":
                await core.edit_deployment(uid, num("id"), v("title"), v("details"), v("starts"), v("deadline"), w)
                return "Saved."
            if action == "deployment_end":
                left = await core.end_deployment(uid, num("id"), w)
                return f"Ended. {left} member(s) to review." if left else "Ended. Everyone is accounted for."
            if action == "deployment_cancel":
                await core.cancel_deployment(uid, num("id"), w)
                return "Cancelled."
            if action == "deployment_remind":
                return f"Reminding {await core.remind_now(uid, num('id'), w)} member(s)."
            if action == "review":
                return await core.review(uid, num("id"), target(), v("decision"), v("reason"), w)
            if action == "operation_create":
                return f"Operation #{await core.create_operation(uid, v('name'), v('details'), v('starts'), w)} created."
            if action == "operation_status":
                if v("status") not in ("active", "ended", "cancelled"):
                    raise Problem("Unknown status.")
                return await core.set_operation(uid, num("id"), v("status"), source=w)
            if action == "operation_edit":
                return await core.set_operation(uid, num("id"), None, v("name"), v("details"), v("starts"), w)
            if action == "rally_start":
                return f"Rally #{await core.start_rally(uid, v('title'), v('details'), num('needed') or 5, w)} is open."
            if action == "rally_end":
                return await core.end_rally(uid, num("id"), w)
            if action == "leave_request":
                return await core.request_leave(uid, v("start"), v("end"), v("reason"), w)
            if action == "leave_decide":
                return await core.decide_leave(uid, num("id"), bool(v("approve")), w)
            if action == "blacklist_add":
                return await core.blacklist_add(uid, target(), v("reason"), v("evidence"), w)
            if action == "blacklist_remove":
                return await core.blacklist_remove(uid, target(), w)
            if action == "recruit":
                return await core.recruit(uid, target(), v("status"), v("notes"), w)
            if action == "embed":
                values = {k: v(k) for k in ("title", "description", "color", "image", "thumbnail", "footer")}
                buttons = [(v(f"label{n}"), v(f"url{n}")) for n in (1, 2, 3)]
                if not num("channel"):
                    return await core.announcement(uid, values, bool(v("ping")), buttons, w)
                message = core.custom(values, buttons)
                if v("ping"):
                    core.require(uid, "announcement")
                    message["content"] = f"<@&{core.setting('family_role')}>"
                return await core.send(uid, num("channel"), message, w)
            if action == "message":
                return await core.send(uid, num("channel"), {"content": v("text")[:2000], "embed": None,
                                                             "buttons": []}, w)
            if action == "broadcast":
                return await core.broadcast(uid, v("title"), v("text"), w)
            if action == "verify_panel":
                return await core.send(uid, num("channel"), core.render(
                    "verify", buttons=[{"label": "Verify", "emoji": "✅", "style": "green", "id": "tgf:verify"}],
                    family=core.setting("family_name")), w, "settings")
            if action == "template":
                core.set_template(uid, v("name"), {k: v(k) for k in (
                    "title", "description", "color", "image", "thumbnail", "footer")}, w)
                return "Message saved."
            if action == "template_reset":
                core.reset_template(uid, v("name"), w)
                return "Back to the default."
            if action == "settings":
                core.require(uid, "settings")
                for key, (label, kind, _, group) in SETTINGS.items():
                    if group == v("group"):
                        value = " ".join(data.getall(key, [])) if kind == "roles" else v(key)
                        try:
                            core.set_setting(uid, key, value, w)
                        except Problem as error:
                            raise Problem(f"{label}: {error}")
                return "Settings saved."
            if action == "permissions":
                core.require(uid, "permissions")
                for key in PERMISSIONS:
                    if key in data:
                        core.set_permission(uid, key, num(key), w)
                return "Permissions saved."
            raise Problem("Unknown action.")

        try:
            message = await run()
        except Problem as error:
            message = f"⚠ {error}"
        back = request.headers.get("Referer", "/")
        back = "/" + back.split("/", 3)[3] if back.count("/") >= 3 else "/"
        response = web.HTTPSeeOther("/" + back.lstrip("/\\"))
        response.set_cookie("tgf_msg", message[:300], max_age=30, httponly=True, secure=self.secure, samesite="Lax")
        return response

    # ---------- app ----------
    @web.middleware
    async def guard(self, request, handler):
        try:
            if request.path not in ("/login", "/auth", "/callback", "/logout", "/health"):
                session = self.session(request)
                if not session:
                    raise web.HTTPFound("/login")
                request["session"] = session
                if request.method == "POST":
                    sent = str((await request.post()).get("csrf", ""))
                    if not secrets.compare_digest(sent.encode(), session["csrf"].encode()):
                        raise web.HTTPForbidden(text="Your session expired. Reload the page and try again.")
            response = await handler(request)
        except Problem as error:
            response = self.page(request, "Not available", [{"type": "note", "text": str(error)}], status=403)
        except web.HTTPException:
            raise
        except Exception as error:
            print("Web error:", repr(error))
            response = self.page(request, "Something went wrong", [{"type": "note", "text":
                                 "Try again. The error was written to the bot's log."}], status=500)
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def app(self):
        app = web.Application(middlewares=[self.guard])

        async def health(request):
            return web.Response(text="ok")
        app.add_routes([web.get("/health", health), web.get("/login", self.login), web.post("/login", self.login),
                        web.get("/auth", self.discord_login), web.get("/callback", self.callback),
                        web.post("/logout", self.logout), web.post("/do/{action}", self.do),
                        web.get(r"/members/{member:\d+}", self.view), web.get(r"/deployments/{dep:\d+}", self.view)])
        app.add_routes([web.get(href, self.view) for href, _, _ in NAV])
        return app
