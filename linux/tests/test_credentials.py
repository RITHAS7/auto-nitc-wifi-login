"""Unit tests for nitc_wifi.credentials using injected runners and temp dirs."""

import json
import stat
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


class SystemdCredsTests(unittest.TestCase):
    def test_store_full_missing_tool_and_incomplete_username(self):
        runner = FakeRunner([])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cred"
            with mock.patch.object(credentials, "command_exists", return_value=False):
                with self.assertRaisesRegex(
                    credentials.CredentialError, "systemd-creds"
                ) as ctx:
                    credentials.store_full_credentials(path, "alice", "pw", runner=runner)
            self.assertIn("Full mode", str(ctx.exception))
            with mock.patch.object(credentials, "command_exists", return_value=True):
                with self.assertRaisesRegex(credentials.CredentialError, "incomplete"):
                    credentials.store_full_credentials(path, "", "pw", runner=runner)
            self.assertFalse(path.exists())
        self.assertEqual(runner.calls, [])

    def test_store_full_auto_success_payload_and_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "credstore"
            path = parent / "nitc-wifi.cred"
            runner = FakeRunner([ok("ENCRYPTED-AUTO\n")])
            with mock.patch.object(credentials, "command_exists", return_value=True):
                credentials.store_full_credentials(path, "alice", "p@ss word", runner=runner)
            self.assertEqual(len(runner.calls), 1)
            argv, kwargs = runner.calls[0]
            self.assertEqual(
                argv,
                [
                    "systemd-creds",
                    "encrypt",
                    f"--name={credentials.CREDENTIAL_NAME}",
                    "--with-key=auto",
                    "-",
                    "-",
                ],
            )
            self.assertEqual(kwargs["timeout"], 30)
            payload = json.loads(kwargs["input_text"])
            self.assertEqual(payload, {"Username": "alice", "Password": "p@ss word"})
            self.assertNotIn("p@ss word", " ".join(argv))
            self.assertEqual(path.read_text(encoding="utf-8"), "ENCRYPTED-AUTO\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o700)

    def test_store_full_handles_binary_ciphertext_from_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cred"
            raw = b"\xff\x00binary-cipher\n"

            class BinaryRunner:
                def __init__(self):
                    self.calls = []

                def __call__(self, argv, **kwargs):
                    self.calls.append((list(argv), dict(kwargs)))
                    return CommandResult(0, raw.decode("latin-1"), "", stdout_bytes=raw)

            runner = BinaryRunner()
            with mock.patch.object(credentials, "command_exists", return_value=True):
                credentials.store_full_credentials(path, "alice", "secret", runner=runner)
            self.assertEqual(len(runner.calls), 1)
            self.assertTrue(runner.calls[0][1].get("binary"))
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_store_full_falls_back_to_host_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cred"
            runner = FakeRunner(
                [fail(stderr="tpm unavailable"), ok("ENCRYPTED-HOST\n")]
            )
            with mock.patch.object(credentials, "command_exists", return_value=True):
                credentials.store_full_credentials(path, "alice", "secret", runner=runner)
            self.assertEqual(len(runner.calls), 2)
            self.assertIn("--with-key=auto", runner.calls[0][0])
            self.assertIn("--with-key=host", runner.calls[1][0])
            self.assertEqual(
                json.loads(runner.calls[0][1]["input_text"]),
                json.loads(runner.calls[1][1]["input_text"]),
            )
            self.assertEqual(path.read_text(encoding="utf-8"), "ENCRYPTED-HOST\n")

        # A zero exit with blank stdout is also treated as failure and falls back.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cred"
            runner = FakeRunner([ok("  \n"), ok("HOST")])
            with mock.patch.object(credentials, "command_exists", return_value=True):
                credentials.store_full_credentials(path, "alice", "secret", runner=runner)
            self.assertEqual(len(runner.calls), 2)
            self.assertEqual(path.read_text(encoding="utf-8"), "HOST")

    def test_store_full_failure_redacts_and_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "cred"
            runner = FakeRunner(
                [
                    fail(stderr="first password=secret-one"),
                    fail(stderr="second password=secret-two"),
                ]
            )
            with mock.patch.object(credentials, "command_exists", return_value=True):
                with self.assertRaises(credentials.CredentialError) as ctx:
                    credentials.store_full_credentials(path, "alice", "secret", runner=runner)
            message = str(ctx.exception)
            self.assertIn("could not encrypt credentials with systemd-creds", message)
            self.assertIn("password=***", message)
            self.assertIn("second", message)
            self.assertNotIn("secret-one", message)
            self.assertNotIn("secret-two", message)
            self.assertFalse(path.exists())
            self.assertFalse(path.parent.exists())

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cred"
            runner = FakeRunner([fail(), fail()])
            with mock.patch.object(credentials, "command_exists", return_value=True):
                with self.assertRaises(credentials.CredentialError) as ctx:
                    credentials.store_full_credentials(path, "alice", "secret", runner=runner)
            self.assertTrue(str(ctx.exception).endswith("."))
            self.assertEqual(str(ctx.exception), "could not encrypt credentials with systemd-creds.")

    def test_store_full_directory_and_write_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "not-a-dir"
            blocker.write_text("x", encoding="utf-8")
            runner = FakeRunner([ok("CIPHER")])
            with mock.patch.object(credentials, "command_exists", return_value=True):
                with self.assertRaisesRegex(
                    credentials.CredentialError, "could not create credential directory"
                ):
                    credentials.store_full_credentials(blocker / "cred", "alice", "pw", runner=runner)

            target_dir = Path(tmp) / "existing-dir"
            target_dir.mkdir()
            runner = FakeRunner([ok("CIPHER")])
            with mock.patch.object(credentials, "command_exists", return_value=True):
                with self.assertRaisesRegex(
                    credentials.CredentialError, "could not write credentials file"
                ):
                    credentials.store_full_credentials(target_dir, "alice", "pw", runner=runner)

    def test_load_full_credentials_success_and_argument_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nitc-wifi.cred"
            path.write_text("ciphertext", encoding="utf-8")
            runner = FakeRunner(
                [ok(json.dumps({"Username": "alice", "Password": "secret"}) + "\n")]
            )
            with mock.patch.object(credentials, "command_exists", return_value=True) as exists:
                username, password = credentials.load_full_credentials(path, runner=runner)
            self.assertEqual((username, password), ("alice", "secret"))
            exists.assert_called_once_with("systemd-creds")
            self.assertEqual(
                runner.calls[0][0],
                [
                    "systemd-creds",
                    "decrypt",
                    f"--name={credentials.CREDENTIAL_NAME}",
                    str(path),
                    "-",
                ],
            )
            self.assertEqual(runner.calls[0][1], {"timeout": 20})

    def test_load_full_credentials_missing_file_and_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.cred"
            runner = FakeRunner([])
            with mock.patch.object(credentials, "command_exists", return_value=False):
                with self.assertRaisesRegex(
                    credentials.CredentialError, "Credentials file not found"
                ):
                    credentials.load_full_credentials(missing, runner=runner)
            self.assertEqual(runner.calls, [])

            existing = Path(tmp) / "existing.cred"
            existing.write_text("cipher", encoding="utf-8")
            with mock.patch.object(credentials, "command_exists", return_value=False):
                with self.assertRaisesRegex(credentials.CredentialError, "systemd-creds"):
                    credentials.load_full_credentials(existing, runner=runner)
            self.assertEqual(runner.calls, [])

    def test_load_full_credentials_decrypt_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cred"
            path.write_text("cipher", encoding="utf-8")
            runner = FakeRunner([fail(stderr="bad key password=topsecret")])
            with mock.patch.object(credentials, "command_exists", return_value=True):
                with self.assertRaises(credentials.CredentialError) as ctx:
                    credentials.load_full_credentials(path, runner=runner)
            message = str(ctx.exception)
            self.assertIn("Could not decrypt credentials file", message)
            self.assertIn("password=***", message)
            self.assertNotIn("topsecret", message)

            runner = FakeRunner([fail()])
            with mock.patch.object(credentials, "command_exists", return_value=True):
                with self.assertRaises(credentials.CredentialError) as ctx:
                    credentials.load_full_credentials(path, runner=runner)
            self.assertEqual(str(ctx.exception), "Could not decrypt credentials file.")

    def test_load_full_credentials_corrupt_and_incomplete_payloads(self):
        cases = [
            ("not json", "invalid JSON"),
            ("[]", "not a JSON object"),
            ('"string"', "not a JSON object"),
            ("123", "not a JSON object"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cred"
            path.write_text("cipher", encoding="utf-8")
            for stdout, expected in cases:
                with self.subTest(stdout=stdout):
                    runner = FakeRunner([ok(stdout)])
                    with mock.patch.object(credentials, "command_exists", return_value=True):
                        with self.assertRaisesRegex(credentials.CredentialError, expected):
                            credentials.load_full_credentials(path, runner=runner)

            incomplete_payloads = [
                {},
                {"Username": "", "Password": "pw"},
                {"Username": None, "Password": "pw"},
                {"Username": "alice"},
                {"Username": "alice", "Password": ""},
                {"Username": "alice", "Password": None},
            ]
            for payload in incomplete_payloads:
                with self.subTest(payload=payload):
                    runner = FakeRunner([ok(json.dumps(payload))])
                    with mock.patch.object(credentials, "command_exists", return_value=True):
                        with self.assertRaisesRegex(
                            credentials.CredentialError, "incomplete"
                        ):
                            credentials.load_full_credentials(path, runner=runner)


class DispatchAndRemovalTests(unittest.TestCase):
    def test_load_credentials_dispatch_full(self):
        runner = FakeRunner([])
        with mock.patch.object(
            credentials, "load_full_credentials", return_value=("u", "p")
        ) as full:
            result = credentials.load_credentials(
                "full", {"Username": "ignored"}, "/tmp/cred", as_user="who", runner=runner
            )
        self.assertEqual(result, ("u", "p"))
        full.assert_called_once_with("/tmp/cred", runner=runner)

    def test_load_credentials_standard(self):
        runner = FakeRunner([ok("pw\n")])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            result = credentials.load_credentials(
                "standard", {"Username": "alice"}, "/tmp/cred", as_user="alice", runner=runner
            )
        self.assertEqual(result, ("alice", "pw"))
        self.assertEqual(runner.calls[0][0][:2], ["secret-tool", "lookup"])
        self.assertEqual(runner.calls[0][1]["as_user"], "alice")

        runner = FakeRunner([])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            with self.assertRaisesRegex(credentials.CredentialError, "incomplete"):
                credentials.load_credentials("standard", {}, "/tmp/cred", runner=runner)
        self.assertEqual(runner.calls, [])

    def test_remove_credentials_full(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cred"
            path.write_text("cipher", encoding="utf-8")
            runner = FakeRunner([])
            credentials.remove_credentials(
                "full", {}, path, target_user="alice", runner=runner
            )
            self.assertFalse(path.exists())
            self.assertEqual(runner.calls, [])
            # Missing file is a no-op.
            credentials.remove_credentials("full", {}, path, runner=runner)
            # Unlink error is surfaced as CredentialError.
            directory = Path(tmp) / "dir"
            directory.mkdir()
            with self.assertRaisesRegex(
                credentials.CredentialError, "could not remove credentials file"
            ):
                credentials.remove_credentials("full", {}, directory, runner=runner)

    def test_remove_credentials_standard(self):
        runner = FakeRunner([])
        with mock.patch.object(credentials, "command_exists", return_value=True):
            credentials.remove_credentials(
                "standard",
                {"Username": "alice"},
                "/tmp/cred",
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
            credentials.remove_credentials("standard", {}, "/tmp/cred", runner=runner)
        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
