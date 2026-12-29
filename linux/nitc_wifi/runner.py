"""Main single-shot run loop for NITC WiFi Auto Login on Linux."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
from typing import Callable, Optional

from . import portal as portal_module
from .backends import BackendError, detect_backend, get_interface_addresses
from .config import ConfigError, config_path, get_runtime_paths, load_config
from .credentials import CredentialError, load_credentials
from .portal import (
    find_portal,
    get_allowed_portal_hosts,
    get_connectivity_status,
    get_portal_candidates,
    invoke_portal_login,
)
from .util import (
    clear_error_state,
    get_url_host,
    is_valid_http_url,
    now_utc_iso,
    read_state,
    redact_text,
    save_state,
    set_run_status,
    write_dedup_log,
    write_log,
)


def acquire_lock(lock_path: Path | str):
    """Take a non-blocking exclusive lock file and return its handle."""
    path = Path(lock_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a+", encoding="utf-8")
    except OSError:
        return None
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            handle.close()
        except OSError:
            pass
        return None
    try:
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()) + "\n")
        handle.flush()
    except OSError:
        pass
    return handle


def release_lock(handle) -> None:
    if handle is None:
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        handle.close()
    except OSError:
        pass


def _safe_ssid(backend, iface) -> str:
    try:
        value = backend.current_ssid(iface)
        return "" if value is None else str(value)
    except Exception:
        return ""


def _run_flow(
    mode: str,
    config: dict,
    paths,
    state: dict,
    backend,
    username: str,
    password: str,
) -> tuple[str, int]:
    log_path = paths.log_path
    target_ssid = str(config.get("Ssid", ""))
    try:
        iface = backend.get_interface()
    except Exception:
        iface = None
    if not iface:
        write_dedup_log(log_path, state, "WARN", "No Wi-Fi adapter found.", "no-adapter", 15)
        return "NITC WiFi: no Wi-Fi adapter found.", 0

    current_ssid = _safe_ssid(backend, iface)
    on_target = bool(current_ssid) and current_ssid == target_ssid

    if not on_target:
        if mode == "full" and config.get("ActiveConnect"):
            visible = []
            try:
                visible = list(backend.visible_ssids(iface) or [])
            except Exception:
                visible = []
            seen_target = any(
                str(candidate).casefold() == target_ssid.casefold()
                for candidate in visible
                if candidate is not None
            )
            if seen_target:
                write_log(log_path, "INFO", f"Connecting to {target_ssid} on {iface}.")
                connect_result = (False, "connection timed out")
                try:
                    connect_result = backend.connect(
                        target_ssid,
                        str(config.get("ProfileName", target_ssid)),
                        iface,
                        timeout=15,
                    )
                except Exception as exc:
                    connect_result = (False, redact_text(exc) or "connection timed out")
                ok = bool(connect_result[0]) if connect_result else False
                reason = ""
                if connect_result and len(connect_result) > 1:
                    reason = redact_text(connect_result[1])
                if ok:
                    write_log(log_path, "INFO", f"Connected to {target_ssid}.")
                else:
                    write_dedup_log(
                        log_path,
                        state,
                        "WARN",
                        f"Could not connect to {target_ssid}: {reason or 'connection timed out'}",
                        "connect-failed",
                        15,
                    )
                current_ssid = _safe_ssid(backend, iface)
                on_target = bool(current_ssid) and current_ssid == target_ssid
            else:
                write_dedup_log(
                    log_path,
                    state,
                    "WARN",
                    f"{target_ssid} is not in range.",
                    "ssid-not-visible",
                    15,
                )

    if not on_target:
        current_display = current_ssid if current_ssid else "none"
        stored_ssid = current_ssid if current_ssid else None
        previous_status = str(state.get("LastStatus") or "")
        previous_ssid = state.get("LastSsid")
        if previous_status != "NotConnected" or previous_ssid != (stored_ssid or None):
            write_log(
                log_path,
                "INFO",
                f"Waiting for {target_ssid} (current: {current_display}).",
            )
        set_run_status(state, "NotConnected", stored_ssid)
        return f"NITC WiFi: waiting for {target_ssid} (current: {current_display}).", 0

    previous_status = str(state.get("LastStatus") or "")
    try:
        probe = get_connectivity_status(
            str(config.get("ProbeUrl", "")),
            str(config.get("ProbeIpUrl", "")),
        )
    except Exception as exc:
        probe = {
            "Status": "Failed",
            "PortalUrl": None,
            "Body": None,
            "Reason": "probe error: " + redact_text(exc),
            "ProbeUrl": str(config.get("ProbeUrl", "")),
        }
    probe_status = str(probe.get("Status") or "")
    probe_reason = str(probe.get("Reason") or "")
    probe_portal_url = str(probe.get("PortalUrl") or "")
    if not probe_status:
        probe_status = "Failed"
        if not probe_reason:
            probe_reason = "no probe result"

    if probe_status == "Online":
        if previous_status != "Online":
            write_log(log_path, "INFO", f"Online on {target_ssid}.")
        clear_error_state(state)
        set_run_status(state, "Online", target_ssid)
        return f"NITC WiFi: online on {target_ssid}.", 0

    try:
        allowed_hosts = get_allowed_portal_hosts(config, state)
    except Exception:
        allowed_hosts = []

    portal_url = ""
    if probe_status == "Captive" and is_valid_http_url(probe_portal_url):
        probe_host = get_url_host(probe_portal_url)
        if probe_host and portal_module.test_host_allowed_by_core(probe_host, allowed_hosts):
            portal_url = probe_portal_url

    if not portal_url:
        try:
            addresses = get_interface_addresses(iface)
        except Exception:
            addresses = []
        try:
            candidates = get_portal_candidates(config, state, addresses, allowed_hosts)
        except Exception:
            candidates = []
        found = None
        if candidates:
            try:
                found = find_portal(candidates, allowed_hosts=allowed_hosts, timeout_ms=4000)
            except Exception:
                found = None
        if found is not None and is_valid_http_url(found.get("Url")):
            portal_url = str(found.get("Url"))
        elif probe_status == "Captive" and is_valid_http_url(probe_portal_url):
            # Leave the unvalidated URL for invoke_portal_login to refuse; it
            # never sends credentials there.
            portal_url = probe_portal_url

    if not portal_url:
        reason_text = redact_text(probe_reason) or "unknown"
        write_dedup_log(
            log_path,
            state,
            "WARN",
            f"No internet and no login portal reachable ({reason_text}).",
            "no-portal",
            15,
        )
        set_run_status(state, "Failed", target_ssid)
        return "NITC WiFi: offline; no login portal reachable.", 0

    try:
        login = invoke_portal_login(
            portal_url,
            username,
            password,
            allowed_hosts=allowed_hosts,
            fallback_pfsense_url=str(config.get("PortalUrl", "")),
            probe_url=str(config.get("ProbeUrl", "")),
            probe_ip_url=str(config.get("ProbeIpUrl", "")),
        )
    except Exception:
        login = {
            "Success": False,
            "Message": "Login request failed.",
            "PageUrl": None,
            "Submitted": False,
        }
    if login is None:
        login = {
            "Success": False,
            "Message": "Login returned no result.",
            "PageUrl": None,
            "Submitted": False,
        }

    if login.get("Success") is True:
        write_log(log_path, "INFO", f"Signed in to {target_ssid}.")
        page_url = str(login.get("PageUrl") or "")
        if is_valid_http_url(page_url):
            page_host = get_url_host(page_url)
            if page_host and portal_module.test_host_allowed_by_core(page_host, allowed_hosts):
                normalized_page = portal_module.normalize_absolute_url(page_url) or page_url
                state["LearnedPortalUrl"] = normalized_page
        state["LastSignedInAt"] = now_utc_iso()
        clear_error_state(state)
        set_run_status(state, "Online", target_ssid)
        return f"NITC WiFi: signed in to {target_ssid}.", 0

    message = redact_text(login.get("Message") or "") or "Login failed."
    write_dedup_log(
        log_path,
        state,
        "WARN",
        f"Login failed: {message}",
        "login-failed",
        10,
    )
    set_run_status(state, "LoginFailed", target_ssid)
    return f"NITC WiFi: login failed: {message}", 1


def _configured_mode_from_file(path: Path) -> Optional[str]:
    try:
        raw = path.read_text(encoding="utf-8")
        import json

        obj = json.loads(raw)
        if isinstance(obj, dict):
            mode = str(obj.get("Mode", "")).strip().lower()
            if mode in ("standard", "full"):
                return mode
    except Exception:
        pass
    return None


def run(
    mode: Optional[str] = None,
    *,
    out: Callable[[str], None] = print,
) -> int:
    cpath = config_path()
    requested_mode = mode if mode in ("standard", "full") else None
    # Load configuration first so a custom StateDir (for Standard mode) is
    # respected by the lock file.
    try:
        config = load_config(cpath)
    except Exception as exc:
        fallback_mode = requested_mode or _configured_mode_from_file(cpath) or "standard"
        fallback_paths = get_runtime_paths(fallback_mode)
        write_log(fallback_paths.log_path, "ERROR", "Configuration error: " + redact_text(exc))
        out("NITC WiFi: configuration error.")
        return 1
    effective_mode = requested_mode or str(config.get("Mode") or "standard")
    paths = get_runtime_paths(effective_mode, config=config)
    lock_handle = acquire_lock(paths.lock_path)
    if lock_handle is None:
        out("NITC WiFi: another run is already in progress.")
        return 0

    state = None
    exit_code = 1
    status_line = "NITC WiFi: unexpected error."
    try:
        try:
            username, password = load_credentials(effective_mode, config, paths.cred_path)
        except CredentialError as exc:
            write_log(paths.log_path, "ERROR", "Credential error: " + redact_text(exc))
            out("NITC WiFi: credential error.")
            return 1
        except Exception as exc:
            write_log(paths.log_path, "ERROR", "Credential error: " + redact_text(exc))
            out("NITC WiFi: credential error.")
            return 1
        try:
            backend = detect_backend(config.get("Interface") or None)
        except Exception as exc:
            write_log(paths.log_path, "ERROR", redact_text(exc))
            out("NITC WiFi: no supported Wi-Fi backend found.")
            return 1
        state = read_state(paths.state_path)
        status_line, exit_code = _run_flow(
            effective_mode, config, paths, state, backend, username, password
        )
    except Exception as exc:
        write_log(paths.log_path, "ERROR", "Unexpected error: " + redact_text(exc))
        status_line = "NITC WiFi: unexpected error."
        exit_code = 1
    finally:
        try:
            if state is not None:
                save_state(paths.state_path, state)
        except Exception:
            pass
        release_lock(lock_handle)
    out(status_line)
    return exit_code
