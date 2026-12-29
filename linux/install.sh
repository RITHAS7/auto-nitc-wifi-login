#!/bin/sh
# Install or update NITC WiFi Auto Login on Linux.
#
# From the repository's linux directory:
#   sudo ./install.sh [options]
#
# From any terminal with internet access:
#   curl -fsSL --connect-timeout 10 https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/linux/install.sh | sudo bash
#
# Options are passed on to "nitc_wifi install", for example:
#   curl -fsSL <url> | sudo bash -s -- --poll-seconds 60
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: run the installer as root: sudo ./install.sh (or curl ... | sudo bash)" >&2
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 was not found. Install Python 3 (Ubuntu/Debian: sudo apt install python3)." >&2
    exit 1
fi

archive_url="${NITC_WIFI_ARCHIVE_URL:-https://github.com/RITHAS7/auto-nitc-wifi-login/archive/refs/heads/main.tar.gz}"

script_dir=""
if [ -n "${0:-}" ] && [ -f "$0" ]; then
    script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
fi
if [ -z "$script_dir" ] || [ ! -f "$script_dir/nitc_wifi/__main__.py" ]; then
    script_dir=""
fi

tmp_dir=""
cleanup() {
    if [ -n "$tmp_dir" ]; then
        rm -rf "$tmp_dir"
    fi
}
trap cleanup EXIT HUP INT TERM

# Piped from GitHub: download the repository snapshot and run the installer
# from its linux/ directory. A clone install runs directly from the local tree.
if [ -z "$script_dir" ]; then
    tmp_dir=$(mktemp -d "${TMPDIR:-/tmp}/nitc-wifi-install.XXXXXX")
    archive="$tmp_dir/repo.tar.gz"
    echo "Downloading NITC WiFi Auto Login from GitHub..."
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --connect-timeout 10 --max-time 60 "$archive_url" -o "$archive"
    elif command -v wget >/dev/null 2>&1; then
        wget -q --timeout=60 -O "$archive" "$archive_url"
    else
        echo "ERROR: curl or wget is required to download the installer." >&2
        exit 1
    fi
    mkdir -p "$tmp_dir/src"
    if ! tar -xzf "$archive" -C "$tmp_dir/src"; then
        echo "ERROR: could not extract the downloaded archive." >&2
        exit 1
    fi
    for candidate in "$tmp_dir"/src/*/linux; do
        if [ -f "$candidate/nitc_wifi/__main__.py" ]; then
            script_dir="$candidate"
            break
        fi
    done
    if [ -z "$script_dir" ]; then
        echo "ERROR: the downloaded archive does not contain linux/nitc_wifi." >&2
        exit 1
    fi
fi

export PYTHONPATH="$script_dir${PYTHONPATH:+:$PYTHONPATH}"

# When this script is piped, stdin is the script itself. Reattach interactive
# prompts to the terminal unless the caller asked for stdin-based input.
interactive=1
for arg in "$@"; do
    case "$arg" in
        --password-stdin|--non-interactive)
            interactive=0
            ;;
    esac
done

status=0
if [ "$interactive" -eq 1 ] && [ ! -t 0 ] && ( : < /dev/tty ) 2>/dev/null; then
    python3 -m nitc_wifi install "$@" < /dev/tty || status=$?
else
    python3 -m nitc_wifi install "$@" || status=$?
fi
exit "$status"
