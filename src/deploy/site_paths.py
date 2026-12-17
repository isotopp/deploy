"""Tell links that root made from links that a site may have made.

The user of a site can replace everything below a directory that it can change, also with a
link to files of somebody else. Who owns a link proves nothing: a site can move links of root
that older versions left in its checkout. So only the directory that holds the link counts.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

# As many as Linux follows.
MAX_LINKS = 40


def only_root_can_change(directory: Path) -> bool:
    try:
        info = directory.stat()
    except OSError:
        return False
    return info.st_uid == 0 and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def follow_links_of_root(path: Path) -> Path:
    """Follow the links in an absolute path, but stop at the first one that a site can have made.

    The result is that link then, also if more parts of `path` come after it.
    """
    waiting = list(reversed(path.parts[1:]))
    real = Path("/")
    followed = 0
    while waiting:
        part = waiting.pop()
        if part == "..":
            real = real.parent
            continue
        # Also the directories above count: a site can move a directory of root inside its home.
        trusted = all(only_root_can_change(place) for place in (real, *real.parents))
        real /= part
        if not real.is_symlink():
            continue
        if not trusted or followed == MAX_LINKS:
            return real
        followed += 1
        target = Path(os.readlink(real))
        real = Path("/") if target.is_absolute() else real.parent
        waiting += reversed(target.parts[1:] if target.is_absolute() else target.parts)
    return real


def first_directory_of_a_site(path: Path) -> Path | None:
    """Return the first directory on the way to `path`, or `path`, that not only root can change."""
    way = (*reversed(path.parents), path)
    return next((directory for directory in way if not only_root_can_change(directory)), None)
