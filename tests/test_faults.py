"""Isolated fault injection. Invoked by test_suite.py --faults or --timers."""

import contextlib, json, os, time, subprocess as sp, sys, errno, threading
from pathlib import Path
from unittest.mock import patch
import engine as E, sessions as S


@contextlib.contextmanager
def busy(path):
    code = """import fcntl,sys
with open(sys.argv[1],'a') as f:
 fcntl.flock(f,fcntl.LOCK_EX)
 print('locked',flush=True)
 sys.stdin.read()
"""
    with sp.Popen(
        ["/usr/bin/python3", "-c", code, str(path)], stdin=sp.PIPE, stdout=sp.PIPE
    ) as owner:
        assert owner.stdout.readline() == b"locked\n"
        try:
            yield owner.pid
        finally:
            owner.stdin.close()


def run(root, fixtures, cases, timers):
    assert S.TEST and E.PREFIX == "cr-sim-" and S.HOME == root / "fake-home"
    writers = S.HOME / "thread-writer-locks"
    writers.mkdir()

    def writer(sid):
        return writers / (sid + ".lock")

    def configure(sid, **opts):
        fixtures[sid].update(opts)
        (root / "fixtures.json").write_text(json.dumps(fixtures))

    def new(sid, loop=False, wait=1):
        return E.proposal(
            [
                dict(
                    S.catalog()[sid],
                    **{
                        k: v
                        for k, v in S.snapshot(S.catalog()[sid]).items()
                        if k in ("turn", "state", "reset")
                    },
                )
            ],
            wait=wait,
            buffer=0,
            loop=loop,
        )

    def read(p):
        return E.load(p["id"])

    def t(p):
        return next(iter(read(p)["targets"].values()))

    def events(p):
        return list(
            map(json.loads, (E.LOG / (p["id"] + ".jsonl")).read_text().splitlines())
        )

    def check(test, desc):
        print("PASS" if test else "FAIL", desc, flush=True)
        assert test, desc

    def count(sid):
        c = root / (sid + ".count")
        return int(c.read_text()) if c.exists() else 0

    def wait_for(fn, secs=35):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if fn():
                return
            time.sleep(0.12)
        raise AssertionError("timeout")

    if timers:
        sid = cases[0]
        p = new(sid, wait=4)
        try:
            with busy(writer(sid)) as pid:
                E.create(p)
                wait_for(
                    lambda: t(p).get("waiting_for") == "codex_writer_lock"
                    and read(p)["status"] == "等待中"
                )
                wait_for(
                    lambda: any(
                        x["event"] == "定时器就绪"
                        and x["round"] == 0
                        and x["due"] > p["due"]
                        for x in events(p)
                    )
                )
                check(
                    t(p)["attempts"] == 0
                    and any(x.get("holder_pid") == pid for x in events(p)),
                    "真实用户定时器重设，外部写锁 PID 正确",
                )
                watcher = sp.Popen(
                    ["/usr/bin/python3", "-B", str(root / "watch.py"), p["id"], sid]
                )
                time.sleep(0.35)
            assert watcher.wait(timeout=8) == 0
            wait_for(lambda: read(p)["status"] == "续跑成功")
            check(
                any(x["event"] == "会话事件提前复查" for x in events(p)),
                "真实进程退出触发事件复查",
            )
            check(t(p)["count"] == count(sid) == 1, "锁释放后 systemd 自动唤醒一次")
            sid = cases[1]
            p = new(sid, wait=4)
            with E.locked("registry-test"):
                E.create(p)
            # Kill only our isolated worker, before a launch permit is issued.
            unit = E.PREFIX + p["id"] + ".service"
            with E.locked("registry"):
                wait_for(
                    lambda: E.ctl("show", unit, "-p", "MainPID", "--value")
                    not in ("0", "")
                )
                pid = int(E.ctl("show", unit, "-p", "MainPID", "--value"))
                assert (
                    pid > 1
                    and str(root / "engine.py").encode()
                    in Path("/proc", str(pid), "cmdline").read_bytes()
                )
                os.kill(pid, 9)
            wait_for(lambda: read(p)["status"] == "续跑成功")
            check(
                t(p)["count"] == count(sid) == 1,
                "SIGKILL 后 systemd 自动重启，执行一次",
            )
        finally:
            for q in E.plans():
                if q["status"] in E.ACTIVE:
                    E.cancel(q["id"], True)
        return

    # No systemd operations below. Drive deadlines explicitly with a local virtual clock.
    now = [1798542070]
    wakes = {}
    E.arm = lambda p: wakes.update({p["id"]: p["due"]})
    E.disarm = lambda p: wakes.pop(p["id"], None)
    E.time = type(
        "Clock",
        (),
        dict(
            time=lambda: now[0],
            sleep=time.sleep,
            clock_gettime=lambda _: now[0],
            CLOCK_BOOTTIME=0,
        ),
    )

    def plan(sid, loop=False):
        p = new(sid, loop)
        E.create(p)
        return p

    def tick(p):
        now[0] = max(now[0], wakes[p["id"]])
        E.worker(p["id"])

    def append(sid, kind, turn, **kw):
        with Path(fixtures[sid]["rollout_path"]).open("a") as f:
            print(
                json.dumps(
                    dict(
                        timestamp="2026-12-29T08:13:56+00:00",
                        type="event_msg",
                        payload=dict(type=kind, turn_id=turn, **kw),
                    )
                ),
                file=f,
            )

    sid = cases[0]
    path = Path(fixtures[sid]["rollout_path"])
    rows = list(map(json.loads, path.read_text().splitlines()))
    for row in rows:
        row["timestamp"] = "2026-12-29T08:13:56+00:00"
        if row["payload"].get("error"):
            row["payload"]["error"]["resets_at"] = 1798543807
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    p = E.proposal([S.catalog()[sid]], kind="manual", manual=1798543200, buffer=0)
    E.create(p)
    tick(p)
    check(t(p)["next_at"] == 1798543807 and count(sid) == 0, "06:20 等待额度刷新")
    with busy(writer(sid)) as pid:
        tick(p)
        row = events(p)[-1]
        check(
            row["stage"] == "codex_writer_lock"
            and row["event"] == "正常排队"
            and row["holder_pid"] == pid
            and not row["retries"]
            and row["next_at"] == 1798543812
            and not count(sid),
            "06:30:07 外部交互写锁，5 秒后复查",
        )
    tick(p)
    E.worker(p["id"])
    check(
        read(p)["status"] == "续跑成功"
        and [
            t(p)[k]
            for k in ("checks", "retries", "attempts", "starts", "count", "successes")
        ]
        == [3, 0, 1, 1, 1, 1]
        and count(sid) == 1,
        "06:30:12 有效续跑恰好一次，重复唤醒无效",
    )
    (root / "replay.jsonl").write_text((E.LOG / (p["id"] + ".jsonl")).read_text())
    now[0] = int(time.time())
    for sid, name in [
        (cases[1], "session-" + cases[1]),
        (cases[2], "session-" + cases[2]),
    ]:
        p = plan(sid)
        with busy(E.LOCKS / name) as pid:
            tick(p)
            check(
                t(p)["retries"] == 0
                and not count(sid)
                and events(p)[-1]["holder_pid"] == pid,
                name + " 外部锁竞争",
            )
        tick(p)
        check(count(sid) == t(p)["count"] == 1, "释放后继续")
    sid = cases[3]
    p = plan(sid)
    q = new(sid)
    try:
        E.create(q)
    except ValueError:
        check(True, "注册冲突拦截")
    else:
        raise AssertionError()
    q["targets"][sid].update(next_at=p["due"], not_before=0)
    E.save(q)
    now[0] = p["due"]
    with E.futures.ThreadPoolExecutor(2) as pool:
        list(pool.map(E.worker, [p["id"], q["id"]]))
    for batch in (p, q):
        if t(batch)["pending"]:
            tick(batch)
    check(
        count(sid) == 1 and t(p)["count"] + t(q)["count"] == 1,
        "已存在的双批次并发唤醒，仅一个子进程",
    )
    sid = cases[4]
    p = plan(sid)
    with patch.object(sp, "Popen", side_effect=BlockingIOError(11, "private-body")):
        tick(p)
    check(
        t(p)["attempts"] == 1
        and t(p)["starts"] == 0
        and t(p)["pending"]
        and "private-body" not in str(events(p)),
        "Popen EAGAIN，不泄露异常正文",
    )
    tick(p)
    check(
        t(p)["attempts"] == 2 and t(p)["starts"] == t(p)["count"] == 1,
        "失败凭据可安全重试",
    )
    sid = cases[5]
    p = plan(sid)
    with busy(writer(sid)):
        tick(p)
        now[0] += 3600
        tick(p)
        check(
            t(p)["pending"] and not t(p)["retries"] and not count(sid),
            "一小时写锁等待不消耗异常次数或失败",
        )
    tick(p)
    check(count(sid) == 1, "长期占用释放后正常执行")
    sid = cases[6]
    p = plan(sid)
    with busy(writer(sid)):
        tick(p)
    E.cancel(p["id"])
    E.worker(p["id"])
    check(not count(sid) and read(p)["status"] == "已取消", "等待时取消")
    sid = cases[7]
    p = plan(sid)
    orig = E.save
    injected = []

    def flaky(q):
        if q["targets"][sid].get("starts") and not injected:
            injected.append(1)
            raise OSError(errno.EIO, "private-body")
        orig(q)

    with patch.object(E, "save", flaky):
        tick(p)
    check(
        injected
        and t(p)["successes"] == t(p)["count"] == count(sid) == 1
        and any(
            x.get("stage") == "started_write" and x["child_started"] for x in events(p)
        ),
        "启动后写回失败，凭据和新事件核验成功",
    )
    sid = cases[8]
    p = plan(sid)
    with busy(writer(sid)):
        tick(p)
    tid = str(E.uuid.uuid4())
    append(sid, "task_started", tid)
    append(sid, "task_complete", tid, error={"code": "usage_limit_exceeded"})
    tick(p)
    check(
        not count(sid) and read(p)["status"] == "无需续跑",
        "人工继续后即使再次耗尽也跳过",
    )
    sid = cases[9]
    p = plan(sid)
    with patch.object(
        sp, "Popen", side_effect=BlockingIOError(errno.EINVAL, "private-body")
    ):
        tick(p)
    check(not t(p)["pending"] and not t(p)["starts"], "非临时 errno 不重试")
    sid = cases[10]
    p = plan(sid)
    with patch.object(E, "command", return_value=["/usr/bin/true"]):
        tick(p)
    E.worker(p["id"])
    check(
        read(p)["status"] == "执行结果待核验"
        and t(p)["attempts"] == t(p)["starts"] == 1
        and not t(p)["count"],
        "退出码 0 无新增归属事件，不算成功且不重发",
    )
    now[0] = int(time.time())
    sid = cases[11]
    configure(sid, steps=[120], work=True)
    p = plan(sid)
    tick(p)
    check(
        not t(p)["pending"] and t(p)["count"] == 1 and not t(p)["successes"],
        "单次已执行工具后耗尽，避免重复工作",
    )
    sid = cases[12]
    configure(sid, steps=[120])
    p = plan(sid)
    tick(p)
    check(
        t(p)["pending"] and t(p)["starts"] == 1 and not t(p)["count"],
        "CLI 明确额度拒绝，保留有效次数",
    )
    tick(p)
    check(
        t(p)["count"] == t(p)["successes"] == 1 and t(p)["starts"] == 2,
        "新额度时间到后成功一次",
    )
    sid = cases[13]
    p = plan(sid)
    with busy(E.LOCKS / ("batch-" + p["id"])):
        tick(p)
    check(
        not count(sid) and events(p)[-1]["stage"] == "batch_lock",
        "批次锁挡住重复 worker",
    )
    tick(p)
    check(count(sid) == 1, "批次持有者恢复后只执行一次")
    sid = cases[14]
    p = plan(sid)
    with patch.object(E, "reconcile", side_effect=SystemExit(2)):
        try:
            tick(p)
        except SystemExit:
            pass
    check(t(p)["inflight"] and read(p)["status"] == "运行中", "模拟退出后凭据保留")
    E.worker(p["id"])
    check(count(sid) == t(p)["successes"] == 1, "worker 恢复核验完成事件，没有重新执行")
    sid = cases[15]
    p = plan(sid)
    import hashlib

    name = "dir-" + hashlib.sha256(fixtures[sid]["cwd"].encode()).hexdigest()
    with busy(E.LOCKS / name):
        tick(p)
    check(t(p)["result"].startswith("等待工作目录释放"), "工作目录锁冲突退避")
    tick(p)
    check(count(sid) == 1, "目录锁释放后恢复")
    sid = cases[16]
    p = plan(sid)
    with (
        patch.dict(E.CFG, retry_seconds=[2, 4], retry_max_seconds=7),
        patch.object(S, "transport", side_effect=OSError(errno.EMFILE, "test")),
    ):
        delays = []
        while t(p)["pending"]:
            tick(p)
            if t(p)["pending"]:
                delays.append(t(p)["next_at"] - now[0])
    check(
        delays == [2, 4, 1] and read(p)["status"] == "续跑失败", "可配置退避和截止时间"
    )
    sid = cases[17]
    p = plan(sid)
    with E.locked("session-" + sid):
        tick(p)
    check(
        events(p)[-1]["holder_pid"] == os.getpid(), "同进程重新打开同一锁文件确实冲突"
    )
    tick(p)
    check(count(sid) == 1, "解除后不重复")
    sid = cases[18]
    p = plan(sid)

    def reject(*a, **kw):
        raise OSError(errno.EMFILE, "redacted")

    with patch.object(S, "transport", reject):
        tick(p)
    check(t(p)["retries"] == 1 and not t(p)["attempts"], "执行前文件描述符不足")
    tick(p)
    check(count(sid) == 1, "资源恢复一次启动")
    sid = cases[19]
    p = plan(sid)
    with patch.object(S, "transport", side_effect=ValueError("守护进程报告运行中")):
        tick(p)
    check(not count(sid) and not t(p)["pending"], "守护进程活动轮次不启动")
    sid = cases[20]
    p = plan(sid)
    configure(sid, sleep=0.7)
    now[0] = wakes[p["id"]]
    with E.futures.ThreadPoolExecutor(1) as pool:
        job = pool.submit(E.worker, p["id"])
        wait_for(lambda: count(sid) == 1)
        claim = json.loads(E.claim_path(sid, t(p)["expected_turn"]).read_text())
        fds = Path("/proc", str(claim["pid"]), "fd")
        check(
            not any(str(E.LOCKS) in os.readlink(x) for x in fds.iterdir()),
            "子进程未继承管理器锁描述符",
        )
        E.worker(p["id"])
        job.result()
    check(count(sid) == 1, "重复 worker 不修改在途任务")
    ids = cases[21:23]
    p = E.proposal([S.catalog()[x] for x in ids], parallel=2, wait=1, buffer=0)
    E.create(p)
    with busy(E.LOCKS / "slot-0"), busy(E.LOCKS / "slot-1"), busy(E.LOCKS / "parallel"):
        tick(p)
    check(
        all(count(x) == 1 and not read(p)["targets"][x]["retries"] for x in ids),
        "不再依赖旧并行门锁和批次编号槽",
    )
    before = len(list(Path("/proc/self/fd").iterdir()))
    for _ in range(50):
        S.catalog()
        with E.locked("registry"):
            pass
    check(
        len(list(Path("/proc/self/fd").iterdir())) <= before,
        "50 次目录和锁检查无 FD 增长",
    )
    check(all(q["status"] not in E.ACTIVE for q in E.plans()), "无未结束模拟计划")
