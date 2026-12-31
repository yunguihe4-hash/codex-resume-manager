"""Synthetic rollout events, real advisory locks, PTYs and child executions."""

import datetime as dt, os, json, subprocess as sp, sys, time, uuid, threading, pty, fcntl
from pathlib import Path
from unittest.mock import patch
import engine as E, sessions as S, watch
from test_faults import busy


def run(root, fixtures, ids):
    assert S.TEST and E.PREFIX == "cr-sim-" and root == S.BASE

    def check(cond, name):
        print("PASS" if cond else "FAIL", name, flush=True)
        assert cond, name

    writers = S.HOME / "thread-writer-locks"
    writers.mkdir()
    start = int(time.time())
    now = [start]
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

    def new(sid, delta=2, loop=False):
        meta = S.catalog()[sid]
        snap = S.snapshot(meta)
        p = E.proposal(
            [dict(meta, state=snap["state"], turn=snap["turn"])],
            loop=loop,
            kind="manual",
            manual=now[0] + delta,
            buffer=0,
        )
        E.create(p)
        return p["id"]

    def tick(key):
        now[0] = max(now[0], wakes[key])
        E.worker(key)

    def target(key):
        return next(iter(E.load(key)["targets"].values()))

    def count(sid):
        f = root / (sid + ".count")
        return int(f.read_text()) if f.exists() else 0

    def emit(sid, kind, turn, **payload):
        timestamp = dt.datetime.fromtimestamp(now[0], dt.timezone.utc).isoformat()
        with open(fixtures[sid]["rollout_path"], "a") as f:
            print(
                json.dumps(
                    dict(
                        type="event_msg",
                        timestamp=timestamp,
                        payload=dict(type=kind, turn_id=turn, **payload),
                    )
                ),
                file=f,
            )

    def manual(sid):
        turn = str(uuid.uuid4())
        emit(sid, "task_started", turn)
        emit(
            sid,
            "item_completed",
            turn,
            item=dict(type="UserMessage", content=[dict(text="继续")]),
        )
        return turn

    def exhaust(sid, turn, reset):
        emit(
            sid,
            "task_complete",
            turn,
            error=dict(
                codex_error_info="usage_limit_exceeded", limit_id=sid, resets_at=reset
            ),
        )

    def events(k):
        return [
            json.loads(x) for x in (E.LOG / (k + ".jsonl")).read_text().splitlines()
        ]

    def preview(k, x):
        return E.preflight(x, dict(target(k), registered=True))

    x = ids[0]
    with busy(S.writer_path(x)) as pid:
        k = new(x)
        ok, msg = preview(k, x)
        check(
            not ok and str(pid) in msg and "等待原终端释放" in msg,
            "01/04 预检排他写锁与实际持有者",
        )
        tick(k)
        check(
            not count(x) and target(k)["waiting_for"] == "codex_writer_lock",
            "原生锁拒绝时不调用 CLI",
        )
        began = now[0]
        intervals = set()
        with patch.object(E, "blocked_notice") as notice:
            while now[0] - began < 14400:
                intervals.add(wakes[k] - now[0])
                tick(k)
            check(notice.call_count == 1, "长时间阻塞只提醒一次")
        t = target(k)
        print(
            "FOUR_HOURS",
            t["checks"],
            t["wait_checks"],
            sorted(intervals),
            "LOG_ROWS",
            len(events(k)),
        )
        check(
            intervals == {5, 15, 30, 60, 180}
            and 140 <= t["checks"] < 170
            and len(events(k)) < 25
            and all(t[f] == 0 for f in ("count", "starts", "retries", "attempts"))
            and E.load(k)["round"] == 0,
            "12 四小时自适应等待，合并日志且不消耗机会",
        )
    check(preview(k, x)[0] and "已退出" in preview(k, x)[1], "02 原持锁进程退出可识别")
    tick(k)
    E.worker(k)
    check(
        count(x) == target(k)["count"] == 1 and not target(k)["pending"],
        "13 释放后同一会话只恢复一次",
    )
    x = ids[1]
    S.writer_path(x).touch()
    master, slave = pty.openpty()
    with sp.Popen(
        ["/bin/sh", "-i"],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        cwd=fixtures[x]["cwd"],
        env=dict(HOME=str(root), PATH="/usr/bin:/bin", PS1="LAB_PROMPT> "),
    ) as shell:
        import select

        assert select.select([master], [], [], 3)[0]
        time.sleep(0.1)
        os.read(master, 4096)
        k = new(x)
        tick(k)
        check(
            count(x) == 1 and shell.poll() is None,
            "03 打开的终端和空锁文件不触发排他判断",
        )
        check(
            not select.select([master], [], [], 0.25)[0],
            "09 普通 Shell 没有收到终端按键或输出",
        )
        shell.kill() if shell.poll() is None else None
        os.close(master)
        os.close(slave)
    for i, kind, expected in [
        (2, "running", "正在运行"),
        (3, "exec_approval_request", "等待授权"),
        (4, "request_user_input", "等待用户提供信息"),
    ]:
        x = ids[i]
        turn = manual(x)
        if kind != "running":
            emit(x, kind, turn)
        k = new(x)
        tick(k)
        check(
            not count(x) and expected in target(k)["result"], "05/08 保护 " + expected
        )
    x = ids[5]
    k = new(x)
    with busy(S.writer_path(x)) as pid:
        tick(k)
        turn = manual(x)
        emit(x, "item_completed", turn, item=dict(type="CommandExecution"))
        tick(k)
        check(
            "已手动继续" in target(k)["result"]
            and not count(x)
            and not target(k)["pending"]
            and E.process_id(pid)
            and E.holder(S.writer_path(x)) == pid,
            "06/07 人工接管保留原写入进程且取消待执行单次计划",
        )
    for i, delta in enumerate([5, 10, 20]):
        x = ids[6 + i]
        turn = manual(x)
        reset = now[0] + 10
        exhaust(x, turn, reset)
        k = new(x, delta)
        tick(k)
        if delta < 10:
            check(
                not count(x) and target(k)["next_at"] == reset,
                "10 指定时间早于恢复，精确延后",
            )
            tick(k)
        check(
            count(x) == 1 and target(k)["count"] == 1 and now[0] >= reset,
            "11 指定时间相对恢复偏移 " + str(delta - 10),
        )
    x = ids[9]
    k = new(x, loop=True)
    turn = manual(x)
    tick(k)
    check(
        target(k)["pending"] and target(k).get("following_manual") and not count(x),
        "循环放弃旧轮次并保留新轮次观察",
    )
    exhaust(x, turn, now[0] + 260)
    tick(k)
    check(
        target(k)["expected_turn"] == turn and target(k)["pending"] and not count(x),
        "人工轮次新额度事件独立安排",
    )
    tick(k)
    check(count(x) == 1 and target(k)["count"] == 1, "循环新中断只恢复一次")
    x = ids[10]
    k = new(x)
    q = E.load(k)
    for field in ("baseline", "baseline_turn", "initial_writer"):
        q["targets"][x].pop(field, None)
    E.save(q)
    tick(k)
    check(count(x) == 1, "20 无新版字段的计划可以正常执行")
    x = ids[11]
    k = new(x)
    with busy(E.LOCKS / ("session-" + x)) as pid:
        tick(k)
        check(
            target(k)["waiting_for"] == "session_lock"
            and target(k)["lock_pid"] == pid
            and "管理器内部" in preview(k, x)[1],
            "14 管理器会话锁与原生写锁分离",
        )
    tick(k)
    x = ids[12]
    k = new(x)
    with busy(S.writer_path(x)):
        tick(k)
        with patch.object(E, "ctl") as ctl:
            observer = threading.Thread(target=watch.watch, args=(k, x))
            observer.start()
            time.sleep(0.15)
            turn = manual(x)
            observer.join(4)
            check(
                not observer.is_alive() and ctl.called,
                "inotify 检测新轮次提前进入常规检查",
            )
        tick(k)
        check(not count(x) and not target(k)["pending"], "事件通知不会直接提交用户请求")
    x = ids[13]
    k = new(x)
    with patch.object(E, "ctl") as ctl:
        with busy(S.writer_path(x)):
            tick(k)
            observer = threading.Thread(target=watch.watch, args=(k, x))
            observer.start()
            time.sleep(0.15)
        observer.join(4)
        check(not observer.is_alive() and ctl.called, "pidfd 或锁关闭唤醒")
    tick(k)
    check(count(x) == 1, "事件释放后仅恢复一次")
    x = ids[14]
    k = new(x)
    path = Path(fixtures[x]["rollout_path"])
    path.rename(path.with_suffix(".previous"))
    path.write_bytes(path.with_suffix(".previous").read_bytes())
    tick(k)
    check(not count(x) and "失效" in target(k)["result"], "历史被替换后安全停止")
    check(not wakes, "所有隔离计划均已退出")
