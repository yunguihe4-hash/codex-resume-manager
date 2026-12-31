#!/usr/bin/python3
"""Synthetic local exec only. Cannot contact Codex."""

import datetime as dt
import json
import os
import sys
import uuid
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("codex-cli 0.180.0")
    sys.exit()
home = Path(os.environ["CODEX_HOME"])
assert home.name == "demo" and home.parent == Path.home()
assert (
    sys.argv[1:3] == ["exec", "resume"]
    and "-s" not in sys.argv
    and "-a" not in sys.argv
)
sid = sys.argv[-2]
path = home / "sessions" / ("rollout-" + sid + ".jsonl")
prompt = sys.stdin.read()
assert prompt.startswith("[codex-resume ")
tid = str(uuid.uuid4())
reply = home / (sid + ".reply")
fixture = json.loads(reply.read_text()) if reply.exists() else {}
stamp = (
    dt.datetime.fromtimestamp(fixture["at"], dt.timezone.utc)
    if fixture
    else dt.datetime.now(dt.timezone.utc)
)


def emit(kind, **args):
    with path.open("a") as out:
        print(
            json.dumps(
                dict(
                    type="event_msg",
                    timestamp=stamp.isoformat(),
                    payload=dict(type=kind, turn_id=tid, **args),
                )
            ),
            file=out,
        )


emit("task_started")
context = next(
    json.loads(line)
    for line in path.read_text().splitlines()
    if json.loads(line)["type"] == "turn_context"
)
context["payload"]["turn_id"] = tid
with path.open("a") as f:
    print(json.dumps(context), file=f)
emit("user_message", message=prompt)
flag = home / (sid + ".again")
error = fixture.get("error")
if fixture:
    emit("model_initialized")
    emit("item_completed", item=dict(type="UserMessage", text=prompt))
    emit("token_count", info=None)
    if fixture.get("work"):
        emit("item_completed", item=dict(type="CommandExecution"))
    elif not error:
        emit("agent_message", message="done")
if flag.exists():
    flag.unlink()
    error = dict(
        code="usage_limit_exceeded",
        limit_id=sid,
        resets_at=dt.datetime.now().timestamp() + 1,
    )
emit("task_complete", error=error)
with (home / "attempts").open("a") as f:
    print(sid, file=f)
