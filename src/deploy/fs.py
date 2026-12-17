from __future__ import annotations

import errno
import os
import stat
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .errors import FileContentError
from .runtime import ExecutionContext, RunMode
from .saved_files import replace_file


def read_text(path: Path) -> str:
    """Read a file that must be UTF-8 text. An error names the file."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise FileContentError(
            f"{path} is not UTF-8 text. Save it again as UTF-8, or replace it with a good copy."
        ) from exc


def read_untrusted(path: Path | str, max_size: int, *, dir_fd: int | None = None) -> bytes:
    """Read a regular file at a place where somebody else may have put anything.

    Raise OSError for everything else, such as a link, and for a file above `max_size`.
    """
    # Without O_NONBLOCK, a pipe at this path would block forever.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    with open(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        content = handle.read(max_size + 1)
    if len(content) > max_size:
        raise OSError(errno.EFBIG, "too large", str(path))
    return content


@contextmanager
def naming(path: Path, *, always: bool = False) -> Generator[None]:
    """Let an OSError name `path`. Python leaves the name out if a disk is full.

    `always` replaces another name, such as that of a temporary file.
    """
    try:
        yield
    except OSError as exc:
        if always or exc.filename is None:
            exc.filename, exc.filename2 = str(path), None
        raise


@dataclass
class FileSystem:
    context: ExecutionContext

    def mkdir(self, path: Path) -> Path:
        target = self.context.stage_path(path)
        if self.context.mode is not RunMode.DRY_RUN:
            self._create_directory(target)
        return target

    def replace_text(self, path: Path, content: str, *, new_mode: int = 0o644) -> Path:
        """Write a whole file in one step, without following a symbolic link at `path`.

        An existing file keeps its owner and permissions. A new one is readable by everybody,
        unless `new_mode` says otherwise.
        """
        target = self.context.stage_path(path)
        if self.context.mode is RunMode.DRY_RUN:
            return target
        self._create_directory(target.parent)
        with naming(target, always=True):
            self._remember(target)
            if target.exists() and not target.is_file():
                raise FileExistsError(errno.EEXIST, "not a normal file", str(target))
            mode, owner = new_mode, None
            if target.is_file() and not target.is_symlink():
                info = target.stat()
                mode, owner = info.st_mode & 0o777, (info.st_uid, info.st_gid)
            replace_file(target, content.encode("utf-8"), mode, owner)
        return target

    def remove(self, path: Path) -> Path:
        """Remove a file. It is no error if there is none."""
        target = self.context.stage_path(path)
        if self.context.mode is not RunMode.DRY_RUN:
            self._remember(target)
            target.unlink(missing_ok=True)
        return target

    def _remember(self, target: Path) -> None:
        if self.context.mode is RunMode.LIVE:
            self.context.saved_files.remember(target)

    def _create_directory(self, directory: Path) -> None:
        missing = [path for path in (directory, *directory.parents) if not path.exists()]
        directory.mkdir(parents=True, exist_ok=True)
        for path in reversed(missing):
            self.context.saved_files.remember_new_directory(path)
