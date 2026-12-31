import json, sys, time, uuid
from pathlib import Path
import datetime as dt

base = Path(__file__).resolve().parent
assert (base / "mock-only").exists()
sid = sys.argv[-2]
prompt = sys.stdin.read()
assert (
    sys.argv[1:3] == ["exec", "resume"]
    and sys.argv[-1] == "-"
    and prompt.startswith("[codex-resume ")
)
config = json.loads((base / "fixtures.json").read_text())[sid]
assert Path.cwd() == Path(config["cwd"])
log = base / "calls.jsonl"


def note(stage):
    with log.open("a") as f:
        print(json.dumps(dict(time=time.time(), stage=stage, sid=sid)), file=f)


note("start")
counter = base / (sid + ".count")
n = 1 + int(counter.read_text() if counter.exists() else 0)
counter.write_text(str(n))
tid = str(uuid.uuid4())


def add(kind, **params):
    with open(config["rollout_path"], "a") as f:
        print(
            json.dumps(
                dict(
                    type="event_msg",
                    timestamp=dt.datetime.now(dt.timezone.utc).isoformat(),
                    payload=dict(type=kind, turn_id=tid, **params),
                )
            ),
            file=f,
        )


import signal


def stop(signum, frame):
    add("turn_aborted", reason="interrupted")
    note("stopped")
    sys.exit(2)


signal.signal(signal.SIGTERM, stop)
add("task_started")
add("item_completed", item={"type": "UserMessage", "content": [{"text": prompt}]})
if config.get("child"):
    import subprocess

    child = subprocess.Popen(["/usr/bin/sleep", "1"])
    (base / (sid + ".child")).write_text(str(child.pid))
time.sleep(config["sleep"])
if config.get("child"):
    child.wait()
if config.get("work"):
    add("item_completed", item={"type": "CommandExecution"})
steps = config.get("steps") or []
step = steps[n - 1] if n <= len(steps) else "done"
error = None
if step == "abort":
    add("turn_aborted", reason="interrupted")
elif step in ("network", "authorization", "decision"):
    error = {
        "code": "other",
        "message": {
            "network": "network",
            "authorization": "401",
            "decision": "requires_action",
        }[step],
    }
    add("task_complete", error=error)
else:
    if step != "done":
        error = {
            "codex_error_info": "usage_limit_exceeded",
            "limit_id": config["scope"],
        }
        if isinstance(step, int):
            error["resets_at"] = time.time() + step
        if step == "week":
            error["message"] = "weekly limit"
            add(
                "token_count",
                rate_limits={
                    "limit_id": "codex",
                    "secondary": {
                        "window_minutes": 10080,
                        "used_percent": 100,
                        "resets_at": time.time() + 604780,
                    },
                },
            )
    add("task_complete", error=error)
note("exit")
sys.exit(1 if error else 0)
