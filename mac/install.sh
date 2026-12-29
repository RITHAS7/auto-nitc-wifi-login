#!/bin/bash
# NITC WiFi Auto Login - macOS installer.
#
#   echo "Downloading from GitHub..."; curl -fsSL --connect-timeout 10 https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/mac/install.sh | bash
#
# Options are passed on to "nitc-wifi install", for example:
#   curl -fsSL <url> | bash -s -- --poll-seconds 60
#
# From a clone, run: ./mac/install.sh
# Needs only what macOS ships with. Do not run it with sudo.

set -euo pipefail

fail() {
    printf 'ERROR: %s\n' "$1" >&2
    exit 1
}

# Everything is in a function so that a partly downloaded script does nothing.
main() {
    local base_url="${NITC_WIFI_BASE_URL:-https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main}"
    local install_dir="$HOME/.nitc-wifi"
    local source_file="${BASH_SOURCE[0]:-}"
    local local_app="" new_app

    printf '\nInstalling NITC WiFi Auto Login\n\n'
    [ "$(uname -s)" = "Darwin" ] || fail "This installer is for macOS. On Windows, use windows/install.cmd; on Linux, use linux/install.sh."
    [ "$(id -u)" -ne 0 ] || fail "Run this as your normal user, without sudo."
    [ -x /usr/bin/perl ] || fail "/usr/bin/perl is missing; it normally ships with macOS."

    # Run from a clone: use the file next to this script. Piped: download it.
    if [ -n "$source_file" ] && [ -f "$source_file" ]; then
        local_app="$(cd "$(dirname "$source_file")" && pwd)/nitc-wifi"
    fi

    mkdir -p "$install_dir"
    chmod 700 "$install_dir"
    new_app="$install_dir/nitc-wifi.new"
    if [ -n "$local_app" ] && [ -f "$local_app" ]; then
        cp "$local_app" "$new_app"
    else
        echo "Downloading the app from GitHub..."
        /usr/bin/curl -fL --progress-bar --connect-timeout 10 --max-time 60 "$base_url/mac/nitc-wifi" -o "$new_app" ||
            fail "No internet access. Sign in to the WiFi portal in your browser (or use a phone hotspot), then run this again."
    fi
    /usr/bin/perl -c "$new_app" >/dev/null 2>&1 || fail "The downloaded file is damaged. Please try again."
    chmod 700 "$new_app"
    mv -f "$new_app" "$install_dir/nitc-wifi"
    echo "✓ App downloaded"

    "$install_dir/nitc-wifi" install "$@"
}

main "$@"
