"""Per-user locations. Keep code, plans and Codex's own data separate."""

import json
import os
import shutil
import subprocess
from pathlib import Path

BASE = Path(__file__).resolve().parent
USER = Path.home()
DATA = USER / ".local/state/codex-resume-manager"
CONFIG = USER / ".config/codex-resume-manager/config.json"
TEST = (BASE / "mock-only").is_file()
if TEST:
    DATA = BASE
    CONFIG = BASE / "config.json"
CFG = dict(wait_hours=5, fallback_hours=5, buffer_minutes=5)
if CONFIG.is_file():
    CFG.update(json.loads(CONFIG.read_text()))
for key in ("wait_hours", "fallback_hours", "buffer_minutes"):
    value = CFG[key]
    if not isinstance(value, (float, int)) or not (
        0 <= value <= 10080 if key == "buffer_minutes" else 0.001 <= value <= 8760
    ):
        raise ValueError(f"Invalid configuration: {key}")
HOME = (
    Path(os.environ.get("CODEX_HOME") or CFG.get("codex_home") or USER / ".codex")
    .expanduser()
    .resolve()
)
if TEST:
    HOME = BASE / "fake-home"
os.environ["CODEX_HOME"] = str(HOME)
candidates = [USER / ".local/bin/codex", HOME / "packages/standalone/current/bin/codex"]
exe = (
    os.getenv("CODEX_BIN")
    or CFG.get("codex")
    or os.getenv("CRM_INSTALLED_BIN")
    or shutil.which("codex")
)
CODEX = (
    Path(exe).expanduser()
    if exe
    else next((x for x in candidates if x.is_file()), candidates[0])
)


def check_cli():
    if not CODEX.is_absolute() or not os.access(CODEX, os.X_OK):
        raise ValueError(
            "Codex CLI unavailable. Set CODEX_BIN to an absolute executable path."
        )
    version = subprocess.run(
        [CODEX, "--version"], text=True, capture_output=True, timeout=10
    )
    if version.returncode or version.stdout.strip() != "codex-cli 0.180.0":
        raise ValueError(
            "Unsupported Codex CLI. Expected codex-cli 0.180.0. Resume disabled."
        )


CFG["codex"] = str(CODEX)
