#!/bin/sh
# Uninstall NITC WiFi Auto Login from Linux.
#   sudo ./uninstall.sh [--user USER]
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: run the uninstaller as root: sudo ./uninstall.sh" >&2
    exit 1
fi

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 was not found. Install Python 3 (Ubuntu/Debian: sudo apt install python3)." >&2
    exit 1
fi

export PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m nitc_wifi uninstall "$@"
