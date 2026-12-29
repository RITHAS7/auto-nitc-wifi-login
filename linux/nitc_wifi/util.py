"""Shared helpers: command execution, logging, state and redaction.

Only the Python standard library is used so the app runs on a stock Ubuntu
installation without extra packages.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import pwd
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Optional, Sequence
from urllib.parse import urlsplit


DEFAULT_PROBE_URL = "http://connectivitycheck.gstatic.com/generate_204"
DEFAULT_PROBE_IP_URL = "http://1.1.1.1/"
UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

STATE_KEYS = (
    "LastStatus",
    "LastSsid",
    "LearnedPortalUrl",
    "LastErrorKey",
    "LastErrorLoggedAt",
    "LastSignedInAt",
    "UpdatedAt",
)

MAX_LOG_BYTES = 524288


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    stdout_bytes: Optional[bytes] = None

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def output(self) -> str:
        text = (self.stdout or "") + ("\n" if self.stdout and self.stderr else "") + (self.stderr or "")
        return text.strip()


def current_username() -> str:
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except Exception:
        return os.environ.get("USER", "")


def user_home(username: Optional[str] = None) -> str:
    if username:
        try:
            return pwd.getpwnam(username).pw_dir
        except KeyError:
            return str(Path.home())
    return str(Path.home())


def build_user_env(username: Optional[str], base_env: Optional[Mapping[str, str]] = None) -> dict:
    env = dict(os.environ if base_env is None else base_env)
    if username:
        try:
            entry = pwd.getpwnam(username)
        except KeyError:
            entry = None
        if entry is not None:
            env["HOME"] = entry.pw_dir
            env["USER"] = entry.pw_name
            env["LOGNAME"] = entry.pw_name
            runtime_dir = f"/run/user/{entry.pw_uid}"
            if os.path.isdir(runtime_dir):
                env["XDG_RUNTIME_DIR"] = runtime_dir
                bus = os.path.join(runtime_dir, "bus")
                if os.path.exists(bus):
                    env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + bus
    else:
        uid = os.geteuid()
        runtime_dir = f"/run/user/{uid}"
        if "XDG_RUNTIME_DIR" not in env and os.path.isdir(runtime_dir):
            env["XDG_RUNTIME_DIR"] = runtime_dir
        if "DBUS_SESSION_BUS_ADDRESS" not in env:
            bus = os.path.join(runtime_dir, "bus")
            if os.path.exists(bus):
                env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + bus
    return env


def run_command(
    argv: Sequence[str],
    *,
    input_text: Optional[str] = None,
    timeout: float = 15,
    env: Optional[Mapping[str, str]] = None,
    as_user: Optional[str] = None,
    cwd: Optional[str] = None,
    binary: bool = False,
) -> CommandResult:
    """Run a command without a shell and return its result.

    Running as another user is only attempted when the current process is
    root and the requested user differs from the current one (the installer
    needs this to write the desktop keyring for the target user).

    With binary=True, stdout is captured as raw bytes in stdout_bytes so
    binary output (for example systemd-creds ciphertext) is never corrupted
    by UTF-8 decoding.  The text stdout is still a lossless latin-1 view for
    logging or backwards compatibility.
    """
    args = [str(a) for a in argv]
    run_env = None
    kwargs: dict = {}
    if env is not None:
        run_env = dict(env)
    if as_user:
        run_env = build_user_env(as_user, run_env)
        if os.geteuid() == 0 and as_user != current_username():
            try:
                entry = pwd.getpwnam(as_user)
                kwargs["user"] = entry.pw_uid
                kwargs["group"] = entry.pw_gid
                try:
                    kwargs["extra_groups"] = os.getgrouplist(as_user, entry.pw_gid)
                except Exception:
                    pass
            except KeyError:
                return CommandResult(1, "", f"Unknown user: {as_user}")
    elif env is not None:
        run_env = build_user_env(None, env)
    else:
        run_env = build_user_env(None)

    try:
        if binary:
            bin_kwargs = dict(kwargs)
            if input_text is None:
                proc = subprocess.run(
                    args,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=timeout,
                    env=run_env,
                    cwd=cwd,
                    **bin_kwargs,
                )
            else:
                proc = subprocess.run(
                    args,
                    input=input_text.encode("utf-8"),
                    capture_output=True,
                    timeout=timeout,
                    env=run_env,
                    cwd=cwd,
                    **bin_kwargs,
                )
            out_bytes = proc.stdout or b""
            err_bytes = proc.stderr or b""
            return CommandResult(
                proc.returncode,
                out_bytes.decode("latin-1"),
                err_bytes.decode("utf-8", errors="replace"),
                stdout_bytes=out_bytes,
            )
        if input_text is None:
            proc = subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=run_env,
                cwd=cwd,
                **kwargs,
            )
        else:
            proc = subprocess.run(
                args,
                input=input_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=run_env,
                cwd=cwd,
                **kwargs,
            )
        return CommandResult(proc.returncode, proc.stdout or "", proc.stderr or "")
    except FileNotFoundError:
        return CommandResult(127, "", f"Command not found: {args[0] if args else ''}", b"")
    except subprocess.TimeoutExpired:
        return CommandResult(124, "", "Command timed out.", b"")
    except Exception as exc:  # pragma: no cover - defensive
        return CommandResult(1, "", str(exc), b"")


def command_exists(name: str, env: Optional[Mapping[str, str]] = None) -> bool:
    path = (env or os.environ).get("PATH", os.environ.get("PATH", ""))
    for part in path.split(os.pathsep):
        if not part:
            continue
        candidate = os.path.join(part, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return True
    return False


def redact_text(value: object) -> str:
    if value is None:
        return ""
    text = str(value)
    text = re.sub(r"[\r\n\t]+", " ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    text = re.sub(r"(?i)(password|passwd|pwd|auth_pass)=([^&\s]+)", r"\1=***", text)
    if len(text) > 300:
        text = text[:300] + "..."
    return text


def now_utc_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def parse_timestamp(value: object) -> Optional[_dt.datetime]:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    candidate = text
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = _dt.datetime.fromisoformat(candidate)
    except ValueError:
        # Older Windows state files may carry 7 fractional digits.
        try:
            if "." in candidate:
                head, tail = candidate.split(".", 1)
                digits = "".join(ch for ch in tail if ch.isdigit())
                tz = ""
                if "+" in tail:
                    tz = "+" + tail.split("+", 1)[1]
                elif "-" in tail:
                    tz = "-" + tail.split("-", 1)[1]
                candidate = head + "." + (digits[:6].ljust(6, "0")) + tz
                parsed = _dt.datetime.fromisoformat(candidate)
            else:
                raise
        except Exception:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.timezone.utc)
    return parsed.astimezone(_dt.timezone.utc)


def is_recent_timestamp(value: object, minutes: int) -> bool:
    parsed = parse_timestamp(value)
    if parsed is None:
        return False
    age_minutes = (_dt.datetime.now(_dt.timezone.utc) - parsed).total_seconds() / 60.0
    if age_minutes < 0:
        return False
    return age_minutes < minutes


def atomic_write(path: Path | str, content: str, mode: Optional[int] = None) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="." + target.name + ".", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, target)
        if mode is not None:
            try:
                os.chmod(target, mode)
            except OSError:
                pass
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_bytes(path: Path | str, content: bytes, mode: Optional[int] = None) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="." + target.name + ".", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, target)
        if mode is not None:
            try:
                os.chmod(target, mode)
            except OSError:
                pass
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def write_log(log_path: Path | str, level: str, message: object, max_bytes: int = MAX_LOG_BYTES) -> None:
    try:
        path = Path(log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            try:
                if path.stat().st_size > max_bytes:
                    old_path = path.with_name(path.name + ".old")
                    if old_path.exists():
                        old_path.unlink()
                    path.replace(old_path)
            except OSError:
                pass
        text = re.sub(r"[\r\n]+", " ", "" if message is None else str(message))
        timestamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"{timestamp} [{str(level).upper()}] {text}\n"
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)
    except Exception:
        # Logging must never break a run.
        pass


def new_state() -> dict:
    return {key: None for key in STATE_KEYS}


def read_state(path: Optional[Path | str]) -> dict:
    state = new_state()
    if not path:
        return state
    try:
        raw = Path(path).read_text(encoding="utf-8")
        if not raw.strip():
            return state
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            return state
        for key in STATE_KEYS:
            value = obj.get(key)
            if value is not None:
                text = str(value)
                if text:
                    state[key] = text
    except Exception:
        pass
    return state


def save_state(path: Optional[Path | str], state: Optional[dict]) -> None:
    if not path or state is None:
        return
    try:
        state["UpdatedAt"] = now_utc_iso()
        payload = {key: state.get(key) for key in STATE_KEYS}
        atomic_write(path, json.dumps(payload, indent=2) + "\n", mode=0o600)
    except Exception:
        pass


def clear_error_state(state: Optional[dict]) -> None:
    if state is not None:
        state["LastErrorKey"] = None
        state["LastErrorLoggedAt"] = None


def set_run_status(state: Optional[dict], status: str, ssid: Optional[str]) -> None:
    if state is not None:
        state["LastStatus"] = status
        state["LastSsid"] = ssid if ssid else None


def write_dedup_log(
    log_path: Optional[Path | str],
    state: Optional[dict],
    level: str,
    message: object,
    error_key: Optional[str] = None,
    window_minutes: int = 15,
) -> bool:
    if state is not None and error_key:
        if state.get("LastErrorKey") == error_key and is_recent_timestamp(state.get("LastErrorLoggedAt"), window_minutes):
            return False
    if log_path:
        write_log(log_path, level, message)
    if state is not None and error_key:
        state["LastErrorKey"] = error_key
        state["LastErrorLoggedAt"] = now_utc_iso()
    return True


def is_valid_http_url(value: object) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    if not text or any(ch.isspace() for ch in text):
        return False
    try:
        parts = urlsplit(text)
        if parts.scheme.lower() not in ("http", "https"):
            return False
        if not parts.hostname:
            return False
        # Accessing port validates malformed ports.
        _ = parts.port
        return True
    except Exception:
        return False


def get_url_host(value: object) -> Optional[str]:
    if not value:
        return None
    try:
        parts = urlsplit(str(value).strip())
        if parts.scheme.lower() not in ("http", "https"):
            return None
        return parts.hostname
    except Exception:
        return None


def url_without_query(url: str) -> str:
    try:
        parts = urlsplit(url)
        path = parts.path or "/"
        return f"{parts.scheme}://{parts.netloc}{path}"
    except Exception:
        return url


def split_lines(text: str) -> list[str]:
    return [line.rstrip("\r") for line in (text or "").splitlines()]


def join_nonempty(items: Iterable[str], sep: str = " ") -> str:
    return sep.join(item for item in items if item)
