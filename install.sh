#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
[[ $(uname -s) == Linux ]] || { echo "Linux is required." >&2; exit 1; }
python=${CRM_PYTHON:-/usr/bin/python3}
[[ -x "$python" ]] || python=$(command -v python3 || true)
[[ -x "$python" ]] || { echo "Install Python 3.11+ first." >&2; exit 1; }
unset PYTHONPATH PYTHONHOME
exec "$python" -s -B tools/deploy.py install
