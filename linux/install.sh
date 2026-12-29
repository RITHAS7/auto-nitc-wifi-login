#!/bin/sh
# Install or update NITC WiFi Auto Login on Linux.
# Run once as root from the repository's linux directory:
#   sudo ./install.sh [options]
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: run the installer as root: sudo ./install.sh" >&2
    exit 1
fi

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 was not found. Install Python 3 (Ubuntu/Debian: sudo apt install python3)." >&2
    exit 1
fi

export PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m nitc_wifi install "$@"
