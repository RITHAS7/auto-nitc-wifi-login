# NITC WiFi Auto Login (Windows and macOS)

Automatically connects a Windows 10/11 laptop or a Mac to **MBH2_WiFi** and signs in to the NITC captive portal. It keeps checking in the background and signs in again when the portal session expires.

This is an unofficial project, not affiliated with NITC. Use it only with your own NITC account and in line with NITC's network policy. It is released under the MIT License (see `LICENSE`).

## macOS

1. Make sure you have internet: sign in to the portal in your browser once, or use a phone hotspot.
2. Paste this into the Terminal app and press Return:

```bash
echo "Downloading from GitHub..."; curl -fsSL --connect-timeout 10 https://raw.githubusercontent.com/RITHAS7/auto-nitc-wifi-login/main/install-mac.sh | bash
```

It asks for your NITC username and password, then signs you in automatically from then on. It needs no administrator password, Homebrew or Python.

| To | Run |
| --- | --- |
| See the status and recent log | `~/.nitc-wifi/nitc-wifi status` |
| Sign in right now | `~/.nitc-wifi/nitc-wifi run` |
| Change the username or password | `~/.nitc-wifi/nitc-wifi install` |
| Remove everything | `~/.nitc-wifi/nitc-wifi uninstall` |

To update, paste the install command again. From a clone, run `./install-mac.sh`. Options: `--ssid`, `--portal-url` and `--poll-seconds`, for example `curl -fsSL <url> | bash -s -- --poll-seconds 60`.

**How it works.** A per-user LaunchAgent checks the connection at login, when the network changes and every 30 seconds. If the portal is asking for a login, it signs in with the same logic as the Windows version, and also handles the "Campus Networking Centre" (FortiGate) login page. Requests are bound to the Wi-Fi adapter, so a VPN or Ethernet does not get in the way.

**Your password** is stored in your macOS login Keychain. It is never written to a file, the log or a command line. As with a browser login, it is only as safe as the portal: some NITC portals use plain HTTP. Programs running as your user can read this Keychain item.

**Portal certificate.** The campus portal uses a certificate that macOS cannot verify, which is why the macOS login window warns about it. The app remembers the portal's certificate the first time it signs in. After that it does not send your password to a portal with a different one, such as a fake hotspot. If the portal really changes, run `~/.nitc-wifi/nitc-wifi run` and confirm it. (This needs curl 7.88 or later, which current macOS versions include.)

**Hidden network names.** macOS 15.6 and later do not tell command-line tools which Wi-Fi network you are on. When the name is hidden, your login is sent only to known NITC portals (`172.20.28.1`, `10.255.255.1` and `nitc.ac.in`), and after the first sign-in over HTTPS only to the portal it used. If your hostel uses another address, run `~/.nitc-wifi/nitc-wifi run` while the login page is showing: it tells you the address and asks whether to trust it.

**If it does not work**

- *The install command stops at "Downloading from GitHub...", or says the connection timed out:* there is no internet yet. Press Control+C, sign in to the portal in your browser and paste it again.
- *It does not join the network:* join `MBH2_WiFi` once from the Wi-Fi menu and leave "Automatically join this network" on.
- *It says "... is not one this app trusts":* you are on another network, or your hostel's portal has a different address. For the second case, see "Hidden network names" above.
- *The macOS login window opens when you reconnect:* that is macOS noticing the portal. The app signs in on its own in the background, within about 30 seconds.
- *`run` works but the background check does not:* look for an entry to allow in System Settings > Privacy & Security > Local Network.

The rest of this README describes the Windows version.

## What it does

- Saves an open, auto-connect Wi-Fi profile for `MBH2_WiFi` for the current Windows user, so Windows joins it automatically when the laptop is in range.
- Registers a hidden per-user Scheduled Task, `NitcWifi-AutoLogin`, that signs in to the captive portal whenever the network is not yet online.
- Keeps checking (every 2 minutes by default) and signs in again when the portal session expires.
- In **Full** mode the task can also actively switch the Wi-Fi adapter to `MBH2_WiFi` when it is visible.
- Everything is per Windows user: config, credentials, task and Wi-Fi profile. Each user on the PC installs separately.
- After installation, the app is self-contained in `%LOCALAPPDATA%\NitcWifi`; it does not need the repository.

## How it works

1. **Wi-Fi auto-connect.** The installer writes a WLAN profile (open authentication, no encryption, automatic connection) for `MBH2_WiFi` and adds it for the current user with `netsh wlan add profile ... user=current`. Normally the profile is named `MBH2_WiFi`. If Windows already has an all-user or Group Policy profile with that name, adding a current-user profile with the same name is refused, so the installer adds a current-user profile named `NitcWifi-MBH2_WiFi` for the same SSID instead. That keeps any pre-existing profile untouched. It then tries (best effort) to make the new profile preferred on the Wi-Fi adapter. Windows connects when the network is in range.
2. **Hidden Scheduled Task.** `NitcWifi-AutoLogin` runs as the current user and starts `C:\Windows\System32\wscript.exe "<install dir>\run-hidden.vbs"`, which launches a hidden Windows PowerShell process running `NitcWifi.ps1` and waits for it to finish so Task Scheduler records its exit code. Triggers: at user logon (10 s delay), when Windows reports a network connection (NetworkProfile event 10000, 5 s delay), and every `PollMinutes` minutes (default 2) indefinitely. Only one run at a time; overlapping starts are ignored. Battery operation is allowed and missed starts run when possible.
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
8. **Continuous checking.** The repeating trigger runs the check every 2 minutes by default. If online, it exits quietly. If captive, it logs in again. Repeated warnings are written at most once per 15 minutes (login failures once per 10 minutes). `nitc-wifi.log` rotates to `nitc-wifi.log.old` when it exceeds 512 KB.

## Requirements

- Windows 10 or 11 with a working Wi-Fi adapter.
- Windows PowerShell 5.1 and `wscript.exe` (Windows Script Host, both built in on standard Windows 10/11). No external PowerShell modules and no PowerShell 7 are needed. On Windows 11 builds where the VBScript optional feature was removed, enable it or the hidden task cannot start.
- An NITC `MBH2_WiFi` account (username and password).
- Default portal URL: `http://172.20.28.1:8002/index.php?zone=hostelzone`. It is used for the pfSense fallback; the actual login page is found via the probe/redirect and gateway discovery.
- **Standard mode:** no administrator rights.
- **Full mode:** administrator rights for the installer, plus Location services and "Let desktop apps access your location" enabled (Settings -> Privacy & security -> Location, or run `start ms-settings:privacy-location`). Windows requires this for listing visible Wi-Fi networks and for active switching.
- Python 3 only for the mock portal used by the integration tests (not needed to run the app).

## Quick start

### Standard vs Full mode

The mode is chosen only by whether the installer process is running elevated (as administrator).

| | Standard | Full |
| --- | --- | --- |
| Install as | normal user (double-click) | administrator ("Run as administrator") |
| Wi-Fi connection | Windows auto-connects using the saved profile | same, plus the task can run `netsh wlan connect` when `MBH2_WiFi` is visible |
| Task run level | Limited (non-elevated) | Highest |
| Extra requirement | none | Location services + "Let desktop apps access your location" |
| Use when | default, simplest | Windows does not switch to `MBH2_WiFi` on its own, or you want active switching |

Rerunning the installer in the other mode updates the task run level and the `ActiveConnect` setting. If in doubt, Standard works whenever Windows already connects to `MBH2_WiFi` by itself.

### Get the code

Download the repository from **https://github.com/RITHAS7/auto-nitc-wifi-login** (`Code` -> `Download ZIP` and extract it), or clone it:

```powershell
git clone https://github.com/RITHAS7/auto-nitc-wifi-login.git
```

Open the repository folder on Windows (for example `C:\Temp\auto-nitc-wifi-login`). The installer and all app files are in the top level of that folder.

### Install from Windows

From the repository folder:

- **Standard mode (recommended for most laptops):** double-click `install.cmd`. No administrator rights are needed.
- **Full mode (optional):** only needed if Windows does not switch to `MBH2_WiFi` on its own. Right-click `install.cmd` and choose **Run as administrator**. On Windows 11 you may need **Show more options** first. In an already elevated PowerShell/Command Prompt you can also run `.\install.cmd` or `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install-NitcWifi.ps1`.

The `.cmd` wrappers pause at the end so you can read the output. Approve the UAC prompt with **your own account** (same user, elevated token), not a different administrator's credentials. If the elevated process belongs to a different account than the signed-in user, the installer stops before changing anything; see Troubleshooting.

### What the installer prompts for and stores

- On a first install it asks for the **NITC username** and **NITC password** (password input is hidden).
- If an installation already exists it asks `Keep existing saved credentials? [Y/n]`. Enter keeps the saved username and password. Answer `n` to enter new credentials.
- Credentials are encrypted with Windows DPAPI for the current Windows user and written to `%LOCALAPPDATA%\NitcWifi\credentials.dat`. Only that Windows user on that PC can decrypt the file.
- Never put the password in the repository, a script, or a command line. Use the prompt. For scripted installs there are `-Username` and `-Password <SecureString>` parameters with `-NonInteractive`, but obtain the SecureString interactively (for example `Read-Host -AsSecureString`), never as literal text.
- Optional installer parameters: `-Ssid` (default `MBH2_WiFi`), `-PortalUrl` (its host must be an allowed private/NITC host), `-PollMinutes` (1-1440, default 2), `-SkipTaskStart`.
- The installer finishes by printing the chosen mode, task name, install/log paths and the installed commands.

## After install

Installed files under `%LOCALAPPDATA%\NitcWifi` (usually `C:\Users\<you>\AppData\Local\NitcWifi`):

| File | Purpose |
| --- | --- |
| `Show-Status.cmd` | Status report: config, adapter/current SSID, probe result, task state and last run/result, credentials present, state summary, last 10 log lines. |
| `Run-Now.cmd` | Runs `NitcWifi.ps1` immediately in a visible console and prints one summary line. Use it to test a login immediately. |
| `Uninstall-NitcWifi.cmd` | Uninstalls everything (removes itself from the folder at the end). |
| `Install-NitcWifi.ps1` | Installed copy of the installer, for changing credentials or mode without the repo. |
| `NitcWifi.ps1`, `NitcWifi.Core.psm1`, `Status-NitcWifi.ps1`, `Uninstall-NitcWifi.ps1`, `run-hidden.vbs` | Application files. |
| `wifi-profile.xml` | Generated Wi-Fi profile that was added. Its profile name is in `config.json` as `ProfileName`. |
| `config.json` | Settings: `Version`, `Ssid`, `ProfileName`, `PortalUrl`, `ProbeUrl`, `ProbeIpUrl`, `ActiveConnect`, `PollMinutes`, `InstalledAt`, `TaskName`. No secrets. |
| `credentials.dat` | Credential vault: base64 of a DPAPI-encrypted JSON object `{Username, Password}`, current user only. |
| `state.json` | Last result: `LastStatus`, `LastSsid`, `LearnedPortalUrl`, `LastErrorKey`, `LastErrorLoggedAt`, `LastSignedInAt`, `UpdatedAt`. Safe to delete; recreated on the next run. No secrets. |
| `logs\nitc-wifi.log` | Log: `yyyy-MM-dd HH:mm:ss [LEVEL] message` with `INFO`, `WARN`, `ERROR`. Rotates to `nitc-wifi.log.old` above 512 KB. Never contains passwords. |

Convenience shortcuts in the installed folder:

- `%LOCALAPPDATA%\NitcWifi\Show-Status.cmd` - check what the task sees.
- `%LOCALAPPDATA%\NitcWifi\Run-Now.cmd` - try a login immediately.
- `%LOCALAPPDATA%\NitcWifi\Uninstall-NitcWifi.cmd` - remove the tool.

Repository wrappers (they call the scripts in the repo folder and pause at the end):

- `install.cmd` -> `Install-NitcWifi.ps1` (double-click = Standard, Run as administrator = Full)
- `status.cmd` -> `Status-NitcWifi.ps1` (reads the installed config from `%LOCALAPPDATA%\NitcWifi`)
- `uninstall.cmd` -> `Uninstall-NitcWifi.ps1`

There is no `Run-Now.cmd` in the repo; it exists only in the installed folder.

### Changing credentials

- Rerun the installer (repo `install.cmd`, or from PowerShell: `powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\NitcWifi\Install-NitcWifi.ps1"`). When it asks `Keep existing saved credentials? [Y/n]`, answer `n`, then enter the new username and password.
- Or uninstall and install again.
- Rerunning keeps previously saved settings for any option you do not pass (`Ssid`, `PortalUrl`, `PollMinutes`, probe URLs and `ProfileName`), refreshes the Wi-Fi profile and task registration, and sets Standard or Full based on whether that run is elevated. It prints a note when the mode changes. Run it as administrator if you want Full mode.
- If you changed your Windows account/password or switched to another Windows user, the old DPAPI file cannot be decrypted; rerun the installer and re-enter the credentials.

### Uninstall

1. Run `%LOCALAPPDATA%\NitcWifi\Uninstall-NitcWifi.cmd` (or `uninstall.cmd` from the repo, or `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Uninstall-NitcWifi.ps1`).
2. It stops and removes the Scheduled Task `NitcWifi-AutoLogin`, deletes only the exact Wi-Fi profile recorded in `config.json` (`ProfileName`; older configs fall back to the SSID) after confirming it exists, and removes `%LOCALAPPDATA%\NitcWifi`. If no saved configuration exists, it does not delete any Wi-Fi profile. If the task cannot be verified as removed, it leaves the profile and files in place so you can fix the access problem and rerun.
3. When launched from the installed `Uninstall-NitcWifi.cmd`, the wrapper deletes itself after the final keypress, so the folder is gone.
4. No administrator rights are normally needed. If a piece cannot be removed, the uninstaller prints a warning and exits with code 1; rerun it from an elevated prompt and delete `%LOCALAPPDATA%\NitcWifi` manually if files remain. A Full-mode task created elevated must be uninstalled from an elevated prompt.
5. Pre-existing Wi-Fi profiles with the SSID name, other saved Wi-Fi networks, and other Windows users' installs are untouched.

## How it decides to log in

```text
Trigger: logon / network-connected event / every PollMinutes (default 2) / Run-Now.cmd
  -> acquire single-instance mutex (if busy, exit quietly)
  -> read config.json, decrypt credentials.dat (DPAPI, current user)
  -> no Wi-Fi adapter? -> log WARN (rate-limited), exit 0
  -> on MBH2_WiFi?
       no:  Full mode AND task elevated AND MBH2_WiFi visible?
              yes -> netsh wlan connect, then re-check
            still not on MBH2_WiFi -> log "Waiting for MBH2_WiFi" on change, exit 0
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

Tests are plain PowerShell scripts with simple assertion counters; no Pester and no extra modules.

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

At the time of writing, the unit suite reports 266 assertions passing on Windows PowerShell 5.1 and the integration suite reports 130 assertions passing against the mock portal (0 failures each). The DPAPI and task-XML unit checks require Windows.

### macOS tests

```bash
perl tests/run-mac-tests.pl
```

They start the mock portal themselves and use fake macOS commands, so they run on macOS or Linux without touching your Keychain or Wi-Fi settings. Needs Python 3 and curl.

## Troubleshooting

### It never connects to MBH2_WiFi

- Check that Wi-Fi is on and the adapter is enabled. `Show-Status.cmd` shows the adapter it found and the current SSID.
- Check the profile exists: `netsh wlan show profiles` should list `MBH2_WiFi`, or `NitcWifi-MBH2_WiFi` when an all-user profile named `MBH2_WiFi` already existed. `Show-Status.cmd` shows the configured SSID and any distinct Wi-Fi profile name. The installer adds the profile per user; if adding it failed, the installer prints the `netsh` error.
- **Standard mode never connects for you.** It relies on Windows auto-connect. If Windows stays on another saved network (phone hotspot, home Wi-Fi), disconnect that network or switch to Full mode.
- **Full mode** switches only when the task runs elevated and `MBH2_WiFi` is visible. Enable Location services and "Let desktop apps access your location" (`start ms-settings:privacy-location`). Without them `netsh wlan show networks` fails or returns nothing and the log shows `MBH2_WiFi is not in range.`.
- Connect manually once from the Windows Wi-Fi menu to confirm the adapter and signal are fine, then run `Run-Now.cmd`.
- If you installed in Standard mode and want active switching, rerun the installer as administrator.

### Task does not run

- Run `Show-Status.cmd`: it shows the task state, last run time and last result. The task waits for `NitcWifi.ps1`, so `LastTaskResult` reflects its exit code (`0` success or already handled, `1` login/credential error, `267011` never run). In Task Scheduler the task is `NitcWifi-AutoLogin` (hidden; use View -> Show Hidden Devices). Expected triggers: logon, network-connected event, and a repeating timer.
- The task is per-user and interactive: it runs only while the same Windows user that installed it is logged on. If the task was created elevated for another account, it belongs to that account; the installer now refuses to install in that situation (see the UAC note below).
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

### netsh, Location and elevation errors

- `netsh wlan show networks` and active connect in Full mode need Location services to be on, including "Let desktop apps access your location" (Settings -> Privacy & security -> Location, or `start ms-settings:privacy-location`).
- Adding the Wi-Fi profile (`netsh wlan add profile ... user=current`) normally needs no admin rights. If it fails, read the message from the installer; retry from an elevated prompt if policy blocks it.
- Uninstaller warnings about the task or the install folder usually mean another process is using files, or rights are missing. Rerun the uninstaller as administrator, then delete `%LOCALAPPDATA%\NitcWifi` manually if needed.
- **UAC / account mismatch:** when UAC asks for administrator approval, approve it for your own account (same user, elevated token). If the elevated prompt runs as a different administrator account, the installer detects the mismatch and stops before writing anything. Use Standard mode, or sign in with the account that will use NITC WiFi and install as administrator again.
- If scripts are blocked by an organization policy (`Restricted` or `AllSigned` enforced by Group Policy), the hidden task cannot start even though it passes `-ExecutionPolicy Bypass`. Check `Get-ExecutionPolicy -List`; the process-level setting must allow local scripts. If `wscript.exe` is missing (VBScript optional feature removed), enable it or the installer will stop with an error.

### Working offline away from campus

- This is fine. Off campus the task sees another network or no internet and exits 0. It logs "Waiting for MBH2_WiFi (current: ...)" once when the state changes, then stays quiet. On return to campus, the next connect trigger or 2-minute poll handles the login.
- The task never disconnects other networks; only Full mode issues a connect command for `MBH2_WiFi`, and only when that SSID is visible.

### ExecutionPolicy notes

- Runtime code must run in Windows PowerShell 5.1 on Windows.
- If PowerShell blocks scripts, pass `-ExecutionPolicy Bypass` for that invocation only (as shown above). The `.cmd` wrappers and the scheduled task already do this; no machine-wide policy change is needed.
- Keep the repository in a normal local Windows folder (for example `C:\Temp\auto-nitc-wifi-login`) when installing. Once installed, the app does not use the repository folder at all.

## Security and disclaimer

- Unofficial tool, not affiliated with or endorsed by NITC. Use it only with your own credentials, and follow NITC's network usage rules. The portal may change at any time and break automation.
- The default portal and NITC captive portal are plain HTTP on the local network. Your username and password are submitted over HTTP to that local portal, just as with a browser login. DPAPI protects `credentials.dat` at rest for your Windows user on this PC only; it does not protect against malware or someone running code as your Windows user. Do not share `credentials.dat`.
- The installer refuses a portal URL whose host is not a private/NITC host, and the login code will not send credentials to hosts outside the allowlist (private IPv4, loopback, link-local, `nitc.ac.in` and subdomains, configured and learned portal hosts). HTTPS certificate errors are ignored only for allowed hosts.
- **Full mode privilege note:** Full mode registers a task with highest privileges that runs scripts from `%LOCALAPPDATA%\NitcWifi`, a folder the same Windows user can modify. Any process running as that user could alter those scripts and have the change run elevated at the next trigger. Prefer Standard mode unless you need active Wi-Fi switching, and uninstall Full mode when you no longer need it. The task uses the full path to `wscript.exe` and PowerShell to avoid executable search-path hijacking, but the per-user script files remain user-writable.
- Never commit real credentials, `config.json`, `credentials.dat`, `state.json`, or logs. The repository `.gitignore` excludes them.
- The software is provided "as is", without warranty of any kind; see `LICENSE` (MIT).

## Project layout

| Path | Purpose |
| --- | --- |
| `Install-NitcWifi.ps1` | Installer. Prompts for credentials, validates the portal host, writes config, copies app files, installs the Wi-Fi profile, saves DPAPI credentials, registers and starts the task. Elevated = Full, normal = Standard. |
| `Uninstall-NitcWifi.ps1` | Removes the task, the Wi-Fi profile and the install folder. |
| `NitcWifi.ps1` | Scheduled task entry point: one check/login attempt per run, prints one status line. |
| `Status-NitcWifi.ps1` | Human-readable status report. |
| `NitcWifi.Core.psm1` | Core module: paths, host allowlist, HTML form and redirect parsing, form filling, failure-text detection, connectivity probe, portal discovery and login, Wi-Fi adapter/SSID/connect via `netsh`, profile and task XML, DPAPI credential save/read, logging. |
| `run-hidden.vbs` | Hidden launcher started by the Scheduled Task. |
| `install.cmd`, `uninstall.cmd`, `status.cmd` | Repository wrappers that run the PowerShell scripts and pause. |
| `install-mac.sh` | macOS installer behind the one-line command. |
| `mac/nitc-wifi` | The whole macOS version: checks, login, install, status and uninstall. |
| `tests/run-mac-tests.pl` | Tests for the macOS version. |
| `tests/Run-Tests.ps1` | Unit tests for the core module (no network, no mock needed). |
| `tests/Run-Integration.ps1` | Integration tests against the mock portal. |
| `tests/mock_portal.py` | Mock captive portal (Python 3 stdlib, `127.0.0.1:18080`). |
| `README.md` | This file. |
| `LICENSE` | MIT License. |
| `.gitignore` | Ignores runtime config, credentials, state and logs. |
