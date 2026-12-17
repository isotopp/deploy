"""Two commands at once: what a command has read and checked stays true until it has finished.

A gate stops the first command at a known place, so no test depends on a lucky moment.
"""

from __future__ import annotations

import json
import os
import pty
import pwd
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

PROJECTS = Path("/etc/projects")
SITES = Path("/etc/httpd/conf.sites.d")
TLS = Path("/etc/httpd/conf.d/ssldomain.conf")
STATE = Path("/var/lib/deploy")
NOTE = STATE / "running.json"
MOTD = Path("/etc/motd.d/deploy-action-needed")
WAITS = "another deploy command is at work"
# Nothing here takes this long. It only keeps a failing test from hanging.
PATIENCE = 60


def wait_until(condition: Callable[[], object]) -> None:
    deadline = time.monotonic() + PATIENCE
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def redirect(name: str, hostname: str | None = None) -> list[str]:
    return [
        "create", "redirect", name, "--hostname", hostname or f"{name}.example.net",
        "--to-hostname", "www.example.net",
    ]  # fmt: skip


def static(name: str, source: Path, hostname: str | None = None) -> list[str]:
    return [
        "create", "static", name, "--hostname", hostname or f"{name}.example.net",
        "--source-type", "local_git", "--source", str(source), "--username", name,
    ]  # fmt: skip


class Gate:
    """A program that tells when it is reached, and goes on only when the test opens the gate."""

    directory = Path("/srv/gate")

    def __init__(self) -> None:
        self.directory.mkdir()
        self.directory.chmod(0o777)  # The program may run as a site's user.
        self.pipe = self.directory / "pipe"
        os.mkfifo(self.pipe)
        self.pipe.chmod(0o666)
        self.program = self.directory / "stop"
        self.program.write_text(
            f"#!/bin/sh\ntouch {self.directory}/reached\nread line < {self.pipe}\n"
        )
        self.program.chmod(0o755)
        self._open: int | None = None

    def wait(self) -> None:
        wait_until((self.directory / "reached").exists)

    def open(self) -> None:
        if self._open is None:
            self._open = os.open(self.pipe, os.O_RDWR)
            os.write(self._open, b"\n" * 100)

    def remove(self) -> None:
        self.open()
        assert self._open is not None
        os.close(self._open)
        shutil.rmtree(self.directory)


@pytest.fixture
def gate(linux_container) -> Iterator[Gate]:
    gate = Gate()
    yield gate
    gate.remove()


@dataclass
class Command:
    process: subprocess.Popen[bytes]
    output: Path
    errors: Path

    def said(self) -> str:
        return self.errors.read_text("utf-8")

    def wait_for(self, words: str) -> None:
        """Wait until the command, which must still run then, has said this."""
        wait_until(lambda: words in self.said() or self.process.poll() is not None)
        assert self.process.poll() is None, self.output.read_text("utf-8") + self.said()

    def finish(self) -> int:
        return self.process.wait(timeout=PATIENCE)


Start = Callable[..., Command]


@pytest.fixture
def start(systemctl, tmp_path: Path) -> Iterator[Start]:
    """Run deploy in the background."""
    commands: list[Command] = []

    def run(*arguments: str) -> Command:
        output, errors = (tmp_path / f"{len(commands)}.{name}" for name in ("out", "err"))
        with output.open("wb") as out, errors.open("wb") as err:
            process = subprocess.Popen(
                [sys.executable, "-m", "deploy.cli", *arguments],
                env={**os.environ, "PATH": f"{systemctl.directory}:{os.environ['PATH']}"},
                stdin=subprocess.DEVNULL, stdout=out, stderr=err, cwd="/", start_new_session=True,
            )  # fmt: skip
        commands.append(Command(process, output, errors))
        return commands[-1]

    yield run
    for command in commands:
        command.process.kill()
        command.process.wait()


@pytest.fixture
def server(apache, deploy_cli) -> Callable[..., subprocess.CompletedProcess[str]]:
    """A bootstrapped server with the site `other`."""
    assert deploy_cli(*redirect("other")).returncode == 0
    return deploy_cli


@pytest.fixture
def blog(server, source_repository) -> Path:
    """The site `blog`, with an account. Return its source."""
    source = source_repository({"index.html": "hello\n"}).path
    result = server(*static("blog", source))
    assert result.returncode == 0, result.stderr
    return source


@pytest.fixture
def slow_source(gate, source_repository) -> Path:
    """A site whose updater stops at the gate."""
    updater = f'[tool.deploy]\nupdater = ["{gate.program}"]\n'
    return source_repository({"pyproject.toml": updater}, "slow").path


@pytest.fixture
def slow_backup(gate, systemctl) -> None:
    program = systemctl.directory / "tar"
    program.write_text(f'#!/bin/sh\n{gate.program}\nexec /usr/bin/tar "$@"\n')
    program.chmod(0o755)


def names_of_the_certificate() -> str:
    return next(line for line in TLS.read_text("utf-8").splitlines() if line.startswith("MDomain"))


def state_of_the_server() -> dict[str, bytes | None]:
    return {
        str(path): path.read_bytes() if path.is_file() else None
        for root in (PROJECTS, Path("/etc/httpd"), Path("/etc/motd.d"))
        for path in root.rglob("*")
    }


# What a command has checked stays true -----------------------------------------------------


def test_two_new_sites_cannot_take_the_same_hostname(server, start, gate, slow_source) -> None:
    first = start(*static("one", slow_source, "same.example.net"))
    gate.wait()

    second = start(*redirect("two", "same.example.net"))
    second.wait_for(WAITS)
    assert "'deploy create static one'" in second.said()
    gate.open()

    assert first.finish() == 0, first.said()
    assert second.finish() == 1
    assert "same.example.net is already used by project one" in second.said()
    assert not (PROJECTS / "two").exists()
    assert "StaticVHost" in (SITES / "same.example.net.conf").read_text("utf-8")


def test_the_same_create_twice(server, start, gate, slow_source) -> None:
    first = start(*static("one", slow_source))
    gate.wait()
    second = start(*static("one", slow_source))
    second.wait_for(WAITS)
    gate.open()

    assert first.finish() == 0, first.said()
    assert second.finish() == 1 and "project one exists already" in second.said()
    assert "userdel" not in second.said()


def test_a_restart_does_not_bring_back_a_site_that_is_being_deleted(
    blog, start, gate, slow_backup
) -> None:
    delete = start("delete", "blog")
    gate.wait()
    assert not (SITES / "blog.example.net.conf").exists()

    restart = start("restart", "blog")
    restart.wait_for(WAITS)
    assert "'deploy delete blog'" in restart.said()
    gate.open()

    assert delete.finish() == 0, delete.said()
    assert restart.finish() == 1 and "project blog does not exist" in restart.said()
    assert not (SITES / "blog.example.net.conf").exists()
    assert not (PROJECTS / "blog").exists()


def test_another_site_does_not_bring_back_the_name_of_a_deleted_one(
    blog, start, gate, slow_backup
) -> None:
    assert "blog.example.net" in names_of_the_certificate()
    delete = start("delete", "blog")
    gate.wait()

    restart = start("restart", "other")
    wait_until(lambda: WAITS in restart.said() or restart.process.poll() is not None)
    gate.open()

    assert delete.finish() == 0 and restart.finish() == 0, delete.said() + restart.said()
    assert "blog.example.net" not in names_of_the_certificate()


def test_a_site_is_not_deleted_while_it_is_updated(
    server, start, gate, slow_source, deploy_cli
) -> None:
    gate.open()
    assert server(*static("slow", slow_source)).returncode == 0
    gate.remove()
    gate.__init__()
    update = start("update", "slow")
    gate.wait()

    delete = start("delete", "slow")
    delete.wait_for(WAITS)
    assert "'deploy update slow'" in delete.said()
    assert Path("/home/slow/checkout").exists()

    # The programs of a site can take long, or hang. Other sites must not depend on them.
    assert WAITS not in deploy_cli("restart", "other").stderr
    assert WAITS not in deploy_cli("update", "other").stderr
    gate.open()

    assert update.finish() == 0 and delete.finish() == 0, update.said() + delete.said()
    assert "slow" not in {user.pw_name for user in pwd.getpwall()}


def test_a_question_does_not_hold_up_others(server, start, systemctl, tmp_path) -> None:
    (tmp_path / "asked").write_text(json.dumps(
        {"type": "custom", "project": "asked", "hostname": "asked.example.net", "config": True}
    ))  # fmt: skip
    (tmp_path / "asked.conf").write_text("# a fragment\n")
    master, terminal = pty.openpty()
    question = subprocess.Popen(
        [sys.executable, "-m", "deploy.cli", "import", "asked"],
        env={**os.environ, "PATH": f"{systemctl.directory}:{os.environ['PATH']}"},
        cwd=tmp_path, stdin=terminal, stdout=subprocess.DEVNULL, stderr=terminal,
    )  # fmt: skip
    os.close(terminal)
    shown = ""
    while "[y/N]" not in shown:
        shown += os.read(master, 65536).decode()

    result = server(*redirect("quick", "asked.example.net"))
    assert result.returncode == 0 and WAITS not in result.stderr, result.stderr

    os.write(master, b"y\n")
    assert question.wait(timeout=PATIENCE) == 1
    assert "already used by project quick" in os.read(master, 65536).decode()
    os.close(master)
    assert not (PROJECTS / "asked").exists() and not (PROJECTS / "asked.conf").exists()


# Who waits, and how it ends ----------------------------------------------------------------


def test_reading_commands_and_previews_do_not_wait(
    server, start, gate, slow_source, tmp_path
) -> None:
    create = start(*static("one", slow_source))
    gate.wait()

    for command in (
        ["show", "other"], ["show", "projects"], ["export", "--overwrite", "other"],
        ["--dry-run", "restart", "other"], ["--dry-run", *redirect("new")],
        ["--configtest", str(tmp_path / "stage"), "delete", "other"],
    ):  # fmt: skip
        result = server(*command, cwd=str(tmp_path))
        assert result.returncode == 0, result.stderr
        assert WAITS not in result.stderr and "ACTION NEEDED" not in result.stderr
    assert create.process.poll() is None


def test_stop_does_not_wait_but_warns(server, start, gate, slow_source, systemctl) -> None:
    create = start(*static("one", slow_source))
    gate.wait()

    result = server("stop", "other")

    assert result.returncode == 0 and systemctl.calls()[-1] == "stop httpd.service"
    assert "'deploy create static one'" in result.stderr
    assert "start Apache again" in result.stderr
    assert "run 'deploy stop other' again" in result.stderr
    assert create.process.poll() is None
    gate.open()
    assert create.finish() == 0
    assert "at work" not in server("stop", "other").stderr


def test_stop_does_not_call_a_running_command_killed(server, start, gate, systemctl) -> None:
    """The command is at work on Apache's files, which is what its note is for."""
    check = systemctl.directory / "apachectl"
    free = gate.directory / "free"
    check.write_text(f"#!/bin/sh\n[ -e {free} ] || {gate.program}\n")
    check.chmod(0o755)
    create = start(*redirect("one"))
    gate.wait()
    free.touch()
    assert NOTE.exists()

    result = server("stop", "other")

    assert result.returncode == 0 and "'deploy create redirect one'" in result.stderr
    assert "ACTION NEEDED" not in result.stderr and not MOTD.exists()
    assert NOTE.exists()
    # So the next command still notices if it is really killed.
    create.process.kill()
    create.finish()
    gate.open()
    assert "was killed" in server("restart", "other").stderr


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
def test_a_lost_connection_during_a_build_is_explained(
    server, start, gate, slow_source, number
) -> None:
    create = start("--json", *static("one", slow_source))
    gate.wait()

    create.process.send_signal(number)

    assert create.finish() == 128 + number, create.said()
    assert "userdel -r one" in create.said()
    error = json.loads(create.output.read_text("utf-8"))["error"]
    assert error["type"] == "interrupted" and "userdel -r one" in " ".join(error["notes"])
    assert not list(Path("/var/tmp").glob("deploy-*"))


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
def test_a_lost_connection_during_an_update_leaves_no_copy_of_the_history(
    server, start, gate, blog, systemctl, number
) -> None:
    # This is how deploy opens the finished copy for the site.
    program = systemctl.directory / "chgrp"
    program.write_text(f'#!/bin/sh\n{gate.program}\nexec /usr/bin/chgrp "$@"\n')
    program.chmod(0o755)
    update = start("update", "blog")
    gate.wait()
    assert list(Path("/var/tmp").glob("deploy-*"))

    update.process.send_signal(number)

    assert update.finish() == 128 + number, update.said()
    assert "stopped by" in update.said()
    assert not list(Path("/var/tmp").glob("deploy-*"))


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_a_signal_ends_the_wait_at_once(server, start, gate, slow_source, number) -> None:
    create = start(*static("one", slow_source))
    gate.wait()
    before = state_of_the_server()
    waiting = start(*redirect("two"))
    waiting.wait_for(WAITS)

    waiting.process.send_signal(number)
    sent = time.monotonic()

    assert waiting.finish() == 128 + number
    assert time.monotonic() - sent < 3
    assert "Nothing was changed" in waiting.said() and "not undone" not in waiting.said()
    assert "ACTION NEEDED" not in waiting.said()
    assert state_of_the_server() == before
    gate.open()
    assert create.finish() == 0, create.said()


def test_a_killed_build_leaves_neither_lock_nor_notice(server, start, gate, slow_source) -> None:
    create = start(*static("one", slow_source))
    gate.wait()
    create.process.kill()
    create.finish()

    # Its updater still stands at the gate, so this also shows that it does not keep the lock.
    result = server("restart", "other")
    assert result.returncode == 0
    assert WAITS not in result.stderr and "ACTION NEEDED" not in result.stderr


def test_programs_of_a_site_neither_get_nor_keep_the_lock(server, gate, source_repository) -> None:
    script = gate.directory / "leave"
    script.write_text(
        "#!/bin/sh\n"
        f"ls -l /proc/$$/fd > {gate.directory}/files\n"
        f"flock --nonblock {STATE}/lock true && touch {gate.directory}/taken\n"
        f"flock --nonblock {STATE}/site-one.lock true && touch {gate.directory}/taken\n"
        f"setsid {gate.program} > /dev/null 2>&1 &\n"
    )
    script.chmod(0o755)
    source = source_repository(
        {"pyproject.toml": f'[tool.deploy]\nupdater = ["{script}"]\n'}, "leaving"
    ).path

    result = server(*static("one", source))
    assert result.returncode == 0, result.stderr
    gate.wait()

    for command in (["restart", "one"], ["update", "one"], ["restart", "other"]):
        result = server(*command)
        assert result.returncode == 0 and WAITS not in result.stderr, result.stderr
    assert str(STATE) not in (gate.directory / "files").read_text("utf-8")
    assert not (gate.directory / "taken").exists()
    for lock in STATE.glob("*lock"):
        assert lock.stat().st_mode & 0o777 == 0o600 and lock.stat().st_uid == 0


def test_a_bad_name_makes_no_file(server) -> None:
    before = sorted(STATE.iterdir())
    result = server("restart", "../../etc/evil")
    assert result.returncode == 1 and "invalid project name" in result.stderr
    assert sorted(STATE.iterdir()) == before and not Path("/etc/evil.lock").exists()
