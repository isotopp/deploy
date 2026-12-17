"""Checks for imported project files, which may have been written by somebody else."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

from .command_common import CommonOptions, source_backed_home
from .errors import ImportPreflightError
from .models import (
    SITE_OPTIONS,
    CustomProject,
    DeployProject,
    GoSiteProject,
    StaticSiteProject,
    WsgiSiteProject,
)
from .output import printable
from .runtime import RunMode
from .service_units import UnitOwner, check_existing_unit, missing_unit_warning
from .source_backed import ensure_adoptable_source_backed_target, managed_user_gecos
from .systemd import go_site_service_unit_name
from .validation import check_new_source

# What visitors get if a record has one of the SITE_OPTIONS.
PUBLISHED = {
    "directory_listing": "visitors can list every directory of the site without an index.html",
    "allow_dotfiles": "visitors can ask the application for hidden addresses, such as /.env",
}

SourceBackedProject = StaticSiteProject | WsgiSiteProject | GoSiteProject


def check_imported_project(
    project: DeployProject, existing: DeployProject | None, options: CommonOptions
) -> tuple[DeployProject, list[str]]:
    """Return the project to store, with its home and ownership flags settled, and warnings."""
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return project, []
    check_new_source(project.name, project.source)
    if project.source_type == "local_git" and not project.source.startswith("/"):
        raise ImportPreflightError(
            f"project {project.name}: source {project.source!r} is not a full path, so it is "
            "unclear which Git tree it means. Write the full path, which starts with '/', "
            "into the import file."
        )
    live = options.execution.mode is RunMode.LIVE
    # An absolute project_dir is valid only without a home, so this also refuses that.
    project = replace(
        project,
        home=str(source_backed_home(project)),
        managed_user=False,
        managed_checkout=False,
    )
    ensure_adoptable_source_backed_target(project, options)

    warnings = _published_by_options(project, existing)
    if isinstance(project, GoSiteProject):
        warnings.extend(_check_service(project, existing, options))
    if not live:
        warnings.append(
            f"not checked in this mode: that {project.username} is a normal user with home "
            f"{project.home}, and that {project.project_dir} exists there"
        )
    if not isinstance(existing, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return project, warnings
    if _location(existing) == _location(project):
        if existing.managed_user and existing.hostname != project.hostname:
            warnings.append(
                f"the account {project.username} is still marked as the owner of "
                f"{existing.hostname}, so delete would leave it alone. Correct that with: "
                f"usermod -c '{managed_user_gecos(project.hostname)}' {project.username}"
            )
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


def _published_by_options(project: DeployProject, existing: DeployProject | None) -> list[str]:
    """Name settings that publish more than the default, unless the site has them already."""
    return [
        f"the file turns on {option}, so {PUBLISHED[option]}. If you do not want that, remove "
        f'"{option}" from the file and run \'deploy import {project.name}\' again'
        for option in SITE_OPTIONS
        if getattr(project, option, False) and not getattr(existing, option, False)
    ]


def _check_service(
    project: GoSiteProject, existing: DeployProject | None, options: CommonOptions
) -> list[str]:
    unit = check_existing_unit(project, options, "import")
    warnings: list[str] = []
    if isinstance(existing, GoSiteProject):
        old_name = go_site_service_unit_name(existing)
        if old_name == unit.name:
            return []
        warnings.append(
            f"project {project.name} used {old_name} and now uses {unit.name}. If you do not "
            f"need the old service, remove it yourself. To keep it, write "
            f'"service_name": "{old_name.removesuffix(".service")}" into the import file and '
            "import again"
        )
    if unit.owner is UnitOwner.NOBODY:
        warnings.append(missing_unit_warning(project, unit))
    elif unit.owner is UnitOwner.OPERATOR:
        warnings.append(
            f"from now on, start, stop, restart and update of {project.name} control "
            f"{unit.name} ({unit.path}), which deploy did not write. Check that it is the "
            "service of this site"
        )
    return warnings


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
    shown = [printable(line) for line in lines]
    source = printable(str(path.resolve()))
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
