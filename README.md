# NITC WiFi Auto Login

Automatically connects a laptop to **MBH2_WiFi** at NITC and signs in to the
captive portal. It keeps checking in the background and signs in again when the
portal session expires.

This repository contains native implementations for Windows and Linux with a
shared feature set and separate platform code:

- **Windows:** PowerShell 5.1 app with DPAPI credentials and a Scheduled Task.
- **Linux:** Python 3 stdlib app with systemd services/timers, using libsecret
  in Standard mode or `systemd-creds` in Full mode.

This is an unofficial project, not affiliated with or endorsed by NITC. Use it
only with your own NITC account and in line with NITC's network policy. Released
under the MIT License (see `LICENSE`).

> **Linux status:** the Linux implementation is covered by unit tests and a
> local mock captive portal, but real Wi-Fi switching, systemd services/hooks,
> and the live campus portal have not yet been verified on campus hardware. See
> [`linux/README.md`](linux/README.md) for details and known limitations.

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
`-- linux/                 # Linux implementation and Linux guide
    |-- README.md
    |-- install.sh
    |-- uninstall.sh
    |-- nitc_wifi/
    |-- systemd/
    |-- hooks/
    `-- tests/
```

Platform entry points live inside their own directory (`windows/` or `linux/`);
there are no root-level wrappers. The guides below document every command.

## Platform comparison

| | Windows | Linux |
| --- | --- | --- |
| System | Windows 10/11, Windows PowerShell 5.1 | systemd-based distro (Ubuntu 24.04 reference) |
| Code | PowerShell + `wscript.exe` hidden launcher | Python 3 standard library |
| Standard mode | Normal user, saved Wi-Fi profile, per-user Scheduled Task | Desktop user systemd user service/timer, libsecret keyring |
| Full mode | Elevated install, active Wi-Fi switching, highest-privilege task | Root systemd service/timer + network hook, active switching, `systemd-creds` |
| Credentials | Windows DPAPI (`%LOCALAPPDATA%\NitcWifi\credentials.dat`) | Standard: libsecret via `secret-tool`; Full: `systemd-creds` file |
| Backend | `netsh` Wi-Fi profiles | NetworkManager (`nmcli`), then `wpa_supplicant` (`wpa_cli`), then `iwd` (`iwctl`) |
| Full guide | [`windows/README.md`](windows/README.md) | [`linux/README.md`](linux/README.md) |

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

## Shared behavior

Both implementations:

- Check connection/login every 2 minutes by default, at login/boot, and from
  network-up triggers (Full mode on Linux).
- Handle generic HTML login forms, cookies, meta/JavaScript redirects, terms
  interstitials, Sophos portals, and a pfSense direct-POST fallback.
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

Neither platform's tests touch real Wi-Fi, system services, or live campus
infrastructure.

## Security notes

- Never commit real credentials, `config.json`, `credentials.dat`, `state.json`,
  or logs; `.gitignore` excludes them.
- The default campus portal and configured portal use plain HTTP on the local
  network; credentials are protected at rest, not from malware running as your
  user or from the local network.
- Prefer Standard mode unless you need active Wi-Fi switching. Full mode runs
  with elevated/root privileges.
- The software is provided "as is", without warranty of any kind; see `LICENSE`.
