"""A terminal that has gone, as after a lost connection, must not stop a command halfway."""

from __future__ import annotations

import json
import os
import pty
import shutil
import subprocess
import sys
from collections.abc import Generator
from contextlib import suppress
from pathlib import Path

import pytest

from deploy.runner import CommandRunner
from deploy.runtime import ExecutionContext, RunMode

SITE = {
    "type": "static_site", "project": "blog", "hostname": "blog.example.net", "username": "blog",
    "home": "/home/blog", "project_dir": "checkout", "source_type": "git",
    "source": "https://blog:MARKER@git.example.net/blog.git",
}  # fmt: skip


@pytest.fixture
def lost_terminal() -> Generator[int]:
    """A terminal where every write fails."""
    master, terminal = pty.openpty()
    os.close(master)
    yield terminal
    os.close(terminal)


@pytest.mark.parametrize("command", ["restart", "update", "delete"])
@pytest.mark.parametrize("lost", ["stdout", "stderr"])
def test_a_lost_terminal_does_not_stop_a_command_halfway(
    tmp_path: Path, lost_terminal: int, command: str, lost: str
) -> None:
    projects, stage = tmp_path / "projects", tmp_path / "stage"
    projects.mkdir()
    (tmp_path / "sites").mkdir()
    (projects / "blog").write_text(json.dumps(SITE), encoding="utf-8")

    def commands_with(stdout: int, stderr: int) -> str:
        shutil.rmtree(stage, ignore_errors=True)
        subprocess.run(
            [
                sys.executable, "-P", "-W", "ignore::RuntimeWarning", "-m", "deploy.cli",
                "--verbose", "--configtest", str(stage), "--project-dir", str(projects),
                "--apache-sites-dir", str(tmp_path / "sites"),
                "--apache-tls-config", str(tmp_path / "ssldomain.conf"), command, "blog",
            ],
            check=False, timeout=60, stdout=stdout, stderr=stderr,
        )  # fmt: skip
        # The name of a backup has the time and random characters.
        log = (stage / "cmdlog.sh").read_text("utf-8")
        return "\n".join(line for line in log.splitlines() if "/var/backups/deploy" not in line)

    nowhere = subprocess.DEVNULL
    streams = (lost_terminal, nowhere) if lost == "stdout" else (nowhere, lost_terminal)
    assert commands_with(*streams) == commands_with(nowhere, nowhere)


def test_a_lost_terminal_does_not_stop_a_program_whose_errors_are_filtered(
    monkeypatch, lost_terminal: int
) -> None:
    runner = CommandRunner(ExecutionContext(RunMode.LIVE))
    # What is left is written again at the end, which fails too.
    with suppress(OSError), open(os.dup(lost_terminal), "w", encoding="utf-8") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        # More than fits into a pipe that nobody reads.
        result = runner.run(
            ["sh", "-c", "yes progress | head -n 50000 >&2"], check=False, hide_in_errors=True
        )
        monkeypatch.undo()
    assert result.returncode == 0
