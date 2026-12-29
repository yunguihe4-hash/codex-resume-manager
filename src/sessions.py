"""Read-only Codex metadata and rollout reader. No execution code."""

import asyncio
import datetime as dt
import fcntl
import json
import os
import re
import sqlite3
import time
import uuid
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import websockets

from runtime import HOME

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
                    if d < anchor.replace(second=0, microsecond=0):
                        d += dt.timedelta(days=1)
                elif "%Y" not in day:
                    d = d.replace(year=anchor.year)
                    if d < anchor.replace(second=0, microsecond=0):
                        d = d.replace(year=d.year + 1)
                epoch = local_epoch(d)
                if epoch + 60 > stamp:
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
            if not math.isfinite(ts) or not stamp < ts <= stamp + 8 * 86400:
                raise ValueError()
            matches.append((ts, src))
        except (TypeError, ValueError, OverflowError):
            stale = True

    take(err.get("resets_at", err.get("reset_at")), "额度错误时间戳")
    for name, win in limits.items():
        exhausted = win.get("used_percent", 0) >= 100
        ts = win.get("resets_at")
        week = win.get("window_minutes") == 10080
        if exhausted or (text and isinstance(ts, (int, float)) and abs(text - ts) < 60):
            take(ts, "周额度窗口" if week else "额度窗口 " + name)
            weekly |= (
                week
                and exhausted
                and bool(ts and isinstance(ts, (int, float)) and ts > stamp)
            )
    if text and not any(abs(x - text) < 60 for x, _ in matches):
        take(text, "额度错误文字（本机时区）")
    ts, source = max(matches, default=(None, "已过期或异常" if stale else "未识别"))
    return dict(reset=ts, source=source, weekly=weekly, stale=stale and not ts)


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
    try:
        return read_threads()
    except sqlite3.Error as exc:
        raise ValueError(
            "Cannot read state_5.sqlite. Check CODEX_HOME and Codex schema."
        ) from exc


def read_threads():
    db = HOME / "state_5.sqlite"
    from contextlib import closing

    with closing(
        sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as conn:
        conn.row_factory = sqlite3.Row
        records = conn.execute("""SELECT id, name,substr(title,1,95) title,cwd,rollout_path,source,
            model,reasoning_effort,approval_mode,sandbox_policy,updated_at_ms,updated_at
            FROM threads WHERE archived=0 AND thread_source='user' AND agent_path IS NULL
            AND attached_thread_parent_id IS NULL AND source IN ('cli','vscode','exec')
            ORDER BY coalesce(updated_at_ms,updated_at*1000) DESC""").fetchall()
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
            if not Path(r["cwd"]).is_absolute() or not isinstance(
                json.loads(r["sandbox_policy"]), dict
            ):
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
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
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
    turn = ctx = cfg = updated = None
    windows = {}
    limited_at = error = None
    reason = ""
    scope = "codex"
    terminal = False
    with open(path, "rb") as f:
        for line in f:
            if not line.endswith(b"\n"):
                raise ValueError("日志末行不完整")
            if not line.strip():
                continue
            j = json.loads(line)
            if not isinstance(j, dict) or not isinstance(j.get("payload"), dict):
                raise ValueError("Unsupported rollout record")
            if terminal and j.get("type") not in (
                "event_msg",
                "response_item",
                "turn_context",
            ):
                state = "unknown"
            # Only event envelopes and context metadata are relevant.
            if j["type"] not in ("event_msg", "turn_context"):
                if terminal and j["type"] == "response_item":
                    pay = j["payload"]
                    if pay.get("type") not in (
                        "function_call_output",
                        "custom_tool_call_output",
                        "local_shell_call_output",
                    ):
                        state = "unknown"
                continue
            p = j["payload"]
            event_time = dt.datetime.fromisoformat(j["timestamp"])
            if event_time.tzinfo is None:
                raise ValueError("Missing event timezone")
            updated = event_time.timestamp()
            if j["type"] == "turn_context":
                if p.get("turn_id") != turn or terminal:
                    state = "unknown"
                else:
                    ctx = p
                continue
            if j["type"] != "event_msg":
                continue
            k = p["type"]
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
                scope = "codex"
                turn = p.get("turn_id")
                ctx = limited_at = error = None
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
            elif terminal:
                state = "unknown"
    if state == "quota" and (not ctx or not cfg):
        state = "unknown"
        reason = "Missing Codex turn context or settings"
    if state == "running" and not ctx:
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
            t.update(
                state="unknown", reset=None, reason="Unsupported or changing rollout"
            )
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
                "clientInfo": {"name": "resume_manager", "version": "1.0"},
                "capabilities": {"experimentalApi": True},
            },
        )
        await ws.send('{"method":"initialized"}')
        return await call(2, method, params)


def request(method, **params):
    return asyncio.run(asyncio.wait_for(rpc(method, params), 10))


def transport(t, s):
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
    if SOCK.is_socket():
        d = request("thread/read", threadId=t["id"], includeTurns=False)["thread"]
        if (
            d["id"] != t["id"]
            or d["cwd"] != t["cwd"]
            or d.get("path") != t["path"]
            or d.get("parentThreadId")
            or d.get("attachedToThreadId")
        ):
            raise ValueError("会话标识不一致")
        status = d["status"]["type"]
        if status == "active":
            raise ValueError("守护进程报告运行中")
        if (
            status in ("idle", "systemError", "notLoaded")
            and d.get("model") == t["model"]
            and d.get("reasoningEffort") == t["reasoning_effort"]
        ):
            if status != "notLoaded":
                return "daemon"
            candidate = HOME / "thread-writer-locks" / (t["id"] + ".lock")
            if candidate.exists():
                with candidate.open("rb") as f:
                    fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return "daemon"
        raise ValueError("无法判断守护进程状态或线程模型已改变")
    lockfile = HOME / "thread-writer-locks" / (t["id"] + ".lock")
    if lockfile.exists():
        with lockfile.open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
    # Never expand custom rules into broader CLI flags. Local full access
    # also requires an explicit local opt-in, even for an unrestricted source.
    from runtime import CFG

    profile = c["permission_profile"]
    sandbox = c["sandbox_policy"]
    safe = sandbox == {"type": "read-only"} and profile == {"type": "read-only"}
    if CFG.get("allow_existing_full_access") is True:
        safe |= sandbox == {"type": "danger-full-access"} and profile == {
            "type": "disabled"
        }
    if (
        c["approval_policy"] not in ("never", "on-request")
        or a.get("runtime_workspace_roots") != [t["cwd"]]
        or c["approvals_reviewer"] not in ("user", "auto-review", "auto_review")
        or not safe
    ):
        raise ValueError("原守护线程未加载，不能安全复现自定义权限")
    return "local"
