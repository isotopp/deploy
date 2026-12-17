"""Hand commits from the operator's source tree to the site user.

Git runs programs named in a repository's configuration and hooks. So each side runs
Git only in its own repository: the owner of the source writes a Git bundle, and the
site user clones or pulls from that file.
"""

from __future__ import annotations

import grp
import pwd
import secrets
import signal
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from .command_common import CommonOptions
from .errors import SourceRepositoryError
from .gitops import local_git_source
from .models import GoSiteProject, StaticSiteProject, WsgiSiteProject
from .runner import CommandRunner

# Not /tmp, which is often a small RAM disk.
BUNDLE_PARENT = Path("/var/tmp")
BRANCH_PREFIX = "refs/heads/"

SourceBackedProject = StaticSiteProject | WsgiSiteProject | GoSiteProject


def bundle_path_for(project: SourceBackedProject) -> Path | None:
    """Choose an unpredictable path for this run's bundle, without creating anything."""
    if project.source_type != "local_git":
        return None
    directory = BUNDLE_PARENT / f"deploy-{project.username}-{secrets.token_hex(8)}"
    return directory / "source.bundle"


def read_source_branch(project: SourceBackedProject, options: CommonOptions) -> str | None:
    """Check that the source can be bundled and return its branch; None if it is detached.

    Without live execution nothing is read, and the result describes the branch.
    """
    source = local_git_source(project)
    argv, owner = _source_git(source)
    result = CommandRunner(options.execution).run(
        [*argv, "rev-parse", "--is-shallow-repository", "--symbolic-full-name", "HEAD"],
        username=owner,
        check=False,
        capture=True,
    )
    if result.stdout is None:
        return f"<current branch of {source}>"
    if result.returncode != 0:
        raise SourceRepositoryError(
            f"cannot read a commit from {source}. "
            "Check that it is a Git repository and that you have committed your files."
        )
    shallow, _, head = result.stdout.strip().partition("\n")
    if shallow == "true":
        raise SourceRepositoryError(
            f"{source} holds only part of its history. "
            f"Run 'git fetch --unshallow' in it, then try again."
        )
    return head.removeprefix(BRANCH_PREFIX) if head.startswith(BRANCH_PREFIX) else None


def require_source_branch(project: SourceBackedProject, options: CommonOptions) -> str:
    branch = read_source_branch(project, options)
    if branch is None:
        source = local_git_source(project)
        raise SourceRepositoryError(
            f"{source} has no branch checked out, so later updates would have nothing to "
            "follow. Run 'git switch <branch>' in it, then try again."
        )
    return branch


@contextmanager
def source_bundle(
    project: SourceBackedProject, bundle: Path | None, options: CommonOptions
) -> Generator[None]:
    """Keep a bundle of all branches and tags at `bundle` while the body runs.

    Only root can write to it; only root and the site user's group can read it.
    """
    if bundle is None:
        yield
        return
    runner = CommandRunner(options.execution)
    source = local_git_source(project)
    argv, owner = _source_git(source)
    try:
        # Closed to everybody else until the bundle is complete.
        runner.run(["mkdir", "-m", "0700", str(bundle.parent)])
        # deploy opens the file itself, so the source's owner needs no access to the directory.
        result = runner.run(
            [*argv, "bundle", "create", "-", "--branches", "--tags"],
            username=owner,
            check=False,
            stdout_path=bundle,
        )
        if result.returncode != 0:
            raise SourceRepositoryError(
                f"cannot read the commits of {source}. Git's message above says why."
            )
        paths = [str(bundle.parent), str(bundle)]
        runner.run(["chgrp", _primary_group(project.username), *paths])
        runner.run(["chmod", "u=rwX,g=rX,o=", *paths])
        yield
    finally:
        with _ignore_ctrl_c():
            runner.run(["rm", "-rf", str(bundle.parent)], check=False)


def _source_git(source: Path) -> tuple[list[str], str | None]:
    """Return how to call Git in `source`, and as which user; None means root.

    Whoever can write the source's Git configuration can run programs through it. So Git
    runs as root only if root owns the source, and then Git's own ownership check stays on.
    """
    for path in (source, source / ".git"):
        try:
            uid = path.stat().st_uid
        except OSError:
            continue
        if uid == 0:
            continue
        try:
            owner = pwd.getpwuid(uid).pw_name
        except KeyError as exc:
            raise SourceRepositoryError(
                f"{path} belongs to user id {uid}, which has no account here. "
                "Give it to an existing user first."
            ) from exc
        return ["git", "-c", f"safe.directory={source}", "-C", str(source)], owner
    return ["git", "-C", str(source)], None


def _primary_group(username: str) -> str:
    try:
        return grp.getgrgid(pwd.getpwnam(username).pw_gid).gr_name
    except KeyError:
        # Before a live run has created the account. useradd names the group after it.
        return username


@contextmanager
def _ignore_ctrl_c() -> Generator[None]:
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous_handler = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous_handler)
