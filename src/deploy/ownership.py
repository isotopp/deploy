"""Give root-owned files in a checkout back to the site user.

Up to 1.0.5, root pulled in checkouts and left files that the site user cannot change.
The site user controls every path in the checkout and may rename or replace anything while
this runs. So no decision rests on a path: each file is opened once, without following
links, then checked and changed through that descriptor.

An inode changes hands only if the site user could already have replaced it with an equal
copy of their own: anyone may read it, it has no second name, and it was reached through
directories that the site user owns or may read. The change therefore gives them nothing new.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

# Not defined on macOS, where deploy only previews.
_O_PATH = getattr(os, "O_PATH", 0)
_READ_AND_SEARCH = stat.S_IROTH | stat.S_IXOTH


def return_root_owned_files(home: Path, project_dir: str, uid: int, gid: int) -> list[Path]:
    """Change owners below the checkout and return the private root-owned paths left alone.

    Does nothing if a part of `project_dir` is a symlink or the checkout is not the site user's.
    """
    left_alone: list[Path] = []
    with _open(str(home), None, follow=True) as home_fd:
        _enter(home_fd, Path(project_dir).parts, home, uid, gid, left_alone)
    return left_alone


def _enter(
    parent: int, parts: tuple[str, ...], path: Path, uid: int, gid: int, left_alone: list[Path]
) -> None:
    if parts:
        try:
            with _open(parts[0], parent) as fd:
                _enter(fd, parts[1:], path / parts[0], uid, gid, left_alone)
        except (FileNotFoundError, NotADirectoryError):
            pass
        return
    info = os.fstat(parent)
    if stat.S_ISDIR(info.st_mode) and info.st_uid == uid:
        _return_children(parent, _mount_id(parent), path, uid, gid, left_alone)


def _return_children(
    directory: int, mount: str, path: Path, uid: int, gid: int, left_alone: list[Path]
) -> None:
    with _open(".", directory, flags=os.O_RDONLY | os.O_DIRECTORY) as readable:
        names = os.listdir(readable)
    for name in names:
        try:
            with _open(name, directory) as fd:
                _return_entry(fd, mount, path / name, uid, gid, left_alone)
        except FileNotFoundError:
            continue


def _return_entry(
    fd: int, mount: str, path: Path, uid: int, gid: int, left_alone: list[Path]
) -> None:
    info = os.fstat(fd)
    is_directory = stat.S_ISDIR(info.st_mode)
    if info.st_uid == 0:
        if _mount_id(fd) != mount:
            return
        if is_directory:
            public = info.st_mode & _READ_AND_SEARCH == _READ_AND_SEARCH
        elif stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            if info.st_nlink != 1:
                return
            public = bool(info.st_mode & stat.S_IROTH)
        else:
            return
        if not public:
            left_alone.append(path)
            return
        # This link leads to the opened inode itself, whatever its path says by now.
        os.chown(f"/proc/self/fd/{fd}", uid, gid)
    elif info.st_uid != uid or (is_directory and _mount_id(fd) != mount):
        return
    if is_directory:
        _return_children(fd, mount, path, uid, gid, left_alone)


@contextmanager
def _open(
    name: str, directory: int | None, *, follow: bool = False, flags: int = _O_PATH
) -> Generator[int]:
    if not follow:
        flags |= os.O_NOFOLLOW
    fd = os.open(name, flags | os.O_CLOEXEC, dir_fd=directory)
    try:
        yield fd
    finally:
        os.close(fd)


def _mount_id(fd: int) -> str:
    """Tell bind mounts apart: their files have another name outside the checkout."""
    for line in Path(f"/proc/self/fdinfo/{fd}").read_text(encoding="ascii").splitlines():
        if line.startswith("mnt_id:"):
            return line
    raise OSError(f"no mount id for file descriptor {fd}")
