# NITC WiFi Auto Login for macOS

Automatically signs in to the NITC captive portal on **MBH2_WiFi** and keeps
checking in the background so it signs in again when the portal session expires.

This is the macOS implementation in `mac/`. For the other platforms see
[`../windows/README.md`](../windows/README.md) and
[`../linux/README.md`](../linux/README.md); the repository root
[`README.md`](../README.md) gives a unified overview. Everything for macOS
lives in this `mac/` directory.

This is an unofficial project, not affiliated with or endorsed by NITC. Use it
only with your own NITC account and in line with NITC's network policy. It is
released under the MIT License (see [`../LICENSE`](../LICENSE)).

> **Status:** the macOS app, installer, and LaunchAgent behavior are covered by
> automated tests against a local mock captive portal and fake macOS commands.
> Real Wi-Fi, Keychain, LaunchAgent, and live campus portal behavior have not
> yet been verified on campus hardware in this environment.

## Features

- One-command install, with no administrator password, Homebrew, or Python
  required. The app is a single self-contained Perl script using tools that
  ship with macOS.
- Adds `MBH2_WiFi` as a preferred open Wi-Fi network so macOS joins it
  automatically when in range. Unlike the Windows/Linux Full modes, it does not
  actively switch the Wi-Fi adapter away from another network.
- A per-user LaunchAgent runs checks at login, when the network configuration
  changes, and every 30 seconds by default.
- Handles generic HTML login forms, cookies, meta/JavaScript redirects, terms
  interstitials, Sophos portals, pfSense direct POST, and FortiGate ("Campus
  Networking Centre") login pages.
- Binds requests to the Wi-Fi adapter so a VPN, Ethernet, or phone tether does
  not hide the portal or receive the login.
- Stores the username and password in the macOS login Keychain. The password is
  never written to config, state, logs, or a command line.
- Remembers the portal's TLS certificate on first sign-in and refuses to send
  the password later over plain HTTP or to a different certificate.
- Runs entirely as the normal user: single per-user mode, no sudo, no root
  service. State, logs, config, and the installed app live in `~/.nitc-wifi`.

## Requirements

- macOS with its built-in tools: Perl and core modules, `curl`, `security`,
  `networksetup`, `ipconfig`, `launchctl`, and `openssl`.
- A Wi-Fi adapter and an unlocked login Keychain.
- Current macOS includes curl 7.88 or later, which the portal certificate
  pinning feature uses. Older curl versions skip pinning.
- If your macOS account cannot add preferred Wi-Fi networks, join `MBH2_WiFi`
  once from the Wi-Fi menu and leave "Automatically join this network" enabled.

## Install

From any Terminal with internet access:

```bash
echo "Downloading from GitHub..."; curl -fsSL --connect-timeout 10 https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/mac/install.sh | bash
```

Or from a clone, in the `mac` folder:

```bash
cd mac
./install.sh
```

The installer prompts for your NITC username and password (password input is
hidden), saves them in the login Keychain, adds `MBH2_WiFi` to preferred
networks where permitted, writes the LaunchAgent, performs one check, and
starts the background agent.

To update, run the install command again. It keeps saved settings and offers to
keep the saved login. Options passed to the app's installer:

- `--ssid NAME` (default `MBH2_WiFi`)
- `--portal-url URL` (must be an HTTP(S) URL on a private address or `nitc.ac.in`)
- `--poll-seconds N` (10 to 86400, default 30)

When piping the installer, pass options after `bash -s --`:

```bash
curl -fsSL https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/mac/install.sh | bash -s -- --poll-seconds 60
```

## Installed paths and commands

| Path or command | Purpose |
| --- | --- |
| `~/.nitc-wifi/nitc-wifi` | Installed self-contained app. |
| `~/.nitc-wifi/config.json` | Settings: SSID, portal URL, probe URLs, poll interval, trusted hosts, certificate pins. No secrets. |
| `~/.nitc-wifi/state.json` | Last check/login state and learned portal URL. No secrets. |
| `~/.nitc-wifi/nitc-wifi.log` | Rotated, rate-limited status log. No passwords. |
| `~/Library/LaunchAgents/io.github.auto-nitc-wifi-login.plist` | Per-user LaunchAgent. |
| Login Keychain item `auto-nitc-wifi-login` (account `nitc`) | Saved username and password. |

| Command | Purpose |
| --- | --- |
| `~/.nitc-wifi/nitc-wifi status` | Show settings, Wi-Fi/internet state, agent state, saved login name, and recent log lines. |
| `~/.nitc-wifi/nitc-wifi run` | Run one check now. |
| `~/.nitc-wifi/nitc-wifi install` | Change username/password or options; updates and restarts the agent. |
| `~/.nitc-wifi/nitc-wifi uninstall` | Stop and remove the LaunchAgent, app directory, Keychain item, and the Wi-Fi network if the installer added it. |

The installer can also be re-run from the clone, and `mac/nitc-wifi` can be
executed directly during development. The app refuses to run as root.

## How it works

1. **Background trigger.** The LaunchAgent starts `perl ~/.nitc-wifi/nitc-wifi
   run` at login, on changes under `/Library/Preferences/SystemConfiguration`
   or `/private/var/run/resolv.conf`, and every `PollSeconds` (30 seconds by
   default). A lock file prevents overlapping checks.
2. **Wi-Fi check.** `networksetup` finds the Wi-Fi device; `ipconfig` reports
   whether it has an IPv4 address and, when available, the current SSID. If the
   configured SSID is not connected, the app waits without touching other
   networks.
3. **Probing.** Requests go through `curl` and are bound to the Wi-Fi device.
   The app probes the configured connectivity-check URLs. HTTP 204 or a
   successful non-captive response means online; redirects, JavaScript/meta
   redirects, or password forms identify a captive portal.
4. **Portal discovery.** The detected portal is used if its host is allowed.
   Otherwise the app tries remembered/configured portal URLs and, when the SSID
   is visible and verified, the router/DNS-server addresses. Login forms are
   parsed for generic username/password forms, terms pages, Sophos, pfSense
   fallback, and FortiGate pages.
5. **Allowlist.** Credentials are only sent to NITC domains (`nitc.ac.in` and
   subdomains), private/loopback/link-local IPv4 hosts when the SSID is
   verified, the configured/learned/trusted portal, and known NITC portal
   addresses. URLs are strictly parsed to avoid credential leaks in redirect
   `Referer` headers or curl options.
6. **Certificate pinning.** Because campus portals use certificates macOS cannot
   verify, the first successful HTTPS sign-in records the server public-key
   fingerprint (SHA-256). Future logins require the same certificate and HTTPS;
   a changed portal is refused until you confirm it from a Terminal (`run`).
7. **Hidden SSID on newer macOS.** macOS 15.6 and later can hide the Wi-Fi name
   from command-line tools. When the name is hidden, the app does not treat the
   network as verified: it only sends credentials to known NITC portals
   (`172.20.28.1`, `10.255.255.1`, `nitc.ac.in`), or after pinning only to the
   portal it already knows. If a hostel portal uses another address, run
   `~/.nitc-wifi/nitc-wifi run` while the login page is showing; it reports the
   address and asks whether to trust it.
8. **Verification.** After submitting the form, the app waits briefly and
   probes again. Success is only reported if the network is actually online.
9. **Secrets.** The Keychain item holds hex-encoded `username\0password` and is
   written through `security -i` on standard input, never as a command-line
   argument. Files are created under `umask 077`; logs redact password-like
   values and never contain the password.

## Differences from Windows and Linux

- **Language and packaging:** a single self-contained Perl script rather than a
  PowerShell module or Python package; no build step and no installed Python
  runtime dependency.
- **Privilege model:** one per-user mode with no sudo/root/elevated task. There
  is no Full mode and no active Wi-Fi adapter switching; macOS's saved preferred
  network handles auto-join.
- **Credentials:** macOS login Keychain instead of Windows DPAPI, libsecret, or
  `systemd-creds`.
- **Triggers and polling:** per-user LaunchAgent watching SystemConfiguration
  paths plus a 30-second timer, compared with the Windows Scheduled Task and
  Linux systemd timer/network hooks (both default to 2 minutes).
- **Portal compatibility:** adds FortiGate login handling and portal TLS
  certificate pinning.
- **Hidden SSID handling:** explicitly restricts trusted portal hosts when
  macOS 15.6+ hides the network name from CLI tools.

## Testing

From the repository root (needs Perl, curl, OpenSSL, and Python 3):

```bash
perl mac/tests/run-tests.pl
```

The suite covers URL/host allowlist parsing, HTML form/filling/redirect logic,
all mock-portal scenarios (including FortiGate), HTTPS certificate pinning, and
a full install/run/status/uninstall flow using fake macOS commands. It uses the
local mock portal in `mac/tests/mock_portal.py`; it does not touch the real
Keychain, Wi-Fi settings, or LaunchAgent. The mock portal is a standalone copy
of the one used by the Windows and Linux test suites.

## Troubleshooting

- **Install stops at "Downloading from GitHub..." or times out:** there is no
  internet yet. Press Control+C, sign in to the portal in your browser, or use a
  phone hotspot, then run the install command again.
- **It does not join the network:** join `MBH2_WiFi` once from the Wi-Fi menu
  and leave "Automatically join this network" on. The installer may not be able
  to add preferred networks for non-admin accounts.
- **"... is not one this app trusts":** you are on another network, or your
  hostel's portal has a different address. If you are on NITC Wi-Fi and the
  portal is legitimate, run `~/.nitc-wifi/nitc-wifi run` in Terminal while the
  login page is showing and confirm the new address.
- **The macOS login window opens when you reconnect:** macOS noticed the
  captive portal; the background check usually signs in within about 30
  seconds.
- **`run` works but the background check does not:** check System Settings >
  Privacy & Security > Local Network and allow the background item, then rerun
  the installer or `launchctl print gui/$(id -u)/io.github.auto-nitc-wifi-login`.
- **Certificate changed:** rerun `~/.nitc-wifi/nitc-wifi run` in Terminal and
  confirm the new certificate only if you trust the network.
- Captcha, OTP/2FA, SSO/SAML, and browser-session reuse are not supported.

## Security notes

- The password is stored in the macOS login Keychain, not in a file. However,
  programs running as your logged-in user can read that Keychain item, as with
  a browser login.
- The campus portal uses plain HTTP on the local network unless you configure an
  HTTPS portal; credentials are only protected at rest and against a changed
  HTTPS certificate once pinned, not from local network interception or malware
  running as your user.
- The app has no root mode and should always be run as your normal user.
- The mock portal contains only fake test credentials. Never commit real
  credentials, config, state, or logs.
- The software is provided "as is", without warranty of any kind; see
  [`../LICENSE`](../LICENSE) (MIT).

## Project layout

| Path | Purpose |
| --- | --- |
| `mac/README.md` | This guide. |
| `mac/install.sh` | Installer behind the one-line command and clone installs. |
| `mac/nitc-wifi` | Self-contained app: portal logic, Keychain, Wi-Fi, agent, and install/status/uninstall commands. |
| `mac/tests/run-tests.pl` | Automated tests using fake macOS commands and the local mock portal. |
| `mac/tests/mock_portal.py` | Mock captive portal (Python 3 stdlib, local test server). |
