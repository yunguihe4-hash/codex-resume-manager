import datetime as dt
import json
import math
import os
import shutil
import subprocess as sp
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from lab import ROOT, E, S, add, home


def rows(*ids):
    return S.select(S.history(), "ids", ids=",".join(ids))


def due(key):
    plan = E.load(key)
    time.sleep(max(0, plan["due"] - time.time() + 0.03))
    E.worker(key)
    return E.load(key)


class Tests(unittest.TestCase):
    def test_parsing(self):
        for state in ("running", "aborted", "error", "completed", "quota", "unknown"):
            sid = add(state, state)
            self.assertEqual(rows(sid)[0]["state"], state)
        self.assertNotIn(add("child", "sub"), S.catalog())
        self.assertFalse(
            S.quota({"code": "network", "message": "usage limit exceeded"})
        )
        self.assertTrue(S.quota("You've hit your usage limit."))
        sid = add("future format")
        with open(S.catalog()[sid]["path"], "a") as file:
            print(json.dumps({"type": "new_format", "payload": {}}), file=file)
        self.assertEqual(rows(sid)[0]["state"], "unknown")

    def test_clock(self):
        now = S.local_epoch(dt.datetime(2030, 12, 31, 23, 50))
        for phrase, expected in [
            ("12:05 AM", "2031-01-01 00:05"),
            ("12:10 PM", "2031-01-01 12:10"),
            ("Jan 2nd, 2031 at 01:15 PM", "2031-01-02 13:15"),
            ("2027-01-01 00:00", None),
            ("11:58 PM", "2030-12-31 23:58"),
        ]:
            actual = S.message_reset("Try again at " + phrase, now)
            self.assertEqual(S.fmt(actual)[:-3] if actual else None, expected)
        with patch.object(S, "TZ", ZoneInfo("America/New_York")):
            with self.assertRaises(ValueError):
                S.local_epoch(dt.datetime(2026, 3, 8, 2, 30))
            self.assertEqual(
                dt.datetime.fromtimestamp(
                    S.local_epoch(dt.datetime(2026, 11, 1, 1, 30)), S.TZ
                ).fold,
                1,
            )

    def test_selection(self):
        a, b, c = rows(
            add("a", project="alpha"),
            add("b", project="alpha"),
            add("c", project="beta"),
        )
        self.assertEqual(S.select([c, b, a], "projects", 1), [a, b])
        self.assertEqual(S.select([c, b, a], "sessions", 2), [a, b])
        self.assertEqual(S.select([a, b], "ids", ids=b["id"] + "," + b["id"]), [b])
        self.assertTrue(E.overlap(["/demo"], ["/demo/output"]))
        self.assertFalse(E.overlap(["/demo"], ["/demo-two"]))

    def test_reset(self):
        a, b = rows(add("reset", delay=900), add("fallback"))
        now = int(time.time())
        p = E.proposal([a, b], kind="auto", now=now, buffer=60, fallback=700)
        self.assertEqual(p["targets"][a["id"]]["first_due"], a["reset"] + 60)
        self.assertEqual(p["due"], now + 700)
        self.assertEqual(E.recovery(dict(limited_at=now), p, now)[0], now + 700)
        self.assertFalse(E.recovery(dict(limited_at=now, weekly=True), p, now)[0])
        self.assertFalse(S.quota_info({"resets_at": now - 1}, now, {})["reset"])
        self.assertEqual(
            S.quota_info(
                {},
                now,
                {
                    "secondary": dict(
                        window_minutes=10080, used_percent=100, resets_at=now + 600000
                    )
                },
            )["reset"],
            now + 600000,
        )
        with self.assertRaises(ValueError):
            E.proposal([a], kind="manual", manual=now - 1)

    def test_cancel(self):
        targets = rows(add("cancel"))
        key = E.create(E.proposal(targets))
        with self.assertRaises(ValueError):
            E.create(E.proposal(targets))
        E.worker(key)
        self.assertEqual(E.load(key)["round"], 0)
        E.cancel(key)
        self.assertEqual(E.load(key)["status"], "已取消")
        self.assertFalse((E.UNITS / (E.PREFIX + key + ".timer")).exists())

    def test_single_and_skip(self):
        sid = add("single")
        (S.HOME / (sid + ".again")).touch()
        done = add("complete", "completed")
        key = E.create(E.proposal(rows(sid, done), wait=1, parallel=2, buffer=0))
        first = due(key)["targets"][sid]
        self.assertTrue(first["pending"])
        self.assertEqual((first["count"], first["starts"]), (0, 1))
        p = due(key)
        self.assertEqual(p["status"], "续跑成功")
        self.assertEqual(p["targets"][sid]["count"], 1)
        self.assertEqual(p["targets"][done]["count"], 0)
        E.worker(key)
        self.assertEqual((S.HOME / "attempts").read_text().splitlines().count(sid), 2)

    def test_loop(self):
        sid = add("loop")
        (S.HOME / (sid + ".again")).touch()
        key = E.create(E.proposal(rows(sid), loop=True, wait=1, buffer=1))
        t = due(key)["targets"][sid]
        self.assertEqual(t["next_at"], math.ceil(t["reset"] + 1))
        p = due(key)
        self.assertEqual(p["targets"][sid]["count"], 1)
        self.assertEqual(p["targets"][sid]["starts"], 2)
        self.assertEqual(p["status"], "续跑成功")

    def test_permissions(self):
        row = rows(add("permissions"))[0]
        snap = S.snapshot(row)
        snap["ctx"]["approval_policy"] = "never"
        with self.assertRaises(ValueError):
            S.transport(row, snap)
        with patch.dict(os.environ, CODEX_BIN="/bin/true"):
            r = sp.run(
                [
                    "/usr/bin/python3",
                    "-B",
                    ROOT / "src/cli.py",
                    "schedule",
                    "--sessions",
                    "1",
                ],
                capture_output=True,
            )
            self.assertIn(b"Unsupported Codex CLI", r.stderr)

    def test_daemon_guards(self):
        row = rows(add("daemon"))[0]
        snap = S.snapshot(row)
        thread = dict(
            id=row["id"],
            cwd=row["cwd"],
            path=row["path"],
            status={"type": "active"},
            modelProvider="openai",
            model=row["model"],
            reasoningEffort="high",
        )
        with (
            patch.object(S, "check_writer", side_effect=BlockingIOError()),
            patch.object(S, "binding", return_value=[1]),
            patch.object(
                S,
                "request",
                side_effect=lambda method, **kw: (
                    {"thread": thread}
                    if method == "thread/read"
                    else {"data": [dict(id=snap["turn"], status="failed")]}
                ),
            ),
        ):
            with self.assertRaises(ValueError):
                S.transport(row, snap)
            thread["status"]["type"] = "idle"
            cmd = E.command(row, snap, S.transport(row, snap))
            self.assertIn("--remote", cmd)
            self.assertNotIn("-s", cmd)
            thread["model"] = "unexpected"
            with self.assertRaises(ValueError):
                S.transport(row, snap)

    def test_server_identity_and_last_turn(self):
        row = rows(add("mismatch"))[0]
        snap = S.snapshot(row)
        d = dict(
            id=row["id"],
            cwd=row["cwd"],
            path=row["path"],
            status={"type": "idle"},
            modelProvider="openai",
            model=row["model"],
            reasoningEffort="high",
        )
        for invalid in (
            {"cwd": "/changed"},
            {"id": "other"},
            {"modelProvider": "other"},
            {"status": {"type": "notLoaded"}},
            {},
        ):
            with (
                patch.object(S, "check_writer", side_effect=BlockingIOError()),
                patch.object(S, "binding", return_value=[1]),
                patch.object(
                    S,
                    "request",
                    side_effect=[
                        {"thread": dict(d, **invalid)},
                        {"data": [dict(id="different", status="failed")]},
                    ],
                ),
            ):
                with self.assertRaises(ValueError):
                    S.transport(row, snap)
        with (
            patch.object(S, "check_writer", side_effect=BlockingIOError()),
            patch.object(S, "binding", side_effect=[[1], [2]]),
            patch.object(
                S,
                "request",
                side_effect=[
                    {"thread": d},
                    {"data": [dict(id=snap["turn"], status="failed")]},
                ],
            ),
        ):
            with self.assertRaises(ValueError):
                S.transport(row, snap)
        with (
            patch.object(S, "check_writer", side_effect=BlockingIOError()),
            patch.object(S, "binding", return_value=None),
            patch.object(S, "request") as rpc,
        ):
            with self.assertRaises(BlockingIOError):
                S.transport(row, snap)
            rpc.assert_not_called()

    def test_legacy_schedule(self):
        sid = add("legacy")
        p = E.proposal(rows(sid), wait=1)
        for field in (
            "checks",
            "retries",
            "attempts",
            "starts",
            "successes",
            "baseline_turn",
            "expected_turn",
        ):
            p["targets"][sid].pop(field, None)
        E.save(p)
        self.assertEqual(due(p["id"])["targets"][sid]["successes"], 1)

    def test_duplicate_turn(self):
        sid = add("claimed")
        row = rows(sid)[0]
        tid = S.snapshot(row)["turn"]
        (E.LOCKS / ("attempt-" + sid + "-" + tid)).touch()
        key = E.create(E.proposal([row], wait=1))
        result = due(key)["targets"][sid]
        self.assertFalse(result["count"])
        self.assertIn("已尝试", result["result"])

    def test_parallel(self):
        ids = [add("parallel A"), add("parallel B")]
        key = E.create(E.proposal(rows(*ids), wait=1, parallel=2))
        tasks = due(key)["targets"]
        self.assertTrue(
            all(
                t["count"] == 1 and t["result"] == "本轮正常结束"
                for t in tasks.values()
            )
        )

    def test_install(self):
        copy = home / "checkout"
        copy.mkdir()
        for name in (
            "install.sh",
            "update.sh",
            "uninstall.sh",
            "README.zh-CN.md",
            "LICENSE",
        ):
            shutil.copy(ROOT / name, copy)
        for name in ("src", "tools", "assets"):
            shutil.copytree(ROOT / name, copy / name)

        def run(script):
            sp.run(["bash", script + ".sh"], cwd=copy, check=True)

        (home / ".config").mkdir(exist_ok=True)
        cfg = home / ".config/codex-resume-manager/config.json"
        cfg.parent.mkdir()
        cfg.write_text('{"wait_hours":2}')
        desk = home / ".config/user-dirs.dirs"
        desk.write_text('XDG_DESKTOP_DIR="$HOME/桌面"\n')
        (home / "桌面").mkdir()
        run("install")
        run("install")
        app = home / ".local/bin/codex-resume"
        self.assertEqual(len(list((home / "桌面").glob("*.desktop"))), 1)
        sid = add("install")
        key = sp.check_output([app, "schedule", "--ids", sid], text=True).strip()
        service = E.UNITS / (E.PREFIX + key + ".service")
        if shutil.which("systemd-analyze"):
            sp.run(
                ["systemd-analyze", "verify", service, service.with_suffix(".timer")],
                check=True,
            )
        self.assertEqual(E.load(key)["wait"], 7200)
        self.assertNotEqual(sp.run(["bash", "uninstall.sh"], cwd=copy).returncode, 0)
        run("update")
        self.assertTrue(service.exists())
        sp.run([app, "cancel", key], check=True)
        sp.run([app, "preview", "--sessions", "1", "--auto"], check=True)
        with sp.Popen([app, "gui"]) as proc:
            try:
                time.sleep(1)
                self.assertIsNone(proc.poll())
            finally:
                proc.terminate()
        run("uninstall")
        self.assertFalse(app.is_symlink())
        self.assertTrue(cfg.exists() and sid in S.catalog())
        self.assertFalse(list((home / "桌面").glob("*.desktop")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
