# NITC WiFi Auto Login for Linux

Native Linux version of NITC WiFi Auto Login. It checks whether the configured
campus Wi-Fi network (`MBH2_WiFi` by default) is connected and online, and signs
in through the NITC captive portal when needed.

This is the Linux companion to the Windows version in
[`../windows/`](../windows/README.md) and the macOS version in
[`../mac/`](../mac/README.md). The repository root
[`README.md`](../README.md) gives a unified overview of all platforms; this
file documents Linux setup and behavior. Everything for Linux lives in this
`linux/` directory.

> **Status:** the Python app, portal logic, installer, systemd user units, and
> mock captive portal scenarios are covered by unit tests. Real Wi-Fi, real
> systemd user services, the desktop keyring, and the campus portal have not yet
> been tested on campus hardware. Try it on one machine first and check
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
- `secret-tool` from `libsecret-tools` (usually already installed on a desktop;
  otherwise `sudo apt install libsecret-tools`).

If none of `nmcli`, `wpa_cli` or `iwctl` is installed/usable, installation
stops with a clear error. You can override detection with
`NITC_WIFI_BACKEND=nmcli|wpa_cli|iwctl` and `NITC_WIFI_IFACE=wlan0` if needed.

## Install

From any terminal with internet access:

```bash
echo "Downloading from GitHub..."; curl -fsSL --connect-timeout 10 https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/linux/install.sh | sudo bash
```

Or from the `linux/` directory in a clone:

```bash
sudo ./install.sh
```

The one-line installer downloads a temporary copy of the repository from
GitHub, installs from its `linux/` directory, and removes the temporary copy
when it finishes. Interactive prompts use your terminal, so run it from a
terminal inside your desktop session.

The installer runs as root only for the installation steps and sets everything
up for the desktop user who invoked `sudo` (`SUDO_USER`). The timer and the
background checks always run as that desktop user. It:

- creates an open Wi-Fi auto-connect profile for the configured SSID (named
  after the SSID, `MBH2_WiFi` by default);
- stores the NITC password in the user's desktop keyring through `secret-tool`
  (libsecret);
- installs an app copy and launcher;
- installs a systemd **user** service and timer (`nitc-wifi.service`,
  `nitc-wifi.timer`) that run as the desktop user every 30 seconds, at login,
  and after the timer is started;
- reads the password from the login keyring when it needs to sign in.

The Wi-Fi profile itself is an open network profile (matching the open
`MBH2_WiFi` network). It does not store the portal password. The app relies on
that saved auto-connect profile rather than switching Wi-Fi adapters.

If an installation from an earlier version left system-wide service units,
network hooks, `/etc/credstore.encrypted/nitc-wifi.cred`,
`/var/lib/nitc-wifi`, or old `Mode` / `ActiveConnect` fields in
`config.json` behind, the installer cleans them up automatically and prints
`Removed legacy elevated installation artifacts from an earlier version.`.
Only hook files carrying the app's managed marker are removed.

### Installer options

```text
sudo ./install.sh [--user USER] [--ssid SSID] [--profile-name NAME]
                  [--portal-url URL] [--poll-seconds N] [--iface IFACE]
                  [--username USERNAME] [--password-stdin]
                  [--non-interactive] [--keep-credentials] [--skip-start]
```

- Re-running `sudo ./install.sh` keeps existing settings for any option you do
  not pass, refreshes the Wi-Fi profile, app files, user units, and
  `config.json`, and restarts the user timer.
- Without `--username` / password options, the installer prompts interactively
  (the password prompt is hidden). Existing saved credentials are looked up
  from the keyring and offered as `Keep existing saved credentials? [Y/n]`;
  pressing Enter keeps them. `--keep-credentials` selects this without a prompt.
  Existing state and logs under `~/.local/state/nitc-wifi/` are preserved.
- When using the one-line installer, pass options after `bash -s --`, for
  example `curl -fsSL https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/linux/install.sh | sudo bash -s -- --poll-seconds 60`.
- `--password-stdin` reads the password from standard input on one line, which
  is useful for non-interactive installs from a clone. The password is never
  passed as a command-line argument. It cannot be combined with the one-line
  installer because the script itself arrives on standard input.
- `--portal-url` must use an allowed NITC/private host (`nitc.ac.in`,
  `*.nitc.ac.in`, private IPv4 ranges, loopback, link-local).
- `--poll-seconds` defaults to 30 (allowed range 10-86400). Older
  `PollMinutes: 2` configs are migrated to 30 seconds; other saved minute
  values are converted to seconds.
- Run the installer from a terminal inside the user's desktop session so the
  login keyring is unlocked and `secret-tool` can save the password.
- Re-run `sudo ./install.sh` to change credentials or settings.

## Installed paths

| Purpose | Path |
| --- | --- |
| App files | `/usr/local/lib/nitc-wifi/` |
| Launcher | `/usr/local/bin/nitc-wifi` |
| Configuration (no secrets, 0644) | `/etc/nitc-wifi/config.json` |
| User service and timer | `/etc/systemd/user/nitc-wifi.{service,timer}` |
| User timer enablement link | `~/.config/systemd/user/timers.target.wants/nitc-wifi.timer` (when the user systemd bus is unreachable) |
| State/log | `~/.local/state/nitc-wifi/` |
| Credentials | desktop keyring via libsecret (service `nitc-wifi`, attribute `username=<NITC username>`) |
| Backend profiles | managed by the detected backend (`nmcli`, `wpa_supplicant.conf` block, or `/var/lib/iwd/<ssid>.open`) |

`config.json` contains only non-secret settings (`Version`, `Ssid`,
`ProfileName`, `ProfileManagedByApp`, `PortalUrl`, `ProbeUrl`, `ProbeIpUrl`,
`PollSeconds`, `Username`, `TargetUser`, `Interface`, `Backend`, `StateDir`,
`InstalledAt`). Rerunning migrates the old default profile name
(`NitcWifi-MBH2_WiFi`) to `MBH2_WiFi` and removes the old app-created
NetworkManager profile. If an existing `MBH2_WiFi` profile was not created by
this app, it is reused and left in place on uninstall.

The installer never writes the password to config, state, logs or the command
line. It stores the password in libsecret under service `nitc-wifi` and
attribute `username=<NITC username>`. Logs redact password-like query fields and
strip newlines.

## Behavior

- Runs once when the timer starts, at login, and every 30 seconds by default.
- If not connected to the target SSID: logs a transition to the waiting state
  and exits without changing Wi-Fi networks.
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
- State and logs live in `~/.local/state/nitc-wifi/`. Logs rotate at 512 KiB;
  repeated warnings are rate-limited using state timestamps.

## Commands

```bash
# Check current status and last run information (add --json for JSON)
nitc-wifi status

# Run a check manually as the desktop user
nitc-wifi run

# Show logs
tail -n 100 ~/.local/state/nitc-wifi/nitc-wifi.log
```

The installer prints the status, run, and uninstall commands when it finishes.

## Uninstall

```bash
sudo ./uninstall.sh
```

You can also pass `--user USER` if `SUDO_USER` is not available. The uninstaller
removes the managed Wi-Fi profile when the app created it (only the exact
configured profile name; for `wpa_supplicant` it removes only the marked managed
block; for `iwd` only a profile carrying the managed marker; a pre-existing
profile the app only reused is left untouched), disables and removes the user service and
timer, removes stored credentials, removes the config, app files, and
state/log directory, and cleans up any legacy system-wide artifacts left by an
earlier installation. It refuses to remove unrelated profiles or files without
the app's markers. If the Wi-Fi profile cannot be removed because the backend
or adapter is unavailable, the uninstaller prints a warning, continues removing
the rest of the installation, and exits with status 1 so you know to remove the
leftover profile manually.

## Testing

The tests use only the Python standard library and the local mock portal in
`tests/mock_portal.py`; they do not touch real Wi-Fi or system services.

```bash
cd linux
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -v
```

Unit tests cover portal parsing/login scenarios, config/state/log/redaction,
backends with fake commands, credentials with injected runners, runner flow,
installer/uninstaller in temporary root directories (including legacy cleanup
and re-run behavior), the `install.sh` local and one-line bootstrap modes, and
CLI helpers. `tests/mock_portal.py` is a standalone
copy of the mock portal used by the Windows and macOS test suites so the Linux
tests do not depend on the other platform folders.

## Known limitations / not yet verified on real hardware

- Real NetworkManager, `wpa_supplicant`, `iwd`, `secret-tool`, and systemd user
  services cannot be fully exercised in this development environment; they are
  covered with fakes and syntax checks only.
- The real NITC campus captive portal and Wi-Fi behavior have not been tested on
  campus yet. Test on a machine on campus and inspect `nitc-wifi status` and the
  log if anything does not behave as expected.
- Open-network profile creation assumes the campus Wi-Fi is open as on Windows.
  If your campus network uses enterprise authentication, the profile section in
  the relevant backend adapter needs adapting.
- Non-systemd Linux distributions are not supported.
