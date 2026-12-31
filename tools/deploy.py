"""User-only installer. Never adopt an unrelated launcher or deployment."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home()
APP = HOME / ".local/share/codex-resume-manager"
CLI = HOME / ".local/bin/codex-resume"
ENTRY = HOME / ".local/share/applications/codex-resume-manager.desktop"
MARK = "X-Codex-Resume-Manager=true"
STATE = HOME / ".local/state/codex-resume-manager"
FILES = (
    "src/cli.py",
    "src/watch.py",
    "src/runtime.py",
    "src/engine.py",
    "src/sessions.py",
    "src/gui.py",
    "src/prompt.txt",
    "assets/icon.svg",
    "README.zh-CN.md",
    "LICENSE",
)
HINT = "Install Python 3.11+, venv, GTK 3, PyGObject, librsvg and python3-websockets. See docs/installation.md."


def desktop():
    if shutil.which("xdg-user-dir"):
        val = subprocess.run(
            ["xdg-user-dir", "DESKTOP"], text=True, capture_output=True
        ).stdout.strip()
        if val and Path(val).is_absolute():
            return Path(val) if Path(val) != HOME else None
    return next(
        (HOME / x for x in ("Desktop", "桌面") if (HOME / x).is_dir()), HOME / "Desktop"
    )


def owned(path):
    return (
        path.is_file()
        and not path.is_symlink()
        and MARK in path.read_text().splitlines()
    )


def write(dest, text, mode):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=dest.parent, delete=False) as f:
        f.write(text)
    temp = Path(f.name)
    temp.chmod(mode)
    temp.replace(dest)


def deploy(remove):
    manifest = APP / ".desktop-paths"
    if APP.is_symlink() or (APP.exists() and not manifest.is_file()):
        sys.exit("Unmanaged installation directory. Choose a clean user installation.")
    previous = (
        [Path(x) for x in manifest.read_text().splitlines()]
        if manifest.exists()
        else []
    )
    if remove:
        for path in (STATE / "plans").glob("*.json"):
            if json.loads(path.read_text())["status"] in (
                "等待中",
                "运行中",
                "正在停止",
                "取消后续",
            ):
                sys.exit(
                    "Cancel active plans and wait for workers before uninstalling."
                )
        for file in previous:
            if file.name == ENTRY.name and owned(file):
                file.unlink()
        if CLI.is_symlink() and CLI.readlink() == APP / "launch":
            CLI.unlink()
        if manifest.exists():
            for file in [*FILES, "launch", ".desktop-paths"]:
                (APP / file).unlink(missing_ok=True)
            if (APP / "env").exists():
                shutil.rmtree(APP / "env")
            for path in (APP / "assets", APP / "src", APP):
                if path.is_dir() and not any(path.iterdir()):
                    path.rmdir()
        print(
            "Removed manager files. Local plans, config, logs and Codex data retained."
        )
        return
    if CLI.is_symlink():
        if CLI.readlink() != APP / "launch":
            sys.exit(f"Unrelated launcher exists: {CLI}. Install stopped.")
    elif CLI.exists():
        sys.exit(f"Unrelated file exists: {CLI}. Install stopped.")
    if sys.version_info < (3, 11):
        sys.exit(HINT)
    sys.path.insert(0, str(ROOT / "src"))
    import runtime

    if not runtime.CODEX.is_file() or not os.access(runtime.CODEX, os.X_OK):
        sys.exit("Install Codex CLI or set CODEX_BIN to its absolute path.")
    try:
        runtime.check_cli()
    except ValueError as error:
        print("Warning:", error, file=sys.stderr)
    if (
        not shutil.which("systemctl")
        or subprocess.run(
            ["systemctl", "--user", "show", "-p", "Version", "--value"],
            stdout=subprocess.DEVNULL,
        ).returncode
    ):
        sys.exit("Start a user systemd session and check systemctl --user status.")
    desk = desktop()
    entries = {ENTRY}
    if desk:
        entries.add(desk / ENTRY.name)
    for dest in entries:
        if dest.is_symlink() or (dest.exists() and not owned(dest)):
            sys.exit(f"Unmanaged shortcut: {dest}")
    for name in FILES:
        if not (ROOT / name).is_file():
            sys.exit(f"Incomplete source tree: {name}")
    env = APP / "env"
    python = env / "bin/python3"
    # Use distro GTK bindings read-only. No pip or system Python writes.
    if not python.exists():
        import venv

        try:
            venv.EnvBuilder(system_site_packages=True, with_pip=False).create(env)
        except Exception:
            if not manifest.exists() and env.is_dir():
                shutil.rmtree(env)
            if APP.exists() and not any(APP.iterdir()):
                APP.rmdir()
            raise
    try:
        subprocess.run(
            [
                python,
                "-s",
                "-B",
                "-c",
                """import gi,websockets,sqlite3
gi.require_version('Gtk','3.0')
from gi.repository import Gtk,GdkPixbuf
GdkPixbuf.Pixbuf.new_from_file('assets/icon.svg')""",
            ],
            cwd=ROOT,
            check=True,
        )
    except subprocess.CalledProcessError:
        if not manifest.exists():
            shutil.rmtree(env)
            APP.rmdir()
        sys.exit(HINT)
    write(manifest, "".join(str(p) + "\n" for p in entries), 0o600)
    for name in FILES:
        write(APP / name, (ROOT / name).read_text(), 0o600)
    launcher = f"""#!/bin/sh
umask 077
unset PYTHONHOME PYTHONPATH
export PATH={shlex.quote(str(runtime.CODEX.parent))}:"$PATH"
export CRM_INSTALLED_BIN={shlex.quote(str(runtime.CODEX))}
exec {shlex.quote(str(python))} -s -B {shlex.quote(str(APP / "src/cli.py"))} "$@"
"""
    write(APP / "launch", launcher, 0o700)
    CLI.parent.mkdir(parents=True, exist_ok=True)
    if not CLI.is_symlink():
        CLI.symlink_to(APP / "launch")
    arg = str(CLI).replace("%", "%%")
    for c in ("\\", '"', "`", "$"):
        arg = arg.replace(c, "\\" + c)
    arg = arg.replace("\\", "\\\\")
    entry = f"""[Desktop Entry]
Type=Application
Name=Codex 续跑管理器
Name[en]=Codex Resume Manager
Name[zh_CN]=Codex 续跑管理器
Exec="{arg}" gui
Icon={APP}/assets/icon.svg
Terminal=false
StartupWMClass=Codex-resume
Categories=Development;
{MARK}
"""
    for dest in entries:
        write(dest, entry, 0o700)
    for old in set(previous) - entries:
        if old.name == ENTRY.name and owned(old):
            old.unlink()
    print(
        f"Installed. Run {CLI} or open Codex Resume Manager from the application menu."
    )


if __name__ == "__main__":
    try:
        deploy(sys.argv[1] == "uninstall")
    except Exception as error:
        sys.exit(f"Deployment failed: {error}. {HINT}")
