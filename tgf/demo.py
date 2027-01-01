"""A pretend Discord server with made-up members, for previewing the dashboard and for tests."""
import itertools

from db import now

ROLES = ["Greco Family", "Associate", "Soldier", "Capo", "Underboss", "Low Command", "High Command", "Verified"]
NAMES = ["Vito Greco", "Marco Bellini", "Luca Ferraro", "Nico Russo", "Sofia Conti", "Dante Marino", "Enzo Rizzo",
         "Gia Lombardi"]


class FakeGateway:
    def __init__(self):
        self.role_list = [{"id": 10 + n, "name": r, "position": n + 1, "assignable": True}
                          for n, r in enumerate(ROLES)]
        held = [[10, 14], [10, 14, 16], [10, 13, 15], [10, 12], [10, 12], [10, 11], [10, 11], [10]]
        self.people = {100 + n: {"id": 100 + n, "name": name, "avatar": "", "bot": False, "roles": list(held[n]),
                                 "joined": now()} for n, name in enumerate(NAMES)}
        self.ids = itertools.count(1000)
        self.sent = []  # (kind, target, message)
        self.closed = set()  # users with DMs closed

    def members(self):
        return list(self.people.values())

    def member(self, uid):
        return self.people.get(uid)

    def is_owner(self, uid):
        return uid == 100

    def roles(self):
        return self.role_list

    def channels(self):
        return [{"id": 500, "name": "announcements"}, {"id": 501, "name": "promotions"},
                {"id": 502, "name": "operations"}]

    async def dm(self, uid, message, react=None):
        if uid in self.closed:
            return None
        self.sent.append(("dm", uid, message))
        return next(self.ids)

    async def post(self, channel, message):
        self.sent.append(("post", channel, message))
        return next(self.ids)

    async def edit(self, channel, msg, message):
        self.sent.append(("edit", msg, message))

    async def add_role(self, uid, role, reason):
        if role not in self.people[uid]["roles"]:
            self.people[uid]["roles"].append(role)
        return True

    async def remove_role(self, uid, role, reason):
        if role in self.people[uid]["roles"]:
            self.people[uid]["roles"].remove(role)
        return True

    async def kick(self, uid, reason):
        return bool(self.people.pop(uid, None))


def configure(core):
    for key, value in (("family_role", 10), ("ranks", "11 12 13 14"), ("low_roles", "15"), ("high_roles", "16"),
                       ("verified_role", 17), ("announce_channel", 500), ("promotion_channel", 501),
                       ("operation_channel", 502)):
        core.set_setting(100, key, value, "system")


async def seed(core):
    configure(core)
    dep = await core.create_deployment(101, "Docks takeover", "Meet at the warehouse. Suits only.", "in 5h",
                                       source="system")
    await core.drain()
    for uid in (100, 103, 104):
        await core.acknowledge(uid, dep)
    await core.excuse(105, dep, "Exam tomorrow morning")
    await core.end_deployment(101, dep, "system")
    await core.create_deployment(102, "Friday patrol", "Convoy through the city.", "in 2d", source="system")
    await core.create_operation(101, "Operation Vendetta", "Territory control, east side.", "in 1d", "system")
    await core.start_rally(102, "Family meeting", "All hands at the mansion.", 5, "system")
    await core.change_rank(100, 103, True, "Great work at the docks", source="system")
    await core.add_record(101, 106, "warning", "Late to briefing", "system")
    await core.request_leave(107, "in 1d", "in 6d", "Holiday", "system")
    await core.recruit(102, 900, "trial", "Referred by Nico", "system")
    await core.give_award(100, 102, "Loyalty", "Six months in the family", "system")
    await core.drain()
    core.gw.sent.clear()
