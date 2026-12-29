"""Unit tests for nitc_wifi.backends using mocked commands and temp dirs."""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LINUX_DIR = Path(__file__).resolve().parents[1]
if str(LINUX_DIR) not in sys.path:
    sys.path.insert(0, str(LINUX_DIR))

from nitc_wifi import backends  # noqa: E402
from nitc_wifi.util import CommandResult  # noqa: E402


def ok(stdout="", stderr=""):
    return CommandResult(0, stdout, stderr)


def fail(returncode=1, stdout="", stderr=""):
    return CommandResult(returncode, stdout, stderr)


class _Recorder:
    def __init__(self, handler):
        self.calls = []
        self._handler = handler

    def __call__(self, argv, timeout=10):
        self.calls.append((list(argv), timeout))
        return self._handler(list(argv), timeout)


class NetworkManagerBackendTests(unittest.TestCase):
    def test_available(self):
        backend = backends.NetworkManagerBackend()
        with mock.patch.object(backends, "command_exists", return_value=False):
            self.assertFalse(backend.available())
        rec = _Recorder(lambda argv, timeout: ok("running\n"))
        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", side_effect=rec
        ):
            self.assertTrue(backend.available())
        self.assertEqual(rec.calls[0][0], ["nmcli", "-t", "-f", "RUNNING", "general"])

        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", return_value=ok("stopped\n")
        ):
            self.assertFalse(backend.available())
        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", return_value=fail(1)
        ):
            self.assertFalse(backend.available())

    def test_nmcli_split_and_unescape(self):
        self.assertEqual(backends._nmcli_unescape("a\\:b\\\\c"), "a:b\\c")
        self.assertEqual(
            backends._nmcli_split("My\\:SSID:02\\:00:1"),
            ["My:SSID", "02:00", "1"],
        )
        self.assertEqual(backends._nmcli_split("a\\\\:b"), ["a\\", "b"])
        self.assertEqual(backends._nmcli_split("plain:value:"), ["plain", "value", ""])

    def test_get_interface_explicit_and_auto(self):
        backend = backends.NetworkManagerBackend("wlan9")
        with mock.patch.object(backends, "_run", side_effect=AssertionError("should not run")):
            self.assertEqual(backend.get_interface(), "wlan9")

        backend = backends.NetworkManagerBackend()
        with mock.patch.object(backends, "_run", return_value=fail(1)):
            self.assertIsNone(backend.get_interface())
        backend = backends.NetworkManagerBackend()
        rec = _Recorder(
            lambda argv, timeout: ok("eth0:ethernet\nwlan\\:0:wifi\nwlan1:802-11-wireless\n")
        )
        with mock.patch.object(backends, "_run", side_effect=rec):
            self.assertEqual(backend.get_interface(), "wlan:0")
        self.assertEqual(
            rec.calls[0][0], ["nmcli", "-t", "-f", "DEVICE,TYPE", "device", "status"]
        )

    def test_current_ssid_active_parsing_and_fallback(self):
        backend = backends.NetworkManagerBackend()
        rec = _Recorder(lambda argv, timeout: ok(" :Hidden\n*:Campus\\:WiFi\n"))
        with mock.patch.object(backend, "get_interface", return_value="wlan0"), mock.patch.object(
            backends, "_run", side_effect=rec
        ):
            self.assertEqual(backend.current_ssid(), "Campus:WiFi")
        self.assertEqual(
            rec.calls[0][0],
            ["nmcli", "-t", "-f", "IN-USE,SSID", "device", "wifi", "list", "--rescan", "no"],
        )

        # First command fails; second uses ACTIVE and yes.
        def handler(argv, timeout):
            if "IN-USE,SSID" in argv:
                return fail(1)
            return ok("yes:Second Net\nno:Other\n")

        rec = _Recorder(handler)
        with mock.patch.object(backend, "get_interface", return_value="wlan0"), mock.patch.object(
            backends, "_run", side_effect=rec
        ):
            self.assertEqual(backend.current_ssid(), "Second Net")
        self.assertEqual(len(rec.calls), 2)
        self.assertEqual(
            rec.calls[1][0], ["nmcli", "-t", "-f", "ACTIVE,SSID", "device", "wifi"]
        )

        # Successful command with no active marker means disconnected.
        rec = _Recorder(lambda argv, timeout: ok(":IdleNet\n"))
        with mock.patch.object(backend, "get_interface", return_value="wlan0"), mock.patch.object(
            backends, "_run", side_effect=rec
        ):
            self.assertIsNone(backend.current_ssid())
        self.assertEqual(len(rec.calls), 1)

        with mock.patch.object(backend, "get_interface", return_value=None):
            self.assertIsNone(backend.current_ssid())

    def test_visible_ssids_escaping_dedupe_and_skip_dash(self):
        backend = backends.NetworkManagerBackend()
        rec = _Recorder(
            lambda argv, timeout: ok(
                "Campus\\:WiFi\ncampus\\:wifi\n--\n\nOther Net\n"
            )
        )
        with mock.patch.object(backends, "_run", side_effect=rec):
            self.assertEqual(backend.visible_ssids(), ["Campus:WiFi", "Other Net"])
        self.assertEqual(
            rec.calls[0][0],
            ["nmcli", "-t", "-f", "SSID", "device", "wifi", "list", "--rescan", "yes"],
        )
        with mock.patch.object(backends, "_run", return_value=fail(1)):
            self.assertEqual(backend.visible_ssids(), [])

    def test_create_profile_existing_modifies(self):
        backend = backends.NetworkManagerBackend("wlan0")

        def handler(argv, timeout):
            if argv[-2:] == ["connection", "show"]:
                return ok("Other\nMy\\:Profile\n")
            return ok()

        rec = _Recorder(handler)
        with mock.patch.object(backends, "_run", side_effect=rec):
            backend.create_profile("Campus WiFi", "My:Profile", "wlan0")
        self.assertEqual(len(rec.calls), 2)
        self.assertEqual(
            rec.calls[1][0],
            [
                "nmcli",
                "connection",
                "modify",
                "My:Profile",
                "connection.autoconnect",
                "yes",
                "connection.autoconnect-priority",
                "100",
                "802-11-wireless.ssid",
                "Campus WiFi",
            ],
        )

    def test_create_profile_new_adds_then_modifies_and_errors(self):
        backend = backends.NetworkManagerBackend("wlan0")

        def handler(argv, timeout):
            if argv[-2:] == ["connection", "show"]:
                return ok("")
            return ok()

        rec = _Recorder(handler)
        with mock.patch.object(backends, "_run", side_effect=rec):
            backend.create_profile("Campus", "CampusProfile", "wlan0")
        self.assertEqual(len(rec.calls), 3)
        self.assertEqual(
            rec.calls[1][0],
            [
                "nmcli",
                "connection",
                "add",
                "type",
                "wifi",
                "con-name",
                "CampusProfile",
                "ifname",
                "wlan0",
                "ssid",
                "Campus",
            ],
        )
        self.assertEqual(
            rec.calls[2][0],
            [
                "nmcli",
                "connection",
                "modify",
                "CampusProfile",
                "connection.autoconnect",
                "yes",
                "connection.autoconnect-priority",
                "100",
            ],
        )

        # No interface known -> wildcard.
        def wildcard_handler(argv, timeout):
            if argv[-2:] == ["connection", "show"]:
                return fail(1)
            return ok()

        rec2 = _Recorder(wildcard_handler)
        with mock.patch.object(backend, "get_interface", return_value=None), mock.patch.object(
            backends, "_run", side_effect=rec2
        ):
            backend.create_profile("Campus", "P")
        self.assertIn("*", rec2.calls[1][0])
        self.assertEqual(rec2.calls[1][0][rec2.calls[1][0].index("ifname") + 1], "*")

        # Add failure raises with command output.
        def add_fail(argv, timeout):
            if argv[-2:] == ["connection", "show"]:
                return fail(1)
            if "add" in argv:
                return fail(1, stderr="bad profile")
            return ok()

        with mock.patch.object(backends, "_run", side_effect=add_fail):
            with self.assertRaisesRegex(backends.BackendError, "bad profile"):
                backend.create_profile("Campus", "P", "wlan0")

        # Modify-after-add failure raises.
        def modify_fail(argv, timeout):
            if argv[-2:] == ["connection", "show"]:
                return fail(1)
            if argv[-2:] == [
                "connection.autoconnect-priority",
                "100",
            ]:
                return fail(1, stderr="cannot configure")
            return ok()

        with mock.patch.object(backends, "_run", side_effect=modify_fail):
            with self.assertRaisesRegex(backends.BackendError, "cannot configure"):
                backend.create_profile("Campus", "P", "wlan0")

    def test_delete_profile(self):
        backend = backends.NetworkManagerBackend()
        with mock.patch.object(backend, "_connection_names", return_value=["Other"]):
            with mock.patch.object(backends, "_run", side_effect=AssertionError("no delete")):
                self.assertFalse(backend.delete_profile("Campus", "Campus"))

        rec = _Recorder(lambda argv, timeout: ok())
        with mock.patch.object(backend, "_connection_names", return_value=["Campus"]), mock.patch.object(
            backends, "_run", side_effect=rec
        ):
            self.assertTrue(backend.delete_profile("Campus", "Campus"))
        self.assertEqual(rec.calls[0][0], ["nmcli", "connection", "delete", "Campus"])

        with mock.patch.object(backend, "_connection_names", return_value=["Campus"]), mock.patch.object(
            backends, "_run", return_value=fail(1, stderr="busy")
        ):
            with self.assertRaisesRegex(backends.BackendError, "busy"):
                backend.delete_profile("Campus", "Campus")

    def test_connect_paths(self):
        backend = backends.NetworkManagerBackend()
        with mock.patch.object(backend, "get_interface", return_value=None):
            self.assertEqual(backend.connect("Campus", "P"), (False, "no Wi-Fi interface"))

        rec = _Recorder(lambda argv, timeout: ok())
        with mock.patch.object(backend, "get_interface", return_value="wlan0"), mock.patch.object(
            backend, "current_ssid", return_value="Campus"
        ), mock.patch.object(backends, "_run", side_effect=rec):
            self.assertEqual(backend.connect("Campus", "P"), (True, ""))
        self.assertEqual(
            rec.calls[0][0], ["nmcli", "connection", "up", "P", "ifname", "wlan0"]
        )

        with mock.patch.object(backend, "get_interface", return_value="wlan0"), mock.patch.object(
            backends, "_run", return_value=fail(1, stderr="up failed")
        ):
            self.assertEqual(backend.connect("Campus", "P"), (False, "up failed"))

        with mock.patch.object(backend, "get_interface", return_value="wlan0"), mock.patch.object(
            backends, "_run", return_value=ok()
        ), mock.patch.object(backend, "current_ssid", return_value=None), mock.patch.object(
            backends.time, "monotonic", side_effect=[0.0, 2.0]
        ), mock.patch.object(backends.time, "sleep") as sleep:
            self.assertEqual(backend.connect("Campus", "P", timeout=1), (False, "connection timed out"))
            sleep.assert_not_called()


class WpaSupplicantBackendTests(unittest.TestCase):
    def test_conf_path_default_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = str(Path(tmp) / "wpa.conf")
            with mock.patch.dict(os.environ, {"NITC_WIFI_WPA_CONF": conf}):
                self.assertEqual(backends.WpaSupplicantBackend().conf_path, Path(conf))

    def test_parse_interfaces_skips_headers_and_metadata(self):
        text = (
            "Selected interface 'wlan0'\n"
            "Available interfaces:\n"
            "wlan0\n"
            "wlan1\n"
            "wlan1\n"
            "bssid=00:11\n"
            "wpa_state=COMPLETED\n"
            "OK\n"
            "FAIL\n"
        )
        self.assertEqual(
            backends.WpaSupplicantBackend._parse_interfaces(text),
            ["wlan0", "wlan1"],
        )

    def test_get_interface_and_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = backends.WpaSupplicantBackend(conf_path=Path(tmp) / "wpa.conf")
            rec = _Recorder(lambda argv, timeout: ok("Available interfaces:\nwlan0\nwlan1\n"))
            with mock.patch.object(backends, "_run", side_effect=rec):
                self.assertEqual(backend.get_interface(), "wlan0")
            self.assertEqual(rec.calls[0][0], ["wpa_cli", "interface"])

            # Explicit interface availability uses status.
            backend = backends.WpaSupplicantBackend("wlan0", conf_path=Path(tmp) / "wpa.conf")
            rec = _Recorder(
                lambda argv, timeout: ok("wpa_state=COMPLETED\nssid=Campus\n")
            )
            with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
                backends, "_run", side_effect=rec
            ):
                self.assertTrue(backend.available())
            self.assertEqual(rec.calls[0][0], ["wpa_cli", "-i", "wlan0", "status"])

            # Interface command succeeds and selects first interface.
            backend = backends.WpaSupplicantBackend(conf_path=Path(tmp) / "wpa.conf")
            rec = _Recorder(lambda argv, timeout: ok("wlan1\nwlan2\n"))
            with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
                backends, "_run", side_effect=rec
            ):
                self.assertTrue(backend.available())
            self.assertEqual(backend._interface, "wlan1")

            # Fallback to `wpa_cli status` and Selected interface line.
            backend = backends.WpaSupplicantBackend(conf_path=Path(tmp) / "wpa.conf")

            def status_handler(argv, timeout):
                if argv == ["wpa_cli", "interface"]:
                    return fail(1)
                return ok("Selected interface 'wlan2'\nwpa_state=DISCONNECTED\n")

            rec = _Recorder(status_handler)
            with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
                backends, "_run", side_effect=rec
            ):
                self.assertTrue(backend.available())
            self.assertEqual(backend._interface, "wlan2")

            with mock.patch.object(backends, "command_exists", return_value=False):
                self.assertFalse(backend.available())
            with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
                backends, "_run", return_value=fail(1)
            ):
                self.assertFalse(backend.available())

    def test_status_and_current_ssid(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = backends.WpaSupplicantBackend("wlan0", conf_path=Path(tmp) / "wpa.conf")
            rec = _Recorder(
                lambda argv, timeout: ok("wpa_state=COMPLETED\nssid=Campus WiFi\nip_address=1.2.3.4\n")
            )
            with mock.patch.object(backends, "_run", side_effect=rec):
                self.assertEqual(backend.current_ssid(), "Campus WiFi")
            self.assertEqual(rec.calls[0][0], ["wpa_cli", "-i", "wlan0", "status"])

            with mock.patch.object(
                backends, "_run", return_value=ok("wpa_state=DISCONNECTED\nssid=Campus\n")
            ):
                self.assertIsNone(backend.current_ssid())
            with mock.patch.object(
                backends, "_run", return_value=ok("wpa_state=COMPLETED\nssid=\n")
            ):
                self.assertIsNone(backend.current_ssid())
            with mock.patch.object(backends, "_run", return_value=ok("")):
                self.assertIsNone(backend._status())

    def test_visible_ssids_tabs_spaces_and_dedupe(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = backends.WpaSupplicantBackend("wlan0", conf_path=Path(tmp) / "wpa.conf")

            def handler(argv, timeout):
                if "scan" in argv:
                    return ok("OK\n")
                return ok(
                    "bssid / frequency / signal level / flags / ssid\n"
                    "00:11:22:33:44:55\t2412\t-40\t[WPA2-PSK-CCMP][ESS]\tCampus WiFi\n"
                    "00:11:22:33:44:66\t2412\t-50\t[ESS]\tcampus wifi\n"
                    "00:11:22:33:44:77\t2437\t-60\t[ESS]\tOther Net\n"
                    "00:11:22:33:44:88\t2437\t-70\t[ESS]\t--\n"
                )

            rec = _Recorder(handler)
            with mock.patch.object(backends, "_run", side_effect=rec):
                self.assertEqual(backend.visible_ssids(), ["Campus WiFi", "Other Net"])
            self.assertIn("scan", rec.calls[0][0])
            self.assertIn("scan_results", rec.calls[1][0])
            with mock.patch.object(backends, "_run", return_value=fail(1)):
                self.assertEqual(backend.visible_ssids(), [])

    def test_escape_ssid(self):
        self.assertEqual(
            backends.WpaSupplicantBackend._escape_ssid('a"b\\c\nd\r'),
            'a\\"b\\\\cd',
        )

    def test_create_profile_preserves_admin_and_replaces_managed_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "wpa_supplicant.conf"
            admin = (
                "# Admin configuration\n"
                "ctrl_interface=DIR=/run/wpa_supplicant GROUP=netdev\n"
                "update_config=1\n"
                "\n"
                "network={\n"
                '    ssid="AdminNet"\n'
                '    psk="admin-secret"\n'
                "}\n"
            )
            conf.write_text(admin, encoding="utf-8")
            conf.chmod(0o640)
            backend = backends.WpaSupplicantBackend("wlan0", conf_path=conf)
            rec = _Recorder(lambda argv, timeout: ok("OK\n"))
            with mock.patch.object(backends, "_run", side_effect=rec):
                backend.create_profile('Campus "Quoted"', "CampusProfile", "wlan0")
            content = conf.read_text(encoding="utf-8")
            self.assertTrue(content.startswith(admin.rstrip()))
            self.assertIn("ssid=\"Campus \\\"Quoted\\\"\"", content)
            self.assertEqual(content.count("# BEGIN nitc-wifi managed profile"), 1)
            self.assertEqual(content.count("# END nitc-wifi managed profile"), 1)
            self.assertIn("key_mgmt=NONE", content)
            self.assertIn("priority=100", content)
            self.assertEqual(stat.S_IMODE(conf.stat().st_mode), 0o640)
            self.assertEqual(
                rec.calls[0][0], ["wpa_cli", "-i", "wlan0", "reconfigure"]
            )

            # Re-creating replaces the managed block, leaving admin content intact.
            backend.create_profile("Campus2", "CampusProfile", "wlan0")
            content2 = conf.read_text(encoding="utf-8")
            self.assertIn("# Admin configuration", content2)
            self.assertIn('ssid="AdminNet"', content2)
            self.assertIn('psk="admin-secret"', content2)
            self.assertNotIn('Campus \\"Quoted\\"', content2)
            self.assertEqual(content2.count("# BEGIN nitc-wifi managed profile"), 1)
            self.assertIn('ssid="Campus2"', content2)

    def test_create_profile_new_file_header_and_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "nested" / "wpa_supplicant.conf"
            backend = backends.WpaSupplicantBackend("wlan0", conf_path=conf)
            with mock.patch.object(backends, "_run", return_value=ok()):
                backend.create_profile("Campus", "Campus", "wlan0")
            self.assertTrue(conf.exists())
            content = conf.read_text(encoding="utf-8")
            self.assertIn("# Managed by nitc-wifi", content)
            self.assertIn("ctrl_interface=DIR=/run/wpa_supplicant GROUP=netdev", content)
            self.assertIn("update_config=1", content)
            self.assertIn("# BEGIN nitc-wifi managed profile", content)
            self.assertEqual(stat.S_IMODE(conf.stat().st_mode), 0o600)

    def test_delete_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "wpa_supplicant.conf"
            backend = backends.WpaSupplicantBackend(conf_path=conf)
            self.assertFalse(backend.delete_profile("Campus", "Campus"))

            admin_only = '# Admin\nnetwork={\n    ssid="Admin"\n}\n'
            conf.write_text(admin_only, encoding="utf-8")
            with mock.patch.object(backend, "get_interface", return_value=None):
                self.assertFalse(backend.delete_profile("Campus", "Campus"))
            self.assertEqual(conf.read_text(encoding="utf-8"), admin_only)

            managed = (
                "# BEGIN nitc-wifi managed profile\n"
                "network={\n"
                '    ssid="Campus"\n'
                "    key_mgmt=NONE\n"
                "    priority=100\n"
                "}\n"
                "# END nitc-wifi managed profile\n"
            )
            combined = (
                "# Admin configuration\n"
                "ctrl_interface=DIR=/run/wpa_supplicant GROUP=netdev\n"
                "update_config=1\n"
                "\n"
                'network={\n    ssid="AdminNet"\n    psk="admin-secret"\n}\n\n'
                + managed
            )
            conf.write_text(combined, encoding="utf-8")
            conf.chmod(0o640)
            backend = backends.WpaSupplicantBackend("wlan0", conf_path=conf)
            rec = _Recorder(lambda argv, timeout: ok("OK\n"))
            with mock.patch.object(backends, "_run", side_effect=rec):
                self.assertTrue(backend.delete_profile("Campus", "Campus"))
            new_content = conf.read_text(encoding="utf-8")
            self.assertIn("# Admin configuration", new_content)
            self.assertIn('ssid="AdminNet"', new_content)
            self.assertIn('psk="admin-secret"', new_content)
            self.assertNotIn("# BEGIN nitc-wifi managed profile", new_content)
            self.assertNotIn("# END nitc-wifi managed profile", new_content)
            self.assertNotIn('ssid="Campus"', new_content)
            self.assertNotIn("\n\n\n", new_content)
            self.assertEqual(stat.S_IMODE(conf.stat().st_mode), 0o640)
            self.assertEqual(rec.calls[0][0], ["wpa_cli", "-i", "wlan0", "reconfigure"])

            # Only the managed block -> file is removed.
            conf.write_text(managed, encoding="utf-8")
            backend = backends.WpaSupplicantBackend(conf_path=conf)
            with mock.patch.object(backend, "get_interface", return_value=None):
                self.assertTrue(backend.delete_profile("Campus", "Campus"))
            self.assertFalse(conf.exists())

            # Managed header comment plus managed block -> file is removed.
            conf.write_text("# Managed by nitc-wifi\n" + managed, encoding="utf-8")
            backend = backends.WpaSupplicantBackend(conf_path=conf)
            with mock.patch.object(backend, "get_interface", return_value=None):
                self.assertTrue(backend.delete_profile("Campus", "Campus"))
            self.assertFalse(conf.exists())

    def test_connect_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "wpa.conf"
            backend = backends.WpaSupplicantBackend(conf_path=conf)
            with mock.patch.object(backend, "get_interface", return_value=None):
                self.assertEqual(backend.connect("Campus", "P"), (False, "no Wi-Fi interface"))

            backend = backends.WpaSupplicantBackend("wlan0", conf_path=conf)

            def handler(argv, timeout):
                if "list_networks" in argv:
                    return ok(
                        "Selected interface 'wlan0'\n"
                        "network id / ssid / bssid / flags\n"
                        "0\tCampus WiFi\tany\t[CURRENT]\n"
                        "1\tOther\tany\n"
                    )
                return ok("OK\n")

            rec = _Recorder(handler)
            with mock.patch.object(backend, "current_ssid", return_value="Campus WiFi"), mock.patch.object(
                backends, "_run", side_effect=rec
            ):
                self.assertEqual(backend.connect("Campus WiFi", "P"), (True, ""))
            self.assertEqual(
                rec.calls[1][0], ["wpa_cli", "-i", "wlan0", "select_network", "0"]
            )

            missing = _Recorder(
                lambda argv, timeout: ok("network id / ssid / bssid / flags\n0\tOther\tany\n")
            )
            with mock.patch.object(backends, "_run", side_effect=missing):
                self.assertEqual(backend.connect("Campus", "P"), (False, "network profile not found"))

            with mock.patch.object(
                backends, "_run", return_value=fail(1, stderr="list failed")
            ):
                self.assertEqual(backend.connect("Campus", "P"), (False, "list failed"))

            def select_fail(argv, timeout):
                if "list_networks" in argv:
                    return ok("network id / ssid / bssid / flags\n0\tCampus\tany\n")
                return ok("FAIL\n")

            with mock.patch.object(backends, "_run", side_effect=select_fail):
                ok_conn, reason = backend.connect("Campus", "P")
                self.assertFalse(ok_conn)
                self.assertIn("FAIL", reason)

            def timeout_handler(argv, timeout):
                if "list_networks" in argv:
                    return ok("network id / ssid / bssid / flags\n0\tCampus\tany\n")
                return ok("OK\n")

            with mock.patch.object(backends, "_run", side_effect=timeout_handler), mock.patch.object(
                backend, "current_ssid", return_value=None
            ), mock.patch.object(
                backends.time, "monotonic", side_effect=[0.0, 2.0]
            ), mock.patch.object(backends.time, "sleep") as sleep:
                self.assertEqual(backend.connect("Campus", "P", timeout=1), (False, "connection timed out"))
                sleep.assert_not_called()


class IwdBackendTests(unittest.TestCase):
    def test_table_rows_multiple_spaces_and_headers(self):
        text = (
            "  Station            Interface        State\n"
            "  aa:bb:cc:dd:ee:ff  wlan0            connected\n"
            "------------------------------------------------\n"
            "Network name        Security         Signal\n"
            "My Campus WiFi      open             ****\n"
        )
        rows = backends.IwdBackend._table_rows(text)
        self.assertEqual(
            rows,
            [
                ["aa:bb:cc:dd:ee:ff", "wlan0", "connected"],
                ["My Campus WiFi", "open", "****"],
            ],
        )

    def test_profile_filename_escaping(self):
        name = backends._iwd_profile_filename("Cam/pus\\50% \x00Net")
        self.assertEqual(name, "Cam%2Fpus%5C50%25 Net.open")
        self.assertNotIn("/", name)
        self.assertNotIn("\\", name)
        self.assertEqual(backends._iwd_profile_filename(""), ".open")

    def test_available(self):
        backend = backends.IwdBackend()
        with mock.patch.object(backends, "command_exists", return_value=False):
            self.assertFalse(backend.available())
        rec = _Recorder(lambda argv, timeout: ok(""))
        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", side_effect=rec
        ):
            self.assertTrue(backend.available())
        self.assertEqual(rec.calls[0][0], ["iwctl", "station", "list"])

        def adapter_handler(argv, timeout):
            if argv == ["iwctl", "station", "list"]:
                return fail(1)
            return ok("")

        rec = _Recorder(adapter_handler)
        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", side_effect=rec
        ):
            self.assertTrue(backend.available())
        self.assertEqual(rec.calls[1][0], ["iwctl", "adapter", "list"])

        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", return_value=fail(1)
        ):
            self.assertFalse(backend.available())

    def test_get_interface_station_device_and_explicit(self):
        backend = backends.IwdBackend("wlan9")
        with mock.patch.object(backends, "_run", side_effect=AssertionError("should not run")):
            self.assertEqual(backend.get_interface(), "wlan9")

        backend = backends.IwdBackend()
        rec = _Recorder(
            lambda argv, timeout: ok(
                "  Station            Interface        State\n"
                "  aa:bb:cc           wlan0            connected\n"
            )
        )
        with mock.patch.object(backends, "_run", side_effect=rec):
            self.assertEqual(backend.get_interface(), "wlan0")
        self.assertEqual(rec.calls[0][0], ["iwctl", "station", "list"])

        # Even without a header, a MAC in column 0 means column 1 is the interface.
        backend = backends.IwdBackend()
        rec = _Recorder(
            lambda argv, timeout: ok(
                "  aa:bb:cc:dd:ee:ff  wlan2            connected\n"
            )
        )
        with mock.patch.object(backends, "_run", side_effect=rec):
            self.assertEqual(backend.get_interface(), "wlan2")

        def device_handler(argv, timeout):
            if argv == ["iwctl", "station", "list"]:
                return fail(1)
            return ok(
                "  Name            Address            Powered    Adapter    Mode\n"
                "  wlan1           aa:bb              on         phy0       station\n"
            )

        backend = backends.IwdBackend()
        rec = _Recorder(device_handler)
        with mock.patch.object(backends, "_run", side_effect=rec):
            self.assertEqual(backend.get_interface(), "wlan1")
        self.assertEqual(rec.calls[1][0], ["iwctl", "device", "list"])

        backend = backends.IwdBackend()
        with mock.patch.object(backends, "_run", return_value=fail(1)):
            self.assertIsNone(backend.get_interface())

    def test_current_ssid(self):
        backend = backends.IwdBackend("wlan0")
        with mock.patch.object(
            backends,
            "_run",
            return_value=ok("  Connected network                Campus WiFi\n  State connected\n"),
        ) as run:
            self.assertEqual(backend.current_ssid(), "Campus WiFi")
        self.assertEqual(run.call_args[0][0], ["iwctl", "station", "wlan0", "show"])

        for value in ("--", "hidden", ""):
            with mock.patch.object(
                backends,
                "_run",
                return_value=ok(f"  Connected network                {value}\n"),
            ):
                self.assertIsNone(backend.current_ssid())
        with mock.patch.object(backends, "_run", return_value=fail(1)):
            self.assertIsNone(backend.current_ssid())

        backend = backends.IwdBackend()
        with mock.patch.object(backend, "get_interface", return_value=None):
            self.assertIsNone(backend.current_ssid())

    def test_visible_ssids_multiple_spaces_and_dedupe(self):
        backend = backends.IwdBackend("wlan0")
        text = (
            "                              Networks\n"
            "----------------------------------------------------------------\n"
            "Network name                      Security         Signal\n"
            "----------------------------------------------------------------\n"
            "> Campus WiFi                     open             ****\n"
            "  campus wifi                     open             ***\n"
            "Other Net                         psk              **\n"
        )
        with mock.patch.object(backends, "_run", return_value=ok(text)) as run:
            self.assertEqual(backend.visible_ssids(), ["Campus WiFi", "Other Net"])
        self.assertEqual(
            run.call_args[0][0], ["iwctl", "station", "wlan0", "get-networks"]
        )
        with mock.patch.object(backends, "_run", return_value=fail(1)):
            self.assertEqual(backend.visible_ssids(), [])
        backend = backends.IwdBackend()
        with mock.patch.object(backend, "get_interface", return_value=None):
            self.assertEqual(backend.visible_ssids(), [])

    def test_create_profile_managed_and_marker_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            iwd_dir = Path(tmp) / "iwd"
            backend = backends.IwdBackend("wlan0", iwd_dir=iwd_dir)
            ssid = "Campus/Wi\\50%"
            path = iwd_dir / backends._iwd_profile_filename(ssid)
            backend.create_profile(ssid, ssid, "wlan0")
            self.assertTrue(path.exists())
            self.assertEqual(stat.S_IMODE(iwd_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            content = path.read_text(encoding="utf-8")
            self.assertIn("# Managed by nitc-wifi", content)
            self.assertIn("[Security]", content)
            self.assertIn("Open=true", content)
            self.assertIn("[Settings]", content)
            self.assertIn("AutoConnect=true", content)

            # Managed profile is rewritten when it already carries the marker.
            path.write_text("# Managed by nitc-wifi\nold junk\n", encoding="utf-8")
            backend.create_profile(ssid, ssid, "wlan0")
            rewritten = path.read_text(encoding="utf-8")
            self.assertNotIn("old junk", rewritten)
            self.assertIn("AutoConnect=true", rewritten)

            # Existing admin profile without marker is never overwritten.
            other = iwd_dir / backends._iwd_profile_filename("AdminNet")
            admin_content = "[Security]\nOpen=true\n# admin owned\n"
            other.write_text(admin_content, encoding="utf-8")
            other.chmod(0o644)
            backend.create_profile("AdminNet", "AdminNet", "wlan0")
            self.assertEqual(other.read_text(encoding="utf-8"), admin_content)
            self.assertEqual(stat.S_IMODE(other.stat().st_mode), 0o644)

    def test_delete_profile_marker_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            iwd_dir = Path(tmp) / "iwd"
            backend = backends.IwdBackend(iwd_dir=iwd_dir)
            self.assertFalse(backend.delete_profile("Missing", "Missing"))

            iwd_dir.mkdir()
            admin = iwd_dir / backends._iwd_profile_filename("AdminNet")
            admin.write_text("[Security]\nOpen=true\n# no marker here\n", encoding="utf-8")
            self.assertFalse(backend.delete_profile("AdminNet", "AdminNet"))
            self.assertTrue(admin.exists())

            managed = iwd_dir / backends._iwd_profile_filename("Campus")
            managed.write_text("# Managed by nitc-wifi\n[Security]\nOpen=true\n", encoding="utf-8")
            self.assertTrue(backend.delete_profile("Campus", "Campus"))
            self.assertFalse(managed.exists())

    def test_connect_paths(self):
        backend = backends.IwdBackend()
        with mock.patch.object(backend, "get_interface", return_value=None):
            self.assertEqual(backend.connect("Campus", "P"), (False, "no Wi-Fi interface"))

        backend = backends.IwdBackend("wlan0")
        rec = _Recorder(lambda argv, timeout: ok(""))
        with mock.patch.object(backend, "current_ssid", return_value="Campus WiFi"), mock.patch.object(
            backends, "_run", side_effect=rec
        ):
            self.assertEqual(backend.connect("Campus WiFi", "P"), (True, ""))
        self.assertEqual(
            rec.calls[0][0], ["iwctl", "station", "wlan0", "connect", "Campus WiFi"]
        )

        with mock.patch.object(backends, "_run", return_value=fail(1, stderr="connect failed")):
            self.assertEqual(backend.connect("Campus", "P"), (False, "connect failed"))

        with mock.patch.object(backends, "_run", return_value=ok()), mock.patch.object(
            backend, "current_ssid", return_value=None
        ), mock.patch.object(
            backends.time, "monotonic", side_effect=[0.0, 2.0]
        ), mock.patch.object(backends.time, "sleep") as sleep:
            self.assertEqual(backend.connect("Campus", "P", timeout=1), (False, "connection timed out"))
            sleep.assert_not_called()


class DetectBackendTests(unittest.TestCase):
    def setUp(self):
        self._env_patch = mock.patch.dict(
            os.environ,
            {"NITC_WIFI_BACKEND": "", "NITC_WIFI_IFACE": "", "NITC_WIFI_WPA_CONF": "", "NITC_WIFI_IWD_DIR": ""},
            clear=False,
        )
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)

    def _run_with_flags(self, nmcli=True, wpa=True, iwd=True):
        def handler(argv, timeout):
            if argv[:1] == ["nmcli"]:
                return ok("running\n") if nmcli else ok("stopped\n")
            if argv[:1] == ["wpa_cli"]:
                if argv == ["wpa_cli", "interface"]:
                    return ok("wlan0\n") if wpa else fail(1)
                if argv == ["wpa_cli", "status"]:
                    return ok("wpa_state=COMPLETED\n") if wpa else fail(1)
                return fail(1)
            if argv[:1] == ["iwctl"]:
                if argv == ["iwctl", "station", "list"]:
                    return (
                        ok("  Station  Interface  State\n  aa:bb  wlan0  connected\n")
                        if iwd
                        else fail(1)
                    )
                if argv == ["iwctl", "adapter", "list"]:
                    return ok("  Adapter  Name\n  phy0  wlan0\n") if iwd else fail(1)
                return fail(1)
            return fail(1)

        return handler

    def test_detection_order(self):
        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", side_effect=self._run_with_flags(True, True, True)
        ):
            self.assertIsInstance(backends.detect_backend(), backends.NetworkManagerBackend)
        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", side_effect=self._run_with_flags(False, True, True)
        ):
            self.assertIsInstance(backends.detect_backend(), backends.WpaSupplicantBackend)
        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", side_effect=self._run_with_flags(False, False, True)
        ):
            self.assertIsInstance(backends.detect_backend(), backends.IwdBackend)
        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", side_effect=self._run_with_flags(False, False, False)
        ):
            with self.assertRaises(backends.BackendError) as ctx:
                backends.detect_backend()
            self.assertIn("nmcli", str(ctx.exception))
            self.assertIn("wpa_cli", str(ctx.exception))
            self.assertIn("iwctl", str(ctx.exception))

    def test_preferred_backend_aliases_and_unknown(self):
        aliases = {
            "nmcli": backends.NetworkManagerBackend,
            "networkmanager": backends.NetworkManagerBackend,
            "nm": backends.NetworkManagerBackend,
            "wpa_cli": backends.WpaSupplicantBackend,
            "wpa_supplicant": backends.WpaSupplicantBackend,
            "wpa": backends.WpaSupplicantBackend,
            "iwctl": backends.IwdBackend,
            "iwd": backends.IwdBackend,
        }
        for alias, expected in aliases.items():
            with self.subTest(alias=alias):
                with mock.patch.dict(os.environ, {"NITC_WIFI_BACKEND": f"  {alias.upper()}  "}), mock.patch.object(
                    backends, "command_exists", return_value=True
                ), mock.patch.object(
                    backends, "_run", side_effect=self._run_with_flags(True, True, True)
                ):
                    self.assertIsInstance(backends.detect_backend(), expected)

        # Unknown override falls back to automatic order.
        with mock.patch.dict(os.environ, {"NITC_WIFI_BACKEND": "bogus"}), mock.patch.object(
            backends, "command_exists", return_value=True
        ), mock.patch.object(
            backends, "_run", side_effect=self._run_with_flags(True, True, True)
        ):
            self.assertIsInstance(backends.detect_backend(), backends.NetworkManagerBackend)

    def test_interface_and_paths_overrides(self):
        with mock.patch.object(backends, "command_exists", return_value=True), mock.patch.object(
            backends, "_run", side_effect=self._run_with_flags(True, True, True)
        ), mock.patch.object(backends.NetworkManagerBackend, "available", return_value=True):
            backend = backends.detect_backend("wlan9")
        self.assertEqual(backend._interface, "wlan9")

        with mock.patch.dict(os.environ, {"NITC_WIFI_BACKEND": "wpa_cli", "NITC_WIFI_IFACE": "wlan7"}), mock.patch.object(
            backends, "command_exists", return_value=True
        ), mock.patch.object(
            backends, "_run", side_effect=self._run_with_flags(False, True, False)
        ):
            backend = backends.detect_backend(wpa_conf_path="/tmp/test-wpa.conf", iwd_dir="/tmp/test-iwd")
        self.assertIsInstance(backend, backends.WpaSupplicantBackend)
        self.assertEqual(backend._interface, "wlan7")
        self.assertEqual(backend.conf_path, Path("/tmp/test-wpa.conf"))

        # Explicit interface argument wins over the environment override.
        with mock.patch.dict(os.environ, {"NITC_WIFI_BACKEND": "iwd", "NITC_WIFI_IFACE": "wlan7"}), mock.patch.object(
            backends, "command_exists", return_value=True
        ), mock.patch.object(
            backends, "_run", side_effect=self._run_with_flags(False, False, True)
        ):
            backend = backends.detect_backend("wlan5", wpa_conf_path="/tmp/test-wpa.conf", iwd_dir="/tmp/test-iwd")
        self.assertIsInstance(backend, backends.IwdBackend)
        self.assertEqual(backend._interface, "wlan5")
        self.assertEqual(backend.iwd_dir, Path("/tmp/test-iwd"))

    def test_available_exceptions_are_skipped(self):
        with mock.patch.object(
            backends.NetworkManagerBackend, "available", side_effect=RuntimeError("broken")
        ), mock.patch.object(
            backends.WpaSupplicantBackend, "available", return_value=True
        ), mock.patch.object(
            backends.IwdBackend, "available", return_value=False
        ):
            self.assertIsInstance(backends.detect_backend(), backends.WpaSupplicantBackend)


class InterfaceAddressTests(unittest.TestCase):
    def test_no_interface_returns_empty_without_running_commands(self):
        with mock.patch.object(backends, "_run", side_effect=AssertionError("should not run")):
            self.assertEqual(backends.get_interface_addresses(None), [])
            self.assertEqual(backends.get_interface_addresses(""), [])

    def test_gateway_and_resolvectl_dns(self):
        def handler(argv, timeout):
            if argv[:1] == ["ip"]:
                return ok("default via 192.168.1.1 dev wlan0 proto dhcp metric 600\n")
            if argv[:1] == ["resolvectl"]:
                return ok("Link 3 (wlan0): 8.8.8.8 1.1.1.1\n")
            return fail(1)

        rec = _Recorder(handler)
        with mock.patch.object(backends, "_run", side_effect=rec):
            self.assertEqual(
                backends.get_interface_addresses("wlan0"),
                ["192.168.1.1", "8.8.8.8", "1.1.1.1"],
            )
        self.assertEqual(
            rec.calls[0][0], ["ip", "-4", "route", "show", "default", "dev", "wlan0"]
        )
        self.assertEqual(rec.calls[1][0], ["resolvectl", "dns", "wlan0"])

    def test_dedupe_and_invalid_zero_address(self):
        def handler(argv, timeout):
            if argv[:1] == ["ip"]:
                return ok("default via 0.0.0.0 dev zzunittest0\n")
            return ok("Link 3 (zzunittest0): 0.0.0.0 9.9.9.9 9.9.9.9\n")

        with mock.patch.object(backends, "_run", side_effect=handler):
            self.assertEqual(backends.get_interface_addresses("zzunittest0"), ["9.9.9.9"])

    def test_resolv_conf_fallback_when_resolvectl_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            resolv = Path(tmp) / "resolv.conf"
            resolv.write_text(
                "# comment\n"
                "nameserver 10.0.0.53\n"
                "nameserver 0.0.0.0\n"
                "nameserver 2001:db8::1\n"
                "nameserver 10.0.0.54\n",
                encoding="utf-8",
            )

            def handler(argv, timeout):
                if argv[:1] == ["ip"]:
                    return ok("default via 172.16.0.1 dev zzunittest0\n")
                return fail(1)

            with mock.patch.object(backends, "_run", side_effect=handler), mock.patch.dict(
                os.environ, {"NITC_WIFI_RESOLV_CONF": str(resolv)}
            ):
                self.assertEqual(
                    backends.get_interface_addresses("zzunittest0"),
                    ["172.16.0.1", "10.0.0.53", "10.0.0.54"],
                )

    def test_route_failure_still_collects_dns(self):
        with tempfile.TemporaryDirectory() as tmp:
            resolv = Path(tmp) / "resolv.conf"
            resolv.write_text("nameserver 10.1.1.1\n", encoding="utf-8")

            def handler(argv, timeout):
                return fail(1)

            with mock.patch.object(backends, "_run", side_effect=handler), mock.patch.dict(
                os.environ, {"NITC_WIFI_RESOLV_CONF": str(resolv)}
            ):
                self.assertEqual(
                    backends.get_interface_addresses("zzunittest0"), ["10.1.1.1"]
                )


if __name__ == "__main__":
    unittest.main()
