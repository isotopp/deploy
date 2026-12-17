"""Keep the previous state of files until a command has succeeded, and put it back if it fails."""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


def replace_file(
    target: Path, content: bytes, mode: int, owner: tuple[int, int] | None = None
) -> None:
    """Write a whole file in one step, without following a symbolic link at `target`."""
    fd, name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    temporary = Path(name)
    try:
        with open(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            if owner is not None and os.geteuid() == 0:
                os.fchown(fd, *owner)
            os.fchmod(fd, mode)
            os.fsync(fd)
        temporary.replace(target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class _State:
    """What was at a path. Nothing at all if every field is None."""

    content: bytes | None = None
    mode: int = 0
    owner: tuple[int, int] | None = None
    link: str | None = None


@dataclass
class SavedFiles:
    """Remembers each file before its first change, while `active` is set."""

    active: bool = False
    _states: dict[Path, _State] = field(default_factory=dict)
    _new_directories: list[Path] = field(default_factory=list)

    def remember(self, path: Path) -> None:
        if not self.active or path in self._states:
            return
        try:
            info = path.lstat()
        except FileNotFoundError:
            self._states[path] = _State()
            return
        if stat.S_ISLNK(info.st_mode):
            self._states[path] = _State(link=os.readlink(path))
        elif stat.S_ISREG(info.st_mode):
            self._states[path] = _State(
                path.read_bytes(), stat.S_IMODE(info.st_mode), (info.st_uid, info.st_gid)
            )
        # deploy cannot replace anything else, such as a directory.

    def remember_new_directory(self, path: Path) -> None:
        if self.active:
            self._new_directories.append(path)

    @contextmanager
    def paused(self) -> Generator[None]:
        """Leave out files that must stay if Apache refuses the change, such as a unit."""
        active, self.active = self.active, False
        try:
            yield
        finally:
            self.active = active

    def current(self) -> SavedFiles:
        """Return the state of the same files now."""
        now = SavedFiles(active=True)
        for path in self._states:
            now.remember(path)
        return now

    def restore(self) -> list[str]:
        """Put everything back. Return what did not work, and go on after it."""
        problems = []
        for path, state in self._states.items():
            try:
                _restore(path, state)
            except OSError as exc:
                problems.append(f"deploy could not put back {path}: {exc.strerror}")
        for directory in reversed(self._new_directories):
            try:
                directory.rmdir()
            except OSError:
                pass  # Something else is in it.
        return problems

    def forget(self) -> None:
        self.active = False
        self._states.clear()
        self._new_directories.clear()


def _restore(path: Path, state: _State) -> None:
    if state.link is not None:
        if path.is_symlink() and os.readlink(path) == state.link:
            return
        directory = Path(tempfile.mkdtemp(prefix=f".{path.name}.", dir=path.parent))
        try:
            (directory / path.name).symlink_to(state.link)
            (directory / path.name).replace(path)
        finally:
            directory.rmdir()
    elif state.content is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        replace_file(path, state.content, state.mode, state.owner)
    else:
        path.unlink(missing_ok=True)
