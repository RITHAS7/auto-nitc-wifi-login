"""CLI tests using temporary config/state/credential paths and mocked root checks."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nitc_wifi import __version__, cli
from nitc_wifi import config as config_module
from nitc_wifi.config import DEFAULT_PORTAL_URL, DEFAULT_PROFILE_NAME, DEFAULT_SSID


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.config_file = base / "etc" / "nitc-wifi" / "config.json"
        self.state_dir = base / "state"
        self.cred_file = base / "credstore" / "nitc-wifi.cred"
        self.install_root = base / "install-root"

        env_patch = mock.patch.dict(
            os.environ,
            {
                "NITC_WIFI_CONFIG": str(self.config_file),
                "NITC_WIFI_STATE_DIR": str(self.state_dir),
                "NITC_WIFI_CRED_FILE": str(self.cred_file),
                "NITC_WIFI_INSTALL_ROOT": str(self.install_root),
            },
            clear=False,
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def config_data(self, mode="standard", **overrides):
        data = {
            "Version": 1,
            "Mode": mode,
            "Ssid": "CampusNet",
            "ProfileName": "CampusProfile",
            "PortalUrl": DEFAULT_PORTAL_URL,
            "ProbeUrl": "http://connectivitycheck.gstatic.com/generate_204",
            "ProbeIpUrl": "http://1.1.1.1/",
            "ActiveConnect": mode == "full",
            "PollMinutes": 5,
            "Username": "alice",
            "TargetUser": "" if mode == "full" else "bob",
            "Interface": "wlan0",
            "Backend": "nmcli",
            "StateDir": "" if mode == "full" else "/home/bob/.local/state/nitc-wifi",
            "InstalledAt": "2026-01-02T03:04:05.000000Z",
        }
        data.update(overrides)
        return data

    def write_config(self, data, path=None):
        target = path or self.config_file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data), encoding="utf-8")
        return target

    def write_state(self, data):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        state_path = self.state_dir / "state.json"
        state_path.write_text(json.dumps(data), encoding="utf-8")
        return state_path

    # ------------------------------------------------------------------
    # Parser
    # ------------------------------------------------------------------
    def test_parser_defaults_and_all_options(self):
        parser = cli.build_parser()

        args = parser.parse_args(["install"])
        self.assertEqual(args.command, "install")
        self.assertIs(args.func, cli._cmd_install)
        for name in (
            "mode",
            "user",
            "ssid",
            "profile_name",
            "portal_url",
            "poll_minutes",
            "iface",
            "username",
        ):
            self.assertIsNone(getattr(args, name), name)
        for name in (
            "password_stdin",
            "non_interactive",
            "keep_credentials",
            "skip_start",
        ):
            self.assertFalse(getattr(args, name), name)

        args = parser.parse_args(
            [
                "install",
                "--mode",
                "full",
                "--user",
                "bob",
                "--ssid",
                "MyWiFi",
                "--profile-name",
                "MyProfile",
                "--portal-url",
                "http://172.20.28.1:8002/login",
                "--poll-minutes",
                "9",
                "--iface",
                "wlan0",
                "--username",
                "alice",
                "--password-stdin",
                "--non-interactive",
                "--keep-credentials",
                "--skip-start",
            ]
        )
        self.assertEqual(args.mode, "full")
        self.assertEqual(args.user, "bob")
        self.assertEqual(args.ssid, "MyWiFi")
        self.assertEqual(args.profile_name, "MyProfile")
        self.assertEqual(args.portal_url, "http://172.20.28.1:8002/login")
        self.assertEqual(args.poll_minutes, 9)
        self.assertEqual(args.iface, "wlan0")
        self.assertEqual(args.username, "alice")
        self.assertTrue(args.password_stdin)
        self.assertTrue(args.non_interactive)
        self.assertTrue(args.keep_credentials)
        self.assertTrue(args.skip_start)

        args = parser.parse_args(["status"])
        self.assertIs(args.func, cli._cmd_status)
        self.assertIsNone(args.mode)
        self.assertFalse(args.json)

        args = parser.parse_args(["status", "--mode", "full", "--json"])
        self.assertEqual(args.mode, "full")
        self.assertTrue(args.json)

        args = parser.parse_args(["run"])
        self.assertIs(args.func, cli._cmd_run)
        self.assertIsNone(args.mode)
        args = parser.parse_args(["run", "--mode", "standard"])
        self.assertEqual(args.mode, "standard")

        args = parser.parse_args(["uninstall"])
        self.assertIs(args.func, cli._cmd_uninstall)
        self.assertIsNone(args.user)
        args = parser.parse_args(["uninstall", "--user", "bob"])
        self.assertEqual(args.user, "bob")

    def test_parser_rejects_invalid_choices_and_types(self):
        parser = cli.build_parser()
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args(["status", "--mode", "bogus"])
        self.assertNotEqual(ctx.exception.code, 0)
        self.assertIn("invalid choice", stderr.getvalue())

        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args(["install", "--poll-minutes", "many"])
        self.assertNotEqual(ctx.exception.code, 0)

        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(__version__, stdout.getvalue())

    # ------------------------------------------------------------------
    # Status payload / rendering
    # ------------------------------------------------------------------
    def test_status_payload_missing_config_and_config_error(self):
        code, payload = cli._status_payload("", self.config_file)
        self.assertEqual(code, 1)
        self.assertEqual(
            payload,
            {"Installed": False, "ConfigFile": str(self.config_file)},
        )

        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text("{not json", encoding="utf-8")
        code, payload = cli._status_payload("", self.config_file)
        self.assertEqual(code, 1)
        self.assertFalse(payload["Installed"])
        self.assertEqual(payload["ConfigFile"], str(self.config_file))
        self.assertIn("not valid JSON", payload["Error"])

    def test_status_payload_standard_with_state_and_mode_override(self):
        self.write_config(self.config_data("standard"))
        state_path = self.write_state(
            {
                "LastStatus": "Online",
                "LastSsid": "CampusNet",
                "LearnedPortalUrl": "http://172.20.28.1:8002/learned",
                "LastErrorKey": "login_failed",
                "LastErrorLoggedAt": "2026-01-03T04:05:06.000000Z",
                "LastSignedInAt": "2026-01-03T04:06:07.000000Z",
                "UpdatedAt": "2026-01-03T04:07:08.000000Z",
            }
        )
        code, payload = cli._status_payload("", self.config_file)
        self.assertEqual(code, 0)
        self.assertTrue(payload["Installed"])
        self.assertEqual(payload["ConfigFile"], str(self.config_file))
        self.assertEqual(payload["Mode"], "standard")
        self.assertEqual(payload["ConfiguredMode"], "standard")
        self.assertEqual(payload["Ssid"], "CampusNet")
        self.assertEqual(payload["ProfileName"], "CampusProfile")
        self.assertEqual(payload["Backend"], "nmcli")
        self.assertEqual(payload["Interface"], "wlan0")
        self.assertEqual(payload["PortalUrl"], DEFAULT_PORTAL_URL)
        self.assertEqual(payload["ProbeUrl"], "http://connectivitycheck.gstatic.com/generate_204")
        self.assertEqual(payload["ProbeIpUrl"], "http://1.1.1.1/")
        self.assertEqual(payload["PollMinutes"], 5)
        self.assertFalse(payload["ActiveConnect"])
        self.assertEqual(payload["Username"], "alice")
        self.assertEqual(payload["TargetUser"], "bob")
        self.assertEqual(payload["StateDir"], str(self.state_dir))
        self.assertEqual(payload["StatePath"], str(state_path))
        self.assertEqual(payload["LogPath"], str(self.state_dir / "nitc-wifi.log"))
        self.assertIsNone(payload["CredentialPath"])
        self.assertEqual(
            payload["Credentials"],
            "desktop keyring (service nitc-wifi, username alice)",
        )
        self.assertEqual(payload["InstalledAt"], "2026-01-02T03:04:05.000000Z")
        self.assertEqual(payload["LastStatus"], "Online")
        self.assertEqual(payload["LastSsid"], "CampusNet")
        self.assertEqual(payload["LearnedPortalUrl"], "http://172.20.28.1:8002/learned")
        self.assertEqual(payload["LastErrorKey"], "login_failed")
        self.assertEqual(payload["LastErrorLoggedAt"], "2026-01-03T04:05:06.000000Z")
        self.assertEqual(payload["LastSignedInAt"], "2026-01-03T04:06:07.000000Z")
        self.assertEqual(payload["UpdatedAt"], "2026-01-03T04:07:08.000000Z")

        # Explicit mode override reports full-mode paths/credentials.
        code, payload = cli._status_payload("full", self.config_file)
        self.assertEqual(code, 0)
        self.assertEqual(payload["Mode"], "full")
        self.assertEqual(payload["ConfiguredMode"], "standard")
        self.assertEqual(payload["CredentialPath"], str(self.cred_file))
        self.assertIn("missing", payload["Credentials"])
        self.assertIn(str(self.cred_file), payload["Credentials"])

        self.cred_file.parent.mkdir(parents=True, exist_ok=True)
        self.cred_file.write_text("ciphertext", encoding="utf-8")
        code, payload = cli._status_payload("full", self.config_file)
        self.assertEqual(code, 0)
        self.assertIn("systemd-creds file present", payload["Credentials"])

    def test_status_payload_full_config_reports_present_credentials(self):
        self.write_config(self.config_data("full"))
        self.cred_file.parent.mkdir(parents=True, exist_ok=True)
        self.cred_file.write_text("ciphertext", encoding="utf-8")
        code, payload = cli._status_payload("", self.config_file)
        self.assertEqual(code, 0)
        self.assertTrue(payload["Installed"])
        self.assertEqual(payload["Mode"], "full")
        self.assertEqual(payload["ConfiguredMode"], "full")
        self.assertTrue(payload["ActiveConnect"])
        self.assertEqual(payload["TargetUser"], "")
        self.assertEqual(payload["CredentialPath"], str(self.cred_file))
        self.assertEqual(
            payload["Credentials"],
            f"systemd-creds file present ({self.cred_file})",
        )
        self.assertEqual(payload["LastStatus"], None)

    def test_print_status_not_installed_installed_and_error(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            cli._print_status({"Installed": False, "ConfigFile": "/x/config.json"})
        text = stdout.getvalue()
        self.assertIn("NITC WiFi Auto Login is not installed", text)
        self.assertIn("/x/config.json", text)

        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            cli._print_status(
                {"Installed": False, "ConfigFile": "/x", "Error": "broken file"}
            )
        text = stdout.getvalue()
        self.assertIn("configuration error: broken file", text)

        self.write_config(self.config_data("standard"))
        self.write_state({"LastStatus": "Online", "LastSsid": "CampusNet"})
        _code, payload = cli._status_payload("", self.config_file)
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            cli._print_status(payload)
        text = stdout.getvalue()
        for expected in (
            "NITC WiFi Auto Login status",
            "Mode              : standard",
            "Configured SSID   : CampusNet",
            "Wi-Fi profile     : CampusProfile (nmcli)",
            "Interface         : wlan0",
            f"Portal URL        : {DEFAULT_PORTAL_URL}",
            "Poll interval     : 5 minute(s)",
            "Active connect    : disabled",
            "NITC username     : alice",
            "Target user       : bob",
            f"Config file       : {self.config_file}",
            f"State directory   : {self.state_dir}",
            f"Log file          : {self.state_dir / 'nitc-wifi.log'}",
            "Credentials       : desktop keyring (service nitc-wifi, username alice)",
            "Last status       : Online",
            "Last SSID         : CampusNet",
            "Installed at      : 2026-01-02T03:04:05.000000Z",
        ):
            self.assertIn(expected, text)

    def test_cmd_status_text_and_json_output(self):
        self.write_config(self.config_data("standard"))
        self.write_state({"LastStatus": "Online", "LastSsid": "CampusNet"})

        args = argparse.Namespace(mode=None, json=False)
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            code = cli._cmd_status(args)
        self.assertEqual(code, 0)
        text = stdout.getvalue()
        self.assertIn("NITC WiFi Auto Login status", text)
        self.assertIn("Last status       : Online", text)

        args = argparse.Namespace(mode=None, json=True)
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            code = cli._cmd_status(args)
        self.assertEqual(code, 0)
        parsed = json.loads(stdout.getvalue())
        expected_code, expected = cli._status_payload("", self.config_file)
        self.assertEqual(expected_code, 0)
        self.assertEqual(parsed, expected)

        # Missing config: JSON still emitted and exit code is 1.
        self.config_file.unlink()
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            code = cli._cmd_status(argparse.Namespace(mode=None, json=True))
        self.assertEqual(code, 1)
        parsed = json.loads(stdout.getvalue())
        self.assertFalse(parsed["Installed"])
        self.assertEqual(parsed["ConfigFile"], str(self.config_file))

    # ------------------------------------------------------------------
    # Mode resolution and root checks
    # ------------------------------------------------------------------
    def test_mode_or_config_mode(self):
        self.assertEqual(cli._mode_or_config_mode("full"), "full")
        self.assertEqual(cli._mode_or_config_mode("standard"), "standard")

        # Missing config defaults to standard.
        self.assertEqual(cli._mode_or_config_mode(None), "standard")

        self.write_config(self.config_data("full"))
        self.assertEqual(cli._mode_or_config_mode(None), "full")
        self.assertEqual(cli._mode_or_config_mode(""), "full")
        self.assertEqual(cli._mode_or_config_mode("bogus"), "full")

        self.write_config(self.config_data("standard"))
        self.assertEqual(cli._mode_or_config_mode(None), "standard")

        self.config_file.write_text("not json", encoding="utf-8")
        self.assertEqual(cli._mode_or_config_mode(None), "standard")

        self.write_config(self.config_data("standard", Mode="unknown"))
        self.assertEqual(cli._mode_or_config_mode(None), "standard")

    def test_require_root(self):
        with mock.patch.object(cli.os, "geteuid", return_value=1000):
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    result = cli._require_root("install")
        self.assertEqual(result, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("ERROR: 'install' must be run as root (use sudo).", stderr.getvalue())

        with mock.patch.object(cli.os, "geteuid", return_value=0):
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    result = cli._require_root("uninstall")
        self.assertIsNone(result)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    def test_root_required_commands_are_denied_without_calling_perform(self):
        parser = cli.build_parser()
        with mock.patch.object(cli.os, "geteuid", return_value=1000):
            with mock.patch.object(cli, "perform_install") as perform_install:
                with contextlib.redirect_stderr(io.StringIO()) as stderr:
                    code = cli._cmd_install(parser.parse_args(["install"]))
                self.assertEqual(code, 1)
                perform_install.assert_not_called()
                self.assertIn("must be run as root", stderr.getvalue())

            with mock.patch.object(cli, "perform_uninstall") as perform_uninstall:
                with contextlib.redirect_stderr(io.StringIO()) as stderr:
                    code = cli._cmd_uninstall(parser.parse_args(["uninstall"]))
                self.assertEqual(code, 1)
                perform_uninstall.assert_not_called()
                self.assertIn("must be run as root", stderr.getvalue())

    # ------------------------------------------------------------------
    # Argument mapping / dispatch
    # ------------------------------------------------------------------
    def test_install_args_mapping_and_install_root(self):
        parser = cli.build_parser()
        args = parser.parse_args(
            [
                "install",
                "--mode",
                "full",
                "--user",
                "bob",
                "--ssid",
                "MyWiFi",
                "--profile-name",
                "MyProfile",
                "--portal-url",
                "http://10.0.0.5:8002/login",
                "--poll-minutes",
                "9",
                "--iface",
                "wlan0",
                "--username",
                "alice",
                "--password-stdin",
                "--non-interactive",
                "--keep-credentials",
                "--skip-start",
            ]
        )
        with mock.patch.object(cli.os, "geteuid", return_value=0):
            with mock.patch.object(cli, "perform_install", return_value=0) as perform_install:
                code = cli._cmd_install(args)
        self.assertEqual(code, 0)
        perform_install.assert_called_once()
        opts, paths = perform_install.call_args.args
        self.assertIsInstance(opts, cli.InstallOptions)
        self.assertEqual(opts.mode, "full")
        self.assertEqual(opts.user, "bob")
        self.assertEqual(opts.ssid, "MyWiFi")
        self.assertEqual(opts.profile_name, "MyProfile")
        self.assertEqual(opts.portal_url, "http://10.0.0.5:8002/login")
        self.assertEqual(opts.poll_minutes, 9)
        self.assertEqual(opts.iface, "wlan0")
        self.assertEqual(opts.username, "alice")
        self.assertTrue(opts.password_stdin)
        self.assertTrue(opts.non_interactive)
        self.assertTrue(opts.keep_credentials)
        self.assertTrue(opts.skip_start)
        self.assertIsInstance(paths, cli.InstallPaths)
        self.assertEqual(paths.root, Path(os.environ["NITC_WIFI_INSTALL_ROOT"]))

    def test_install_default_mode_uses_existing_config_or_standard(self):
        with mock.patch.object(cli.os, "geteuid", return_value=0):
            with mock.patch.object(cli, "perform_install", return_value=0) as perform_install:
                self.assertEqual(cli.main(["install"]), 0)
                opts, _paths = perform_install.call_args.args
                self.assertEqual(opts.mode, "standard")

                self.write_config(self.config_data("full"))
                self.assertEqual(cli.main(["install"]), 0)
                opts, _paths = perform_install.call_args.args
                self.assertEqual(opts.mode, "full")

                self.write_config(self.config_data("standard"))
                self.assertEqual(cli.main(["install"]), 0)
                opts, _paths = perform_install.call_args.args
                self.assertEqual(opts.mode, "standard")

    def test_uninstall_args_mapping_and_install_root(self):
        parser = cli.build_parser()
        with mock.patch.object(cli.os, "geteuid", return_value=0):
            with mock.patch.object(cli, "perform_uninstall", return_value=0) as perform_uninstall:
                code = cli._cmd_uninstall(parser.parse_args(["uninstall", "--user", "bob"]))
        self.assertEqual(code, 0)
        perform_uninstall.assert_called_once()
        opts, paths = perform_uninstall.call_args.args
        self.assertIsInstance(opts, cli.UninstallOptions)
        self.assertEqual(opts.user, "bob")
        self.assertIsInstance(paths, cli.InstallPaths)
        self.assertEqual(paths.root, Path(os.environ["NITC_WIFI_INSTALL_ROOT"]))

        with mock.patch.object(cli.os, "geteuid", return_value=0):
            with mock.patch.object(cli, "perform_uninstall", return_value=0) as perform_uninstall:
                code = cli.main(["uninstall"])
        self.assertEqual(code, 0)
        opts, _paths = perform_uninstall.call_args.args
        self.assertIsNone(opts.user)

    def test_run_command_passes_mode_to_runner(self):
        with mock.patch.object(cli, "run", return_value=0) as run_mock:
            self.assertEqual(cli.main(["run", "--mode", "full"]), 0)
            run_mock.assert_called_once_with("full")
            run_mock.reset_mock()
            self.assertEqual(cli.main(["run"]), 0)
            run_mock.assert_called_once_with(None)
            run_mock.reset_mock()
            # Defensive handling when a Namespace bypasses argparse choices.
            self.assertEqual(cli._cmd_run(argparse.Namespace(mode="weird")), 0)
            run_mock.assert_called_once_with(None)

    def test_install_root_from_env_and_main_help(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NITC_WIFI_INSTALL_ROOT", None)
            self.assertEqual(cli._install_root_from_env(), Path("/"))
        with mock.patch.dict(
            os.environ, {"NITC_WIFI_INSTALL_ROOT": "  /tmp/custom-root  "}, clear=False
        ):
            self.assertEqual(cli._install_root_from_env(), Path("/tmp/custom-root"))

        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            code = cli.main([])
        self.assertEqual(code, 0)
        self.assertIn("usage: nitc-wifi", stdout.getvalue())
        self.assertIn("install", stdout.getvalue())

    def test_config_path_env_override_is_used_by_cli_helpers(self):
        self.assertEqual(config_module.config_path(), self.config_file)
        self.assertEqual(cli.config_path(), self.config_file)


if __name__ == "__main__":
    unittest.main()
