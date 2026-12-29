"""Local plan store, systemd timers and guarded resume workers."""

import concurrent.futures as futures
import contextlib
import fcntl
import json
import math
import os
import subprocess as sp
import sys
import time
import uuid
from pathlib import Path

import sessions as S
from runtime import BASE, CODEX, DATA, check_cli
from sessions import fmt

os.umask(0o077)
PLANS = DATA / "plans"
LOG = DATA / "logs"
LOCKS = DATA / "locks"
UNITS = (
    Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"
)
PREFIX = "codex-rm-job-"
BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
ACTIVE = ("等待中", "运行中", "正在停止", "取消后续")
for path in (PLANS, LOG, LOCKS):
    path.mkdir(mode=0o700, exist_ok=True, parents=True)


def elapsed():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def hours(value):
    from decimal import Decimal

    seconds = math.ceil(Decimal(str(value)) * 3600)
    if seconds < 1:
        raise ValueError("等待时间须为正数")
    return seconds


@contextlib.contextmanager
def locked(name, block=True, shared=False):
    with (LOCKS / name).open("a") as f:
        fcntl.flock(
            f,
            (fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
            | (0 if block else fcntl.LOCK_NB),
        )
        yield


def save(p):
    dest = PLANS / (p["id"] + ".json")
    temp = dest.with_suffix(".tmp")
    with temp.open("w") as f:
        json.dump(p, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(dest)


def load(key):
    if not (len(key) == 16 and all(c in "0123456789abcdef" for c in key)):
        raise ValueError("无效批次号")
    return json.loads((PLANS / (key + ".json")).read_text())


def plans():
    return sorted(
        (load(f.stem) for f in PLANS.glob("*.json")), key=lambda p: -p["created"]
    )


def event(p, kind, **fields):
    row = dict(
        ts=time.time(),
        time=fmt(time.time()),
        batch=p["id"],
        round=p["round"],
        event=kind,
        **fields,
    )
    with locked("logs"):
        with (LOG / (p["id"] + ".jsonl")).open("a") as f:
            print(json.dumps(row, ensure_ascii=False), file=f, flush=True)


def ctl(*args):
    r = sp.run(
        ["systemctl", "--user", *args], capture_output=True, text=True, timeout=25
    )
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout or "systemd 用户服务不可用")[:350])
    return r.stdout.strip()


def unit_arg(value):
    # systemd specifiers and ExecStart variable expansion are independent.
    value = str(value)
    if any(ord(c) < 32 for c in value):
        raise ValueError("Invalid path")
    return json.dumps(value.replace("%", "%%"), ensure_ascii=False)


def arm(p):
    name = PREFIX + p["id"]
    UNITS.mkdir(parents=True, exist_ok=True)
    svc = UNITS / (name + ".service")
    timer = UNITS / (name + ".timer")
    if not svc.exists():
        svc.write_text(f"""[Unit]
Description=Codex resume batch {p["id"]}
[Service]
Type=oneshot
Environment={unit_arg("PATH=" + str(CODEX.parent) + ":%s/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" % Path.home())}
Environment={unit_arg("CODEX_BIN=" + str(CODEX))}
Environment={unit_arg("CODEX_HOME=" + str(S.HOME))}
Environment={unit_arg("XDG_CONFIG_HOME=" + str(UNITS.parent.parent))}
UnsetEnvironment=CODEX_THREAD_ID PYTHONHOME PYTHONPATH
ExecStart=:{unit_arg(sys.executable)} -s -B {unit_arg(BASE / "engine.py")} {p["id"]}
TimeoutStartSec=infinity
UMask=0077
StandardOutput=journal
StandardError=inherit
""")
    # Keep the logical deadline immutable. If it passed while installing a
    # unit, catch up once and retain the original time for the audit log.
    wake = p["due"] if p["due"] > time.time() else math.ceil(time.time() + 1)
    wall = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(wake))
    timer.write_text(f"""[Unit]
Description=Deadline for {name}
[Timer]
OnCalendar={wall}
Persistent=yes
AccuracySec=100ms
RandomizedDelaySec=0
Unit={name}.service
[Install]
WantedBy=timers.target
""")
    ctl("daemon-reload")
    ctl("enable", name + ".timer")
    ctl("restart", name + ".timer")
    if ctl("is-active", name + ".timer") != "active":
        raise RuntimeError("定时器未启动")
    event(p, "定时器就绪", due=p["due"], wake=wake, local=fmt(wake))
    if time.time() >= wake and not ctl(
        "show", name + ".timer", "-p", "NextElapseUSecRealtime", "--value"
    ):
        if ctl("show", name + ".service", "-p", "ActiveState", "--value") == "inactive":
            ctl("--no-block", "start", name + ".service")


def disarm(p):
    name = PREFIX + p["id"]
    if not (UNITS / (name + ".timer")).exists():
        return
    ctl("disable", "--now", name + ".timer")
    ctl("clean", "--what=state", name + ".timer")
    for ext in (".timer", ".service"):
        (UNITS / (name + ext)).unlink(missing_ok=True)
    ctl("daemon-reload")
    event(p, "定时器已移除")


def forecast(t, kind, wait, manual, buffer, fallback, now):
    reset = t.get("reset")
    valid = bool(reset and now < reset <= now + 8 * 86400)
    relative = 0
    if kind == "manual":
        if manual <= now:
            raise ValueError("所选日期和时间已过，请选择未来的时间。")
        due = manual
        why = "指定时间"
    elif kind == "wait":
        relative = wait
        due = now + relative
        why = "首次等待"
    elif kind == "auto":
        if valid:
            due = reset + buffer
            why = "额度恢复后延迟"
        else:
            relative = fallback
            due = now + relative
            why = "备用等待"
    else:
        raise ValueError("首次检查方式无效")
    return dict(
        first_due=math.ceil(due),
        next_at=math.ceil(due),
        interval=relative,
        basis=why,
        warning=bool(valid and kind == "manual" and manual < reset),
    )


def proposal(
    targets,
    kind="wait",
    wait=18000,
    manual=0,
    buffer=300,
    loop=False,
    fallback=18000,
    parallel=1,
    outputs=(),
    now=None,
):
    now = time.time() if now is None else now
    if outputs:
        parallel = 1
    if not targets or buffer < 0 or min(wait, fallback, parallel) < 1:
        raise ValueError("请检查选择和时间参数")
    p = dict(
        id=uuid.uuid4().hex[:16],
        created=now,
        round=0,
        actual=None,
        status="等待中",
        kind=kind,
        wait=wait,
        manual=manual,
        buffer=buffer,
        loop=loop,
        fallback=fallback,
        parallel=min(int(parallel), len(targets)),
        outputs=list(outputs),
        targets={},
    )
    for t in targets:
        p["targets"][t["id"]] = dict(
            name=t["name"],
            cwd=t["cwd"],
            model=t.get("model"),
            policy=t.get("sandbox_policy"),
            approval=t.get("approval_mode"),
            effort=t.get("reasoning_effort"),
            count=0,
            result="等待首次检查",
            pending=True,
            reset=t.get("reset"),
            reset_source=t.get("reset_source", "未识别"),
            scope=t.get("scope", "codex"),
        )
    rebase(p, now)
    return p


def rebase(p, now):
    # One calculation for live estimates and the committed plan. Freeze at registration.
    p["created"] = now
    stamp = elapsed()
    for t in p["targets"].values():
        t.update(
            forecast(
                t, p["kind"], p["wait"], p["manual"], p["buffer"], p["fallback"], now
            )
        )
        t.update(boot=BOOT, not_before=stamp + t["interval"] if t["interval"] else 0)
    p["due"] = p["first_due"] = min(t["next_at"] for t in p["targets"].values())


def remaining(t):
    return max(
        0,
        t["next_at"] - time.time(),
        t.get("not_before", 0) - elapsed() if t.get("boot") == BOOT else 0,
    )


def recovery(s, p, now, last_reset=None):
    """Deadline starts at the *new* terminal error, never at spawn or batch completion."""
    reset = s.get("reset")
    start = s.get("limited_at")
    if not start or start > now + 30:
        return 0, "额度耗尽时间无法核实"
    if (
        reset
        and start < reset <= start + 8 * 86400
        and reset > now
        and reset != last_reset
    ):
        return math.ceil(reset + p["buffer"]), "额度刷新后延迟"
    if s.get("weekly"):
        return 0, "周额度耗尽且无有效恢复时间，停止自动尝试"
    target = start + p["fallback"]
    if target <= now:
        return 0, "备用时间已过，停止自动尝试"
    if (reset or s.get("stale")) and target - now < 60:
        return 0, "刷新时间无效且备用时间过短，防止高频重试"
    return math.ceil(target), "本轮耗尽后备用等待"


def detail(p, sid, kind, **extra):
    t = p["targets"][sid]
    fields = dict(
        sid=sid,
        created=p["created"],
        first_due=t["first_due"],
        scheduled=t.get("scheduled", t["first_due"]),
        checked=t.get("checked"),
        called=t.get("last_start"),
        reset=t.get("reset"),
        source=t.get("reset_source"),
        count=t["count"],
        next_at=t.get("next_at"),
        result=t["result"],
    )
    fields.update(extra)
    event(p, kind, **fields)


def create(p):
    with locked("registry"):
        for old in plans():
            if old["status"] in ACTIVE and set(old["targets"]) & set(p["targets"]):
                raise ValueError("与已有计划冲突，请先取消批次 " + old["id"])
        rebase(p, time.time())
        save(p)
        for sid in p["targets"]:
            detail(p, sid, "创建计划")
        try:
            arm(p)
        except Exception as e:
            p.update(status="创建失败", problem=str(e))
            save(p)
            with contextlib.suppress(Exception):
                disarm(p)
            raise
    return p["id"]


def cancel(key, stop=False):
    with locked("registry"):
        p = load(key)
        if p["status"] not in ACTIVE:
            return
        waiting = p["status"] == "等待中"
        if not waiting:
            # Reboot or a killed worker may have left an old in-progress record.
            live = ctl(
                "show", PREFIX + key + ".service", "-p", "ActiveState", "--value"
            )
            if live in ("failed", "inactive"):
                waiting = True
                event(p, "未发现仍在运行的本批次服务")
        if waiting:
            p["status"] = "已取消"
            for sid, t in p["targets"].items():
                if t["pending"]:
                    t.update(result="用户已取消", pending=False, next_at=None)
                    detail(p, sid, "用户已取消")
        elif stop or p["status"] == "正在停止":
            p["status"] = "正在停止"
        else:
            p["status"] = "取消后续"
        save(p)
        event(p, p["status"])
        if waiting:
            disarm(p)


def resources(t, s, p):
    roots = [t["cwd"], *p["outputs"], *(s["cfg"].get("runtime_workspace_roots") or [])]
    roots.extend(s["ctx"].get("sandbox_policy", {}).get("writable_roots") or [])
    return sorted({os.path.realpath(x) for x in roots if x and os.path.isabs(x)})


@contextlib.contextmanager
def reserve(t, s, p):
    import hashlib

    # Shared ancestor locks conflict with an exclusive lock for a parent workspace.
    with contextlib.ExitStack() as stack:
        stack.enter_context(locked("session-" + t["id"], False))

        def acquire(name, shared):
            while True:
                try:
                    stack.enter_context(locked(name, False, shared))
                    return
                except BlockingIOError:
                    if load(p["id"])["status"] != "运行中":
                        raise ValueError("已取消等待")
                    time.sleep(0.3)

        acquire("parallel", p["parallel"] > 1)
        modes = {}
        for root in resources(t, s, p):
            path = Path(root)
            for parent in path.parents:
                modes.setdefault(str(parent), True)
            modes[root] = False
        for path in sorted(modes):
            acquire("dir-" + hashlib.sha256(path.encode()).hexdigest(), modes[path])
        yield


def command(t, s, mode):
    check_cli()
    if not all(
        isinstance(x, str) and x and not x.startswith("-")
        for x in (t["model"], t["reasoning_effort"] or "default")
    ):
        raise ValueError("Invalid model or effort")
    if mode == "daemon":
        cmd = [str(CODEX), "exec", "resume", "--remote", "unix://" + str(S.SOCK)]
    elif mode == "local":
        cmd = [
            str(CODEX),
            "-a",
            t["approval_mode"],
            "exec",
            "-C",
            t["cwd"],
            "-s",
            s["ctx"]["sandbox_policy"]["type"],
            "resume",
            "--approvals-reviewer",
            s["ctx"]["approvals_reviewer"],
        ]
    else:
        raise ValueError("未知执行环境")
    cmd += ["-m", t["model"]]
    if t["reasoning_effort"]:
        cmd += ["--effort", t["reasoning_effort"]]
    return cmd + ["--skip-git-repo-check", "--json", t["id"], "-"]


def owned_turn(t, s, marker):
    """Read only the appended, structured user prompt linked to our random marker."""
    tid = owned = None
    with open(t["path"], "rb") as f:
        f.seek(s["sig"][1])
        for line in f:
            j = json.loads(line)
            e = j["payload"]
            if (
                j["type"] == "response_item"
                and e.get("type") == "message"
                and e.get("role") == "user"
            ):
                if marker in json.dumps(e.get("content")):
                    owned = tid
            if j["type"] != "event_msg":
                continue
            if e["type"] == "task_started":
                tid = e["turn_id"]
            if e["type"] == "user_message" and marker in e.get("message", ""):
                owned = tid
            item = e.get("item") or {}
            if (
                e["type"] == "item_completed"
                and item.get("type") == "UserMessage"
                and marker in json.dumps(item.get("content"))
            ):
                owned = tid
            if e["type"] in ("task_complete", "turn_aborted"):
                tid = None
    return tid, owned


def interrupt(t, s, mode, proc, marker, p):
    if mode == "daemon":
        # A remote CLI exit alone cannot cancel a server turn. Match our exact marker first.
        try:
            tid, owned = owned_turn(t, s, marker)
            if tid and owned == tid:
                S.request("turn/interrupt", threadId=t["id"], turnId=tid)
                event(p, "已请求中止本批次轮次", sid=t["id"], turn=tid)
            else:
                event(p, "未证明远端轮次归属，仅停止本批次客户端", sid=t["id"])
        except Exception as e:
            event(p, "远端中止未确认", problem=type(e).__name__)
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except sp.TimeoutExpired:
            proc.kill()
        proc.wait()


def barrier(scope):
    # A single local Codex home. Only explicitly different limit IDs are independent.
    return max((q.get("blocks", {}).get(scope, 0) for q in plans()), default=0)


def outcome(key, sid, result, next_at=0, **values):
    with locked("registry"):
        p = load(key)
        t = p["targets"][sid]
        if p["status"] != "运行中" and next_at:
            next_at = 0
            result = "用户已取消"
        t.update(values)
        t.update(
            result=result, next_at=next_at or None, pending=bool(next_at), not_before=0
        )
        save(p)
        detail(p, sid, "任务结果", reason=result)


def finish_limit(key, sid, end, rc, decision=False):
    with locked("registry"):
        p = load(key)
        t = p["targets"][sid]
        now = time.time()
        deadline, why = recovery(end, p, now, t.get("reset"))
        scope = end.get("scope", "codex")
        # Suppress queued calls even when the triggering target is single-shot.
        until = deadline or (
            math.ceil(now + max(60, p["fallback"]))
            if not end.get("weekly")
            else math.ceil(now + 604800)
        )
        blocks = p.setdefault("blocks", {})
        blocks[scope] = max(blocks.get(scope, 0), until)
        t.update(
            reset=end["reset"],
            reset_source=end["reset_source"],
            scope=scope,
            exhausted=end["limited_at"],
            exit_code=rc,
            expected_turn=end["turn"],
            not_before=0,
        )
        if p.get("override"):
            t["model"] = p["override"]
        if not p["loop"] or p["status"] != "运行中":
            deadline = 0
            why = "单次尝试结束" if not p["loop"] else "已取消后续"
        if decision:
            deadline, why = 0, "检测到用户决策请求，停止自动重试"
        if not end["reset"] and p["fallback"] < 60 and t["count"] >= 3 and deadline:
            deadline, why = 0, "多次耗尽且未知刷新时间，防止高频重试"
        t.update(
            pending=bool(deadline),
            next_at=deadline or None,
            result=("等待额度恢复 · " if deadline else "") + "再次额度耗尽 · " + why,
        )
        save(p)
        detail(
            p,
            sid,
            "再次额度耗尽",
            exhausted=end["limited_at"],
            reason=why,
            exit_code=rc,
        )


def decision_events(path, offset):
    # Inspect only complete records appended after this manager's launch.
    # Do not probe Codex or log prompt contents.
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            for line in f:
                if not line.endswith(b"\n"):
                    break
                offset += len(line)
                if not any(
                    k in line[:400]
                    for k in (
                        b"request_user_input",
                        b"approval_request",
                        b"waiting_for_user",
                        b"RequestUserInput",
                    )
                ):
                    continue
                rec = json.loads(line)
                e = rec.get("payload") or {}
                if rec.get("type") == "event_msg" and e.get("type") in (
                    "request_user_input",
                    "exec_approval_request",
                    "apply_patch_approval_request",
                    "permissions_approval_request",
                    "waiting_for_user",
                ):
                    return offset, True
                if (
                    rec.get("type") == "response_item"
                    and e.get("type") == "function_call"
                    and e.get("name") == "request_user_input"
                ):
                    return offset, True
    except (OSError, ValueError, AttributeError):
        pass
    return offset, False


def launch(key, sid, prior):
    p = load(key)
    target = p["targets"][sid]
    t = S.catalog()[sid]
    with reserve(t, prior, p):
        s = S.snapshot(t)
        if (
            s["state"] != "quota"
            or s["turn"] != prior["turn"]
            or s["sig"] != prior["sig"]
        ):
            return outcome(key, sid, "已跳过 · 状态或轮次已改变")
        if not os.path.isdir(t["cwd"]) or any(
            t[k] != target[v]
            for k, v in [
                ("cwd", "cwd"),
                ("model", "model"),
                ("sandbox_policy", "policy"),
                ("approval_mode", "approval"),
                ("reasoning_effort", "effort"),
            ]
        ):
            return outcome(key, sid, "已跳过 · 目录、模型或权限已变化")
        mode = S.transport(t, s)
        cmd = command(t, s, mode)
        if p.get("override"):
            cmd[cmd.index("-m") + 1] = p["override"]
        marker = "[codex-resume " + key + " " + uuid.uuid4().hex + "]"
        prompt = marker + "\n" + (BASE / "prompt.txt").read_text()
        with locked("registry"):
            p = load(key)
            target = p["targets"][sid]
            if p["status"] != "运行中":
                return
            if not target["pending"] or (not p["loop"] and target["count"]):
                raise ValueError("单次尝试已执行")
            floor = barrier(s["scope"])
            if floor > time.time() or remaining(target) > 0:
                target.update(
                    next_at=max(target["next_at"], floor),
                    result="等待额度恢复 · 共享额度或时间保护",
                )
                save(p)
                detail(p, sid, "延迟调用")
                return
            if S.signature(t["path"]) != s["sig"]:
                raise ValueError("启动前日志变化，状态无法确认")
            claim = LOCKS / ("attempt-" + sid + "-" + str(uuid.UUID(s["turn"])))
            try:
                with claim.open("x") as f:
                    print(key, time.time(), file=f, flush=True)
                    os.fsync(f.fileno())
            except FileExistsError:
                raise ValueError("该中断轮次已尝试")
            target.update(
                count=target["count"] + 1,
                result="正在续跑",
                last_start=time.time(),
                next_at=None,
            )
            save(p)
            detail(p, sid, "发起恢复", transport=mode, turn=s["turn"])
            proc = sp.Popen(
                cmd,
                cwd=t["cwd"],
                stdin=sp.PIPE,
                stdout=sp.DEVNULL,
                stderr=sp.DEVNULL,
                start_new_session=True,
            )
        try:
            with proc.stdin:
                proc.stdin.write(prompt.encode())
        except BrokenPipeError:
            pass
        offset = s["sig"][1]
        decision = False
        while proc.poll() is None:
            if load(key)["status"] == "正在停止":
                interrupt(t, s, mode, proc, marker, p)
                return outcome(
                    key, sid, "用户已取消 · 客户端已停止", exit_code=proc.returncode
                )
            if not decision and os.path.isfile(t["path"]):
                offset, decision = decision_events(t["path"], offset)
                if decision:
                    with locked("registry"):
                        q = load(key)
                        q["targets"][sid]["result"] = "等待用户决策 · 不再自动重试"
                        save(q)
                        detail(q, sid, "等待用户决策")
            # Passive, low-cost local monitoring. Never ask a model for status.
            time.sleep(0.25)
        for attempt in range(16):
            try:
                end = S.snapshot(t)
                if end["turn"] != s["turn"] and end["state"] != "running":
                    break
            except (ValueError, OSError):
                if attempt == 15:
                    raise
            time.sleep(0.2)
        rc = proc.returncode
        detail(
            load(key),
            sid,
            "客户端退出",
            exit_code=rc,
            state=end["state"],
            turn=end["turn"],
        )
        if end["turn"] == s["turn"]:
            return outcome(
                key,
                sid,
                "其他异常 · 无新轮次，检查连接和授权（退出码 %d）" % rc,
                exit_code=rc,
            )
        _, owned = owned_turn(t, s, marker)
        if not owned or end["turn"] != owned:
            return outcome(key, sid, "状态无法确认 · 新轮次不属于本批次")
        if end["state"] == "quota":
            decision = decision or decision_events(t["path"], offset)[1]
            return finish_limit(key, sid, end, rc, decision)
        result = {
            "completed": "本轮正常结束",
            "aborted": "用户已取消 · 中止本轮",
            "running": "状态无法确认 · 仍运行或等待用户决策",
            "unknown": "状态无法确认",
            "error": "其他异常 · " + end.get("reason", "非额度错误"),
        }[end["state"]]
        return outcome(key, sid, result, exit_code=rc)


def overlap(a, b):
    return any(os.path.commonpath((x, y)) in (x, y) for x in a for y in b)


def inspect_target(key, sid):
    with locked("registry"):
        p = load(key)
        tg = p["targets"][sid]
        tg.update(checked=time.time(), scheduled=tg["next_at"], result="正在检查")
        save(p)
        detail(p, sid, "检查会话")
    try:
        t = S.catalog()[sid]
        s = S.snapshot(t)
        state = s["state"]
        if state != "quota":
            why = {
                "completed": "已跳过 · 本轮正常结束",
                "running": "已跳过 · 正在运行或等待用户",
                "aborted": "用户已取消 · 跳过",
                "unknown": "状态无法确认 · 跳过",
                "error": "其他异常 · " + s.get("reason", "非额度错误"),
            }[state]
            return outcome(key, sid, why)
        if tg.get("expected_turn") and tg["expected_turn"] != s["turn"]:
            return outcome(key, sid, "已跳过 · 后续轮次变化")
        if s.get("weekly") and not s.get("reset"):
            return outcome(key, sid, "状态无法确认 · 周额度恢复时间未知")
        # Fixed/manual modes perform the check at exactly the selected time.
        # A still exhausted account blocks the request, not the check.
        buf = p["buffer"] if p["kind"] == "auto" or tg["count"] else 0
        floor = max(
            barrier(s["scope"]), math.ceil(s["reset"] + buf) if s["reset"] else 0
        )
        with locked("registry"):
            p = load(key)
            tg = p["targets"][sid]
            tg.update(
                reset=s["reset"],
                reset_source=s["reset_source"],
                scope=s["scope"],
                exhausted=s["limited_at"],
            )
            if floor > time.time():
                tg.update(
                    next_at=floor,
                    result="等待额度恢复 · 共享额度或最新日志",
                    not_before=0,
                )
            else:
                tg["result"] = "等待并行空位"
            save(p)
            detail(p, sid, "判定额度中断")
            if tg["result"] == "等待并行空位":
                return s, resources(t, s, p)
    except Exception as e:
        outcome(
            key,
            sid,
            "状态无法确认 · 跳过，请检查数据库与日志格式 · " + type(e).__name__,
        )


def guarded_launch(key, sid, s):
    try:
        launch(key, sid, s)
    except Exception as e:
        reason = str(e) if isinstance(e, ValueError) else type(e).__name__
        outcome(key, sid, "其他异常 · " + reason)


def worker(key):
    with locked("batch-" + key, False):
        with locked("registry"):
            p = load(key)
            if p["status"] != "等待中":
                return
            event(p, "系统唤醒", due=p["due"])
            if min(remaining(t) for t in p["targets"].values() if t["pending"]) > 0:
                p["due"] = math.ceil(
                    time.time()
                    + max(
                        2,
                        min(
                            remaining(t) for t in p["targets"].values() if t["pending"]
                        ),
                    )
                )
                save(p)
                arm(p)
                return
            p.update(status="运行中", actual=time.time(), round=p["round"] + 1)
            save(p)
        running = {}
        ready = {}
        with futures.ThreadPoolExecutor(max_workers=p["parallel"]) as pool:
            while True:
                for sid, (job, roots) in list(running.items()):
                    if job.done():
                        job.result()
                        del running[sid]
                p = load(key)
                if p["status"] != "运行中":
                    if not running:
                        break
                    futures.wait(
                        [j for j, _ in running.values()],
                        return_when=futures.FIRST_COMPLETED,
                    )
                    continue
                waiting = [
                    (sid, t)
                    for sid, t in p["targets"].items()
                    if t["pending"] and sid not in running and sid not in ready
                ]
                for sid, t in waiting:
                    delay = remaining(t)
                    if delay > 0:
                        continue
                    data = inspect_target(key, sid)
                    if data:
                        ready[sid] = data
                for sid, (s, roots) in list(ready.items()):
                    if len(running) >= p["parallel"]:
                        break
                    if any(overlap(roots, r) for _, r in running.values()):
                        continue
                    running[sid] = (pool.submit(guarded_launch, key, sid, s), roots)
                    del ready[sid]
                if running:
                    # Wake only on a process exit or a different target's own deadline.
                    if any(
                        t["pending"]
                        and sid not in running
                        and sid not in ready
                        and t.get("next_at") is not None
                        and remaining(t) == 0
                        for sid, t in load(key)["targets"].items()
                    ):
                        continue
                    pending = [
                        remaining(t)
                        for sid, t in load(key)["targets"].items()
                        if t["pending"]
                        and sid not in running
                        and sid not in ready
                        and t.get("next_at") is not None
                    ]
                    futures.wait(
                        [j for j, _ in running.values()],
                        timeout=min(pending, default=None),
                        return_when=futures.FIRST_COMPLETED,
                    )
                    continue
                break
        with locked("registry"):
            p = load(key)
            scheduled = [t for t in p["targets"].values() if t["pending"]]
            if p["status"] == "运行中" and scheduled:
                p.update(due=min(t["next_at"] for t in scheduled), status="等待中")
                save(p)
                arm(p)
            else:
                if p["status"] != "运行中":
                    for sid, t in p["targets"].items():
                        if t["pending"]:
                            t.update(pending=False, next_at=None, result="用户已取消")
                            detail(p, sid, "取消后续")
                p["status"] = "已结束" if p["status"] == "运行中" else "已取消"
                save(p)
                event(p, p["status"])
                disarm(p)


if __name__ == "__main__":
    key = sys.argv[1]
    try:
        worker(key)
    except BlockingIOError:
        sys.exit(0)
    except Exception as e:
        with locked("registry"):
            p = load(key)
            event(p, "后台异常", error=type(e).__name__, detail=str(e)[:300])
            if p["status"] in ACTIVE:
                for sid, t in p["targets"].items():
                    if t.get("pending"):
                        t.update(
                            result="其他异常 · " + type(e).__name__,
                            pending=False,
                            next_at=None,
                        )
                        detail(p, sid, "异常停止")
                p.update(status="异常停止", problem=str(e)[:300])
                save(p)
        raise
