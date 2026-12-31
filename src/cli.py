"""User-facing command line. Preview and schedule share the GUI plan builder."""

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import engine as E
import sessions as S
from runtime import CFG, check_cli


def main():
    parser = argparse.ArgumentParser(
        prog="codex-resume",
        description="Schedule local Codex sessions. No command opens the GUI.",
    )
    parser.add_argument("--version", action="version", version="%(prog)s 2.0.0")
    subs = parser.add_subparsers(dest="action")
    for name in ("gui", "sessions", "plans"):
        subs.add_parser(name)
    for name in ("log", "cancel"):
        sub = subs.add_parser(name)
        sub.add_argument("batch")
        if name == "cancel":
            sub.add_argument(
                "--stop", action="store_true", help="Also stop the running client"
            )
    for name in ("preview", "schedule"):
        sub = subs.add_parser(name)
        selection = sub.add_mutually_exclusive_group(required=True)
        selection.add_argument("--sessions", type=int, help="Most recent N sessions")
        selection.add_argument(
            "--projects", type=int, help="All sessions in the N most recent directories"
        )
        selection.add_argument("--ids", help="Comma-separated main session UUIDs")
        timing = sub.add_mutually_exclusive_group()
        timing.add_argument("--auto", action="store_true", help="Follow reset times")
        timing.add_argument("--at", help="Local YYYY-MM-DD HH:MM")
        timing.add_argument("--wait", type=float, help="Hours from confirmation")
        sub.add_argument(
            "--loop", action="store_true", help="Retry only on a new quota interruption"
        )
        sub.add_argument(
            "--buffer",
            type=int,
            default=CFG["buffer_minutes"],
            help="Minutes after reset",
        )
        sub.add_argument(
            "--fallback",
            type=float,
            default=CFG["fallback_hours"],
            help="Hours without a reset timestamp",
        )
        sub.add_argument("--parallel", type=int, default=1)
        sub.add_argument(
            "--output",
            action="append",
            type=Path,
            default=[],
            help="Shared path, forces serial execution",
        )
    a = parser.parse_args()
    if a.action in (None, "gui"):
        import gui

        return gui.main()
    if a.action == "sessions":
        for row in S.history():
            print(
                row["id"],
                row["state"],
                S.fmt(row["reset"]),
                row["name"],
                row["cwd"],
                row.get("reason", ""),
            )
    elif a.action == "plans":
        for plan in E.plans():
            print(json.dumps(plan, ensure_ascii=False))
    elif a.action == "cancel":
        E.cancel(a.batch, a.stop)
    elif a.action == "log":
        plan = E.load(a.batch)
        print((E.LOG / (plan["id"] + ".jsonl")).read_text(), end="")
    else:
        key = next(
            k for k in ("sessions", "projects", "ids") if getattr(a, k) is not None
        )
        targets = S.select(S.history(), key, getattr(a, key), a.ids)
        wait = CFG["wait_hours"] if a.wait is None else a.wait
        if not (
            0.001 <= wait <= 8760
            and 0.001 <= a.fallback <= 8760
            and 0 <= a.buffer <= 10080
        ):
            parser.error("Hours must be 0.001–8760 and buffer must be 0–10080 minutes")
        manual = (
            S.local_epoch(dt.datetime.strptime(a.at, "%Y-%m-%d %H:%M"))
            if a.at is not None
            else 0
        )
        plan = E.proposal(
            targets,
            kind="manual" if a.at is not None else "auto" if a.auto else "wait",
            manual=manual,
            wait=E.hours(wait),
            buffer=60 * a.buffer,
            fallback=E.hours(a.fallback),
            loop=a.loop,
            parallel=a.parallel,
            outputs=[str(p.expanduser().resolve()) for p in a.output],
        )
        print(E.preflight_text(list(plan["targets"].items())), file=sys.stderr)
        if a.action == "schedule":
            check_cli()
            print(E.create(plan))
        else:
            for sid, t in plan["targets"].items():
                print(
                    sid,
                    S.fmt(t["first_due"]),
                    t["basis"],
                    t["name"],
                    t["policy"],
                    "early check" if t["warning"] else "",
                )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(f"codex-resume: {exc}")
