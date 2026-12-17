"""`deploy logs` run against harmless stand-ins for `tail` and `journalctl`."""

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

from deploy.cli import main
from deploy.errors import ProjectValidationError
from deploy.runner import CommandRunner
from deploy.runtime import ExecutionContext, RunMode

FOLLOW = "exec /bin/sleep 60"
IGNORE_SIGNALS = "trap '' INT TERM"

ERROR_LOG = "/var/log/httpd/error-site.example.net.log"
ACCESS_LOG = "/var/log/httpd/access-site.example.net.log"
TAIL_ARGS = ["-F", ERROR_LOG, ACCESS_LOG]
JOURNAL_ARGS = ["--no-pager", "-u", "site.service", "-f"]


@pytest.fixture
def stubs(tmp_path: Path) -> Path:
    directory = tmp_path / "bin"
    directory.mkdir()
    return directory


def write_stub(stubs: Path, name: str, *, before: str = ":", then: str = FOLLOW) -> None:
    """Create a program that records its arguments and process id, then runs `then`."""
    stub = stubs / name
    stub.write_text(
        f"#!/bin/sh\n{before}\n"
        'printf "%s\\n" "$@" > "$0.args"\necho $$ > "$0.pid"\n'
        f"{then}\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)


def write_project(tmp_path: Path, project_type: str, hostname: str = "site.example.net") -> Path:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    record = {
        "type": project_type,
        "project": "site",
        "hostname": hostname,
        "source_type": "git",
        "source": "git@github.com:example/site.git",
        "username": "site",
        "projectdir": "checkout",
        "home": "/home/site",
    }
    if project_type == "go_site":
        record["port"] = 3001
    (project_dir / "site").write_text(json.dumps(record), encoding="utf-8")
    return project_dir


@contextmanager
def running_logs(project_dir: Path, stubs: Path) -> Generator[subprocess.Popen[str]]:
    deploy = str(Path(sys.executable).with_name("deploy"))
    # A session of its own lets the test signal the whole group, like a terminal
    # does, and remove leftovers if an assertion fails.
    process = subprocess.Popen(
        [deploy, "--project-dir", str(project_dir), "logs", "site"],
        env={**os.environ, "PATH": str(stubs)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        yield process
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        process.wait()


def wait_for_start(stubs: Path, *names: str) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        pid_files = [stubs / f"{name}.pid" for name in names]
        if all(path.exists() and path.read_text().endswith("\n") for path in pid_files):
            return
        time.sleep(0.02)
    raise AssertionError(f"not all of {names} started")


def finish(process: subprocess.Popen[str]) -> tuple[str, str]:
    # The stand-ins inherit these pipes, so this times out if one is left behind.
    return process.communicate(timeout=10)


def received_args(stubs: Path, name: str) -> list[str]:
    return (stubs / f"{name}.args").read_text(encoding="utf-8").splitlines()


def assert_gone(stubs: Path, *names: str) -> None:
    for name in names:
        with pytest.raises(ProcessLookupError):
            os.kill(int((stubs / f"{name}.pid").read_text()), 0)


@pytest.mark.parametrize("project_type", ["go_site", "static_site"])
@pytest.mark.parametrize("send_signal", [os.kill, os.killpg], ids=["deploy-only", "terminal"])
def test_ctrl_c_stops_all_followers_cleanly(tmp_path, stubs, project_type, send_signal) -> None:
    expected = {"tail": TAIL_ARGS}
    if project_type == "go_site":
        expected["journalctl"] = JOURNAL_ARGS
    write_stub(stubs, "tail")
    write_stub(stubs, "journalctl")

    with running_logs(write_project(tmp_path, project_type), stubs) as process:
        wait_for_start(stubs, *expected)
        assert process.poll() is None
        send_signal(process.pid, signal.SIGINT)
        _, stderr = finish(process)

    assert process.returncode == 0
    assert stderr == ""
    assert {path.stem: received_args(stubs, path.stem) for path in stubs.glob("*.args")} == expected
    assert_gone(stubs, *expected)


def test_repeated_ctrl_c_still_stops_stubborn_followers(tmp_path, stubs) -> None:
    write_stub(stubs, "tail", before=IGNORE_SIGNALS)
    write_stub(stubs, "journalctl", before=IGNORE_SIGNALS)

    with running_logs(write_project(tmp_path, "go_site"), stubs) as process:
        wait_for_start(stubs, "tail", "journalctl")
        os.killpg(process.pid, signal.SIGINT)
        time.sleep(0.5)
        os.killpg(process.pid, signal.SIGINT)
        _, stderr = finish(process)

    assert process.returncode == 0
    assert stderr == ""
    assert_gone(stubs, "tail", "journalctl")


@pytest.mark.parametrize("missing", ["tail", "journalctl"])
def test_missing_program_leaves_nothing_running(tmp_path, stubs, missing) -> None:
    write_stub(stubs, "journalctl" if missing == "tail" else "tail")

    with running_logs(write_project(tmp_path, "go_site"), stubs) as process:
        _, stderr = finish(process)

    assert process.returncode != 0
    assert f"could not start command: {missing} " in stderr


@pytest.mark.parametrize("failing,other", [("tail", "journalctl"), ("journalctl", "tail")])
def test_failed_follower_stops_the_other(tmp_path, stubs, failing, other) -> None:
    write_stub(stubs, failing, then="exit 3")
    write_stub(stubs, other)

    with running_logs(write_project(tmp_path, "go_site"), stubs) as process:
        _, stderr = finish(process)

    assert process.returncode != 0
    assert f"command failed with exit code 3: {failing} " in stderr


def test_dry_run_starts_nothing(tmp_path, stubs, monkeypatch) -> None:
    write_stub(stubs, "tail", then="exit 0")
    write_stub(stubs, "journalctl", then="exit 0")
    monkeypatch.setenv("PATH", str(stubs))
    project_dir = write_project(tmp_path, "go_site")

    assert main(["--dry-run", "--project-dir", str(project_dir), "logs", "site"]) == 0

    assert list(stubs.glob("*.pid")) == []


def test_hostname_cannot_add_a_command(tmp_path) -> None:
    # The hostname from finding SR-06.
    hostname = "h;touch /tmp/x;"
    prefix = tmp_path / "staging"
    project_dir = write_project(tmp_path, "go_site", hostname)

    try:
        main(["--configtest", str(prefix), "--project-dir", str(project_dir), "logs", "site"])
    except ProjectValidationError:
        # Refusing the record outright is also safe. The next test covers the
        # runner with the same value, whether or not records are validated.
        assert not (prefix / "cmdlog.sh").exists()
        return

    lines = (prefix / "cmdlog.sh").read_text(encoding="utf-8").splitlines()
    assert [shlex.split(line) for line in lines[3:]] == [
        [
            "tail",
            "-F",
            f"/var/log/httpd/error-{hostname}.log",
            f"/var/log/httpd/access-{hostname}.log",
        ],
        ["journalctl", *JOURNAL_ARGS],
    ]


def test_followers_receive_shell_characters_unchanged(tmp_path, stubs, monkeypatch) -> None:
    write_stub(stubs, "tail", then="exit 0")
    monkeypatch.setenv("PATH", str(stubs))
    marker = tmp_path / "marker"
    hostile = f"h;touch {marker}; $(touch {marker})"

    CommandRunner(ExecutionContext(mode=RunMode.LIVE)).follow([["tail", "-F", hostile]])

    assert received_args(stubs, "tail") == ["-F", hostile]
    assert not marker.exists()
