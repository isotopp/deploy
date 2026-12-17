"""Fedora's logrotate with the file that `bootstrap-apache --all` writes."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

LOGS = Path("/var/log/httpd")
OLD_LOGS = LOGS / "OLD"
UPGRADE = Path(__file__).parents[2] / "docs/06-upgrading-from-1.0.5.md"


@pytest.fixture(autouse=True)
def logs(linux_container):
    shutil.rmtree(OLD_LOGS, ignore_errors=True)
    (LOGS / "access-www.example.org.log").write_text("a visitor\n")
    yield
    shutil.rmtree(OLD_LOGS, ignore_errors=True)
    (LOGS / "access-www.example.org.log").unlink(missing_ok=True)


def rotate(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["logrotate", "--force", "--state", tmp_path / "state", "/etc/logrotate.d/httpd"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip


def documented_check() -> str:
    [command] = re.findall(r"`(logrotate --debug [^`]*)`", UPGRADE.read_text("utf-8"))
    return subprocess.run(
        ["bash", "-c", command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    ).stdout


def assert_rotated(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, result.stderr
    [old] = OLD_LOGS.glob("access-www.example.org.log-*")
    assert old.read_text() == "a visitor\n"
    assert (LOGS / "access-www.example.org.log").read_text() == ""
    # Addresses of visitors. The directory of the logs is closed, too.
    assert OLD_LOGS.stat().st_mode & 0o077 == 0


def test_se05_logs_are_rotated_after_a_complete_bootstrap(apache, deploy_cli, tmp_path) -> None:
    result = deploy_cli("bootstrap-apache", "--all")
    assert result.returncode == 0, result.stderr
    assert_rotated(rotate(tmp_path))


def test_se05_the_documented_command_repairs_an_older_server(apache, deploy_cli, tmp_path) -> None:
    assert deploy_cli("bootstrap-apache", "--all").returncode == 0
    file = Path("/etc/logrotate.d/httpd")
    file.write_text(re.sub(r"(?m)^ *createolddir.*\n", "", file.read_text()))
    assert rotate(tmp_path).returncode != 0
    assert "error:" in documented_check()

    [command] = re.findall(r"(?m)^(mkdir .*/var/log/httpd/OLD)$", UPGRADE.read_text("utf-8"))
    subprocess.run(["bash", "-ec", command], check=True)
    assert "error:" not in documented_check()

    assert_rotated(rotate(tmp_path))
