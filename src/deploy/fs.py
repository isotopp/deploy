from __future__ import annotations

import os
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .errors import FileContentError
from .runtime import ExecutionContext, RunMode


def read_text(path: Path) -> str:
    """Read a file that must be UTF-8 text. An error names the file."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise FileContentError(
            f"{path} is not UTF-8 text. Save it again as UTF-8, or replace it with a good copy."
        ) from exc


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
        if self.context.mode is RunMode.DRY_RUN:
            return target
        target.mkdir(parents=True, exist_ok=True)
        return target

    def write_text(self, path: Path, content: str) -> Path:
        target = self.context.stage_path(path)
        if self.context.mode is RunMode.DRY_RUN:
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        with naming(target):
            target.write_text(content, encoding="utf-8")
        return target

    def replace_text(self, path: Path, content: str) -> Path:
        """Write a whole file in one step, without following a symbolic link at `path`.

        An existing file keeps its permissions. A new one is readable by everybody.
        """
        target = self.context.stage_path(path)
        if self.context.mode is RunMode.DRY_RUN:
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        exists = target.is_file() and not target.is_symlink()
        mode = target.stat().st_mode & 0o777 if exists else 0o644
        with naming(target, always=True):
            self._replace(target, content, mode)
        return target

    def _replace(self, target: Path, content: str, mode: int) -> None:
        fd, name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        temporary = Path(name)
        try:
            with open(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fchmod(fd, mode)
                os.fsync(fd)
            temporary.replace(target)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
