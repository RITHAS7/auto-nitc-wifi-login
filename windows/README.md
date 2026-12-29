# NITC WiFi Auto Login (Windows)

Automatically connects a Windows 10/11 laptop to **MBH2_WiFi** and signs in to the NITC captive portal. It keeps checking in the background and signs in again when the portal session expires.

This document covers the Windows implementation in `windows/`. For Linux and macOS, see [`linux/README.md`](../linux/README.md) and [`mac/README.md`](../mac/README.md); for a platform overview, see the root [`README.md`](../README.md).

This is an unofficial project, not affiliated with NITC. Use it only with your own NITC account and in line with NITC's network policy. It is released under the MIT License (see [`../LICENSE`](../LICENSE)).

## What it does

- Saves an open, auto-connect Wi-Fi profile for `MBH2_WiFi` for the current Windows user, so Windows joins it automatically when the laptop is in range.
- Registers a hidden per-user Scheduled Task, `NitcWifi-AutoLogin`, that signs in to the captive portal whenever the network is not yet online.
- Keeps checking (every 30 seconds by default) and signs in again when the portal session expires.
- Everything is per Windows user: config, credentials, task and Wi-Fi profile. Each user on the PC installs separately. No administrator rights are needed.
- After installation, the app is self-contained in `%LOCALAPPDATA%\NitcWifi`; it does not need the repository.

## How it works

1. **Wi-Fi auto-connect.** The installer writes a WLAN profile (open authentication, no encryption, automatic connection) for `MBH2_WiFi` and adds it for the current user with `netsh wlan add profile ... user=current`. The profile is always named `MBH2_WiFi`; if a profile with that name already exists for the same SSID (for example an all-user or Group Policy profile), the installer reuses it and leaves its ownership untouched instead of creating a second profile. If an app-created legacy `NitcWifi-MBH2_WiFi` profile is found, the installer removes it after the `MBH2_WiFi` profile is ready. The installer then tries (best effort) to make the profile preferred on the Wi-Fi adapter. Windows connects when the network is in range.
2. **Hidden Scheduled Task.** `NitcWifi-AutoLogin` runs as the current user with a limited (non-elevated) token and starts `C:\Windows\System32\wscript.exe "<install dir>\run-hidden.vbs"`, which launches a hidden Windows PowerShell process running `NitcWifi.ps1` and waits for it to finish so Task Scheduler records its exit code. Triggers: at user logon (10 s delay), when Windows reports a network connection (NetworkProfile event 10000, 5 s delay), and every `PollSeconds` seconds (default 30) indefinitely. Task Scheduler's minimum repetition unit is one minute, so for defaults below 60 seconds the task uses staggered one-minute repeating triggers (two triggers offset by 30 seconds for the default). Only one run at a time; overlapping starts are ignored. Battery operation is allowed and missed starts run when possible.
3. **Captive-portal detection.** On `MBH2_WiFi` a raw HTTP GET of `http://connectivitycheck.gstatic.com/generate_204` (fallback `http://1.1.1.1/` if that fails) classifies the network:
   - HTTP 204, or a normal 2xx page with no redirect and no password form: **Online** -> nothing to do.
   - HTTP redirect, HTML meta/JavaScript redirect, or a page containing a password form: **Captive** -> log in.
   - No usable response and no portal reachable: **Failed** -> warn (rate-limited) and wait for the next run.
4. **Portal discovery.** If the probe did not already give a portal URL, it tries the remembered portal URL, the configured portal URL, and the default gateway and DNS servers of the Wi-Fi interface on ports 8002, 8000 and 80. Only allowed hosts are contacted.
5. **Login.** Generic HTML login forms are parsed and filled: username field, password field, hidden fields, checked boxes, and the most suitable submit button. Cookies are kept for the session, and redirects and simple "accept terms" pages are followed.
   - **Sophos** portals (`httpclient.html` / port 8090): special XML login to `/login.xml`.
   - **pfSense fallback:** if no login form was submitted, it POSTs `auth_user`, `auth_pass`, `redirurl` and `accept=Login` to the configured portal URL. This covers pages that only use JavaScript or have no usable form.
   - After submitting, it waits briefly and probes again. Success is reported only if the network is actually online.
6. **Credentials (DPAPI).** The installer prompts for the NITC username and password (password input is hidden) and stores them in `credentials.dat` encrypted with Windows DPAPI for the current user. No plaintext password is written to disk, and the log never contains the password. `config.json`, `state.json` and the log hold no secrets.
7. **Credential safety.** Credentials are sent only to allowed hosts: private IPv4 addresses (10/8, 172.16/12, 192.168/16), loopback, link-local, `nitc.ac.in` and its subdomains, plus the configured portal host and a previously learned portal host. If a probe points anywhere else, nothing is sent there. TLS certificate errors are tolerated only for allowed hosts.
8. **Continuous checking.** The repeating trigger runs the check every 30 seconds by default. If online, it exits quietly. If captive, it logs in again. Repeated warnings are written at most once per 15 minutes (login failures once per 10 minutes). `nitc-wifi.log` rotates to `nitc-wifi.log.old` when it exceeds 512 KB.

## Requirements

- Windows 10 or 11 with a working Wi-Fi adapter.
- Windows PowerShell 5.1 and `wscript.exe` (Windows Script Host, both built in on standard Windows 10/11). No external PowerShell modules and no PowerShell 7 are needed. On Windows 11 builds where the VBScript optional feature was removed, enable it or the hidden task cannot start.
- An NITC `MBH2_WiFi` account (username and password).
- Default portal URL: `http://172.20.28.1:8002/index.php?zone=hostelzone`. It is used for the pfSense fallback; the actual login page is found via the probe/redirect and gateway discovery.
- No administrator rights are needed. If you start the installer from an elevated prompt, it still installs the same per-user setup and registers the task with a limited token.
- Python 3 only for the mock portal used by the integration tests (not needed to run the app).

## Quick start

### One-line install from GitHub

Open PowerShell (normal user; no administrator rights needed) and run:

```powershell
irm https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/windows/install.ps1 | iex
```

Or from Command Prompt or the Run dialog:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/windows/install.ps1 | iex"
```

The bootstrap installer downloads a temporary copy of the Windows app from GitHub, runs the normal installer from it, and removes the temporary copy when done. It prompts for your NITC username and password as usual.

### Get the code

Download the repository from **https://github.com/RITHAS7/auto-nitc-wifi-login** (`Code` -> `Download ZIP` and extract it), or clone it:

```powershell
git clone https://github.com/RITHAS7/auto-nitc-wifi-login.git
```

Open the `windows` folder inside the repository on Windows (for example `C:\Temp\auto-nitc-wifi-login\windows`). The installer and all Windows app files are in that folder.

### Install from Windows

From the `windows` folder:

- Double-click `install.cmd`, or run `.\install.cmd` normally. No administrator rights are needed.
- In an already open PowerShell/Command Prompt you can also run `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install-NitcWifi.ps1`.
- You can also run `.\install.ps1` directly from the folder; it uses the local files instead of downloading them.

The `.cmd` wrappers pause at the end so you can read the output.

### What the installer prompts for and stores

- On a first install it asks for the **NITC username** and **NITC password** (password input is hidden).
- If an installation already exists it asks `Keep existing saved credentials? [Y/n]`. Enter keeps the saved username and password. Answer `n` to enter new credentials.
- Credentials are encrypted with Windows DPAPI for the current Windows user and written to `%LOCALAPPDATA%\NitcWifi\credentials.dat`. Only that Windows user on that PC can decrypt the file.
- Never put the password in the repository, a script, or a command line. Use the prompt. For scripted installs there are `-Username` and `-Password <SecureString>` parameters with `-NonInteractive`, but obtain the SecureString interactively (for example `Read-Host -AsSecureString`), never as literal text.
- Optional installer parameters: `-Ssid` (default `MBH2_WiFi`), `-PortalUrl` (its host must be an allowed private/NITC host), `-PollSeconds` (10-86400, default 30; values below 60 must divide 60), `-SkipTaskStart`.
- The installer finishes by printing the task name, task start state, install/log paths, and the installed commands.

## After install

Installed files under `%LOCALAPPDATA%\NitcWifi` (usually `C:\Users\<you>\AppData\Local\NitcWifi`):

| File | Purpose |
| --- | --- |
| `Show-Status.cmd` | Status report: config, adapter/current SSID, probe result, task state and last run/result, credentials present, state summary, last 10 log lines. |
| `Run-Now.cmd` | Runs `NitcWifi.ps1` immediately in a visible console and prints one summary line. Use it to test a login immediately. |
| `Uninstall-NitcWifi.cmd` | Uninstalls everything (removes itself from the folder at the end). |
| `Install-NitcWifi.ps1` | Installed copy of the installer, for changing credentials or settings without the repo. |
| `NitcWifi.ps1`, `NitcWifi.Core.psm1`, `Status-NitcWifi.ps1`, `Uninstall-NitcWifi.ps1`, `run-hidden.vbs` | Application files. |
| `wifi-profile.xml` | Generated Wi-Fi profile that was added. Its profile name is in `config.json` as `ProfileName`. |
| `config.json` | Settings: `Version`, `Ssid`, `ProfileName`, `ProfileManagedByApp`, `PortalUrl`, `ProbeUrl`, `ProbeIpUrl`, `PollSeconds`, `InstalledAt`, `TaskName`. No secrets. |
| `credentials.dat` | Credential vault: base64 of a DPAPI-encrypted JSON object `{Username, Password}`, current user only. |
| `state.json` | Last result: `LastStatus`, `LastSsid`, `LearnedPortalUrl`, `LastErrorKey`, `LastErrorLoggedAt`, `LastSignedInAt`, `UpdatedAt`. Safe to delete; recreated on the next run. No secrets. |
| `logs\nitc-wifi.log` | Log: `yyyy-MM-dd HH:mm:ss [LEVEL] message` with `INFO`, `WARN`, `ERROR`. Rotates to `nitc-wifi.log.old` above 512 KB. Never contains passwords. |

Convenience shortcuts in the installed folder:

- `%LOCALAPPDATA%\NitcWifi\Show-Status.cmd` - check what the task sees.
- `%LOCALAPPDATA%\NitcWifi\Run-Now.cmd` - try a login immediately.
- `%LOCALAPPDATA%\NitcWifi\Uninstall-NitcWifi.cmd` - remove the tool.

Repository wrappers inside `windows/` (they call the scripts in that folder and pause at the end):

- `install.cmd` -> `Install-NitcWifi.ps1`
- `status.cmd` -> `Status-NitcWifi.ps1` (reads the installed config from `%LOCALAPPDATA%\NitcWifi`)
- `uninstall.cmd` -> `Uninstall-NitcWifi.ps1`

There is no `Run-Now.cmd` in the repo; it exists only in the installed folder.

### Changing credentials or settings

- Rerun the installer (`windows\install.cmd`, or from PowerShell: `powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\NitcWifi\Install-NitcWifi.ps1"`). When it asks `Keep existing saved credentials? [Y/n]`, answer `n`, then enter the new username and password.
- Rerunning keeps previously saved settings for any option you do not pass (`Ssid`, `PortalUrl`, `PollSeconds`, probe URLs and `ProfileName`), refreshes the Wi-Fi profile, app files, config, wrappers, and task registration, and starts the task again. Existing state and logs are kept. An older `PollMinutes: 2` config is migrated to `PollSeconds: 30`; other saved minute values are converted to seconds, and a legacy `NitcWifi-MBH2_WiFi` profile name is migrated to `MBH2_WiFi`.
- If the saved configuration contains legacy elevated settings from an earlier version, rerunning the installer removes them, rewrites the configuration for the current user, and registers the task with a limited (non-elevated) token; it prints a note when it does this.
- If you changed your Windows account/password or switched to another Windows user, the old DPAPI file cannot be decrypted; rerun the installer and re-enter the credentials.

### Uninstall

1. Run `%LOCALAPPDATA%\NitcWifi\Uninstall-NitcWifi.cmd` (or `uninstall.cmd` from the `windows` folder, or `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Uninstall-NitcWifi.ps1`).
2. It stops and removes the Scheduled Task `NitcWifi-AutoLogin`, deletes only the exact Wi-Fi profile recorded in `config.json` (`ProfileName`; older configs fall back to the SSID) after confirming it exists, but leaves a pre-existing profile the app only reused untouched (`ProfileManagedByApp: false`), and removes `%LOCALAPPDATA%\NitcWifi`. If no saved configuration exists, it does not delete any Wi-Fi profile. If the task cannot be verified as removed, it leaves the profile and files in place so you can fix the access problem and rerun.
3. When launched from the installed `Uninstall-NitcWifi.cmd`, the wrapper deletes itself after the final keypress, so the folder is gone.
4. No administrator rights are normally needed. If a piece cannot be removed, the uninstaller prints a warning and exits with code 1; delete `%LOCALAPPDATA%\NitcWifi` manually if files remain. If an older elevated task cannot be removed without administrator rights, the uninstaller reports that; rerun it from an elevated prompt.
5. Pre-existing Wi-Fi profiles with the SSID name, other saved Wi-Fi networks, and other Windows users' installs are untouched.

## How it decides to log in

```text
Trigger: logon / network-connected event / every PollSeconds (default 30) / Run-Now.cmd
  -> acquire single-instance mutex (if busy, exit quietly)
  -> read config.json, decrypt credentials.dat (DPAPI, current user)
  -> no Wi-Fi adapter? -> log WARN (rate-limited), exit 0
  -> on MBH2_WiFi?
       no:  log "Waiting for MBH2_WiFi" on change, exit 0
  -> probe connectivity (generate_204 URL, fallback 1.1.1.1)
       Online  -> nothing to do, exit 0
       Captive -> portal URL from the probe (if allowed)
       Failed  -> search remembered portal, configured portal URL,
                  gateway/DNS candidates on ports 8002, 8000, 80
  -> portal URL found and host allowed?
       no  -> log WARN (rate-limited), exit 0
       yes -> log in: password form, terms-only form, JS/meta redirect,
              Sophos login.xml, or pfSense fallback POST
  -> wait ~1.2 s, probe again:
       Online -> log "Signed in to MBH2_WiFi", remember portal, exit 0
       else   -> log "Login failed: ..." (rate-limited), exit 1
```

Each login attempt has an overall time budget (90 s by default; portal discovery 30 s), below the task's 3-minute execution limit, so a slow or hanging portal still lets the runner save state and log a failure. After a successful login the runner never submits logout/connected-page forms or generic non-password forms; it verifies with the connectivity probe instead. The task has no automatic failure-restart loop: if a login fails, the next scheduled trigger (or `Run-Now.cmd`) tries again.

## Testing

Tests are plain PowerShell scripts with simple assertion counters; no Pester and no extra modules. Run the commands below from the `windows` folder.

### Unit tests

Standalone checks of `NitcWifi.Core.psm1` (host allowlist, form parsing/filling, redirects, failure text, profile and task XML, DPAPI round-trip, failure handling). Run on Windows PowerShell 5.1:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tests\Run-Tests.ps1
```

### Integration tests

These talk to a local mock portal and need Python 3.

1. Start the mock (it stays in the foreground; listen on `127.0.0.1:18080` by default, stdlib only):

   ```powershell
   python tests/mock_portal.py
   ```

   Use `python tests/mock_portal.py --port 18081` if 18080 is taken.
2. In another terminal, run the integration tests with Windows PowerShell 5.1 (default `-MockBaseUrl` is `http://127.0.0.1:18080`):

   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tests\Run-Integration.ps1
   ```

   Pass `-MockBaseUrl http://127.0.0.1:<port>` if you changed the port.

The mock resets its state before every scenario via `/reset`. It simulates ordinary and pfSense forms, session cookies, JavaScript redirects, a terms interstitial, Sophos, the pfSense fallback path, rejection, an online network, a pfSense-style connected page with a logout form, and a GET login form that checks the redirect `Referer`. Its login is fake test data (`nitcuser` / `S3cret!& pass`).

Both suites should finish with 0 failures; the DPAPI and task-XML unit checks require Windows.

## Troubleshooting

### It never connects to MBH2_WiFi

- Check that Wi-Fi is on and the adapter is enabled. `Show-Status.cmd` shows the adapter it found and the current SSID.
- Check the profile exists: `netsh wlan show profiles` should list `MBH2_WiFi`. `Show-Status.cmd` shows the configured SSID and any distinct Wi-Fi profile name. The installer adds the profile per user (or reuses an existing profile named `MBH2_WiFi` for the same SSID); if adding it failed, the installer prints the `netsh` error.
- This app relies on Windows auto-connect and never switches Wi-Fi networks itself. If Windows stays on another saved network (phone hotspot, home Wi-Fi), disconnect that network or set `MBH2_WiFi` to connect automatically.
- Connect manually once from the Windows Wi-Fi menu to confirm the adapter and signal are fine, then run `Run-Now.cmd`.
- If you installed before a newer release, rerun `install.cmd` so the saved profile and task are refreshed.

### Task does not run

- Run `Show-Status.cmd`: it shows the task state, last run time and last result. The task waits for `NitcWifi.ps1`, so `LastTaskResult` reflects its exit code (`0` success or already handled, `1` login/credential error, `267011` never run). In Task Scheduler the task is `NitcWifi-AutoLogin` (hidden; use View -> Show Hidden Devices). Expected triggers: logon, network-connected event, and a repeating timer.
- The task is per-user and interactive: it runs only while the same Windows user that installed it is logged on. If an older elevated task belongs to another account, remove it from an elevated prompt or that account, then rerun `install.cmd` as the user who wants NITC WiFi login.
- `Run-Now.cmd` runs the same check immediately in a visible window. If that works but the schedule does not, rerun the installer to re-register the task.
- If Windows refuses task creation (group policy or security software), the installer stops with an error saying task creation was denied and exits with code 1. Fix the cause and run it again; rerunning the installer is safe.
- `Show-Status.cmd` saying "not installed for this user" usually means you are in a different Windows account from the one that installed it.

### Login fails

- Look at `Show-Status.cmd` (last state and last 10 log lines) and at `%LOCALAPPDATA%\NitcWifi\logs\nitc-wifi.log`.
- `Login failed: Portal rejected the credentials.` - wrong username or password, or the account is not accepted by the portal. Rerun the installer, answer `n` to the keep prompt, and enter the correct credentials.
- `Login failed: No login form found on <host>.` - the portal page changed, or it uses a captcha, 2FA/OTP or SSO that this tool does not support.
- `Login failed: Submitted, but still offline.` - the form was submitted but the network still is not online; the portal may need extra steps or rejected the device.
- `No internet and no login portal reachable (...)` - the probe failed and no portal page was found on the remembered/configured URL or gateway/DNS candidates. This can be a campus outage or a weak signal.
- If the portal moved to a different private/NITC host, rerun the installer with `-PortalUrl <new URL>`. Hosts outside the private ranges and `nitc.ac.in` are refused by design.

### Captcha, 2FA, SSO, and browser sessions

- Only plain username/password portal forms (plus Sophos and pfSense style pages) are supported. Captcha, OTP/2FA, SSO/SAML and "sign in with Microsoft/Google" pages are not.
- The task uses only the credentials saved in its DPAPI vault; it does not read browser cookies. If a browser is already logged in as a **different** account, the portal may treat the device as online (so the task does nothing) or the network session may belong to that browser account. Log out of the portal in the browser, reconnect, and run `Run-Now.cmd`. If the browser is logged in as the same account, there is nothing to do.

### netsh and task errors

- Adding the Wi-Fi profile (`netsh wlan add profile ... user=current`) normally needs no admin rights. If it fails, read the message from the installer; retry from an elevated prompt if policy blocks it.
- Uninstaller warnings about the task or the install folder usually mean another process is using files, or rights are missing. If a task from an earlier elevated installation cannot be removed, rerun the uninstaller as administrator, then delete `%LOCALAPPDATA%\NitcWifi` manually if needed.
- If scripts are blocked by an organization policy (`Restricted` or `AllSigned` enforced by Group Policy), the hidden task cannot start even though it passes `-ExecutionPolicy Bypass`. Check `Get-ExecutionPolicy -List`; the process-level setting must allow local scripts. If `wscript.exe` is missing (VBScript optional feature removed), enable it or the installer will stop with an error.

### Working offline away from campus

- This is fine. Off campus the task sees another network or no internet and exits 0. It logs "Waiting for MBH2_WiFi (current: ...)" once when the state changes, then stays quiet. On return to campus, the next connect trigger or 2-minute poll handles the login.
- The task never switches or disconnects Wi-Fi networks.

### ExecutionPolicy notes

- Runtime code must run in Windows PowerShell 5.1 on Windows.
- If PowerShell blocks scripts, pass `-ExecutionPolicy Bypass` for that invocation only (as shown above). The `.cmd` wrappers and the scheduled task already do this; no machine-wide policy change is needed.
- Keep the repository in a normal local Windows folder (for example `C:\Temp\auto-nitc-wifi-login`) when installing. Once installed, the app does not use the repository folder at all.

## Security and disclaimer

- Unofficial tool, not affiliated with or endorsed by NITC. Use it only with your own credentials, and follow NITC's network usage rules. The portal may change at any time and break automation.
- The default portal and NITC captive portal are plain HTTP on the local network. Your username and password are submitted over HTTP to that local portal, just as with a browser login. DPAPI protects `credentials.dat` at rest for your Windows user on this PC only; it does not protect against malware or someone running code as your Windows user. Do not share `credentials.dat`.
- The installer refuses a portal URL whose host is not a private/NITC host, and the login code will not send credentials to hosts outside the allowlist (private IPv4, loopback, link-local, `nitc.ac.in` and subdomains, configured and learned portal hosts). HTTPS certificate errors are ignored only for allowed hosts.
- The installer never self-elevates. The Scheduled Task is registered to run as the current user with a limited (LeastPrivilege) token, and the app never requires administrator rights for normal operation.
- Never commit real credentials, `config.json`, `credentials.dat`, `state.json`, or logs. The repository `.gitignore` excludes them.
- The software is provided "as is", without warranty of any kind; see [`../LICENSE`](../LICENSE) (MIT).

## Project layout

| Path | Purpose |
| --- | --- |
| `windows/install.ps1` | One-line bootstrap installer. Runs the local installer from a clone, or downloads a temporary copy from GitHub and cleans it up. |
| `windows/Install-NitcWifi.ps1` | Installer. Prompts for credentials, validates the portal host, writes config, copies app files, installs the Wi-Fi profile, saves DPAPI credentials, registers and starts the limited per-user task. |
| `windows/Uninstall-NitcWifi.ps1` | Removes the task, the Wi-Fi profile and the install folder, and cleans up legacy elevated settings when found. |
| `windows/NitcWifi.ps1` | Scheduled task entry point: one check/login attempt per run, prints one status line. |
| `windows/Status-NitcWifi.ps1` | Human-readable status report. |
| `windows/NitcWifi.Core.psm1` | Core module: paths, host allowlist, HTML form and redirect parsing, form filling, failure-text detection, connectivity probe, portal discovery and login, Wi-Fi adapter/SSID via `netsh`, profile and task XML, DPAPI credential save/read, logging. |
| `windows/run-hidden.vbs` | Hidden launcher started by the Scheduled Task. |
| `windows/install.cmd`, `windows/uninstall.cmd`, `windows/status.cmd` | Windows wrappers that run the PowerShell scripts and pause. |
| `windows/tests/Run-Tests.ps1` | Unit tests for the core module (no network, no mock needed). |
| `windows/tests/Run-Integration.ps1` | Integration tests against the mock portal. |
| `windows/tests/mock_portal.py` | Mock captive portal (Python 3 stdlib, `127.0.0.1:18080`). |
| `windows/README.md` | This Windows guide. |
| `linux/` | Native Linux implementation and documentation (`linux/README.md`). |
| `mac/` | Native macOS implementation and documentation (`mac/README.md`). |
| `README.md` | Repository overview for all platforms. |
| `LICENSE` | MIT License. |
| `.gitignore` | Ignores runtime config, credentials, state and logs. |
