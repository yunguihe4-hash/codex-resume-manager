"""Virtual scheduler clock, real workers, child processes and synthetic rollouts."""

import datetime as dt
import json
import time
import unittest
import uuid
from unittest.mock import Mock, patch

from lab import E, S, add, record

RESET = S.local_epoch(dt.datetime(2031, 4, 8, 2))
REPEATED = {"message": "Try again at 2:00 AM."}


class QuotaTests(unittest.TestCase):
    def setUp(self):
        self.now = RESET - 1800
        clock = Mock(wraps=time)
        clock.CLOCK_BOOTTIME = time.CLOCK_BOOTTIME
        clock.time.side_effect = lambda: self.now
        self.enterContext(patch.object(E, "time", clock))

    def plan(self, name, loop=False, scope=None):
        sid = add(name, at=RESET - 3600, delay=3600, scope=scope)
        rows = S.select(S.history(), "ids", ids=sid)
        key = E.create(
            E.proposal(rows, kind="manual", manual=RESET - 1200, buffer=0, loop=loop)
        )
        return key, sid, scope or sid

    def run_at(self, plan, when, error=None, work=False):
        key, sid, scope = plan
        self.now = when
        if error is not None:
            error = dict(error, code="usage_limit_exceeded", limit_id=scope)
        (S.HOME / (sid + ".reply")).write_text(
            json.dumps(dict(at=when, error=error, work=work))
        )
        E.worker(key)
        p = E.load(key)
        t = p["targets"][sid]
        if t["pending"]:
            self.assertEqual(p["due"], t["next_at"])
        return t

    def test_early_and_shared(self):
        a = self.plan("one")
        b = self.plan("two", scope=a[2])
        t = self.run_at(a, RESET - 1200)
        self.assertEqual((t["starts"], t["next_at"]), (0, RESET))
        t = self.run_at(a, RESET, REPEATED)
        self.assertEqual(
            (t["count"], t["quota_denials"], t["next_at"]), (0, 1, RESET + 60)
        )
        self.assertEqual(t["last_reset"], RESET)
        self.assertEqual(E.barrier(a[2]), RESET + 60)
        b_wait = self.run_at(b, RESET + 10)
        self.assertEqual((b_wait["starts"], b_wait["next_at"]), (0, RESET + 60))
        self.assertIn("共享额度", b_wait["result"])
        for plan in (a, b):
            t = self.run_at(plan, RESET + 60)
            self.assertEqual((t["count"], t["successes"], t["pending"]), (1, 1, False))

    def test_three_rejections_single(self):
        a = self.plan("three")
        now = RESET
        for n, delay in enumerate((60, 120, 300), 1):
            t = self.run_at(a, now, REPEATED)
            now += delay
            self.assertEqual((t["next_at"], t["count"], t["starts"]), (now, 0, n))
        t = self.run_at(a, now)
        self.assertEqual((t["count"], t["starts"], t["successes"]), (1, 4, 1))
        self.assertFalse(t["pending"])
        self.assertEqual(self.run_at(a, now + 600)["starts"], 4)

    def test_new_window_loop(self):
        a = self.plan("loop", loop=True)
        later = RESET + 12600
        t = self.run_at(a, RESET, {"message": "Try again at 5:30 AM."}, work=True)
        self.assertEqual((t["count"], t["next_at"]), (1, later))
        self.assertEqual(self.run_at(a, later - 10)["starts"], 1)
        t = self.run_at(a, later, {})
        self.assertEqual((t["count"], t["next_at"]), (1, later + 60))
        t = self.run_at(a, later + 60)
        self.assertEqual((t["count"], t["starts"], t["pending"]), (2, 3, False))
        self.assertEqual(self.run_at(a, later + 120)["starts"], 3)

    def test_single_partial_work(self):
        t = self.run_at(self.plan("partial"), RESET, REPEATED, work=True)
        self.assertEqual((t["count"], t["successes"], t["pending"]), (1, 0, False))

    def test_manual_while_waiting(self):
        a = self.plan("manual")
        self.run_at(a, RESET, REPEATED)
        tid = str(uuid.uuid4())
        with open(S.catalog()[a[1]]["path"], "a") as f:
            for kind in ("task_started", "user_message", "task_complete"):
                f.write(
                    record(
                        "event_msg",
                        RESET + 30,
                        type=kind,
                        turn_id=tid,
                        message="manual",
                    )
                )
        t = self.run_at(a, RESET + 60)
        self.assertFalse(t["pending"])
        self.assertEqual(t["starts"], 1)
        self.assertIn("手动", t["result"])

    def test_cap(self):
        a = self.plan("cap")
        now = RESET
        for delay in (60, 120, 300, 600, 900, 900, 900, 900):
            t = self.run_at(a, now, REPEATED)
            now += delay
            self.assertEqual(t["next_at"], now)
        t = self.run_at(a, now, REPEATED)
        self.assertFalse(t["pending"])
        self.assertIn("上限", t["result"])
        self.assertEqual(E.barrier(a[2]), now + 900)
        self.assertEqual(t["count"], 0)

    def test_deadlines(self):
        p = dict(buffer=0, fallback=18000)
        for now, wait in ((RESET - 30, 30), (RESET + 5, 60), (RESET + 90, 60)):
            q = S.quota_info(REPEATED, now, {})
            self.assertEqual(q["reported_reset"], RESET)
            self.assertEqual(
                E.recovery(dict(q, limited_at=now), p, now, RESET)[0], now + wait
            )
        q = dict(limited_at=RESET)
        self.assertEqual(E.recovery(q, p, RESET)[0], RESET + 18000)
        q["weekly"] = True
        self.assertFalse(E.recovery(q, p, RESET, RESET)[0])
        q["reset"] = RESET + 30 * 86400
        self.assertEqual(
            E.quota_wait(q, dict(p, buffer=30), RESET, RESET, 8)[0], q["reset"] + 30
        )
        self.assertFalse(
            S.quota_info(
                {"message": "Weekly limit"},
                RESET,
                {"primary": dict(used_percent=100, resets_at=RESET + 900)},
            )["reset"]
        )


if __name__ == "__main__":
    unittest.main()
