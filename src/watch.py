"""Best-effort Linux release notifications. Persistent timers remain authoritative."""

import ctypes, os, select, sys, time
from pathlib import Path
import engine as E
import sessions as S


def watch(key, sid):
    target = E.load(key)["targets"][sid]
    path = target.get("lock_path")
    if not path or not target.get("pending"):
        return
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    if fd < 0:
        return
    poll = select.poll()
    poll.register(fd, select.POLLIN)
    pidfd = None
    try:

        def listen(name, flags):
            return libc.inotify_add_watch(fd, os.fsencode(name), flags)

        listen(path, 0x8 | 0x400 | 0x800)  # writable close, delete, move
        listen(E.PLANS, 0x80)  # atomic state publication
        meta = S.catalog().get(sid)
        if meta:
            listen(meta["path"], 0x2 | 0x400 | 0x800)
        pid = target.get("lock_pid")
        if pid:
            try:
                pidfd = os.pidfd_open(pid)
                poll.register(pidfd, select.POLLIN)
            except ProcessLookupError:
                pass
        while True:
            p = E.load(key)
            t = p["targets"][sid]
            if (
                p["status"] not in E.ACTIVE
                or not t.get("pending")
                or t.get("cancelled")
                or t.get("inflight")
                or t.get("waiting_for") not in E.SESSION_WAITS
                or t.get("lock_path") != path
            ):
                return
            changed = False
            if meta:
                try:
                    snapshot = S.snapshot(meta)
                    changed = bool(
                        t.get("expected_turn")
                        and t["expected_turn"] != snapshot["turn"]
                    )
                except (OSError, ValueError):
                    pass
            if (
                changed
                or (pid and S.lock_owner(path) != pid)
                or not Path(path).exists()
            ):
                with E.locked("registry"):
                    p = E.load(key)
                    t = p["targets"][sid]
                    if (
                        p["status"] not in ("等待中", "运行中")
                        or not t.get("pending")
                        or t.get("cancelled")
                        or t.get("inflight")
                        or t.get("lock_path") != path
                        or t.get("waiting_for") not in E.SESSION_WAITS
                    ):
                        return
                    # Never launch a client here. Re-enter the complete worker checks.
                    t.update(next_at=int(time.time()), not_before=0)
                    p["due"] = t["next_at"]
                    E.save(p)
                    E.detail(p, sid, "会话事件提前复查", changed=changed)
                    if p["status"] == "等待中":
                        E.ctl("--no-block", "start", E.PREFIX + key + ".service")
                return
            ready = poll.poll(180000)
            if any(n == fd for n, _ in ready):
                try:
                    os.read(fd, 65536)
                except BlockingIOError:
                    pass
            if pidfd is not None and any(n == pidfd for n, _ in ready):
                poll.unregister(pidfd)
                os.close(pidfd)
                pidfd = None
    finally:
        os.close(fd)
        if pidfd is not None:
            os.close(pidfd)


if __name__ == "__main__":
    watch(*sys.argv[1:])
