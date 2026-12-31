"""Isolated Codex 0.180.0 + tmux + loopback Responses API. Never uses a real account."""

import json, subprocess as sp, os, time, sys, tempfile, shutil, threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.umask(0o077)
case = sys.argv[1]
root = Path(tempfile.mkdtemp(prefix="crm-"))
print(case, root, flush=True)
home = root / "home"
cwd = root / "project"
cfg = home / ".codex"
for d in (home, cwd, cfg):
    d.mkdir()
codex = str(Path(shutil.which("codex")).resolve())
env = dict(
    HOME=str(home),
    CODEX_HOME=str(cfg),
    PATH="/usr/local/bin:/usr/bin:/bin",
    LANG="C.UTF-8",
    TERM="xterm-256color",
    NO_PROXY="127.0.0.1,localhost",
    HTTP_PROXY="http://127.0.0.1:1",
    HTTPS_PROXY="http://127.0.0.1:1",
)
env["CODEX_BIN"] = codex
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.clear()
os.environ.update(env)
import sessions as S, engine as E

assert S.HOME == cfg and E.PLANS.is_relative_to(home)
E.arm = E.disarm = lambda p: None
E.start_watch = lambda *a: None
reset = int(time.time() + 400)
hits = []
resumes = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        print("POST", self.path, len(body), flush=True)
        if "/responses" not in self.path:
            self.send_error(404)
            return
        text = body.decode("utf8", "ignore")
        last = json.loads(text)["input"][-1]["content"][0]["text"]
        if last == "LOCAL_ONLY_TEST":
            hits.append("quota")
        if last.startswith("[codex-resume "):
            resumes.append("LOCAL_ONLY_TEST" in text)

        if (
            "--stop" in sys.argv
            and last.startswith("[codex-resume ")
            and len(resumes) == 1
        ):
            time.sleep(15)
            return
        if last == "LOCAL_ONLY_TEST" or (
            ("--again" in sys.argv or "--boundary" in sys.argv)
            and last.startswith("[codex-resume ")
            and len(resumes) <= (3 if "--boundary" in sys.argv else 1)
        ):
            boundary = (
                reset
                if last == "LOCAL_ONLY_TEST" or "--boundary" in sys.argv
                else reset + 600
            )
            msg = json.dumps(
                {
                    "error": {
                        "type": "usage_limit_reached",
                        "code": "usage_limit_exceeded",
                        "message": "Usage limit exceeded",
                        "resets_at": boundary,
                        "resets_in_seconds": int(boundary - time.time()),
                    }
                }
            ).encode()
            self.send_response(429)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        item = {
            "type": "message",
            "id": "msg_1",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "LOCAL_ONLY_SUCCESS"}],
        }
        for r in [
            dict(type="response.created", response={"id": "resp_1"}),
            dict(type="response.output_item.done", item=item),
            dict(
                type="response.completed",
                response={"id": "resp_1", "status": "completed", "output": [item]},
            ),
        ]:
            self.wfile.write(
                ("event: " + r["type"] + "\ndata: " + json.dumps(r) + "\n\n").encode()
            )

    def do_GET(self):
        self.send_error(404)


http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=http.serve_forever, daemon=True).start()
full = 'sandbox_mode="danger-full-access"\napproval_policy="never"\n'
(cfg / "config.toml").write_text((full if case == "G" else "") + f"""model="gpt-5.2"
model_reasoning_effort="high"
cli_auth_credentials_store="file"
openai_base_url="http://127.0.0.1:{http.server_port}/v1"
analytics.enabled=false
check_for_update_on_startup=false
[projects."{cwd}"]
trust_level="trusted"
[projects."{home}"]
trust_level="trusted"
""")
(cfg / "auth.json").write_text(
    json.dumps({"OPENAI_API_KEY": "local-only", "tokens": None, "last_refresh": None})
)
binpath = cfg / "packages/app-server-daemon/current/bin"
binpath.mkdir(parents=True)
(binpath / "codex").symlink_to(codex)
daemon = cfg / "app-server-daemon"
daemon.mkdir()
(daemon / "settings.json").write_text(
    json.dumps(dict(shutdownGraceSeconds=0, updater=dict(autoUpdateEnabled=False)))
)
mux = ["tmux", "-S", str(root / "mux"), "-f", "/dev/null"]
cd = ["--cd", str(cwd)]
b = ["--dangerously-bypass-approvals-and-sandbox"]
c = ["--sandbox", "danger-full-access", "--ask-for-approval", "never"]
d = ["-c", 'sandbox_mode="danger-full-access"', "-c", 'approval_policy="never"']
args = dict(
    A=[],
    B=b,
    C=c,
    D=d,
    E=cd,
    F=[],
    G=[],
    H=cd + b,
    I=cd + c,
    J=cd + d,
    K=c[:2],
    L=c[2:],
    M=d[:2],
    N=d[2:],
    O=["-c", "suppress_unstable_features_warning=true"],
    P=["--no-daemon"],
)[case]


def stop():
    if (daemon / "daemon.pid").exists():
        sp.run([codex, "app-server", "daemon", "stop"], env=env, cwd=cwd, timeout=20)


def close():
    sp.run(mux + ["kill-session", "-t", "sim"], env=env, stderr=sp.DEVNULL)


try:
    sp.run(
        mux
        + [
            "new-session",
            "-d",
            "-s",
            "sim",
            "-x",
            "160",
            "-y",
            "46",
            codex,
            *args,
            "LOCAL_ONLY_TEST",
        ],
        cwd=home if "--cd" in args else cwd,
        env=env,
        check=True,
    )
    for _ in range(220):
        if hits and list((cfg / "sessions").rglob("*.jsonl")):
            break
        time.sleep(0.1)
    time.sleep(0.8)
    scr = sp.run(
        mux + ["capture-pane", "-pt", "sim"], env=env, capture_output=True, text=True
    )
    if not hits:
        print(scr.stdout)
        raise AssertionError
    (t,) = S.catalog().values()
    s = S.snapshot(t)
    sid = t["id"]
    owner = S.lock_owner(S.writer_path(sid))
    pidfile = daemon / "daemon.pid"
    server = json.loads(pidfile.read_text())["pid"] if pidfile.is_file() else None
    print(
        "RESULT",
        case,
        s["state"],
        t["approval_mode"],
        s["ctx"]["sandbox_policy"],
        owner,
        server,
        owner == server,
        str(cwd) == t["cwd"],
        s["reset"],
    )
    assert s["state"] == "quota" and owner and t["cwd"] == str(cwd) and s["reset"]
    shared = case not in "DJMNP"
    assert (server == owner) == shared
    pane = int(
        sp.check_output(
            mux + ["display-message", "-p", "-t", "sim", "#{pane_pid}"], env=env
        )
    )
    assert owner == (server if shared else pane)
    assert (
        s["ctx"]["approval_policy"]
        == t["approval_mode"]
        == ("never" if case in "BCDGHIJLN" else "on-request")
    )
    assert s["ctx"]["sandbox_policy"]["type"] == (
        "danger-full-access" if case in "BCDGHIJKM" else "workspace-write"
    )
    clock = [time.time()]
    E.time = type(
        "Clock",
        (),
        dict(
            time=lambda: clock[0],
            sleep=time.sleep,
            clock_gettime=lambda _: clock[0],
            CLOCK_BOOTTIME=0,
        ),
    )
    p = E.proposal(
        [dict(t, turn=s["turn"], state=s["state"])],
        kind="manual",
        manual=int(clock[0]) + 4,
        buffer=0,
    )
    key = E.create(p)

    def preflight():
        ok, msg = E.preflight(sid, dict(E.load(key)["targets"][sid], registered=True))
        print("preflight", ok, msg.splitlines()[-2:])
        return ok

    assert preflight() == shared
    clock[0] = p["due"]
    E.worker(key)
    assert not resumes and E.load(key)["targets"][sid]["next_at"] == s["reset"]
    clock[0] = s["reset"]
    cold = "--cold" in sys.argv
    manual = "--manual" in sys.argv
    if not shared:
        E.worker(key)
        target = E.load(key)["targets"][sid]
        assert (
            not resumes
            and target["attempts"] == 0
            and target["waiting_for"] == "codex_writer_lock"
        )
    if cold or not shared:
        close()
        if cold:
            stop()
        for _ in range(100):
            if not S.lock_owner(S.writer_path(sid)):
                break
            time.sleep(0.1)
        assert not S.lock_owner(S.writer_path(sid))
        if "--drift" in sys.argv:
            config = cfg / "config.toml"
            config.write_text(
                (
                    full
                    if case in "AEFLNOP"
                    else 'sandbox_mode="read-only"\napproval_policy="on-request"\n'
                )
                + config.read_text().removeprefix(full)
            )
        clock[0] += 10
        assert preflight()
    if "--detach" in sys.argv:
        close()
        for _ in range(100):
            if not Path("/proc", str(pane)).exists():
                break
            time.sleep(0.05)
        assert not Path("/proc", str(pane)).exists()
        assert preflight()
    if manual:
        S.request(
            "turn/start", threadId=sid, input=[dict(type="text", text="LOCAL_MANUAL")]
        )
        for _ in range(150):
            if S.snapshot(t)["state"] == "completed":
                break
            time.sleep(0.1)
    if "--stop" in sys.argv:
        job = threading.Thread(target=E.worker, args=(key,))
        job.start()
        for _ in range(300):
            if resumes:
                break
            time.sleep(0.05)
        target = E.load(key)["targets"][sid]
        assert resumes and E.control(
            key, "stop", {sid: (E.run_id(target), target.get("generation", 0))}
        )
        job.join(22)
        saved = E.load(key)["targets"][sid]
        print("stop result", saved["result"], saved.get("stop_note"))
        assert saved.get("stopped") and S.snapshot(t)["state"] == "aborted"
        assert S.lock_owner(S.writer_path(sid)) == server
        sp.run(mux + ["has-session", "-t", "sim"], check=True, env=env)
        print("PASS stopped only manager turn")
        sys.exit(0)
    if "--boundary" in sys.argv:
        for n, delay in enumerate((60, 120, 300), 1):
            E.worker(key)
            rejected = E.load(key)["targets"][sid]
            assert (
                rejected["pending"]
                and rejected["count"] == 0
                and rejected["starts"] == n
            )
            assert rejected["next_at"] == clock[0] + delay, (
                rejected["result"],
                rejected["next_at"],
                clock[0],
            )
            assert E.barrier("codex") == rejected["next_at"]
            assert S.lock_owner(S.writer_path(sid)) == server
            clock[0] = rejected["next_at"]
    if "--again" in sys.argv:
        E.worker(key)
        rejected = E.load(key)["targets"][sid]
        print(
            "again",
            rejected["result"],
            rejected["count"],
            rejected["starts"],
            rejected["next_at"],
        )
        assert (
            rejected["pending"]
            and rejected["count"] == 0
            and rejected["starts"] == 1
            and rejected["next_at"] > clock[0]
        )
        clock[0] = rejected["next_at"]
    E.worker(key)
    E.worker(key)
    saved = E.load(key)["targets"][sid]
    print("outcome", saved["result"], resumes)
    if manual:
        assert not resumes and not saved["starts"] and "手动" in saved["result"]
    else:
        expected = 4 if "--boundary" in sys.argv else 2 if "--again" in sys.argv else 1
        assert (
            resumes == [True] * expected
            and saved["starts"] == expected
            and saved["count"] == saved["successes"] == 1
            and not saved["pending"]
        )
    (final,) = S.catalog().values()
    assert final["id"] == sid and final["cwd"] == str(cwd)
    end = S.snapshot(final)
    assert end["state"] == "completed" and end["turn"] != s["turn"]
    for k in [
        "model",
        "effort",
        "approval_policy",
        "approvals_reviewer",
        "permission_profile",
        "sandbox_policy",
        "cwd",
    ]:
        assert s["ctx"][k] == end["ctx"][k], (k, s["ctx"][k], end["ctx"][k])
    if shared and not cold and "--detach" not in sys.argv:
        assert S.lock_owner(S.writer_path(sid)) == server
        sp.run(mux + ["has-session", "-t", "sim"], check=True, env=env)
    print("PASS", case, sys.argv[2:] or ("open" if shared else "exit"))
finally:
    close()
    stop()
    http.shutdown()
    http.server_close()
    if sys.exc_info()[0] in (None, SystemExit) and not (daemon / "daemon.pid").exists():
        shutil.rmtree(root)
