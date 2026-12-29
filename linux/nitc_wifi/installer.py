"""Linux installer and uninstaller for NITC WiFi Auto Login.

The shell wrappers install.sh and uninstall.sh run the CLI in this module as
root.  The code is split into small functions so the destructive steps can be
tested against a temporary root directory without touching the host.
"""

from __future__ import annotations

import getpass
import os
import pwd
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import __version__
from .backends import (
    BackendError,
    IwdBackend,
    NetworkManagerBackend,
    WpaSupplicantBackend,
    detect_backend,
)
from .config import (
    ConfigError,
    DEFAULT_POLL_MINUTES,
    DEFAULT_PORTAL_URL,
    DEFAULT_PROFILE_NAME,
    DEFAULT_SSID,
    load_config,
    validate_portal_url,
    write_config,
)
from .credentials import (
    CredentialError,
    clear_standard_password,
    load_credentials,
    remove_credentials,
    store_full_credentials,
    store_standard_password,
)
from .util import (
    DEFAULT_PROBE_IP_URL,
    DEFAULT_PROBE_URL,
    CommandResult,
    atomic_write,
    build_user_env,
    command_exists,
    current_username,
    is_valid_http_url,
    now_utc_iso,
    redact_text,
    run_command,
    user_home,
)


NO_BACKEND_MESSAGE = (
    "No supported Wi-Fi backend found. Install and enable NetworkManager "
    "(nmcli), wpa_supplicant (wpa_cli), or iwd (iwctl)."
)
HOOK_MARKER = "Managed by nitc-wifi"
LAUNCHER_MARKER = "# Managed by nitc-wifi"


class InstallError(Exception):
    pass


@dataclass
class InstallPaths:
    root: Path = field(default_factory=lambda: Path("/"))

    def path(self, value: str) -> Path:
        return self.root / value.lstrip("/")

    @property
    def source_root(self) -> Path:
        return Path(__file__).resolve().parent.parent

    @property
    def install_dir(self) -> Path:
        return self.path("/usr/local/lib/nitc-wifi")

    @property
    def bin_path(self) -> Path:
        return self.path("/usr/local/bin/nitc-wifi")

    @property
    def config_dir(self) -> Path:
        return self.path("/etc/nitc-wifi")

    @property
    def config_path(self) -> Path:
        return self.config_dir / "config.json"

    @property
    def full_cred_path(self) -> Path:
        return self.path("/etc/credstore.encrypted/nitc-wifi.cred")

    @property
    def systemd_system_dir(self) -> Path:
        return self.path("/etc/systemd/system")

    @property
    def systemd_user_dir(self) -> Path:
        return self.path("/etc/systemd/user")

    @property
    def full_state_dir(self) -> Path:
        return self.path("/var/lib/nitc-wifi")

    @property
    def nm_dispatch_dir(self) -> Path:
        return self.path("/etc/NetworkManager/dispatcher.d")

    @property
    def ifup_dir(self) -> Path:
        return self.path("/etc/network/if-up.d")

    @property
    def networkd_parent(self) -> Path:
        return self.path("/etc/networkd-dispatcher")

    @property
    def networkd_dir(self) -> Path:
        return self.networkd_parent / "routable.d"

    @property
    def wpa_conf(self) -> Path:
        return self.path("/etc/wpa_supplicant/wpa_supplicant.conf")

    @property
    def iwd_dir(self) -> Path:
        return self.path("/var/lib/iwd")

    def user_path(self, username: str, *parts: str) -> Path:
        home = Path(user_home(username))
        try:
            rel_home = home.relative_to("/")
        except ValueError:
            rel_home = home
        return self.root / rel_home / Path(*parts)

    def user_state_dir(self, username: str) -> Path:
        return self.user_path(username, ".local", "state", "nitc-wifi")

    def user_systemd_wants_dir(self, username: str) -> Path:
        return self.user_path(username, ".config", "systemd", "user", "timers.target.wants")


@dataclass
class InstallOptions:
    mode: str = "standard"
    user: Optional[str] = None
    ssid: Optional[str] = None
    portal_url: Optional[str] = None
    poll_minutes: Optional[int] = None
    iface: Optional[str] = None
    profile_name: Optional[str] = None
    username: Optional[str] = None
    password_stdin: bool = False
    non_interactive: bool = False
    keep_credentials: bool = False
    skip_start: bool = False


@dataclass
class UninstallOptions:
    user: Optional[str] = None


def _templates_dir(paths: InstallPaths) -> Path:
    return paths.source_root


def render_units(paths: InstallPaths, mode: str, poll_minutes: int) -> tuple[str, str]:
    templates = _templates_dir(paths)
    if mode == "full":
        service_name = "nitc-wifi.system.service.in"
        trigger = "OnBootSec=30s"
    else:
        service_name = "nitc-wifi.user.service.in"
        trigger = "OnStartupSec=15s"
    service = (templates / "systemd" / service_name).read_text(encoding="utf-8")
    timer = (templates / "systemd" / "nitc-wifi.timer.in").read_text(encoding="utf-8")
    service = (
        service.replace("@CONFIG_PATH@", str(paths.config_path))
        .replace("@BIN_PATH@", str(paths.bin_path))
    )
    timer = (
        timer.replace("@POLL_MINUTES@", str(poll_minutes))
        .replace("@TIMER_TRIGGER@", trigger)
    )
    return service, timer


def write_units(paths: InstallPaths, mode: str, poll_minutes: int) -> list[Path]:
    service, timer = render_units(paths, mode, poll_minutes)
    if mode == "full":
        target_dir = paths.systemd_system_dir
    else:
        target_dir = paths.systemd_user_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    service_path = target_dir / "nitc-wifi.service"
    timer_path = target_dir / "nitc-wifi.timer"
    atomic_write(service_path, service, mode=0o644)
    atomic_write(timer_path, timer, mode=0o644)
    return [service_path, timer_path]


def remove_unit_files(paths: InstallPaths, mode: str) -> list[Path]:
    if mode == "full":
        target_dir = paths.systemd_system_dir
    else:
        target_dir = paths.systemd_user_dir
    removed: list[Path] = []
    for name in ("nitc-wifi.service", "nitc-wifi.timer"):
        candidate = target_dir / name
        try:
            if candidate.exists() or candidate.is_symlink():
                candidate.unlink()
                removed.append(candidate)
        except OSError:
            pass
    return removed


def install_app_files(paths: InstallPaths) -> list[Path]:
    source_package = Path(__file__).resolve().parent
    paths.install_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(paths.install_dir, 0o755)
    except OSError:
        pass
    dest_package = paths.install_dir / "nitc_wifi"
    if dest_package.exists():
        shutil.rmtree(dest_package)
    shutil.copytree(
        source_package,
        dest_package,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    # Copy templates too so an installed copy can be inspected or reinstalled.
    for name in ("systemd", "hooks"):
        src = paths.source_root / name
        dst = paths.install_dir / name
        if src.exists():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
    launcher = (
        "#!/bin/sh\n"
        f"{LAUNCHER_MARKER}\n"
        f'PYTHONPATH="{paths.install_dir}${{PYTHONPATH:+:$PYTHONPATH}}"\n'
        "export PYTHONPATH\n"
        'exec /usr/bin/env python3 -m nitc_wifi "$@"\n'
    )
    paths.bin_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(paths.bin_path, launcher, mode=0o755)
    return [dest_package, paths.bin_path]


def remove_app_files(paths: InstallPaths) -> None:
    install_dir = paths.install_dir
    try:
        if install_dir.exists() and (install_dir / "nitc_wifi").exists():
            shutil.rmtree(install_dir)
    except OSError:
        pass
    try:
        if paths.bin_path.exists():
            content = paths.bin_path.read_text(encoding="utf-8", errors="replace")
            if LAUNCHER_MARKER in content or "nitc_wifi" in content:
                paths.bin_path.unlink()
    except OSError:
        pass


def _hook_paths(paths: InstallPaths) -> dict[str, tuple[Path, str]]:
    return {
        "nm": (paths.nm_dispatch_dir / "90-nitc-wifi", "90-nitc-wifi-nm"),
        "ifup": (paths.ifup_dir / "nitc-wifi", "if-up-nitc-wifi"),
        "networkd": (paths.networkd_dir / "90-nitc-wifi", "90-nitc-wifi-networkd"),
    }


def install_hooks(paths: InstallPaths, backend_name: str) -> list[Path]:
    remove_hooks(paths)
    specs = _hook_paths(paths)
    templates = _templates_dir(paths) / "hooks"
    wanted: list[str] = []
    if backend_name == "nmcli":
        wanted = ["nm"]
    elif backend_name == "wpa_cli":
        wanted = ["ifup"]
        if paths.networkd_parent.exists():
            wanted.append("networkd")
    elif backend_name == "iwctl":
        wanted = ["networkd"]
        if paths.ifup_dir.exists():
            wanted.append("ifup")
    else:
        wanted = ["ifup", "networkd"]
    installed: list[Path] = []
    for key in wanted:
        target, template_name = specs[key]
        template = templates / template_name
        if not template.exists():
            continue
        content = template.read_text(encoding="utf-8")
        if HOOK_MARKER not in content:
            content = "#!/bin/sh\n# " + HOOK_MARKER + "\n" + content
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(target, content, mode=0o755)
        installed.append(target)
    return installed


def remove_hooks(paths: InstallPaths) -> list[Path]:
    removed: list[Path] = []
    for target, _template in _hook_paths(paths).values():
        try:
            if target.exists():
                content = target.read_text(encoding="utf-8", errors="replace")
                if HOOK_MARKER in content:
                    target.unlink()
                    removed.append(target)
        except OSError:
            pass
    return removed


def _bus_available(username: str) -> bool:
    try:
        entry = pwd.getpwnam(username)
        return os.path.exists(f"/run/user/{entry.pw_uid}/bus")
    except Exception:
        return False


def _systemctl(args: list[str], runner: Callable[..., CommandResult], as_user: Optional[str] = None) -> CommandResult:
    return runner(["systemctl"] + args, timeout=30, as_user=as_user)


def enable_units(
    paths: InstallPaths,
    mode: str,
    target_user: Optional[str],
    *,
    skip_start: bool,
    runner: Callable[..., CommandResult] = run_command,
    out: Callable[[str], None] = print,
) -> None:
    if not command_exists("systemctl"):
        raise InstallError("systemctl was not found; systemd is required.")
    if mode == "full":
        reload_res = _systemctl(["daemon-reload"], runner)
        if not reload_res.ok:
            raise InstallError("systemctl daemon-reload failed: " + redact_text(reload_res.output))
        enable_res = _systemctl(["enable", "nitc-wifi.timer"], runner)
        if not enable_res.ok:
            raise InstallError("systemctl enable nitc-wifi.timer failed: " + redact_text(enable_res.output))
        if not skip_start:
            start_res = _systemctl(["restart", "nitc-wifi.timer"], runner)
            if not start_res.ok:
                raise InstallError("systemctl restart nitc-wifi.timer failed: " + redact_text(start_res.output))
    else:
        if not target_user:
            raise InstallError("Standard mode requires a target user.")
        did_user = False
        if _bus_available(target_user):
            reload_res = runner(
                ["systemctl", "--user", "daemon-reload"],
                timeout=30,
                as_user=target_user,
            )
            if reload_res.ok:
                enable_res = runner(
                    ["systemctl", "--user", "enable", "nitc-wifi.timer"],
                    timeout=30,
                    as_user=target_user,
                )
                if enable_res.ok:
                    if not skip_start:
                        start_res = runner(
                            ["systemctl", "--user", "restart", "nitc-wifi.timer"],
                            timeout=30,
                            as_user=target_user,
                        )
                        did_user = start_res.ok
                    else:
                        did_user = True
        if not did_user:
            wants_dir = paths.user_systemd_wants_dir(target_user)
            wants_dir.mkdir(parents=True, exist_ok=True)
            link = wants_dir / "nitc-wifi.timer"
            target = paths.systemd_user_dir / "nitc-wifi.timer"
            try:
                if link.is_symlink() or link.exists():
                    link.unlink()
                link.symlink_to(target)
            except OSError as exc:
                raise InstallError(f"could not enable the user timer: {exc}") from exc
            if not skip_start:
                out(
                    "Note: the user systemd manager is not reachable right now; "
                    "the timer will start automatically at the next login."
                )


def _disable_mode_units(
    paths: InstallPaths,
    mode: str,
    target_user: Optional[str],
    runner: Callable[..., CommandResult],
) -> None:
    if mode == "full":
        for args in (
            ["disable", "--now", "nitc-wifi.timer"],
            ["stop", "nitc-wifi.service"],
        ):
            try:
                _systemctl(args, runner)
            except Exception:
                pass
        remove_unit_files(paths, "full")
        try:
            _systemctl(["daemon-reload"], runner)
        except Exception:
            pass
        remove_hooks(paths)
    else:
        if target_user:
            if _bus_available(target_user):
                for args in (
                    ["disable", "--now", "nitc-wifi.timer"],
                    ["stop", "nitc-wifi.service"],
                ):
                    try:
                        runner(
                            ["systemctl", "--user"] + args,
                            timeout=30,
                            as_user=target_user,
                        )
                    except Exception:
                        pass
            for sub in ("timers.target.wants", "default.target.wants"):
                link = paths.user_path(target_user, ".config", "systemd", "user", sub, "nitc-wifi.timer")
                try:
                    if link.is_symlink() or link.exists():
                        link.unlink()
                except OSError:
                    pass
            if _bus_available(target_user):
                try:
                    runner(
                        ["systemctl", "--user", "daemon-reload"],
                        timeout=30,
                        as_user=target_user,
                    )
                except Exception:
                    pass
        remove_unit_files(paths, "standard")


def cleanup_mode_artifacts(
    paths: InstallPaths,
    mode: str,
    target_user: Optional[str],
    *,
    runner: Callable[..., CommandResult] = run_command,
    remove_state: bool = True,
) -> None:
    _disable_mode_units(paths, mode, target_user, runner)
    if remove_state:
        try:
            if mode == "full":
                if paths.full_state_dir.exists():
                    shutil.rmtree(paths.full_state_dir)
            elif target_user:
                state_dir = paths.user_state_dir(target_user)
                if state_dir.exists():
                    shutil.rmtree(state_dir)
        except OSError:
            pass


def _safe_remove_user_state(paths: InstallPaths, target_user: str, config: dict) -> None:
    candidates: list[Path] = [paths.user_state_dir(target_user)]
    configured = config.get("StateDir") if config else ""
    if configured:
        candidate = Path(str(configured))
        try:
            allowed_root = paths.user_path(target_user)
            candidate.resolve().relative_to(allowed_root.resolve())
            candidates.append(candidate)
        except Exception:
            pass
    for candidate in candidates:
        try:
            if candidate.exists() and candidate.is_dir():
                shutil.rmtree(candidate)
        except OSError:
            pass


def _configured_mode_from_file(path: Path) -> Optional[str]:
    try:
        import json

        obj = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            mode = str(obj.get("Mode", "")).strip().lower()
            if mode in ("standard", "full"):
                return mode
    except Exception:
        pass
    return None


def _resolve_target_user(opts: InstallOptions, existing: Optional[dict]) -> str:
    if opts.mode != "standard":
        return ""
    candidate = opts.user
    if not candidate and existing and existing.get("Mode") == "standard":
        candidate = existing.get("TargetUser") or ""
    if not candidate:
        candidate = os.environ.get("SUDO_USER") or ""
    if not candidate or candidate == "root":
        raise InstallError(
            "Standard mode needs a non-root Linux user. Run via sudo from your "
            "desktop user, or pass --user USER."
        )
    try:
        pwd.getpwnam(candidate)
    except KeyError as exc:
        raise InstallError(f"Unknown Linux user: {candidate}") from exc
    return candidate


def _prompt_username(default: str, input_func: Callable[[str], str]) -> str:
    suffix = f" [{default}]" if default else ""
    value = input_func(f"NITC username{suffix}: ").strip()
    if not value and default:
        value = default
    if not value:
        raise InstallError("NITC username is required.")
    return value


def _prompt_password(password_func: Callable[[str], str]) -> str:
    value = password_func("NITC WiFi password (input is hidden): ")
    if value is None or value == "":
        raise InstallError("NITC WiFi password is required.")
    return value


def _read_stdin_password(reader: Callable[[], str]) -> str:
    raw = reader()
    if raw.endswith("\r\n"):
        raw = raw[:-2]
    elif raw.endswith("\n") or raw.endswith("\r"):
        raw = raw[:-1]
    if raw == "":
        raise InstallError("NITC WiFi password from stdin is empty.")
    return raw


def _read_existing_credentials(
    paths: InstallPaths,
    existing: Optional[dict],
    runner: Callable[..., CommandResult],
) -> Optional[tuple[str, str]]:
    if not existing:
        return None
    old_mode = existing.get("Mode", "standard")
    old_target = existing.get("TargetUser") or None
    try:
        return load_credentials(
            old_mode,
            existing,
            paths.full_cred_path,
            as_user=old_target,
            runner=runner,
        )
    except Exception:
        return None


def _resolve_credentials(
    opts: InstallOptions,
    paths: InstallPaths,
    existing: Optional[dict],
    *,
    runner: Callable[..., CommandResult],
    input_func: Callable[[str], str],
    password_func: Callable[[str], str],
    stdin_reader: Callable[[], str],
) -> tuple[str, str, bool]:
    existing_creds = _read_existing_credentials(paths, existing, runner)
    existing_username = (existing or {}).get("Username") or ""
    if opts.keep_credentials:
        if existing_creds is None:
            raise InstallError("No existing saved credentials are available to keep.")
        return existing_creds[0], existing_creds[1], True
    if opts.username is None and not opts.password_stdin and existing_creds is not None:
        if opts.non_interactive:
            return existing_creds[0], existing_creds[1], True
        answer = input_func("Keep existing saved credentials? [Y/n] ").strip().lower()
        if answer in ("", "y", "yes"):
            return existing_creds[0], existing_creds[1], True
        username = _prompt_username(opts.username or existing_username or existing_creds[0], input_func)
        password = _prompt_password(password_func)
        return username, password, False
    default_user = opts.username or existing_username
    if default_user is None and existing_creds:
        default_user = existing_creds[0]
    default_user = default_user or ""
    if opts.username is not None:
        username = opts.username.strip()
        if not username:
            raise InstallError("NITC username is required.")
    elif opts.non_interactive and default_user:
        username = default_user
    elif default_user:
        username = _prompt_username(default_user, input_func)
    else:
        if opts.non_interactive:
            raise InstallError("NITC username is required (use --username or run interactively).")
        username = _prompt_username("", input_func)
    if opts.password_stdin:
        password = _read_stdin_password(stdin_reader)
    elif opts.non_interactive:
        raise InstallError("NITC WiFi password is required (use --password-stdin or run interactively).")
    else:
        password = _prompt_password(password_func)
    return username, password, False


def _store_credentials(
    mode: str,
    username: str,
    password: str,
    paths: InstallPaths,
    target_user: str,
    *,
    runner: Callable[..., CommandResult],
) -> None:
    try:
        if mode == "full":
            store_full_credentials(paths.full_cred_path, username, password, runner=runner)
        else:
            store_standard_password(
                username,
                password,
                as_user=target_user or None,
                runner=runner,
            )
    except CredentialError as exc:
        raise InstallError(str(exc)) from exc


def _print_install_summary(
    out: Callable[[str], None],
    paths: InstallPaths,
    config: dict,
    backend_name: str,
) -> None:
    mode = config["Mode"]
    target_user = config.get("TargetUser") or ""
    out("")
    out("NITC WiFi Auto Login is installed")
    out("=" * 42)
    out(f"  Mode              : {mode}")
    out(f"  Configured SSID   : {config['Ssid']}")
    out(f"  Wi-Fi profile     : {config['ProfileName']} ({backend_name})")
    out(f"  Portal URL        : {config['PortalUrl']}")
    out(f"  Poll interval     : {config['PollMinutes']} minute(s)")
    out(f"  Active connect    : {'enabled' if config['ActiveConnect'] else 'disabled'}")
    if target_user:
        out(f"  Target user       : {target_user}")
    out(f"  Config file       : {paths.config_path}")
    if mode == "full":
        state_dir = paths.full_state_dir
        out(f"  Log file          : {state_dir / 'nitc-wifi.log'}")
        out(f"  Credentials file  : {paths.full_cred_path} (systemd-creds)")
    else:
        state_dir = paths.user_state_dir(target_user)
        out(f"  Log file          : {state_dir / 'nitc-wifi.log'}")
        out("  Credentials       : stored in the user's desktop keyring (libsecret)")
    out("")
    out("Commands:")
    if mode == "full":
        out("  Run now    : sudo nitc-wifi run --mode full")
        out("  Show status: sudo nitc-wifi status --mode full")
        out("  Uninstall  : sudo ./uninstall.sh")
    else:
        out("  Run now    : nitc-wifi run --mode standard")
        out("  Show status: nitc-wifi status --mode standard")
        out("  Uninstall  : sudo ./uninstall.sh")
    out("")
    out("Notes:")
    out("  - The timer checks every " + str(config["PollMinutes"]) + " minute(s) and at login/boot/network-up.")
    if mode == "full":
        out("  - Full mode runs as root, can switch to the configured SSID, stores")
        out("    credentials with systemd-creds, and installs a network-up hook.")
    else:
        out("  - Standard mode runs as your user and relies on the saved Wi-Fi")
        out("    profile to connect automatically.")
    out("  - Re-run sudo ./install.sh to change credentials, mode or settings.")
    out("")


def perform_install(
    opts: InstallOptions,
    paths: Optional[InstallPaths] = None,
    *,
    backend=None,
    command_runner: Callable[..., CommandResult] = run_command,
    credential_runner: Callable[..., CommandResult] = run_command,
    input_func: Callable[[str], str] = input,
    password_func: Callable[[str], str] = getpass.getpass,
    stdin_reader: Callable[[], str] = sys.stdin.readline,
    out: Callable[[str], None] = print,
    err: Optional[Callable[[str], None]] = None,
) -> int:
    paths = paths or InstallPaths()
    if err is None:
        err = lambda text: print(text, file=sys.stderr)  # noqa: E731

    mode = (opts.mode or "standard").strip().lower()
    if mode not in ("standard", "full"):
        err("ERROR: mode must be 'standard' or 'full'.")
        return 1
    opts.mode = mode

    existing: Optional[dict] = None
    if paths.config_path.exists():
        try:
            existing = load_config(paths.config_path)
        except ConfigError as exc:
            out(f"Note: existing configuration could not be used ({exc}); replacing it.")
            existing = None

    try:
        target_user = _resolve_target_user(opts, existing)
        ssid = (opts.ssid if opts.ssid is not None else (existing or {}).get("Ssid") or DEFAULT_SSID).strip()
        if not ssid:
            raise InstallError("SSID must not be empty.")
        profile_name = (
            opts.profile_name
            if opts.profile_name is not None
            else (existing or {}).get("ProfileName") or DEFAULT_PROFILE_NAME
        ).strip()
        if not profile_name:
            profile_name = ssid
        portal_url = (
            opts.portal_url
            if opts.portal_url is not None
            else (existing or {}).get("PortalUrl") or DEFAULT_PORTAL_URL
        ).strip()
        if not is_valid_http_url(portal_url) or not validate_portal_url(portal_url):
            raise InstallError(
                "Portal URL is missing/invalid or its host is not an allowed NITC/private host."
            )
        poll_minutes = opts.poll_minutes
        if poll_minutes is None:
            poll_minutes = int((existing or {}).get("PollMinutes") or DEFAULT_POLL_MINUTES)
        try:
            poll_minutes = int(poll_minutes)
        except (TypeError, ValueError) as exc:
            raise InstallError("Poll minutes must be an integer between 1 and 1440.") from exc
        if poll_minutes < 1 or poll_minutes > 1440:
            raise InstallError("Poll minutes must be between 1 and 1440.")
        iface = (opts.iface if opts.iface is not None else (existing or {}).get("Interface") or "").strip()
        old_mode = (existing or {}).get("Mode") if existing else None
        old_target_user = (existing or {}).get("TargetUser") if existing else None
        old_username = (existing or {}).get("Username") if existing else ""

        if not command_exists("systemctl"):
            raise InstallError("systemctl was not found; systemd is required.")

        try:
            if backend is None:
                backend = detect_backend(
                    iface or None,
                    wpa_conf_path=paths.wpa_conf,
                    iwd_dir=paths.iwd_dir,
                )
        except BackendError as exc:
            raise InstallError(str(exc) or NO_BACKEND_MESSAGE) from exc
        if backend is None:
            raise InstallError(NO_BACKEND_MESSAGE)
        backend_name = str(getattr(backend, "name", "unknown"))

        username, password, keep = _resolve_credentials(
            opts,
            paths,
            existing,
            runner=credential_runner,
            input_func=input_func,
            password_func=password_func,
            stdin_reader=stdin_reader,
        )

        try:
            backend.create_profile(ssid, profile_name, iface or None)
        except Exception as exc:
            raise InstallError(f"Could not create the Wi-Fi profile: {redact_text(exc)}") from exc

        need_store = not (
            keep
            and existing
            and old_mode == mode
            and (mode == "full" or old_target_user == target_user)
            and old_username == username
        )
        if need_store:
            _store_credentials(
                mode,
                username,
                password,
                paths,
                target_user,
                runner=credential_runner,
            )

        # Clean up the old mode if switching, and remove stale credentials.
        if existing and old_mode and old_mode != mode:
            cleanup_mode_artifacts(
                paths,
                old_mode,
                old_target_user or target_user,
                runner=command_runner,
            )
            try:
                remove_credentials(
                    old_mode,
                    existing,
                    paths.full_cred_path,
                    target_user=old_target_user or target_user,
                    runner=credential_runner,
                )
            except Exception:
                pass
        elif (
            existing
            and mode == "standard"
            and old_username
            and (
                old_username != username
                or (old_mode == "standard" and old_target_user and old_target_user != target_user)
            )
        ):
            clear_standard_password(
                str(old_username),
                as_user=old_target_user or target_user,
                runner=credential_runner,
            )

        install_app_files(paths)

        state_dir = str(paths.user_state_dir(target_user)) if mode == "standard" else ""
        config = {
            "Version": 1,
            "Mode": mode,
            "Ssid": ssid,
            "ProfileName": profile_name,
            "PortalUrl": portal_url,
            "ProbeUrl": (existing or {}).get("ProbeUrl") or DEFAULT_PROBE_URL,
            "ProbeIpUrl": (existing or {}).get("ProbeIpUrl") or DEFAULT_PROBE_IP_URL,
            "ActiveConnect": mode == "full",
            "PollMinutes": poll_minutes,
            "Username": username,
            "TargetUser": target_user if mode == "standard" else "",
            "Interface": iface,
            "Backend": backend_name,
            "StateDir": state_dir,
            "InstalledAt": (existing or {}).get("InstalledAt") or now_utc_iso(),
        }
        write_units(paths, mode, poll_minutes)
        if mode == "full":
            install_hooks(paths, backend_name)
        else:
            remove_hooks(paths)
        write_config(paths.config_path, config)
        enable_units(
            paths,
            mode,
            target_user or None,
            skip_start=opts.skip_start,
            runner=command_runner,
            out=out,
        )
        _print_install_summary(out, paths, config, backend_name)
        return 0
    except InstallError as exc:
        err("ERROR: " + str(exc))
        err("Installation did not complete. Fix the problem above and run the installer again.")
        return 1
    except Exception as exc:
        err("ERROR: " + redact_text(exc))
        err("Installation did not complete. Fix the problem above and run the installer again.")
        return 1


def _backend_for_uninstall(
    paths: InstallPaths,
    config: dict,
    *,
    runner: Callable[..., CommandResult],
):
    iface = config.get("Interface") or None
    name = (config.get("Backend") or "").strip().lower()
    if name == "nmcli":
        return NetworkManagerBackend(iface)
    if name == "wpa_cli":
        return WpaSupplicantBackend(iface, conf_path=paths.wpa_conf)
    if name == "iwctl":
        return IwdBackend(iface, iwd_dir=paths.iwd_dir)
    return detect_backend(
        iface,
        wpa_conf_path=paths.wpa_conf,
        iwd_dir=paths.iwd_dir,
    )


def perform_uninstall(
    opts: UninstallOptions,
    paths: Optional[InstallPaths] = None,
    *,
    backend=None,
    command_runner: Callable[..., CommandResult] = run_command,
    credential_runner: Callable[..., CommandResult] = run_command,
    out: Callable[[str], None] = print,
    err: Optional[Callable[[str], None]] = None,
) -> int:
    paths = paths or InstallPaths()
    if err is None:
        err = lambda text: print(text, file=sys.stderr)  # noqa: E731

    if not paths.config_path.exists():
        out("NITC WiFi Auto Login is not installed (config file not found).")
        return 1
    try:
        config = load_config(paths.config_path)
    except ConfigError as exc:
        err(f"ERROR: existing configuration could not be read: {exc}")
        err("Nothing was removed. Fix or remove the configuration manually and try again.")
        return 1

    mode = config.get("Mode", "standard")
    target_user = opts.user or config.get("TargetUser") or None
    if mode == "standard" and not target_user:
        if os.environ.get("SUDO_USER") and os.environ.get("SUDO_USER") != "root":
            target_user = os.environ.get("SUDO_USER")
        else:
            target_user = current_username() if current_username() != "root" else None
    if mode == "standard" and not target_user:
        err("ERROR: could not determine the target Linux user; pass --user USER.")
        return 1

    # Remove the exact managed Wi-Fi profile. As on Windows, failure here (for
    # example because the backend or Wi-Fi adapter is missing) is reported but
    # tolerated so the rest of the installation can still be removed.
    errors: list[str] = []
    profile_removed = False
    backend_failure = ""
    try:
        if backend is None:
            backend = _backend_for_uninstall(paths, config, runner=command_runner)
        if hasattr(backend, "available") and not backend.available():
            raise BackendError(NO_BACKEND_MESSAGE)
        profile_removed = bool(
            backend.delete_profile(config["Ssid"], config["ProfileName"])
        )
    except Exception as exc:
        backend_failure = redact_text(exc) or "Wi-Fi backend unavailable"
    if backend_failure:
        out(
            f"Warning: could not remove Wi-Fi profile '{config['ProfileName']}': "
            f"{backend_failure}"
        )
        errors.append("the Wi-Fi profile could not be removed")
    elif profile_removed:
        out(f"Removed Wi-Fi profile '{config['ProfileName']}' for '{config['Ssid']}'.")
    else:
        out(f"Wi-Fi profile '{config['ProfileName']}' was not present; nothing to delete.")
    cleanup_mode_artifacts(
        paths,
        mode,
        target_user,
        runner=command_runner,
        remove_state=False,
    )
    # Remove both possible state locations carefully.
    if mode == "full":
        try:
            if paths.full_state_dir.exists():
                shutil.rmtree(paths.full_state_dir)
        except OSError as exc:
            errors.append(f"could not remove {paths.full_state_dir}: {exc}")
    else:
        _safe_remove_user_state(paths, target_user or "", config)
    try:
        remove_credentials(
            mode,
            config,
            paths.full_cred_path,
            target_user=target_user,
            runner=credential_runner,
        )
    except Exception as exc:
        errors.append(f"could not remove credentials: {redact_text(exc)}")
    remove_hooks(paths)
    remove_app_files(paths)
    try:
        if paths.config_path.exists():
            paths.config_path.unlink()
        try:
            paths.config_dir.rmdir()
        except OSError:
            pass
    except OSError as exc:
        errors.append(f"could not remove configuration: {exc}")

    if errors:
        for message in errors:
            err("WARNING: " + message)
        err("Uninstall finished with warnings; see above.")
        return 1
    out("NITC WiFi Auto Login was uninstalled.")
    return 0
