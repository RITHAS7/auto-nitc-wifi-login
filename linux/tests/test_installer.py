"""Installer/uninstaller tests against a temporary root and fake commands.

These tests never invoke systemctl or secret-tool and never touch /etc,
/var, /usr/local or the real user systemd directories.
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
    DEFAULT_POLL_SECONDS,
    DEFAULT_PORTAL_URL,
    DEFAULT_PROFILE_NAME,
    DEFAULT_SSID,
    load_config,
)
from nitc_wifi.installer import (
    InstallError,
    InstallOptions,
    InstallPaths,
    UninstallOptions,
    enable_units,
    perform_install,
    perform_uninstall,
    remove_legacy_hooks,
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
        self.existing_profiles = set()

    def available(self):
        self.available_calls += 1
        return self.available_result

    def profile_exists(self, profile_name):
        return profile_name in self.existing_profiles

    def create_profile(self, ssid, profile_name, interface=None):
        if self.create_error is not None:
            raise self.create_error
        self.created.append((ssid, profile_name, interface))
        self.existing_profiles.add(profile_name)

    def delete_profile(self, ssid, profile_name):
        self.deleted.append((ssid, profile_name))
        if self.delete_error is not None:
            raise self.delete_error
        self.existing_profiles.discard(profile_name)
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
            "user": self.user,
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
    def test_render_units_contents(self):
        service, timer = render_units(self.paths, 45)
        self.assertIn("Description=NITC WiFi Auto Login", service)
        self.assertNotIn("Standard mode", service)
        self.assertIn(f"ConditionPathExists={self.paths.config_path}", service)
        self.assertIn(f"ExecStart={self.paths.bin_path} run", service)
        self.assertNotIn("--mode", service)
        self.assertNotIn("@CONFIG_PATH@", service)
        self.assertNotIn("@BIN_PATH@", service)
        self.assertIn("every 45 second(s)", timer)
        self.assertIn("OnStartupSec=15s", timer)
        self.assertNotIn("OnBootSec", timer)
        self.assertIn("OnUnitActiveSec=45s", timer)
        self.assertIn("AccuracySec=1s", timer)
        self.assertIn("WantedBy=timers.target", timer)
        self.assertNotIn("@POLL_SECONDS@", timer)
        self.assertNotIn("@TIMER_TRIGGER@", timer)

    def test_write_units_uses_user_dir(self):
        standard_paths = self.make_paths("units-standard")
        written = write_units(standard_paths, 30)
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

    # ------------------------------------------------------------------
    # Standard installation
    # ------------------------------------------------------------------
    def test_standard_install_offline_writes_config_app_units_and_credentials(self):
        self.bus_available.return_value = False
        opts = self.standard_options(
            ssid="CampusNet",
            profile_name="CampusProfile",
            portal_url=DEFAULT_PORTAL_URL,
            poll_seconds=45,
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
        self.assertNotIn("Mode", cfg)
        self.assertNotIn("ActiveConnect", cfg)
        self.assertEqual(cfg["Ssid"], "CampusNet")
        self.assertEqual(cfg["ProfileName"], "CampusProfile")
        self.assertEqual(cfg["PortalUrl"], DEFAULT_PORTAL_URL)
        self.assertEqual(cfg["PollSeconds"], 45)
        self.assertEqual(cfg["Username"], "alice")
        self.assertEqual(cfg["TargetUser"], self.user)
        self.assertEqual(cfg["Backend"], "nmcli")
        self.assertEqual(cfg["Interface"], "wlan0")
        self.assertEqual(cfg["StateDir"], str(self.paths.user_state_dir(self.user)))
        self.assertTrue(cfg["InstalledAt"])

        self.assertEqual(stat.S_IMODE(self.paths.config_path.stat().st_mode), 0o644)
        self.assert_password_absent_from_root("s3cretPW")

        # App package, templates and launcher.
        self.assertTrue((self.paths.install_dir / "nitc_wifi" / "__init__.py").is_file())
        self.assertTrue((self.paths.install_dir / "systemd" / "nitc-wifi.timer.in").is_file())
        self.assertFalse((self.paths.install_dir / "hooks").exists())
        launcher = self.paths.bin_path
        self.assertTrue(launcher.is_file())
        self.assertEqual(stat.S_IMODE(launcher.stat().st_mode), 0o755)
        launcher_text = launcher.read_text(encoding="utf-8")
        self.assertIn(installer.LAUNCHER_MARKER, launcher_text)
        self.assertIn(str(self.paths.install_dir), launcher_text)

        # User units only; no system units or legacy hooks.
        self.assertTrue((self.paths.systemd_user_dir / "nitc-wifi.service").is_file())
        self.assertTrue((self.paths.systemd_user_dir / "nitc-wifi.timer").is_file())
        service_text = (self.paths.systemd_user_dir / "nitc-wifi.service").read_text(encoding="utf-8")
        self.assertNotIn("--mode", service_text)
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.service").exists())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.timer").exists())
        for target in installer._legacy_hook_paths(self.paths):
            self.assertFalse(target.exists(), f"legacy hook should not be installed: {target}")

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
        self.assertIn("The installer needs a non-root Linux user", "\n".join(err))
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
    # Re-run behavior
    # ------------------------------------------------------------------
    def test_rerun_preserves_settings_state_and_credentials(self):
        self.bus_available.return_value = True
        first_opts = self.standard_options(
            ssid="CampusNet",
            profile_name="CampusProfile",
            poll_seconds=45,
            iface="wlan0",
        )
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            first_opts, stdin_text="first-secret\n"
        )
        self.assertEqual(code, 0, err)
        first_cfg = self.read_config()
        installed_at = first_cfg["InstalledAt"]
        state_dir = self.paths.user_state_dir(self.user)
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "state.json").write_text('{"LastStatus": "Online"}', encoding="utf-8")

        command_runner = RecordingRunner()
        credential_runner = RecordingRunner(credential_handler)
        rerun_opts = self.standard_options(
            ssid=None,
            profile_name=None,
            poll_seconds=None,
            iface=None,
            username=None,
            password_stdin=False,
            non_interactive=True,
        )
        code, out, err, backend, _command_runner, credential_runner = self.run_install(
            rerun_opts,
            backend=FakeBackend("nmcli"),
            command_runner=command_runner,
            credential_runner=credential_runner,
        )
        self.assertEqual(code, 0, err)
        cfg = self.read_config()
        self.assertEqual(cfg["Ssid"], "CampusNet")
        self.assertEqual(cfg["ProfileName"], "CampusProfile")
        self.assertEqual(cfg["PollSeconds"], 45)
        self.assertEqual(cfg["Interface"], "wlan0")
        self.assertEqual(cfg["Username"], "alice")
        self.assertEqual(cfg["TargetUser"], self.user)
        self.assertEqual(cfg["InstalledAt"], installed_at)
        self.assertNotIn("Mode", cfg)
        self.assertNotIn("ActiveConnect", cfg)
        self.assertEqual(backend.created, [("CampusNet", "CampusProfile", "wlan0")])
        self.assertEqual(
            (state_dir / "state.json").read_text(encoding="utf-8"),
            '{"LastStatus": "Online"}',
        )
        lookup_argv = [
            "secret-tool",
            "lookup",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        store_argv = [
            "secret-tool",
            "store",
            "--label=NITC WiFi",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        self.assertEqual(len(credential_runner.find(lookup_argv)), 1)
        self.assertEqual(credential_runner.find(store_argv), [])
        self.assertEqual(
            command_runner.argvs,
            [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "nitc-wifi.timer"],
                ["systemctl", "--user", "restart", "nitc-wifi.timer"],
            ],
        )
        self.assertIn("NITC WiFi Auto Login is installed", "\n".join(out))

    def test_legacy_profile_name_is_migrated_to_ssid(self):
        self.paths.config_dir.mkdir(parents=True, exist_ok=True)
        legacy_config = {
            "Version": 1,
            "Ssid": DEFAULT_SSID,
            "ProfileName": "NitcWifi-MBH2_WiFi",
            "PortalUrl": DEFAULT_PORTAL_URL,
            "ProbeUrl": "http://connectivitycheck.gstatic.com/generate_204",
            "ProbeIpUrl": "http://1.1.1.1/",
            "PollMinutes": 2,
            "Username": "alice",
            "TargetUser": self.user,
            "Interface": "wlan0",
            "Backend": "nmcli",
            "StateDir": str(self.paths.user_state_dir(self.user)),
            "InstalledAt": "2026-01-02T03:04:05.000000Z",
        }
        self.paths.config_path.write_text(json.dumps(legacy_config), encoding="utf-8")
        backend = FakeBackend("nmcli")
        backend.existing_profiles.add("NitcWifi-MBH2_WiFi")
        code, out, err, backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), backend=backend
        )
        self.assertEqual(code, 0, err)
        cfg = self.read_config()
        self.assertEqual(cfg["ProfileName"], DEFAULT_PROFILE_NAME)
        self.assertEqual(cfg["PollSeconds"], DEFAULT_POLL_SECONDS)
        self.assertNotIn("PollMinutes", cfg)
        self.assertTrue(cfg["ProfileManagedByApp"])
        self.assertEqual(backend.created, [(DEFAULT_SSID, DEFAULT_SSID, "wlan0")])
        self.assertEqual(backend.deleted, [(DEFAULT_SSID, "NitcWifi-MBH2_WiFi")])
        self.assertIn(
            "Removed legacy Wi-Fi profile 'NitcWifi-MBH2_WiFi'.",
            "\n".join(out),
        )

    def test_preexisting_ssid_profile_is_not_claimed_or_deleted(self):
        backend = FakeBackend("nmcli")
        backend.existing_profiles.add(DEFAULT_PROFILE_NAME)
        code, _out, err, backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), backend=backend
        )
        self.assertEqual(code, 0, err)
        self.assertFalse(self.read_config()["ProfileManagedByApp"])

        uninstall_backend = FakeBackend("nmcli")
        out = []
        err = []
        code = perform_uninstall(
            UninstallOptions(),
            self.paths,
            backend=uninstall_backend,
            command_runner=RecordingRunner(),
            credential_runner=RecordingRunner(credential_handler),
            out=out.append,
            err=err.append,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(uninstall_backend.deleted, [])
        self.assertIn(
            f"Wi-Fi profile '{DEFAULT_PROFILE_NAME}' was not created by this app; left unchanged.",
            "\n".join(out),
        )

    def test_load_config_migrates_legacy_poll_minutes(self):
        base = {
            "Version": 1,
            "Ssid": "CampusNet",
            "ProfileName": "CampusProfile",
            "PortalUrl": DEFAULT_PORTAL_URL,
        }
        path = Path(self.tmp.name) / "poll-config.json"

        path.write_text(json.dumps({**base, "PollMinutes": 2}), encoding="utf-8")
        self.assertEqual(load_config(path)["PollSeconds"], 30)
        self.assertNotIn("PollMinutes", load_config(path))

        path.write_text(json.dumps({**base, "PollMinutes": 5}), encoding="utf-8")
        self.assertEqual(load_config(path)["PollSeconds"], 300)

        path.write_text(
            json.dumps({**base, "PollSeconds": 45, "PollMinutes": 2}),
            encoding="utf-8",
        )
        self.assertEqual(load_config(path)["PollSeconds"], 45)

    def test_rerun_interactive_prompt_keeps_credentials(self):
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), stdin_text="first-secret\n"
        )
        self.assertEqual(code, 0, err)
        prompts = []
        credential_runner = RecordingRunner(credential_handler)

        def keep_default(prompt):
            prompts.append(prompt)
            return ""

        code, _out, err, _backend, _command_runner, _credential_runner = self.run_install(
            self.standard_options(
                username=None,
                password_stdin=False,
                non_interactive=False,
            ),
            credential_runner=credential_runner,
            input_func=keep_default,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(prompts, ["Keep existing saved credentials? [Y/n] "])
        store_argv = [
            "secret-tool",
            "store",
            "--label=NITC WiFi",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        self.assertEqual(credential_runner.find(store_argv), [])

    def test_rerun_with_changed_username_clears_old_keyring_entry(self):
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), stdin_text="first-secret\n"
        )
        self.assertEqual(code, 0, err)
        credential_runner = RecordingRunner(credential_handler)
        opts = self.standard_options(
            username="bob",
            password_stdin=True,
            non_interactive=True,
        )
        code, _out, err, backend, _command_runner, credential_runner = self.run_install(
            opts,
            backend=FakeBackend("nmcli"),
            credential_runner=credential_runner,
            stdin_text="second-secret\n",
        )
        self.assertEqual(code, 0, err)
        cfg = self.read_config()
        self.assertEqual(cfg["Username"], "bob")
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
        store_argv = [
            "secret-tool",
            "store",
            "--label=NITC WiFi",
            "service",
            "nitc-wifi",
            "username",
            "bob",
        ]
        store_calls = credential_runner.find(store_argv)
        self.assertEqual(len(store_calls), 1)
        self.assertEqual(store_calls[0]["input_text"], "second-secret")

    # ------------------------------------------------------------------
    # Legacy elevated installation cleanup
    # ------------------------------------------------------------------
    def test_install_cleans_legacy_elevated_artifacts_and_writes_standard_config(
        self,
    ):
        legacy_config = {
            "Version": 1,
            "Mode": "full",
            "Ssid": "LegacySSID",
            "ProfileName": "LegacyProfile",
            "PortalUrl": DEFAULT_PORTAL_URL,
            "ProbeUrl": "http://connectivitycheck.gstatic.com/generate_204",
            "ProbeIpUrl": "http://1.1.1.1/",
            "PollMinutes": 5,
            "Username": "legacyuser",
            "TargetUser": "",
            "Interface": "wlan0",
            "Backend": "nmcli",
            "StateDir": "",
            "InstalledAt": "2026-01-02T03:04:05.000000Z",
            "ActiveConnect": True,
        }
        self.paths.config_dir.mkdir(parents=True, exist_ok=True)
        self.paths.config_path.write_text(json.dumps(legacy_config), encoding="utf-8")
        for candidate in (
            self.paths.systemd_system_dir / "nitc-wifi.service",
            self.paths.systemd_system_dir / "nitc-wifi.timer",
            self.paths.legacy_cred_path,
            self.paths.legacy_state_dir / "state.json",
        ):
            candidate.parent.mkdir(parents=True, exist_ok=True)
            candidate.write_text("legacy artifact\n", encoding="utf-8")
        managed_hook = self.paths.nm_dispatch_dir / "90-nitc-wifi"
        managed_hook.parent.mkdir(parents=True, exist_ok=True)
        managed_hook.write_text(
            "#!/bin/sh\n# " + installer.LEGACY_HOOK_MARKER + "\n", encoding="utf-8"
        )
        unmanaged_hook = self.paths.nm_dispatch_dir / "50-custom"
        unmanaged_hook.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")
        legacy_link = (
            self.paths.systemd_system_dir / "timers.target.wants" / "nitc-wifi.timer"
        )
        legacy_link.parent.mkdir(parents=True, exist_ok=True)
        legacy_link.symlink_to(self.paths.systemd_system_dir / "nitc-wifi.timer")

        command_runner = RecordingRunner()
        credential_runner = RecordingRunner(credential_handler)
        code, out, err, backend, _command_runner, credential_runner = self.run_install(
            self.standard_options(),
            backend=FakeBackend("nmcli"),
            command_runner=command_runner,
            credential_runner=credential_runner,
            stdin_text="new-secret\n",
        )
        self.assertEqual(code, 0, err)
        self.assertIn(
            "Removed legacy elevated installation artifacts from an earlier version.",
            "\n".join(out),
        )
        cfg = self.read_config()
        self.assertNotIn("Mode", cfg)
        self.assertNotIn("ActiveConnect", cfg)
        self.assertEqual(cfg["Ssid"], "LegacySSID")
        self.assertEqual(cfg["ProfileName"], "LegacyProfile")
        self.assertEqual(cfg["PollSeconds"], 300)
        self.assertEqual(cfg["Interface"], "wlan0")
        self.assertEqual(cfg["Username"], "alice")
        self.assertEqual(cfg["TargetUser"], self.user)
        self.assertEqual(cfg["StateDir"], str(self.paths.user_state_dir(self.user)))
        self.assert_password_absent_from_root("new-secret")

        self.assertEqual(backend.created, [("LegacySSID", "LegacyProfile", "wlan0")])
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.service").exists())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.timer").exists())
        self.assertFalse(legacy_link.exists() or legacy_link.is_symlink())
        self.assertFalse(managed_hook.exists())
        self.assertTrue(unmanaged_hook.exists())
        self.assertFalse(self.paths.legacy_cred_path.exists())
        self.assertFalse(self.paths.legacy_state_dir.exists())
        self.assertTrue((self.paths.systemd_user_dir / "nitc-wifi.service").is_file())
        self.assertTrue((self.paths.systemd_user_dir / "nitc-wifi.timer").is_file())
        self.assertTrue(
            (self.paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer").is_symlink()
        )
        self.assertEqual(
            command_runner.argvs,
            [
                ["systemctl", "disable", "--now", "nitc-wifi.timer"],
                ["systemctl", "stop", "nitc-wifi.service"],
                ["systemctl", "daemon-reload"],
            ],
        )
        lookup_argv = [
            "secret-tool",
            "lookup",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        store_argv = [
            "secret-tool",
            "store",
            "--label=NITC WiFi",
            "service",
            "nitc-wifi",
            "username",
            "alice",
        ]
        self.assertEqual(credential_runner.find(lookup_argv), [])
        self.assertEqual(len(credential_runner.find(store_argv)), 1)

    def test_cleanup_legacy_install_no_artifacts_is_silent(self):
        out = []
        changed = installer.cleanup_legacy_install(
            self.paths,
            runner=RecordingRunner(),
            out=out.append,
        )
        self.assertFalse(changed)
        self.assertEqual(out, [])

    # ------------------------------------------------------------------
    # Validation and error paths
    # ------------------------------------------------------------------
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

    def test_poll_seconds_bounds_and_integer_validation(self):
        for value in (0, -5, 9, 86401, "abc", "1.5"):
            with self.subTest(value=value):
                paths = self.make_paths("bad-poll-" + str(value))
                opts = self.standard_options(poll_seconds=value)
                code, _out, err, backend, _command_runner, credential_runner = self.run_install(
                    opts, paths=paths
                )
                self.assertEqual(code, 1)
                self.assertIn("Poll seconds must be", "\n".join(err))
                self.assertEqual(backend.created, [])
                self.assertEqual(credential_runner.calls, [])
                self.assertFalse(paths.config_path.exists())

        for value in (10, 86400):
            with self.subTest(valid_value=value):
                paths = self.make_paths("valid-poll-" + str(value))
                opts = self.standard_options(poll_seconds=value)
                code, _out, err, _backend, _command_runner, _credentials = self.run_install(
                    opts, paths=paths
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(self.read_config(paths)["PollSeconds"], value)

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
        for target in installer._legacy_hook_paths(self.paths):
            self.assertFalse(target.exists())

    # ------------------------------------------------------------------
    # Uninstall
    # ------------------------------------------------------------------
    def test_remove_legacy_hooks_only_removes_managed_files(self):
        hook_paths = installer._legacy_hook_paths(self.paths)
        managed = hook_paths[0]
        unmanaged = hook_paths[1]
        unrelated = self.paths.nm_dispatch_dir / "50-other"
        for path in (managed, unmanaged, unrelated):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\n", encoding="utf-8")
        managed.write_text(
            "#!/bin/sh\n# " + installer.LEGACY_HOOK_MARKER + "\n", encoding="utf-8"
        )

        removed = remove_legacy_hooks(self.paths)
        self.assertEqual(removed, [managed])
        self.assertFalse(managed.exists())
        self.assertTrue(unmanaged.exists())
        self.assertTrue(unrelated.exists())

    def test_uninstall_legacy_elevated_artifacts_and_preserves_unmanaged_hook(self):
        legacy_config = {
            "Version": 1,
            "Mode": "full",
            "Ssid": DEFAULT_SSID,
            "ProfileName": DEFAULT_PROFILE_NAME,
            "PortalUrl": DEFAULT_PORTAL_URL,
            "PollMinutes": 5,
            "Username": "legacyuser",
            "TargetUser": "",
            "Interface": "wlan0",
            "Backend": "nmcli",
            "StateDir": "",
            "InstalledAt": "2026-01-02T03:04:05.000000Z",
            "ActiveConnect": True,
        }
        self.paths.config_dir.mkdir(parents=True, exist_ok=True)
        self.paths.config_path.write_text(json.dumps(legacy_config), encoding="utf-8")
        for candidate in (
            self.paths.systemd_system_dir / "nitc-wifi.service",
            self.paths.systemd_system_dir / "nitc-wifi.timer",
            self.paths.legacy_cred_path,
            self.paths.legacy_state_dir / "state.json",
        ):
            candidate.parent.mkdir(parents=True, exist_ok=True)
            candidate.write_text("legacy artifact\n", encoding="utf-8")
        managed_hook = self.paths.nm_dispatch_dir / "90-nitc-wifi"
        managed_hook.parent.mkdir(parents=True, exist_ok=True)
        managed_hook.write_text(
            "#!/bin/sh\n# " + installer.LEGACY_HOOK_MARKER + "\n", encoding="utf-8"
        )
        unmanaged_hook = self.paths.nm_dispatch_dir / "50-custom"
        unmanaged_hook.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")

        backend = FakeBackend("nmcli")
        command_runner = RecordingRunner()
        credential_runner = RecordingRunner(credential_handler)
        out = []
        err = []
        with mock.patch.object(
            installer, "current_username", return_value="root"
        ), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SUDO_USER", None)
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
        self.assertIn(
            "Removed legacy elevated installation artifacts from an earlier version.",
            "\n".join(out),
        )
        self.assertEqual(backend.deleted, [(DEFAULT_SSID, DEFAULT_PROFILE_NAME)])
        self.assertFalse(self.paths.config_path.exists())
        self.assertFalse(self.paths.install_dir.exists())
        self.assertFalse(self.paths.legacy_cred_path.exists())
        self.assertFalse(self.paths.legacy_state_dir.exists())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.service").exists())
        self.assertFalse((self.paths.systemd_system_dir / "nitc-wifi.timer").exists())
        self.assertFalse(managed_hook.exists())
        self.assertTrue(unmanaged_hook.exists())
        self.assertEqual(credential_runner.calls, [])
        self.assertEqual(
            command_runner.argvs,
            [
                ["systemctl", "disable", "--now", "nitc-wifi.timer"],
                ["systemctl", "stop", "nitc-wifi.service"],
                ["systemctl", "daemon-reload"],
            ],
        )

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
        self.bus_available.return_value = True
        code, _out, err, _backend, _command_runner, _credentials = self.run_install(
            self.standard_options(), stdin_text="pw\n"
        )
        self.assertEqual(code, 0, err)
        state_dir = self.paths.user_state_dir(self.user)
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
        # Everything else is still removed even though the profile could not be.
        self.assertFalse(self.paths.config_path.exists())
        self.assertFalse(self.paths.install_dir.exists())
        self.assertFalse(state_dir.exists())
        self.assertFalse((self.paths.systemd_user_dir / "nitc-wifi.timer").exists())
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
                    None,
                    skip_start=True,
                    runner=RecordingRunner(),
                    out=lambda _text: None,
                )
        self.assertIn("systemctl was not found", str(ctx.exception))

        with self.assertRaises(InstallError) as ctx:
            enable_units(
                self.paths,
                None,
                skip_start=True,
                runner=RecordingRunner(),
                out=lambda _text: None,
            )
        self.assertIn("A target Linux user is required", str(ctx.exception))

    def test_enable_units_falls_back_to_symlink_when_commands_fail(self):
        self.bus_available.return_value = True

        def handler(argv, kwargs):
            if "enable" in argv:
                return CommandResult(1, "", "enable failed")
            return CommandResult(0, "", "")

        runner = RecordingRunner(handler)
        out = []
        enable_units(
            self.paths,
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

        # daemon-reload failure falls back without calling enable.
        reload_paths = self.make_paths("fallback-reload")
        reload_runner = RecordingRunner(
            lambda argv, kwargs: CommandResult(1, "", "reload failed")
        )
        out = []
        enable_units(
            reload_paths,
            self.user,
            skip_start=False,
            runner=reload_runner,
            out=out.append,
        )
        self.assertTrue(
            (
                reload_paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer"
            ).is_symlink()
        )
        self.assertEqual(
            reload_runner.argvs,
            [["systemctl", "--user", "daemon-reload"]],
        )
        self.assertIn("user systemd manager is not reachable", "\n".join(out))

        # restart failure also falls back when skip_start is false.
        restart_paths = self.make_paths("fallback-restart")
        restart_runner = RecordingRunner(
            lambda argv, kwargs: (
                CommandResult(1, "", "restart failed")
                if "restart" in argv
                else CommandResult(0, "", "")
            )
        )
        out = []
        enable_units(
            restart_paths,
            self.user,
            skip_start=False,
            runner=restart_runner,
            out=out.append,
        )
        self.assertTrue(
            (
                restart_paths.user_systemd_wants_dir(self.user) / "nitc-wifi.timer"
            ).is_symlink()
        )
        self.assertEqual(
            restart_runner.argvs,
            [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "nitc-wifi.timer"],
                ["systemctl", "--user", "restart", "nitc-wifi.timer"],
            ],
        )
        self.assertIn("user systemd manager is not reachable", "\n".join(out))

        # skip_start suppresses the note on offline fallback.
        self.bus_available.return_value = False
        other_paths = self.make_paths("offline-skip")
        out = []
        enable_units(
            other_paths,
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
