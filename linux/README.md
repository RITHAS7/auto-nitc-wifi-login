# NITC WiFi Auto Login for Linux

Native Linux version of NITC WiFi Auto Login. It checks whether the configured
campus Wi-Fi network (`MBH2_WiFi` by default) is connected and online, and signs
in through the NITC captive portal when needed.

This is the Linux companion to the Windows version in
[`../windows/`](../windows/README.md) and the macOS version in
[`../mac/`](../mac/README.md). The repository root
[`README.md`](../README.md) gives a unified overview of all platforms; this
file documents Linux setup, modes and behavior. Everything for Linux lives in
this `linux/` directory.

> **Status:** the Python app, portal logic, installers, systemd units and hooks
> are covered by unit tests and a local mock captive portal. Real Wi-Fi
> switching, real systemd services, and the campus portal have not yet been
> tested on campus hardware. Try it on one machine first and check
> `nitc-wifi status` and the log file.

## Requirements

- A systemd-based Linux distribution. Ubuntu 24.04 LTS is the reference target;
  other systemd distributions are detected and supported where their tools
  match. Non-systemd distributions are out of scope.
- Python 3 (standard library only; no `pip` packages are needed).
- A supported Wi-Fi backend, detected in this order:
  1. NetworkManager (`nmcli`) - recommended
  2. `wpa_supplicant` (`wpa_cli`)
  3. `iwd` (`iwctl`)
- For **Standard mode**: `secret-tool` from `libsecret-tools` (usually already
  installed on a desktop; otherwise `sudo apt install libsecret-tools`).
- For **Full mode**: `systemd-creds` (part of systemd; TPM-backed encryption is
  used when available, with a host-key fallback) and root access.

If none of `nmcli`, `wpa_cli` or `iwctl` is installed/usable, installation
stops with a clear error. You can override detection with
`NITC_WIFI_BACKEND=nmcli|wpa_cli|iwctl` and `NITC_WIFI_IFACE=wlan0` if needed.

## Install

From the `linux/` directory:

```bash
sudo ./install.sh
```

By default this installs **Standard mode** for the desktop user who invoked
`sudo` (`SUDO_USER`). Standard mode:

- creates an open Wi-Fi auto-connect profile for the configured SSID;
- stores the NITC password in the user's desktop keyring through `secret-tool`
  (libsecret);
- installs an app copy and launcher;
- installs a systemd **user** service and timer (`nitc-wifi.service`,
  `nitc-wifi.timer`) that run every 2 minutes, at login, and after the timer is
  started;
- reads the password from the login keyring when it needs to sign in.

Install **Full mode** if you want the app to run as root and actively connect to
the configured SSID when it is in range:

```bash
sudo ./install.sh --mode full
```

Full mode:

- creates the same kind of open Wi-Fi profile;
- encrypts the username and password with `systemd-creds` into a
  root-only credential file;
- installs a **system** service and timer run as root;
- installs a network-up dispatcher hook (NetworkManager, ifupdown, or
  systemd-networkd-dispatcher, matching the detected backend) that starts the
  service when networking comes up;
- actively switches to the configured SSID when it is visible, in addition to
  signing in through the portal.

The Wi-Fi profile itself is an open network profile (matching the open
`MBH2_WiFi` network). It does not store the portal password.

### Installer options

```text
sudo ./install.sh [--mode standard|full]
                  [--user USER] [--ssid SSID] [--profile-name NAME]
                  [--portal-url URL] [--poll-minutes N] [--iface IFACE]
                  [--username USERNAME] [--password-stdin]
                  [--non-interactive] [--keep-credentials] [--skip-start]
```

- Without `--mode`, a re-run keeps the existing mode if already installed;
  otherwise Standard mode is used.
- Without `--username` / password options, the installer prompts interactively
  (the password prompt is hidden). Existing saved credentials can be kept when
  re-running.
- `--password-stdin` reads the password from standard input on one line, which
  is useful for non-interactive installs. The password is never passed as a
  command-line argument.
- `--portal-url` must use an allowed NITC/private host (`nitc.ac.in`,
  `*.nitc.ac.in`, private IPv4 ranges, loopback, link-local).
- `--poll-minutes` defaults to 2 (allowed range 1-1440).
- For Standard mode, run the installer from a terminal inside the user's
  desktop session so the login keyring is unlocked and `secret-tool` can save
  the password.
- Re-run `sudo ./install.sh` to change credentials, mode, or settings.

## Installed paths

| Purpose | Path |
| --- | --- |
| App files | `/usr/local/lib/nitc-wifi/` |
| Launcher | `/usr/local/bin/nitc-wifi` |
| Configuration (no secrets, 0644) | `/etc/nitc-wifi/config.json` |
| Full mode system units | `/etc/systemd/system/nitc-wifi.{service,timer}` |
| Standard mode user units | `/etc/systemd/user/nitc-wifi.{service,timer}` |
| Full mode state/log | `/var/lib/nitc-wifi/` |
| Standard mode state/log | `~/.local/state/nitc-wifi/` |
| Full mode encrypted credentials | `/etc/credstore.encrypted/nitc-wifi.cred` |
| Full mode network hooks | `/etc/NetworkManager/dispatcher.d/90-nitc-wifi`, `/etc/network/if-up.d/nitc-wifi`, or `/etc/networkd-dispatcher/routable.d/90-nitc-wifi` |
| Backend profiles | managed by the detected backend (`nmcli`, `wpa_supplicant.conf` block, or `/var/lib/iwd/<ssid>.open`) |

`config.json` contains only non-secret settings (`Version`, `Mode`, `Ssid`,
`ProfileName`, `PortalUrl`, `ProbeUrl`, `ProbeIpUrl`, `ActiveConnect`,
`PollMinutes`, `Username`, `TargetUser`, `Interface`, `Backend`, `StateDir`,
`InstalledAt`).

The installer never writes the password to config, state, logs or the command
line. Standard mode stores it in libsecret under service `nitc-wifi` and
attribute `username=<NITC username>`. Full mode stores JSON
`{Username, Password}` encrypted with `systemd-creds` under the credential name
`nitc-wifi-creds`. Logs redact password-like query fields and strip newlines.

## Behavior

- Runs once at timer start, every 2 minutes, and from network-up hooks in Full
  mode.
- If not connected to the target SSID: logs a transition to waiting state; in
  Full mode with `ActiveConnect` it scans, connects when the SSID is visible,
  and logs rate-limited warnings when it cannot connect or is out of range.
- On the target SSID: probes connectivity; if online, records state and exits.
- On a captive portal: uses the same portal parsing as the Windows app,
  including HTML forms, GET forms, cookies, meta/JS redirects, terms
  interstitials, Sophos `httpclient.html` pages, and a direct pfSense POST
  fallback when no login form is found.
- Only submits credentials to allowed portal hosts; redirect `Referer` headers
  strip query strings so GET-form credentials are not leaked.
- Never submits logout/disconnect forms, and verifies login success by probing
  for internet access after submitting (`Signed in.`, `Portal rejected the
  credentials.`, `Submitted, but still offline.`, or
  `No login form found on <host>.`).
- Uses the same 90 second login budget and final 30 second probe/verification
  budget as the Windows version.
- State and logs live in the mode's state directory. Logs rotate at 512 KiB;
  repeated warnings are rate-limited using state timestamps.

## Commands

```bash
# Check current status and last run information (add --json for JSON)
nitc-wifi status

# Run a check manually
nitc-wifi run --mode standard     # as the desktop user
sudo nitc-wifi run --mode full    # as root

# Show logs
tail -n 100 ~/.local/state/nitc-wifi/nitc-wifi.log   # Standard
sudo tail -n 100 /var/lib/nitc-wifi/nitc-wifi.log    # Full
```

The installer prints the exact status/run commands for the selected mode.

## Uninstall

```bash
sudo ./uninstall.sh
```

You can also pass `--user USER` for Standard mode if `SUDO_USER` is not
available. The uninstaller removes the managed Wi-Fi profile (only the exact
configured profile name; for `wpa_supplicant` it removes only the marked managed
block; for `iwd` only a profile carrying the managed marker), stops and removes
the systemd units and hooks it installed, removes stored credentials, removes
the config, app files, and state/log directory. It refuses to remove unrelated
profiles or files without the app's markers. If the Wi-Fi profile cannot be
removed because the backend or adapter is unavailable, the uninstaller prints a
warning, continues removing the rest of the installation, and exits with status
1 so you know to remove the leftover profile manually.

## Testing

The tests use only the Python standard library and the local mock portal in
`tests/mock_portal.py`; they do not touch real Wi-Fi or system services.

```bash
cd linux
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -v
```

Unit tests cover portal parsing/login scenarios, config/state/log/redaction,
backends with fake commands, credentials with injected runners, runner flow,
installer/uninstaller in temporary root directories, and CLI helpers.
`tests/mock_portal.py` is a standalone copy of the mock portal used by the
Windows and macOS test suites so the Linux tests do not depend on the other
platform folders.

## Known limitations / not yet verified on real hardware

- Real NetworkManager, `wpa_supplicant`, `iwd`, `secret-tool`, `systemd-creds`,
  systemd user/system services, and network dispatcher hooks cannot be fully
  exercised in this development environment; they are covered with fakes and
  syntax checks only.
- The real NITC campus captive portal and Wi-Fi behavior have not been tested on
  campus yet. Test on a machine on campus and inspect `nitc-wifi status` and the
  log if anything does not behave as expected.
- Open-network profile creation assumes the campus Wi-Fi is open as on Windows.
  If your campus network uses enterprise authentication, the profile section in
  the relevant backend adapter needs adapting.
- Non-systemd Linux distributions are not supported.
