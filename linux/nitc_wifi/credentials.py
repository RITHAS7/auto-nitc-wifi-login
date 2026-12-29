"""Credential storage in the desktop login keyring via libsecret.

No plaintext password is ever written to disk or included in logs.
"""

from __future__ import annotations

from typing import Callable, Optional

from .util import CommandResult, command_exists, redact_text, run_command


SECRET_SERVICE = "nitc-wifi"
SECRET_ATTRIBUTE = "username"
SECRET_LABEL = "NITC WiFi"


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


def load_credentials(
    config: dict,
    *,
    as_user: Optional[str] = None,
    runner: Runner = run_command,
) -> tuple[str, str]:
    username = str(config.get("Username", "") or "")
    if not username:
        raise CredentialError("stored credentials are incomplete.")
    password = load_standard_password(username, as_user=as_user, runner=runner)
    return username, password


def remove_credentials(
    config: dict,
    *,
    target_user: Optional[str] = None,
    runner: Runner = run_command,
) -> None:
    username = str(config.get("Username", "") or "")
    if username:
        clear_standard_password(username, as_user=target_user, runner=runner)
