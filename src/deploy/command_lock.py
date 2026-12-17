"""Let one command finish before the next one reads what it is about to change.

A command takes its locks before its first read and keeps them until its end. So whatever it has
checked stays true, such as that a host name is free. There are two kinds:

- one for the server, for every command that changes records or files of Apache
- one for each site. `update` takes only this one. It runs programs of the site, which can take
  long or hang, and commands for other sites must not depend on that.

The kernel gives a lock back when the process ends, also after `kill -9`. Programs that deploy
starts do not inherit it, and only root can open the files.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from .command_common import CommonOptions
from .errors import ApacheBusyError
from .notices import (
    SERVER_LOCK,
    STATE_DIRECTORY,
    NoticeBoard,
    NoticeError,
    prepare_directory,
    try_lock,
)
from .output import printable, warn
from .runtime import RunMode
from .signals import Interruption, SignalGuard
from .validation import check_project_name

# A build or a large backup takes minutes. A script must not wait forever.
WAIT_MINUTES = 30
POLL_SECONDS = 0.2
MAX_HOLDER_SIZE = 1000


@contextmanager
def command_lock(
    options: CommonOptions, command: str, site: str | None, *, server: bool = True,
    wait: bool = True,
) -> Generator[None]:
    """Keep other commands away until the end of the block.

    `command` is what was typed after `deploy`. Without `server`, only commands for `site` wait.
    Without `wait`, go on with a warning if another command is at work.
    """
    if site is not None:
        check_project_name(site)  # It becomes the name of a file.
    if options.execution.mode is not RunMode.LIVE or os.geteuid() != 0:
        yield
        return
    paths = []
    if site is not None:
        # Always first, or two commands could wait for each other. The file stays for good:
        # after a removal, two commands could lock two files of the same name.
        paths.append(STATE_DIRECTORY / f"site-{site}.lock")
    if server:
        paths.append(SERVER_LOCK)
    locks: list[int] = []
    try:
        if _take(paths, command, locks, wait=wait) and server:
            # Without the lock, the command that wrote the note may still be at work.
            NoticeBoard().report_killed_command()
        yield
    finally:
        for lock in locks:
            os.close(lock)


@dataclass(frozen=True)
class _Holder:
    """The command that has a lock. Unknown if it could not write this down."""

    command: str | None = None
    process: int | None = None

    def __str__(self) -> str:
        if self.command is None:
            return "another deploy command is at work"
        return f"another deploy command is at work: 'deploy {self.command}'"


def _take(paths: Sequence[Path], command: str, locks: list[int], *, wait: bool) -> bool:
    """Return whether this command has all locks. Without `wait`, or without files, it goes on."""
    deadline = time.monotonic() + WAIT_MINUTES * 60
    signals = SignalGuard()
    signals.install()
    try:
        prepare_directory()
        for path in paths:
            lock = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            locks.append(lock)
            if not _wait_for(lock, command, deadline if wait else None):
                return False
            _write_holder(lock, command)
        return True
    except Interruption as stop:
        stop.explain(["Nothing was changed."])
        raise
    except (OSError, NoticeError) as exc:
        warn(f"deploy cannot keep other deploy commands away while it works: {exc}")
        return False
    finally:
        signals.uninstall()


def _wait_for(lock: int, command: str, deadline: float | None) -> bool:
    """Return whether this command has the lock now. It need not if `deadline` is None."""
    told: _Holder | None = None
    while not try_lock(lock):
        # `show` takes the lock too, but only for a moment. That is not worth a message.
        time.sleep(POLL_SECONDS)
        if try_lock(lock):
            break
        holder = _read_holder(lock)
        if deadline is None:
            warn(
                f"{holder}. 'deploy {command}' does not wait for it, but it may start Apache "
                f"again. When it has finished, run 'deploy {command}' again"
            )
            return False
        if time.monotonic() > deadline:
            look = f"ps -fp {holder.process}" if holder.process else "pgrep -af deploy"
            raise ApacheBusyError(
                f"{holder}. It did not finish within {WAIT_MINUTES} minutes, so this command "
                f"gave up. Nothing was changed. Look at the other one with '{look}'. When it has "
                "finished, run this command again"
            )
        if holder != told:
            warn(
                f"{holder}. This one waits until that one has finished, for at most "
                f"{WAIT_MINUTES} minutes. You can press Ctrl-C: nothing was changed yet"
            )
            told = holder
    return True


def _write_holder(lock: int, command: str) -> None:
    """Tell others who has the lock. The command works without that, too."""
    with suppress(OSError):
        os.ftruncate(lock, 0)
        os.pwrite(lock, json.dumps({"command": command, "process": os.getpid()}).encode(), 0)


def _read_holder(lock: int) -> _Holder:
    try:
        record = json.loads(os.pread(lock, MAX_HOLDER_SIZE, 0))
        return _Holder(printable(str(record["command"])), int(record["process"]))
    except (OSError, ValueError, TypeError, KeyError):
        return _Holder()
