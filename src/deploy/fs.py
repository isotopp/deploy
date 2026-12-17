from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .runtime import ExecutionContext, RunMode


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
        return target
