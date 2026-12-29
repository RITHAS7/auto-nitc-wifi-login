"""Linux installer and uninstaller for NITC WiFi Auto Login.

The shell wrappers install.sh and uninstall.sh run the CLI in this module as
root.  The code is split into small functions so the destructive steps can be
tested against a temporary root directory without touching the host.
"""

from __future__ import annotations

import getpass
import json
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
    DEFAULT_POLL_SECONDS,
    DEFAULT_PORTAL_URL,
    DEFAULT_PROFILE_NAME,
    DEFAULT_SSID,
    LEGACY_DEFAULT_PROFILE_NAME,
    MAX_POLL_SECONDS,
    MIN_POLL_SECONDS,
    load_config,
    validate_portal_url,
    write_config,
)
from .credentials import (
    CredentialError,
    clear_standard_password,
    load_credentials,
    remove_credentials,
    store_standard_password,
)
from .util import (
    DEFAULT_PROBE_IP_URL,
    DEFAULT_PROBE_URL,
    CommandResult,
    atomic_write,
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
LEGACY_HOOK_MARKER = "Managed by nitc-wifi"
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
    def systemd_system_dir(self) -> Path:
        return self.path("/etc/systemd/system")

    @property
    def systemd_user_dir(self) -> Path:
        return self.path("/etc/systemd/user")

    @property
    def legacy_cred_path(self) -> Path:
        return self.path("/etc/credstore.encrypted/nitc-wifi.cred")

    @property
    def legacy_state_dir(self) -> Path:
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
    user: Optional[str] = None
    ssid: Optional[str] = None
    portal_url: Optional[str] = None
    poll_seconds: Optional[int] = None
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


def render_units(paths: InstallPaths, poll_seconds: int) -> tuple[str, str]:
    templates = _templates_dir(paths)
    service = (templates / "systemd" / "nitc-wifi.user.service.in").read_text(encoding="utf-8")
    timer = (templates / "systemd" / "nitc-wifi.timer.in").read_text(encoding="utf-8")
    service = (
        service.replace("@CONFIG_PATH@", str(paths.config_path))
        .replace("@BIN_PATH@", str(paths.bin_path))
    )
    timer = (
        timer.replace("@POLL_SECONDS@", str(poll_seconds))
        .replace("@TIMER_TRIGGER@", "OnStartupSec=15s")
    )
    return service, timer


def write_units(paths: InstallPaths, poll_seconds: int) -> list[Path]:
    service, timer = render_units(paths, poll_seconds)
    target_dir = paths.systemd_user_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    service_path = target_dir / "nitc-wifi.service"
    timer_path = target_dir / "nitc-wifi.timer"
    atomic_write(service_path, service, mode=0o644)
    atomic_write(timer_path, timer, mode=0o644)
    return [service_path, timer_path]


def remove_unit_files(paths: InstallPaths) -> list[Path]:
    removed: list[Path] = []
    for name in ("nitc-wifi.service", "nitc-wifi.timer"):
        candidate = paths.systemd_user_dir / name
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
    src = paths.source_root / "systemd"
    dst = paths.install_dir / "systemd"
    if src.exists():
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
    obsolete_hooks = paths.install_dir / "hooks"
    if obsolete_hooks.exists():
        try:
            shutil.rmtree(obsolete_hooks)
        except OSError:
            pass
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


def _legacy_hook_paths(paths: InstallPaths) -> list[Path]:
    return [
        paths.nm_dispatch_dir / "90-nitc-wifi",
        paths.ifup_dir / "nitc-wifi",
        paths.networkd_dir / "90-nitc-wifi",
    ]


def _is_managed_hook(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return LEGACY_HOOK_MARKER in content


def remove_legacy_hooks(paths: InstallPaths) -> list[Path]:
    removed: list[Path] = []
    for target in _legacy_hook_paths(paths):
        if not _is_managed_hook(target):
            continue
        try:
            target.unlink()
            removed.append(target)
        except OSError:
            pass
    return removed


def _read_raw_config(path: Path) -> Optional[dict]:
    try:
        if not path.exists():
            return None
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _raw_looks_legacy(raw: Optional[dict]) -> bool:
    if not raw:
        return False
    mode = str(raw.get("Mode") or "").strip().lower()
    if mode == "full":
        return True
    active = raw.get("ActiveConnect")
    if active is True:
        return True
    if isinstance(active, str) and active.strip().lower() in ("true", "1", "yes", "on"):
        return True
    return False


def _has_legacy_artifacts(paths: InstallPaths) -> bool:
    for name in ("nitc-wifi.service", "nitc-wifi.timer"):
        candidate = paths.systemd_system_dir / name
        if candidate.exists() or candidate.is_symlink():
            return True
    for sub in ("timers.target.wants", "default.target.wants", "multi-user.target.wants"):
        link = paths.systemd_system_dir / sub / "nitc-wifi.timer"
        if link.exists() or link.is_symlink():
            return True
    if paths.legacy_cred_path.exists() or paths.legacy_state_dir.exists():
        return True
    return any(_is_managed_hook(target) for target in _legacy_hook_paths(paths))


def cleanup_legacy_install(
    paths: InstallPaths,
    *,
    was_elevated: bool = False,
    runner: Callable[..., CommandResult] = run_command,
    out: Callable[[str], None] = print,
    remove_state: bool = True,
) -> bool:
    system_units_present = any(
        (paths.systemd_system_dir / name).exists()
        or (paths.systemd_system_dir / name).is_symlink()
        for name in ("nitc-wifi.service", "nitc-wifi.timer")
    )
    links_present = any(
        (paths.systemd_system_dir / sub / "nitc-wifi.timer").exists()
        or (paths.systemd_system_dir / sub / "nitc-wifi.timer").is_symlink()
        for sub in ("timers.target.wants", "default.target.wants", "multi-user.target.wants")
    )
    artifacts_present = (
        system_units_present
        or links_present
        or paths.legacy_cred_path.exists()
        or paths.legacy_state_dir.exists()
        or any(_is_managed_hook(target) for target in _legacy_hook_paths(paths))
    )
    removed_any = False

    if was_elevated or system_units_present or links_present:
        for args in (
            ["disable", "--now", "nitc-wifi.timer"],
            ["stop", "nitc-wifi.service"],
        ):
            try:
                runner(["systemctl"] + args, timeout=30)
            except Exception:
                pass

    for name in ("nitc-wifi.service", "nitc-wifi.timer"):
        candidate = paths.systemd_system_dir / name
        try:
            if candidate.exists() or candidate.is_symlink():
                candidate.unlink()
                removed_any = True
        except OSError:
            pass
    for sub in ("timers.target.wants", "default.target.wants", "multi-user.target.wants"):
        link = paths.systemd_system_dir / sub / "nitc-wifi.timer"
        try:
            if link.exists() or link.is_symlink():
                link.unlink()
                removed_any = True
        except OSError:
            pass
    if was_elevated or system_units_present or links_present:
        try:
            runner(["systemctl", "daemon-reload"], timeout=30)
        except Exception:
            pass

    if remove_legacy_hooks(paths):
        removed_any = True
    try:
        if paths.legacy_cred_path.exists():
            paths.legacy_cred_path.unlink()
            removed_any = True
    except OSError:
        pass
    if remove_state:
        try:
            if paths.legacy_state_dir.exists():
                shutil.rmtree(paths.legacy_state_dir)
                removed_any = True
        except OSError:
            pass

    if removed_any or artifacts_present or was_elevated:
        out("Removed legacy elevated installation artifacts from an earlier version.")
        return True
    return False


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
    target_user: Optional[str],
    *,
    skip_start: bool,
    runner: Callable[..., CommandResult] = run_command,
    out: Callable[[str], None] = print,
) -> None:
    if not command_exists("systemctl"):
        raise InstallError("systemctl was not found; systemd is required.")
    if not target_user:
        raise InstallError("A target Linux user is required to enable the user timer.")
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


def disable_user_units(
    paths: InstallPaths,
    target_user: Optional[str],
    runner: Callable[..., CommandResult],
) -> None:
    if target_user and _bus_available(target_user):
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
    if target_user:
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
    remove_unit_files(paths)


def _safe_remove_user_state(paths: InstallPaths, target_user: str, config: dict) -> None:
    if not target_user:
        return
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


def _resolve_target_user(opts: InstallOptions, existing: Optional[dict]) -> str:
    candidate = opts.user
    if not candidate and existing:
        candidate = existing.get("TargetUser") or ""
    if not candidate:
        candidate = os.environ.get("SUDO_USER") or ""
    if not candidate or candidate == "root":
        raise InstallError(
            "The installer needs a non-root Linux user. Run via sudo from your "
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
    existing: Optional[dict],
    runner: Callable[..., CommandResult],
) -> Optional[tuple[str, str]]:
    if not existing:
        return None
    old_target = existing.get("TargetUser") or None
    try:
        return load_credentials(
            existing,
            as_user=old_target,
            runner=runner,
        )
    except Exception:
        return None


def _resolve_credentials(
    opts: InstallOptions,
    existing: Optional[dict],
    *,
    allow_existing_credentials: bool,
    runner: Callable[..., CommandResult],
    input_func: Callable[[str], str],
    password_func: Callable[[str], str],
    stdin_reader: Callable[[], str],
) -> tuple[str, str, bool]:
    existing_creds = (
        _read_existing_credentials(existing, runner)
        if allow_existing_credentials
        else None
    )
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
    username: str,
    password: str,
    target_user: str,
    *,
    runner: Callable[..., CommandResult],
) -> None:
    try:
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
    target_user = config.get("TargetUser") or ""
    state_dir = paths.user_state_dir(target_user)
    out("")
    out("NITC WiFi Auto Login is installed")
    out("=" * 42)
    out(f"  Configured SSID   : {config['Ssid']}")
    out(f"  Wi-Fi profile     : {config['ProfileName']} ({backend_name})")
    out(f"  Portal URL        : {config['PortalUrl']}")
    out(f"  Poll interval     : {config['PollSeconds']} second(s)")
    if target_user:
        out(f"  Target user       : {target_user}")
    out(f"  Config file       : {paths.config_path}")
    out(f"  Log file          : {state_dir / 'nitc-wifi.log'}")
    out("  Credentials       : stored in the user's desktop keyring (libsecret)")
    out("")
    out("Commands:")
    out("  Run now    : nitc-wifi run")
    out("  Show status: nitc-wifi status")
    out("  Uninstall  : sudo ./uninstall.sh")
    out("")
    out("Notes:")
    out("  - The timer checks every " + str(config["PollSeconds"]) + " second(s) and at login.")
    out("  - The background check runs as your user and relies on the saved Wi-Fi")
    out("    profile to connect automatically.")
    out("  - Re-run sudo ./install.sh to change credentials or settings.")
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

    raw_existing = _read_raw_config(paths.config_path)
    legacy_install = _raw_looks_legacy(raw_existing) or _has_legacy_artifacts(paths)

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
        old_profile_name = ((existing or {}).get("ProfileName") or "").strip()
        old_profile_managed = bool((existing or {}).get("ProfileManagedByApp", True))
        legacy_profile_names = {LEGACY_DEFAULT_PROFILE_NAME, f"NitcWifi-{ssid}"}
        if opts.profile_name is not None:
            profile_name = opts.profile_name.strip()
        elif old_profile_name and old_profile_name in legacy_profile_names:
            profile_name = ssid
        else:
            profile_name = old_profile_name or DEFAULT_PROFILE_NAME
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
        poll_seconds = opts.poll_seconds
        if poll_seconds is None:
            poll_seconds = int((existing or {}).get("PollSeconds") or DEFAULT_POLL_SECONDS)
        try:
            poll_seconds = int(poll_seconds)
        except (TypeError, ValueError) as exc:
            raise InstallError(
                f"Poll seconds must be an integer between {MIN_POLL_SECONDS} and {MAX_POLL_SECONDS}."
            ) from exc
        if poll_seconds < MIN_POLL_SECONDS or poll_seconds > MAX_POLL_SECONDS:
            raise InstallError(
                f"Poll seconds must be between {MIN_POLL_SECONDS} and {MAX_POLL_SECONDS}."
            )
        iface = (opts.iface if opts.iface is not None else (existing or {}).get("Interface") or "").strip()
        old_target_user = (existing or {}).get("TargetUser") or ""
        old_username = (existing or {}).get("Username") or ""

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
            existing,
            allow_existing_credentials=not legacy_install,
            runner=credential_runner,
            input_func=input_func,
            password_func=password_func,
            stdin_reader=stdin_reader,
        )

        profile_existed = False
        if backend_name == "nmcli" and hasattr(backend, "profile_exists"):
            try:
                profile_existed = bool(backend.profile_exists(profile_name))
            except Exception:
                profile_existed = False
        if backend_name == "nmcli":
            if existing and profile_name == old_profile_name:
                profile_managed = old_profile_managed
            else:
                profile_managed = not profile_existed
        else:
            profile_managed = True

        try:
            backend.create_profile(ssid, profile_name, iface or None)
        except Exception as exc:
            raise InstallError(f"Could not create the Wi-Fi profile: {redact_text(exc)}") from exc

        migrate_old_profile = (
            backend_name == "nmcli"
            and opts.profile_name is None
            and bool(old_profile_name)
            and old_profile_name != profile_name
            and old_profile_name in legacy_profile_names
            and old_profile_managed
        )
        if migrate_old_profile:
            try:
                if backend.delete_profile(ssid, old_profile_name):
                    out(f"Removed legacy Wi-Fi profile '{old_profile_name}'.")
            except Exception as exc:
                out(
                    f"Warning: could not remove legacy Wi-Fi profile '{old_profile_name}': "
                    f"{redact_text(exc)}"
                )

        need_store = not (
            keep
            and existing
            and not legacy_install
            and old_target_user == target_user
            and old_username == username
        )
        if need_store:
            _store_credentials(
                username,
                password,
                target_user,
                runner=credential_runner,
            )

        if legacy_install:
            cleanup_legacy_install(
                paths,
                was_elevated=True,
                runner=command_runner,
                out=out,
            )
        elif (
            existing
            and old_username
            and (
                old_username != username
                or (old_target_user and old_target_user != target_user)
            )
        ):
            clear_standard_password(
                str(old_username),
                as_user=old_target_user or target_user,
                runner=credential_runner,
            )

        install_app_files(paths)

        state_dir = str(paths.user_state_dir(target_user))
        config = {
            "Version": 1,
            "Ssid": ssid,
            "ProfileName": profile_name,
            "ProfileManagedByApp": profile_managed,
            "PortalUrl": portal_url,
            "ProbeUrl": (existing or {}).get("ProbeUrl") or DEFAULT_PROBE_URL,
            "ProbeIpUrl": (existing or {}).get("ProbeIpUrl") or DEFAULT_PROBE_IP_URL,
            "PollSeconds": poll_seconds,
            "Username": username,
            "TargetUser": target_user,
            "Interface": iface,
            "Backend": backend_name,
            "StateDir": state_dir,
            "InstalledAt": (existing or {}).get("InstalledAt") or now_utc_iso(),
        }
        write_units(paths, poll_seconds)
        write_config(paths.config_path, config)
        enable_units(
            paths,
            target_user,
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

    raw_config = _read_raw_config(paths.config_path)
    legacy_install = _raw_looks_legacy(raw_config) or _has_legacy_artifacts(paths)
    target_user = opts.user or config.get("TargetUser") or None
    if not target_user:
        if os.environ.get("SUDO_USER") and os.environ.get("SUDO_USER") != "root":
            target_user = os.environ.get("SUDO_USER")
        else:
            current = current_username()
            target_user = current if current != "root" else None
    if not target_user and not legacy_install:
        err("ERROR: could not determine the target Linux user; pass --user USER.")
        return 1

    # Remove the exact managed Wi-Fi profile. As on Windows, failure here (for
    # example because the backend or Wi-Fi adapter is missing) is reported but
    # tolerated so the rest of the installation can still be removed.
    errors: list[str] = []
    profile_removed = False
    backend_failure = ""
    profile_managed = bool(config.get("ProfileManagedByApp", True))
    if not profile_managed:
        out(
            f"Wi-Fi profile '{config['ProfileName']}' was not created by this app; left unchanged."
        )
    else:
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

    disable_user_units(paths, target_user, command_runner)
    cleanup_legacy_install(
        paths,
        was_elevated=legacy_install,
        runner=command_runner,
        out=out,
    )
    if target_user:
        _safe_remove_user_state(paths, target_user, config)
    if target_user or not legacy_install:
        try:
            remove_credentials(
                config,
                target_user=target_user,
                runner=credential_runner,
            )
        except Exception as exc:
            errors.append(f"could not remove credentials: {redact_text(exc)}")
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
