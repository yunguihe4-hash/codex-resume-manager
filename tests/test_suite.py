"""Self-contained tests. Stage a sandbox copy before importing any manager code."""

import os, sys, uuid, shutil, sqlite3, datetime as dt, json, time, subprocess as sp
from pathlib import Path

os.umask(0o077)
src = Path(__file__).resolve().parent
if sys.argv[1:] in (
    [],
    ["--gui"],
    ["--faults"],
    ["--timers"],
    ["--matrix"],
    ["--live"],
    ["--unattended"],
):
    import tempfile

    lab = Path(tempfile.mkdtemp(prefix="lab-"))
    for name in (
        "sessions.py",
        "runtime.py",
        "watch.py",
        "engine.py",
        "prompt.txt",
        "gui.py",
    ):
        shutil.copy(src.parent / "src" / name, lab / name)
    for name in (
        "fake.py",
        "test_suite.py",
        "test_faults.py",
        "test_matrix.py",
        "test_unattended.py",
        "live_gui.py",
    ):
        shutil.copy(src / name, lab / name)
    shutil.copy(src.parent / "assets/icon.svg", lab / "icon.svg")
    (lab / "config.json").write_text('{"global_parallel":4}')
    (lab / "mock-only").touch()
    print("LAB", lab, flush=True)
    os.execv(
        "/usr/bin/python3",
        [
            "/usr/bin/python3",
            "-B",
            str(lab / "test_suite.py"),
            "--isolated",
            *sys.argv[1:],
        ],
    )
assert (src / "mock-only").exists() and src.name.startswith("lab-")
import sessions as S, engine as E

assert S.TEST and S.HOME == src / "fake-home" and E.PREFIX == "cr-sim-"
(S.HOME / "sessions").mkdir(parents=True)
db = sqlite3.connect(S.HOME / "state_5.sqlite")
db.execute(
    """create table threads(id,name,title,cwd,rollout_path,source,model,reasoning_effort,
 approval_mode,sandbox_policy,updated_at_ms,updated_at,archived,thread_source,agent_path,attached_thread_parent_id)"""
)
fixtures = {}


def add(name, project, state, finish=1, delay=0.15, steps=(), scope=None):
    sid = str(uuid.uuid4())
    scope = scope or sid
    path = S.HOME / "sessions" / ("rollout-" + sid + ".jsonl")
    cwd = src / "projects" / project
    cwd.mkdir(parents=True, exist_ok=True)
    stamp = time.time() - 100 - len(fixtures)
    sub = state == "sub"
    db.execute(
        "insert into threads values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            sid,
            name,
            name,
            str(cwd),
            str(path),
            "exec",
            "fake-model",
            "high",
            "never",
            "{}",
            int(stamp * 1000),
            int(stamp),
            0,
            "user",
            None,
            None,
        ),
    )
    tid = str(uuid.uuid4())

    def row(typ, **p):
        return (
            json.dumps(
                dict(
                    type=typ,
                    timestamp=dt.datetime.fromtimestamp(
                        stamp, dt.timezone.utc
                    ).isoformat(),
                    payload=p,
                )
            )
            + "\n"
        )

    content = row("session_meta", id=sid, source={"subagent": {}} if sub else "exec")
    content += row("event_msg", type="task_started", turn_id=tid)
    if state == "aborted":
        content += row("event_msg", type="turn_aborted", turn_id=tid)
    if state in ("completed", "quota", "other", "future"):
        error = (
            {"codex_error_info": "usage_limit_exceeded", "limit_id": scope}
            if state in ("quota", "future")
            else ({"code": "rate_limit_exceeded"} if state == "other" else None)
        )
        if state == "future":
            error["resets_at"] = int(time.time()) + 18000
        content += row(
            "event_msg",
            type="task_complete",
            turn_id=tid,
            error=error,
            last_agent_message="usage limit exceeded",
        )
        content += row(
            "event_msg",
            type="item_completed",
            turn_id=str(uuid.uuid4()),
            item={"type": "CommandExecution"},
        )
    if state == "unknown":
        content += '{"torn"'
    path.write_text(content)
    fixtures[sid] = dict(
        cwd=str(cwd),
        rollout_path=str(path),
        steps=steps,
        scope=scope,
        sleep=delay,
        name=name,
    )
    return sid


a = add(
    "模拟循环", "alpha", "quota", steps=[] if "--gui" in sys.argv else ["unknown", 5, 5]
)
b = add("已结束", "alpha", "completed")
c = add("长任务", "beta", "quota", delay=31)
d = add("运行中", "gamma", "running")
e = add("模拟取消", "delta", "quota")
f = add("手动中止", "epsilon", "aborted")
g = add("其他错误", "zeta", "other")
h = add("残缺日志", "eta", "unknown")
i = add("模拟刷新保护", "theta", "future")
j = add("共享额度 A", "shared-a", "quota", steps=[8], scope="common")
k = add("共享额度 B", "shared-b", "quota", scope="common")
l = add("共享输出 A", "shared", "quota", delay=1.5)
m = add("共享输出 B", "shared", "quota", delay=0.8)
n = add("周额度", "week", "quota", steps=["week"])
o = add("网络错误", "net", "quota", steps=["network"])
r = add("等待决策", "request", "quota", steps=["decision"])
u = add("授权失败", "login", "quota", steps=["authorization"])
v = add("中止", "aborted", "quota", steps=["abort"])
sub = add("子线程", "sub", "sub")
if any(
    x in sys.argv
    for x in ("--faults", "--timers", "--matrix", "--live", "--unattended")
):
    cases = [
        add("case " + str(z), "case" + str(z), "quota", delay=0.04) for z in range(56)
    ]
db.commit()
db.close()
(src / "fixtures.json").write_text(json.dumps(fixtures, ensure_ascii=False))


def ok(test, description):
    print(("PASS" if test else "FAIL"), description, flush=True)
    assert test, description


if any(
    x in sys.argv
    for x in ("--faults", "--timers", "--matrix", "--live", "--unattended")
):
    if "--unattended" in sys.argv:
        import test_unattended

        test_unattended.run(src, fixtures, cases)
        sys.exit()
    if "--matrix" in sys.argv or "--live" in sys.argv:
        import test_matrix

        test_matrix.run(src, fixtures, cases, "--live" in sys.argv)
        sys.exit()
    import test_faults

    test_faults.run(src, fixtures, cases, "--timers" in sys.argv)
    sys.exit()
items = S.history()
by = {t["id"]: t for t in items}
ok(sub not in by and len(items) == 18, "排除子 Agent")
ok([x["id"] for x in S.select(items, "sessions", 3)] == [a, b, c], "最近 N 会话")
ok([x["id"] for x in S.select(items, "projects", 2)] == [a, b, c], "同目录归为一个项目")
ok(
    S.select(items, "ids", ids=b + "，" + a + " " + a) == [by[b], by[a]],
    "多 UUID 与去重",
)
ok(
    E.hours(5)
    == E.hours(S.CFG["wait_hours"])
    == E.hours(S.CFG["fallback_hours"])
    == 18000,
    "05 5 小时等于 18000 秒",
)


def plan(ids, **kw):
    return E.proposal([by[x] for x in ids], **kw)


now = int(time.time())
auto = plan([i, a], now=now, kind="auto", fallback=999, wait=77, buffer=123)
ok(
    auto["targets"][i]["next_at"] == by[i]["reset"] + 123
    and auto["targets"][a]["next_at"] == now + 999
    and auto["due"] == now + 999,
    "09 10 各自预览、备用无缓冲",
)
manual = plan([i], kind="manual", manual=now + 200, now=now, buffer=360)
ok(
    manual["due"] == now + 200 and manual["targets"][i]["warning"],
    "手动检查不叠加缓冲并预警",
)
ok(plan([i], wait=88, now=now)["due"] == now + 88, "固定等待独立于刷新")
ok(
    plan([i], parallel=9)["parallel"] == 1
    and plan([a, b], parallel=8)["parallel"] == 2,
    "并发上限",
)
try:
    plan([i], kind="manual", manual=now - 5)
except ValueError:
    ok(True, "过去时间拒绝")
else:
    raise AssertionError()
for when in (
    "2026-12-31 23:59",
    "2027-01-01 00:00",
    "2028-02-29 00:01",
    "2026-11-01 01:30",
):
    ok(
        S.fmt(S.local_epoch(dt.datetime.fromisoformat(when))) == when + ":00",
        "02 " + when,
    )
from zoneinfo import ZoneInfo

prior = S.TZ
S.TZ = ZoneInfo("America/New_York")
try:
    S.local_epoch(dt.datetime.fromisoformat("2026-03-08 02:15"))
except ValueError:
    ok(True, "拒绝夏令时缺失时间")
else:
    raise AssertionError()
S.TZ = prior
for bad in [now - 60, now, now + 400 * 86400, "bogus", float("nan")]:
    info = S.quota_info({"resets_at": bad}, now, {})
    info["limited_at"] = now
    ok(
        not info["reset"]
        and E.recovery(info, plan([a]), now)[0]
        == now + (60 if bad in (now, now - 60) else 18000)
        and E.recovery(info, plan([a], fallback=4), now)[0]
        == (now + 60 if bad in (now, now - 60) else 0),
        "15 过期或异常保护 " + str(bad),
    )
ok(
    E.recovery(
        {"limited_at": now, "reset": now + 5}, plan([a], fallback=900), now, now + 5
    )[0]
    == now + 5 + 300,
    "15 同一未来刷新时间保留延迟",
)
ok(
    E.recovery({"limited_at": now, "weekly": True}, plan([a]), now)[0] == 0,
    "14 周额度无日期停止",
)
ok(
    E.overlap(["/tmp/mock/out"], ["/tmp/mock/out/a"])
    and not E.overlap(["/tmp/mock"], ["/tmp/mock2"]),
    "13 目录与共享输出冲突识别",
)


def calls():
    file = src / "calls.jsonl"
    return (
        [json.loads(x) for x in file.read_text().splitlines()] if file.exists() else []
    )


def log(p):
    return [
        json.loads(x) for x in (E.LOG / (p["id"] + ".jsonl")).read_text().splitlines()
    ]


def target(p, sid):
    return E.load(p["id"])["targets"][sid]


flag = src / "decision.jsonl"
flag.write_text(
    json.dumps({"type": "event_msg", "payload": {"type": "request_user_input"}}) + "\n"
)
ok(E.decision_events(flag, 0)[1], "本地被动检测等待用户决策事件")
if "--gui" in sys.argv:
    if os.environ.get("CR_NESTED") == os.environ.get("DISPLAY") and os.environ.get(
        "CR_NESTED"
    ):
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = (
            "unix:path=/run/user/" + str(os.getuid()) + "/bus"
        )
    import live_gui

    live_gui.smoke(items)
    sys.exit()
loop = plan(
    [a, c, b, d, f, g, h, l, m, n, o, r, u, v],
    loop=True,
    wait=9,
    fallback=6,
    buffer=2,
    parallel=5,
)
once = plan([j, k], wait=9, parallel=1, buffer=0)
cancel = plan([e], wait=9)
# The isolated single-shot queue is deliberately exercised separately from the long job.
try:
    E.create(loop)
    due = loop["due"]
    timer = (E.UNITS / (E.PREFIX + loop["id"] + ".timer")).read_text()
    ok(
        time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(due)) in timer
        and E.load(loop["id"])["due"] == due
        and due == __import__("math").ceil(loop["created"] + 9),
        "04 后台 timer 与预览公式一致",
    )
    try:
        E.create(plan([a], wait=30))
    except ValueError:
        ok(True, "跨批次冲突阻止")
    else:
        raise AssertionError()
    E.worker(loop["id"])
    ok(not calls() and E.load(loop["id"])["round"] == 0, "06 强制提前唤醒拦截")
    E.create(cancel)
    E.cancel(cancel["id"])
    end = time.time() + 62
    while time.time() < end:
        if (
            E.load(loop["id"])["status"] == "等待中"
            and target(loop, n)["starts"]
            and not target(loop, c)["pending"]
        ):
            break
        time.sleep(0.4)
    print(
        "targets",
        [
            (fixtures[s]["name"], t["count"], t["result"], t["next_at"])
            for s, t in E.load(loop["id"])["targets"].items()
        ],
        flush=True,
    )
    starts = [x for x in calls() if x["stage"] == "start"]
    ids = [x["sid"] for x in starts]
    ok(all(x["time"] >= due for x in starts), "06 systemd 短时定时器未提前调用")
    ok(
        ids.count(a) == 4
        and len(
            [x for x in log(loop) if x["event"] == "再次额度耗尽" and x["sid"] == a]
        )
        == 3,
        "08 连续三轮额度中断并恢复",
    )
    limits = [x for x in log(loop) if x["event"] == "再次额度耗尽" and x["sid"] == a]
    import math

    ok(
        all(x["next_at"] == math.ceil(x["reset"] + 2) for x in [limits[1], limits[2]]),
        "09 新额度刷新时间优先",
    )
    ok(
        limits[0]["next_at"] == math.ceil(limits[0]["exhausted"] + 6),
        "10 从本轮中断起算备用等待",
    )
    ok(
        ids.count(c) == 1
        and max(x["time"] for x in starts if x["sid"] == a)
        < max(x["time"] for x in calls() if x["sid"] == c),
        "11 运行中不重复，其他会话独立恢复",
    )
    ok(
        not any(s in ids for s in (b, d, e, f, g, h))
        and not target(loop, a)["pending"]
        and target(loop, a)["result"] == "本轮正常结束",
        "12 正常结束永久退出、其他状态跳过",
    )
    ok(
        [x["stage"] for x in calls() if x["sid"] in (l, m)]
        == ["start", "exit", "start", "exit"]
        and abs(
            next(x["time"] for x in starts if x["sid"] == a)
            - next(x["time"] for x in starts if x["sid"] == c)
        )
        < 2,
        "13 并行与目录互斥",
    )
    ok(
        target(loop, n)["next_at"] > time.time() + 600000
        and target(loop, n)["reset_source"] == "周额度窗口",
        "14 周额度延迟至实际窗口",
    )
    ok(
        all(not target(loop, s)["pending"] and ids.count(s) == 1 for s in (o, r, u, v)),
        "非额度异常与用户决策不重试",
    )
    ok(e not in ids and E.load(cancel["id"])["status"] == "已取消", "17 手动取消")
    E.cancel(loop["id"])
    E.create(once)
    deadline = time.time() + 32
    while E.load(once["id"])["status"] in E.ACTIVE and time.time() < deadline:
        time.sleep(0.35)
    ok(
        target(once, j)["count"] == 1
        and not target(once, j)["pending"]
        and target(once, j)["starts"] == 2
        and E.load(once["id"])["status"] == "续跑成功",
        "07 单次再次遇限保留机会，成功后结束",
    )
    ok(
        target(once, k)["count"] == 1
        and target(once, k)["last_start"] >= target(once, j)["reset"],
        "13 共享额度保护排队任务",
    )
    for p in [loop, once]:
        for x in log(p):
            if x["event"] == "发起恢复":
                print(
                    "TIMING",
                    fixtures[x["sid"]]["name"],
                    x["scheduled"],
                    x["called"],
                    round(x["called"] - x["scheduled"], 3),
                )
                assert x["called"] >= x["scheduled"]
finally:
    for p in E.plans():
        if p["status"] in E.ACTIVE:
            E.cancel(p["id"], True)
