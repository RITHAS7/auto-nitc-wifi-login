"""Command line interface for NITC WiFi Auto Login on Linux."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

from . import __version__
from .config import ConfigError, config_path, get_runtime_paths, load_config
from .installer import (
    InstallOptions,
    InstallPaths,
    UninstallOptions,
    perform_install,
    perform_uninstall,
)
from .runner import run
from .util import read_state


def _mode_or_config_mode(value: Optional[str]) -> str:
    if value in ("standard", "full"):
        return value
    cpath = config_path()
    try:
        cfg = load_config(cpath)
        mode = str(cfg.get("Mode") or "").strip().lower()
        if mode in ("standard", "full"):
            return mode
    except Exception:
        pass
    return "standard"


def _status_payload(mode: str, config_path_value: Path) -> tuple[int, dict]:
    payload: dict = {
        "Installed": False,
        "ConfigFile": str(config_path_value),
    }
    if not config_path_value.exists():
        return 1, payload
    try:
        cfg = load_config(config_path_value)
    except ConfigError as exc:
        payload["Error"] = str(exc)
        return 1, payload
    configured_mode = str(cfg.get("Mode") or "standard")
    effective_mode = mode if mode in ("standard", "full") else configured_mode
    paths = get_runtime_paths(effective_mode, config=cfg)
    state = read_state(paths.state_path)
    if effective_mode == "full":
        credentials = (
            f"systemd-creds file present ({paths.cred_path})"
            if paths.cred_path.exists()
            else f"missing ({paths.cred_path})"
        )
    else:
        username = str(cfg.get("Username") or "")
        credentials = (
            f"desktop keyring (service nitc-wifi, username {username})"
            if username
            else "not configured"
        )
    payload.update(
        {
            "Installed": True,
            "Mode": effective_mode,
            "ConfiguredMode": configured_mode,
            "Ssid": cfg.get("Ssid", ""),
            "ProfileName": cfg.get("ProfileName", ""),
            "Backend": cfg.get("Backend", ""),
            "Interface": cfg.get("Interface", ""),
            "PortalUrl": cfg.get("PortalUrl", ""),
            "ProbeUrl": cfg.get("ProbeUrl", ""),
            "ProbeIpUrl": cfg.get("ProbeIpUrl", ""),
            "PollMinutes": cfg.get("PollMinutes"),
            "ActiveConnect": bool(cfg.get("ActiveConnect")),
            "Username": cfg.get("Username", ""),
            "TargetUser": cfg.get("TargetUser", ""),
            "StateDir": str(paths.state_dir),
            "StatePath": str(paths.state_path),
            "LogPath": str(paths.log_path),
            "CredentialPath": str(paths.cred_path) if effective_mode == "full" else None,
            "Credentials": credentials,
            "InstalledAt": cfg.get("InstalledAt", ""),
            "LastStatus": state.get("LastStatus"),
            "LastSsid": state.get("LastSsid"),
            "LearnedPortalUrl": state.get("LearnedPortalUrl"),
            "LastErrorKey": state.get("LastErrorKey"),
            "LastErrorLoggedAt": state.get("LastErrorLoggedAt"),
            "LastSignedInAt": state.get("LastSignedInAt"),
            "UpdatedAt": state.get("UpdatedAt"),
        }
    )
    return 0, payload


def _print_status(payload: dict) -> None:
    if not payload.get("Installed"):
        if payload.get("Error"):
            print(f"NITC WiFi Auto Login status: configuration error: {payload['Error']}")
        else:
            print(
                "NITC WiFi Auto Login is not installed "
                f"(config file not found: {payload.get('ConfigFile')})."
            )
        return
    print("NITC WiFi Auto Login status")
    print("=" * 42)
    print(f"  Mode              : {payload['Mode']}")
    print(f"  Configured SSID   : {payload['Ssid']}")
    print(f"  Wi-Fi profile     : {payload['ProfileName']} ({payload['Backend'] or 'unknown backend'})")
    if payload.get("Interface"):
        print(f"  Interface         : {payload['Interface']}")
    print(f"  Portal URL        : {payload['PortalUrl']}")
    print(f"  Poll interval     : {payload['PollMinutes']} minute(s)")
    print(f"  Active connect    : {'enabled' if payload['ActiveConnect'] else 'disabled'}")
    print(f"  NITC username     : {payload['Username'] or '(not set)'}")
    if payload.get("TargetUser"):
        print(f"  Target user       : {payload['TargetUser']}")
    print(f"  Config file       : {payload['ConfigFile']}")
    print(f"  State directory   : {payload['StateDir']}")
    print(f"  Log file          : {payload['LogPath']}")
    print(f"  Credentials       : {payload['Credentials']}")
    print("")
    print("  Last status       : " + str(payload.get("LastStatus") or "(no run recorded yet)"))
    if payload.get("LastSsid"):
        print(f"  Last SSID         : {payload['LastSsid']}")
    if payload.get("LastSignedInAt"):
        print(f"  Last signed in    : {payload['LastSignedInAt']}")
    if payload.get("UpdatedAt"):
        print(f"  Last run          : {payload['UpdatedAt']}")
    if payload.get("LastErrorKey"):
        print(
            f"  Last error        : {payload['LastErrorKey']} "
            f"at {payload.get('LastErrorLoggedAt') or 'unknown time'}"
        )
    if payload.get("LearnedPortalUrl"):
        print(f"  Learned portal    : {payload['LearnedPortalUrl']}")
    if payload.get("InstalledAt"):
        print(f"  Installed at      : {payload['InstalledAt']}")


def _cmd_run(args: argparse.Namespace) -> int:
    mode = args.mode if args.mode in ("standard", "full") else None
    return run(mode)


def _cmd_status(args: argparse.Namespace) -> int:
    cpath = config_path()
    mode = args.mode or ""
    code, payload = _status_payload(mode, cpath)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        _print_status(payload)
    return code


def _require_root(command_name: str) -> Optional[int]:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return None
    print(
        f"ERROR: '{command_name}' must be run as root (use sudo).",
        file=sys.stderr,
    )
    return 1


def _install_root_from_env() -> Path:
    override = os.environ.get("NITC_WIFI_INSTALL_ROOT", "").strip()
    if override:
        return Path(override)
    return Path("/")


def _cmd_install(args: argparse.Namespace) -> int:
    denied = _require_root("install")
    if denied is not None:
        return denied
    mode = args.mode
    if not mode:
        # Re-running the installer without --mode keeps the existing mode.
        existing_mode = _mode_or_config_mode(None)
        mode = existing_mode
    opts = InstallOptions(
        mode=mode,
        user=args.user,
        ssid=args.ssid,
        portal_url=args.portal_url,
        poll_minutes=args.poll_minutes,
        iface=args.iface,
        profile_name=args.profile_name,
        username=args.username,
        password_stdin=bool(args.password_stdin),
        non_interactive=bool(args.non_interactive),
        keep_credentials=bool(args.keep_credentials),
        skip_start=bool(args.skip_start),
    )
    paths = InstallPaths(root=_install_root_from_env())
    return perform_install(opts, paths)


def _cmd_uninstall(args: argparse.Namespace) -> int:
    denied = _require_root("uninstall")
    if denied is not None:
        return denied
    opts = UninstallOptions(user=args.user)
    paths = InstallPaths(root=_install_root_from_env())
    return perform_uninstall(opts, paths)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nitc-wifi",
        description="NITC WiFi Auto Login for Linux",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run", help="check connection and sign in once")
    p_run.add_argument("--mode", choices=("standard", "full"), default=None)
    p_run.set_defaults(func=_cmd_run)

    p_status = sub.add_parser("status", help="show configuration and last run status")
    p_status.add_argument("--mode", choices=("standard", "full"), default=None)
    p_status.add_argument("--json", action="store_true", help="print JSON")
    p_status.set_defaults(func=_cmd_status)

    p_install = sub.add_parser("install", help="install or update the installation")
    p_install.add_argument(
        "--mode",
        choices=("standard", "full"),
        default=None,
        help="standard (user service + keyring) or full (root service + systemd-creds)",
    )
    p_install.add_argument("--user", default=None, help="Standard mode desktop user")
    p_install.add_argument("--ssid", default=None)
    p_install.add_argument("--profile-name", default=None)
    p_install.add_argument("--portal-url", default=None)
    p_install.add_argument("--poll-minutes", type=int, default=None)
    p_install.add_argument("--iface", default=None)
    p_install.add_argument("--username", default=None)
    p_install.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the NITC password from standard input",
    )
    p_install.add_argument(
        "--non-interactive",
        action="store_true",
        help="never prompt; requires --username and --password-stdin unless saved credentials are kept",
    )
    p_install.add_argument(
        "--keep-credentials",
        action="store_true",
        help="keep saved credentials even when switching modes",
    )
    p_install.add_argument(
        "--skip-start",
        action="store_true",
        help="enable the timer but do not start it immediately",
    )
    p_install.set_defaults(func=_cmd_install)

    p_uninstall = sub.add_parser("uninstall", help="remove the installation")
    p_uninstall.add_argument("--user", default=None, help="Standard mode desktop user")
    p_uninstall.set_defaults(func=_cmd_uninstall)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return 0
