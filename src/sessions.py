"""Read-only Codex metadata and rollout reader. No execution code."""

import hashlib, asyncio, datetime as dt, fcntl, json, os, re, sqlite3, time, uuid
from pathlib import Path
from zoneinfo import ZoneInfo
from functools import lru_cache
import websockets
from contextlib import closing

import socket, struct
from runtime import HOME, BASE, TEST, CFG, CODEX, check_cli

SOCK = HOME / "app-server-control/app-server-control.sock"
if os.getenv("TZ") and not os.environ["TZ"].startswith(("/", ":")):
    TZ = ZoneInfo(os.environ["TZ"])
elif Path("/etc/localtime").exists():
    with open("/etc/localtime", "rb") as zone:
        TZ = ZoneInfo.from_file(zone)
else:
    TZ = ZoneInfo("UTC")
ZONE_NAME = str(Path("/etc/localtime").resolve()).split("zoneinfo/")[-1]
if ZONE_NAME.startswith("/"):
    ZONE_NAME = time.tzname[time.localtime().tm_isdst]
ZONE_NAME = TZ.key or ZONE_NAME
STATUS = dict(
    unknown="无法判断",
    running="运行中",
    completed="本轮正常结束",
    aborted="用户中止",
    quota="额度耗尽",
    error="其他错误",
)


def fmt(ts):
    return (
        dt.datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d %H:%M:%S") if ts else "—"
    )


def local_epoch(d):
    # Choose the later instant in a fall-back fold. Reject nonexistent wall times.
    t = d.replace(tzinfo=TZ, fold=1).timestamp()
    if dt.datetime.fromtimestamp(t, TZ).replace(tzinfo=None) != d:
        raise ValueError("本地时间不存在（夏令时切换）")
    return t


# A time-only error can repeat the same clock reading throughout boundary retries.
RECENT_RESET = 2 * 3600
MAX_RESET = 366 * 86400


def message_reset(msg, stamp):
    m = re.search(r"try again (?:at|on)\s+(.+)$", msg, re.I)
    if not m:
        return None
    phrase = m[1].strip().rstrip(".")
    phrase = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", phrase, flags=re.I)
    phrase = re.sub(r"\s+at\s+", " ", phrase, flags=re.I).replace(",", "")
    anchor = dt.datetime.fromtimestamp(stamp, TZ).replace(tzinfo=None)
    for day in ("", "%b %d %Y ", "%B %d %Y ", "%Y-%m-%d ", "%b %d ", "%B %d "):
        for clock in ("%I:%M %p", "%H:%M", "%I:%M:%S %p"):
            try:
                d = dt.datetime.strptime(phrase, day + clock)
                if not day:
                    d = dt.datetime.combine(anchor.date(), d.time())
                    # Preserve a just-passed deadline, including across midnight.
                    if (d - anchor).total_seconds() >= 86400 - RECENT_RESET:
                        d -= dt.timedelta(days=1)
                    elif anchor - d > dt.timedelta(seconds=RECENT_RESET):
                        d += dt.timedelta(days=1)
                elif "%Y" not in day:
                    d = d.replace(year=anchor.year)
                    if anchor - d > dt.timedelta(seconds=RECENT_RESET):
                        if anchor.month != 12 or d.month != 1:
                            continue
                        d = d.replace(year=d.year + 1)
                epoch = local_epoch(d)
                if epoch + RECENT_RESET >= stamp:
                    return epoch
            except ValueError:
                pass
    return None


def quota_info(error, stamp, limits):
    """Only account limits and the terminal quota error qualify as time evidence."""
    import math

    err = error if isinstance(error, dict) else {}
    msg = str(err.get("message", "") if err else error or "")
    text = message_reset(msg, stamp)
    weekly = bool(re.search("weekly|week.limit|周额度", msg, re.I))
    matches = []
    recent = []
    stale = False

    def take(raw, src):
        nonlocal stale
        if raw is None:
            return
        try:
            if isinstance(raw, str) and "T" in raw:
                value = dt.datetime.fromisoformat(raw)
                if value.tzinfo is None:
                    raise ValueError()
                ts = value.timestamp()
            else:
                ts = float(raw)
            if stamp - RECENT_RESET <= ts <= stamp:
                recent.append((ts, src))
            if not math.isfinite(ts) or not stamp < ts <= stamp + MAX_RESET:
                raise ValueError()
            matches.append((ts, src))
        except (TypeError, ValueError, OverflowError):
            stale = True

    take(err.get("resets_at", err.get("reset_at")), "额度错误时间戳")
    explicit = bool(matches)
    for name, win in limits.items():
        exhausted = win.get("used_percent", 0) >= 100
        ts = win.get("resets_at")
        week = win.get("window_minutes") == 10080
        if exhausted or (text and isinstance(ts, (int, float)) and abs(text - ts) < 60):
            take(ts, "周额度窗口" if week else "额度窗口 " + name)
            weekly |= week and exhausted
    if text and not explicit and not any(abs(x - text) < 60 for x, _ in matches):
        take(text, "额度错误文字（本机时区）")
    if weekly and not explicit and not (text and text > stamp):
        # A short primary window cannot stand in for an unknown weekly deadline.
        matches = [m for m in matches if m[1] == "周额度窗口"]
    past, origin = max(recent, default=(None, ""))
    reason = origin + "（已到期）" if past else "已过期或异常" if stale else "未识别"
    ts, source = max(matches, default=(None, reason))
    return dict(
        reset=ts,
        reported_reset=ts or past,
        source=source,
        weekly=weekly,
        stale=stale and not ts,
    )


def reset(error, stamp, limits):
    return quota_info(error, stamp, limits)["reset"]


def error_reason(e):
    text = str(e).lower()
    for keys, label in [
        (
            ("unauthorized", "authentication", "401", "403", "permission denied"),
            "授权失败",
        ),
        (
            ("network", "connection", "timeout", "dns", "stream disconnected"),
            "网络或连接异常",
        ),
        (("approval", "user input", "user_input", "requires_action"), "等待用户决策"),
        (("cancelled", "aborted", "interrupted"), "用户中止"),
    ]:
        if any(k in text for k in keys):
            return label
    return "非额度错误"


def quota(e):
    if isinstance(e, dict):
        for key in ("codex_error_info", "code", "type"):
            if e.get(key) is not None:
                return e[key] == "usage_limit_exceeded"
        e = e.get("message")
    return isinstance(e, str) and bool(
        re.match(
            r"^(usage[ _]limit[ _]exceeded|you[’']ve hit your usage limit)(?:[.!:\s]|$)",
            e.strip(),
            re.I,
        )
    )


def catalog():
    db = HOME / "state_5.sqlite"
    with closing(
        sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as conn:
        conn.row_factory = sqlite3.Row
        records = conn.execute(
            """SELECT id, name,substr(title,1,95) title,cwd,rollout_path,source,
            model,reasoning_effort,approval_mode,sandbox_policy,updated_at_ms,updated_at
            FROM threads WHERE archived=0 AND thread_source='user' AND agent_path IS NULL
            AND attached_thread_parent_id IS NULL AND source IN ('cli','vscode','exec')
            ORDER BY coalesce(updated_at_ms,updated_at*1000) DESC"""
        ).fetchall()
    result = {}
    for r in records:
        sid = r["id"]
        try:
            if str(uuid.UUID(sid)) != sid:
                continue
            path = Path(r["rollout_path"]).resolve()
            if not path.is_relative_to(
                (HOME / "sessions").resolve()
            ) or not path.name.endswith(sid + ".jsonl"):
                continue
            if TEST and not Path(r["cwd"]).resolve().is_relative_to(BASE / "projects"):
                continue
            with path.open("rb") as f:
                meta = json.loads(f.readline())
            m = meta["payload"]
            if (
                meta["type"] != "session_meta"
                or m["id"] != sid
                or m["source"] != r["source"]
                or m.get("agent_path")
                or m.get("agent_role")
                or m.get("agent_nickname")
            ):
                continue
            obj = dict(r)
            obj.update(
                name=" ".join((r["name"] or r["title"] or sid).split())[:85],
                updated=(r["updated_at_ms"] or 1000 * r["updated_at"]) / 1000,
                path=str(path),
            )
            result[sid] = obj
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result


def select(items, kind, n=1, ids=""):
    if kind == "ids":
        keys = list(dict.fromkeys(re.split(r"[\s,，;；]+", ids.strip())))
        mapping = {t["id"]: t for t in items}
        if not all(k in mapping for k in keys):
            raise ValueError("仅接受历史列表中的完整主会话 UUID，请检查输入。")
        return [mapping[k] for k in keys]
    if int(n) < 1:
        raise ValueError("N 至少为 1")
    recent = sorted(items, key=lambda t: -t["updated"])
    if kind == "sessions":
        return recent[: int(n)]
    dirs = {}
    for t in recent:
        dirs.setdefault(os.path.realpath(t["cwd"]), []).append(t)
    return [t for group in list(dirs.values())[: int(n)] for t in group]


def signature(path):
    st = os.stat(path)
    return st.st_ino, st.st_size, st.st_mtime_ns


@lru_cache(maxsize=256)
def scan(path, sid, version):
    state = "unknown"
    turn = ctx = cfg = when = updated = None
    windows = {}
    limited_at = error = None
    reason = ""
    scope = "codex"
    terminal = False
    user_digest = user_at = decision = None
    with open(path, "rb") as f:
        for line in f:
            if not line.endswith(b"\n"):
                raise ValueError("日志末行不完整")
            # Only event envelopes and context metadata are relevant.
            head = line[:145]
            if b'"event_msg"' not in head and b'"turn_context"' not in head:
                if b'"response_item"' in head and (
                    terminal
                    or b'"role":"user"' in line[:400]
                    or b'"role": "user"' in line[:400]
                    or b"request_user_input" in line[:400]
                ):
                    pay = json.loads(line)["payload"]
                    if pay.get("role") == "user":
                        user_digest = hashlib.sha256(line).hexdigest()
                        user_at = f.tell()
                    if pay.get("name") == "request_user_input":
                        decision = "input"
                    if not terminal:
                        continue
                    if pay.get("type") not in (
                        "function_call_output",
                        "custom_tool_call_output",
                        "local_shell_call_output",
                    ):
                        state = "unknown"
                elif terminal and json.loads(line).get("type") != "response_item":
                    state = "unknown"
                continue
            j = json.loads(line)
            p = j["payload"]
            updated = dt.datetime.fromisoformat(j["timestamp"]).timestamp()
            if j["type"] == "turn_context":
                if p.get("turn_id") != turn or terminal:
                    state = "unknown"
                else:
                    ctx = p
                continue
            if j["type"] != "event_msg":
                continue
            k = p["type"]
            if k == "user_message" or (
                k == "item_completed"
                and (p.get("item") or {}).get("type") == "UserMessage"
            ):
                user_digest = hashlib.sha256(line).hexdigest()
                user_at = f.tell()
            if k in (
                "exec_approval_request",
                "apply_patch_approval_request",
                "permissions_approval_request",
                "waiting_for_approval",
            ):
                decision = "approval"
            elif k in (
                "request_user_input",
                "waiting_for_user",
                "waiting_for_user_input",
            ):
                decision = "input"
            elif k in (
                "approval_response",
                "user_input_response",
                "request_user_input_response",
            ):
                decision = None
            if k == "thread_settings_applied":
                if p["thread_id"] != sid:
                    raise ValueError("元数据不一致")
                cfg = p["thread_settings"]
            elif k == "token_count":
                rates = p.get("rate_limits") or {}
                if rates.get("limit_id") in (None, "codex"):
                    for label in ("primary", "secondary"):
                        if rates.get(label):
                            windows[label] = rates[label]
            elif k == "task_started":
                windows = {
                    k: w
                    for k, w in windows.items()
                    if isinstance(w.get("resets_at"), (int, float))
                    and w["resets_at"] > updated
                }
                decision = None
                turn = p.get("turn_id")
                ctx = when = limited_at = error = None
                reason = ""
                state = "running" if turn else "unknown"
                terminal = False
            elif k in (
                "turn_aborted",
                "task_aborted",
                "turn_cancelled",
                "task_cancelled",
            ):
                state = "aborted"
                terminal = True
            elif k in ("task_complete", "turn_failed", "task_failed"):
                e = p.get("error")
                if (
                    terminal
                    or state != "running"
                    or not turn
                    or p.get("turn_id") != turn
                ):
                    if state != "aborted":
                        state = "unknown"
                elif p.get("reason") in (
                    "interrupted",
                    "cancelled",
                    "user_cancelled",
                ) or p.get("status") in ("aborted", "cancelled", "canceled"):
                    state = "aborted"
                elif quota(e):
                    state = "quota"
                    limited_at = updated
                    error = e
                    if isinstance(e, dict) and re.fullmatch(
                        r"[A-Za-z0-9._-]{1,60}", str(e.get("limit_id") or "")
                    ):
                        scope = e["limit_id"]
                elif (
                    e is None
                    and k == "task_complete"
                    and p.get("status") in (None, "success", "completed")
                ):
                    state = "completed"
                else:
                    state = "error"
                    reason = error_reason(e)
                terminal = True
            elif (
                terminal
                and k == "item_completed"
                and (p.get("item") or {}).get("type")
                in ("CommandExecution", "McpToolCall", "DynamicToolCall", "FileChange")
            ):
                continue  # late result is bookkeeping, even if from an earlier turn
            elif terminal and k in (
                "item_completed",
                "user_message",
                "agent_message",
                "item_started",
                "error",
            ):
                state = "unknown"
    if state == "running" and not ctx and not TEST:
        state = "unknown"
    if signature(path) != version:
        raise ValueError("日志写入中")
    info = quota_info(
        error if state == "quota" else None, limited_at or updated or 0, windows
    )
    if state != "quota" and info["reset"] is None:
        # Current primary quota cycle is usable for a first auto check,
        # but is never evidence that a turn needs resuming.
        primary = windows.get("primary") or {}
        reset_time = primary.get("resets_at")
        if (
            isinstance(reset_time, (int, float))
            and updated
            and updated < reset_time <= updated + 86400
        ):
            info.update(reset=reset_time, source="当前主额度窗口")
    info["reset_source"] = info.pop("source")
    return dict(
        state=state,
        turn=turn,
        **info,
        limited_at=limited_at,
        reason=reason,
        scope=scope,
        ctx=ctx or {},
        cfg=cfg or {},
        sig=version,
        event_time=updated,
        user_digest=user_digest,
        user_at=user_at,
        decision=decision,
    )


def snapshot(t):
    return scan(t["path"], t["id"], signature(t["path"]))


def history():
    rows = list(catalog().values())
    for t in rows:
        try:
            s = snapshot(t)
            t.update(
                {
                    k: s[k]
                    for k in (
                        "state",
                        "turn",
                        "reset",
                        "reset_source",
                        "limited_at",
                        "scope",
                        "weekly",
                        "stale",
                        "reason",
                    )
                }
            )
            t["updated"] = max(t["updated"], s["event_time"] or 0)
        except Exception:
            t.update(state="unknown", reset=None)
    return sorted(rows, key=lambda t: -t["updated"])


async def rpc(method, params):
    async with websockets.unix_connect(
        str(SOCK), open_timeout=3, close_timeout=1, max_size=8 * 1024**2
    ) as ws:

        async def call(i, m, data):
            await ws.send(json.dumps(dict(id=i, method=m, params=data)))
            while True:
                obj = json.loads(await ws.recv())
                if obj.get("id") == i:
                    if "error" in obj:
                        raise RuntimeError("守护进程拒绝请求")
                    return obj["result"]

        await call(
            1,
            "initialize",
            {
                "clientInfo": {"name": "resume_manager", "version": "2.0.1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        await ws.send('{"method":"initialized"}')
        return await call(2, method, params)


def request(method, **params):
    if TEST:
        raise RuntimeError("模拟环境禁止访问真实守护进程")
    return asyncio.run(asyncio.wait_for(rpc(method, params), 6))


def writer_path(sid):
    return HOME / "thread-writer-locks" / (str(uuid.UUID(sid)) + ".lock")


def lock_owner(path):
    if not path:
        return None
    try:
        st = os.stat(path)
        for row in Path("/proc/locks").read_text().splitlines():
            parts = row.split()
            if len(parts) < 6 or parts[1] != "FLOCK" or parts[3] != "WRITE":
                continue
            major, minor, ino = parts[5].split(":")
            if (os.makedev(int(major, 16), int(minor, 16)), int(ino)) == (
                st.st_dev,
                st.st_ino,
            ):
                return int(parts[4])
    except (OSError, ValueError):
        pass
    return None


def check_writer(sid):
    path = writer_path(sid)
    try:
        with path.open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return
    except OSError as exc:
        exc.lock_path = str(path)
        exc.stage = "codex_writer_lock"
        raise


@lru_cache(maxsize=8)
def digest(path, version):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").digest()


def native_identity(owner):
    """Match the kernel peer to the official daemon's PID, start time and binary."""
    if TEST or not owner:
        return None
    try:
        pidfile = HOME / "app-server-daemon/daemon.pid"
        record = json.loads(pidfile.read_text())
        proc = Path("/proc", str(owner))
        ticks = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        exe = proc / "exe"
        args = (proc / "cmdline").read_bytes().split(b"\0")
        st = SOCK.stat()
        if (
            record["pid"] != owner
            or record["processIdentity"] != {"bootId": boot, "startTicks": ticks}
            or any(p.stat().st_uid != os.getuid() for p in (pidfile, proc, SOCK))
            or st.st_mode & 0o077
            or not SOCK.is_socket()
            or not exe.samefile(HOME / "packages/app-server-daemon/current/bin/codex")
            or args[1:4] != [b"app-server", b"--listen", b"unix://"]
            or b"--managed-daemon" not in args
            or digest(exe, signature(exe)) != digest(CODEX, signature(CODEX))
        ):
            return None
        with socket.socket(socket.AF_UNIX) as peer:
            peer.settimeout(1)
            peer.connect(str(SOCK))
            pid, uid, _ = struct.unpack(
                "3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
            if pid != owner or uid != os.getuid():
                return None
        return [boot, owner, ticks, st.st_dev, st.st_ino]
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None


def binding(sid):
    owner = lock_owner(writer_path(sid))
    return native_identity(owner)


def verify_binding(sid, expected):
    if not expected or binding(sid) != expected:
        raise ValueError("官方共享服务归属已变化")


def standard_workspace(c, cwd):
    # Only the stock Linux profile can be reconstructed with -s workspace-write.
    special = lambda key: dict(type="special", value=dict(kind=key))
    path = lambda name: dict(type="path", path=str(name))
    entries = [
        dict(path=special("root"), access="read"),
        dict(path=path(cwd), access="write"),
        dict(path=special("slash_tmp"), access="write"),
        dict(path=special("tmpdir"), access="write"),
    ]
    for name in (".git", ".agents", ".codex", ".aws"):
        entries.append(
            dict(
                path=path(Path(cwd) / name), access="read", missing_path_behavior="skip"
            )
        )
    return c["sandbox_policy"] == dict(
        type="workspace-write",
        network_access=False,
        exclude_tmpdir_env_var=False,
        exclude_slash_tmp=False,
    ) and c["permission_profile"] == dict(
        type="managed",
        file_system=dict(type="restricted", entries=entries),
        network="restricted",
    )


def transport(t, s):
    if s.get("decision"):
        raise ValueError("等待用户决策")
    sid = t["id"]
    identity = None
    try:
        check_writer(sid)
    except BlockingIOError:
        identity = binding(sid)
        if not identity:
            raise
    if TEST:
        return "mock"
    check_cli()
    c, a = s["ctx"], s["cfg"]
    if not (
        c
        and a
        and c["cwd"] == t["cwd"] == a["cwd"]
        and c["turn_id"] == s["turn"]
        and c["model"] == t["model"] == a["model"]
        and c.get("effort") == a.get("reasoning_effort") == t["reasoning_effort"]
        and c["permission_profile"]
        == a["permission_profile"]
        == json.loads(t["sandbox_policy"])
        and c["approval_policy"] == a["approval_policy"] == t["approval_mode"]
        and c["approvals_reviewer"] == a["approvals_reviewer"]
        and a.get("model_provider_id") == "openai"
    ):
        raise ValueError("模型、权限或目录无法核实")
    if identity:
        d = request("thread/read", threadId=sid, includeTurns=False)["thread"]
        if (
            d["id"] != sid
            or d["cwd"] != t["cwd"]
            or d.get("path") != t["path"]
            or d.get("parentThreadId")
            or d.get("attachedToThreadId")
        ):
            raise ValueError("会话标识不一致")
        status = d["status"]["type"]
        if status == "active":
            flags = d["status"].get("activeFlags", [])
            if "waitingOnApproval" in flags:
                raise ValueError("等待授权")
            if "waitingOnUserInput" in flags:
                raise ValueError("等待用户提供信息")
            raise ValueError("守护进程报告运行中")
        if (
            status not in ("idle", "systemError")
            or d.get("model") != t["model"]
            or d.get("reasoningEffort") != t["reasoning_effort"]
            or d.get("modelProvider") != a["model_provider_id"]
        ):
            raise ValueError("无法判断守护进程状态或线程模型已改变")
        turns = request(
            "thread/turns/list", threadId=sid, limit=1, sortDirection="desc"
        )["data"]
        if (
            not turns
            or turns[0]["id"] != s["turn"]
            or turns[0]["status"] not in ("failed", "interrupted")
        ):
            raise ValueError("官方共享服务轮次发生变化")
        verify_binding(sid, identity)
        return "daemon"
    check_writer(sid)
    profile = c["permission_profile"]
    sandbox = c["sandbox_policy"]
    safe = (
        profile == sandbox == {"type": "read-only"}
        or standard_workspace(c, t["cwd"])
        or (
            CFG.get("allow_existing_full_access", True) is True
            and sandbox == {"type": "danger-full-access"}
            and profile == {"type": "disabled"}
        )
    )
    if (
        c["approval_policy"] not in ("never", "on-request")
        or a.get("runtime_workspace_roots") != [t["cwd"]]
        or c["approvals_reviewer"] not in ("user", "auto-review", "auto_review")
        or not safe
    ):
        raise ValueError("原守护线程未加载，不能安全复现自定义权限")
    return "local"
