"""Write the files of `export` into the current directory, which another user may control."""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

from .errors import ExportError
from .runtime import ExecutionContext, RunMode

_NEW_FILE_MODE = 0o666  # As for any new file, the umask narrows it.
_NOTHING = "Nothing was exported."


def write_export(
    files: Mapping[str, str], *, context: ExecutionContext, overwrite: bool
) -> dict[str, Path]:
    """Write all files, or none. Return the path of each, also if this is only a preview."""
    current = Path.cwd()
    # A preview refuses what the real run would refuse.
    modes = _check_targets(files, current, None, overwrite=overwrite)
    if context.mode is RunMode.CONFIGTEST:
        assert context.configtest_prefix is not None
        staged = context.stage_path(current)
        with _staged_directory(context.configtest_prefix, staged) as dir_fd:
            if os.path.samestat(os.fstat(dir_fd), os.stat(".")):
                raise ExportError(
                    f"--configtest {context.configtest_prefix} leads to the current directory "
                    f"itself. {_NOTHING} Choose another prefix."
                )
            # Files of an earlier preview may go.
            modes = _check_targets(files, staged, dir_fd, overwrite=True)
            _write(files, staged, dir_fd, modes=modes, replace=True)
        return {name: staged / name for name in files}
    if context.mode is RunMode.LIVE:
        _write(files, current, None, modes=modes, replace=overwrite)
    return {name: Path(name) for name in files}


def _check_targets(
    names: Mapping[str, str], directory: Path, dir_fd: int | None, *, overwrite: bool
) -> dict[str, int]:
    """Refuse targets that are in the way. Return the permissions of those to replace."""
    modes: dict[str, int] = {}
    for name in names:
        try:
            mode = os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            link = "a symbolic link, " if stat.S_ISLNK(mode) else ""
            raise ExportError(
                f"{directory / name} is {link}not a regular file. export never replaces it, "
                f"not even with --overwrite. {_NOTHING} Remove it, or change to another directory."
            )
        modes[name] = mode
    if modes and not overwrite:
        paths = " and ".join(str(directory / name) for name in modes)
        raise ExportError(
            f"{paths} already exist{'s' if len(modes) == 1 else ''}. {_NOTHING} "
            "Add --overwrite to replace existing files, or change to another directory."
        )
    return modes


@contextmanager
def _staged_directory(prefix: Path, staged: Path) -> Generator[int]:
    """Create and open `staged`. A link below the prefix could lead back to the real files."""
    flags = os.O_RDONLY | os.O_DIRECTORY
    path = prefix
    try:
        prefix.mkdir(parents=True, exist_ok=True)
        dir_fd = os.open(prefix, flags)
    except OSError as exc:
        raise ExportError(f"could not open {prefix}: {exc.strerror}. {_NOTHING}") from exc
    try:
        try:
            for part in staged.relative_to(prefix).parts:
                path /= part
                try:
                    os.mkdir(part, dir_fd=dir_fd)
                except FileExistsError:
                    pass
                child = os.open(part, flags | os.O_NOFOLLOW, dir_fd=dir_fd)
                os.close(dir_fd)
                dir_fd = child
        except OSError as exc:
            raise ExportError(
                f"could not use {path} as a directory: {exc.strerror}. {_NOTHING}"
            ) from exc
        yield dir_fd
    finally:
        os.close(dir_fd)


def _write(
    files: Mapping[str, str],
    directory: Path,
    dir_fd: int | None,
    *,
    modes: Mapping[str, int],
    replace: bool,
) -> None:
    # To replace files, write all of them under temporary names first, then rename them.
    written_as = {
        name: f".{name}.{secrets.token_hex(8)}.tmp" if replace else name for name in files
    }
    unfinished: list[str] = []
    replaced: list[str] = []
    name = ""
    try:
        for name, content in files.items():
            # Never wider than a new file: somebody else may have prepared the old one.
            mode = _NEW_FILE_MODE & modes.get(name, _NEW_FILE_MODE)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(written_as[name], flags, mode, dir_fd=dir_fd)
            unfinished.append(written_as[name])
            with open(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(fd)
        if replace:
            for name, temporary in written_as.items():
                # Replaces a link that appeared since the check, and does not follow it.
                os.replace(temporary, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                unfinished.remove(temporary)
                replaced.append(name)
    except BaseException as exc:
        left = _remove(unfinished, dir_fd)
        if not isinstance(exc, OSError):
            raise
        message = f"could not write {directory / name}: {exc.strerror}."
        for done in replaced:
            message += f" But {directory / done} was already written, so the export is incomplete."
        for rest in left:
            message += f" Remove the incomplete file {directory / rest}."
        if not replaced and not left:
            message += f" {_NOTHING}"
        raise ExportError(message) from exc


def _remove(names: list[str], dir_fd: int | None) -> list[str]:
    """Remove files and return those that are still there."""
    left: list[str] = []
    for name in names:
        try:
            os.unlink(name, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        except OSError:
            left.append(name)
    return left
