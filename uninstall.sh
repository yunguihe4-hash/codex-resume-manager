#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
unset PYTHONPATH PYTHONHOME
exec "${CRM_PYTHON:-/usr/bin/python3}" -s -B tools/deploy.py uninstall
