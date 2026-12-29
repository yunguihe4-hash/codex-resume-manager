#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if [[ -d .git || -f .git ]]; then
    git pull --ff-only
else
    echo "Installing the current source tree. For a newer version unpack that release first."
fi
exec bash install.sh
