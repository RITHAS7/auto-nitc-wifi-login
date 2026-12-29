"""Unit tests for nitc_wifi.util (stdlib unittest, temp dirs only)."""

import datetime as dt
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LINUX_DIR = Path(__file__).resolve().parents[1]
if str(LINUX_DIR) not in sys.path:
    sys.path.insert(0, str(LINUX_DIR))

from nitc_wifi import util  # noqa: E402


class FakePwEntry:
    def __init__(self, name="alice", uid=1234, gid=1234, pw_dir="/home/alice"):
        self.pw_name = name
        self.pw_uid = uid
        self.pw_gid = gid
        self.pw_dir = pw_dir


class CommandResultTests(unittest.TestCase):
    def test_ok_and_output(self):
        self.assertTrue(util.CommandResult(0, "out", "").ok)
        self.assertFalse(util.CommandResult(1, "out", "").ok)
        self.assertEqual(util.CommandResult(0, "a\n", "").output, "a")
        self.assertEqual(util.CommandResult(0, "a", "b").output, "a\nb")
        self.assertEqual(util.CommandResult(0, "", "b").output, "b")
        self.assertEqual(util.CommandResult(0, "", "").output, "")


class RedactionTests(unittest.TestCase):
    def test_none_and_whitespace_collapse(self):
        self.assertEqual(util.redact_text(None), "")
        self.assertEqual(util.redact_text("a\r\nb\tc   d"), "a b c d")

    def test_password_fields_are_masked_case_insensitively(self):
        text = (
            "url?password=secret&x=1 passwd=one pwd=two auth_pass=three "
            "PASSWORD=FOUR Password=five"
        )
        out = util.redact_text(text)
        for secret in ("secret", "one", "two", "three", "FOUR", "five"):
            self.assertNotIn(secret, out)
        self.assertIn("password=***", out)
        self.assertIn("passwd=***", out)
        self.assertIn("x=1", out)
        self.assertEqual(util.redact_text("password=abc&x=1"), "password=***&x=1")

    def test_truncation(self):
        out = util.redact_text("x" * 400)
        self.assertEqual(len(out), 303)
        self.assertTrue(out.endswith("..."))
        self.assertEqual(util.redact_text("x" * 300), "x" * 300)


class TimestampTests(unittest.TestCase):
    def test_now_utc_iso_format(self):
        stamp = util.now_utc_iso()
        self.assertTrue(stamp.endswith("Z"))
        parsed = util.parse_timestamp(stamp)
        self.assertIsNotNone(parsed)
        self.assertIsNotNone(parsed.tzinfo)

    def test_parse_timestamp_variants(self):
        parsed = util.parse_timestamp("2024-01-02T03:04:05.123456Z")
        self.assertEqual(
            parsed,
            dt.datetime(2024, 1, 2, 3, 4, 5, 123456, tzinfo=dt.timezone.utc),
        )
        parsed = util.parse_timestamp("2024-01-02T03:04:05+05:30")
        self.assertEqual(parsed.tzinfo, dt.timezone.utc)
        self.assertEqual(parsed.hour, 21)
        self.assertEqual(parsed.minute, 34)
        # Naive timestamps are treated as UTC.
        self.assertEqual(
            util.parse_timestamp("2024-01-02T03:04:05"),
            dt.datetime(2024, 1, 2, 3, 4, 5, tzinfo=dt.timezone.utc),
        )
        # Older Windows state files with 7 fractional digits.
        parsed = util.parse_timestamp("2024-01-02T03:04:05.1234567Z")
        self.assertEqual(parsed.microsecond, 123456)
        parsed = util.parse_timestamp("2024-01-02T03:04:05.1234567+02:00")
        self.assertEqual(parsed.hour, 1)
        self.assertEqual(parsed.microsecond, 123456)

    def test_parse_timestamp_invalid(self):
        for value in (None, "", "   ", "not-a-date", "2024-13-40T99:99:99Z"):
            self.assertIsNone(util.parse_timestamp(value), value)

    def test_is_recent_timestamp(self):
        now = dt.datetime.now(dt.timezone.utc)
        self.assertTrue(util.is_recent_timestamp(now.isoformat(), 5))
        old = now - dt.timedelta(minutes=10)
        self.assertFalse(util.is_recent_timestamp(old.isoformat(), 5))
        future = now + dt.timedelta(minutes=1)
        self.assertFalse(util.is_recent_timestamp(future.isoformat(), 5))
        self.assertFalse(util.is_recent_timestamp("garbage", 5))
        self.assertFalse(util.is_recent_timestamp(None, 5))


class StateTests(unittest.TestCase):
    def test_new_state_has_all_keys_none(self):
        state = util.new_state()
        self.assertEqual(set(state), set(util.STATE_KEYS))
        self.assertTrue(all(v is None for v in state.values()))

    def test_read_state_missing_blank_invalid_and_non_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            self.assertEqual(util.read_state(missing), util.new_state())
            self.assertEqual(util.read_state(None), util.new_state())
            for content in ("", "   \n", "{bad json", "[]", '"str"', "123"):
                path = Path(tmp) / "state.json"
                path.write_text(content, encoding="utf-8")
                self.assertEqual(util.read_state(path), util.new_state(), content)

    def test_read_state_filters_converts_and_skips_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            payload = {
                "LastStatus": "Online",
                "LastSsid": "",
                "LearnedPortalUrl": "http://portal.local/login",
                "LastErrorKey": 42,
                "LastErrorLoggedAt": None,
                "Unknown": "ignored",
            }
            path.write_text(json.dumps(payload), encoding="utf-8")
            state = util.read_state(path)
            self.assertEqual(state["LastStatus"], "Online")
            self.assertIsNone(state["LastSsid"])
            self.assertEqual(state["LearnedPortalUrl"], "http://portal.local/login")
            self.assertEqual(state["LastErrorKey"], "42")
            self.assertIsNone(state["LastErrorLoggedAt"])
            self.assertNotIn("Unknown", state)

    def test_save_state_roundtrip_mode_and_filtering(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "state.json"
            state = {
                "LastStatus": "Waiting",
                "LastSsid": "Campus",
                "Extra": "must not be persisted",
            }
            util.save_state(path, state)
            self.assertTrue(path.exists())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(set(raw), set(util.STATE_KEYS))
            self.assertEqual(raw["LastStatus"], "Waiting")
            self.assertEqual(raw["LastSsid"], "Campus")
            self.assertNotIn("Extra", raw)
            self.assertIsNotNone(raw["UpdatedAt"])
            self.assertIsNotNone(state["UpdatedAt"])
            self.assertEqual(util.read_state(path)["LastStatus"], "Waiting")
            # None path/state are ignored.
            util.save_state(None, state)
            util.save_state(path, None)

    def test_clear_error_and_set_status_helpers(self):
        state = util.new_state()
        state["LastErrorKey"] = "key"
        state["LastErrorLoggedAt"] = util.now_utc_iso()
        util.clear_error_state(state)
        self.assertIsNone(state["LastErrorKey"])
        self.assertIsNone(state["LastErrorLoggedAt"])
        util.clear_error_state(None)
        util.set_run_status(state, "Online", "Campus")
        self.assertEqual(state["LastStatus"], "Online")
        self.assertEqual(state["LastSsid"], "Campus")
        util.set_run_status(state, "Waiting", "")
        self.assertEqual(state["LastStatus"], "Waiting")
        self.assertIsNone(state["LastSsid"])
        util.set_run_status(None, "x", "y")


class AtomicWriteTests(unittest.TestCase):
    def test_creates_parent_writes_content_and_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a" / "b" / "file.txt"
            util.atomic_write(target, "hello\nworld\n", mode=0o600)
            self.assertEqual(target.read_text(encoding="utf-8"), "hello\nworld\n")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            leftover = [p.name for p in target.parent.iterdir() if p.name != target.name]
            self.assertEqual(leftover, [])

    def test_overwrites_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "file.txt"
            target.write_text("old", encoding="utf-8")
            util.atomic_write(target, "new")
            self.assertEqual(target.read_text(encoding="utf-8"), "new")

    def test_failure_cleans_temp_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "file.txt"
            with mock.patch.object(util.os, "replace", side_effect=OSError("boom")):
                with self.assertRaises(OSError):
                    util.atomic_write(target, "data")
            self.assertEqual(list(Path(tmp).iterdir()), [])


class LogTests(unittest.TestCase):
    def test_write_log_format_and_newline_stripping(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "logs" / "app.log"
            util.write_log(log, "warn", "line1\nline2\r\nline3")
            text = log.read_text(encoding="utf-8")
            self.assertRegex(
                text, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[WARN\] line1 line2 line3\n$"
            )
            util.write_log(log, "info", None)
            self.assertIn("[INFO] \n", log.read_text(encoding="utf-8"))

    def test_write_log_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "app.log"
            log.write_text("x" * 50, encoding="utf-8")
            util.write_log(log, "ERROR", "new message", max_bytes=20)
            old = Path(str(log) + ".old")
            self.assertTrue(old.exists())
            self.assertEqual(old.read_text(encoding="utf-8"), "x" * 50)
            self.assertIn("new message", log.read_text(encoding="utf-8"))
            # A second rotation replaces the previous .old file.
            log.write_text("y" * 50, encoding="utf-8")
            util.write_log(log, "ERROR", "second", max_bytes=20)
            self.assertEqual(old.read_text(encoding="utf-8"), "y" * 50)
            self.assertIn("second", log.read_text(encoding="utf-8"))

    def test_write_log_swallows_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "as-dir"
            directory.mkdir()
            # Must not raise.
            util.write_log(directory, "INFO", "cannot write")

    def test_write_dedup_log_rate_limiting(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "app.log"
            state = util.new_state()
            self.assertTrue(util.write_dedup_log(log, state, "WARN", "first", "err-key", 15))
            self.assertEqual(state["LastErrorKey"], "err-key")
            self.assertIsNotNone(state["LastErrorLoggedAt"])
            first_text = log.read_text(encoding="utf-8")
            self.assertEqual(first_text.count("first"), 1)
            # Same key inside the window is suppressed.
            self.assertFalse(util.write_dedup_log(log, state, "WARN", "second", "err-key", 15))
            self.assertEqual(log.read_text(encoding="utf-8"), first_text)
            # A different key writes again.
            self.assertTrue(util.write_dedup_log(log, state, "WARN", "other", "other-key", 15))
            self.assertEqual(state["LastErrorKey"], "other-key")
            # An old timestamp allows the same key again.
            state["LastErrorKey"] = "old-key"
            state["LastErrorLoggedAt"] = (
                dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=30)
            ).strftime(util.UTC_FORMAT)
            self.assertTrue(util.write_dedup_log(log, state, "WARN", "again", "old-key", 15))
            self.assertIn("again", log.read_text(encoding="utf-8"))
            # No error key always writes and does not update state.
            state_before = dict(state)
            self.assertTrue(util.write_dedup_log(log, state, "INFO", "always", None, 15))
            self.assertEqual(state, state_before)
            # State/log may be None.
            self.assertTrue(util.write_dedup_log(None, None, "INFO", "no-file", None, 15))


class UrlHelperTests(unittest.TestCase):
    def test_is_valid_http_url(self):
        for url in (
            "http://example.com",
            "https://example.com/path?q=1#frag",
            "HTTP://Example.com:8080/a",
            "http://127.0.0.1:1/",
            "http://[::1]/",
        ):
            self.assertTrue(util.is_valid_http_url(url), url)
        for url in (
            None,
            "",
            "   ",
            "ftp://example.com",
            "javascript:alert(1)",
            "//example.com/path",
            "http://",
            "http:///path",
            "http://exa mple.com",
            "http://example.com:bad/",
            "http://example.com:99999/",
            "example.com",
        ):
            self.assertFalse(util.is_valid_http_url(url), url)

    def test_get_url_host(self):
        self.assertEqual(util.get_url_host("https://Example.COM:8443/path"), "example.com")
        self.assertEqual(util.get_url_host("http://127.0.0.1/login"), "127.0.0.1")
        for value in (None, "", "ftp://example.com", "not a url", "http://"):
            self.assertIsNone(util.get_url_host(value), value)

    def test_url_without_query(self):
        self.assertEqual(
            util.url_without_query("https://portal.example/login?user=a&password=b#x"),
            "https://portal.example/login",
        )
        self.assertEqual(util.url_without_query("http://host:8080"), "http://host:8080/")
        self.assertEqual(util.url_without_query("http://host/?a=1"), "http://host/")


class TextHelperTests(unittest.TestCase):
    def test_split_lines_and_join_nonempty(self):
        self.assertEqual(util.split_lines("a\r\nb\nc\rd"), ["a", "b", "c", "d"])
        self.assertEqual(util.split_lines(""), [])
        self.assertIsInstance(util.split_lines(None), list)
        self.assertEqual(util.join_nonempty(["a", "", "b", None]), "a b")
        self.assertEqual(util.join_nonempty(["a", "", "b"], sep=","), "a,b")
        self.assertEqual(util.join_nonempty([]), "")


class EnvironmentAndUserTests(unittest.TestCase):
    def test_current_username(self):
        entry = FakePwEntry(name="alice")
        with mock.patch.object(util.pwd, "getpwuid", return_value=entry):
            self.assertEqual(util.current_username(), "alice")
        with mock.patch.object(util.pwd, "getpwuid", side_effect=KeyError):
            with mock.patch.dict(os.environ, {"USER": "envuser"}, clear=True):
                self.assertEqual(util.current_username(), "envuser")

    def test_user_home(self):
        entry = FakePwEntry(pw_dir="/home/alice")
        with mock.patch.object(util.pwd, "getpwnam", return_value=entry):
            self.assertEqual(util.user_home("alice"), "/home/alice")
        with mock.patch.object(util.pwd, "getpwnam", side_effect=KeyError):
            with mock.patch.object(util.Path, "home", return_value=Path("/fallback")):
                self.assertEqual(util.user_home("nobody"), "/fallback")
        with mock.patch.object(util.Path, "home", return_value=Path("/fallback")):
            self.assertEqual(util.user_home(), "/fallback")

    def test_build_user_env_known_user_with_runtime_bus(self):
        entry = FakePwEntry(name="alice", uid=4321, pw_dir="/home/alice")

        def isdir(path):
            return path == "/run/user/4321"

        def exists(path):
            return path in ("/run/user/4321", "/run/user/4321/bus")

        with mock.patch.object(util.pwd, "getpwnam", return_value=entry), mock.patch.object(
            util.os.path, "isdir", side_effect=isdir
        ), mock.patch.object(util.os.path, "exists", side_effect=exists):
            env = util.build_user_env("alice", {"PATH": "/usr/bin", "HOME": "/wrong"})
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertEqual(env["HOME"], "/home/alice")
        self.assertEqual(env["USER"], "alice")
        self.assertEqual(env["LOGNAME"], "alice")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/4321")
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/4321/bus")

    def test_build_user_env_known_user_without_runtime_or_bus(self):
        entry = FakePwEntry(name="alice", uid=4321, pw_dir="/home/alice")
        with mock.patch.object(util.pwd, "getpwnam", return_value=entry), mock.patch.object(
            util.os.path, "isdir", return_value=False
        ), mock.patch.object(util.os.path, "exists", return_value=False):
            env = util.build_user_env("alice", {})
        self.assertEqual(env["HOME"], "/home/alice")
        self.assertNotIn("XDG_RUNTIME_DIR", env)
        self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", env)

    def test_build_user_env_unknown_user_and_no_user(self):
        with mock.patch.object(util.pwd, "getpwnam", side_effect=KeyError), mock.patch.object(
            util.os.path, "isdir", return_value=False
        ), mock.patch.object(util.os.path, "exists", return_value=False):
            self.assertEqual(util.build_user_env("ghost", {"A": "B"}), {"A": "B"})
        with mock.patch.object(util.os, "geteuid", return_value=777), mock.patch.object(
            util.os.path, "isdir", side_effect=lambda p: p == "/run/user/777"
        ), mock.patch.object(
            util.os.path, "exists", side_effect=lambda p: p == "/run/user/777/bus"
        ):
            env = util.build_user_env(None, {"A": "B"})
            self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/777")
            self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/777/bus")
            env2 = util.build_user_env(
                None,
                {
                    "XDG_RUNTIME_DIR": "/custom",
                    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/custom/bus",
                },
            )
            self.assertEqual(env2["XDG_RUNTIME_DIR"], "/custom")
            self.assertEqual(env2["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/custom/bus")


class CommandTests(unittest.TestCase):
    def test_command_exists_in_temp_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "fakecmd"
            exe.write_text("#!/bin/sh\n", encoding="utf-8")
            # Not executable yet.
            self.assertFalse(util.command_exists("fakecmd", {"PATH": tmp}))
            exe.chmod(0o755)
            self.assertTrue(util.command_exists("fakecmd", {"PATH": tmp}))
            self.assertFalse(util.command_exists("missingcmd", {"PATH": tmp}))
            # Directories are not commands.
            directory = Path(tmp) / "dir"
            directory.mkdir()
            self.assertFalse(util.command_exists("dir", {"PATH": tmp}))

    def test_run_command_stdout_stderr_and_returncode(self):
        result = util.run_command(
            [
                sys.executable,
                "-c",
                "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)",
            ],
            timeout=10,
        )
        self.assertEqual(result.returncode, 3)
        self.assertTrue(result.ok is False)
        self.assertEqual(result.stdout.strip(), "out")
        self.assertEqual(result.stderr.strip(), "err")

    def test_run_command_input_text(self):
        result = util.run_command(
            [sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read())"],
            input_text="secret input\n",
            timeout=10,
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.stdout, "secret input\n")

    def test_run_command_binary_preserves_raw_stdout_and_input(self):
        result = util.run_command(
            [
                sys.executable,
                "-c",
                "import sys; data=sys.stdin.buffer.read(); sys.stdout.buffer.write(b'\\xff\\x00\\xfe'+data)",
            ],
            input_text="payload",
            binary=True,
            timeout=10,
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.stdout_bytes, b"\xff\x00\xfepayload")
        self.assertEqual(result.stdout, result.stdout_bytes.decode("latin-1"))

    def test_atomic_write_bytes_and_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "blob.bin"
            util.atomic_write_bytes(target, b"\x00\xffraw", mode=0o600)
            self.assertEqual(target.read_bytes(), b"\x00\xffraw")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            self.assertEqual(list(Path(tmp).iterdir()), [target])

    def test_run_command_missing_executable(self):
        result = util.run_command(["definitely-not-a-real-command-xyz"], timeout=5)
        self.assertEqual(result.returncode, 127)
        self.assertIn("Command not found", result.stderr)

    def test_run_command_timeout(self):
        result = util.run_command(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            timeout=0.2,
        )
        self.assertEqual(result.returncode, 124)
        self.assertEqual(result.stderr, "Command timed out.")

    def test_run_command_cwd_and_custom_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = util.run_command(
                [
                    sys.executable,
                    "-c",
                    "import os; print(os.getcwd()); print(os.environ.get('NITC_TEST_VAR'))",
                ],
                env={"PATH": os.environ.get("PATH", ""), "NITC_TEST_VAR": "hello"},
                cwd=tmp,
                timeout=10,
            )
            self.assertTrue(result.ok)
            lines = result.stdout.splitlines()
            self.assertEqual(Path(lines[0]).resolve(), Path(tmp).resolve())
            self.assertEqual(lines[1], "hello")

    def test_run_command_as_user_builds_user_env(self):
        username = util.current_username()
        result = util.run_command(
            [sys.executable, "-c", "import os; print(os.environ.get('USER', ''))"],
            as_user=username,
            timeout=10,
        )
        self.assertTrue(result.ok)
        if username:
            self.assertEqual(result.stdout.strip(), username)

    def test_run_command_ignores_shell_metacharacters(self):
        result = util.run_command(
            [sys.executable, "-c", "import sys; print(sys.argv[1])", "a; echo hacked"],
            timeout=10,
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.stdout.strip(), "a; echo hacked")


if __name__ == "__main__":
    unittest.main()
