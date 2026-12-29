"""Tests for the Linux install.sh bootstrap wrapper.

The tests use fake id/python3/curl commands and a local tarball so they never
download from GitHub, touch system paths, or require root.
"""

from __future__ import annotations

import io
import os
import stat
import subprocess
import tarfile
import tempfile
import textwrap
import unittest
from pathlib import Path

LINUX_DIR = Path(__file__).resolve().parents[1]
INSTALL_SCRIPT = LINUX_DIR / "install.sh"


def write_executable(path: Path, content: str) -> None:
    path.write_text(textwrap.dedent(content).lstrip(), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class InstallScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.bin_dir = self.base / "bin"
        self.bin_dir.mkdir()
        self.log_path = self.base / "fake.log"
        self.env = os.environ.copy()
        self.env.pop("PYTHONPATH", None)
        self.env["PATH"] = str(self.bin_dir) + os.pathsep + self.env.get("PATH", "")
        self.env["FAKE_LOG"] = str(self.log_path)

        write_executable(
            self.bin_dir / "id",
            """
            #!/bin/sh
            echo 0
            """,
        )
        write_executable(
            self.bin_dir / "python3",
            """
            #!/bin/sh
            {
                printf 'ARGS:%s\\n' "$*"
                printf 'PYTHONPATH:%s\\n' "$PYTHONPATH"
            } >> "$FAKE_LOG"
            exit "${FAKE_PYTHON_RC:-0}"
            """,
        )

    def make_local_linux_dir(self) -> Path:
        linux_dir = self.base / "linux"
        (linux_dir / "nitc_wifi").mkdir(parents=True)
        (linux_dir / "nitc_wifi" / "__main__.py").write_text("", encoding="utf-8")
        write_executable(linux_dir / "install.sh", INSTALL_SCRIPT.read_text(encoding="utf-8"))
        return linux_dir

    def make_archive(self) -> Path:
        archive = self.base / "repo.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            info = tarfile.TarInfo("auto-nitc-wifi-login-main/linux/nitc_wifi/__main__.py")
            data = b""
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        return archive

    def test_local_install_runs_python_with_local_package(self):
        linux_dir = self.make_local_linux_dir()
        result = subprocess.run(
            ["/bin/sh", str(linux_dir / "install.sh"), "--ssid", "Campus"],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log_path.read_text(encoding="utf-8")
        self.assertIn("ARGS:-m nitc_wifi install --ssid Campus", log)
        self.assertIn(f"PYTHONPATH:{linux_dir}", log)

    def test_local_install_propagates_exit_code(self):
        linux_dir = self.make_local_linux_dir()
        env = dict(self.env, FAKE_PYTHON_RC="7")
        result = subprocess.run(
            ["/bin/sh", str(linux_dir / "install.sh")],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 7)

    def test_piped_install_downloads_extracts_and_cleans_up(self):
        archive = self.make_archive()
        write_executable(
            self.bin_dir / "curl",
            """
            #!/bin/sh
            out=""
            while [ "$#" -gt 0 ]; do
                if [ "$1" = "-o" ]; then
                    out="$2"
                    shift 2
                    continue
                fi
                shift
            done
            [ -n "$out" ] || exit 2
            cp "$FAKE_ARCHIVE" "$out"
            """,
        )
        env = dict(
            self.env,
            FAKE_ARCHIVE=str(archive),
            NITC_WIFI_ARCHIVE_URL="https://example.invalid/repo.tar.gz",
        )
        script = INSTALL_SCRIPT.read_text(encoding="utf-8")
        result = subprocess.run(
            ["/bin/sh", "-s", "--", "--non-interactive", "--user", "alice"],
            input=script,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Downloading NITC WiFi Auto Login from GitHub...", result.stdout)
        log = self.log_path.read_text(encoding="utf-8")
        self.assertIn("ARGS:-m nitc_wifi install --non-interactive --user alice", log)
        pythonpath_line = [line for line in log.splitlines() if line.startswith("PYTHONPATH:")][0]
        pythonpath = Path(pythonpath_line.split(":", 1)[1].split(os.pathsep)[0])
        self.assertTrue(pythonpath.as_posix().endswith("/src/auto-nitc-wifi-login-main/linux"))
        self.assertFalse(pythonpath.exists(), "temporary download was not cleaned up")

    def test_piped_install_cleans_up_after_failure(self):
        archive = self.make_archive()
        write_executable(
            self.bin_dir / "curl",
            """
            #!/bin/sh
            out=""
            while [ "$#" -gt 0 ]; do
                if [ "$1" = "-o" ]; then
                    out="$2"
                    shift 2
                    continue
                fi
                shift
            done
            [ -n "$out" ] || exit 2
            cp "$FAKE_ARCHIVE" "$out"
            """,
        )
        env = dict(
            self.env,
            FAKE_ARCHIVE=str(archive),
            FAKE_PYTHON_RC="9",
            NITC_WIFI_ARCHIVE_URL="https://example.invalid/repo.tar.gz",
        )
        script = INSTALL_SCRIPT.read_text(encoding="utf-8")
        result = subprocess.run(
            ["/bin/sh", "-s", "--", "--non-interactive"],
            input=script,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 9)
        log = self.log_path.read_text(encoding="utf-8")
        pythonpath_line = [line for line in log.splitlines() if line.startswith("PYTHONPATH:")][0]
        pythonpath = Path(pythonpath_line.split(":", 1)[1].split(os.pathsep)[0])
        self.assertFalse(pythonpath.exists(), "temporary download was not cleaned up")

    def test_running_as_non_root_fails(self):
        linux_dir = self.make_local_linux_dir()
        write_executable(
            self.bin_dir / "id",
            """
            #!/bin/sh
            echo 1000
            """,
        )
        result = subprocess.run(
            ["/bin/sh", str(linux_dir / "install.sh")],
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("run the installer as root", result.stderr)


if __name__ == "__main__":
    unittest.main()
