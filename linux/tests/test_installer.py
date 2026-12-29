"""Installer/uninstaller tests against a temporary root and fake commands.

These tests never invoke systemctl, secret-tool or systemd-creds and never
touch /etc, /var, /usr/local or the real user systemd directories.
"""

from __future__ import annotations

import getpass
import json
import os
import pwd
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nitc_wifi import credentials, installer
from nitc_wifi.config import (
    DEFAULT_PORTAL_URL,
    DEFAULT_PROFILE_NAME,
    DEFAULT_SSID,
)
from nitc_wifi.installer import (
    InstallError,
    InstallOptions,
    InstallPaths,
    UninstallOptions,
    enable_units,
    perform_install,
    perform_uninstall,
    remove_hooks,
    render_units,
    write_units,
)
from nitc_wifi.util import CommandResult


class FakeBackend:
    def __init__(self, name="nmcli"):
        self.name = name
        self.created = []
        self.deleted = []
        self.available_calls = 0
        self.create_error = None
        self.delete_error = None
        self.delete_result = True
        self.available_result = True

    def available(self):
        self.available_calls += 1
        return self.available_result

    def create_profile(self, ssid, profile_name, interface=None):
        if self.create_error is not None:
            raise self.create_error
        self.created.append((ssid, profile_name, interface))

    def delete_profile(self, ssid, profile_name):
        self.deleted.append((ssid, profile_name))
        if self.delete_error is not None:
            raise self.delete_error
        return self.delete_result


class RecordingRunner:
    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler

    def __call__(self, argv, **kwargs):
        recorded_argv = [str(item) for item in argv]
        recorded_kwargs = dict(kwargs)
        self.calls.append((recorded_argv, recorded_kwargs))
        if self.handler is not None:
            return self.handler(recorded_argv, recorded_kwargs)
        return CommandResult(0, "", "")

    @property
    def argvs(self):
        return [argv for argv, _kwargs in self.calls]

    def find(self, argv):
        return [kwargs for call_argv, kwargs in self.calls if call_argv == argv]


def credential_handler(argv, kwargs):
    if argv[0] == "secret-tool":
        if len(argv) > 1 and argv[1] == "lookup":
            return CommandResult(0, "stored-secret\n", "")
        return CommandResult(0, "", "")
    if argv[0] == "systemd-creds":
        if len(argv) > 1 and argv[1] == "encrypt":
            return CommandResult(0, "ENCRYPTED-CIPHERTEXT\n", "")
        if len(argv) > 1 and argv[1] == "decrypt":
            return CommandResult(
                0,
                json.dumps({"Username": "alice", "Password": "stored-secret"}),
                "",
            )
        return CommandResult(0, "", "")
    return CommandResult(0, "", "")


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        self.root.mkdir()
        self.paths = InstallPaths(root=self.root)
        self.user = getpass.getuser()
        # Make sure the selected user is a real local account.
        pwd.getpwnam(self.user)

        patcher = mock.patch.object(installer, "command_exists", return_value=True)
        self.command_exists = patcher.start()
        self.addCleanup(patcher.stop)

        patcher = mock.patch.object(credentials, "command_exists", return_value=True)
        self.credential_command_exists = patcher.start()
        self.addCleanup(patcher.stop)

        patcher = mock.patch.object(installer, "_bus_available", return_value=False)
        self.bus_available = patcher.start()
        self.addCleanup(patcher.stop)

    def make_paths(self, name):
        root = Path(self.tmp.name) / name
        root.mkdir(parents=True, exist_ok=True)
        return InstallPaths(root=root)

    def standard_options(self, **overrides):
        values = {
            "mode": "standard",
            "user": self.user,
            "username": "alice",
            "password_stdin": True,
            "non_interactive": True,
        }
        values.update(overrides)
        return InstallOptions(**values)

    def full_options(self, **overrides):
        values = {
            "mode": "full",
            "username": "alice",
            "password_stdin": True,
            "non_interactive": True,
        }
        values.update(overrides)
        return InstallOptions(**values)

    def run_install(
        self,
        opts,
        *,
        paths=None,
        backend=None,
        command_runner=None,
        credential_runner=None,
        stdin_text="pw\n",
        input_func=None,
        password_func=None,
        out=None,
        err=None,
    ):
        paths = paths or self.paths
        if backend is None:
            backend = FakeBackend("nmcli")
        if command_runner is None:
            command_runner = RecordingRunner()
        if credential_runner is None:
            credential_runner = RecordingRunner(credential_handler)
        out = [] if out is None else out
        err = [] if err is None else err

        def unexpected_input(prompt):
            raise AssertionError(f"unexpected input prompt: {prompt}")

        def unexpected_password(prompt):
            raise AssertionError(f"unexpected password prompt: {prompt}")

        code = perform_install(
            opts,
            paths,
            backend=backend,
            command_runner=command_runner,
            credential_runner=credential_runner,
            input_func=input_func or unexpected_input,
            password_func=password_func or unexpected_password,
            stdin_reader=lambda: stdin_text,
            out=out.append,
            err=err.append,
        )
        return code, out, err, backend, command_runner, credential_runner

    def read_config(self, paths=None):
        paths = paths or self.paths
        return json.loads(paths.config_path.read_text(encoding="utf-8"))

    def assert_password_absent_from_root(self, password, paths=None):
        paths = paths or self.paths
        for path in paths.root.rglob("*"):
            if path.is_file() and not path.is_symlink():
                content = path.read_text(encoding="utf-8", errors="ignore")
                self.assertNotIn(password, content, f"password leaked to {path}")

    # ------------------------------------------------------------------
    # Template rendering and units
    # ------------------------------------------------------------------
    def test_render_units_standard_and_full_contents(self):
        service, timer = render_units(self.paths, "standard", 7)
        self.assertIn("Description=NITC WiFi Auto Login (Standard mode)", service)
        self.assertIn(f"ConditionPathExists={self.paths.config_path}", service)
        self.assertIn(f"ExecStart={self.paths.bin_path} run --mode standard", service)
        self.assertNotIn("@CONFIG_PATH@", service)
        self.assertNotIn("@BIN_PATH@", service)
        self.assertIn("every 7 minute(s)", timer)
        self.assertIn("OnStartupSec=15s", timer)
        self.assertIn("OnUnitActiveSec=7min", timer)
        self.assertIn("WantedBy=timers.target", timer)
        self.assertNotIn("@POLL_MINUTES@", timer)
        self.assertNotIn("@TIMER_TRIGGER@", timer)

        service, timer = render_units(self.paths, "full", 3)
        self.assertIn("Description=NITC WiFi Auto Login (Full mode)", service)
        self.assertIn(f"ConditionPathExists={self.paths.config_path}", service)
        self.assertIn(f"ExecStart={self.paths.bin_path} run --mode full", service)
        self.assertIn("every 3 minute(s)", timer)
        self.assertIn("OnBootSec=30s", timer)
        self.assertIn("OnUnitActiveSec=3min", timer)
        self.assertNotIn("@POLL_MINUTES@", timer)
        self.assertNotIn("@TIMER_TRIGGER@", timer)

    def test_write_units_standard_uses_user_dir_and_full_uses_system_dir(self):
        standard_paths = self.make_paths("units-standard")
        written = write_units(standard_paths, "standard", 5)
        expected = [
            standard_paths.systemd_user_dir / "nitc-wifi.service",
            standard_paths.systemd_user_dir / "nitc-wifi.timer",
        ]
        self.assertEqual(written, expected)
        for path in expected:
            self.assertTrue(path.exists())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
        self.assertFalse((standard_paths.systemd_system_dir / "nitc-wifi.service").exists())
        self.assertIn("OnStartupSec=15s", expected[1].read_text(encoding="utf-8"))

        full_paths = self.make_paths("units-full")
        written = write_units(full_paths, "full", 5)
        expected = [
            full_paths.systemd_system_dir / "nitc-wifi.service",
            full_paths.systemd_system_dir / "nitc-wifi.timer",
        ]
        self.assertEqual(written, expected)
        for path in expected:
            self.assertTrue(path.exists())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
        self.assertFalse((full_paths.systemd_user_dir / "nitc-wifi.service").exists())
        self.assertIn("OnBootSec=30s", expected[1].read_text(encoding="utf-8"))

    # ------------------------------------------------------------------
    # Standard installation
    # ------------------------------------------------------------------
    def test_standard_install_offline_writes_config_app_units_and_credentials(self):
        self.bus_available.return_value = False
        opts = self.standard_options(
            ssid="CampusNet",
            profile_name="CampusProfile",
            portal_url=DEFAULT_PORTAL_URL,
            poll_minutes=7,
            iface="wlan0",
        )
        code, out, err, backend, command_runner, credential_runner = self.run_install(
            opts, stdin_text="s3cretPW\r\n"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(err, [])
        self.assertEqual(backend.created, [("CampusNet", "CampusProfile", "wlan0")])

        cfg = self.read_config()
        self.assertEqual(cfg["Version"], 1)
        self.assertEqual(cfg["Mode"], "standard")
        self.assertEqual(cfg["Ssid"], "CampusNet")
        self.assertEqual(cfg["ProfileName"], "CampusProfile")
        self.assertEqual(cfg["PortalUrl"], DEFAULT_PORTAL_URL)
        self.assertEqual(cfg["PollMinutes"], 7)
        self.assertEqual(cfg["Username"], "alice")
        self.assertEqual(cfg["TargetUser"], self.user)
        self.assertEqual(cfg["Backend"], "nmcli")
        self.assertFalse(cfg["ActiveConnect"])
        self.assertEqual(cfg["Interface"], "wlan0")
        self.assertEqual(cfg["StateDir"], str(self.paths.user_state_dir(self.user)))
        self.assertTrue(cfg["InstalledAt"])

        self.assertEqual(stat.S_IMODE(self.paths.config_path.stat().st_mode), 0o644)
        self.assert_password_absent_from_root("s3cretPW")

        # App package, templates and launcher.
        self.assertTrue((self.paths.install_dir / "nitc_wifi" / "__init__.py").is_file())
        self.assertTrue((self.paths.install_dir / "systemd" / "nitc-wifi.timer.in").is_file())
        self.assertTrue((self.paths.install_dir / "hooks" / "90-nitc-wifi-nm").is_file())
        launcher = self.paths.bin_path
        self.assertTrue(launcher.is_file())
        self.assertEqual(stat.S_IMODE(launcher.stat().st_mode), 0o755)
        launcher_text = launcher.read_text(encoding="utf-8")
        self.assertIn(installer.LAUNCHER_MARKER, launcher_text)
        self.assertIn(str(self.paths.install_dir), launcher_text)

        # User units only; no system units, no full-mode hooks.
        self.assertTrue((self.paths.systemd_user_dir / "nitc-wifi.service").is_file())
        self.assertTrue((self.paths.systemd_user_dir / "nitc-wifi.timer").is_file())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.service").exists())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.timer").exists())
        for target, _template in installer._hook_paths(self.paths).values():
            self.assertFalse(target.exists(), f"hook should not be installed: {target}")

        # Offline enablement creates the timers.target.wants symlink.
        link = self.paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer"
        self.assertTrue(link.is_symlink())
        self.assertEqual(
            Path(os.readlink(link)),
            self.paths.systemd_user_dir / "nitc-wifi.timer",
        )
        self.assertEqual(command_runner.calls, [])
        self.assertIn(
            "Note: the user systemd manager is not reachable right now",
            "\n".join(out),
        )

        # Credentials stored with secret-tool as the target user, password on stdin.
        store_argv = [
            "secret-tool",
            "store",
            "--label=NITC WiFi",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        store_calls = credential_runner.find(store_argv)
        self.assertEqual(len(store_calls), 1)
        self.assertEqual(store_calls[0]["input_text"], "s3cretPW")
        self.assertEqual(store_calls[0]["as_user"], self.user)
        self.assertNotIn("s3cretPW", " ".join(store_argv))
        self.assertIn("NITC WiFi Auto Login is installed", "\n".join(out))
        self.assertIn(f"Target user       : {self.user}", "\n".join(out))

    def test_standard_install_uses_user_systemd_when_bus_is_available(self):
        self.bus_available.return_value = True
        command_runner = RecordingRunner()
        code, _out, err, _backend, _runner, credential_runner = self.run_install(
            self.standard_options(), command_runner=command_runner
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            command_runner.argvs,
            [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "nitc-wifi.timer"],
                ["systemctl", "--user", "restart", "nitc-wifi.timer"],
            ],
        )
        for _argv, kwargs in command_runner.calls:
            self.assertEqual(kwargs["as_user"], self.user)
        link = self.paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer"
        self.assertFalse(link.exists() or link.is_symlink())
        self.assertEqual(len(credential_runner.calls), 1)

    def test_standard_install_skip_start_only_enables(self):
        self.bus_available.return_value = True
        command_runner = RecordingRunner()
        opts = self.standard_options(skip_start=True)
        code, _out, err, _backend, _runner, _credentials = self.run_install(
            opts, command_runner=command_runner
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            command_runner.argvs,
            [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "nitc-wifi.timer"],
            ],
        )

    def test_standard_install_rejects_root_or_unknown_user(self):
        opts = self.standard_options(user="root")
        code, _out, err, backend, _command_runner, credential_runner = self.run_install(opts)
        self.assertEqual(code, 1)
        self.assertIn("Standard mode needs a non-root Linux user", "\n".join(err))
        self.assertEqual(backend.created, [])
        self.assertEqual(credential_runner.calls, [])
        self.assertFalse(self.paths.config_path.exists())

        opts = self.standard_options(user="definitely-no-such-user-nitc")
        code, _out, err, backend, _command_runner, credential_runner = self.run_install(opts)
        self.assertEqual(code, 1)
        self.assertIn("Unknown Linux user", "\n".join(err))
        self.assertEqual(backend.created, [])
        self.assertEqual(credential_runner.calls, [])
        self.assertFalse(self.paths.config_path.exists())

    # ------------------------------------------------------------------
    # Full installation
    # ------------------------------------------------------------------
    def test_full_install_writes_system_units_hooks_and_systemd_creds(self):
        full_paths = self.make_paths("full-root")
        backend = FakeBackend("nmcli")
        command_runner = RecordingRunner()
        credential_runner = RecordingRunner(credential_handler)
        opts = self.full_options(poll_minutes=11, iface="wlan0")
        code, out, err, backend, command_runner, credential_runner = self.run_install(
            opts,
            paths=full_paths,
            backend=backend,
            command_runner=command_runner,
            credential_runner=credential_runner,
            stdin_text="fullsecret\n",
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(err, [])
        self.assertEqual(backend.created, [(DEFAULT_SSID, DEFAULT_PROFILE_NAME, "wlan0")])

        cfg = self.read_config(full_paths)
        self.assertEqual(cfg["Mode"], "full")
        self.assertTrue(cfg["ActiveConnect"])
        self.assertEqual(cfg["StateDir"], "")
        self.assertEqual(cfg["TargetUser"], "")
        self.assertEqual(cfg["Backend"], "nmcli")
        self.assertEqual(cfg["Username"], "alice")
        self.assertEqual(cfg["PollMinutes"], 11)
        self.assertEqual(stat.S_IMODE(full_paths.config_path.stat().st_mode), 0o644)
        self.assert_password_absent_from_root("fullsecret", full_paths)

        # System units, not user units.
        service_path = full_paths.systemd_system_dir / "nitc-wifi.service"
        timer_path = full_paths.systemd_system_dir / "nitc-wifi.timer"
        self.assertTrue(service_path.is_file())
        self.assertTrue(timer_path.is_file())
        self.assertEqual(stat.S_IMODE(service_path.stat().st_mode), 0o644)
        self.assertIn("run --mode full", service_path.read_text(encoding="utf-8"))
        self.assertIn("OnBootSec=30s", timer_path.read_text(encoding="utf-8"))
        self.assertIn("OnUnitActiveSec=11min", timer_path.read_text(encoding="utf-8"))
        self.assertFalse((full_paths.systemd_user_dir / "nitc-wifi.service").exists())
        self.assertFalse((full_paths.systemd_user_dir / "nitc-wifi.timer").exists())

        # NetworkManager hook only for nmcli.
        nm_hook = full_paths.nm_dispatch_dir / "90-nitc-wifi"
        self.assertTrue(nm_hook.is_file())
        self.assertEqual(stat.S_IMODE(nm_hook.stat().st_mode), 0o755)
        self.assertIn(installer.HOOK_MARKER, nm_hook.read_text(encoding="utf-8"))
        self.assertFalse((full_paths.ifup_dir / "nitc-wifi").exists())
        self.assertFalse((full_paths.networkd_dir / "90-nitc-wifi").exists())

        # Encrypted credential file under the temporary root.
        self.assertEqual(
            full_paths.full_cred_path,
            full_paths.root / "etc/credstore.encrypted/nitc-wifi.cred",
        )
        self.assertTrue(full_paths.full_cred_path.is_file())
        self.assertEqual(stat.S_IMODE(full_paths.full_cred_path.stat().st_mode), 0o600)
        self.assertEqual(
            stat.S_IMODE(full_paths.full_cred_path.parent.stat().st_mode), 0o700
        )
        self.assertEqual(
            full_paths.full_cred_path.read_text(encoding="utf-8"),
            "ENCRYPTED-CIPHERTEXT\n",
        )
        encrypt_argv = [
            "systemd-creds",
            "encrypt",
            "--name=nitc-wifi-creds",
            "--with-key=auto",
            "-",
            "-",
        ]
        encrypt_calls = credential_runner.find(encrypt_argv)
        self.assertEqual(len(encrypt_calls), 1)
        payload = json.loads(encrypt_calls[0]["input_text"])
        self.assertEqual(payload, {"Username": "alice", "Password": "fullsecret"})
        self.assertNotIn("fullsecret", " ".join(encrypt_argv))
        self.assertIn("Credentials file  :", "\n".join(out))
        self.assertIn(str(full_paths.full_cred_path), "\n".join(out))

        # Systemd system calls for the full-mode timer.
        self.assertEqual(
            command_runner.argvs,
            [
                ["systemctl", "daemon-reload"],
                ["systemctl", "enable", "nitc-wifi.timer"],
                ["systemctl", "restart", "nitc-wifi.timer"],
            ],
        )
        for _argv, kwargs in command_runner.calls:
            self.assertIsNone(kwargs.get("as_user"))

    def test_full_install_hooks_for_wpa_cli_and_iwctl(self):
        # wpa_cli with networkd-dispatcher parent present installs ifup + networkd.
        wpa_paths = self.make_paths("full-wpa")
        wpa_paths.networkd_parent.mkdir(parents=True)
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.full_options(),
            paths=wpa_paths,
            backend=FakeBackend("wpa_cli"),
        )
        self.assertEqual(code, 0, err)
        self.assertTrue((wpa_paths.ifup_dir / "nitc-wifi").is_file())
        self.assertTrue((wpa_paths.networkd_dir / "90-nitc-wifi").is_file())
        self.assertFalse((wpa_paths.nm_dispatch_dir / "90-nitc-wifi").exists())

        # wpa_cli without networkd-dispatcher only installs the if-up hook.
        wpa_only_paths = self.make_paths("full-wpa-only")
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.full_options(),
            paths=wpa_only_paths,
            backend=FakeBackend("wpa_cli"),
        )
        self.assertEqual(code, 0, err)
        self.assertTrue((wpa_only_paths.ifup_dir / "nitc-wifi").is_file())
        self.assertFalse((wpa_only_paths.networkd_dir / "90-nitc-wifi").exists())
        self.assertFalse((wpa_only_paths.nm_dispatch_dir / "90-nitc-wifi").exists())

        # iwctl installs the networkd hook and the if-up hook when if-up.d exists.
        iwd_paths = self.make_paths("full-iwd")
        iwd_paths.ifup_dir.mkdir(parents=True)
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.full_options(),
            paths=iwd_paths,
            backend=FakeBackend("iwctl"),
        )
        self.assertEqual(code, 0, err)
        self.assertTrue((iwd_paths.networkd_dir / "90-nitc-wifi").is_file())
        self.assertTrue((iwd_paths.ifup_dir / "nitc-wifi").is_file())
        self.assertFalse((iwd_paths.nm_dispatch_dir / "90-nitc-wifi").exists())

        # iwctl without if-up.d still installs the networkd hook.
        iwd_only_paths = self.make_paths("full-iwd-only")
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.full_options(),
            paths=iwd_only_paths,
            backend=FakeBackend("iwctl"),
        )
        self.assertEqual(code, 0, err)
        self.assertTrue((iwd_only_paths.networkd_dir / "90-nitc-wifi").is_file())
        self.assertFalse((iwd_only_paths.ifup_dir / "nitc-wifi").exists())

    # ------------------------------------------------------------------
    # Validation and error paths
    # ------------------------------------------------------------------
    def test_invalid_mode_is_rejected_and_mode_is_normalized(self):
        opts = self.standard_options(mode="invalid")
        code, _out, err, backend, _command_runner, credential_runner = self.run_install(opts)
        self.assertEqual(code, 1)
        self.assertEqual(err[0], "ERROR: mode must be 'standard' or 'full'.")
        self.assertEqual(backend.created, [])
        self.assertEqual(credential_runner.calls, [])
        self.assertFalse(self.paths.config_path.exists())

        # Whitespace/case normalization accepts a valid mode.
        normalized_paths = self.make_paths("normalized-mode")
        opts = self.full_options(mode="  FULL  ")
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            opts, paths=normalized_paths
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(opts.mode, "full")
        self.assertEqual(self.read_config(normalized_paths)["Mode"], "full")

    def test_invalid_portal_url_is_rejected(self):
        bad_urls = [
            "",
            "not-a-url",
            "ftp://172.20.28.1:8002/",
            "http://example.com/login",
            "https://8.8.8.8/portal",
        ]
        for bad_url in bad_urls:
            with self.subTest(url=bad_url):
                paths = self.make_paths("bad-url-" + str(abs(hash(bad_url))))
                opts = self.standard_options(portal_url=bad_url)
                code, _out, err, backend, _command_runner, credential_runner = self.run_install(
                    opts, paths=paths
                )
                self.assertEqual(code, 1)
                self.assertIn("Portal URL is missing/invalid", "\n".join(err))
                self.assertEqual(backend.created, [])
                self.assertEqual(credential_runner.calls, [])
                self.assertFalse(paths.config_path.exists())

    def test_no_backend_error_and_missing_systemctl(self):
        opts = self.standard_options()
        backend_runner = RecordingRunner()
        credential_runner = RecordingRunner(credential_handler)
        out = []
        err = []
        with mock.patch.object(
            installer,
            "detect_backend",
            side_effect=installer.BackendError(""),
        ):
            code = perform_install(
                opts,
                self.paths,
                backend=None,
                command_runner=backend_runner,
                credential_runner=credential_runner,
                out=out.append,
                err=err.append,
            )
        self.assertEqual(code, 1)
        self.assertIn(installer.NO_BACKEND_MESSAGE, "\n".join(err))
        self.assertFalse(self.paths.config_path.exists())

        # detect_backend returning None also yields the no-backend error.
        out = []
        err = []
        with mock.patch.object(installer, "detect_backend", return_value=None):
            code = perform_install(
                self.standard_options(),
                self.paths,
                backend=None,
                command_runner=RecordingRunner(),
                credential_runner=RecordingRunner(credential_handler),
                out=out.append,
                err=err.append,
            )
        self.assertEqual(code, 1)
        self.assertIn(installer.NO_BACKEND_MESSAGE, "\n".join(err))

        # Missing systemctl stops before profile creation.
        backend = FakeBackend("nmcli")
        with mock.patch.object(installer, "command_exists", return_value=False):
            code, _out, err, backend, _command_runner, credential_runner = self.run_install(
                self.standard_options(), backend=backend
            )
        self.assertEqual(code, 1)
        self.assertIn("systemctl was not found", "\n".join(err))
        self.assertEqual(backend.created, [])
        self.assertEqual(credential_runner.calls, [])

    def test_poll_minutes_bounds_and_integer_validation(self):
        for value in (0, -5, 1441, "abc", "1.5"):
            with self.subTest(value=value):
                paths = self.make_paths("bad-poll-" + str(value))
                opts = self.standard_options(poll_minutes=value)
                code, _out, err, backend, _command_runner, credential_runner = self.run_install(
                    opts, paths=paths
                )
                self.assertEqual(code, 1)
                self.assertIn("Poll minutes must be", "\n".join(err))
                self.assertEqual(backend.created, [])
                self.assertEqual(credential_runner.calls, [])
                self.assertFalse(paths.config_path.exists())

        for value in (1, 1440):
            with self.subTest(valid_value=value):
                paths = self.make_paths("valid-poll-" + str(value))
                opts = self.standard_options(poll_minutes=value)
                code, _out, err, _backend, _command_runner, _credentials = self.run_install(
                    opts, paths=paths
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(self.read_config(paths)["PollMinutes"], value)

    def test_non_interactive_requires_username_and_password(self):
        cases = [
            (
                {"username": None, "password_stdin": False},
                "NITC username is required",
            ),
            (
                {"username": "   ", "password_stdin": True},
                "NITC username is required",
            ),
            (
                {"username": None, "password_stdin": True},
                "NITC username is required",
            ),
            (
                {"username": "alice", "password_stdin": False},
                "NITC WiFi password is required",
            ),
        ]
        for index, (overrides, expected) in enumerate(cases):
            with self.subTest(overrides=overrides):
                paths = self.make_paths(f"noninteractive-{index}")
                opts = self.standard_options(**overrides)
                code, _out, err, backend, _command_runner, credential_runner = self.run_install(
                    opts, paths=paths, stdin_text="pw\n"
                )
                self.assertEqual(code, 1)
                self.assertIn(expected, "\n".join(err))
                self.assertEqual(backend.created, [])
                self.assertEqual(credential_runner.calls, [])
                self.assertFalse(paths.config_path.exists())

    def test_interactive_password_prompt_rejects_empty_password(self):
        opts = self.standard_options(
            password_stdin=False,
            non_interactive=False,
            username="alice",
        )
        prompts = []

        def empty_password(prompt):
            prompts.append(prompt)
            return ""

        code, _out, err, backend, _command_runner, credential_runner = self.run_install(
            opts, password_func=empty_password
        )
        self.assertEqual(code, 1)
        self.assertIn("NITC WiFi password is required.", "\n".join(err))
        self.assertEqual(len(prompts), 1)
        self.assertEqual(backend.created, [])
        self.assertEqual(credential_runner.calls, [])

    def test_stdin_password_trims_one_line_ending_and_rejects_empty(self):
        self.assertEqual(installer._read_stdin_password(lambda: "secret\n"), "secret")
        self.assertEqual(installer._read_stdin_password(lambda: "secret\r\n"), "secret")
        self.assertEqual(installer._read_stdin_password(lambda: "secret\r"), "secret")
        self.assertEqual(installer._read_stdin_password(lambda: " secret \n"), " secret ")
        self.assertEqual(
            installer._read_stdin_password(lambda: "two\nlines\n"),
            "two\nlines",
        )
        for raw in ("", "\n", "\r\n"):
            with self.subTest(raw=raw):
                with self.assertRaises(InstallError) as ctx:
                    installer._read_stdin_password(lambda raw=raw: raw)
                self.assertIn("password from stdin is empty", str(ctx.exception))

        # Confirm the stored secret has no trailing newline.
        credential_runner = RecordingRunner(credential_handler)
        code, _out, err, _backend, _command_runner, credential_runner = self.run_install(
            self.standard_options(), credential_runner=credential_runner, stdin_text="secret\n"
        )
        self.assertEqual(code, 0, err)
        store_argv = [
            "secret-tool",
            "store",
            "--label=NITC WiFi",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        self.assertEqual(credential_runner.find(store_argv)[0]["input_text"], "secret")

    def test_keep_credentials_reuses_saved_credentials_without_prompt_or_store(self):
        # First install creates config + secret.
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), stdin_text="original\n"
        )
        self.assertEqual(code, 0, err)

        # Reinstall using --keep-credentials: lookup only, no prompt and no store.
        credential_runner = RecordingRunner(credential_handler)
        opts = InstallOptions(
            mode="standard",
            user=self.user,
            keep_credentials=True,
            non_interactive=True,
        )
        backend = FakeBackend("nmcli")
        code, _out, err, backend, _command_runner, credential_runner = self.run_install(
            opts, backend=backend, credential_runner=credential_runner
        )
        self.assertEqual(code, 0, err)
        lookup_argv = [
            "secret-tool",
            "lookup",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        lookup_calls = credential_runner.find(lookup_argv)
        self.assertEqual(len(lookup_calls), 1)
        self.assertEqual(lookup_calls[0]["as_user"], self.user)
        self.assertEqual(
            credential_runner.find(
                [
                    "secret-tool",
                    "store",
                    "--label=NITC WiFi",
                    "service",
                    "nitc-wifi",
                    "username",
                    "alice",
                ]
            ),
            [],
        )
        self.assertEqual(
            backend.created, [(DEFAULT_SSID, DEFAULT_PROFILE_NAME, None)]
        )
        self.assertEqual(self.read_config()["Username"], "alice")

    def test_keep_credentials_without_existing_credentials_fails(self):
        opts = InstallOptions(
            mode="standard",
            user=self.user,
            keep_credentials=True,
            non_interactive=True,
        )
        code, _out, err, backend, _command_runner, credential_runner = self.run_install(opts)
        self.assertEqual(code, 1)
        self.assertIn(
            "No existing saved credentials are available to keep.",
            "\n".join(err),
        )
        self.assertEqual(backend.created, [])
        self.assertEqual(credential_runner.calls, [])
        self.assertFalse(self.paths.config_path.exists())

    def test_profile_create_failure_stops_before_credentials_and_files(self):
        backend = FakeBackend("nmcli")
        backend.create_error = RuntimeError("nmcli failed password=supersecret")
        credential_runner = RecordingRunner(credential_handler)
        code, _out, err, _backend, _command_runner, credential_runner = self.run_install(
            self.standard_options(),
            backend=backend,
            credential_runner=credential_runner,
        )
        self.assertEqual(code, 1)
        message = "\n".join(err)
        self.assertIn("Could not create the Wi-Fi profile", message)
        self.assertIn("password=***", message)
        self.assertNotIn("supersecret", message)
        self.assertEqual(credential_runner.calls, [])
        self.assertFalse(self.paths.config_path.exists())
        self.assertFalse(self.paths.install_dir.exists())
        self.assertFalse(self.paths.bin_path.exists())
        self.assertFalse(self.paths.systemd_user_dir.exists())
        for target, _template in installer._hook_paths(self.paths).values():
            self.assertFalse(target.exists())

    # ------------------------------------------------------------------
    # Mode switching
    # ------------------------------------------------------------------
    def test_standard_to_full_switch_cleans_standard_artifacts(self):
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), stdin_text="initial\n"
        )
        self.assertEqual(code, 0, err)
        state_dir = self.paths.user_state_dir(self.user)
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "state.json").write_text("{}", encoding="utf-8")
        self.assertTrue((self.paths.systemd_user_dir / "nitc-wifi.timer").exists())
        self.assertTrue(
            (self.paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer").is_symlink()
        )

        def switch_credential_handler(argv, kwargs):
            if argv[:2] == ["secret-tool", "lookup"]:
                return CommandResult(0, "stored-secret\n", "")
            if argv[:2] == ["secret-tool", "clear"]:
                return CommandResult(0, "", "")
            if argv[:2] == ["systemd-creds", "encrypt"]:
                return CommandResult(0, "NEW-CIPHERTEXT\n", "")
            return CommandResult(0, "", "")

        credential_runner = RecordingRunner(switch_credential_handler)
        command_runner = RecordingRunner()
        opts = InstallOptions(
            mode="full",
            keep_credentials=True,
            non_interactive=True,
            skip_start=True,
        )
        code, _out, err, backend, command_runner, credential_runner = self.run_install(
            opts,
            backend=FakeBackend("nmcli"),
            command_runner=command_runner,
            credential_runner=credential_runner,
        )
        self.assertEqual(code, 0, err)
        cfg = self.read_config()
        self.assertEqual(cfg["Mode"], "full")
        self.assertTrue(cfg["ActiveConnect"])
        self.assertEqual(cfg["TargetUser"], "")
        self.assertEqual(cfg["StateDir"], "")

        # Old standard artifacts are gone.
        self.assertFalse((self.paths.systemd_user_dir / "nitc-wifi.service").exists())
        self.assertFalse((self.paths.systemd_user_dir / "nitc-wifi.timer").exists())
        self.assertFalse(
            (self.paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer").exists()
        )
        self.assertFalse(state_dir.exists())

        # New full artifacts exist.
        self.assertTrue((self.paths.systemd_system_dir / "nitc-wifi.service").is_file())
        self.assertTrue((self.paths.systemd_system_dir / "nitc-wifi.timer").is_file())
        self.assertTrue((self.paths.nm_dispatch_dir / "90-nitc-wifi").is_file())
        self.assertTrue(self.paths.full_cred_path.is_file())
        self.assertEqual(
            self.paths.full_cred_path.read_text(encoding="utf-8"),
            "NEW-CIPHERTEXT\n",
        )

        # Existing saved secret was looked up, re-encrypted for full mode, and
        # cleared from the standard keyring.
        encrypt_calls = credential_runner.find(
            [
                "systemd-creds",
                "encrypt",
                "--name=nitc-wifi-creds",
                "--with-key=auto",
                "-",
                "-",
            ]
        )
        self.assertEqual(len(encrypt_calls), 1)
        self.assertEqual(
            json.loads(encrypt_calls[0]["input_text"]),
            {"Username": "alice", "Password": "stored-secret"},
        )
        clear_argv = [
            "secret-tool",
            "clear",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        clear_calls = credential_runner.find(clear_argv)
        self.assertEqual(len(clear_calls), 1)
        self.assertEqual(clear_calls[0]["as_user"], self.user)
        # Full enablement (skip_start=True) only reloads and enables.
        self.assertEqual(
            command_runner.argvs,
            [
                ["systemctl", "daemon-reload"],
                ["systemctl", "enable", "nitc-wifi.timer"],
            ],
        )

    def test_full_to_standard_switch_cleans_full_artifacts(self):
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.full_options(), stdin_text="fullpass\n"
        )
        self.assertEqual(code, 0, err)
        self.assertTrue(self.paths.full_cred_path.is_file())
        full_state = self.paths.full_state_dir
        full_state.mkdir(parents=True, exist_ok=True)
        (full_state / "state.json").write_text("{}", encoding="utf-8")
        self.assertTrue((self.paths.nm_dispatch_dir / "90-nitc-wifi").is_file())

        def switch_credential_handler(argv, kwargs):
            if argv[:2] == ["systemd-creds", "decrypt"]:
                return CommandResult(
                    0,
                    json.dumps({"Username": "alice", "Password": "decrypted-pass"}),
                    "",
                )
            if argv[:2] == ["secret-tool", "store"]:
                return CommandResult(0, "", "")
            if argv[:2] == ["secret-tool", "clear"]:
                return CommandResult(0, "", "")
            return CommandResult(0, "", "")

        credential_runner = RecordingRunner(switch_credential_handler)
        command_runner = RecordingRunner()
        opts = InstallOptions(
            mode="standard",
            user=self.user,
            keep_credentials=True,
            non_interactive=True,
        )
        code, _out, err, backend, command_runner, credential_runner = self.run_install(
            opts,
            backend=FakeBackend("nmcli"),
            command_runner=command_runner,
            credential_runner=credential_runner,
        )
        self.assertEqual(code, 0, err)
        cfg = self.read_config()
        self.assertEqual(cfg["Mode"], "standard")
        self.assertFalse(cfg["ActiveConnect"])
        self.assertEqual(cfg["TargetUser"], self.user)
        self.assertEqual(cfg["StateDir"], str(self.paths.user_state_dir(self.user)))

        # Full artifacts are gone.
        self.assertFalse(self.paths.full_cred_path.exists())
        self.assertFalse(full_state.exists())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.service").exists())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.timer").exists())
        self.assertFalse((self.paths.nm_dispatch_dir / "90-nitc-wifi").exists())

        # Standard artifacts exist.
        self.assertTrue((self.paths.systemd_user_dir / "nitc-wifi.service").is_file())
        self.assertTrue((self.paths.systemd_user_dir / "nitc-wifi.timer").is_file())
        self.assertTrue(
            (self.paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer").is_symlink()
        )

        decrypt_calls = credential_runner.find(
            [
                "systemd-creds",
                "decrypt",
                "--name=nitc-wifi-creds",
                str(self.paths.full_cred_path),
                "-",
            ]
        )
        self.assertEqual(len(decrypt_calls), 1)
        store_argv = [
            "secret-tool",
            "store",
            "--label=NITC WiFi",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        store_calls = credential_runner.find(store_argv)
        self.assertEqual(len(store_calls), 1)
        self.assertEqual(store_calls[0]["input_text"], "decrypted-pass")
        self.assertEqual(store_calls[0]["as_user"], self.user)
        # Full cleanup disabled/stopped units and reloaded, then full enable
        # was not called for the new standard mode (bus unavailable -> symlink).
        self.assertEqual(
            command_runner.argvs,
            [
                ["systemctl", "disable", "--now", "nitc-wifi.timer"],
                ["systemctl", "stop", "nitc-wifi.service"],
                ["systemctl", "daemon-reload"],
            ],
        )

    # ------------------------------------------------------------------
    # Uninstall
    # ------------------------------------------------------------------
    def test_remove_hooks_only_removes_managed_files(self):
        hook_paths = installer._hook_paths(self.paths)
        managed = hook_paths["nm"][0]
        unmanaged = hook_paths["ifup"][0]
        unrelated = self.paths.nm_dispatch_dir / "50-other"
        for path in (managed, unmanaged, unrelated):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\n", encoding="utf-8")
        managed.write_text(
            "#!/bin/sh\n# " + installer.HOOK_MARKER + "\n", encoding="utf-8"
        )

        removed = remove_hooks(self.paths)
        self.assertEqual(removed, [managed])
        self.assertFalse(managed.exists())
        self.assertTrue(unmanaged.exists())
        self.assertTrue(unrelated.exists())

    def test_uninstall_full_removes_managed_artifacts_and_preserves_unmanaged_hook(self):
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.full_options(), stdin_text="fullpass\n"
        )
        self.assertEqual(code, 0, err)
        state_dir = self.paths.full_state_dir
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "state.json").write_text("{}", encoding="utf-8")
        unmanaged = self.paths.nm_dispatch_dir / "50-custom"
        unmanaged.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")

        backend = FakeBackend("nmcli")
        command_runner = RecordingRunner()
        credential_runner = RecordingRunner(credential_handler)
        out = []
        err = []
        code = perform_uninstall(
            UninstallOptions(),
            self.paths,
            backend=backend,
            command_runner=command_runner,
            credential_runner=credential_runner,
            out=out.append,
            err=err.append,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(err, [])
        self.assertEqual(backend.available_calls, 1)
        self.assertEqual(backend.deleted, [(DEFAULT_SSID, DEFAULT_PROFILE_NAME)])
        self.assertIn(f"Removed Wi-Fi profile '{DEFAULT_PROFILE_NAME}'", "\n".join(out))
        self.assertIn("NITC WiFi Auto Login was uninstalled.", "\n".join(out))

        self.assertFalse(self.paths.config_path.exists())
        self.assertFalse(self.paths.config_dir.exists())
        self.assertFalse(self.paths.install_dir.exists())
        self.assertFalse(self.paths.bin_path.exists())
        self.assertFalse(self.paths.full_cred_path.exists())
        self.assertFalse(state_dir.exists())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.service").exists())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.timer").exists())
        self.assertFalse((self.paths.nm_dispatch_dir / "90-nitc-wifi").exists())
        self.assertTrue(unmanaged.exists())
        self.assertIn("50-custom", [p.name for p in self.paths.nm_dispatch_dir.iterdir()])

        self.assertIn(["systemctl", "disable", "--now", "nitc-wifi.timer"], command_runner.argvs)
        self.assertIn(["systemctl", "stop", "nitc-wifi.service"], command_runner.argvs)
        self.assertIn(["systemctl", "daemon-reload"], command_runner.argvs)
        self.assertEqual(credential_runner.calls, [])

    def test_uninstall_standard_removes_user_artifacts_and_clears_keyring(self):
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), stdin_text="pw\n"
        )
        self.assertEqual(code, 0, err)
        state_dir = self.paths.user_state_dir(self.user)
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "state.json").write_text("{}", encoding="utf-8")
        self.assertTrue(
            (self.paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer").is_symlink()
        )

        backend = FakeBackend("nmcli")
        command_runner = RecordingRunner()
        credential_runner = RecordingRunner(credential_handler)
        out = []
        err = []
        code = perform_uninstall(
            UninstallOptions(),
            self.paths,
            backend=backend,
            command_runner=command_runner,
            credential_runner=credential_runner,
            out=out.append,
            err=err.append,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(err, [])
        self.assertEqual(backend.deleted, [(DEFAULT_SSID, DEFAULT_PROFILE_NAME)])
        self.assertFalse(self.paths.config_path.exists())
        self.assertFalse(self.paths.config_dir.exists())
        self.assertFalse(self.paths.install_dir.exists())
        self.assertFalse(self.paths.bin_path.exists())
        self.assertFalse(state_dir.exists())
        self.assertFalse((self.paths.systemd_user_dir / "nitc-wifi.service").exists())
        self.assertFalse((self.paths.systemd_user_dir / "nitc-wifi.timer").exists())
        self.assertFalse(
            (self.paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer").exists()
        )
        clear_argv = [
            "secret-tool",
            "clear",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        clear_calls = credential_runner.find(clear_argv)
        self.assertEqual(len(clear_calls), 1)
        self.assertEqual(clear_calls[0]["as_user"], self.user)
        self.assertIn("NITC WiFi Auto Login was uninstalled.", "\n".join(out))

    def test_uninstall_profile_absent_still_removes_install_and_bus_cleanup(self):
        self.bus_available.return_value = True
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), stdin_text="pw\n"
        )
        self.assertEqual(code, 0, err)
        state_dir = self.paths.user_state_dir(self.user)
        state_dir.mkdir(parents=True, exist_ok=True)

        backend = FakeBackend("nmcli")
        backend.delete_result = False
        command_runner = RecordingRunner()
        credential_runner = RecordingRunner(credential_handler)
        out = []
        err = []
        code = perform_uninstall(
            UninstallOptions(),
            self.paths,
            backend=backend,
            command_runner=command_runner,
            credential_runner=credential_runner,
            out=out.append,
            err=err.append,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(err, [])
        self.assertEqual(backend.deleted, [(DEFAULT_SSID, DEFAULT_PROFILE_NAME)])
        self.assertIn("was not present; nothing to delete", "\n".join(out))
        self.assertEqual(
            command_runner.argvs,
            [
                ["systemctl", "--user", "disable", "--now", "nitc-wifi.timer"],
                ["systemctl", "--user", "stop", "nitc-wifi.service"],
                ["systemctl", "--user", "daemon-reload"],
            ],
        )
        for _argv, kwargs in command_runner.calls:
            self.assertEqual(kwargs["as_user"], self.user)
        self.assertFalse(self.paths.config_path.exists())
        self.assertFalse(state_dir.exists())
        self.assertFalse((self.paths.systemd_user_dir / "nitc-wifi.timer").exists())

    def test_uninstall_missing_or_invalid_config(self):
        backend = FakeBackend("nmcli")
        out = []
        err = []
        code = perform_uninstall(
            UninstallOptions(),
            self.paths,
            backend=backend,
            out=out.append,
            err=err.append,
        )
        self.assertEqual(code, 1)
        self.assertIn("not installed (config file not found)", "\n".join(out))
        self.assertEqual(err, [])
        self.assertEqual(backend.available_calls, 0)

        self.paths.config_dir.mkdir(parents=True, exist_ok=True)
        self.paths.config_path.write_text("{not valid json", encoding="utf-8")
        out = []
        err = []
        code = perform_uninstall(
            UninstallOptions(),
            self.paths,
            backend=backend,
            out=out.append,
            err=err.append,
        )
        self.assertEqual(code, 1)
        self.assertIn("existing configuration could not be read", "\n".join(err))
        self.assertIn("Nothing was removed.", "\n".join(err))
        self.assertTrue(self.paths.config_path.exists())
        self.assertEqual(backend.available_calls, 0)

    def test_uninstall_backend_failure_warns_but_still_removes_install(self):
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.full_options(), stdin_text="fullpass\n"
        )
        self.assertEqual(code, 0, err)
        state_dir = self.paths.full_state_dir
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "state.json").write_text("{}", encoding="utf-8")

        failing_backend = FakeBackend("nmcli")
        failing_backend.delete_error = installer.BackendError("nmcli refused to delete")
        command_runner = RecordingRunner()
        credential_runner = RecordingRunner(credential_handler)
        out = []
        err = []
        code = perform_uninstall(
            UninstallOptions(),
            self.paths,
            backend=failing_backend,
            command_runner=command_runner,
            credential_runner=credential_runner,
            out=out.append,
            err=err.append,
        )
        self.assertEqual(code, 1)
        self.assertIn(
            f"Warning: could not remove Wi-Fi profile '{DEFAULT_PROFILE_NAME}'",
            "\n".join(out),
        )
        message = "\n".join(err)
        self.assertIn("WARNING: the Wi-Fi profile could not be removed", message)
        self.assertIn("Uninstall finished with warnings", message)
        self.assertEqual(failing_backend.deleted, [(DEFAULT_SSID, DEFAULT_PROFILE_NAME)])
        self.assertIn(
            ["systemctl", "disable", "--now", "nitc-wifi.timer"],
            command_runner.argvs,
        )
        self.assertTrue(any(argv[:2] == ["systemctl", "daemon-reload"] for argv in command_runner.argvs))
        # Everything else is still removed even though the profile could not be.
        self.assertFalse(self.paths.config_path.exists())
        self.assertFalse(self.paths.install_dir.exists())
        self.assertFalse(self.paths.full_cred_path.exists())
        self.assertFalse(state_dir.exists())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.timer").exists())
        self.assertFalse((self.paths.nm_dispatch_dir / "90-nitc-wifi").exists())

    def test_uninstall_unavailable_backend_still_removes_standard_install(self):
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), stdin_text="pw\n"
        )
        self.assertEqual(code, 0, err)
        state_dir = self.paths.user_state_dir(self.user)
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "state.json").write_text("{}", encoding="utf-8")

        unavailable = FakeBackend("nmcli")
        unavailable.available_result = False
        out = []
        err = []
        code = perform_uninstall(
            UninstallOptions(),
            self.paths,
            backend=unavailable,
            command_runner=RecordingRunner(),
            credential_runner=RecordingRunner(credential_handler),
            out=out.append,
            err=err.append,
        )
        self.assertEqual(code, 1)
        self.assertIn("could not remove Wi-Fi profile", "\n".join(out))
        self.assertIn("WARNING: the Wi-Fi profile could not be removed", "\n".join(err))
        self.assertEqual(unavailable.deleted, [])
        self.assertFalse(self.paths.config_path.exists())
        self.assertFalse(self.paths.install_dir.exists())
        self.assertFalse(state_dir.exists())
        self.assertFalse((self.paths.systemd_user_dir / "nitc-wifi.timer").exists())

    def test_uninstall_without_any_backend_still_removes_install(self):
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), stdin_text="pw\n"
        )
        self.assertEqual(code, 0, err)
        out = []
        err = []
        with mock.patch.object(
            installer, "detect_backend", side_effect=installer.BackendError("none")
        ):
            code = perform_uninstall(
                UninstallOptions(),
                self.paths,
                backend=None,
                command_runner=RecordingRunner(),
                credential_runner=RecordingRunner(credential_handler),
                out=out.append,
                err=err.append,
            )
        self.assertEqual(code, 1)
        self.assertIn("could not remove Wi-Fi profile", "\n".join(out))
        self.assertIn("WARNING: the Wi-Fi profile could not be removed", "\n".join(err))
        self.assertFalse(self.paths.config_path.exists())
        self.assertFalse(self.paths.install_dir.exists())

    # ------------------------------------------------------------------
    # enable_units error handling / fallback
    # ------------------------------------------------------------------
    def test_enable_units_errors(self):
        with mock.patch.object(installer, "command_exists", return_value=False):
            with self.assertRaises(InstallError) as ctx:
                enable_units(
                    self.paths,
                    "full",
                    None,
                    skip_start=True,
                    runner=RecordingRunner(),
                    out=lambda _text: None,
                )
        self.assertIn("systemctl was not found", str(ctx.exception))

        with self.assertRaises(InstallError) as ctx:
            enable_units(
                self.paths,
                "standard",
                None,
                skip_start=True,
                runner=RecordingRunner(),
                out=lambda _text: None,
            )
        self.assertIn("Standard mode requires a target user", str(ctx.exception))

        def fail_on(fragment):
            def handler(argv, kwargs):
                if fragment in argv:
                    return CommandResult(1, "", "boom")
                return CommandResult(0, "", "")

            return RecordingRunner(handler)

        with self.assertRaises(InstallError) as ctx:
            enable_units(
                self.paths,
                "full",
                None,
                skip_start=True,
                runner=fail_on("daemon-reload"),
                out=lambda _text: None,
            )
        self.assertIn("daemon-reload failed", str(ctx.exception))

        with self.assertRaises(InstallError) as ctx:
            enable_units(
                self.paths,
                "full",
                None,
                skip_start=True,
                runner=fail_on("enable"),
                out=lambda _text: None,
            )
        self.assertIn("enable nitc-wifi.timer failed", str(ctx.exception))

        with self.assertRaises(InstallError) as ctx:
            enable_units(
                self.paths,
                "full",
                None,
                skip_start=False,
                runner=fail_on("restart"),
                out=lambda _text: None,
            )
        self.assertIn("restart nitc-wifi.timer failed", str(ctx.exception))

    def test_enable_units_standard_falls_back_to_symlink_when_enable_fails(self):
        self.bus_available.return_value = True

        def handler(argv, kwargs):
            if "enable" in argv:
                return CommandResult(1, "", "enable failed")
            return CommandResult(0, "", "")

        runner = RecordingRunner(handler)
        out = []
        enable_units(
            self.paths,
            "standard",
            self.user,
            skip_start=False,
            runner=runner,
            out=out.append,
        )
        link = self.paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer"
        self.assertTrue(link.is_symlink())
        self.assertEqual(
            runner.argvs,
            [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "nitc-wifi.timer"],
            ],
        )
        self.assertIn("user systemd manager is not reachable", "\n".join(out))

        # skip_start suppresses the note on offline fallback.
        self.bus_available.return_value = False
        other_paths = self.make_paths("offline-skip")
        out = []
        enable_units(
            other_paths,
            "standard",
            self.user,
            skip_start=True,
            runner=RecordingRunner(),
            out=out.append,
        )
        self.assertTrue(
            (other_paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer").is_symlink()
        )
        self.assertEqual(out, [])


if __name__ == "__main__":
    unittest.main()
