#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
export PYTHONDONTWRITEBYTECODE=1
/usr/bin/python3 -s -B tests/test_quota.py
xvfb-run -a -s "-screen 0 1800x1100x24" /usr/bin/python3 -s -B tests/test_manager.py
timeout 35 xvfb-run -a -s "-screen 0 1800x1100x24" /usr/bin/python3 -s -B tests/gui_smoke.py "$@"
