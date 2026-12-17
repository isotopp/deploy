"""Checks for imported project files, which may have been written by somebody else."""

from __future__ import annotations

import pwd
import re
import sys
from dataclasses import replace
from pathlib import Path

from .command_common import CommonOptions, source_backed_home
from .errors import ImportPreflightError
from .models import CustomProject, DeployProject, GoSiteProject, StaticSiteProject, WsgiSiteProject
from .runtime import RunMode
from .source_backed import ensure_adoptable_source_backed_target

SourceBackedProject = StaticSiteProject | WsgiSiteProject | GoSiteProject

LOGIN_DEFS = Path("/etc/login.defs")
# The second is the account in the Apache configuration that `bootstrap-apache` writes.
_SYSTEM_ACCOUNTS = frozenset({"root", "apache"})


def _normal_user_range() -> tuple[int, int]:
    limits = {"UID_MIN": 1000, "UID_MAX": 60000}
    try:
        text = LOGIN_DEFS.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for key, value in re.findall(r"^[ \t]*(UID_MIN|UID_MAX)[ \t]+([0-9]+)", text, re.MULTILINE):
        limits[key] = int(value)
    return limits["UID_MIN"], limits["UID_MAX"]


def _refuse_system_account(username: str, *, live: bool) -> None:
    if username in _SYSTEM_ACCOUNTS:
        raise ImportPreflightError(
            f"{username} is a system account and cannot own a site. "
            "Change username in the import file to a normal user."
        )
    if not live:
        return
    try:
        uid = pwd.getpwnam(username).pw_uid
    except KeyError:
        return  # ensure_adoptable_source_backed_target reports missing accounts.
    lowest, highest = _normal_user_range()
    if uid == 0 or not lowest <= uid <= highest:
        raise ImportPreflightError(
            f"{username} is a system account and cannot own a site: its user ID {uid} is outside "
            f"the range for normal users on this host, {lowest} to {highest}. "
            "Change username in the import file to a normal user."
        )


def check_imported_project(
    project: DeployProject, existing: DeployProject | None, options: CommonOptions
) -> tuple[DeployProject, list[str]]:
    """Return the project to store, with its home and ownership flags settled, and warnings."""
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return project, []
    if project.source_type == "local_git" and not project.source.startswith("/"):
        raise ImportPreflightError(
            f"project {project.name}: source {project.source!r} is not a full path, so it is "
            "unclear which Git tree it means. Write the full path, which starts with '/', "
            "into the import file."
        )
    live = options.execution.mode is RunMode.LIVE
    _refuse_system_account(project.username, live=live)
    # An absolute project_dir is valid only without a home, so this also refuses that.
    project = replace(
        project,
        home=str(source_backed_home(project)),
        managed_user=False,
        managed_checkout=False,
    )
    ensure_adoptable_source_backed_target(project, options)

    warnings: list[str] = []
    if not live:
        warnings.append(
            f"not checked in this mode: that {project.username} is a normal user with home "
            f"{project.home}, and that {project.project_dir} exists there"
        )
    if not isinstance(existing, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return project, warnings
    if _location(existing) == _location(project):
        return replace(
            project,
            managed_user=existing.managed_user,
            managed_checkout=existing.managed_checkout,
        ), warnings
    # The flags vouch for the account and directory that deploy created. Carrying them over to
    # others would let delete remove a foreign account or leave data out of the backup.
    if existing.managed_user or existing.managed_checkout:
        warnings.append(
            f"project {project.name} used {_describe(existing)} and now uses "
            f"{_describe(project)}; it is no longer marked as managed by deploy, "
            "so delete will leave both accounts and their files alone"
        )
    return project, warnings


def _location(project: SourceBackedProject) -> tuple[str, Path, Path]:
    home = source_backed_home(project) or Path()
    return project.username, home, home / project.project_dir


def _describe(project: SourceBackedProject) -> str:
    username, _, checkout = _location(project)
    return f"account {username} with {checkout}"


def read_fragment(path: Path, project: DeployProject) -> str | None:
    """Read the fragment beside an import file once, so that what is shown is what is installed."""
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        content = None
    except UnicodeDecodeError as exc:
        raise ImportPreflightError(f"fragment file {path} is not UTF-8 text") from exc
    if isinstance(project, CustomProject):
        if content is None:
            raise ImportPreflightError(f"custom project import requires fragment file {path}")
    elif content is not None:
        raise ImportPreflightError(
            f"a {project.project_type} project does not use a fragment, but there is a file "
            f"{path} beside the import file. Find out why it is there, then move it away."
        )
    return content


def confirm_fragment(path: Path, content: str, *, accepted: bool, json_output: bool) -> bool:
    """Show a fragment and return whether the operator accepts it."""
    _show_fragment(path, content)
    if accepted:
        return True
    if json_output or not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise ImportPreflightError(
            f"{path} needs your approval. Read it, then import again with --accept-fragment, "
            "or run import in a terminal without --json. Nothing was changed."
        )
    print("Import this fragment? [y/N] ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip().lower() in {"y", "yes"}:
        return True
    print("Import cancelled. Nothing was changed.", file=sys.stderr)
    return False


def _show_fragment(path: Path, content: str) -> None:
    lines = content.removesuffix("\n").split("\n")
    shown = [_printable(line) for line in lines]
    source = _printable(str(path.resolve()))
    print(f"Apache fragment {source}, lines: {len(lines)}", file=sys.stderr)
    for number, line in enumerate(shown, start=1):
        print(f"{number:>5} | {line}", file=sys.stderr)
    if shown != lines:
        print(
            "Tabs are shown as spaces. Control characters and letters outside plain English, "
            "such as umlauts, are shown as codes that start with \\x, \\u or \\U.",
            file=sys.stderr,
        )
    print(
        "This text becomes part of the Apache configuration. It can do anything on this server, "
        "including running programs as root.\n"
        "Import it only if you understand every line.",
        file=sys.stderr,
    )


def _printable(text: str) -> str:
    """Escape what a terminal would obey, hide or draw as another character."""
    return "".join(
        character if " " <= character <= "~" else ascii(character)[1:-1]
        for character in text.replace("\t", "    ")
    )
