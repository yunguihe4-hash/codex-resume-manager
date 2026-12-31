"""Build a private empty HOME before importing any application modules."""

import datetime as dt
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
temp = tempfile.TemporaryDirectory(prefix="resume lab ")
home = Path(temp.name)
bin_dir = home / "bin"
bin_dir.mkdir()
display = {
    key: os.environ[key] for key in ("DISPLAY", "XAUTHORITY") if key in os.environ
}
os.environ.clear()
os.environ.update(
    display,
    HOME=str(home),
    PATH=f"{bin_dir}:/usr/bin:/bin",
    CODEX_HOME=str(home / "demo"),
    TZ="UTC",
    LANG="C.UTF-8",
    GSETTINGS_BACKEND="memory",
    NO_AT_BRIDGE="1",
    DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent",
)
time.tzset()
sys.path.insert(0, str(ROOT / "src"))
shutil.copy(ROOT / "tests/mock_codex.py", bin_dir / "codex")
(bin_dir / "codex").chmod(0o700)
(bin_dir / "systemctl").write_text(
    '#!/bin/sh\n[ "$1" = --user ] || exit 1\necho active\n'
)
(bin_dir / "systemctl").chmod(0o700)
import engine as E
import sessions as S

assert (
    S.HOME == home / "demo"
    and E.CODEX == bin_dir / "codex"
    and E.UNITS.is_relative_to(home)
)
(S.HOME / "sessions").mkdir(parents=True)
db = sqlite3.connect(S.HOME / "state_5.sqlite")
db.execute(
    """create table threads(id,name,title,cwd,rollout_path,source,model,reasoning_effort,
 approval_mode,sandbox_policy,updated_at_ms,updated_at,archived,thread_source,agent_path,attached_thread_parent_id)"""
)


def record(kind, at, **payload):
    return (
        json.dumps(
            dict(
                type=kind,
                timestamp=dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat(),
                payload=payload,
            )
        )
        + "\n"
    )


def add(name, state="quota", project=None, delay=0, demo=False, at=None, scope=None):
    i = db.execute("select count(*) from threads").fetchone()[0] + 1
    sid = str(uuid.UUID(int=i))
    path = S.HOME / "sessions" / ("rollout-" + sid + ".jsonl")
    work = (home / "demo-projects" if demo else home) / (
        project or name.lower().replace(" ", "-")
    )
    if work.is_relative_to(home):
        work.mkdir(exist_ok=True, parents=True)
    stamp = at if at is not None else int(time.time()) - i * 600
    policy = dict(type="read-only")
    db.execute(
        "insert into threads values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            sid,
            name,
            name,
            str(work),
            str(path),
            "exec",
            "demo-model",
            "high",
            "on-request",
            json.dumps(policy),
            stamp * 1000,
            stamp,
            0,
            "user",
            None,
            None,
        ),
    )
    db.commit()
    tid = str(uuid.uuid4())
    cfg = dict(
        model="demo-model",
        permission_profile=policy,
        approval_policy="on-request",
        approvals_reviewer="user",
        cwd=str(work),
    )
    text = record(
        "session_meta", stamp, id=sid, source="exec" if state != "sub" else "agent"
    )
    text += record(
        "event_msg",
        stamp,
        type="thread_settings_applied",
        thread_id=sid,
        thread_settings=dict(
            **cfg,
            reasoning_effort="high",
            model_provider_id="openai",
            runtime_workspace_roots=[str(work)],
        ),
    )
    text += record("event_msg", stamp, type="task_started", turn_id=tid)
    text += record(
        "turn_context", stamp, turn_id=tid, **cfg, sandbox_policy=policy, effort="high"
    )
    if state == "aborted":
        text += record("event_msg", stamp, type="turn_aborted", turn_id=tid)
    if state in ("completed", "quota", "error"):
        err = (
            dict(code="usage_limit_exceeded", limit_id=scope or sid)
            if state == "quota"
            else (dict(code="rate_limit_exceeded") if state == "error" else None)
        )
        if delay:
            err["resets_at"] = (at if at is not None else int(time.time())) + delay
        text += record("event_msg", stamp, type="task_complete", turn_id=tid, error=err)
    if state == "unknown":
        text += "{"
    path.write_text(text)
    return sid
