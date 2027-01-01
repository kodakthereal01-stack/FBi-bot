"""All rules live here. The Discord commands and the web dashboard both call these methods,
so permission checks and the audit log are the same everywhere.

A message is a plain dict: {content, embed: {title, description, color, image, thumbnail, footer}, buttons}
and `gateway` is whatever delivers it (the Discord bot, or a fake one for the demo and tests).
"""
import asyncio
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from config import LEVELS, PERMISSIONS, SETTINGS, TEMPLATES
from db import now

KINDS = ("warning", "infraction", "strike")
PERMISSION_FOR = {"warning": "warn", "infraction": "infraction", "strike": "strike"}
RECRUIT_STATUS = ("applied", "trial", "accepted", "rejected", "left")


class Problem(Exception):
    """Something the user can fix; the text is shown to them."""


def fill(text, values):
    return re.sub(r"\{(\w+)\}", lambda m: str(values[m[1]]) if m[1] in values else m[0], text or "")


def clean_url(url):
    url = (url or "").strip()
    if url and not re.fullmatch(r"https?://[^\s]+\.[^\s]+", url):
        raise Problem(f"Not a valid link: {url[:80]}")
    return url


def parse_color(text):
    text = (text or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", text):
        raise Problem("Colours are written like #8B0000.")
    return "#" + text.upper()


class Core:
    def __init__(self, db, gateway=None, dm_delay=1.0):
        self.db, self.gw, self.dm_delay = db, gateway, dm_delay
        self.tasks = set()
        self.send_lock = asyncio.Lock()

    # ---------- settings, templates ----------
    def setting(self, key):
        return self.db.get(f"set:{key}", SETTINGS[key][2])

    def set_setting(self, actor, key, value, source):
        self.require(actor, "settings")
        if key not in SETTINGS:
            raise Problem("Unknown setting.")
        kind = SETTINGS[key][1]
        ids = [int(x) for x in re.findall(r"\d+", str(value or ""))] if kind in ("role", "roles", "channel") else []
        if kind in ("role", "channel"):
            value = ids[0] if ids else None
        elif kind == "roles":
            value = ids
        elif kind == "number":
            if not str(value).strip().isdigit():
                raise Problem("Use a whole number.")
            value = int(value)
        elif kind == "bool":
            value = str(value).lower() in ("1", "true", "yes", "on")
        elif kind == "color":
            value = parse_color(value)
        elif kind == "url":
            value = clean_url(value)
        else:
            value = str(value).strip()[:200]
            if key == "timezone":
                try:
                    ZoneInfo(value)
                except Exception:
                    raise Problem("Unknown timezone. Example: Europe/Copenhagen")
            if key == "reminder_minutes" and not re.fullmatch(r"[\d, ]*", value):
                raise Problem("Use numbers separated by commas.")
        if value != self.setting(key):
            self.db.put(f"set:{key}", value)
            self.log(actor, "setting changed", key, str(value), source)

    def template(self, name):
        title, text, _ = TEMPLATES[name]
        return self.db.get(f"tpl:{name}", {"title": title, "description": text, "color": "", "image": "",
                                           "thumbnail": "", "footer": ""})

    def set_template(self, actor, name, values, source):
        self.require(actor, "templates")
        if name not in TEMPLATES:
            raise Problem("Unknown message.")
        saved = {**self.template(name), **self.embed_values(values)}
        self.db.put(f"tpl:{name}", saved)
        self.log(actor, "message edited", name, saved["title"], source)

    def reset_template(self, actor, name, source):
        self.require(actor, "templates")
        self.db.run("DELETE FROM kv WHERE key=?", f"tpl:{name}")
        self.log(actor, "message reset", name, "", source)

    def embed_values(self, v):
        out = {k: (v.get(k) or "").strip() for k in ("title", "description", "footer") if k in v}
        if "title" in out:
            out["title"] = out["title"][:256]
        if "description" in out:
            out["description"] = out["description"][:4000]
        if "color" in v:
            out["color"] = parse_color(v["color"]) if v["color"].strip() else ""
        for k in ("image", "thumbnail"):
            if k in v:
                out[k] = clean_url(v[k])
        return out

    def embed(self, values):
        """Fill in the family's colour, footer and logo where a message has none of its own."""
        return {"title": values.get("title", "")[:256], "description": values.get("description", "")[:4000],
                "color": values.get("color") or self.setting("color"),
                "footer": values.get("footer") or self.setting("footer"),
                "image": values.get("image", ""), "thumbnail": values.get("thumbnail") or self.setting("logo")}

    def render(self, name, buttons=(), content="", **values):
        t = self.template(name)
        shown = {**t, "title": fill(t["title"], values), "description": fill(t["description"], values)}
        return {"content": content, "embed": self.embed(shown), "buttons": list(buttons)}

    # ---------- people and permissions ----------
    def member(self, uid):
        return self.gw.member(uid) if uid else None

    def name(self, uid):
        if not uid:
            return "System"
        m = self.member(uid)
        if m:
            return m["name"]
        r = self.db.one("SELECT name FROM names WHERE uid=?", uid)
        return r["name"] if r else str(uid)

    def remember(self, m):
        self.db.run("INSERT OR REPLACE INTO names VALUES(?,?)", m["id"], m["name"])

    def level(self, uid):
        if self.gw.is_owner(uid):
            return 3
        m = self.member(uid)
        if not m:
            return 0
        roles = set(m["roles"])
        for level, key in ((3, "owner_roles"), (2, "high_roles"), (1, "low_roles")):
            if roles & set(self.setting(key)):
                return level
        return 0

    def needed(self, action):
        return self.db.get("permissions", {}).get(action, PERMISSIONS[action][1])

    def can(self, uid, action):
        return self.level(uid) >= self.needed(action)

    def require(self, uid, action):
        if not self.can(uid, action):
            raise Problem(f"You need {LEVELS[self.needed(action)]} to do that ({PERMISSIONS[action][0].lower()}).")

    def set_permission(self, actor, action, level, source):
        self.require(actor, "permissions")
        level = int(level)
        if action not in PERMISSIONS or level not in LEVELS:
            raise Problem("Unknown permission.")
        if action in ("permissions", "settings") and level < 2:
            raise Problem("Settings and permissions can't be opened below High Command.")
        if level != self.needed(action):
            self.db.put("permissions", {**self.db.get("permissions", {}), action: level})
            self.log(actor, "permission changed", action, LEVELS[level], source)

    def outranks(self, actor, uid):
        """Staff can only act on people below their own level. The Owner can act on anyone."""
        mine = self.level(actor)
        if mine < 3 and (actor == uid or self.level(uid) >= mine):
            raise Problem("You can only do that to members below your own level.")

    def must_member(self, uid):
        m = self.member(uid)
        if not m:
            raise Problem("That user is not in the server.")
        self.remember(m)
        return m

    def family(self):
        role = self.setting("family_role")
        return [m for m in self.gw.members() if role in m["roles"] and not m["bot"]]

    def log(self, actor, action, target="", detail="", source="discord"):
        if isinstance(target, int):
            target = f"{self.name(target)} ({target})"
        self.db.insert("audit", at=now(), actor=actor, actor_name=self.name(actor), action=action,
                       target=str(target), detail=str(detail)[:500], source=source)
        channel = self.setting("log_channel")
        if channel and source != "system":
            self.background(self.gw.post(channel, {"content": "", "buttons": [], "embed": self.embed(
                {"title": action.title(), "description": f"**By:** {self.name(actor)} ({source})\n"
                                                          f"**Target:** {target or '-'}\n{str(detail)[:500]}"})}))

    def background(self, coroutine):
        try:
            task = asyncio.get_running_loop().create_task(coroutine)
        except RuntimeError:
            return coroutine.close()
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def drain(self):
        while self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)

    async def announce(self, channel_key, message):
        channel = self.setting(channel_key) or self.setting("announce_channel")
        return (await self.gw.post(channel, message)) if channel else None

    # ---------- time ----------
    def tz(self):
        return ZoneInfo(self.setting("timezone"))

    def parse_time(self, text):
        """'in 2h', 'in 90m', 'in 3d', '20:00' (next one), or '31-01-2027 20:00'."""
        text = (text or "").strip().lower().replace("t", " ") if re.match(r"\d{4}-", str(text)) else \
            (text or "").strip().lower()
        m = re.fullmatch(r"in\s*(\d+)\s*([mhd])", text)
        if m:
            return now() + int(m[1]) * {"m": 60, "h": 3600, "d": 86400}[m[2]]
        here = datetime.now(self.tz())
        for form in ("%d-%m-%Y %H:%M", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M", "%d-%m-%Y", "%Y-%m-%d"):
            try:
                return int(datetime.strptime(text, form).replace(tzinfo=self.tz()).timestamp())
            except ValueError:
                pass
        try:
            clock = datetime.strptime(text, "%H:%M")
        except ValueError:
            raise Problem("Write the time like 20:00, 31-01-2027 20:00 or: in 2h")
        when = here.replace(hour=clock.hour, minute=clock.minute, second=0, microsecond=0)
        return int((when if when > here else when + timedelta(days=1)).timestamp())

    # ---------- deployments ----------
    def deployment(self, dep):
        d = self.db.one("SELECT * FROM deployments WHERE id=?", int(dep))
        if not d:
            raise Problem("No deployment with that number.")
        return d

    def manage_deployment(self, actor, dep, status="open"):
        d = self.deployment(dep)
        self.require(actor, "deployment")
        if d["host"] != actor and self.level(actor) < 2:
            raise Problem("Only the host or High Command can change this deployment.")
        if status and d["status"] != status:
            raise Problem(f"This deployment is already {d['status']}.")
        return d

    def deploy_values(self, d):
        return {"title": d["title"], "details": d["details"], "starts": f"<t:{d['starts']}:F>",
                "deadline": f"<t:{d['deadline']}:R>", "host": f"<@{d['host']}>"}

    def deploy_message(self, template, d, buttons=True):
        return self.render(template, buttons=[
            {"label": "Acknowledge", "emoji": "✅", "style": "green", "id": f"tgf:ack:{d['id']}"},
            {"label": "Can't attend", "emoji": "📝", "style": "grey", "id": f"tgf:excuse:{d['id']}"},
        ] if buttons else [], **self.deploy_values(d))

    def on_leave(self, uid, when):
        return bool(self.db.one("SELECT 1 FROM loa WHERE uid=? AND status='approved' AND start<=? AND end>=?",
                                uid, when, when))

    def deadline_for(self, starts):
        deadline = starts - self.setting("ack_hours_before") * 3600
        if deadline <= now():
            deadline = starts
        return deadline

    async def create_deployment(self, actor, title, details, starts, deadline="", source="discord"):
        self.require(actor, "deployment")
        if not title.strip():
            raise Problem("Give the deployment a title.")
        if not self.setting("family_role"):
            raise Problem("Choose the Greco Family role in Settings first.")
        start = self.parse_time(starts)
        if start <= now():
            raise Problem("The start time must be in the future.")
        end = self.parse_time(deadline) if deadline.strip() else self.deadline_for(start)
        if not now() < end <= start:
            raise Problem("The deadline must be between now and the start time.")
        dep = self.db.insert("deployments", title=title.strip()[:150], details=details.strip()[:2000], starts=start,
                             deadline=end, host=actor, created=now())
        for m in self.family():
            if m["id"] != actor:
                self.remember(m)
                status = "leave" if self.on_leave(m["id"], start) else "pending"
                self.db.insert("recipients", dep=dep, uid=m["id"], status=status)
        self.log(actor, "deployment created", f"#{dep} {title}", details, source)
        d = self.deployment(dep)
        await self.announce("announce_channel", self.deploy_message("deploy_dm", d, buttons=False))
        self.background(self.send_invites(dep))
        return dep

    async def send_invites(self, dep):
        """DM everyone who hasn't had the announcement yet. Safe to call again after a restart."""
        async with self.send_lock:
            d = self.deployment(dep)
            rows = self.db.all("SELECT uid FROM recipients WHERE dep=? AND dm_msg IS NULL AND dm_failed=0 "
                               "AND status!='leave'", dep)
            for r in rows:
                if self.deployment(dep)["status"] != "open":
                    return
                msg = await self.gw.dm(r["uid"], self.deploy_message("deploy_dm", d), react="✅")
                self.db.run("UPDATE recipients SET dm_msg=?, dm_failed=? WHERE dep=? AND uid=?",
                            msg, 0 if msg else 1, dep, r["uid"])
                await asyncio.sleep(self.dm_delay)

    async def edit_deployment(self, actor, dep, title="", details="", starts="", deadline="", source="discord"):
        d = self.manage_deployment(actor, dep)
        new = {"title": title.strip()[:150] or d["title"], "details": details.strip()[:2000] or d["details"],
               "starts": d["starts"], "deadline": d["deadline"]}
        if starts.strip():
            new["starts"] = self.parse_time(starts)
            new["deadline"] = self.deadline_for(new["starts"])
        if deadline.strip():
            new["deadline"] = self.parse_time(deadline)
        if all(new[k] == d[k] for k in new):
            return
        if (new["deadline"] != d["deadline"] or new["starts"] != d["starts"]) and not \
                now() < new["deadline"] <= new["starts"]:
            raise Problem("The deadline must be between now and the start time.")
        self.db.run("UPDATE deployments SET title=?, details=?, starts=?, deadline=? WHERE id=?",
                    new["title"], new["details"], new["starts"], new["deadline"], d["id"])
        if new["deadline"] != d["deadline"]:
            self.db.run("UPDATE recipients SET reminders=0 WHERE dep=?", d["id"])
        self.log(actor, "deployment edited", f"#{dep} {new['title']}", "", source)
        self.background(self.tell_recipients(d["id"], "deploy_update"))

    async def tell_recipients(self, dep, template):
        d = self.deployment(dep)
        for r in self.db.all("SELECT uid FROM recipients WHERE dep=? AND dm_msg IS NOT NULL", dep):
            await self.gw.dm(r["uid"], self.deploy_message(template, d, buttons=False))
            await asyncio.sleep(self.dm_delay)

    async def cancel_deployment(self, actor, dep, source="discord"):
        d = self.manage_deployment(actor, dep)
        self.db.run("UPDATE deployments SET status='cancelled', ended=? WHERE id=?", now(), d["id"])
        self.log(actor, "deployment cancelled", f"#{dep} {d['title']}", "", source)
        self.background(self.tell_recipients(d["id"], "deploy_cancel"))

    async def acknowledge(self, uid, dep):
        d = self.deployment(dep)
        r = self.db.one("SELECT * FROM recipients WHERE dep=? AND uid=?", d["id"], uid)
        if not r:
            raise Problem("You are not on this deployment's list.")
        if r["status"] == "ack":
            return "You have already acknowledged this deployment."
        if d["status"] != "open" or now() > d["deadline"]:
            raise Problem("The deadline has passed. Contact the host.")
        self.db.run("UPDATE recipients SET status='ack', acked_at=? WHERE dep=? AND uid=?", now(), d["id"], uid)
        self.log(uid, "deployment acknowledged", f"#{dep} {d['title']}", "", "system")
        return "Acknowledged. See you there."

    async def excuse(self, uid, dep, text):
        d = self.deployment(dep)
        if d["status"] != "open" or now() > d["deadline"]:
            raise Problem("The deadline has passed. Contact the host.")
        cur = self.db.run("UPDATE recipients SET excuse=?, status='pending' WHERE dep=? AND uid=?",
                          text.strip()[:500], d["id"], uid)
        if not cur.rowcount:
            raise Problem("You are not on this deployment's list.")
        self.log(uid, "excuse sent", f"#{dep} {d['title']}", text, "system")
        await self.gw.dm(d["host"], {"content": f"📝 {self.name(uid)} can't attend **{d['title']}**: {text[:500]}",
                                     "embed": None, "buttons": []})
        return "Your reason was sent to the host, who decides whether you are excused."

    def unanswered(self, dep):
        """Members the host still has to decide on."""
        d = self.deployment(dep)
        rows = self.db.all("SELECT * FROM recipients WHERE dep=? AND status='pending' AND review IS NULL", d["id"])
        out = []
        for r in rows:
            if self.on_leave(r["uid"], d["starts"]):
                self.db.run("UPDATE recipients SET status='leave' WHERE dep=? AND uid=?", d["id"], r["uid"])
            else:
                out.append(r)
        return out

    def review_message(self, dep):
        d = self.deployment(dep)
        rows = self.unanswered(dep)
        lines = [f"• {self.name(r['uid'])}" + (" (could not be DMed)" if r["dm_failed"] or not r["dm_msg"] else "")
                 + (f": “{r['excuse'][:80]}”" if r["excuse"] else "") for r in rows]
        message = self.render("deploy_review", title=d["title"], count=len(rows), list="\n".join(lines)[:3000])
        if rows:
            message["buttons"] = [{"select": f"tgf:pick:{d['id']}", "label": "Choose a member to review",
                                   "options": [(self.name(r["uid"])[:100], str(r["uid"])) for r in rows[:25]]}]
        return message

    async def end_deployment(self, actor, dep, source="discord"):
        d = self.manage_deployment(actor, dep)
        self.db.run("UPDATE deployments SET status='ended', ended=? WHERE id=?", now(), d["id"])
        self.log(actor, "deployment ended", f"#{dep} {d['title']}", "", source)
        if self.unanswered(d["id"]):
            await self.gw.dm(d["host"], self.review_message(d["id"]))
        return len(self.unanswered(d["id"]))

    def can_review(self, actor, dep):
        d = self.deployment(dep)
        if actor != d["host"]:
            self.require(actor, "deployment_review")
        elif self.level(actor) < 1:
            raise Problem("You are no longer staff.")
        return d

    async def review(self, actor, dep, uid, decision, reason, source="discord"):
        """The only way a deployment leads to an infraction: a person confirms it."""
        d = self.can_review(actor, dep)
        if d["status"] != "ended":
            raise Problem("End the deployment before reviewing it.")
        if decision not in ("infracted", "exempt", "dismissed"):
            raise Problem("Choose infract, exempt or dismiss.")
        reason = reason.strip()[:500]
        if decision != "dismissed" and not reason:
            raise Problem("A reason is required.")
        cur = self.db.run("UPDATE recipients SET review=?, review_reason=?, reviewed_by=?, reviewed_at=? "
                          "WHERE dep=? AND uid=? AND status='pending' AND review IS NULL",
                          decision, reason, actor, now(), d["id"], uid)
        if not cur.rowcount:
            raise Problem("That member is already handled.")
        self.log(actor, f"deployment review: {decision}", uid, f"#{dep} {d['title']}. {reason}", source)
        if decision == "infracted":
            await self.add_record(actor, uid, "infraction", reason, source, deployment_id=d["id"], checked=True)
        return f"{self.name(uid)}: {decision}."

    async def tick(self):
        """Resume unsent invites and send due reminders. Never issues infractions."""
        minutes = sorted((int(x) for x in re.findall(r"\d+", self.setting("reminder_minutes"))), reverse=True)
        for d in self.db.all("SELECT * FROM deployments WHERE status='open'"):
            await self.send_invites(d["id"])
            left = d["deadline"] - now()
            due = sum(1 for m in minutes if 0 < left <= m * 60)
            if not due:
                continue
            for r in self.db.all("SELECT uid FROM recipients WHERE dep=? AND status='pending' AND excuse IS NULL "
                                 "AND dm_msg IS NOT NULL AND reminders<?", d["id"], due):
                await self.remind(d, r["uid"], due)

    async def remind(self, d, uid, count):
        msg = await self.gw.dm(uid, self.deploy_message("deploy_reminder", d), react="✅")
        self.db.run("UPDATE recipients SET reminders=?, dm_msg=COALESCE(?, dm_msg) WHERE dep=? AND uid=?",
                    count, msg, d["id"], uid)
        await asyncio.sleep(self.dm_delay)

    async def remind_now(self, actor, dep, source="discord"):
        d = self.manage_deployment(actor, dep)
        rows = self.db.all("SELECT * FROM recipients WHERE dep=? AND status='pending' AND excuse IS NULL", d["id"])

        async def send():
            for r in rows:
                await self.remind(d, r["uid"], r["reminders"])
        self.background(send())
        self.log(actor, "reminders sent", f"#{dep} {d['title']}", f"{len(rows)} members", source)
        return len(rows)

    def deployment_counts(self, dep):
        rows = self.db.all("SELECT status, review, dm_failed FROM recipients WHERE dep=?", dep)
        return {"invited": len(rows), "acknowledged": sum(r["status"] == "ack" for r in rows),
                "waiting": sum(r["status"] == "pending" and not r["review"] for r in rows),
                "on leave": sum(r["status"] == "leave" for r in rows),
                "infracted": sum(r["review"] == "infracted" for r in rows),
                "DM failed": sum(r["dm_failed"] for r in rows)}

    def participation(self, uid=None):
        """Per member: deployments invited to and acknowledged, cancelled ones excluded."""
        rows = self.db.all(
            "SELECT r.uid, COUNT(*) invited, SUM(r.status='ack') acked, SUM(COALESCE(r.review,'')='infracted') missed "
            "FROM recipients r JOIN deployments d ON d.id=r.dep WHERE d.status!='cancelled' AND r.status!='leave' "
            "AND (? IS NULL OR r.uid=?) GROUP BY r.uid ORDER BY acked DESC", uid, uid)
        for r in rows:
            r["rate"] = round(100 * r["acked"] / r["invited"])
        return rows

    # ---------- infractions, warnings, strikes ----------
    def active_records(self, uid=None, kind=None):
        return self.db.all("SELECT * FROM records WHERE removed_at IS NULL AND (expires IS NULL OR expires>?) "
                           "AND (? IS NULL OR uid=?) AND (? IS NULL OR kind=?) ORDER BY id DESC",
                           now(), uid, uid, kind, kind)

    async def add_record(self, actor, uid, kind, reason, source="discord", deployment_id=None, checked=False):
        if kind not in KINDS:
            raise Problem("Unknown record type.")
        if not checked:  # a confirmed deployment review has already been authorised
            self.require(actor, PERMISSION_FOR[kind])
            self.outranks(actor, uid)
        if not reason.strip():
            raise Problem("A reason is required.")
        if self.member(uid):
            self.remember(self.member(uid))
        days = self.setting("infraction_expire_days")
        rid = self.db.insert("records", uid=uid, kind=kind, reason=reason.strip()[:500], by=actor, at=now(),
                             expires=now() + days * 86400 if days and kind != "strike" else None,
                             deployment_id=deployment_id)
        self.log(actor, f"{kind} issued", uid, f"#{rid} {reason}", source)
        sent = await self.gw.dm(uid, self.render("record_dm", kind=kind, reason=reason.strip()[:500],
                                                 by=f"<@{actor}>", id=rid))
        strikes = len(self.active_records(uid, "strike"))
        if kind == "strike" and self.setting("strike_limit") and strikes >= self.setting("strike_limit"):
            await self.announce("log_channel", {"content": "", "buttons": [], "embed": self.embed(
                {"title": "🚩 Strike limit reached", "description": f"<@{uid}> has {strikes} active strikes."})})
        return f"{kind.title()} #{rid} saved" + ("." if sent else ", but I couldn't DM them.")

    async def remove_record(self, actor, rid, source="discord"):
        self.require(actor, "record_remove")
        r = self.db.one("SELECT * FROM records WHERE id=? AND removed_at IS NULL", int(rid))
        if not r:
            raise Problem("No active record with that number.")
        self.outranks(actor, r["uid"])
        self.db.run("UPDATE records SET removed_by=?, removed_at=? WHERE id=?", actor, now(), r["id"])
        self.log(actor, f"{r['kind']} removed", r["uid"], f"#{rid}", source)
        await self.gw.dm(r["uid"], self.render("record_removed_dm", kind=r["kind"], id=rid, by=f"<@{actor}>"))
        return f"Removed #{rid}."

    # ---------- ranks ----------
    def ladder(self):
        chosen = set(self.setting("ranks"))
        return sorted((r for r in self.gw.roles() if r["id"] in chosen), key=lambda r: r["position"])

    def rank_of(self, uid):
        m = self.member(uid)
        held = set(m["roles"]) if m else set()
        return next((r for r in reversed(self.ladder()) if r["id"] in held), None)

    async def change_rank(self, actor, uid, up, reason="", rank=None, source="discord"):
        self.require(actor, "promote")
        self.outranks(actor, uid)
        self.must_member(uid)
        ladder = self.ladder()
        if not ladder:
            raise Problem("Choose the rank roles in Settings first.")
        ids = [r["id"] for r in ladder]
        old = self.rank_of(uid)
        n = ids.index(old["id"]) if old else -1
        if rank:
            if rank not in ids:
                raise Problem("That role is not one of the ranks.")
            target = ids.index(rank)
            if (target <= n) if up else (target >= n):
                raise Problem(f"That rank is not {'above' if up else 'below'} their current rank.")
        else:
            target = n + 1 if up else n - 1
        if not 0 <= target < len(ladder):
            raise Problem(f"They already have the {'highest' if up else 'lowest'} rank.")
        new = ladder[target]
        if self.level(actor) < 3:
            mine = self.rank_of(actor)
            if mine and new["position"] >= mine["position"]:
                raise Problem("You can't give a rank equal to or above your own.")
        # new rank first, so a failure never leaves someone without one
        if not await self.gw.add_role(uid, new["id"], "Rank change"):
            raise Problem("I couldn't change their role. My role must be above the ranks.")
        if old:
            await self.gw.remove_role(uid, old["id"], "Rank change")
        reason = reason.strip()[:500] or "No reason given"
        self.db.insert("ranklog", uid=uid, old=old["id"] if old else None, new=new["id"], by=actor,
                       reason=reason, at=now())
        word = "promotion" if up else "demotion"
        self.log(actor, word, uid, f"{old['name'] if old else 'no rank'} → {new['name']}. {reason}", source)
        message = self.render(word, content=f"<@{uid}>", user=f"<@{uid}>", by=f"<@{actor}>", reason=reason,
                              old=f"<@&{old['id']}>" if old else "no rank", new=f"<@&{new['id']}>")
        await self.announce("promotion_channel", message)
        await self.gw.dm(uid, message)
        return f"{self.name(uid)} is now {new['name']}."

    async def toggle_role(self, actor, uid, role, add, source="discord"):
        self.require(actor, "roles")
        self.outranks(actor, uid)
        self.must_member(uid)
        found = next((r for r in self.gw.roles() if r["id"] == role), None)
        if not found or not found["assignable"]:
            raise Problem("I can't manage that role. It must be below my role and not an admin role.")
        protected = self.setting("owner_roles") + self.setting("high_roles") + self.setting("low_roles")
        if role in protected and self.level(actor) < 3:
            raise Problem("Only the Owner can change command roles.")
        change = self.gw.add_role if add else self.gw.remove_role
        if not await change(uid, role, f"By {self.name(actor)}"):
            raise Problem("Discord refused the role change.")
        self.log(actor, "role added" if add else "role removed", uid, found["name"], source)
        return "Role updated."

    # ---------- messaging ----------
    def custom(self, values, buttons=()):
        v = self.embed_values(values)
        if not (v.get("title") or v.get("description") or v.get("image")):
            raise Problem("An embed needs a title, text or image.")
        links = []
        for label, url in buttons:
            if label.strip() and url.strip():
                links.append({"label": label.strip()[:80], "url": clean_url(url)})
        return {"content": "", "embed": self.embed(v), "buttons": links[:5]}

    async def send(self, actor, channel, message, source="discord", action="message"):
        self.require(actor, action)
        if channel not in [c["id"] for c in self.gw.channels()]:
            raise Problem("Choose a channel.")
        if not await self.gw.post(channel, message):
            raise Problem("I can't post in that channel.")
        text = message["content"] or (message["embed"] or {}).get("title", "")
        self.log(actor, f"{action} sent", f"channel {channel}", text, source)
        return "Sent."

    async def announcement(self, actor, values, ping=False, buttons=(), source="discord"):
        message = self.custom(values, buttons)
        role = self.setting("family_role")
        if ping and role:
            message["content"] = f"<@&{role}>"
        return await self.send(actor, self.setting("announce_channel"), message, source, "announcement")

    async def dm(self, actor, uid, text, source="discord"):
        self.require(actor, "dm")
        self.must_member(uid)
        if not text.strip():
            raise Problem("Write a message.")
        if not await self.gw.dm(uid, self.custom({"title": f"Message from {self.setting('family_name')}",
                                                  "description": text})):
            raise Problem("Their DMs are closed.")
        self.log(actor, "dm sent", uid, text, source)
        return "Sent."

    async def broadcast(self, actor, title, text, source="discord"):
        self.require(actor, "broadcast")
        message = self.custom({"title": title, "description": text})
        people = self.family()
        if not people:
            raise Problem("Nobody has the Greco Family role.")

        async def run():
            failed = 0
            async with self.send_lock:
                for m in people:
                    failed += not await self.gw.dm(m["id"], message)
                    await asyncio.sleep(self.dm_delay)
            self.log(actor, "broadcast finished", title, f"{len(people) - failed} delivered, {failed} failed", source)
        self.log(actor, "broadcast started", title, text, source)
        self.background(run())
        return f"Sending to {len(people)} members."

    # ---------- operations and rallies ----------
    def operation_message(self, o):
        return self.render("operation", name=o["name"], details=o["details"], starts=f"<t:{o['starts']}:F>",
                           host=f"<@{o['host']}>", status=o["status"].title())

    async def create_operation(self, actor, name, details, starts, source="discord"):
        self.require(actor, "operation")
        if not name.strip():
            raise Problem("Give the operation a name.")
        oid = self.db.insert("operations", name=name.strip()[:150], details=details.strip()[:2000],
                             starts=self.parse_time(starts), host=actor, created=now())
        o = self.db.one("SELECT * FROM operations WHERE id=?", oid)
        channel = self.setting("operation_channel") or self.setting("announce_channel")
        msg = await self.announce("operation_channel", self.operation_message(o))
        self.db.run("UPDATE operations SET channel=?, msg=? WHERE id=?", channel, msg, oid)
        self.log(actor, "operation created", f"#{oid} {name}", details, source)
        return oid

    async def set_operation(self, actor, oid, status=None, name="", details="", starts="", source="discord"):
        """Start, end, cancel or edit an operation."""
        self.require(actor, "operation")
        o = self.db.one("SELECT * FROM operations WHERE id=?", int(oid))
        if not o:
            raise Problem("No operation with that number.")
        allowed = {"active": ("planned",), "ended": ("active",), "cancelled": ("planned", "active"),
                   None: ("planned", "active")}
        if o["status"] not in allowed[status]:
            raise Problem(f"This operation is {o['status']}.")
        o.update(status=status or o["status"], name=name.strip()[:150] or o["name"],
                 details=details.strip()[:2000] or o["details"],
                 starts=self.parse_time(starts) if starts.strip() else o["starts"])
        self.db.run("UPDATE operations SET status=?, name=?, details=?, starts=?, ended=? WHERE id=?",
                    o["status"], o["name"], o["details"], o["starts"],
                    now() if status in ("ended", "cancelled") else None, o["id"])
        if o["msg"]:
            await self.gw.edit(o["channel"], o["msg"], self.operation_message(o))
        if status:
            await self.announce("operation_channel", self.operation_message(o))
        self.log(actor, f"operation {status or 'edited'}", f"#{oid} {o['name']}", "", source)
        return f"Operation #{oid} {status or 'updated'}."

    def tally(self, rid):
        votes = [v["vote"] for v in self.db.all("SELECT vote FROM votes WHERE rally=?", rid)]
        return votes.count("yes"), votes.count("no")

    def rally(self, rid):
        r = self.db.one("SELECT * FROM rallies WHERE id=?", int(rid))
        if not r:
            raise Problem("No rally with that number.")
        return r

    def rally_message(self, r):
        yes, no = self.tally(r["id"])
        buttons = [{"label": "I'm in", "emoji": "✅", "style": "green", "id": f"tgf:yes:{r['id']}"},
                   {"label": "Can't", "emoji": "✖️", "style": "grey", "id": f"tgf:no:{r['id']}"}]
        return self.render("rally", buttons=[] if r["status"] == "ended" else buttons, title=r["title"],
                           details=r["details"], host=f"<@{r['host']}>", yes=yes, no=no, needed=r["needed"],
                           status=r["status"].title())

    async def start_rally(self, actor, title, details, needed=5, source="discord"):
        self.require(actor, "rally")
        if not title.strip():
            raise Problem("Give the rally a title.")
        channel = self.setting("operation_channel") or self.setting("announce_channel")
        if not channel:
            raise Problem("Choose an operations channel in Settings first.")
        rid = self.db.insert("rallies", title=title.strip()[:150], details=details.strip()[:2000], host=actor,
                             needed=max(1, int(needed)), channel=channel, created=now())
        msg = await self.gw.post(channel, self.rally_message(self.rally(rid)))
        self.db.run("UPDATE rallies SET msg=? WHERE id=?", msg, rid)
        self.log(actor, "rally started", f"#{rid} {title}", details, source)
        return rid

    async def vote(self, uid, rid, vote):
        r = self.rally(rid)
        if r["status"] == "ended":
            raise Problem("This rally is over.")
        role = self.setting("family_role")
        if role and role not in self.must_member(uid)["roles"]:
            raise Problem("Only family members can vote.")
        self.db.run("INSERT OR REPLACE INTO votes VALUES(?,?,?)", r["id"], uid, vote)
        yes, _ = self.tally(r["id"])
        if r["status"] == "voting" and yes >= r["needed"]:
            self.db.run("UPDATE rallies SET status='confirmed' WHERE id=?", r["id"])
        await self.gw.edit(r["channel"], r["msg"], self.rally_message(self.rally(rid)))
        return "Vote saved."

    async def end_rally(self, actor, rid, source="discord"):
        self.require(actor, "rally")
        r = self.rally(rid)
        if r["status"] == "ended":
            raise Problem("This rally is already over.")
        self.db.run("UPDATE rallies SET status='ended', ended=? WHERE id=?", now(), r["id"])
        await self.gw.edit(r["channel"], r["msg"], self.rally_message(self.rally(rid)))
        self.log(actor, "rally ended", f"#{rid} {r['title']}", "", source)
        return f"Rally #{rid} ended."

    # ---------- leave ----------
    async def request_leave(self, uid, start, end, reason, source="discord"):
        self.must_member(uid)
        first, last = self.parse_time(start), self.parse_time(end)
        if re.fullmatch(r"[\d/-]+", end.strip()):
            last += 86399  # a date without a time covers the whole day
        if last < first or last < now():
            raise Problem("The end date must be after the start date and not in the past.")
        if not reason.strip():
            raise Problem("A reason is required.")
        lid = self.db.insert("loa", uid=uid, start=first, end=last, reason=reason.strip()[:500], at=now())
        self.log(uid, "leave requested", f"#{lid}", reason, source)
        return f"Leave request #{lid} sent."

    async def decide_leave(self, actor, lid, approve, source="discord"):
        self.require(actor, "loa_decide")
        r = self.db.one("SELECT * FROM loa WHERE id=? AND status='pending'", int(lid))
        if not r:
            raise Problem("No pending request with that number.")
        self.outranks(actor, r["uid"])
        status = "approved" if approve else "denied"
        self.db.run("UPDATE loa SET status=?, by=? WHERE id=?", status, actor, r["id"])
        self.log(actor, f"leave {status}", r["uid"], f"#{lid}", source)
        await self.gw.dm(r["uid"], self.render("loa_decision", status=status, start=f"<t:{r['start']}:d>",
                                               end=f"<t:{r['end']}:d>", by=f"<@{actor}>"))
        return f"Leave #{lid} {status}."

    # ---------- blacklist, notes, recruitment, awards, verification ----------
    async def blacklist_add(self, actor, uid, reason, evidence="", source="discord"):
        self.require(actor, "blacklist")
        self.outranks(actor, uid)
        if not reason.strip():
            raise Problem("A reason is required.")
        if self.blacklisted(uid):
            raise Problem("They are already blacklisted.")
        self.db.insert("blacklist", uid=uid, name=self.name(uid), reason=reason.strip()[:500],
                       evidence=evidence.strip()[:500], by=actor, at=now())
        self.log(actor, "blacklisted", uid, reason, source)
        return f"{self.name(uid)} is blacklisted."

    def blacklisted(self, uid):
        return self.db.one("SELECT * FROM blacklist WHERE uid=? AND removed_at IS NULL", uid)

    async def blacklist_remove(self, actor, uid, source="discord"):
        self.require(actor, "blacklist")
        cur = self.db.run("UPDATE blacklist SET removed_by=?, removed_at=? WHERE uid=? AND removed_at IS NULL",
                          actor, now(), uid)
        if not cur.rowcount:
            raise Problem("They are not blacklisted.")
        self.log(actor, "blacklist removed", uid, "", source)
        return "Removed from the blacklist."

    async def add_note(self, actor, uid, text, source="discord"):
        self.require(actor, "notes")
        if not text.strip():
            raise Problem("Write a note.")
        self.db.insert("notes", uid=uid, text=text.strip()[:1000], by=actor, at=now())
        self.log(actor, "note added", uid, "", source)  # note text stays out of the log
        return "Note saved."

    async def recruit(self, actor, uid, status="applied", notes="", source="discord"):
        self.require(actor, "recruit")
        if status not in RECRUIT_STATUS:
            raise Problem("Status is one of: " + ", ".join(RECRUIT_STATUS))
        if status in ("applied", "trial", "accepted") and self.blacklisted(uid):
            raise Problem("⛔ That user is blacklisted.")
        r = self.db.one("SELECT * FROM recruits WHERE uid=?", uid)
        if r:
            self.db.run("UPDATE recruits SET status=?, notes=?, updated=? WHERE uid=?",
                        status, notes.strip()[:500] or r["notes"], now(), uid)
        else:
            self.db.insert("recruits", uid=uid, name=self.name(uid), recruiter=actor, status=status,
                           notes=notes.strip()[:500], at=now(), updated=now())
        self.log(actor, f"recruit {status}", uid, notes, source)
        return f"{self.name(uid)}: {status}."

    async def give_award(self, actor, uid, name, reason="", source="discord"):
        self.require(actor, "award")
        self.must_member(uid)
        if not name.strip():
            raise Problem("Name the award.")
        self.db.insert("awards", uid=uid, name=name.strip()[:100], reason=reason.strip()[:300], by=actor, at=now())
        self.log(actor, "award given", uid, name, source)
        await self.announce("announce_channel", self.render(
            "award", content=f"<@{uid}>", user=f"<@{uid}>", name=name.strip()[:100], reason=reason.strip()[:300],
            by=f"<@{actor}>"))
        return "Award given."

    async def remove_award(self, actor, aid, source="discord"):
        self.require(actor, "award")
        a = self.db.one("SELECT * FROM awards WHERE id=?", int(aid))
        if not a:
            raise Problem("No award with that number.")
        self.db.run("DELETE FROM awards WHERE id=?", a["id"])
        self.log(actor, "award removed", a["uid"], a["name"], source)
        return "Award removed."

    async def verify(self, uid):
        m = self.must_member(uid)
        if self.blacklisted(uid):
            self.log(uid, "blacklisted user tried to verify", uid, "", "system")
            raise Problem("You can't be verified. Contact High Command.")
        role = self.setting("verified_role")
        if not role:
            raise Problem("Verification isn't set up yet.")
        if role in m["roles"]:
            return "You are already verified."
        if not await self.gw.add_role(uid, role, "Verified"):
            raise Problem("I couldn't give you the role. Tell a staff member.")
        self.log(uid, "verified", uid, "", "system")
        return "You are verified."

    async def joined(self, uid):
        self.must_member(uid)
        entry = self.blacklisted(uid)
        if entry:
            kicked = self.setting("blacklist_kick") and await self.gw.kick(uid, "Blacklisted")
            self.log(0, "blacklisted user joined", uid, "kicked" if kicked else entry["reason"], "system")
            await self.announce("log_channel", {"content": "", "buttons": [], "embed": self.embed(
                {"title": "⛔ Blacklisted user joined",
                 "description": f"<@{uid}>: {entry['reason']}" + ("\nKicked." if kicked else "")})})

    # ---------- activity ----------
    def count(self, uid, messages=0, voice=0):
        day = datetime.now(self.tz()).strftime("%Y-%m-%d")
        self.db.run("INSERT INTO activity VALUES(?,?,?,?) ON CONFLICT(uid, day) DO UPDATE SET "
                    "messages=messages+excluded.messages, voice=voice+excluded.voice", uid, day, messages, voice)

    def week_start(self):
        here = datetime.now(self.tz())
        return (here - timedelta(days=here.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)

    def quota(self, uid):
        """This week's progress: {name: (done, goal)}. A goal of 0 is not required."""
        start = self.week_start()
        a = self.db.one("SELECT SUM(messages) m, SUM(voice) v FROM activity WHERE uid=? AND day>=?",
                        uid, start.strftime("%Y-%m-%d"))
        deps = self.db.one("SELECT COUNT(*) n FROM recipients WHERE uid=? AND status='ack' AND acked_at>=?",
                           uid, int(start.timestamp()))["n"]
        return {"deployments": (deps, self.setting("quota_deployments")),
                "messages": (a["m"] or 0, self.setting("quota_messages")),
                "voice minutes": (a["v"] or 0, self.setting("quota_voice"))}

    def quota_met(self, uid):
        return all(done >= goal for done, goal in self.quota(uid).values())
