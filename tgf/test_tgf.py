"""python -m unittest (from the tgf folder)"""
import re
import unittest

from aiohttp.test_utils import TestClient, TestServer

import demo
from core import Core, Problem
from db import DB, now
from web import NAV, Site

OWNER, HIGH, LOW, MEMBER, OTHER = 100, 101, 102, 103, 104


def make():
    core = Core(DB(":memory:"), demo.FakeGateway(), dm_delay=0)
    demo.configure(core)
    return core


class Deployments(unittest.IsolatedAsyncioTestCase):
    async def test_no_infraction_until_the_host_confirms(self):
        core = make()
        core.gw.closed.add(107)
        dep = await core.create_deployment(LOW, "Raid", "Go", "in 3h")
        await core.drain()
        self.assertEqual(core.deployment_counts(dep)["invited"], 7)  # everyone but the host
        await core.acknowledge(MEMBER, dep)
        await core.excuse(OTHER, dep, "Work")
        core.db.run("UPDATE deployments SET deadline=? WHERE id=?", now() - 1, dep)
        await core.tick()
        with self.assertRaises(Problem):
            await core.acknowledge(105, dep)
        with self.assertRaises(Problem):
            await core.review(LOW, dep, 105, "infracted", "early")
        core.gw.sent.clear()
        left = await core.end_deployment(LOW, dep)
        self.assertEqual(left, 6)
        self.assertEqual(core.active_records(), [])
        self.assertEqual([s[1] for s in core.gw.sent if s[0] == "dm"], [LOW])
        with self.assertRaises(Problem):
            await core.review(MEMBER, dep, 105, "infracted", "not allowed")
        with self.assertRaises(Problem):
            await core.review(LOW, dep, 105, "infracted", "  ")
        await core.review(LOW, dep, 105, "infracted", "No answer")
        await core.review(LOW, dep, OTHER, "exempt", "Work")
        await core.review(LOW, dep, 106, "dismissed", "")
        with self.assertRaises(Problem):
            await core.review(LOW, dep, 105, "infracted", "twice")
        self.assertEqual([(r["uid"], r["reason"]) for r in core.active_records()], [(105, "No answer")])
        self.assertTrue(any(s[0] == "dm" and s[1] == 105 for s in core.gw.sent))

    async def test_leave_reminders_and_cancel(self):
        core = make()
        await core.request_leave(MEMBER, "in 1m", "in 9d", "Away")
        await core.decide_leave(OWNER, 1, True)
        dep = await core.create_deployment(LOW, "Raid", "Go", "in 1h")
        await core.drain()
        core.gw.sent.clear()
        await core.tick()
        first = len(core.gw.sent)
        await core.tick()
        self.assertEqual(len(core.gw.sent), first)  # each reminder once
        self.assertEqual(first, 6)  # not the host, not the member on leave
        await core.cancel_deployment(LOW, dep)
        with self.assertRaises(Problem):
            await core.end_deployment(LOW, dep)


class Rules(unittest.IsolatedAsyncioTestCase):
    async def test_levels_and_ranks(self):
        core = make()
        for action in (core.add_record(MEMBER, OTHER, "warning", "x"),
                       core.add_record(LOW, OTHER, "infraction", "x"),
                       core.add_record(HIGH, OWNER, "strike", "x"),
                       core.change_rank(HIGH, HIGH, True)):
            with self.assertRaises(Problem):
                await action
        await core.change_rank(HIGH, MEMBER, True)
        self.assertEqual(core.rank_of(MEMBER)["name"], "Capo")
        await core.change_rank(HIGH, MEMBER, False)
        self.assertEqual(core.rank_of(MEMBER)["name"], "Soldier")
        with self.assertRaises(Problem):
            core.set_permission(HIGH, "warn", 0, "web")
        core.set_permission(OWNER, "infraction", 1, "web")
        await core.add_record(LOW, OTHER, "infraction", "now allowed")
        await core.blacklist_add(HIGH, 999, "Spy")
        with self.assertRaises(Problem):
            await core.recruit(LOW, 999, "trial")


class Web(unittest.IsolatedAsyncioTestCase):
    async def test_every_page_and_security(self):
        core = make()
        await demo.seed(core)
        client = TestClient(TestServer(Site(core, demo=True).app()))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        self.assertEqual((await client.get("/settings", allow_redirects=False)).status, 302)
        await client.post("/login", data={"uid": OWNER})
        for path in [p for p, _, _ in NAV] + ["/members/103", "/deployments/1", "/members?q=vito"]:
            response = await client.get(path)
            self.assertEqual(response.status, 200, path)
        html = await (await client.get("/deployments/1")).text()
        csrf = re.search(r'name="csrf" value="([^"]+)"', html)[1]
        self.assertEqual((await client.post("/do/record", data={"uid": 103})).status, 403)
        page = await (await client.post("/do/review", data={
            "csrf": csrf, "id": 1, "uid": 106, "decision": "infracted", "reason": "<b>no answer</b>"},
            headers={"Referer": str(client.make_url("/deployments/1"))})).text()
        self.assertIn("infracted.", page)
        self.assertNotIn("<b>no answer</b>", page)
        saved = await (await client.post("/do/settings", data={
            "csrf": csrf, "group": "Quotas", "quota_deployments": "3", "quota_messages": "0",
            "quota_voice": "0"})).text()
        self.assertIn("Settings saved", saved)
        self.assertEqual(core.setting("quota_deployments"), 3)
        await client.post("/login", data={"uid": LOW})
        self.assertEqual((await client.get("/settings")).status, 403)


class Commands(unittest.IsolatedAsyncioTestCase):
    async def test_commands_register(self):
        from bot import Bot, register
        bot = Bot(make(), 1, "")
        register(bot)
        names = {c.name for c in bot.tree.get_commands()}
        wanted = ("message embed announcement dm broadcast operations operation-board operation-start operation-end "
                  "operation-cancel rally-start rally-vote rally-end promote demote infraction infractions "
                  "remove-infraction warn strike rank deployment").split()
        self.assertEqual(set(wanted) - names, set())
        self.assertLessEqual(len(names), 100)
        for command in bot.tree.get_commands():
            command.to_dict(bot.tree)


if __name__ == "__main__":
    unittest.main()
