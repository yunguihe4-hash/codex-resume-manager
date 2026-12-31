"""Local plan store, systemd timers and guarded resume workers."""

import os, sys, time, uuid, math, json, fcntl, contextlib
import concurrent.futures as futures
import subprocess as sp
import errno, traceback, sqlite3, signal
from pathlib import Path
import sessions as S
from sessions import BASE, TEST, CFG, fmt

os.umask(0o077)
from runtime import DATA, CONFIG, CODEX, check_cli

PLANS = DATA / "plans"
LOG = DATA / "logs"
LOCKS = DATA / "locks"
UNITS = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"
PREFIX = "cr-sim-" if TEST else "codex-rm-job-"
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
        try:
            fcntl.flock(
                f,
                (fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
                | (0 if block else fcntl.LOCK_NB),
            )
        except OSError as exc:
            exc.lock_path = str(LOCKS / name)
            exc.stage = name.split("-")[0] + "_lock"
            raise
        yield


def save(p):
    atomic(PLANS / (p["id"] + ".json"), p)


def atomic(dest, p):
    temp = dest.with_name(dest.name + ".tmp")
    with temp.open("w") as f:
        json.dump(p, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(dest)
    fd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load(key):
    if not (len(key) == 16 and all(c in "0123456789abcdef" for c in key)):
        raise ValueError("无效批次号")
    plan = json.loads((PLANS / (key + ".json")).read_text())
    if plan["id"] != key:
        raise ValueError("无效批次号")
    for t in plan["targets"].values():
        if "successes" not in t:
            t["legacy_count"] = True
        for field in ("checks", "starts", "attempts", "retries", "successes"):
            t.setdefault(field, 0)
    return plan


def plans():
    return sorted(
        (load(f.stem) for f in PLANS.glob("*.json")), key=lambda p: -p["created"]
    )


def event(p, kind, **fields):
    # Repeated lock checks update counters in the atomic plan. Log only
    # transitions and periodic summaries, retaining other sessions' events.
    if kind in ("定时器就绪", "系统唤醒", "检查会话", "判定额度中断"):
        targets = (
            [p["targets"][fields["sid"]]]
            if fields.get("sid")
            else [t for t in p["targets"].values() if t.get("pending")]
        )
        if targets and all(
            t.get("waiting_for") in SESSION_WAITS
            and (kind != "定时器就绪" or t.get("wait_checks", 0) > 1)
            for t in targets
        ):
            return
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
Description=Codex resume batch {p['id']}
[Service]
Type=exec
KillMode=process
Restart=on-failure
RestartSec=15s
Environment={unit_arg("PATH=" + str(CODEX.parent) + ":%s/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" % Path.home())}
Environment={unit_arg("CODEX_BIN=" + str(CODEX))}
Environment={unit_arg("CODEX_HOME=" + str(S.HOME))}
Environment={unit_arg("XDG_CONFIG_HOME=" + str(UNITS.parent.parent))}
UnsetEnvironment=CODEX_THREAD_ID PYTHONHOME PYTHONPATH CODEX_SANDBOX CODEX_SANDBOX_NETWORK_DISABLED
ExecStart=:{unit_arg(sys.executable)} -s -B {unit_arg(BASE / "engine.py")} {p["id"]}
TimeoutStartSec=infinity
UMask=0077
StandardOutput=journal
StandardError=inherit
""")
    # Keep the logical deadline immutable. If it passed while installing a
    # unit, catch up once and retain the original time for the audit log.
    wake = max(p["due"], math.ceil(time.time() + 2))
    wall = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(wake))
    if wake % 1:
        wall += ".%06d" % min(999999, math.ceil((wake % 1) * 1e6))
    wall += " UTC"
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
    valid = bool(reset and now < reset <= now + S.MAX_RESET)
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
            checks=0,
            retries=0,
            attempts=0,
            starts=0,
            successes=0,
            baseline_turn=t.get("turn"),
            expected_turn=t.get("turn") if t.get("state") == "quota" else None,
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
        if t["basis"] == "备用等待":
            t["result"] = f"等待首次检查 · 未识别恢复时间，备用等待 {p['fallback']} 秒"
        t.update(boot=BOOT, not_before=stamp + t["interval"] if t["interval"] else 0)
    p["due"] = p["first_due"] = min(t["next_at"] for t in p["targets"].values())


def remaining(t):
    return max(
        0,
        t["next_at"] - time.time(),
        t.get("not_before", 0) - elapsed() if t.get("boot") == BOOT else 0,
    )


QUOTA_DELAYS = (60, 120, 300, 600, 900, 900, 900, 900)
BOUNDARY_GRACE = 15 * 60


def quota_wait(s, p, now, last_reset=None, retries=0):
    """Return deadline, reason and boundary retries scheduled for this episode."""
    reset = s.get("reset")
    start = s.get("limited_at")
    if not start or start > now + 30:
        return 0, "额度耗尽时间无法核实", 0
    if reset and start < reset <= start + S.MAX_RESET and reset + p["buffer"] > now:
        if s.get("weekly"):
            why = "周额度限制"
        elif reset == last_reset:
            why = "额度刷新等待 · 原恢复时间仍有效"
        else:
            why = "新的额度周期等待"
        return math.ceil(reset + p["buffer"]), why, 0
    if s.get("weekly"):
        return 0, "周额度限制 · 恢复时间未知，停止自动尝试", 0

    # Compare with the time of denial, not a potentially delayed worker restart.
    near = any(
        ts and start - BOUNDARY_GRACE <= ts <= max(start, now)
        for ts in (reset, s.get("reported_reset"), last_reset)
    )
    if near or retries:
        if retries >= len(QUOTA_DELAYS):
            return 0, "短间隔重试已达上限，复核后仍无新窗口，请检查账户额度", retries
        delay = QUOTA_DELAYS[retries]
        why = f"短间隔退避重试 · 第 {retries+1}/{len(QUOTA_DELAYS)} 次，等待 {delay} 秒"
        return math.ceil(max(now, start) + delay), why, retries + 1
    target = start + p["fallback"]
    if target <= now:
        return 0, "备用时间已过，停止自动尝试", 0
    if (reset or s.get("stale")) and target - now < 60:
        return 0, "刷新时间无效且备用时间过短，防止高频重试", 0
    return math.ceil(target), f"未识别恢复时间 · 备用等待 {p['fallback']} 秒", 0


def recovery(s, p, now, last_reset=None):
    return quota_wait(s, p, now, last_reset)[:2]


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
        last_reset=t.get("last_reset"),
        reported_reset=t.get("reported_reset"),
        quota_denials=t.get("quota_denials", 0),
        quota_retries=t.get("quota_retries", 0),
        first_limited_at=t.get("first_limited_at"),
        weekly=t.get("weekly", False),
        last_denied_at=t.get("last_denied_at"),
        wait_reason=t.get("result") if t.get("next_at") else None,
        remaining_seconds=(
            max(0, math.ceil(t["next_at"] - time.time())) if t.get("next_at") else None
        ),
        count=t["count"],
        next_at=t.get("next_at"),
        result=t["result"],
    )
    fields.update(
        {
            k: t.get(k, 0)
            for k in ("checks", "retries", "attempts", "starts", "successes")
        }
    )
    fields.update(extra)
    event(p, kind, **fields)


def lock_details(sid):
    native = S.writer_path(sid)
    local = LOCKS / ("session-" + sid)
    try:
        S.check_writer(sid)
        held = False
    except BlockingIOError:
        held = True
    pid = holder(native) if held else None
    identity = process_id(pid)
    try:
        exe = Path(os.readlink("/proc/%d/exe" % pid)).name if pid else None
    except OSError:
        exe = None
    return dict(
        native=str(native),
        internal=str(local),
        held=held,
        pid=pid,
        exe=exe,
        identity=identity,
        manager=holder(local),
    )


def preflight(sid, target, catalog=None, registry=None):
    catalog = S.catalog() if catalog is None else catalog
    registry = plans() if registry is None else registry
    meta = catalog.get(sid)
    locks = lock_details(sid)
    owner = locks["pid"]
    rec = S.native_identity(owner)
    auto = [
        p["id"]
        for p in registry
        if sid in p["targets"] and p["targets"][sid].get("inflight")
    ]
    other = [
        p["id"]
        for p in registry
        if sid in p["targets"] and active_target(p, p["targets"][sid])
    ]
    exists = os.path.isdir(target["cwd"])
    try:
        s = S.snapshot(meta) if meta else None
    except (ValueError, OSError, KeyError):
        s = None
    route = "暂时无法安全接管"
    advice = "请先核实原会话和目录。"
    status = "历史状态失效"
    if s:
        status = S.STATUS.get(s["state"], "状态未知")
        if s.get("decision"):
            status = "等待授权" if s["decision"] == "approval" else "等待用户提供信息"
        elif s["state"] == "running":
            status = "正在执行或等待交互"
        elif not s.get("turn") and locks["held"]:
            status = "终端打开，未见活动轮次"
        elif s["state"] == "completed":
            status = "本轮已完成，终端空闲或已退出"
        elif s["state"] == "quota":
            status = "额度中断" + ("，原写入端仍打开" if locks["held"] else "")
        if rec and s["state"] == "running":
            try:
                runtime = S.request("thread/read", threadId=sid, includeTurns=False)[
                    "thread"
                ]["status"]
                flags = runtime.get("activeFlags", [])
                if "waitingOnApproval" in flags:
                    status = "等待授权"
                elif "waitingOnUserInput" in flags:
                    status = "等待用户提供信息"
                elif runtime["type"] == "active":
                    status = "正在执行工作"
            except Exception:
                status = "活动轮次待核验"
        if takeover(target, s) == "manual":
            status = "已手动继续，无需自动续跑"
    if auto:
        status = "自动续跑实例在运行或待核验 · " + ", ".join(auto)
    elif locks["manager"]:
        status = "管理器内部会话互斥"
    ready = False
    if s and exists and compatible(meta, target) and not auto and not locks["manager"]:
        if takeover(target, s):
            advice = "计划基线已变化，请重新检查。"
        elif s.get("decision"):
            advice = "先在原终端处理人工决定，管理器不会代答。"
        elif s["state"] in ("running", "completed", "aborted") and not allowed_state(
            target, s
        ):
            route = "当前正在执行任务" if s["state"] == "running" else "当前无需续跑"
            advice = "当前没有可续跑的额度中断，届时会重新核实。"
            if locks["held"] and not rec:
                route += " · 需先退出原 Codex 会话"
                advice = "独立进程持锁，当前启动方式不支持保留原终端自动续跑。确认工作已停止后再正常退出。"
        elif not allowed_state(target, s):
            advice = "非额度中断或无法确认状态。"
        elif s.get("weekly") and not s.get("reset"):
            advice = "周额度恢复时间无法确认。"
        elif (
            claim_path(sid, s["turn"]).exists()
            and not target.get("inflight")
            and not reusable(sid, s)
        ):
            advice = "该中断轮次已有执行凭据，请核验历史记录。"
        else:
            try:
                mode = S.transport(meta, s)
                route = (
                    "可保留原终端自动续跑" if mode == "daemon" else "可后台恢复原会话"
                )
                ready = True
                advice = "执行前复核原轮次及权限。审批或人工输入仍需本人处理。"
            except BlockingIOError:
                route = "需先退出原 Codex 会话 · 等待原终端释放"
                advice = "当前启动方式不支持保留原终端自动续跑。可创建等待计划。确认没有正在执行的工作后，正常退出原 Codex 会话，请勿删除锁。"
            except Exception as exc:
                advice = "请核验权限、服务和最新轮次。" + summary(exc)
    if locks["held"] and not rec and not TEST:
        try:
            proc = Path("/proc", str(owner))
            args = (proc / "cmdline").read_bytes().split(b"\0")
            independent = (proc / "exe").samefile(CODEX) and b"app-server" not in args
        except OSError:
            independent = False
        if not independent:
            ready = False
            route = "无法确认写锁归属"
            advice = "请核对 Codex 版本、服务和进程。管理器会等待锁释放，勿删除锁或停止服务。"
    if locks["manager"]:
        advice = "等待管理器释放内部锁，勿删除锁文件。"
    if auto:
        route = "当前正在执行任务"
    if auto:
        advice = "已有自动实例，不重复调用。"
    if target.get("registered") and any(
        p.get("override") and p["override"] != target["model"]
        for p in registry
        if p["id"] in other
    ):
        ready = False
        route = "旧计划要求更换模型"
        advice = "请取消旧计划并使用原会话模型重新创建。"
    if other and not target.get("registered"):
        ready = False
        advice = "已有有效计划 " + ", ".join(other) + "，请勿重复创建。"
        route = "已有有效计划"
    prev = target.get("initial_writer")
    if owner:
        terminal = (
            ("官方共享服务" if rec else "写入进程")
            + f" PID {owner} · "
            + (locks["exe"] or "身份未知")
        )
        if not rec:
            try:
                terminal += " · " + os.readlink("/proc/%d/fd/0" % owner)
            except OSError:
                pass
    elif prev and process_id(prev[1]) != prev:
        terminal = "登记时的原写入进程已退出"
    elif prev:
        terminal = "原进程仍在，已不持有排他写锁"
    else:
        terminal = "未确认关联进程，不能据此判定终端已退出"
    since = (
        target.get("waiting_since")
        if target.get("waiting_for") in SESSION_WAITS
        else None
    )
    lines = [
        target["name"] + "  ·  " + sid,
        "原会话  " + ("存在" if meta else "未找到") + "    " + status,
        "原目录  " + target["cwd"] + ("" if exists else "（不存在）"),
        "额度中断  "
        + (fmt(s.get("limited_at")) if s else "未知")
        + "    预计恢复  "
        + (fmt(s.get("reset")) if s else "未知"),
        "原进程与终端  " + terminal,
        "原生写锁  "
        + ("FLOCK 排他写锁" if locks["held"] else "无排他写锁")
        + "    "
        + locks["native"],
        "管理器锁  "
        + ("FLOCK · PID " + str(locks["manager"]) if locks["manager"] else "未占用")
        + "    "
        + locks["internal"],
    ]
    if since:
        lines.append(
            f'首次等待  {fmt(since)}    已等待 {int(time.time()-since)} 秒    共 {target.get("wait_checks",0)} 次'
        )
    lines.extend(
        [
            "方式  "
            + route
            + "    无人值守  "
            + ("预计可用，调用前复核" if ready else "当前不可用"),
            advice,
        ]
    )
    return ready, "\n".join(lines)


def reusable(sid, s):
    try:
        return (
            json.loads(claim_path(sid, s["turn"]).read_text())["state"] == "not_started"
        )
    except (OSError, ValueError, KeyError):
        return False


def preflight_text(targets, registered=False):
    catalog = S.catalog()
    registry = plans()
    sections = []
    blocked = 0
    for sid, t in targets:
        try:
            ok, text = preflight(sid, dict(t, registered=registered), catalog, registry)
        except Exception as exc:
            ok, text = False, sid + " · 暂时无法安全接管，状态未核实。" + summary(exc)
        sections.append(text)
        blocked += int(not ok)
    head = f"无人值守预检    共 {len(sections)} 个会话    当前不可用 {blocked} 个"
    return head + "\n\n" + "\n\n".join(sections)


def baseline(s):
    return dict(
        inode=s["sig"][0],
        offset=s["sig"][1],
        turn=s.get("turn"),
        limited_at=s.get("limited_at"),
        user_offset=s.get("user_at"),
        user_digest=s.get("user_digest"),
        state=s["state"],
    )


def capture(p):
    rows = S.catalog()
    for sid, t in p["targets"].items():
        try:
            meta = rows[sid]
            s = S.snapshot(meta)
        except (OSError, ValueError, KeyError):
            t["baseline_error"] = True
            continue
        if t.get("baseline_turn") and t["baseline_turn"] != s["turn"]:
            raise ValueError("会话已产生新轮次，请刷新列表并重新确认")
        if not compatible(meta, t):
            raise ValueError("原工作目录、权限或模型已变化")
        t.update(
            baseline=baseline(s),
            baseline_turn=s["turn"],
            reset=s.get("reset"),
            reset_source=s.get("reset_source"),
        )
        t["initial_writer"] = process_id(holder(S.writer_path(sid)))
        if s["state"] == "quota":
            t.update(
                expected_turn=s["turn"],
                first_limited_at=s["limited_at"],
                reported_reset=s.get("reported_reset") or s.get("reset"),
                weekly=s.get("weekly", False),
            )


def takeover(t, s):
    b = t.get("baseline") or {}
    if t.get("baseline_error"):
        return "stale"
    if b and (s["sig"][0] != b["inode"] or s["sig"][1] < b["offset"]):
        return "stale"
    old = t.get("expected_turn") or t.get("baseline_turn")
    if old and s.get("turn") and s["turn"] != old:
        return "manual"
    if (
        b.get("limited_at")
        and s.get("limited_at")
        and b["limited_at"] != s["limited_at"]
    ):
        return "stale"
    if (
        b
        and (s.get("user_at") or 0) > b["offset"]
        and s.get("user_digest") != b.get("user_digest")
    ):
        return "manual"
    return None


def handover(key, sid, s, generation):
    with locked("registry"):
        p = load(key)
        t = p["targets"][sid]
        if not eligible(t, {"generation": generation}):
            return
        waiting_summary(p, sid)
        clear_queue(t)
        old = t.get("expected_turn")
        t.update(
            manual_at=time.time(),
            manual_turn=s.get("turn"),
            superseded_turn=old,
            pending=False,
            next_at=None,
            not_before=0,
            result="已手动继续，无需自动续跑",
        )
        if p["loop"] and s.get("turn") and s["turn"] != old and not s.get("decision"):
            if s["state"] == "running":
                t.update(
                    pending=True,
                    next_at=math.ceil(time.time() + 180),
                    following_manual=True,
                    result="人工接管 · 等待新轮次结果",
                )
            elif s["state"] == "quota":
                when, why, retries = quota_wait(s, p, time.time(), t.get("reset"))
                t.update(
                    quota_retries=retries,
                    last_reset=t.get("reset"),
                    reported_reset=s.get("reported_reset"),
                    weekly=s.get("weekly", False),
                )
                if when:
                    t.update(
                        expected_turn=s["turn"],
                        baseline=baseline(s),
                        reset=s["reset"],
                        reset_source=s["reset_source"],
                        next_at=when,
                        pending=True,
                        result="等待额度恢复 · 人工接管后的新中断 · " + why,
                    )
                    t.pop("following_manual", None)
        save(p)
        detail(p, sid, "人工接管", previous=old, current=s.get("turn"))


def create(p):
    if not TEST:
        check_cli()
    capture(p)
    with locked("registry"):
        for old in plans():
            if any(
                active_target(old, t)
                for sid, t in old["targets"].items()
                if sid in p["targets"]
            ):
                raise ValueError("与已有计划冲突，请先取消批次 " + old["id"])
        rebase(p, time.time())
        save(p)
        for sid in p["targets"]:
            detail(p, sid, "创建计划")
        try:
            arm(p)
        except Exception as e:
            report(p, None, e, "timer_create")
            p.update(status="创建失败", problem=summary(e))
            save(p)
            try:
                disarm(p)
            except Exception as cleanup:
                report(p, None, cleanup, "timer_cleanup")
            raise
    return p["id"]


def active_target(p, t):
    return bool(t.get("inflight") or (p["status"] in ACTIVE and t.get("pending")))


def global_limit():
    n = (json.loads(CONFIG.read_text()) if CONFIG.exists() else {}).get(
        "global_parallel", 4
    )
    if type(n) != int or n < 1:
        raise ValueError("全局最大并行数必须为正整数")
    return n


def set_limit(n):
    if type(n) != int or n < 1:
        raise ValueError("全局最大并行数必须为正整数")
    with locked("registry"):
        path = CONFIG
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        cfg = json.loads(path.read_text()) if path.exists() else {}
        cfg["global_parallel"] = n
        atomic(path, cfg)


def run_record(sid, t):
    ticket = t.get("inflight")
    if not ticket:
        return {}
    try:
        record = json.loads(claim_path(sid, ticket["turn"]).read_text())
        if record["marker"] == ticket["marker"] and record["batch"] == ticket["batch"]:
            return record
    except (KeyError, OSError, ValueError):
        pass
    return {}


def live_pid(sid, t):
    r = run_record(sid, t)
    pid = r.get("pid")
    if pid and r.get("identity") and process_id(pid) == r["identity"]:
        return pid


def occupied(p):
    # The reservation is written under registry before spawn. Count old workers
    # from their existing tickets too, without competing for their legacy gate.
    return sum(
        bool(t.get("inflight")) and (p["status"] in ACTIVE or bool(live_pid(sid, t)))
        for sid, t in p["targets"].items()
    )


WAIT_LABELS = {
    "session_lock": "等待会话锁",
    "codex_writer_lock": "等待会话锁",
    "dir_lock": "等待工作目录释放",
    "output_lock": "等待共享输出资源",
    "global": "等待全局并行空位",
    "batch": "等待本批次并行空位",
}


def overview(rows):
    limit = global_limit()
    used = sum(map(occupied, rows))
    waiting = [
        t["result"] for p in rows for t in p["targets"].values() if t.get("pending")
    ]

    def n(*labels):
        return sum(r.startswith(labels) for r in waiting)

    return (
        f"正在运行 {used}/{limit}    剩余空位 {max(0,limit-used)}    "
        f'等待并行 {n("等待全局","等待本批次","等待并行")}    等待额度 {n("等待额度")}    '
        f'等待目录 {n("等待工作目录")}    等待输出 {n("等待共享输出")}    等待会话 {n("等待会话")}'
    )


SESSION_WAITS = ("session_lock", "codex_writer_lock")


def session_delay(age):
    return (
        5
        if age < 60
        else 15 if age < 300 else 30 if age < 900 else 60 if age < 3600 else 180
    )


def blocked_notice(p, sid):
    if TEST:
        return
    try:
        sp.run(
            [
                "notify-send",
                "--app-name=Codex 续跑管理器",
                "--urgency=normal",
                "Codex 续跑已阻塞 15 分钟",
                "批次 "
                + p["id"]
                + " · 会话 "
                + sid[:8]
                + "。请查看会话锁详情，勿删除锁或中止正在工作的终端。",
            ],
            timeout=3,
            capture_output=True,
            check=True,
        )
    except Exception as exc:
        report(p, sid, exc, "desktop_notification")


def start_watch(p, sid):
    if TEST:
        return
    try:
        sp.run(
            [
                "systemd-run",
                "--user",
                "--collect",
                "--quiet",
                "--unit=codex-resume-watch-" + p["id"] + "-" + sid,
                "--property=UMask=0077",
                "--setenv=CODEX_HOME=" + str(S.HOME),
                "--",
                sys.executable,
                "-s",
                "-B",
                str(BASE / "watch.py"),
                p["id"],
                sid,
            ],
            timeout=4,
            capture_output=True,
            check=True,
        )
    except Exception as exc:
        report(p, sid, exc, "watch_fallback")


def queue_wait(p, sid, stage, exc=None):
    t = p["targets"][sid]
    if not t["pending"] or t.get("cancelled") or t.get("inflight"):
        return
    now = time.time()
    if stage != "global":
        t.pop("queue_at", None)
    path = getattr(exc, "lock_path", None)
    pid = holder(path)
    same = (
        stage == t.get("waiting_for")
        and pid == t.get("lock_pid")
        and path == t.get("lock_path")
    )
    if not same:
        t.update(
            waiting_since=now,
            wait_checks=0,
            notified=False,
            lock_pid=pid,
            lock_path=path,
        )
    t.setdefault("waiting_since", now)
    age = max(0, now - t["waiting_since"])
    t["wait_checks"] = t.get("wait_checks", 0) + 1
    delay = session_delay(age) if stage in SESSION_WAITS else 5
    t.update(
        result=WAIT_LABELS[stage],
        next_at=round(now + delay, 5),
        not_before=0,
        waiting_for=stage,
    )
    t.pop("retry_since", None)
    t.pop("retry_index", None)
    notify = stage in SESSION_WAITS and age >= 900 and not t.get("notified")
    if notify:
        t["notified"] = True
    announce = (
        not same or notify or delay != t.get("wait_delay") or t["wait_checks"] % 20 == 0
    )
    t["wait_delay"] = delay
    save(p)
    if announce or stage not in SESSION_WAITS:
        detail(
            p,
            sid,
            "正常排队",
            stage=stage,
            lock_path=path,
            holder_pid=pid,
            first_wait=t["waiting_since"],
            wait_checks=t["wait_checks"],
            elapsed=int(age),
            interval=delay,
        )
    if stage in SESSION_WAITS and not same and path:
        start_watch(p, sid)
    if notify:
        blocked_notice(p, sid)


def waiting_summary(p, sid):
    t = p["targets"][sid]
    if t.get("waiting_for") in SESSION_WAITS:
        t["last_wait"] = dict(
            reason=t["waiting_for"],
            since=t.get("waiting_since"),
            checks=t.get("wait_checks", 0),
            seconds=int(time.time() - t.get("waiting_since", time.time())),
        )
        detail(p, sid, "会话等待结束", **t["last_wait"])


def admit(p, sid, roots):
    # Registry serializes admission and ticket creation across all batches.
    # Rank only eligible contenders. A blocked directory never heads this line.
    rows = plans()
    if occupied(p) >= p["parallel"]:
        queue_wait(p, sid, "batch")
        return False
    now = time.time()
    t = p["targets"][sid]
    mine = (t.setdefault("queue_at", now), p["id"], sid)
    earlier = 0
    for other in rows:
        # If a worker crashed, the kernel released its flocks while its child
        # may still be alive. Keep respecting the durable resource reservation.
        for k, v in other["targets"].items():
            reservation = v.get("inflight")
            if not reservation:
                continue
            if k == sid or overlap(
                roots, reservation.get("roots", [os.path.realpath(v["cwd"])])
            ):
                queue_wait(p, sid, "session_lock" if k == sid else "dir_lock")
                return False
        free = other["parallel"] - occupied(other)
        if free <= 0 or other["status"] not in ACTIVE:
            continue
        ahead = sum(
            1
            for k, v in other["targets"].items()
            if v.get("pending")
            and v.get("queue_at")
            and not v.get("inflight")
            and (v["queue_at"], other["id"], k) < mine
            and (v.get("next_at") or 0) > now - 20
        )
        earlier += min(free, ahead)
    if sum(map(occupied, rows)) + earlier >= global_limit():
        queue_wait(p, sid, "global")
        return False
    waiting_summary(p, sid)
    clear_queue(t)
    return True


def clear_queue(t):
    for k in (
        "queue_at",
        "waiting_since",
        "waiting_for",
        "retry_since",
        "retry_index",
        "lock_pid",
        "lock_path",
        "wait_checks",
        "notified",
        "wait_delay",
    ):
        t.pop(k, None)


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
            stack.enter_context(locked(name, False, shared))

        modes = {}
        for root in resources(t, s, p):
            path = Path(root)
            for parent in path.parents:
                modes.setdefault(str(parent), True)
            modes[root] = False
        for path in sorted(modes):
            try:
                acquire("dir-" + hashlib.sha256(path.encode()).hexdigest(), modes[path])
            except BlockingIOError as exc:
                if any(overlap([path], [os.path.realpath(x)]) for x in p["outputs"]):
                    exc.stage = "output_lock"
                raise
        yield


def command(t, s, mode):
    if TEST:
        assert mode == "mock"
        return [
            "/usr/bin/python3",
            str(BASE / "fake.py"),
            "exec",
            "resume",
            t["id"],
            "-",
        ]
    if mode == "daemon":
        cmd = [CFG["codex"], "exec", "resume", "--remote", "unix://" + str(S.SOCK)]
    elif mode == "local":
        # 0.180.0 inherits the thread's permissions when launch overrides are absent.
        cmd = [CFG["codex"], "exec", "resume"]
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
            if e["type"] in (
                "task_complete",
                "turn_aborted",
                "turn_cancelled",
                "task_aborted",
                "task_cancelled",
                "turn_failed",
                "task_failed",
            ):
                tid = None
    return tid, owned


def run_id(t):
    return (t.get("inflight") or {}).get("run_id")


def available(p, t):
    actions = set()
    if p["status"] in ACTIVE and t.get("pending") and not t.get("cancelled"):
        actions.update(("cancel", "finish"))
    if (
        run_id(t)
        and not t.get("orphan")
        and not t.get("stop_request")
        and p["status"] == "运行中"
    ):
        actions.update(("stop", "finish"))
    if not active_target(p, t) and (
        t.get("cancelled")
        or t.get("stopped")
        or t["result"].startswith("用户已取消")
        and p["status"] == "已取消"
    ):
        actions.add("restore")
    return actions


def compatible(t, target):
    return os.path.isdir(t["cwd"]) and all(
        t[k] == target[v]
        for k, v in [
            ("cwd", "cwd"),
            ("model", "model"),
            ("sandbox_policy", "policy"),
            ("approval_mode", "approval"),
            ("reasoning_effort", "effort"),
        ]
    )


def allowed_state(t, s):
    return s["state"] == "quota" or (
        s["state"] == "aborted"
        and t.get("stopped_turn") == s["turn"]
        and bool(s["turn"])
    )


def verify_restore(key, sid, target):
    t = S.catalog().get(sid)
    if not t or not compatible(t, target):
        raise ValueError("原会话、目录、模型或权限已变化")
    s = S.snapshot(t)
    if not allowed_state(target, s):
        raise ValueError("会话正在运行、已结束或无法证明可以安全恢复")
    expected = target.get("expected_turn") or target.get("baseline_turn")
    if not expected or s["turn"] != expected:
        raise ValueError("原轮次已变化或缺少凭据，可能已手动续跑")
    if target.get("verification"):
        raise ValueError("上次执行结果待核验")
    if s.get("weekly") and not s.get("reset"):
        raise ValueError("周额度恢复时间未知")
    try:
        S.transport(t, s)
    except BlockingIOError:
        raise ValueError("会话写锁占用，暂不能恢复")
    return t, s


def restore_target(p, sid, t, verified):
    meta, s = verified
    if S.signature(meta["path"]) != s["sig"] or not compatible(meta, t):
        raise ValueError("会话或目录发生变化")
    if holder(S.writer_path(sid)):
        S.transport(meta, s)
    if not p["loop"] and t["count"]:
        raise ValueError("单次已产生工作")
    if any(
        sid in other["targets"] and active_target(other, other["targets"][sid])
        for other in plans()
        if other["id"] != p["id"]
    ):
        raise ValueError("会话已有有效计划")
    claim = claim_path(sid, s["turn"])
    if claim.exists() and not reusable(sid, s):
        raise ValueError("本轮已有执行凭据，禁止重复调用")
    now = time.time()
    floor = max(barrier(s["scope"]), s.get("reset") or 0)
    due = math.ceil(
        max(
            now + 2,
            t.get("saved_due") or 0,
            floor + (p["buffer"] if floor > now else 0),
        )
    )
    clear_queue(t)
    for k in ("cancelled", "stop_request", "stopped", "saved_due", "stop_note"):
        t.pop(k, None)
    t.update(
        expected_turn=s["turn"],
        pending=True,
        next_at=due,
        reset=s["reset"],
        reset_source=s["reset_source"],
        result="等待额度恢复" if floor > now else "等待首次检查",
        generation=t.get("generation", 0) + 1,
    )


def control(key, action, selection):
    """Map explicit session ids to (run id, generation) captured before prompting."""
    if not selection or action not in ("cancel", "stop", "finish", "restore"):
        raise ValueError("请选择操作目标")
    verified = {}
    if action == "restore":
        before = load(key)
        for sid in selection:
            t = before["targets"][sid]
            if action in available(before, t):
                verified[sid] = verify_restore(key, sid, t)
    with locked("registry"):
        p = load(key)
        changes = []
        for sid, (rid, gen) in selection.items():
            t = p["targets"][sid]
            if gen != t.get("generation", 0) or action not in available(p, t):
                continue
            if action == "restore":
                if sid not in verified:
                    continue
                restore_target(p, sid, t, verified[sid])
            else:
                if action in ("cancel", "finish") and not t.get("cancelled"):
                    waiting_summary(p, sid)
                    clear_queue(t)
                    t.update(
                        cancelled=True,
                        saved_due=t.get("next_at"),
                        next_at=None,
                        pending=bool(t.get("inflight")),
                        result="取消后续" if t.get("inflight") else "用户已取消",
                    )
                if action in ("stop", "finish"):
                    if (
                        rid
                        and rid == run_id(t)
                        and not t.get("stop_request")
                        and not t.get("orphan")
                    ):
                        t.update(stop_request=rid, result="正在停止本轮")
                    elif action == "stop":
                        continue
                    elif t.get("inflight") and not t.get("stop_request"):
                        t["result"] = "归属待核验 · 执行实例已改变，仅取消后续"
            changes.append(sid)
        if not changes:
            return []
        # Only the old single-target worker understands the old batch-wide flag.
        legacy = p["status"] == "运行中" and p.get("scheduler") != 2
        if legacy:
            if len(p["targets"]) != 1:
                raise ValueError("旧版多会话执行中，请等待本轮自然结束")
            p["status"] = "取消后续"
        reschedule = p["status"] not in ("运行中", "取消后续", "正在停止")
        if reschedule:
            due = [
                t["next_at"]
                for t in p["targets"].values()
                if t.get("pending") and t.get("next_at")
            ]
            if due:
                p.update(status="等待中", due=min(due))
            else:
                p.update(status="已取消")
        original = load(key)
        save(p)
        for sid in changes:
            detail(p, sid, "用户操作", action=action, run_id=selection[sid][0])
        if reschedule:
            if p["status"] == "已取消":
                disarm(p)
            elif original["status"] != "等待中" or original["due"] != p["due"]:
                try:
                    arm(p)
                except Exception:
                    if action == "restore":
                        save(original)
                        if original["status"] == "等待中":
                            arm(original)
                        else:
                            disarm(original)
                    raise
        return changes


def cancel(key, stop=False):
    p = load(key)
    return control(
        key,
        "finish" if stop else "cancel",
        {sid: (run_id(t), t.get("generation", 0)) for sid, t in p["targets"].items()},
    )


def children(pid):
    return sorted(
        {
            int(x)
            for f in Path("/proc", str(pid), "task").glob("*/children")
            for x in f.read_text().split()
        }
    )


def foreground(path, offset):
    """Conservatively retain turns with unfinished local or remote tool calls."""
    pending = set()
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            row = json.loads(line)
            e = row["payload"]
            k = e.get("type", "")
            item = e.get("item") or {}
            if k in ("item_started", "item_completed") and item.get("type") in (
                "CommandExecution",
                "McpToolCall",
                "DynamicToolCall",
                "FileChange",
            ):
                token = ("item", item.get("id"))
                if k == "item_started":
                    pending.add(token)
                else:
                    pending.discard(token)
            elif k in (
                "exec_command_begin",
                "exec_command_end",
                "function_call",
                "function_call_output",
                "custom_tool_call",
                "custom_tool_call_output",
                "local_shell_call",
                "local_shell_call_output",
            ):
                token = (k.split("_")[0], e.get("call_id"))
                if k.endswith(("_end", "_output")):
                    pending.discard(token)
                else:
                    pending.add(token)
    return bool(pending)


def ownership(record, proc, t, key, rid):
    pid = proc.pid
    if proc.poll() is not None:
        return False
    root = Path("/proc", str(pid))
    stat = (root / "stat").read_text().rsplit(")", 1)[1].split()
    return (
        record.get("run_id") == rid
        and record.get("batch") == key
        and record.get("session") == t["id"]
        and record.get("state") == "started"
        and record.get("worker_identity") == process_id(os.getpid())
        and record.get("pid") == pid
        and record.get("identity") == process_id(pid)
        and record.get("identity")
        and int(stat[1]) == os.getpid()
        and int(stat[2]) == int(stat[3]) == record.get("pgid") == pid
        and os.path.samefile(root / "cwd", t["cwd"])
        and record.get("cwd") == t["cwd"]
        and os.readlink(root / "exe") == record.get("executable")
        and (root / "cgroup").read_text().strip() == record.get("cgroup")
    )


def interrupt(t, s, mode, proc, marker, p, rid):
    # Only the parent holding the Popen handle can act. Never signal a group.
    key, sid = p["id"], t["id"]

    def check():
        current = load(key)["targets"][sid]
        rec = run_record(sid, current)
        if (
            current.get("stop_request") != rid
            or run_id(current) != rid
            or rec.get("marker") != marker
            or not ownership(rec, proc, t, key, rid)
        ):
            raise ValueError("执行凭据不一致")
        if S.signature(t["path"])[0] != s["sig"][0]:
            raise ValueError("日志已替换")
        if children(proc.pid) or foreground(t["path"], s["sig"][1]):
            raise RuntimeError("前台计算待核验")

    with contextlib.ExitStack() as stack:
        fd = os.pidfd_open(proc.pid)
        stack.callback(os.close, fd)
        check()
        tid, owned = owned_turn(t, s, marker)
        for _ in range(8):
            if tid and owned == tid:
                break
            if proc.poll() is not None:
                return None
            time.sleep(0.15)
            tid, owned = owned_turn(t, s, marker)
        if not tid or owned != tid:
            raise ValueError("执行凭据不一致")
        check()
        if mode == "daemon":
            S.verify_binding(sid, load(key)["targets"][sid]["inflight"]["server"])
            S.request("turn/interrupt", threadId=sid, turnId=tid)
            event(p, "请求中止已核实轮次", sid=sid, turn=tid, run_id=rid)
            # A remote client exit is not evidence that its server turn stopped.
            for _ in range(40):
                end = S.snapshot(t)
                if end["turn"] != tid or end["state"] == "completed":
                    proc.wait()
                    return None
                if end["state"] == "aborted":
                    break
                time.sleep(0.25)
            else:
                raise ValueError("远端停止待核验")
        signals = [(signal.SIGTERM, 6), (signal.SIGKILL, 4)]
        if mode == "local":
            signals.insert(0, (signal.SIGINT, 5))
        for sig, timeout in signals:
            if proc.poll() is not None:
                break
            check()
            signal.pidfd_send_signal(fd, sig)
            event(p, "已定向发送停止信号", sid=sid, run_id=rid, signal=sig.name)
            try:
                proc.wait(timeout=timeout)
            except sp.TimeoutExpired:
                continue
        if proc.poll() is None:
            raise ValueError("停止待核验")
        end = S.snapshot(t)
        if end["turn"] != tid or end["state"] == "completed":
            return None
        return tid


def stopped(key, sid, tid, rc, end):
    with locked("registry"):
        p = load(key)
        t = p["targets"][sid]
        clear_queue(t)
        ticket = t.pop("inflight")
        t.update(
            stopped=True,
            stopped_turn=tid,
            expected_turn=tid,
            exit_code=rc,
            pending=False,
            next_at=None,
            not_before=0,
            result="已取消" if t.get("cancelled") else "已停止",
        )
        t["baseline"] = baseline(end)

        if (
            p["loop"]
            and not t.get("cancelled")
            and end["state"] in ("aborted", "quota")
        ):
            now = time.time()
            if end["state"] == "quota":
                due, _ = recovery(end, p, now, t.get("reset"))
            else:
                due = math.ceil(max(now + max(60, p["fallback"]), barrier(t["scope"])))
            if due:
                t.update(
                    next_at=due, pending=True, result="等待下一轮循环 · 已停止本轮"
                )
        elif end["state"] not in ("aborted", "quota"):
            t["result"] += " · 缺少终止事件，恢复前需核验"
        save(p)
        detail(p, sid, "已停止本轮", run_id=ticket["run_id"], turn=tid, exit_code=rc)


def barrier(scope):
    # A single local Codex home. Only explicitly different limit IDs are independent.
    return max((q.get("blocks", {}).get(scope, 0) for q in plans()), default=0)


def outcome(key, sid, result, next_at=0, generation=None, **values):
    with locked("registry"):
        p = load(key)
        t = p["targets"][sid]
        if generation is not None and generation != t.get("generation", 0):
            return
        if t.get("cancelled") and not t.get("inflight"):
            return
        waiting_summary(p, sid)
        clear_queue(t)
        if t.get("cancelled") or p["status"] != "运行中":
            next_at = 0
            result = "已取消 · " + result
        t.pop("inflight", None)
        t.pop("orphan", None)
        previous_count = t["count"]
        t.update(values)
        t.update(
            result=result, next_at=next_at or None, pending=bool(next_at), not_before=0
        )
        save(p)
        detail(p, sid, "任务结果", reason=result, effective=t["count"] > previous_count)


def finish_limit(key, sid, end, rc, decision=False, worked=False):
    with locked("registry"):
        p = load(key)
        t = p["targets"][sid]
        now = time.time()
        previous = t.get("reset") or t.get("reported_reset") or t.get("last_reset")
        deadline, why, retries = quota_wait(
            end, p, now, previous, t.get("quota_retries", 0)
        )
        scope = end.get("scope", "codex")
        # Share the calculated delay even if this target must stop. A capped
        # boundary episode must never manufacture a fallback-length barrier.
        until = deadline or math.ceil(
            now + (604800 if end.get("weekly") else QUOTA_DELAYS[-1] if retries else 60)
        )
        blocks = p.setdefault("blocks", {})
        blocks[scope] = max(blocks.get(scope, 0), until)
        shared = max(blocks[scope], barrier(scope))
        if deadline and shared > deadline:
            deadline, why = shared, "等待共享额度 · " + why
        t.update(
            last_reset=previous,
            reported_reset=end.get("reported_reset") or end["reset"],
            reset=end["reset"],
            reset_source=end["reset_source"],
            weekly=end.get("weekly", False),
            quota_denials=t.get("quota_denials", 0) + 1,
            quota_retries=retries,
            last_denied_at=end["limited_at"],
            scope=scope,
            exhausted=end["limited_at"],
            exit_code=rc,
            expected_turn=end["turn"],
            not_before=0,
        )
        t["baseline"] = baseline(end)

        t.pop("inflight", None)
        t.pop("orphan", None)
        if worked:
            t["count"] += 1
            if not p["loop"]:
                deadline, why = 0, "单次已产生工作，停止自动续跑"
        if p["status"] != "运行中" or t.get("cancelled"):
            deadline, why = 0, "已取消后续"
        if t.get("stop_request") and not p["loop"]:
            deadline, why = 0, "本轮已请求停止"
        if decision:
            deadline, why = 0, "检测到用户决策请求，停止自动重试"
        if (
            not retries
            and not end["reset"]
            and p["fallback"] < 60
            and t["starts"] >= 3
            and deadline
        ):
            deadline, why = 0, "多次耗尽且未知刷新时间，防止高频重试"
        clear_queue(t)
        t.update(
            pending=bool(deadline),
            next_at=deadline or None,
            result=("等待额度恢复 · " if deadline else "")
            + ("额度刷新后再次拒绝 · " if retries else "再次额度耗尽 · ")
            + why,
        )
        save(p)
        detail(
            p,
            sid,
            "再次额度耗尽",
            exhausted=end["limited_at"],
            worked=worked,
            effective=worked,
            shared_until=shared,
            reason=why,
            exit_code=rc,
        )


def decision_events(path, offset):
    # Inspect only complete records appended after this manager's launch.
    # Do not probe Codex or log prompt contents.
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
    return offset, False


def holder(path):
    return S.lock_owner(path)


def summary(exc):
    # No arbitrary exception text, argv, RPC responses, source lines or locals.
    code = getattr(exc, "errno", None)
    if isinstance(code, int) and code in errno.errorcode:
        return os.strerror(code)
    if isinstance(exc, ValueError) and str(exc) in (
        "等待授权",
        "等待用户提供信息",
        "Unsupported Codex CLI. Expected codex-cli 0.180.0. Resume disabled.",
        "官方共享服务归属已变化",
        "官方共享服务轮次发生变化",
        "模型、权限或目录无法核实",
        "会话标识不一致",
        "守护进程报告运行中",
        "无法判断守护进程状态或线程模型已改变",
        "原守护线程未加载，不能安全复现自定义权限",
        "启动前日志变化，状态无法确认",
        "日志写入中",
        "日志末行不完整",
        "该中断轮次已尝试",
        "单次尝试已执行",
        "元数据不一致",
        "执行凭据不一致",
    ):
        return str(exc)
    if isinstance(exc, sqlite3.Error):
        return getattr(exc, "sqlite_errorname", "数据库错误")
    if isinstance(exc, TimeoutError):
        return "操作超时"
    if isinstance(exc, KeyError):
        return "缺少会话或必要字段"
    return type(exc).__name__ + "（原文已隐藏）"


def report(p, sid, exc, stage, started=False, retry=None):
    path = getattr(exc, "lock_path", None)
    fields = dict(
        exception_type=type(exc).__name__,
        errno=getattr(exc, "errno", None),
        exception_message=summary(exc),
        stage=getattr(exc, "stage", stage),
        traceback=[
            "%s:%d in %s" % (f.filename, f.lineno, f.name)
            for f in traceback.extract_tb(exc.__traceback__)
        ],
        lock_path=path,
        holder_pid=holder(path),
        worker_pid=os.getpid(),
        child_started=started,
        retry_allowed=bool(retry),
        next_retry=retry,
    )
    if sid:
        detail(p, sid, "异常", **fields)
    else:
        ids = list(p["targets"])
        event(
            p, "后台异常", sid=ids[0] if len(ids) == 1 else None, targets=ids, **fields
        )


def retry_steps():
    seq = CFG.get("retry_seconds")
    return (
        seq
        if isinstance(seq, list) and seq and all(type(n) == int and n > 0 for n in seq)
        else [15, 30, 60, 120, 300]
    )


def retry_limit():
    n = CFG.get("retry_max_seconds")
    return n if type(n) == int and n > 0 else 1800


def transient(exc, stage):
    if isinstance(exc, sqlite3.OperationalError):
        return getattr(exc, "sqlite_errorcode", 0) & 255 in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
        )
    if not isinstance(exc, OSError):
        return False
    if exc.errno in (
        errno.EAGAIN,
        errno.EWOULDBLOCK,
        errno.ENFILE,
        errno.EMFILE,
        errno.ENOMEM,
    ):
        return True
    return stage.endswith("_lock") and exc.errno == errno.EBUSY


def failure(key, sid, exc, stage, started=False, generation=None):
    stage = getattr(exc, "stage", stage)
    with locked("registry"):
        p = load(key)
        t = p["targets"][sid]
        if generation is not None and generation != t.get("generation", 0):
            return
        if t.get("inflight") and started is not False:
            t.update(
                verification=t.pop("inflight"),
                pending=False,
                next_at=None,
                result="执行结果待核验 · " + summary(exc),
            )
            save(p)
            report(p, sid, exc, stage, started)
            return
        if not t["pending"] or t.get("cancelled"):
            report(p, sid, exc, stage, started)
            return
        if isinstance(exc, BlockingIOError) and stage in WAIT_LABELS and not started:
            return queue_wait(p, sid, stage, exc)
        t.pop("queue_at", None)
        t.pop("waiting_for", None)
        now = time.time()
        retry = None
        reason = type(exc).__name__ + " · " + summary(exc)
        if t.get("inflight") or started:
            result = "执行结果待核验 · " + reason
        elif p["status"] != "运行中":
            result = "用户已取消"
        elif transient(exc, stage):
            intervals = retry_steps()
            if "retry_since" not in t:
                t.update(retry_since=now, retry_index=0)
            i = t["retry_index"]
            limit = t["retry_since"] + retry_limit()
            if now < limit:
                retry = min(
                    math.ceil(now + max(1, int(intervals[min(i, len(intervals) - 1)]))),
                    math.ceil(limit),
                )
                t.update(retries=t.get("retries", 0) + 1, retry_index=i + 1)
                result = "异常等待重试 · " + reason
            else:
                result = "续跑失败 · 资源等待超时 · " + reason
        elif isinstance(exc, ValueError):
            result = "执行结果待核验 · " + reason
        else:
            result = "续跑失败 · " + reason
        t.update(
            result=result,
            pending=bool(retry),
            next_at=retry,
            not_before=0,
            last_error=reason,
            error_stage=stage,
        )
        save(p)
        report(p, sid, exc, stage, started, retry)


def display_state(p):
    if p["status"] == "已取消":
        return "已取消"
    if p["status"] in ("正在停止", "取消后续"):
        return p["status"]
    if p["status"] in ("异常停止", "创建失败"):
        return "续跑失败"
    states = []
    for t in p["targets"].values():
        r = t["result"].split(" · ")[0]
        if t.get("cancelled") and not t.get("inflight"):
            r = "已取消"
        if r in ("状态无法确认", "执行结果待核验"):
            r = "执行结果待核验"
        elif r in ("其他异常", "再次额度耗尽", "额度刷新后再次拒绝"):
            r = "续跑失败"
        elif r == "本轮正常结束":
            r = "续跑成功"
        elif r in ("已跳过", "已手动继续，无需自动续跑"):
            r = "无需续跑"
        elif r == "用户已取消":
            r = "已取消"
        states.append(r)
    for state in (
        "人工接管",
        "归属待核验",
        "正在停止本轮",
        "取消后续",
        "正在续跑",
        "等待用户决策",
        "正在检查",
        "等待全局并行空位",
        "等待本批次并行空位",
        "等待工作目录释放",
        "等待共享输出资源",
        "等待下一轮循环",
        "异常等待重试",
        "执行结果待核验",
        "已停止",
        "等待会话锁",
        "等待工作目录锁",
        "等待并行空位",
        "等待额度恢复",
        "等待首次检查",
        "续跑失败",
        "已取消",
        "续跑成功",
        "无需续跑",
    ):
        if state in states:
            return state
    return "执行结果待核验"


def claim_path(sid, turn):
    return LOCKS / ("attempt-" + sid + "-" + str(uuid.UUID(turn)))


def process_id(pid):
    if not pid:
        return None
    try:
        stat = Path("/proc", str(pid), "stat").read_text().rsplit(")", 1)[1].split()
        if stat[0] != "Z":
            return [BOOT, pid, stat[19]]
    except (FileNotFoundError, ProcessLookupError):
        pass
    return None


def work_events(path, offset, turn=None):
    """Look for actual output or tool activity, never just setup or a prompt."""
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            rec = json.loads(line)
            e = rec["payload"]
            kind = e.get("type")
            if turn and e.get("turn_id") not in (None, turn):
                continue
            if rec["type"] == "response_item":
                if kind == "message":
                    if e.get("role") == "assistant" and any(
                        part.get("text", "").strip() for part in e.get("content", [])
                    ):
                        return True
                elif kind == "reasoning":
                    if (
                        e.get("summary")
                        or e.get("content")
                        or e.get("encrypted_content")
                    ):
                        return True
                elif kind and (kind.endswith("_call") or kind.endswith("_call_output")):
                    return True
            if rec["type"] == "event_msg":
                if kind in ("item_completed", "item_started"):
                    item = e.get("item") or {}
                    if item.get("type") in (
                        "CommandExecution",
                        "McpToolCall",
                        "DynamicToolCall",
                        "FileChange",
                        "WebSearch",
                        "ImageGeneration",
                        "ImageView",
                        "CollabAgentToolCall",
                    ):
                        return True
                    if (
                        kind == "item_completed"
                        and item.get("type") in ("AgentMessage", "Reasoning", "Plan")
                        and any(
                            item.get(k)
                            for k in ("text", "content", "summary", "raw_content")
                        )
                    ):
                        return True
                elif kind in (
                    "agent_message",
                    "agent_reasoning",
                    "agent_reasoning_raw_content",
                ):
                    if e.get("message") or e.get("text"):
                        return True
                elif kind and kind.startswith(
                    (
                        "exec_command_",
                        "patch_apply_",
                        "mcp_tool_call_",
                        "web_search_",
                        "dynamic_tool_call_",
                        "collab_",
                    )
                ):
                    return True
    return False


def reconcile(key, sid, decision=False):
    p = load(key)
    target = p["targets"][sid]
    ticket = target["inflight"]
    claim = claim_path(sid, ticket["turn"])
    record = json.loads(claim.read_text())
    if record["marker"] != ticket["marker"] or record["batch"] != key:
        raise ValueError("执行凭据不一致")
    if record["state"] == "not_started":
        # A failed spawn was durably recorded before a worker died.
        with locked("registry"):
            q = load(key)
            q["targets"][sid].pop("inflight", None)
            save(q)
        failure(key, sid, OSError(record["errno"], "spawn"), "spawn")
        return
    t = S.catalog()[sid]
    identity = record.get("identity")
    live = bool(identity and process_id(identity[1]) == identity)
    rc = record.get("rc")
    offset = ticket["offset"]
    if S.signature(t["path"])[0] != ticket["inode"]:
        raise ValueError("执行凭据不一致")
    for n in range(16):
        end = S.snapshot(t)
        if live or (end["turn"] != ticket["turn"] and end["state"] != "running"):
            break
        if n < 15:
            time.sleep(0.2)
    _, owned = owned_turn(t, {"sig": (0, offset)}, ticket["marker"])
    if S.signature(t["path"]) != end["sig"]:
        raise ValueError("日志写入中")
    with locked("registry"):
        p = load(key)
        target = p["targets"][sid]
        if record["state"] in ("started", "exited") or owned:
            target.update(
                starts=ticket["previous_starts"] + 1,
                last_start=record.get("start", ticket["time"]),
            )
        save(p)
        detail(
            p,
            sid,
            "核验执行凭据",
            child_pid=record.get("pid"),
            alive=live,
            exit_code=rc,
            state=end["state"],
            turn=end["turn"],
            owned=bool(owned and owned == end["turn"]),
        )
    if (
        not live
        and owned
        and end["turn"] == owned
        and record.get("stopped_turn") == owned
    ):
        return stopped(key, sid, owned, rc, end)
    if (
        live
        or not owned
        or end["turn"] != owned
        or end["state"] in ("running", "unknown")
    ):
        return outcome(
            key,
            sid,
            "执行结果待核验 · 进程、归属或结束事件未确认",
            exit_code=rc,
            verification=ticket,
        )
    if (
        end["state"] == "aborted"
        and target.get("stop_request") == ticket.get("run_id")
        and ticket.get("run_id")
    ):
        return stopped(key, sid, owned, rc, end)
    if end["state"] == "quota":
        decision = decision or decision_events(t["path"], offset)[1]
        return finish_limit(
            key, sid, end, rc, decision, work_events(t["path"], offset, owned)
        )
    if end["state"] == "completed":
        if rc not in (0, None):
            return outcome(
                key,
                sid,
                "执行结果待核验 · 完成事件与退出码冲突",
                count=target["count"] + 1,
                exit_code=rc,
            )
        return outcome(
            key,
            sid,
            "本轮正常结束",
            count=target["count"] + 1,
            successes=target.get("successes", 0) + 1,
            exit_code=rc,
        )
    reason = (
        "用户已取消 · 中止本轮"
        if end["state"] == "aborted"
        else "续跑失败 · " + end.get("reason", "非额度错误")
    )
    return outcome(
        key,
        sid,
        reason,
        count=target["count"] + int(work_events(t["path"], offset, owned)),
        exit_code=rc,
    )


def launch(key, sid, prior, ctx):
    p = load(key)
    target = p["targets"][sid]
    t = S.catalog()[sid]
    with reserve(t, prior, p), contextlib.ExitStack() as cleanup:
        ctx["stage"] = "recheck"
        s = S.snapshot(t)
        if takeover(target, s) == "manual":
            return handover(key, sid, s, prior["generation"])
        if takeover(target, s) == "stale":
            return outcome(
                key, sid, "状态无法确认 · 历史基线失效", generation=prior["generation"]
            )
        if (
            not allowed_state(target, s)
            or s["turn"] != prior["turn"]
            or s.get("decision")
        ):
            return outcome(
                key, sid, "已跳过 · 状态或轮次已改变", generation=prior["generation"]
            )
        if not compatible(t, target):
            return outcome(
                key,
                sid,
                "已跳过 · 目录、模型或权限已变化",
                generation=prior["generation"],
            )
        ctx["stage"] = "transport"
        identity = S.binding(sid)
        mode = S.transport(t, s)
        cmd = command(t, s, mode)
        if p.get("override") and p["override"] != t["model"]:
            raise ValueError("模型、权限或目录无法核实")
        marker = "[codex-resume " + key + " " + uuid.uuid4().hex + "]"
        prompt = marker + "\n" + (BASE / "prompt.txt").read_text()
        ctx["stage"] = "permit"
        with locked("registry"):
            p = load(key)
            target = p["targets"][sid]
            if p["status"] != "运行中":
                return
            if not eligible(target, prior):
                return
            if not p["loop"] and target["count"]:
                raise ValueError("单次尝试已执行")
            floor = barrier(s["scope"])
            if floor > time.time() or remaining(target) > 0:
                clear_queue(target)
                target.update(
                    next_at=max(target["next_at"], floor),
                    result="等待额度恢复 · 等待共享额度或时间保护",
                )
                save(p)
                detail(p, sid, "延迟调用")
                return
            if mode == "daemon":
                S.verify_binding(sid, identity)
            else:
                S.check_writer(sid)
            if S.signature(t["path"]) != s["sig"]:
                raise ValueError("启动前日志变化，状态无法确认")
            claim = claim_path(sid, s["turn"])
            if claim.exists() and not reusable(sid, s):
                raise ValueError("该中断轮次已尝试")
            roots = resources(t, s, p)
            if not admit(p, sid, roots):
                return
            ticket = dict(
                batch=key,
                session=sid,
                roots=roots,
                run_id=uuid.uuid4().hex,
                worker_pid=os.getpid(),
                worker_identity=process_id(os.getpid()),
                transport=mode,
                cwd=t["cwd"],
                command="codex exec resume",
                turn=s["turn"],
                marker=marker,
                inode=s["sig"][0],
                offset=s["sig"][1],
                previous_starts=target.get("starts", 0),
                time=time.time(),
                state="reserved",
            )
            if mode == "daemon":
                ticket["server"] = identity
            # Session + registry locks serialize replacements. Never reuse an uncertain permit.
            atomic(claim, ticket)
            for k in ("stop_request", "stopped", "stopped_turn", "stop_note"):
                target.pop(k, None)
            target.update(
                inflight=ticket,
                attempts=target.get("attempts", 0) + 1,
                result="正在续跑",
                next_at=None,
            )
            try:
                save(p)
            except OSError as exc:
                atomic(claim, dict(ticket, state="not_started", errno=exc.errno))
                target.pop("inflight")
                target["attempts"] -= 1
                save(p)
                raise
            ctx["stage"] = "spawn"
            try:
                proc = sp.Popen(
                    cmd,
                    cwd=t["cwd"],
                    stdin=sp.PIPE,
                    stdout=sp.DEVNULL,
                    stderr=sp.DEVNULL,
                    start_new_session=True,
                    close_fds=True,
                )
            except OSError as exc:
                atomic(claim, dict(ticket, state="not_started", errno=exc.errno))
                target.pop("inflight")
                save(p)
                raise
            p["round"] += 1
            ctx.update(stage="started_write", started=True, proc=proc)
            # On monitor/write errors, retain resource locks until the child exits.
            cleanup.enter_context(proc)
            start = time.time()
            record = dict(ticket, state="started", start=start, pid=proc.pid)
            try:
                record["identity"] = process_id(proc.pid)
                record.update(
                    pgid=os.getpgid(proc.pid),
                    boot_id=BOOT,
                    cgroup=Path("/proc", str(proc.pid), "cgroup").read_text().strip(),
                    executable=os.readlink("/proc/%d/exe" % proc.pid),
                )
                atomic(claim, record)
                target.update(starts=ticket["previous_starts"] + 1, last_start=start)
                target.pop("retry_since", None)
                save(p)
                detail(
                    p,
                    sid,
                    "发起恢复",
                    run_id=ticket["run_id"],
                    worker_pid=os.getpid(),
                    transport=mode,
                    turn=s["turn"],
                    child_pid=proc.pid,
                )
            except Exception as exc:
                report(p, sid, exc, ctx["stage"], True)
        ctx["stage"] = "monitor"
        try:
            with proc.stdin:
                proc.stdin.write(prompt.encode())
        except OSError as exc:
            report(p, sid, exc, "stdin", True)
        offset = s["sig"][1]
        decision = False
        handled = False
        while proc.poll() is None:
            current = load(key)["targets"][sid]
            if not handled and current.get("stop_request") == ticket["run_id"]:
                handled = True
                try:
                    tid = interrupt(t, s, mode, proc, marker, p, ticket["run_id"])
                except Exception as exc:
                    if proc.poll() is not None:
                        break
                    with locked("registry"):
                        q = load(key)
                        note = "归属待核验 · 可能有前台计算或轮次未确认，已保留进程"
                        q["targets"][sid].update(result=note, stop_note=note)
                        save(q)
                        detail(
                            q,
                            sid,
                            "安全保留进程",
                            run_id=ticket["run_id"],
                            reason=type(exc).__name__,
                        )
                    continue
                if tid:
                    atomic(
                        claim,
                        dict(
                            record, state="exited", rc=proc.returncode, stopped_turn=tid
                        ),
                    )
                    return stopped(key, sid, tid, proc.returncode, S.snapshot(t))
                break
            if not decision:
                try:
                    offset, decision = decision_events(t["path"], offset)
                except (OSError, ValueError, AttributeError) as exc:
                    report(p, sid, exc, "decision_monitor", True)
                    decision = True
                if (
                    decision
                    and not current.get("stop_request")
                    and not current.get("cancelled")
                ):
                    with locked("registry"):
                        q = load(key)
                        if q["targets"][sid].get("cancelled") or q["targets"][sid].get(
                            "stop_request"
                        ):
                            continue
                        q["targets"][sid]["result"] = "等待用户决策 · 不再自动重试"
                        save(q)
                        detail(q, sid, "等待用户决策")
            time.sleep(0.25)
        ctx["stage"] = "verify"
        atomic(claim, dict(record, state="exited", rc=proc.returncode))
        detail(load(key), sid, "客户端退出", exit_code=proc.returncode)
        reconcile(key, sid, decision)


def overlap(a, b):
    return any(os.path.commonpath((x, y)) in (x, y) for x in a for y in b)


def eligible(t, prior):
    return (
        t["pending"]
        and not t.get("cancelled")
        and not t.get("inflight")
        and t.get("generation", 0) == prior.get("generation", 0)
    )


def inspect_target(key, sid):
    with locked("registry"):
        p = load(key)
        tg = p["targets"][sid]
        if not eligible(tg, tg) or remaining(tg) > 0:
            return
        generation = tg.get("generation", 0)
        tg.update(
            checks=tg.get("checks", 0) + 1,
            checked=time.time(),
            scheduled=tg["next_at"],
            result="正在检查",
        )
        save(p)
        detail(p, sid, "检查会话")
    try:
        t = S.catalog()[sid]
        s = S.snapshot(t)
        state = s["state"]
        if (
            not any(tg.get(k) for k in ("baseline", "baseline_turn", "expected_turn"))
            and (s.get("event_time") or 0) > p["created"]
        ):
            return outcome(
                key, sid, "状态无法确认 · 旧计划之后有新活动", generation=generation
            )
        change = takeover(tg, s)
        if change == "stale":
            return outcome(
                key, sid, "状态无法确认 · 历史基线失效", generation=generation
            )
        if change == "manual":
            return handover(key, sid, s, generation)
        if s.get("decision"):
            return outcome(
                key,
                sid,
                "等待用户决策 · "
                + ("等待授权" if s["decision"] == "approval" else "等待用户提供信息"),
                generation=generation,
            )
        if not allowed_state(tg, s):
            why = {
                "completed": "已跳过 · 本轮正常结束",
                "running": "已跳过 · 正在运行或等待用户",
                "aborted": "用户已取消 · 跳过",
                "unknown": "状态无法确认 · 跳过",
                "error": "其他异常 · " + s.get("reason", "非额度错误"),
            }[state]
            return outcome(key, sid, why, generation=generation)
        if tg.get("retry_since") and time.time() >= tg["retry_since"] + retry_limit():
            return outcome(
                key,
                sid,
                "续跑失败 · 资源等待超时 · " + tg.get("last_error", ""),
                generation=generation,
            )
        if tg.get("expected_turn") and tg["expected_turn"] != s["turn"]:
            return outcome(key, sid, "已跳过 · 后续轮次变化", generation=generation)
        if s.get("weekly") and not s.get("reset"):
            return outcome(
                key, sid, "状态无法确认 · 周额度恢复时间未知", generation=generation
            )
        # Fixed/manual modes perform the check at exactly the selected time.
        # A still exhausted account blocks the request, not the check.
        buf = p["buffer"] if p["kind"] == "auto" or tg.get("starts") else 0
        individual = math.ceil(s["reset"] + buf) if s["reset"] else 0
        with locked("registry"):
            p = load(key)
            tg = p["targets"][sid]
            if not eligible(tg, {"generation": generation}):
                return
            shared = barrier(s["scope"])
            floor = max(shared, individual)
            tg.setdefault("first_limited_at", s["limited_at"])
            tg.update(
                reported_reset=s.get("reported_reset") or s["reset"],
                weekly=s.get("weekly", False),
                expected_turn=s["turn"],
                reset=s["reset"],
                reset_source=s["reset_source"],
                scope=s["scope"],
                exhausted=s["limited_at"],
            )
            if floor > time.time():
                clear_queue(tg)
                tg.update(
                    next_at=floor,
                    result="等待额度恢复 · "
                    + (
                        "等待共享额度"
                        if shared > individual
                        else "周额度限制" if s.get("weekly") else "额度刷新等待"
                    ),
                    not_before=0,
                )
            else:
                tg["result"] = "等待并行空位"
            save(p)
            detail(p, sid, "判定额度中断")
            if tg["result"] == "等待并行空位":
                return dict(s, generation=generation), resources(t, s, p)
    except Exception as e:
        failure(key, sid, e, "inspect", generation=generation)


def guarded_launch(key, sid, s):
    ctx = dict(stage="reserve", started=False)
    try:
        launch(key, sid, s, ctx)
    except Exception as exc:
        if ctx["started"]:
            current = load(key)
            report(current, sid, exc, ctx["stage"], True)
            if not current["targets"][sid].get("inflight"):
                return
            try:
                return reconcile(key, sid)
            except Exception as check:
                return failure(key, sid, check, "verify", True)
        if isinstance(exc, ValueError) and ctx["stage"] in (
            "transport",
            "permit",
            "recheck",
        ):
            try:
                updated = S.snapshot(S.catalog()[sid])
                if takeover(load(key)["targets"][sid], updated) == "manual":
                    return handover(key, sid, updated, s.get("generation", 0))
            except (ValueError, KeyError, OSError):
                pass
        failure(key, sid, exc, ctx["stage"], generation=s.get("generation", 0))


def observe_orphan(key, sid, identity):
    # Lost parentage forbids signalling. Observe the exact original process.
    while process_id(identity[1]) == identity:
        time.sleep(2)
    try:
        reconcile(key, sid)
    except Exception as exc:
        failure(key, sid, exc, "reconcile", None)


def worker(key):
    with contextlib.ExitStack() as locks:
        try:
            locks.enter_context(locked("batch-" + key, False))
        except BlockingIOError as exc:
            with locked("registry"):
                p = load(key)
                if p["status"] != "等待中" or p["due"] > time.time():
                    report(p, None, exc, "batch_lock", None)
                    return
                p["due"] = math.ceil(time.time() + 5)
                save(p)
                event(p, "重复唤醒等待批次锁", stage="batch_lock")
                arm(p)
            return
        p = load(key)
        if p["status"] not in ACTIVE:
            with locked("registry"):
                if load(key)["status"] not in ACTIVE:
                    disarm(p)
            return
        observers = {}
        for sid, t in p["targets"].items():
            if t.get("inflight") and t["pending"]:
                rec = run_record(sid, t)
                if live_pid(sid, t):
                    with locked("registry"):
                        q = load(key)
                        q["targets"][sid].update(
                            orphan=True, result="归属待核验 · 原 worker 已退出，仅监测"
                        )
                        save(q)
                    observers[sid] = (rec["identity"], rec.get("roots", [t["cwd"]]))
                    continue
                try:
                    reconcile(key, sid)
                except Exception as exc:
                    failure(key, sid, exc, "reconcile", None)
        with locked("registry"):
            p = load(key)
            if p["status"] not in ACTIVE:
                return
            p.pop("batch_wait", None)
            p.pop("batch_retries", None)
            event(p, "系统唤醒", due=p["due"])
            delays = [
                remaining(t)
                for t in p["targets"].values()
                if t["pending"] and t.get("next_at")
            ]
            if p["status"] == "等待中" and delays and min(delays) > 0:
                p["due"] = math.ceil(time.time() + max(2, min(delays)))
                save(p)
                arm(p)
                return
            if p["status"] == "运行中":
                event(p, "恢复中断的调度")
            if p["status"] in ("等待中", "运行中"):
                p.update(status="运行中", actual=time.time(), scheduler=2)
                save(p)
        running = {}
        ready = {}
        with futures.ThreadPoolExecutor(max_workers=p["parallel"]) as pool:
            for sid, (identity, roots) in observers.items():
                running[sid] = (pool.submit(observe_orphan, key, sid, identity), roots)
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
                for sid in list(ready):
                    if not eligible(p["targets"][sid], ready[sid][0]):
                        del ready[sid]
                for sid, t in sorted(
                    waiting,
                    key=lambda item: item[1].get(
                        "waiting_since", item[1]["next_at"] or 0
                    ),
                ):
                    delay = remaining(t)
                    if delay > 0:
                        continue
                    data = inspect_target(key, sid)
                    if data:
                        ready[sid] = data
                # Do not start competing preparation threads beyond the whole
                # machine's capacity. Keep the local ready order when jobs > cap.
                capacity = global_limit()
                for sid, (s, roots) in list(ready.items()):
                    if len(running) >= min(capacity, p["parallel"]) or any(
                        overlap(roots, r) for _, r in running.values()
                    ):
                        with locked("registry"):
                            q = load(key)
                            t = q["targets"][sid]
                            if eligible(t, s):
                                if len(running) >= p["parallel"]:
                                    why = "batch"
                                elif len(running) >= capacity:
                                    why = "global"
                                else:
                                    why = "output_lock" if q["outputs"] else "dir_lock"
                                if (
                                    t.get("waiting_for") == why
                                    and t["result"] == WAIT_LABELS[why]
                                ):
                                    continue
                                t.update(result=WAIT_LABELS[why], waiting_for=why)
                                t.setdefault("waiting_since", time.time())
                                t.pop("queue_at", None)
                                save(q)
                        continue
                    running[sid] = (pool.submit(guarded_launch, key, sid, s), roots)
                    del ready[sid]
                if running:
                    # Bound sleep to notice a restore from another process.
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
                        timeout=min([3, *pending]),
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
                p["status"] = display_state(p) if p["status"] == "运行中" else "已取消"
                save(p)
                event(p, p["status"])
                disarm(p)


if __name__ == "__main__":
    key = sys.argv[1]
    try:
        worker(key)
    except Exception as exc:
        # Let the user service restart the worker without resetting permits.
        try:
            p = load(key)
            report(p, None, exc, "worker", None, math.ceil(time.time() + 15))
        except Exception:
            print(
                "worker",
                key,
                os.getpid(),
                type(exc).__name__,
                summary(exc),
                file=sys.stderr,
            )
        sys.exit(1)
