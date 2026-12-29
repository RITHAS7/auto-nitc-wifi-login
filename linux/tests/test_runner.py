"""Unit tests for nitc_wifi.runner.

All external interactions (credentials, backend detection, portal probing and
login, interface address discovery) are mocked.  Temporary config/state/cred
locations are supplied via the NITC_WIFI_* environment overrides so no host
files or commands are touched.
"""

import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

LINUX_DIR = Path(__file__).resolve().parents[1]
if str(LINUX_DIR) not in sys.path:
    sys.path.insert(0, str(LINUX_DIR))

from nitc_wifi import runner, util  # noqa: E402
from nitc_wifi.backends import BackendError  # noqa: E402
from nitc_wifi.config import get_runtime_paths  # noqa: E402
from nitc_wifi.credentials import CredentialError  # noqa: E402

TARGET = "MBH2_WiFi"
PROFILE = "NitcWifi-MBH2_WiFi"
IFACE = "wlan0"
PORTAL_URL = "http://172.20.28.1:8002/index.php?zone=hostelzone"
PROBE_URL = "http://connectivitycheck.gstatic.com/generate_204"
PROBE_IP_URL = "http://1.1.1.1/"
UNSET = object()


class FakeBackend:
    name = "fake"

    def __init__(
        self,
        interface=IFACE,
        ssid=None,
        visible=None,
        connect_ok=True,
        connect_reason="",
        connect_exc=None,
    ):
        self.interface = interface
        self.ssid = ssid
        self.visible = list(visible or [])
        self.connect_ok = connect_ok
        self.connect_reason = connect_reason
        self.connect_exc = connect_exc
        self.visible_calls = []
        self.connect_calls = []

    def available(self):
        return True

    def get_interface(self):
        return self.interface

    def current_ssid(self, interface=None):
        return self.ssid

    def visible_ssids(self, interface=None):
        self.visible_calls.append(interface)
        return list(self.visible)

    def connect(self, ssid, profile_name, interface=None, timeout=15):
        self.connect_calls.append((ssid, profile_name, interface, timeout))
        if self.connect_exc is not None:
            raise self.connect_exc
        if self.connect_ok:
            self.ssid = ssid
            return True, ""
        return False, self.connect_reason


class RunnerTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="nitc-runner-test-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state_dir = self.root / "state"
        self.config_file = self.root / "config.json"
        self.cred_file = self.root / "cred"
        env_patcher = mock.patch.dict(
            os.environ,
            {
                "NITC_WIFI_CONFIG": str(self.config_file),
                "NITC_WIFI_STATE_DIR": str(self.state_dir),
                "NITC_WIFI_CRED_FILE": str(self.cred_file),
            },
        )
        env_patcher.start()
        self.addCleanup(env_patcher.stop)

    def write_config(self, **overrides):
        cfg = {
            "Version": 1,
            "Mode": "standard",
            "Ssid": TARGET,
            "ProfileName": PROFILE,
            "PortalUrl": PORTAL_URL,
            "ProbeUrl": PROBE_URL,
            "ProbeIpUrl": PROBE_IP_URL,
            "ActiveConnect": False,
            "PollMinutes": 2,
            "Username": "student",
            "StateDir": "",
        }
        cfg.update(overrides)
        self.config_file.write_text(json.dumps(cfg), encoding="utf-8")
        return cfg

    def run_once(
        self,
        mode=None,
        *,
        creds=("student", "secret"),
        cred_error=None,
        backend=None,
        backend_error=None,
        probe=UNSET,
        probe_error=None,
        find_portal=UNSET,
        invoke_login=UNSET,
        invoke_login_error=None,
        real_invoke_login=False,
        addresses=UNSET,
    ):
        out = []
        with ExitStack() as stack:
            if cred_error is not None:
                load_mock = stack.enter_context(
                    mock.patch.object(runner, "load_credentials", side_effect=cred_error)
                )
            else:
                load_mock = stack.enter_context(
                    mock.patch.object(runner, "load_credentials", return_value=creds)
                )

            if backend_error is not None:
                detect_mock = stack.enter_context(
                    mock.patch.object(runner, "detect_backend", side_effect=backend_error)
                )
            else:
                detect_mock = stack.enter_context(
                    mock.patch.object(runner, "detect_backend", return_value=backend)
                )

            if probe_error is not None:
                probe_mock = stack.enter_context(
                    mock.patch.object(runner, "get_connectivity_status", side_effect=probe_error)
                )
            elif probe is not UNSET:
                probe_mock = stack.enter_context(
                    mock.patch.object(runner, "get_connectivity_status", return_value=probe)
                )
            else:
                probe_mock = stack.enter_context(
                    mock.patch.object(
                        runner,
                        "get_connectivity_status",
                        side_effect=AssertionError("unexpected connectivity probe"),
                    )
                )

            if find_portal is not UNSET:
                find_mock = stack.enter_context(
                    mock.patch.object(runner, "find_portal", return_value=find_portal)
                )
            else:
                find_mock = stack.enter_context(
                    mock.patch.object(
                        runner,
                        "find_portal",
                        side_effect=AssertionError("unexpected find_portal"),
                    )
                )

            if real_invoke_login:
                invoke_mock = None
            elif invoke_login_error is not None:
                invoke_mock = stack.enter_context(
                    mock.patch.object(
                        runner, "invoke_portal_login", side_effect=invoke_login_error
                    )
                )
            elif invoke_login is not UNSET:
                invoke_mock = stack.enter_context(
                    mock.patch.object(runner, "invoke_portal_login", return_value=invoke_login)
                )
            else:
                invoke_mock = stack.enter_context(
                    mock.patch.object(
                        runner,
                        "invoke_portal_login",
                        side_effect=AssertionError("unexpected portal login"),
                    )
                )

            if addresses is UNSET:
                address_mock = stack.enter_context(
                    mock.patch.object(
                        runner,
                        "get_interface_addresses",
                        side_effect=AssertionError("unexpected interface addresses lookup"),
                    )
                )
            else:
                address_mock = stack.enter_context(
                    mock.patch.object(
                        runner, "get_interface_addresses", return_value=list(addresses)
                    )
                )

            code = runner.run(mode, out=out.append)

        return code, out, {
            "load_credentials": load_mock,
            "detect_backend": detect_mock,
            "probe": probe_mock,
            "find_portal": find_mock,
            "invoke_login": invoke_mock,
            "addresses": address_mock,
        }

    def log_text(self, state_dir=None):
        path = Path(state_dir or self.state_dir) / "nitc-wifi.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def state_path(self, state_dir=None):
        return Path(state_dir or self.state_dir) / "state.json"

    def read_state(self, state_dir=None):
        return util.read_state(self.state_path(state_dir))


class RunnerErrorTests(RunnerTestBase):
    def test_config_error_prints_message_exits_1_and_logs(self):
        code, out, _ = self.run_once()
        self.assertEqual(code, 1)
        self.assertEqual(out, ["NITC WiFi: configuration error."])
        log = self.log_text()
        self.assertIn("[ERROR]", log)
        self.assertIn("Configuration error:", log)
        self.assertIn("config.json not found.", log)

        self.config_file.write_text("{not valid json", encoding="utf-8")
        code, out, _ = self.run_once()
        self.assertEqual(code, 1)
        self.assertEqual(out, ["NITC WiFi: configuration error."])
        log = self.log_text()
        self.assertIn("Configuration error:", log)
        self.assertIn("config.json is not valid JSON.", log)

    def test_credential_error_prints_message_exits_1_and_logs(self):
        self.write_config()
        code, out, mocks = self.run_once(
            cred_error=CredentialError("stored credentials are incomplete. password=supersecret")
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, ["NITC WiFi: credential error."])
        self.assertEqual(mocks["load_credentials"].call_count, 1)
        self.assertEqual(mocks["detect_backend"].call_count, 0)
        log = self.log_text()
        self.assertIn("[ERROR] Credential error:", log)
        self.assertIn("password=***", log)
        self.assertNotIn("supersecret", log)
        # Matching the Windows reference, state is not read/written before
        # credentials have been validated.
        self.assertFalse(self.state_path().exists())

    def test_backend_detection_error_prints_message_exits_1_and_logs(self):
        self.write_config()
        code, out, mocks = self.run_once(
            backend_error=BackendError("No supported Wi-Fi backend found.")
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, ["NITC WiFi: no supported Wi-Fi backend found."])
        self.assertEqual(mocks["load_credentials"].call_count, 1)
        log = self.log_text()
        self.assertIn("[ERROR] No supported Wi-Fi backend found.", log)
        self.assertFalse(self.state_path().exists())

    def test_lock_blocks_second_run_without_touching_files(self):
        self.write_config()
        lock_path = self.state_dir / "lock"
        handle = runner.acquire_lock(lock_path)
        self.assertIsNotNone(handle)
        self.addCleanup(runner.release_lock, handle)
        before_bytes = lock_path.read_bytes()
        before_mtime = lock_path.stat().st_mtime_ns

        code, out, mocks = self.run_once(backend=FakeBackend(ssid=TARGET))

        self.assertEqual(code, 0)
        self.assertEqual(out, ["NITC WiFi: another run is already in progress."])
        self.assertEqual(mocks["load_credentials"].call_count, 0)
        self.assertEqual(mocks["detect_backend"].call_count, 0)
        self.assertFalse(self.state_path().exists())
        self.assertFalse((self.state_dir / "nitc-wifi.log").exists())
        self.assertEqual(sorted(p.name for p in self.state_dir.iterdir()), ["lock"])
        self.assertEqual(lock_path.read_bytes(), before_bytes)
        self.assertEqual(lock_path.stat().st_mtime_ns, before_mtime)


class RunnerFlowTests(RunnerTestBase):
    def test_no_adapter_exits_0_and_dedups_warn_log(self):
        self.write_config()
        backend = FakeBackend(interface=None)
        code, out, mocks = self.run_once(backend=backend)
        self.assertEqual(code, 0)
        self.assertEqual(out, ["NITC WiFi: no Wi-Fi adapter found."])
        self.assertEqual(mocks["probe"].call_count, 0)

        code2, out2, _ = self.run_once(backend=FakeBackend(interface=None))
        self.assertEqual(code2, 0)
        self.assertEqual(out2, ["NITC WiFi: no Wi-Fi adapter found."])

        log = self.log_text()
        self.assertEqual(log.count("No Wi-Fi adapter found."), 1)
        self.assertIn("[WARN]", log)
        state = self.read_state()
        self.assertEqual(state["LastErrorKey"], "no-adapter")
        self.assertIsNotNone(state["LastErrorLoggedAt"])

    def test_waiting_for_target_when_not_connected_and_active_connect_false(self):
        for mode in ("standard", "full"):
            with self.subTest(mode=mode):
                state_dir = self.root / f"state-{mode}"
                os.environ["NITC_WIFI_STATE_DIR"] = str(state_dir)
                self.write_config(Mode=mode, ActiveConnect=False)
                backend = FakeBackend(ssid="OtherWiFi", visible=[TARGET])

                code, out, mocks = self.run_once(mode=mode, backend=backend)
                self.assertEqual(code, 0)
                self.assertEqual(
                    out,
                    [f"NITC WiFi: waiting for {TARGET} (current: OtherWiFi)."],
                )
                self.assertEqual(backend.connect_calls, [])
                self.assertEqual(backend.visible_calls, [])
                self.assertEqual(mocks["probe"].call_count, 0)
                state = self.read_state(state_dir)
                self.assertEqual(state["LastStatus"], "NotConnected")
                self.assertEqual(state["LastSsid"], "OtherWiFi")

                log = self.log_text(state_dir)
                self.assertEqual(
                    log.count(f"Waiting for {TARGET} (current: OtherWiFi)."), 1
                )

                code2, out2, _ = self.run_once(
                    mode=mode,
                    backend=FakeBackend(ssid="OtherWiFi", visible=[TARGET]),
                )
                self.assertEqual(code2, 0)
                self.assertEqual(out2, out)
                log2 = self.log_text(state_dir)
                self.assertEqual(log2, log)

    def test_full_mode_active_connect_success_then_online(self):
        ignored_state = self.root / "ignored-custom-state"
        self.write_config(
            Mode="full", ActiveConnect=True, StateDir=str(ignored_state)
        )
        backend = FakeBackend(ssid="OtherWiFi", visible=["Neighbour", "mbh2_wifi"])
        code, out, mocks = self.run_once(
            mode="full",
            backend=backend,
            probe={"Status": "Online", "PortalUrl": None, "Reason": "HTTP 204"},
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, [f"NITC WiFi: online on {TARGET}."])
        self.assertEqual(
            backend.connect_calls, [(TARGET, PROFILE, IFACE, 15)]
        )
        self.assertEqual(mocks["load_credentials"].call_args.args[0], "full")
        self.assertEqual(mocks["probe"].call_args.args, (PROBE_URL, PROBE_IP_URL))
        self.assertEqual(mocks["invoke_login"].call_count, 0)

        state = self.read_state()
        self.assertEqual(state["LastStatus"], "Online")
        self.assertEqual(state["LastSsid"], TARGET)
        log = self.log_text()
        self.assertIn(f"Connecting to {TARGET} on {IFACE}.", log)
        self.assertIn(f"Connected to {TARGET}.", log)
        self.assertIn(f"Online on {TARGET}.", log)
        self.assertTrue((self.state_dir / "state.json").exists())
        self.assertTrue((self.state_dir / "lock").exists())
        self.assertFalse(ignored_state.exists())

    def test_full_mode_connect_failure_logs_dedup(self):
        self.write_config(Mode="full", ActiveConnect=True)
        for _ in range(2):
            backend = FakeBackend(
                ssid="OtherWiFi",
                visible=[TARGET],
                connect_ok=False,
                connect_reason="connection timed out",
            )
            code, out, _ = self.run_once(mode="full", backend=backend)
            self.assertEqual(code, 0)
            self.assertEqual(
                out,
                [f"NITC WiFi: waiting for {TARGET} (current: OtherWiFi)."],
            )
            self.assertEqual(len(backend.connect_calls), 1)

        log = self.log_text()
        self.assertEqual(
            log.count(f"Could not connect to {TARGET}: connection timed out"), 1
        )
        self.assertIn("[WARN]", log)
        state = self.read_state()
        self.assertEqual(state["LastStatus"], "NotConnected")
        self.assertEqual(state["LastSsid"], "OtherWiFi")
        self.assertEqual(state["LastErrorKey"], "connect-failed")

    def test_full_mode_target_not_visible_logs_not_in_range_dedup(self):
        self.write_config(Mode="full", ActiveConnect=True)
        for _ in range(2):
            backend = FakeBackend(ssid="OtherWiFi", visible=["Neighbour"])
            code, out, _ = self.run_once(mode="full", backend=backend)
            self.assertEqual(code, 0)
            self.assertEqual(
                out,
                [f"NITC WiFi: waiting for {TARGET} (current: OtherWiFi)."],
            )
            self.assertEqual(backend.connect_calls, [])
            self.assertEqual(backend.visible_calls, [IFACE])

        log = self.log_text()
        self.assertEqual(log.count(f"{TARGET} is not in range."), 1)
        state = self.read_state()
        self.assertEqual(state["LastStatus"], "NotConnected")
        self.assertEqual(state["LastSsid"], "OtherWiFi")
        self.assertEqual(state["LastErrorKey"], "ssid-not-visible")

    def test_online_probe_sets_state_clears_error_and_logs_once(self):
        self.write_config()
        util.save_state(
            self.state_path(),
            {
                "LastStatus": "Failed",
                "LastSsid": "OtherWiFi",
                "LearnedPortalUrl": PORTAL_URL,
                "LastErrorKey": "no-portal",
                "LastErrorLoggedAt": util.now_utc_iso(),
            },
        )
        code, out, mocks = self.run_once(
            backend=FakeBackend(ssid=TARGET),
            probe={"Status": "Online", "PortalUrl": None, "Reason": "HTTP 204"},
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, [f"NITC WiFi: online on {TARGET}."])
        self.assertEqual(mocks["load_credentials"].call_count, 1)
        args = mocks["load_credentials"].call_args.args
        self.assertEqual(args[0], "standard")
        self.assertEqual(args[1]["Ssid"], TARGET)
        self.assertEqual(str(args[2]), str(self.cred_file))
        self.assertEqual(mocks["probe"].call_args.args, (PROBE_URL, PROBE_IP_URL))
        self.assertEqual(mocks["invoke_login"].call_count, 0)

        state = self.read_state()
        self.assertEqual(state["LastStatus"], "Online")
        self.assertEqual(state["LastSsid"], TARGET)
        self.assertIsNone(state["LastErrorKey"])
        self.assertIsNone(state["LastErrorLoggedAt"])
        self.assertEqual(state["LearnedPortalUrl"], PORTAL_URL)
        self.assertIsNotNone(state["UpdatedAt"])
        log = self.log_text()
        self.assertEqual(log.count(f"Online on {TARGET}."), 1)

        # A second online run does not repeat the transition log line.
        code2, out2, _ = self.run_once(
            backend=FakeBackend(ssid=TARGET),
            probe={"Status": "Online", "PortalUrl": None, "Reason": "HTTP 204"},
        )
        self.assertEqual(code2, 0)
        self.assertEqual(out2, out)
        self.assertEqual(self.log_text().count(f"Online on {TARGET}."), 1)

    def test_captive_allowed_portal_login_success(self):
        self.write_config()
        login_page = "http://172.20.28.1:8002/login.php?zone=hostelzone"
        code, out, mocks = self.run_once(
            backend=FakeBackend(ssid=TARGET),
            probe={
                "Status": "Captive",
                "PortalUrl": PORTAL_URL,
                "Reason": "HTTP redirect",
            },
            invoke_login={
                "Success": True,
                "Message": "Signed in.",
                "PageUrl": login_page,
                "Submitted": True,
            },
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, [f"NITC WiFi: signed in to {TARGET}."])
        call = mocks["invoke_login"].call_args
        self.assertEqual(call.args, (PORTAL_URL, "student", "secret"))
        self.assertEqual(call.kwargs["allowed_hosts"], ["172.20.28.1"])
        self.assertEqual(call.kwargs["fallback_pfsense_url"], PORTAL_URL)
        self.assertEqual(call.kwargs["probe_url"], PROBE_URL)
        self.assertEqual(call.kwargs["probe_ip_url"], PROBE_IP_URL)
        self.assertEqual(mocks["addresses"].call_count, 0)
        self.assertEqual(mocks["find_portal"].call_count, 0)

        state = self.read_state()
        self.assertEqual(state["LastStatus"], "Online")
        self.assertEqual(state["LastSsid"], TARGET)
        self.assertEqual(state["LearnedPortalUrl"], login_page)
        self.assertIsNotNone(state["LastSignedInAt"])
        self.assertIsNone(state["LastErrorKey"])
        log = self.log_text()
        self.assertEqual(log.count(f"Signed in to {TARGET}."), 1)

    def test_login_failure_redacts_credentials_and_dedups_log(self):
        self.write_config()
        secret_message = (
            "Portal rejected the credentials. "
            "password=supersecret auth_pass=topsecret"
        )
        expected_message = (
            "Portal rejected the credentials. password=*** auth_pass=***"
        )
        for _ in range(2):
            code, out, _ = self.run_once(
                backend=FakeBackend(ssid=TARGET),
                probe={
                    "Status": "Captive",
                    "PortalUrl": PORTAL_URL,
                    "Reason": "HTTP redirect",
                },
                invoke_login={
                    "Success": False,
                    "Message": secret_message,
                    "PageUrl": PORTAL_URL,
                    "Submitted": True,
                },
            )
            self.assertEqual(code, 1)
            self.assertEqual(
                out, [f"NITC WiFi: login failed: {expected_message}"]
            )
            self.assertNotIn("supersecret", out[0])
            self.assertNotIn("topsecret", out[0])

        log = self.log_text()
        self.assertEqual(log.count("Login failed:"), 1)
        self.assertIn(f"Login failed: {expected_message}", log)
        self.assertNotIn("supersecret", log)
        self.assertNotIn("topsecret", log)
        state = self.read_state()
        self.assertEqual(state["LastStatus"], "LoginFailed")
        self.assertEqual(state["LastSsid"], TARGET)
        self.assertEqual(state["LastErrorKey"], "login-failed")
        self.assertIsNotNone(state["LastErrorLoggedAt"])
        self.assertIsNone(state["LearnedPortalUrl"])
        self.assertIsNone(state["LastSignedInAt"])

    def test_probe_failed_no_portal_reachable_logs_dedup(self):
        self.write_config()
        probe_result = {
            "Status": "Failed",
            "PortalUrl": None,
            "Reason": "connection timed out password=probesecret",
        }
        first_mocks = None
        for index in range(2):
            code, out, mocks = self.run_once(
                backend=FakeBackend(ssid=TARGET),
                probe=probe_result,
                addresses=["10.0.0.5"],
                find_portal=None,
            )
            if index == 0:
                first_mocks = mocks
            self.assertEqual(code, 0)
            self.assertEqual(
                out, ["NITC WiFi: offline; no login portal reachable."]
            )
            self.assertEqual(mocks["invoke_login"].call_count, 0)

        self.assertEqual(first_mocks["addresses"].call_args.args, (IFACE,))
        find_call = first_mocks["find_portal"].call_args
        candidates = find_call.args[0]
        self.assertIn(PORTAL_URL, candidates)
        self.assertIn("http://10.0.0.5:8002/", candidates)
        self.assertIn("http://10.0.0.5:8000/", candidates)
        self.assertIn("http://10.0.0.5/", candidates)
        self.assertEqual(find_call.kwargs["allowed_hosts"], ["172.20.28.1"])
        self.assertEqual(find_call.kwargs["timeout_ms"], 4000)

        log = self.log_text()
        self.assertEqual(
            log.count("No internet and no login portal reachable"), 1
        )
        self.assertIn(
            "No internet and no login portal reachable "
            "(connection timed out password=***).",
            log,
        )
        self.assertNotIn("probesecret", log)
        state = self.read_state()
        self.assertEqual(state["LastStatus"], "Failed")
        self.assertEqual(state["LastSsid"], TARGET)
        self.assertEqual(state["LastErrorKey"], "no-portal")
        self.assertIsNotNone(state["LastErrorLoggedAt"])

    def test_find_portal_fallback_used_when_probe_failed(self):
        self.write_config()
        found_url = "http://10.9.8.7:8002/portal.php"
        code, out, mocks = self.run_once(
            backend=FakeBackend(ssid=TARGET),
            probe={
                "Status": "Failed",
                "PortalUrl": None,
                "Reason": "offline",
            },
            addresses=["10.9.8.7"],
            find_portal={"Url": found_url, "Body": "<html>login</html>"},
            invoke_login={
                "Success": True,
                "Message": "Signed in.",
                "PageUrl": found_url,
                "Submitted": True,
            },
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, [f"NITC WiFi: signed in to {TARGET}."])
        candidates = mocks["find_portal"].call_args.args[0]
        self.assertIn("http://10.9.8.7:8002/", candidates)
        self.assertEqual(mocks["invoke_login"].call_args.args[0], found_url)
        state = self.read_state()
        self.assertEqual(state["LastStatus"], "Online")
        self.assertEqual(state["LastSsid"], TARGET)
        self.assertEqual(state["LearnedPortalUrl"], found_url)
        self.assertIsNotNone(state["LastSignedInAt"])
        self.assertIn(f"Signed in to {TARGET}.", self.log_text())

    def test_unvalidated_captive_url_fallback_is_refused(self):
        self.write_config()
        evil_url = "http://evil.example/login"
        with mock.patch.object(
            runner.portal_module,
            "send_request",
            side_effect=AssertionError("network request must not be sent"),
        ):
            code, out, mocks = self.run_once(
                backend=FakeBackend(ssid=TARGET),
                probe={
                    "Status": "Captive",
                    "PortalUrl": evil_url,
                    "Reason": "HTTP redirect",
                },
                addresses=["10.0.0.5"],
                find_portal=None,
                real_invoke_login=True,
            )
        # find_portal failed, so the runner hands the unvalidated probe URL to
        # the real login routine, which refuses the disallowed host before any
        # request is made.
        self.assertEqual(mocks["find_portal"].call_count, 1)
        self.assertEqual(code, 1)
        self.assertEqual(
            out,
            ["NITC WiFi: login failed: Portal host not allowed: evil.example"],
        )
        log = self.log_text()
        self.assertIn(
            "Login failed: Portal host not allowed: evil.example", log
        )
        state = self.read_state()
        self.assertEqual(state["LastStatus"], "LoginFailed")
        self.assertEqual(state["LastSsid"], TARGET)
        self.assertIsNone(state["LearnedPortalUrl"])

    def test_updated_online_state_clears_sticky_error_on_second_run(self):
        self.write_config()
        code, out, _ = self.run_once(
            backend=FakeBackend(ssid=TARGET),
            probe={
                "Status": "Failed",
                "PortalUrl": None,
                "Reason": "unreachable",
            },
            addresses=[],
            find_portal=None,
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, ["NITC WiFi: offline; no login portal reachable."])

        code2, out2, _ = self.run_once(
            backend=FakeBackend(ssid=TARGET),
            probe={"Status": "Online", "PortalUrl": None, "Reason": "HTTP 204"},
        )
        self.assertEqual(code2, 0)
        self.assertEqual(out2, [f"NITC WiFi: online on {TARGET}."])
        state = self.read_state()
        self.assertEqual(state["LastStatus"], "Online")
        self.assertEqual(state["LastSsid"], TARGET)
        self.assertIsNone(state["LastErrorKey"])
        self.assertIsNone(state["LastErrorLoggedAt"])
        self.assertIsNotNone(state["UpdatedAt"])


class RunnerStateAndPathTests(RunnerTestBase):
    def test_state_save_and_read_roundtrip(self):
        state_path = self.root / "manual" / "state.json"
        stamp = "2026-01-02T03:04:05.000000Z"
        original = {
            "LastStatus": "LoginFailed",
            "LastSsid": TARGET,
            "LearnedPortalUrl": PORTAL_URL,
            "LastErrorKey": "login-failed",
            "LastErrorLoggedAt": stamp,
            "LastSignedInAt": stamp,
        }
        util.save_state(state_path, dict(original))
        loaded = util.read_state(state_path)
        for key, value in original.items():
            self.assertEqual(loaded[key], value)
        self.assertIsNotNone(loaded["UpdatedAt"])

        raw = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["LastStatus"], "LoginFailed")
        self.assertEqual(raw["LastSsid"], TARGET)
        self.assertIsNotNone(raw["UpdatedAt"])

        missing = util.read_state(self.root / "missing" / "state.json")
        self.assertEqual(missing, util.new_state())

    def test_state_persists_across_runs(self):
        self.write_config()
        code, _, _ = self.run_once(
            backend=FakeBackend(ssid=TARGET),
            probe={
                "Status": "Failed",
                "PortalUrl": None,
                "Reason": "unreachable",
            },
            addresses=[],
            find_portal=None,
        )
        self.assertEqual(code, 0)
        state = self.read_state()
        self.assertEqual(state["LastStatus"], "Failed")
        self.assertEqual(state["LastErrorKey"], "no-portal")
        self.assertIsNotNone(state["LastErrorLoggedAt"])
        self.assertIsNotNone(state["UpdatedAt"])
        raw = json.loads(self.state_path().read_text(encoding="utf-8"))
        self.assertEqual(raw["LastStatus"], "Failed")
        self.assertEqual(raw["LastErrorKey"], "no-portal")

        code2, _, _ = self.run_once(
            backend=FakeBackend(ssid=TARGET),
            probe={"Status": "Online", "PortalUrl": None, "Reason": "HTTP 204"},
        )
        self.assertEqual(code2, 0)
        state2 = self.read_state()
        self.assertEqual(state2["LastStatus"], "Online")
        self.assertEqual(state2["LastSsid"], TARGET)
        self.assertIsNone(state2["LastErrorKey"])
        self.assertIsNone(state2["LastErrorLoggedAt"])

    def test_custom_state_dir_in_config_used_for_state_log_and_lock(self):
        custom_state = self.root / "custom-state"
        self.write_config(StateDir=str(custom_state))
        with mock.patch.dict(os.environ, {"NITC_WIFI_STATE_DIR": ""}):
            code, out, _ = self.run_once(backend=FakeBackend(interface=None))
        self.assertEqual(code, 0)
        self.assertEqual(out, ["NITC WiFi: no Wi-Fi adapter found."])
        self.assertTrue((custom_state / "lock").exists())
        self.assertTrue((custom_state / "state.json").exists())
        log_path = custom_state / "nitc-wifi.log"
        self.assertTrue(log_path.exists())
        self.assertIn("No Wi-Fi adapter found.", log_path.read_text(encoding="utf-8"))
        self.assertFalse(self.state_dir.exists())

    def test_full_mode_state_dir_defaults_to_var_and_env_override(self):
        custom_state = self.root / "ignored-config-state"
        with mock.patch.dict(os.environ, {"NITC_WIFI_STATE_DIR": ""}):
            default_paths = get_runtime_paths(
                "full", config={"StateDir": str(custom_state)}
            )
            self.assertEqual(default_paths.state_dir, Path("/var/lib/nitc-wifi"))
            self.assertEqual(
                default_paths.state_path,
                Path("/var/lib/nitc-wifi/state.json"),
            )

        full_state = self.root / "full-state"
        self.write_config(
            Mode="full", ActiveConnect=False, StateDir=str(custom_state)
        )
        with mock.patch.dict(os.environ, {"NITC_WIFI_STATE_DIR": str(full_state)}):
            code, out, _ = self.run_once(
                mode="full", backend=FakeBackend(ssid="OtherWiFi")
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            out, [f"NITC WiFi: waiting for {TARGET} (current: OtherWiFi)."]
        )
        self.assertTrue((full_state / "lock").exists())
        self.assertTrue((full_state / "state.json").exists())
        self.assertTrue((full_state / "nitc-wifi.log").exists())
        self.assertFalse(custom_state.exists())
        self.assertEqual(self.read_state(full_state)["LastStatus"], "NotConnected")


if __name__ == "__main__":
    unittest.main()
