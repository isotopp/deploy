"""Save the data of an account before `delete` removes the account.

The account's user controls everything below its home. So root writes the archive to a
directory that only root can change, and reads the home with GNU tar, which follows no
links below the paths it is given. tar runs as root, because files in the home that the
user cannot read must be saved too.
"""

from __future__ import annotations

import os
import pwd
import re
import stat
import time
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from itertools import count
from pathlib import Path

from .errors import BackupError
from .runner import CommandRunner
from .runtime import RunMode, shell_join
from .site_paths import follow_links_of_root

BACKUP_DIRECTORY = Path("/var/backups/deploy")
MAIL_DIRECTORY = Path("/var/spool/mail")
MOUNTS = Path("/proc/self/mountinfo")
# The user manager of systemd ends about ten seconds after the last `sudo`.
PROCESS_WAIT_SECONDS = 20.0
MAX_PROCESSES_SHOWN = 5


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_archive_path(username: str) -> Path:
    """Choose a name that is free. Creating the file still fails if it exists by then."""
    # Without colons, because tar takes a name with one for a file on another host.
    stem = f"{username}-{utc_now():%Y-%m-%dT%H%M%SZ}"
    for number in count(1):
        suffix = "" if number == 1 else f"-{number}"
        path = BACKUP_DIRECTORY / f"{stem}{suffix}.tar.gz"
        if not os.path.lexists(path) and not os.path.lexists(_partial(path)):
            return path
    raise AssertionError


def _partial(archive: Path) -> Path:
    return archive.with_name(f"{archive.name}.partial")


def paths_of_account(homes: Iterable[Path], username: str) -> tuple[Path, ...]:
    """Return what exists of `homes` and the mailbox, without paths inside another one.

    If root has linked a home to another place, both are returned, because tar saves a link as
    a link. A link that the site can have made is returned without its target.
    """
    found: list[Path] = []
    for home in homes:
        home = Path(os.path.normpath(home))
        if not home.is_absolute():
            continue
        directory = follow_links_of_root(home.parent)
        if directory.is_symlink():
            # What comes after a link of the site would be in a place that the site chose.
            found.append(directory)
        elif home.is_symlink():
            found += [home, follow_links_of_root(home)]
        else:
            found.append(home)
    found = [path for path in dict.fromkeys(found) if os.path.lexists(path)]
    mailbox = MAIL_DIRECTORY / username
    if mailbox.is_file() and mailbox.stat().st_size > 0:
        found.append(mailbox)
    return tuple(path for path in found if not any(other in path.parents for other in found))


def users_sharing(paths: Sequence[Path], username: str) -> list[str]:
    """Return other accounts whose home `userdel` would remove with this one."""
    mine = _with_real_paths(paths)
    return [
        user.pw_name
        for user in pwd.getpwall()
        if user.pw_name != username
        and user.pw_dir.startswith("/")
        # As written too: the site may have replaced a home inside its own one with a link.
        and any(
            home.is_relative_to(path)
            for home in _with_real_paths([Path(os.path.normpath(user.pw_dir))])
            for path in mine
        )
    ]


def _with_real_paths(paths: Sequence[Path]) -> list[Path]:
    """Add where links of root lead. A site must not decide what is compared."""
    return [*paths, *(follow_links_of_root(path) for path in paths)]


def removal_hazard(paths: Sequence[Path]) -> str | None:
    """Say why `userdel -r` would destroy more than the home, or the archive itself."""
    if _holds_backups(paths):
        return (
            f"{BACKUP_DIRECTORY}, where deploy keeps backups, is inside the home directory, "
            "so the backup would be removed with it. Move the data to another place yourself"
        )
    mounts = _mounts_below(paths)
    if mounts:
        return (
            f"{', '.join(mounts)} is mounted inside the home directory, and userdel would delete "
            f"the files there. Run this first: umount {shell_join(mounts)}"
        )
    return None


def _holds_backups(paths: Sequence[Path]) -> bool:
    places = (BACKUP_DIRECTORY, BACKUP_DIRECTORY.resolve())
    return any(
        place.is_relative_to(home) for home in _with_real_paths(paths) for place in places
    )


def _mounts_below(paths: Sequence[Path]) -> list[str]:
    try:
        lines = os.fsdecode(MOUNTS.read_bytes()).splitlines()
    except FileNotFoundError:
        return []  # Not Linux, so this is a preview.
    real = [follow_links_of_root(path) for path in paths]
    points = (
        # The kernel writes spaces, tabs, newlines and backslashes as octal codes.
        re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), line.split(" ")[4])
        for line in lines
    )
    return [
        # The message must not let a name control the terminal.
        point if point.isprintable() else repr(point)
        for point in points
        if any(path in Path(point).parents for path in real)
    ]


def prepare_backup_directory() -> None:
    """Create the directory, and refuse one in which somebody else could replace files."""
    try:
        BACKUP_DIRECTORY.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        BACKUP_DIRECTORY.mkdir(mode=0o700, exist_ok=True)
        # root may have linked it to a larger disk.
        real = BACKUP_DIRECTORY.resolve(strict=True)
        for path in (BACKUP_DIRECTORY, *BACKUP_DIRECTORY.parents, real, *real.parents):
            info = path.stat()
            if info.st_uid != 0 or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise BackupError(
                    f"cannot keep a backup in {BACKUP_DIRECTORY}, because others than root can "
                    f"change {path}. If that is a mistake, run: "
                    f"{shell_join(['chown', 'root', str(path)])} && "
                    f"{shell_join(['chmod', 'go-w', str(path)])}"
                )
    except OSError as exc:
        raise BackupError(f"cannot create {BACKUP_DIRECTORY}: {exc}") from exc


def wait_for_processes(username: str) -> None:
    """Make sure that nobody writes to the home any more. `userdel` refuses then, too."""
    uid = pwd.getpwnam(username).pw_uid
    deadline = time.monotonic() + PROCESS_WAIT_SECONDS
    while processes := _processes_of(uid):
        if time.monotonic() >= deadline:
            shown = ", ".join(processes[:MAX_PROCESSES_SHOWN])
            raise BackupError(
                f"programs of {username} still run and could change files during the backup: "
                f"{shown}. Look at them with 'ps -u {username}'. To end them, run: "
                f"loginctl terminate-user {username}; pkill -KILL -u {username}"
            )
        time.sleep(0.2)


def _processes_of(uid: int) -> list[str]:
    found: list[str] = []
    for directory in Path("/proc").iterdir():
        if not directory.name.isdigit():
            continue
        try:
            text = (directory / "status").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue  # It has just ended.
        fields = dict(line.split(":\t", 1) for line in text.splitlines() if ":\t" in line)
        # A zombie (Z) has ended and only waits for its parent.
        if str(uid) in fields.get("Uid", "").split() and not fields["State"].startswith("Z"):
            # The user chooses the name, which must not control the terminal.
            found.append(f"{directory.name} {fields['Name']!r}")
    return found


def write_archive(runner: CommandRunner, paths: Sequence[Path], archive: Path) -> None:
    """Save `paths` in `archive`, or raise BackupError and leave no file.

    Every exit code of tar except 0 is a failure. 1 means that a file changed while tar read
    it, so its copy may be useless.
    """
    live = runner.context.mode is RunMode.LIVE
    partial = _partial(archive)
    runner.note(f"create {partial} for root only (mode 600), if no file of that name exists")
    finished = False
    try:
        # Opened by deploy with O_EXCL, O_NOFOLLOW and mode 600.
        result = runner.run(_tar_command(paths), check=False, stdout_path=partial)
        if result.returncode != 0:
            raise BackupError(
                f"the backup failed: tar ended with exit code {result.returncode}, and its "
                "messages above say why (1 means that a file changed while tar read it)"
            )
        # Read it back, which checks all data against its checksum.
        if runner.run(["gzip", "--test", str(partial)], check=False).returncode != 0:
            raise BackupError("the backup failed: gzip found that the archive is damaged")
        runner.note(f"write {partial} to disk and name it {archive}, which must not exist")
        if live:
            _sync(partial)
            os.link(partial, archive)  # Unlike a rename, this never replaces a file.
            partial.unlink()
            _sync(archive.parent)
        finished = True
    except FileExistsError as exc:
        # Another deploy took the name, so the file is not ours to remove.
        finished = str(exc.filename) == str(partial) and exc.filename2 is None
        raise BackupError(f"the backup failed: {exc}") from exc
    except OSError as exc:
        raise BackupError(f"the backup failed: {exc}") from exc
    finally:
        if live and not finished:
            partial.unlink(missing_ok=True)


def _sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _tar_command(paths: Sequence[Path]) -> list[str]:
    # --sparse: a file with holes must not fill the disk.
    names = [str(path.relative_to("/")) for path in paths]
    return ["tar", "-C", "/", "--sparse", "-czf", "-", "--", *names]


def manual_removal_advice(username: str, paths: Sequence[Path]) -> str:
    """Show how to save and remove an account by hand, by the same rules.

    The lines that start with two spaces can be pasted into a shell of root.
    """
    hazard = removal_hazard(paths)
    if _holds_backups(paths):
        return f"There are no commands for this, because {hazard}."
    first = "" if hazard is None else f"Do not do this yet: {hazard}. "
    directory = BACKUP_DIRECTORY
    commands = [
        f"f={directory}/{username}-$(date -u +%Y-%m-%dT%H%M%SZ).tar.gz",
        f"! ps -u {username}",
        f"install -d -m 0700 {directory}",
        f'(umask 077; set -C; {shell_join(_tar_command(paths))} > "$f.partial")',
        'gzip --test "$f.partial"',
        'mv -n "$f.partial" "$f"',
        f"userdel -r {username}",
    ]
    return (
        f"{first}To remove the account with all its files, stop its programs and run the "
        "following as root. It saves the files first and stops if anything fails, also if a "
        f"program of {username} still runs:\n  " + " &&\n  ".join(commands)
    )
