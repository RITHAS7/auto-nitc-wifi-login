"""Configuration loading, defaults and runtime paths."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .util import (
    DEFAULT_PROBE_IP_URL,
    DEFAULT_PROBE_URL,
    atomic_write,
    build_user_env,
    get_url_host,
    is_valid_http_url,
    user_home,
)


DEFAULT_SSID = "MBH2_WiFi"
DEFAULT_PROFILE_NAME = DEFAULT_SSID
LEGACY_DEFAULT_PROFILE_NAME = "NitcWifi-MBH2_WiFi"
DEFAULT_PORTAL_URL = "http://172.20.28.1:8002/index.php?zone=hostelzone"
DEFAULT_POLL_SECONDS = 30
MIN_POLL_SECONDS = 10
MAX_POLL_SECONDS = 86400
DEFAULT_CONFIG_PATH = "/etc/nitc-wifi/config.json"


class ConfigError(Exception):
    pass


@dataclass
class RuntimePaths:
    config_path: Path
    state_dir: Path
    state_path: Path
    log_path: Path
    lock_path: Path
    user: Optional[str] = None


def config_path() -> Path:
    return Path(os.environ.get("NITC_WIFI_CONFIG") or DEFAULT_CONFIG_PATH)


def default_state_dir(user: Optional[str] = None, config: Optional[dict] = None) -> Path:
    env_override = os.environ.get("NITC_WIFI_STATE_DIR")
    if env_override:
        return Path(env_override)
    if config:
        configured = config.get("StateDir")
        if configured:
            return Path(str(configured))
    home = user_home(user)
    xdg_state = None
    if not user:
        xdg_state = os.environ.get("XDG_STATE_HOME")
    if xdg_state:
        return Path(xdg_state) / "nitc-wifi"
    return Path(home) / ".local" / "state" / "nitc-wifi"


def get_runtime_paths(
    user: Optional[str] = None, config: Optional[dict] = None
) -> RuntimePaths:
    cpath = config_path()
    state_dir = default_state_dir(user=user, config=config)
    return RuntimePaths(
        config_path=cpath,
        state_dir=state_dir,
        state_path=state_dir / "state.json",
        log_path=state_dir / "nitc-wifi.log",
        lock_path=state_dir / "lock",
        user=user,
    )


def _validate_portal_host(url: str) -> bool:
    # Imported lazily to avoid a module cycle at import time.
    from .portal import test_allowed_portal_host

    host = get_url_host(url)
    return bool(host) and test_allowed_portal_host(host)


def load_config(path: Optional[Path | str] = None) -> dict:
    target = Path(path) if path else config_path()
    if not target.exists():
        raise ConfigError("config.json not found.")
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"config.json could not be read: {exc}") from exc
    if not raw.strip():
        raise ConfigError("config.json is empty.")
    try:
        obj = json.loads(raw)
    except Exception as exc:
        raise ConfigError("config.json is not valid JSON.") from exc
    if not isinstance(obj, dict):
        raise ConfigError("config.json is not a valid JSON object.")

    ssid = obj.get("Ssid")
    ssid = "" if ssid is None else str(ssid)
    if not ssid.strip():
        raise ConfigError("config.json is missing the SSID.")

    profile_name = obj.get("ProfileName")
    profile_name = "" if profile_name is None else str(profile_name)
    if not profile_name.strip():
        profile_name = ssid

    portal_url = obj.get("PortalUrl")
    portal_url = "" if portal_url is None else str(portal_url).strip()
    if not is_valid_http_url(portal_url):
        raise ConfigError("config.json PortalUrl is missing or invalid.")

    probe_url = obj.get("ProbeUrl")
    probe_url = "" if probe_url is None else str(probe_url).strip()
    if not is_valid_http_url(probe_url):
        probe_url = DEFAULT_PROBE_URL

    probe_ip_url = obj.get("ProbeIpUrl")
    probe_ip_url = "" if probe_ip_url is None else str(probe_ip_url).strip()
    if not is_valid_http_url(probe_ip_url):
        probe_ip_url = DEFAULT_PROBE_IP_URL

    poll_seconds = DEFAULT_POLL_SECONDS
    raw_seconds = obj.get("PollSeconds")
    parsed_seconds = False
    if raw_seconds is not None:
        try:
            parsed = int(raw_seconds)
            if MIN_POLL_SECONDS <= parsed <= MAX_POLL_SECONDS:
                poll_seconds = parsed
                parsed_seconds = True
        except (TypeError, ValueError):
            pass
    if not parsed_seconds:
        raw_minutes = obj.get("PollMinutes")
        if raw_minutes is not None:
            try:
                parsed = int(raw_minutes)
                # The old default was 2 minutes; migrate it to the new
                # 30-second default. Preserve deliberately customized values.
                if parsed == 2:
                    poll_seconds = DEFAULT_POLL_SECONDS
                elif 1 <= parsed <= 1440:
                    poll_seconds = max(MIN_POLL_SECONDS, min(MAX_POLL_SECONDS, parsed * 60))
            except (TypeError, ValueError):
                pass

    def text_field(name: str) -> str:
        value = obj.get(name)
        return "" if value is None else str(value)

    managed_profile = True
    if "ProfileManagedByApp" in obj:
        managed_profile = bool(obj.get("ProfileManagedByApp"))

    return {
        "Version": obj.get("Version", 1),
        "Ssid": ssid,
        "ProfileName": profile_name,
        "ProfileManagedByApp": managed_profile,
        "PortalUrl": portal_url,
        "ProbeUrl": probe_url,
        "ProbeIpUrl": probe_ip_url,
        "PollSeconds": poll_seconds,
        "Username": text_field("Username"),
        "TargetUser": text_field("TargetUser"),
        "Interface": text_field("Interface"),
        "Backend": text_field("Backend"),
        "StateDir": text_field("StateDir"),
        "InstalledAt": text_field("InstalledAt"),
    }


def write_config(path: Path | str, config: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o755)
    except OSError:
        pass
    atomic_write(target, json.dumps(config, indent=2, sort_keys=False) + "\n", mode=0o644)


def validate_portal_url(url: str) -> bool:
    return is_valid_http_url(url) and _validate_portal_host(url)


def target_user_default_state_dir(username: str) -> str:
    home = user_home(username)
    env = build_user_env(username)
    xdg = env.get("XDG_STATE_HOME")
    if xdg:
        return str(Path(xdg) / "nitc-wifi")
    return str(Path(home) / ".local" / "state" / "nitc-wifi")
