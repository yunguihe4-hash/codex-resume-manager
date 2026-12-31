"""Exercise independent userspace workers with only local mock clients."""

import json, time, os, threading, subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import engine as E, sessions as S


def run(root, fixtures, cases, live):
    assert S.TEST and E.PREFIX == "cr-sim-" and S.HOME == root / "fake-home"

    def check(ok, label):
        print("PASS" if ok else "FAIL", label, flush=True)
        assert ok, label

    def wait(fn, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if fn():
                return
            time.sleep(0.04)
        raise AssertionError("timeout")

    def config(ids, **kw):
        for sid in ids:
            fixtures[sid].update(kw)
        E.atomic(root / "fixtures.json", fixtures)

    def task(p, sid):
        return E.load(p["id"])["targets"][sid]

    def plan(ids, parallel=1, loop=False, **kwargs):
        rows = S.catalog()
        p = E.proposal(
            [
                dict(rows[x], state="quota", turn=S.snapshot(rows[x])["turn"])
                for x in ids
            ],
            wait=8 if live else 1,
            parallel=parallel,
            buffer=0,
            loop=loop,
            fallback=120,
            **kwargs,
        )
        E.create(p)
        if not live:
            due(p)
        return p

    def due(p):
        q = E.load(p["id"])
        q["due"] = int(time.time()) - 1
        for t in q["targets"].values():
            if t.get("pending"):
                t.update(next_at=q["due"], not_before=0)
        E.save(q)

    def count(x):
        f = root / (x + ".count")
        return int(f.read_text()) if f.exists() else 0

    def selected(p, x):
        t = task(p, x)
        return {x: (E.run_id(t), t.get("generation", 0))}

    def change(p, x, act):
        return E.control(p["id"], act, selected(p, x))

    def running(p, x):
        return E.live_pid(x, task(p, x))

    def ended(p):
        return E.load(p["id"])["status"] not in E.ACTIVE

    if live:
        try:
            ids = cases[:4]
            config(ids, sleep=5)
            deadline = int(time.time()) + 15
            ps = [
                plan([x], loop=i % 2 == 0, kind="manual", manual=deadline)
                for i, x in enumerate(ids)
            ]
            wait(lambda: all(running(p, x) and count(x) for p, x in zip(ps, ids)), 24)
            check(
                len({running(p, x) for p, x in zip(ps, ids)}) == 4,
                "真实 systemd 四个独立 jobs=1 单次、循环并发",
            )
            change(ps[1], ids[1], "finish")
            wait(lambda: ended(ps[1]))
            check(
                all(running(ps[n], ids[n]) for n in (0, 2, 3)),
                "定向彻停一个服务内的客户端，其余三批继续",
            )
            wait(lambda: all(ended(p) for p in ps))
            check(all(count(x) == 1 for x in ids), "四个独立实例各执行一次")
            wait(
                lambda: all(
                    not (E.UNITS / (E.PREFIX + p["id"] + ".timer")).exists() for p in ps
                )
            )
            ids = cases[4:7]
            config(ids, sleep=4)
            p = plan(ids, 3, True)
            wait(lambda: all(count(x) == 1 for x in ids), 20)
            a, b, c = ids
            change(p, b, "stop")
            wait(lambda: task(p, b).get("stopped"))
            check(
                task(p, b)["pending"]
                and task(p, b)["next_at"] > time.time() + 90
                and running(p, a)
                and running(p, c),
                "同 worker 只停止中间会话并保留下一次正常检查",
            )
            wait(lambda: E.load(p["id"])["status"] == "等待中")
            change(p, b, "cancel")
            check(
                ended(p) and not (E.UNITS / (E.PREFIX + p["id"] + ".timer")).exists(),
                "最后一个子计划取消后定时器移除",
            )
            p = plan(cases[7:9], 2)
            change(p, cases[7], "cancel")
            check(
                task(p, cases[8])["pending"]
                and (E.UNITS / (E.PREFIX + p["id"] + ".timer")).exists(),
                "部分取消不移除其他会话定时器",
            )
            wait(lambda: ended(p), 18)
            check(
                not count(cases[7]) and count(cases[8]) == 1, "同批次保留的会话按时执行"
            )
        finally:
            for p in E.plans():
                if not ended(p):
                    E.cancel(p["id"], True)
        return
    E.arm = E.disarm = lambda p: None

    def work(p):
        return E.worker(p["id"])

    with ThreadPoolExecutor(12) as pool:

        def start(p):
            return pool.submit(work, p)

        def together(groups, expected, limit):
            E.set_limit(limit)
            ids = sum([g for g, _ in groups], [])
            config(ids, sleep=1.1)
            ps = [plan(g, n, loop=True) for g, n in groups]
            jobs = [start(p) for p in ps]
            wait(lambda: sum(count(x) for x in ids) >= limit)
            check(
                [sum(bool(running(p, x)) for x in g) for p, (g, _) in zip(ps, groups)]
                == expected,
                "批次并发 " + str(expected) + " 全局上限 " + str(limit),
            )
            for j in jobs:
                j.result()
            check(all(count(x) == 1 for x in ids), "每个独立目录只执行一次")

        together([(cases[:5], 2), (cases[5:8], 2)], [2, 2], 4)
        together([(cases[8:11], 2), (cases[11:12], 1), (cases[12:16], 2)], [2, 1, 2], 5)
        E.set_limit(2)
        a, b, c, d = cases[16:20]
        config([a, b], sleep=1.3)
        p = plan([a, b], 2)
        job = start(p)
        wait(lambda: count(a) and count(b))
        E.set_limit(1)
        q = plan([c])
        work(q)
        check(
            task(q, c)["result"] == "等待全局并行空位"
            and task(q, c)["retries"] == 0
            and running(p, a)
            and running(p, b),
            "降限不杀进程，新任务排队不消耗重试",
        )
        job.result()
        r = plan([d])
        work(r)
        check(not count(d) and not count(c), "后来者不越过排队任务")
        for plan_ in (q, r):
            due(plan_)
            work(plan_)
        check(count(c) == count(d) == 1, "释放后按顺序执行")
        E.set_limit(4)
        a, b = cases[20:22]
        config([a], sleep=0.9)
        out = root / "output"
        out.mkdir()
        link = root / "alias"
        link.symlink_to(out)
        p = plan([a], outputs=[str(out)])
        q = plan([b], outputs=[str(link / "sub")])
        job = start(p)
        wait(lambda: count(a))
        work(q)
        check(
            not count(b) and task(q, b)["result"] == "等待共享输出资源",
            "共享输出子目录和符号链接跨批互斥",
        )
        job.result()
        due(q)
        work(q)
        a, b, c = cases[22:25]
        config([a, b, c], sleep=1.6)
        p = plan([a, b, c], 3)
        with subprocess.Popen(
            ["/usr/bin/sleep", "2"], cwd=fixtures[b]["cwd"]
        ) as manual:
            job = start(p)
            wait(lambda: all(count(x) == 1 for x in (a, b, c)))
            pid = running(p, b)
            ids = selected(p, b)
            check(
                not E.control(p["id"], "stop", {b: ("wrong", 0)})
                and running(p, b) == pid,
                "过期实例请求拒绝",
            )
            change(p, a, "cancel")
            check(running(p, a) and task(p, a)["cancelled"], "取消未来保留本轮")
            E.control(p["id"], "stop", ids)
            check(not E.control(p["id"], "stop", ids), "双击停止幂等")
            wait(lambda: task(p, b).get("stopped"))
            check(
                not E.process_id(pid)
                and manual.poll() is None
                and running(p, a)
                and running(p, c),
                "独立停止，手动同目录进程及同批兄弟存活",
            )
            job.result()
        check(
            task(p, a)["count"] == task(p, c)["count"] == 1
            and not task(p, b)["pending"]
            and count(b) == 1,
            "停止单次不重试，其他会话自然完成",
        )
        change(p, b, "restore")
        config([b], sleep=0.1)
        due(p)
        work(p)
        check(count(b) == 2 and task(p, b)["successes"] == 1, "主动恢复已核实中止轮次")
        x = cases[25]
        p = plan([x])
        old = selected(p, x)
        change(p, x, "cancel")
        change(p, x, "restore")
        check(
            not E.control(p["id"], "cancel", old) and task(p, x)["pending"],
            "旧确认框不能取消恢复后的计划",
        )
        due(p)
        work(p)
        x = cases[26]
        p = plan([x])
        change(p, x, "cancel")
        with open(fixtures[x]["rollout_path"], "a") as f:
            print(
                json.dumps(
                    dict(
                        type="event_msg",
                        timestamp="2026-12-29T00:00:00Z",
                        payload=dict(type="task_started", turn_id="manual"),
                    )
                ),
                file=f,
            )
        try:
            change(p, x, "restore")
        except ValueError:
            check(not count(x), "手动继续后拒绝恢复")
        else:
            raise AssertionError()
        x = cases[27]
        p = plan([x])
        started = threading.Event()
        release = threading.Event()

        def hold(*_):
            started.set()
            release.wait(5)
            return "mock"

        with patch.object(S, "transport", side_effect=hold):
            job = start(p)
            assert started.wait(4)
            change(p, x, "cancel")
            release.set()
            job.result()
        check(not count(x) and not task(p, x)["pending"], "启动许可前取消拦截")
        x = cases[28]
        config([x], sleep=1.4, child=True)
        p = plan([x])
        job = start(p)
        wait(lambda: (root / (x + ".child")).exists())
        change(p, x, "finish")
        wait(lambda: task(p, x).get("stop_note"))
        check(
            running(p, x) and E.process_id(int((root / (x + ".child")).read_text())),
            "前台计算无法分离，保留父子进程并取消后续",
        )
        job.result()
        x = cases[29]
        config([x], sleep=1.1)
        p = plan([x])
        job = start(p)
        wait(lambda: count(x))
        claim = E.claim_path(x, task(p, x)["expected_turn"])
        rec = json.loads(claim.read_text())
        rec["identity"][-1] = "0"
        E.atomic(claim, rec)
        change(p, x, "finish")
        wait(lambda: task(p, x).get("stop_note"))
        check(E.process_id(rec["pid"]), "模拟 PID 复用时拒绝发信号")
        job.result()
        ps = [plan([x]) for x in cases[30:34]]
        list(pool.map(lambda p: E.cancel(p["id"]), ps))
        check(all(ended(p) for p in ps), "四批同时取消不交叉覆盖")
        x = cases[34]
        p = plan([x])
        spawned = threading.Event()
        release = threading.Event()
        real_spawn = subprocess.Popen

        def spawning(*args, **kwargs):
            proc = real_spawn(*args, **kwargs)
            spawned.set()
            release.wait(4)
            return proc

        with patch.object(subprocess, "Popen", side_effect=spawning):
            job = start(p)
            assert spawned.wait(4)
            cancel = pool.submit(change, p, x, "cancel")
            release.set()
            cancel.result()
            job.result()
        check(
            task(p, x)["cancelled"] and not task(p, x)["pending"] and count(x) == 1,
            "子进程创建中取消，已获得许可的一轮自然结束且不再调度",
        )
        x = cases[35]
        p = plan([x])
        config([x], sleep=0.25)
        job = start(p)
        wait(lambda: count(x))
        stale = selected(p, x)
        job.result()
        check(
            not E.control(p["id"], "stop", stale) and task(p, x)["successes"] == 1,
            "自然完成后过期停止请求无效",
        )
        x = cases[36]
        p = plan([x])
        config([x], sleep=1.3)
        actual = []

        def request(name, **kw):
            assert name == "turn/interrupt" and kw["threadId"] == x
            actual.append(kw)
            with open(fixtures[x]["rollout_path"], "a") as f:
                print(
                    json.dumps(
                        dict(
                            type="event_msg",
                            timestamp="2026-12-29T00:00:00Z",
                            payload=dict(type="turn_aborted", turn_id=kw["turnId"]),
                        )
                    ),
                    file=f,
                )
            return {}

        command = E.command
        with (
            patch.object(S, "binding", return_value=[1]),
            patch.object(S, "transport", return_value="daemon"),
            patch.object(S, "request", side_effect=request),
            patch.object(
                E, "command", side_effect=lambda t, s, m: command(t, s, "mock")
            ),
        ):
            job = start(p)
            wait(lambda: count(x))
            turn = S.snapshot(S.catalog()[x])["turn"]
            change(p, x, "finish")
            job.result()
        check(
            actual == [dict(threadId=x, turnId=turn)]
            and task(p, x)["stopped"]
            and not task(p, x)["pending"],
            "模拟守护端仅中止随机标记证明的指定轮次",
        )
        x = cases[37]
        p = plan([x])
        config([x], sleep=1.1)
        job = start(p)
        wait(lambda: count(x))
        with open(fixtures[x]["rollout_path"], "a") as f:
            print(
                json.dumps(
                    dict(
                        type="response_item",
                        payload=dict(type="function_call", call_id="remote-tool"),
                    )
                ),
                file=f,
            )
        change(p, x, "finish")
        wait(lambda: task(p, x).get("stop_note"))
        check(running(p, x), "未结束的远端工具调用阻止停止")
        job.result()
        x = cases[38]
        p = plan([x])
        change(p, x, "cancel")
        q = plan([x])
        try:
            change(p, x, "restore")
        except ValueError:
            check(not count(x), "恢复前拦截其他批次同会话安排")
        else:
            raise AssertionError()
        E.cancel(q["id"])
        x = cases[39]
        p = plan([x])
        change(p, x, "cancel")
        E.atomic(E.claim_path(x, task(p, x)["expected_turn"]), dict(state="reserved"))
        try:
            change(p, x, "restore")
        except ValueError:
            check(not count(x), "恢复前拦截重复执行凭据")
        else:
            raise AssertionError()
        x = cases[40]
        p = plan([x])
        change(p, x, "cancel")
        Path(fixtures[x]["cwd"]).rename(root / "moved-project")
        try:
            change(p, x, "restore")
        except ValueError:
            check(not count(x), "恢复前核验原目录")
        else:
            raise AssertionError()
        x = cases[41]
        p = plan([x])
        change(p, x, "cancel")
        q = E.load(p["id"])
        q["blocks"] = {fixtures[x]["scope"]: time.time() + 90}
        E.save(q)
        change(p, x, "restore")
        check(
            task(p, x)["next_at"] > time.time() + 80
            and task(p, x)["result"] == "等待额度恢复"
            and not count(x),
            "恢复仍需遵守已知共享额度",
        )
        E.cancel(p["id"])
        check(not any(p["status"] in E.ACTIVE for p in E.plans()), "所有隔离计划结束")
