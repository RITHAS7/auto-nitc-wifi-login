"""Wi-Fi backend adapters: NetworkManager, wpa_supplicant and iwd.

Detection order is intentionally fixed:
    nmcli (NetworkManager) -> wpa_cli (wpa_supplicant) -> iwctl (iwd)

The adapters are small wrappers around the standard command-line clients.
They never receive the portal password; only Wi-Fi profile commands are run.
"""

from __future__ import annotations

import ipaddress
import os
import re
import struct
import time
from pathlib import Path
from typing import Optional

from .util import atomic_write, command_exists, run_command, split_lines


class BackendError(Exception):
    pass


def _run(argv: list[str], timeout: float = 10) -> "CommandResult":
    return run_command(argv, timeout=timeout)


def _valid_ipv4(value: str) -> Optional[str]:
    try:
        addr = ipaddress.IPv4Address(value.strip())
        if str(addr) == "0.0.0.0":
            return None
        return str(addr)
    except Exception:
        return None


def get_interface_addresses(interface: Optional[str]) -> list[str]:
    """Return candidate gateway/DNS IPv4 addresses for the interface."""
    if not interface:
        return []
    addresses: list[str] = []
    seen: set[str] = set()

    def add(value: Optional[str]) -> None:
        if value and value not in seen:
            seen.add(value)
            addresses.append(value)

    route = _run(["ip", "-4", "route", "show", "default", "dev", interface], timeout=5)
    if route.ok:
        match = re.search(r"\bdefault\s+via\s+(\d{1,3}(?:\.\d{1,3}){3})", route.stdout)
        if match:
            add(_valid_ipv4(match.group(1)))
    if not addresses:
        # Fallback for systems without the ip command: parse /proc/net/route.
        try:
            for line in Path("/proc/net/route").read_text(encoding="ascii", errors="replace").splitlines()[1:]:
                fields = line.split()
                if len(fields) < 4 or fields[0] != interface:
                    continue
                if fields[1] != "00000000":
                    continue
                # Destination is already filtered to the default route.
                try:
                    gateway = struct.pack("<I", int(fields[2], 16))
                    add(_valid_ipv4(str(ipaddress.IPv4Address(gateway))))
                except Exception:
                    pass
        except Exception:
            pass

    dns_found = False
    resolve = _run(["resolvectl", "dns", interface], timeout=5)
    if resolve.ok:
        for match in re.finditer(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", resolve.stdout):
            ip = _valid_ipv4(match.group(1))
            if ip:
                add(ip)
                dns_found = True
    if not dns_found:
        try:
            resolv_path = Path(os.environ.get("NITC_WIFI_RESOLV_CONF", "/etc/resolv.conf"))
            for line in resolv_path.read_text(encoding="utf-8", errors="replace").splitlines():
                match = re.match(r"^\s*nameserver\s+(\d{1,3}(?:\.\d{1,3}){3})\b", line)
                if match:
                    add(_valid_ipv4(match.group(1)))
        except Exception:
            pass
    return addresses


def _nmcli_unescape(value: str) -> str:
    result: list[str] = []
    i = 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value):
            result.append(value[i + 1])
            i += 2
            continue
        result.append(value[i])
        i += 1
    return "".join(result)


def _nmcli_split(line: str) -> list[str]:
    fields: list[str] = []
    current: list[str] = []
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and i + 1 < len(line):
            current.append(ch)
            current.append(line[i + 1])
            i += 2
            continue
        if ch == ":":
            fields.append(_nmcli_unescape("".join(current)))
            current = []
            i += 1
            continue
        current.append(ch)
        i += 1
    fields.append(_nmcli_unescape("".join(current)))
    return fields


class NetworkManagerBackend:
    name = "nmcli"
    display_name = "NetworkManager (nmcli)"

    def __init__(self, interface: Optional[str] = None):
        self._interface = interface or None

    def available(self) -> bool:
        if not command_exists("nmcli"):
            return False
        res = _run(["nmcli", "-t", "-f", "RUNNING", "general"], timeout=5)
        if not res.ok:
            return False
        return res.stdout.strip().lower() == "running"

    def get_interface(self) -> Optional[str]:
        if self._interface:
            return self._interface
        res = _run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device", "status"], timeout=8)
        if not res.ok:
            return None
        for line in split_lines(res.stdout):
            if not line.strip():
                continue
            fields = _nmcli_split(line)
            if len(fields) >= 2 and fields[1].strip().lower() == "wifi":
                device = fields[0].strip()
                if device:
                    self._interface = device
                    return device
        return None

    def _connection_names(self) -> list[str]:
        res = _run(["nmcli", "-t", "-f", "NAME", "connection", "show"], timeout=8)
        if not res.ok:
            return []
        names: list[str] = []
        for line in split_lines(res.stdout):
            if line.strip():
                names.append(_nmcli_unescape(line).strip())
        return names

    def current_ssid(self, interface: Optional[str] = None) -> Optional[str]:
        iface = interface or self.get_interface()
        if not iface:
            return None
        commands = (
            ["nmcli", "-t", "-f", "IN-USE,SSID", "device", "wifi", "list", "--rescan", "no"],
            ["nmcli", "-t", "-f", "ACTIVE,SSID", "device", "wifi"],
        )
        for argv in commands:
            res = _run(argv, timeout=8)
            if not res.ok:
                continue
            for line in split_lines(res.stdout):
                if not line.strip():
                    continue
                fields = _nmcli_split(line)
                if len(fields) < 2:
                    continue
                marker = fields[0].strip().lower()
                ssid = fields[1].strip()
                if marker in ("*", "yes", "active") and ssid:
                    return ssid
            # A successful command with no active marker means disconnected.
            if res.stdout.strip():
                return None
        return None

    def visible_ssids(self, interface: Optional[str] = None) -> list[str]:
        res = _run(
            ["nmcli", "-t", "-f", "SSID", "device", "wifi", "list", "--rescan", "yes"],
            timeout=20,
        )
        if not res.ok:
            return []
        results: list[str] = []
        seen: set[str] = set()
        for line in split_lines(res.stdout):
            if not line.strip():
                continue
            fields = _nmcli_split(line)
            ssid = fields[0].strip() if fields else ""
            if not ssid or ssid == "--":
                continue
            key = ssid.lower()
            if key in seen:
                continue
            seen.add(key)
            results.append(ssid)
        return results

    def create_profile(self, ssid: str, profile_name: str, interface: Optional[str] = None) -> None:
        iface = interface or self.get_interface() or "*"
        names = self._connection_names()
        if profile_name in names:
            res = _run(
                [
                    "nmcli",
                    "connection",
                    "modify",
                    profile_name,
                    "connection.autoconnect",
                    "yes",
                    "connection.autoconnect-priority",
                    "100",
                    "802-11-wireless.ssid",
                    ssid,
                ],
                timeout=15,
            )
            if not res.ok:
                raise BackendError(res.output or f"nmcli could not update profile '{profile_name}'.")
            return
        res = _run(
            [
                "nmcli",
                "connection",
                "add",
                "type",
                "wifi",
                "con-name",
                profile_name,
                "ifname",
                iface,
                "ssid",
                ssid,
            ],
            timeout=15,
        )
        if not res.ok:
            raise BackendError(res.output or f"nmcli could not create profile '{profile_name}'.")
        res = _run(
            [
                "nmcli",
                "connection",
                "modify",
                profile_name,
                "connection.autoconnect",
                "yes",
                "connection.autoconnect-priority",
                "100",
            ],
            timeout=15,
        )
        if not res.ok:
            raise BackendError(res.output or f"nmcli could not configure profile '{profile_name}'.")

    def delete_profile(self, ssid: str, profile_name: str) -> bool:
        if profile_name not in self._connection_names():
            return False
        res = _run(["nmcli", "connection", "delete", profile_name], timeout=15)
        if not res.ok:
            raise BackendError(res.output or f"nmcli could not delete profile '{profile_name}'.")
        return True

    def connect(self, ssid: str, profile_name: str, interface: Optional[str] = None, timeout: int = 15) -> tuple[bool, str]:
        iface = interface or self.get_interface()
        if not iface:
            return False, "no Wi-Fi interface"
        res = _run(
            ["nmcli", "connection", "up", profile_name, "ifname", iface],
            timeout=max(5, timeout),
        )
        if not res.ok:
            return False, res.output or "connection failed"
        deadline = time.monotonic() + max(1, timeout)
        while time.monotonic() < deadline:
            current = self.current_ssid(iface)
            if current == ssid:
                return True, ""
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.5, remaining))
        return False, "connection timed out"


class WpaSupplicantBackend:
    name = "wpa_cli"
    display_name = "wpa_supplicant (wpa_cli)"

    def __init__(self, interface: Optional[str] = None, conf_path: Optional[Path | str] = None):
        self._interface = interface or None
        self.conf_path = Path(
            conf_path
            or os.environ.get("NITC_WIFI_WPA_CONF")
            or "/etc/wpa_supplicant/wpa_supplicant.conf"
        )

    def _run_wpa(self, args: list[str], timeout: float = 10, interface: Optional[str] = None):
        iface = interface or self.get_interface()
        argv = ["wpa_cli"]
        if iface:
            argv += ["-i", iface]
        argv += args
        return _run(argv, timeout=timeout)

    def available(self) -> bool:
        if not command_exists("wpa_cli"):
            return False
        if self._interface:
            status = self._status(self._interface)
            if status is not None:
                return True
        res = _run(["wpa_cli", "interface"], timeout=5)
        if res.ok:
            found = self._parse_interfaces(res.stdout)
            if found:
                if not self._interface:
                    self._interface = found[0]
                return True
        res = _run(["wpa_cli", "status"], timeout=5)
        if res.ok:
            text = res.stdout
            match = re.search(r"Selected interface '([^']+)'", text)
            if match and not self._interface:
                self._interface = match.group(1)
            if "wpa_state=" in text:
                return True
        return False

    @staticmethod
    def _parse_interfaces(text: str) -> list[str]:
        interfaces: list[str] = []
        for line in split_lines(text):
            stripped = line.strip()
            if not stripped:
                continue
            match = re.search(r"Selected interface '([^']+)'", stripped)
            if match:
                name = match.group(1)
            elif (
                stripped.lower() in ("available interfaces:", "interfaces:")
                or stripped.lower().startswith("available interfaces")
                or stripped.startswith("bssid=")
                or "=" in stripped
                or stripped in ("OK", "FAIL")
            ):
                continue
            else:
                name = stripped
            if name and name not in interfaces:
                interfaces.append(name)
        return interfaces

    def get_interface(self) -> Optional[str]:
        if self._interface:
            return self._interface
        res = _run(["wpa_cli", "interface"], timeout=5)
        if res.ok:
            found = self._parse_interfaces(res.stdout)
            if found:
                self._interface = found[0]
                return self._interface
        return None

    def _status(self, interface: Optional[str] = None) -> Optional[dict]:
        res = self._run_wpa(["status"], timeout=8, interface=interface)
        if not res.ok:
            return None
        data: dict[str, str] = {}
        for line in split_lines(res.stdout):
            if "=" in line:
                key, value = line.split("=", 1)
                data[key.strip()] = value.strip()
        if not data:
            return None
        return data

    def current_ssid(self, interface: Optional[str] = None) -> Optional[str]:
        status = self._status(interface)
        if not status:
            return None
        if status.get("wpa_state", "").upper() != "COMPLETED":
            return None
        ssid = status.get("ssid", "")
        return ssid or None

    def visible_ssids(self, interface: Optional[str] = None) -> list[str]:
        self._run_wpa(["scan"], timeout=10, interface=interface)
        res = self._run_wpa(["scan_results"], timeout=10, interface=interface)
        if not res.ok:
            return []
        results: list[str] = []
        seen: set[str] = set()
        for line in split_lines(res.stdout):
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.lower().startswith("bssid /") or stripped.lower().startswith("bssid\t"):
                continue
            if "\t" in line:
                fields = line.split("\t")
                ssid = fields[-1].strip()
            else:
                fields = line.split(None, 4)
                ssid = fields[4].strip() if len(fields) >= 5 else ""
            if not ssid or ssid == "--":
                continue
            key = ssid.lower()
            if key in seen:
                continue
            seen.add(key)
            results.append(ssid)
        return results

    @staticmethod
    def _escape_ssid(ssid: str) -> str:
        return str(ssid).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "").replace("\r", "")

    def _read_conf(self) -> tuple[str, bool]:
        if self.conf_path.exists():
            try:
                return self.conf_path.read_text(encoding="utf-8"), False
            except OSError:
                return "", False
        header = (
            "# Managed by nitc-wifi\n"
            "ctrl_interface=DIR=/run/wpa_supplicant GROUP=netdev\n"
            "update_config=1\n"
        )
        return header, True

    def create_profile(self, ssid: str, profile_name: str, interface: Optional[str] = None) -> None:
        content, _created = self._read_conf()
        block = (
            "# BEGIN nitc-wifi managed profile\n"
            "network={\n"
            f'    ssid="{self._escape_ssid(ssid)}"\n'
            "    key_mgmt=NONE\n"
            "    priority=100\n"
            "}\n"
            "# END nitc-wifi managed profile"
        )
        cleaned = re.sub(
            r"(?s)\n?# BEGIN nitc-wifi managed profile.*?# END nitc-wifi managed profile\n?",
            "\n",
            content,
        ).rstrip() + "\n\n" + block + "\n"
        self.conf_path.parent.mkdir(parents=True, exist_ok=True)
        mode = 0o600
        if self.conf_path.exists():
            try:
                mode = self.conf_path.stat().st_mode & 0o777
            except OSError:
                mode = 0o600
        atomic_write(self.conf_path, cleaned, mode=mode)
        iface = interface or self.get_interface()
        if iface:
            self._run_wpa(["reconfigure"], timeout=8, interface=iface)

    def delete_profile(self, ssid: str, profile_name: str) -> bool:
        if not self.conf_path.exists():
            return False
        try:
            content = self.conf_path.read_text(encoding="utf-8")
        except OSError:
            return False
        pattern = r"(?s)\n?# BEGIN nitc-wifi managed profile.*?# END nitc-wifi managed profile\n?"
        if not re.search(pattern, content):
            return False
        new_content = re.sub(pattern, "\n", content)
        new_content = re.sub(r"\n{3,}", "\n\n", new_content).strip()
        if not new_content or new_content == "# Managed by nitc-wifi":
            try:
                self.conf_path.unlink()
            except OSError:
                pass
        else:
            try:
                mode = self.conf_path.stat().st_mode & 0o777
            except OSError:
                mode = 0o600
            atomic_write(self.conf_path, new_content + "\n", mode=mode)
        iface = self.get_interface()
        if iface:
            self._run_wpa(["reconfigure"], timeout=8, interface=iface)
        return True

    def connect(self, ssid: str, profile_name: str, interface: Optional[str] = None, timeout: int = 15) -> tuple[bool, str]:
        iface = interface or self.get_interface()
        if not iface:
            return False, "no Wi-Fi interface"
        res = self._run_wpa(["list_networks"], timeout=8, interface=iface)
        if not res.ok:
            return False, res.output or "could not list networks"
        network_id = None
        for line in split_lines(res.stdout):
            stripped = line.strip()
            if not stripped or stripped.lower().startswith("network id"):
                continue
            if "\t" in line:
                fields = line.split("\t")
            else:
                fields = stripped.split(None, 1)
            if len(fields) >= 2:
                try:
                    int(fields[0].strip())
                except ValueError:
                    continue
                if fields[1].strip() == ssid:
                    network_id = fields[0].strip()
                    break
        if network_id is None:
            return False, "network profile not found"
        res = self._run_wpa(["select_network", network_id], timeout=8, interface=iface)
        if not res.ok or "FAIL" in (res.stdout or "").upper():
            return False, res.output or "select_network failed"
        deadline = time.monotonic() + max(1, timeout)
        while time.monotonic() < deadline:
            if self.current_ssid(iface) == ssid:
                return True, ""
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.5, remaining))
        return False, "connection timed out"


def _iwd_profile_filename(ssid: str) -> str:
    # Keep the filename inside the iwd profile directory even for unusual SSIDs.
    safe = str(ssid).replace("%", "%25").replace("/", "%2F").replace("\\", "%5C").replace("\x00", "")
    return safe + ".open"


class IwdBackend:
    name = "iwctl"
    display_name = "iwd (iwctl)"

    def __init__(self, interface: Optional[str] = None, iwd_dir: Optional[Path | str] = None):
        self._interface = interface or None
        self.iwd_dir = Path(
            iwd_dir or os.environ.get("NITC_WIFI_IWD_DIR") or "/var/lib/iwd"
        )

    def available(self) -> bool:
        if not command_exists("iwctl"):
            return False
        res = _run(["iwctl", "station", "list"], timeout=6)
        if res.ok:
            return True
        res = _run(["iwctl", "adapter", "list"], timeout=6)
        return bool(res.ok)

    @staticmethod
    def _table_rows(text: str) -> list[list[str]]:
        rows: list[list[str]] = []
        for line in split_lines(text):
            stripped = line.strip()
            if not stripped:
                continue
            low = stripped.lower()
            if low in ("stations", "devices", "adapters", "networks"):
                continue
            if set(stripped) <= {"-"}:
                continue
            if "station" in low and "interface" in low and "state" in low:
                continue
            if low.startswith("name") and ("address" in low or "mode" in low or "powered" in low):
                continue
            if low.startswith("network name") or low.startswith("station") and "interface" in low:
                continue
            rows.append([part.strip() for part in re.split(r"\s{2,}", stripped) if part.strip()])
        return rows

    @staticmethod
    def _interface_column(text: str, default: Optional[int] = None) -> Optional[int]:
        for line in split_lines(text):
            stripped = line.strip()
            if not stripped:
                continue
            low = stripped.lower()
            if "interface" in low and ("station" in low or low.startswith("interface")):
                parts = [part.strip().lower() for part in re.split(r"\s{2,}", stripped) if part.strip()]
                if "interface" in parts:
                    return parts.index("interface")
        return default

    def get_interface(self) -> Optional[str]:
        if self._interface:
            return self._interface
        res = _run(["iwctl", "station", "list"], timeout=6)
        if res.ok:
            # iwctl station list columns are Station (address), Interface, State.
            column = self._interface_column(res.stdout)
            mac_re = re.compile(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}")
            for row in self._table_rows(res.stdout):
                if not row:
                    continue
                if column is not None:
                    index = column if column < len(row) else 0
                elif len(row) >= 3 and mac_re.fullmatch(row[0].strip("'>")):
                    index = 1
                else:
                    index = 0
                candidate = row[index].strip("'>")
                if candidate and candidate.lower() not in ("name", "station"):
                    self._interface = candidate
                    return candidate
        res = _run(["iwctl", "device", "list"], timeout=6)
        if res.ok:
            for row in self._table_rows(res.stdout):
                if not row:
                    continue
                if len(row) >= 5 and row[4].lower() != "station":
                    continue
                candidate = row[0].strip("'>")
                if candidate and candidate.lower() not in ("name", "device"):
                    self._interface = candidate
                    return candidate
        return None

    def current_ssid(self, interface: Optional[str] = None) -> Optional[str]:
        iface = interface or self.get_interface()
        if not iface:
            return None
        res = _run(["iwctl", "station", iface, "show"], timeout=8)
        if not res.ok:
            return None
        match = re.search(r"(?im)^\s*Connected network\s+(.+?)\s*$", res.stdout)
        if not match:
            return None
        value = match.group(1).strip()
        if not value or value in ("--", "hidden"):
            return None
        return value

    def visible_ssids(self, interface: Optional[str] = None) -> list[str]:
        iface = interface or self.get_interface()
        if not iface:
            return []
        res = _run(["iwctl", "station", iface, "get-networks"], timeout=20)
        if not res.ok:
            return []
        results: list[str] = []
        seen: set[str] = set()
        header_seen = False
        for line in split_lines(res.stdout):
            stripped = line.strip()
            if not stripped:
                continue
            low = stripped.lower()
            if low == "networks" or set(stripped) <= {"-"}:
                continue
            if "network name" in low and "security" in low:
                header_seen = True
                continue
            if not header_seen and "network name" not in low:
                continue
            cleaned_line = stripped.lstrip("> ").strip()
            parts = [part.strip() for part in re.split(r"\s{2,}", cleaned_line) if part.strip()]
            if not parts:
                continue
            ssid = parts[0]
            if not ssid or ssid.lower() in ("network name",):
                continue
            key = ssid.lower()
            if key in seen:
                continue
            seen.add(key)
            results.append(ssid)
        return results

    def create_profile(self, ssid: str, profile_name: str, interface: Optional[str] = None) -> None:
        self.iwd_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.iwd_dir, 0o700)
        except OSError:
            pass
        path = self.iwd_dir / _iwd_profile_filename(ssid)
        marker = "# Managed by nitc-wifi"
        if path.exists():
            try:
                existing = path.read_text(encoding="utf-8")
            except OSError:
                existing = ""
            if marker in existing:
                pass
            else:
                # Never overwrite an administrator's existing iwd profile.
                return
        content = (
            marker + "\n"
            "[Security]\n"
            "Open=true\n"
            "[Settings]\n"
            "AutoConnect=true\n"
        )
        atomic_write(path, content, mode=0o600)

    def delete_profile(self, ssid: str, profile_name: str) -> bool:
        path = self.iwd_dir / _iwd_profile_filename(ssid)
        if not path.exists():
            return False
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return False
        if "# Managed by nitc-wifi" not in content:
            return False
        try:
            path.unlink()
        except OSError:
            return False
        return True

    def connect(self, ssid: str, profile_name: str, interface: Optional[str] = None, timeout: int = 15) -> tuple[bool, str]:
        iface = interface or self.get_interface()
        if not iface:
            return False, "no Wi-Fi interface"
        res = _run(["iwctl", "station", iface, "connect", ssid], timeout=max(5, timeout))
        if not res.ok:
            return False, res.output or "connection failed"
        deadline = time.monotonic() + max(1, timeout)
        while time.monotonic() < deadline:
            if self.current_ssid(iface) == ssid:
                return True, ""
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.5, remaining))
        return False, "connection timed out"


def detect_backend(
    interface: Optional[str] = None,
    *,
    wpa_conf_path: Optional[Path | str] = None,
    iwd_dir: Optional[Path | str] = None,
) -> object:
    if not interface:
        interface = (os.environ.get("NITC_WIFI_IFACE") or "").strip() or None
    preferred = (os.environ.get("NITC_WIFI_BACKEND") or "").strip().lower()
    classes = [NetworkManagerBackend, WpaSupplicantBackend, IwdBackend]
    if preferred:
        mapping = {
            "nmcli": NetworkManagerBackend,
            "networkmanager": NetworkManagerBackend,
            "nm": NetworkManagerBackend,
            "wpa_cli": WpaSupplicantBackend,
            "wpa_supplicant": WpaSupplicantBackend,
            "wpa": WpaSupplicantBackend,
            "iwctl": IwdBackend,
            "iwd": IwdBackend,
        }
        chosen = mapping.get(preferred)
        if chosen is not None:
            classes = [chosen]
    for cls in classes:
        try:
            if cls is WpaSupplicantBackend:
                backend = cls(interface=interface, conf_path=wpa_conf_path)
            elif cls is IwdBackend:
                backend = cls(interface=interface, iwd_dir=iwd_dir)
            else:
                backend = cls(interface=interface)
            if backend.available():
                return backend
        except Exception:
            continue
    raise BackendError(
        "No supported Wi-Fi backend found. Install and enable NetworkManager (nmcli), "
        "wpa_supplicant (wpa_cli), or iwd (iwctl)."
    )
