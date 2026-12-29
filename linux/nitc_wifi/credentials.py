"""Credential storage.

Standard mode: libsecret via secret-tool (desktop login keyring).
Full mode: systemd-creds encrypted credential file (TPM-backed when available,
host-key fallback otherwise).

No plaintext password is ever written to disk or included in logs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable, Optional

from .util import CommandResult, atomic_write_bytes, command_exists, redact_text, run_command


SECRET_SERVICE = "nitc-wifi"
SECRET_ATTRIBUTE = "username"
SECRET_LABEL = "NITC WiFi"
CREDENTIAL_NAME = "nitc-wifi-creds"


class CredentialError(Exception):
    pass


Runner = Callable[..., CommandResult]


def _trim_secret_output(text: str) -> str:
    # secret-tool prints the secret followed by a newline.
    if text.endswith("\r\n"):
        return text[:-2]
    if text.endswith("\n") or text.endswith("\r"):
        return text[:-1]
    return text


def load_standard_password(
    username: str,
    *,
    as_user: Optional[str] = None,
    runner: Runner = run_command,
) -> str:
    if not username:
        raise CredentialError("stored credentials are incomplete.")
    if not command_exists("secret-tool"):
        raise CredentialError("secret-tool is not installed (install libsecret-tools).")
    result = runner(
        [
            "secret-tool",
            "lookup",
            "service",
            SECRET_SERVICE,
            SECRET_ATTRIBUTE,
            str(username),
        ],
        timeout=10,
        as_user=as_user,
    )
    if result.returncode != 0:
        detail = redact_text(result.stderr or result.stdout)
        if not detail:
            detail = "no matching entry in the desktop keyring"
        raise CredentialError(
            "could not read the saved password from the desktop keyring "
            f"(service {SECRET_SERVICE}, username {username}): {detail}"
        )
    secret = _trim_secret_output(result.stdout)
    if not secret:
        raise CredentialError("the saved password in the desktop keyring is empty.")
    return secret


def store_standard_password(
    username: str,
    password: str,
    *,
    as_user: Optional[str] = None,
    runner: Runner = run_command,
) -> None:
    if not username:
        raise CredentialError("stored credentials are incomplete.")
    if not command_exists("secret-tool"):
        raise CredentialError(
            "secret-tool is not installed. Install it first (Ubuntu/Debian: sudo apt install libsecret-tools)."
        )
    result = runner(
        [
            "secret-tool",
            "store",
            f"--label={SECRET_LABEL}",
            "service",
            SECRET_SERVICE,
            SECRET_ATTRIBUTE,
            str(username),
        ],
        input_text=str(password),
        timeout=15,
        as_user=as_user,
    )
    if result.returncode != 0:
        detail = redact_text(result.stderr or result.stdout)
        hint = (
            "Could not save the password in the desktop keyring. "
            "Run the installer from a terminal inside the user's desktop session "
            "(with the login keyring unlocked and libsecret-tools installed)."
        )
        if detail:
            hint += " Details: " + detail
        raise CredentialError(hint)


def clear_standard_password(
    username: str,
    *,
    as_user: Optional[str] = None,
    runner: Runner = run_command,
) -> None:
    if not username or not command_exists("secret-tool"):
        return
    try:
        runner(
            [
                "secret-tool",
                "clear",
                "service",
                SECRET_SERVICE,
                SECRET_ATTRIBUTE,
                str(username),
            ],
            timeout=10,
            as_user=as_user,
        )
    except Exception:
        pass


def store_full_credentials(
    cred_path: Path | str,
    username: str,
    password: str,
    *,
    runner: Runner = run_command,
) -> None:
    if not command_exists("systemd-creds"):
        raise CredentialError("systemd-creds is not available (systemd is required for Full mode).")
    if not username:
        raise CredentialError("stored credentials are incomplete.")
    payload = json.dumps({"Username": str(username), "Password": str(password)})
    target = Path(cred_path)
    attempts = (
        ["systemd-creds", "encrypt", f"--name={CREDENTIAL_NAME}", "--with-key=auto", "-", "-"],
        ["systemd-creds", "encrypt", f"--name={CREDENTIAL_NAME}", "--with-key=host", "-", "-"],
    )
    last_error = ""
    ciphertext: Optional[bytes] = None
    for argv in attempts:
        result = runner(argv, input_text=payload, timeout=30, binary=True)
        if result.returncode == 0:
            if result.stdout_bytes is not None:
                candidate = result.stdout_bytes
            else:
                # Support injected runners that return text only.
                candidate = (result.stdout or "").encode("latin-1")
            if candidate.strip():
                ciphertext = candidate
                break
        last_error = redact_text(result.stderr or result.stdout)
    if ciphertext is None:
        raise CredentialError(
            "could not encrypt credentials with systemd-creds"
            + (": " + last_error if last_error else ".")
        )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass
    except OSError as exc:
        raise CredentialError(f"could not create credential directory: {exc}") from exc
    try:
        atomic_write_bytes(target, ciphertext, mode=0o600)
    except OSError as exc:
        raise CredentialError(f"could not write credentials file: {exc}") from exc


def load_full_credentials(
    cred_path: Path | str,
    *,
    runner: Runner = run_command,
) -> tuple[str, str]:
    path = Path(cred_path)
    if not path.exists():
        raise CredentialError(f"Credentials file not found: {path}")
    if not command_exists("systemd-creds"):
        raise CredentialError("systemd-creds is not available (systemd is required for Full mode).")
    result = runner(
        ["systemd-creds", "decrypt", f"--name={CREDENTIAL_NAME}", str(path), "-"],
        timeout=20,
    )
    if result.returncode != 0:
        detail = redact_text(result.stderr or result.stdout)
        raise CredentialError(
            "Could not decrypt credentials file: " + detail if detail else "Could not decrypt credentials file."
        )
    raw = result.stdout
    try:
        obj = json.loads(raw)
    except Exception as exc:
        raise CredentialError(f"Credentials file is corrupt (invalid JSON): {path}") from exc
    if not isinstance(obj, dict):
        raise CredentialError(f"Credentials file is corrupt (not a JSON object): {path}")
    raw_username = obj.get("Username")
    raw_password = obj.get("Password")
    username = "" if raw_username is None else str(raw_username)
    password = "" if raw_password is None else str(raw_password)
    if not username or not password:
        raise CredentialError("stored credentials are incomplete.")
    return username, password


def load_credentials(
    mode: str,
    config: dict,
    cred_path: Path | str,
    *,
    as_user: Optional[str] = None,
    runner: Runner = run_command,
) -> tuple[str, str]:
    if mode == "full":
        return load_full_credentials(cred_path, runner=runner)
    username = str(config.get("Username", "") or "")
    if not username:
        raise CredentialError("stored credentials are incomplete.")
    password = load_standard_password(username, as_user=as_user, runner=runner)
    return username, password


def remove_credentials(
    mode: str,
    config: dict,
    cred_path: Path | str,
    *,
    target_user: Optional[str] = None,
    runner: Runner = run_command,
) -> None:
    if mode == "full":
        path = Path(cred_path)
        try:
            if path.exists():
                path.unlink()
        except OSError as exc:
            raise CredentialError(f"could not remove credentials file: {exc}") from exc
        return
    username = str(config.get("Username", "") or "")
    if username:
        clear_standard_password(username, as_user=target_user, runner=runner)
