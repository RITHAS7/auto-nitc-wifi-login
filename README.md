# NITC WiFi Auto Login

Automatically connects a laptop to **MBH2_WiFi** at NITC and signs in to the
captive portal. It keeps checking in the background and signs in again when the
portal session expires.

This repository contains native implementations for Windows, Linux, and macOS:

- **Windows:** PowerShell 5.1 app with DPAPI credentials and a Scheduled Task.
- **Linux:** Python 3 stdlib app with systemd services/timers, using libsecret
  in Standard mode or `systemd-creds` in Full mode.
- **macOS:** self-contained Perl app with a per-user LaunchAgent and Keychain
  credentials, installed without sudo.

This is an unofficial project, not affiliated with or endorsed by NITC. Use it
only with your own NITC account and in line with NITC's network policy. Released
under the MIT License (see `LICENSE`).

> **Platform status:** the Linux and macOS implementations are covered by
> automated tests and local mock captive portals, but real Wi-Fi switching,
> system services/hooks/LaunchAgents, and the live campus portal have not yet
> been verified on campus hardware by this project. See
> [`linux/README.md`](linux/README.md) and [`mac/README.md`](mac/README.md) for
> details and known limitations.

## Repository layout

```text
.
|-- README.md              # This platform overview
|-- LICENSE
|-- .gitignore
|-- windows/               # Windows implementation and Windows guide
|   |-- README.md
|   |-- Install-NitcWifi.ps1
|   |-- Uninstall-NitcWifi.ps1
|   |-- NitcWifi.ps1
|   |-- Status-NitcWifi.ps1
|   |-- NitcWifi.Core.psm1
|   |-- install.cmd, uninstall.cmd, status.cmd
|   |-- run-hidden.vbs
|   `-- tests/
|-- linux/                 # Linux implementation and Linux guide
|   |-- README.md
|   |-- install.sh
|   |-- uninstall.sh
|   |-- nitc_wifi/
|   |-- systemd/
|   |-- hooks/
|   `-- tests/
`-- mac/                   # macOS implementation and macOS guide
    |-- README.md
    |-- install.sh
    |-- nitc-wifi
    `-- tests/
```

Platform entry points live inside their own directory (`windows/`, `linux/`, or
`mac/`); there are no root-level wrappers. The platform guides document every
command.

## Platform comparison

| | Windows | Linux | macOS |
| --- | --- | --- | --- |
| System | Windows 10/11, Windows PowerShell 5.1 | systemd-based distro (Ubuntu 24.04 reference) | macOS with built-in Perl/curl |
| Code | PowerShell + `wscript.exe` hidden launcher | Python 3 standard library | One self-contained Perl script |
| Standard mode | Normal user, saved Wi-Fi profile, per-user Scheduled Task | Desktop user systemd user service/timer, libsecret keyring | Single per-user mode: LaunchAgent, no sudo |
| Full mode | Elevated install, active Wi-Fi switching, highest-privilege task | Root systemd service/timer + network hook, active switching, `systemd-creds` | Not provided; relies on macOS saved Wi-Fi auto-join |
| Credentials | Windows DPAPI (`%LOCALAPPDATA%\NitcWifi\credentials.dat`) | Standard: libsecret via `secret-tool`; Full: `systemd-creds` file | Login Keychain item (`security`) |
| Backend | `netsh` Wi-Fi profiles | NetworkManager (`nmcli`), then `wpa_supplicant` (`wpa_cli`), then `iwd` (`iwctl`) | `networksetup`/`ipconfig`, with curl bound to the Wi-Fi adapter |
| Default poll | 2 minutes | 2 minutes | 30 seconds |
| Extras | Full-mode active connect | Full-mode active switching and network-up hooks | Portal TLS certificate pinning; FortiGate login support |
| Full guide | [`windows/README.md`](windows/README.md) | [`linux/README.md`](linux/README.md) | [`mac/README.md`](mac/README.md) |

## Quick start: Windows

From the `windows` folder in the repository:

```powershell
cd windows
.\install.cmd
```

- **Standard mode (recommended):** double-click `windows\install.cmd` or run
  `.\install.cmd` normally. No administrator rights are needed.
- **Full mode (optional, active Wi-Fi switching):** right-click
  `windows\install.cmd` and choose **Run as administrator**.
- The installer prompts for your NITC username and password. The password is
  stored with Windows DPAPI for your Windows user; it is never written to
  config or logs.
- After installation, use `%LOCALAPPDATA%\NitcWifi\Show-Status.cmd`,
  `Run-Now.cmd`, and `Uninstall-NitcWifi.cmd`.
- Repository status/uninstall commands are `windows\status.cmd` and
  `windows\uninstall.cmd`.

See [`windows/README.md`](windows/README.md) for requirements, options,
troubleshooting, and security notes.

## Quick start: Linux

From the `linux` folder in the repository:

```bash
cd linux
sudo ./install.sh
```

- **Standard mode (default):** run once as root from a terminal inside your
  desktop session. It creates a user systemd service/timer and stores the
  password in your desktop keyring via `secret-tool` (`libsecret-tools`).
- **Full mode:** run `sudo ./install.sh --mode full`. It installs a root systemd
  service/timer and network-up hooks, stores credentials with `systemd-creds`,
  and can actively switch to the configured SSID when visible.
- Check status with `nitc-wifi status` (or `sudo nitc-wifi status --mode full`).
- Run a check manually with `nitc-wifi run --mode standard` or
  `sudo nitc-wifi run --mode full`.
- Uninstall with `sudo ./uninstall.sh` from the `linux` folder.

See [`linux/README.md`](linux/README.md) for backend detection, options,
installed paths, logs, testing, and hardware caveats.

## Quick start: macOS

From any Terminal (no administrator password or extra packages needed):

```bash
echo "Downloading from GitHub..."; curl -fsSL --connect-timeout 10 https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/mac/install.sh | bash
```

Or from a clone, inside the `mac` folder:

```bash
cd mac
./install.sh
```

- The installer prompts for your NITC username and password. The password is
  stored in your login Keychain; it is never written to config, logs, or a
  command line.
- A per-user LaunchAgent checks the connection at login, on network changes,
  and every 30 seconds by default.
- The installer adds `MBH2_WiFi` to your preferred networks; if macOS does not
  allow that for your account, join it once from the Wi-Fi menu.
- Commands:
  `~/.nitc-wifi/nitc-wifi status`, `... run`, `... install`, `... uninstall`.
- To update, run the install command again. Options include `--ssid`,
  `--portal-url`, and `--poll-seconds`; when piping the installer, pass them
  after `bash -s --`, for example `bash -s -- --poll-seconds 60`.

See [`mac/README.md`](mac/README.md) for features, certificate pinning, hidden
SSID behavior, troubleshooting, and security notes.

## Shared behavior

All implementations:

- Check connection/login periodically and at login/boot, plus network-change
  triggers where the platform supports them.
- Handle generic HTML login forms, cookies, meta/JavaScript redirects, terms
  interstitials, Sophos portals, and a pfSense direct-POST fallback. The macOS
  version also handles FortiGate ("Campus Networking Centre") portals.
- Submit credentials only to allowed hosts (NITC domains, private IPv4 ranges,
  loopback, link-local, configured/learned portal hosts).
- Verify login success by probing connectivity again, and keep state and
  rate-limited, rotated logs without passwords.
- Use the same default SSID (`MBH2_WiFi`) and portal URL.

## Testing

Windows tests (from `windows/`, Windows PowerShell 5.1; mock portal needs
Python 3):

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tests\Run-Tests.ps1
python tests\mock_portal.py
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tests\Run-Integration.ps1
```

Linux tests (from `linux/`, Python 3 only; uses the local mock portal in
`linux/tests/mock_portal.py`):

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -v
```

macOS tests (from the repository root; needs Perl, curl, OpenSSL, and Python 3;
uses fake macOS commands and `mac/tests/mock_portal.py`):

```bash
perl mac/tests/run-tests.pl
```

None of the platform suites touch real Wi-Fi, system services, or live campus
infrastructure. The mock portal is kept as a self-contained copy in each
platform's `tests/` folder.

## Security notes

- Never commit real credentials, `config.json`, `credentials.dat`, `state.json`,
  or logs; `.gitignore` excludes them.
- The default campus portal and configured portal use plain HTTP on the local
  network; credentials are protected at rest, not from malware running as your
  user or from the local network. Prefer Standard/user mode unless you need
  active Wi-Fi switching; Full mode on Windows/Linux runs with elevated/root
  privileges.
- The software is provided "as is", without warranty of any kind; see `LICENSE`.
