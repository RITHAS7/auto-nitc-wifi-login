"""Unit tests for nitc_wifi.credentials using injected runners and temp dirs."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LINUX_DIR = Path(__file__).resolve().parents[1]
if str(LINUX_DIR) not in sys.path:
    sys.path.insert(0, str(LINUX_DIR))

from nitc_wifi import credentials  # noqa: E402
from nitc_wifi.util import CommandResult  # noqa: E402


class FakeRunner:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs)))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def ok(stdout=""):
    return CommandResult(0, stdout, "")


def fail(stderr="", stdout="", returncode=1):
    return CommandResult(returncode, stdout, stderr)


class SecretToolTests(unittest.TestCase):
    def test_trim_secret_output(self):
        self.assertEqual(credentials._trim_secret_output("secret\n"), "secret")
        self.assertEqual(credentials._trim_secret_output("secret\r\n"), "secret")
        self.assertEqual(credentials._trim_secret_output("secret\r"), "secret")
        self.assertEqual(credentials._trim_secret_output("secret"), "secret")
        self.assertEqual(credentials._trim_secret_output("secret\n\n"), "secret\n")

    def test_load_standard_password_argument_shape_and_trimming(self):
        runner = FakeRunner([ok("my-secret\n")])
        with mock.patch.object(credentials, "command_exists", return_value=True) as exists:
            password = credentials.load_standard_password(
                "alice", as_user="alice", runner=runner
            )
        self.assertEqual(password, "my-secret")
        exists.assert_called_once_with("secret-tool")
        self.assertEqual(
            runner.calls[0][0],
            [
                "secret-tool",
                "lookup",
                "service",
                credentials.SECRET_SERVICE,
                credentials.SECRET_ATTRIBUTE,
                "alice",
            ],
        )
        self.assertEqual(runner.calls[0][1], {"timeout": 10, "as_user": "alice"})
        self.assertNotIn("my-secret", " ".join(runner.calls[0][0]))

        with mock.patch.object(credentials, "command_exists", return_value=True):
            runner = FakeRunner([ok("crlf-secret\r\n")])
            self.assertEqual(
                credentials.load_standard_password("bob", runner=runner), "crlf-secret"
            )

    def test_load_standard_password_empty_and_incomplete(self):
        with mock.patch.object(credentials, "command_exists", return_value=True):
            runner = FakeRunner([ok("\n")])
            with self.assertRaisesRegex(credentials.CredentialError, "empty"):
                credentials.load_standard_password("alice", runner=runner)
        runner = FakeRunner([])
        with mock.patch.object(credentials, "command_exists", return_value=True) as exists:
            with self.assertRaisesRegex(credentials.CredentialError, "incomplete"):
                credentials.load_standard_password("", runner=runner)
        exists.assert_not_called()
        self.assertEqual(runner.calls, [])

    def test_load_standard_password_missing_secret_tool(self):
        runner = FakeRunner([])
        with mock.patch.object(credentials, "command_exists", return_value=False):
            with self.assertRaisesRegex(credentials.CredentialError, "libsecret-tools"):
                credentials.load_standard_password("alice", runner=runner)
        self.assertEqual(runner.calls, [])

    def test_load_standard_password_failure_detail_redaction(self):
        runner = FakeRunner([fail(stderr="keyring locked password=topsecret\n")])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            with self.assertRaises(credentials.CredentialError) as ctx:
                credentials.load_standard_password("alice", runner=runner)
        message = str(ctx.exception)
        self.assertIn("desktop keyring", message)
        self.assertIn(credentials.SECRET_SERVICE, message)
        self.assertIn("alice", message)
        self.assertIn("password=***", message)
        self.assertIn("keyring locked", message)
        self.assertNotIn("topsecret", message)

        # Falls back to stdout when stderr is empty, and redacts it.
        runner = FakeRunner([fail(stdout="lookup failed password=hidden")])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            with self.assertRaises(credentials.CredentialError) as ctx:
                credentials.load_standard_password("alice", runner=runner)
        message = str(ctx.exception)
        self.assertIn("password=***", message)
        self.assertNotIn("hidden", message)

        # No detail gets a sensible default message.
        runner = FakeRunner([fail()])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            with self.assertRaises(credentials.CredentialError) as ctx:
                credentials.load_standard_password("alice", runner=runner)
        self.assertIn("no matching entry in the desktop keyring", str(ctx.exception))

    def test_store_standard_password_stdin_not_argv(self):
        password = "p@ss word\nwith newline"
        runner = FakeRunner([ok()])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            credentials.store_standard_password(
                "alice", password, as_user="alice", runner=runner
            )
        self.assertEqual(
            runner.calls[0][0],
            [
                "secret-tool",
                "store",
                f"--label={credentials.SECRET_LABEL}",
                "service",
                credentials.SECRET_SERVICE,
                credentials.SECRET_ATTRIBUTE,
                "alice",
            ],
        )
        self.assertEqual(runner.calls[0][1]["input_text"], password)
        self.assertEqual(runner.calls[0][1]["timeout"], 15)
        self.assertEqual(runner.calls[0][1]["as_user"], "alice")
        self.assertNotIn(password, " ".join(runner.calls[0][0]))

    def test_store_standard_password_missing_tool_and_incomplete(self):
        runner = FakeRunner([])
        with mock.patch.object(credentials, "command_exists", return_value=False):
            with self.assertRaisesRegex(credentials.CredentialError, "libsecret-tools"):
                credentials.store_standard_password("alice", "pw", runner=runner)
        self.assertEqual(runner.calls, [])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            with self.assertRaisesRegex(credentials.CredentialError, "incomplete"):
                credentials.store_standard_password("", "pw", runner=runner)

    def test_store_standard_password_failure_mentions_keyring_and_redacts(self):
        for result in (fail(stderr="password=topsecret denied"), fail()):
            runner = FakeRunner([result])
            with mock.patch.object(credentials, "command_exists", return_value=True):
                with self.assertRaises(credentials.CredentialError) as ctx:
                    credentials.store_standard_password("alice", "topsecret", runner=runner)
            message = str(ctx.exception)
            self.assertIn("desktop keyring", message)
            self.assertIn("libsecret-tools", message)
            self.assertNotIn("password=topsecret", message)
            if result.stderr:
                self.assertIn("password=***", message)

    def test_clear_standard_password(self):
        runner = FakeRunner([])
        with mock.patch.object(credentials, "command_exists", return_value=False):
            credentials.clear_standard_password("alice", runner=runner)
        self.assertEqual(runner.calls, [])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            credentials.clear_standard_password("", runner=runner)
        self.assertEqual(runner.calls, [])

        runner = FakeRunner([fail(stderr="nothing to clear")])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            credentials.clear_standard_password(
                "alice", as_user="alice", runner=runner
            )
        self.assertEqual(
            runner.calls[0][0],
            [
                "secret-tool",
                "clear",
                "service",
                credentials.SECRET_SERVICE,
                credentials.SECRET_ATTRIBUTE,
                "alice",
            ],
        )
        self.assertEqual(runner.calls[0][1], {"timeout": 10, "as_user": "alice"})

        runner = FakeRunner([OSError("boom")])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            credentials.clear_standard_password("alice", runner=runner)
        self.assertEqual(len(runner.calls), 1)


class DispatchAndRemovalTests(unittest.TestCase):
    def test_load_credentials(self):
        runner = FakeRunner([ok("pw\n")])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            result = credentials.load_credentials(
                {"Username": "alice"}, as_user="alice", runner=runner
            )
        self.assertEqual(result, ("alice", "pw"))
        self.assertEqual(runner.calls[0][0][:2], ["secret-tool", "lookup"])
        self.assertEqual(runner.calls[0][1]["as_user"], "alice")

        runner = FakeRunner([])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            with self.assertRaisesRegex(credentials.CredentialError, "incomplete"):
                credentials.load_credentials({}, runner=runner)
        self.assertEqual(runner.calls, [])

    def test_remove_credentials(self):
        runner = FakeRunner([])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            credentials.remove_credentials(
                {"Username": "alice"},
                target_user="alice",
                runner=runner,
            )
        self.assertEqual(
            runner.calls[0][0],
            [
                "secret-tool",
                "clear",
                "service",
                credentials.SECRET_SERVICE,
                credentials.SECRET_ATTRIBUTE,
                "alice",
            ],
        )
        self.assertEqual(runner.calls[0][1]["as_user"], "alice")

        runner = FakeRunner([])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            credentials.remove_credentials({}, runner=runner)
        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
