"""Whose systemd unit is it? `deploy` writes and removes only its own.

A unit that `deploy` writes names its project in a marker line. Units from versions up to 1.0.5
have no marker. They are recognized if they contain exactly what that version wrote.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .command_common import CommonOptions
from .errors import ServiceUnitError
from .models import GoSiteProject
from .project_store import ProjectStore
from .settings import DeploySettings
from .systemd import (
    go_site_service_unit_name,
    go_site_service_unit_path,
    render_go_site_service_1_0_5,
    unit_marker,
)

# Where systemd looks for units, see systemd.unit(5). Packages and systemd itself write here.
SYSTEM_UNIT_DIRS = tuple(
    Path(name)
    for name in (
        "/usr/lib/systemd/system",
        "/lib/systemd/system",
        "/run/systemd/system.control",
        "/run/systemd/transient",
        "/run/systemd/generator.early",
        "/run/systemd/system",
        "/run/systemd/system.attached",
        "/run/systemd/generator",
        "/run/systemd/generator.late",
    )
)
# Administrators write here.
LOCAL_UNIT_DIRS = (
    DeploySettings().paths.systemd_unit_dir,
    Path("/etc/systemd/system.control"),
    Path("/etc/systemd/system.attached"),
    Path("/usr/local/lib/systemd/system"),
)
MAX_UNIT_SIZE = 1024 * 1024
MAX_LINKS = 40


class UnitOwner(Enum):
    NOBODY = "nobody"
    PROJECT = "project"
    OTHER_PROJECT = "other project"
    OPERATOR = "operator"
    SYSTEM = "system"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ServiceUnit:
    """The unit that a Go site's record names, as found on this machine."""

    name: str
    owner: UnitOwner
    # The file that systemd uses, if there is one.
    path: Path | None = None
    # A unit of the same name that belongs to the system. With PROJECT, ours hides it.
    system_path: Path | None = None
    other_project: str | None = None
    user: str | None = None
    # Only with PROJECT.
    text: str | None = None

    def describe(self) -> str:
        if self.system_path is not None:
            return f"{self.name} is a service of the system ({self.system_path})"
        if self.owner is UnitOwner.OTHER_PROJECT:
            return f"{self.name} belongs to project {self.other_project} ({self.path})"
        if self.owner is UnitOwner.UNKNOWN:
            return (
                f"{self.path} for {self.name} is not a readable unit file; it may be masked, "
                "a broken link or damaged"
            )
        return f"{self.path} for {self.name} was not written by deploy, or was changed since"


def inspect_service_unit(project: GoSiteProject, options: CommonOptions) -> ServiceUnit:
    """Find out who owns the unit that the record of `project` names.

    This reads the real unit files in every mode. --configtest also looks at what an earlier
    run staged, but only if the machine has no such unit.
    """
    name = go_site_service_unit_name(project)
    own_path = go_site_service_unit_path(project)
    system_path = _system_unit(name)
    path = _find(name, LOCAL_UNIT_DIRS)
    real_path = path
    if path is None and system_path is None:
        staged = options.execution.stage_path(own_path)
        if os.path.lexists(staged):
            path, real_path = own_path, staged
    if path is None or real_path is None:
        if system_path is None:
            return ServiceUnit(name, UnitOwner.NOBODY)
        return ServiceUnit(name, UnitOwner.SYSTEM, system_path, system_path)

    is_link = real_path.is_symlink()
    text = _read_unit(Path(os.path.realpath(real_path)) if is_link else real_path)
    markers = unit_marker(text) if text is not None else set[str]()
    if path == own_path and not is_link and text is not None:
        # A marker decides alone, so that the rest of the unit may change.
        if markers == {project.name} or (
            not markers and text == render_go_site_service_1_0_5(project)
        ):
            return ServiceUnit(name, UnitOwner.PROJECT, path, system_path, text=text)
    if system_path is not None:
        return ServiceUnit(name, UnitOwner.SYSTEM, path, system_path)
    if text is None:
        return ServiceUnit(name, UnitOwner.UNKNOWN, path)
    other = next(iter(sorted(markers - {project.name})), None)
    if other is None and not markers:
        other = next(
            (
                site.name
                for site in _other_go_sites(project, options)
                if text == render_go_site_service_1_0_5(site)
            ),
            None,
        )
    if other is not None:
        return ServiceUnit(name, UnitOwner.OTHER_PROJECT, path, other_project=other)
    users = re.findall(r"^User=(.*)$", text, re.MULTILINE)
    return ServiceUnit(name, UnitOwner.OPERATOR, path, user=users[-1].strip() if users else None)


def ensure_unit_can_be_written(project: GoSiteProject, options: CommonOptions) -> None:
    """Refuse a service name for a new site unless it is free or left over from this project."""
    unit = inspect_service_unit(project, options)
    _refuse_claimed_name(project, unit, options)
    advice = "Choose another name with --service-name. Nothing was changed."
    if unit.owner not in {UnitOwner.NOBODY, UnitOwner.PROJECT} or unit.system_path is not None:
        raise ServiceUnitError(f"cannot create {project.name}: {unit.describe()}. {advice}")
    for directory in (*LOCAL_UNIT_DIRS, *SYSTEM_UNIT_DIRS):
        for name in _file_names(unit.name):
            settings = directory / f"{name}.d"
            if os.path.lexists(settings):
                raise ServiceUnitError(
                    f"cannot create {project.name}: {settings} has settings for {unit.name}, "
                    f"which would change the new service. Move that directory away if you do "
                    f"not need it. Or: {advice}"
                )
    alias = _unit_with_alias(unit.name)
    if alias is not None:
        raise ServiceUnitError(
            f"cannot create {project.name}: {alias} uses the name {unit.name} too. {advice}"
        )


def ensure_unit_can_be_controlled(
    project: GoSiteProject, options: CommonOptions, action: str
) -> None:
    """Refuse to start or stop a unit that is not the service of this site."""
    _refuse_foreign_unit(project, inspect_service_unit(project, options), options, action)


def check_existing_unit(project: GoSiteProject, options: CommonOptions, action: str) -> ServiceUnit:
    """Check the unit that a record names before the record is stored."""
    unit = inspect_service_unit(project, options)
    _refuse_claimed_name(project, unit, options)
    _refuse_foreign_unit(project, unit, options, action)
    return unit


def missing_unit_warning(project: GoSiteProject, unit: ServiceUnit) -> str:
    return (
        f"this machine has no unit file {unit.name}, which start, stop, restart and update of "
        f'{project.name} need; write the right name as "service_name" into the record'
    )


def unit_left_alone_warning(project: GoSiteProject, unit: ServiceUnit) -> str:
    """Say what `delete` did not do and how the operator can do it."""
    start = f"{unit.name} was left alone: {unit.describe()}"
    if unit.owner is not UnitOwner.OPERATOR:
        return start
    return (
        f"{start}. If it only served {project.name}, remove it yourself: "
        f"systemctl disable --now {unit.name}; rm {unit.path}; systemctl daemon-reload"
    )


def uncovered_unit_warning(unit: ServiceUnit) -> str:
    """Say what to do after `delete` removed a unit that had replaced one of the system."""
    return (
        f"{unit.path} had replaced a service of the system and is removed, so "
        f"{unit.system_path} applies again. deploy did not stop or start it. If you need the "
        f"service of the system, as with sshd, run now: systemctl restart {unit.name}. "
        f"Otherwise run: systemctl disable --now {unit.name}"
    )


def _refuse_claimed_name(project: GoSiteProject, unit: ServiceUnit, options: CommonOptions) -> None:
    if unit.name.endswith("@.service"):
        raise ServiceUnitError(
            f"{unit.name} is a template, not a service: write a name after the '@'"
        )
    for site in _other_go_sites(project, options):
        if go_site_service_unit_name(site) != unit.name:
            continue
        raise ServiceUnitError(
            f"{unit.name} is the service of project {site.name}; "
            f"{project.name} needs its own. Nothing was changed."
        )


def _refuse_foreign_unit(
    project: GoSiteProject, unit: ServiceUnit, options: CommonOptions, action: str
) -> None:
    if unit.system_path is None and unit.owner in {
        UnitOwner.NOBODY,  # systemctl reports this better.
        UnitOwner.PROJECT,
        UnitOwner.OPERATOR,
    }:
        return
    record = options.project_dir / project.name
    if unit.owner is UnitOwner.PROJECT:
        advice = (
            f"{unit.path} from deploy replaces it. The section 'Go Sites Named Like A System "
            "Service' in docs/06-upgrading-from-1.0.5.md shows how to give the site its own name"
        )
    else:
        advice = (
            'The field "service_name" must name the unit of this site. Without that field, it '
            f"is {project.name}. For a stored project, correct it in {record}"
        )
    raise ServiceUnitError(
        f"cannot {action} {project.name}: {unit.describe()}. {advice}. Nothing was changed."
    )


def _other_go_sites(project: GoSiteProject, options: CommonOptions) -> list[GoSiteProject]:
    store = ProjectStore(options.project_dir, context=options.execution)
    projects, _ = store.load_supported_projects(excluded_names={project.name})
    return [other for other in projects if isinstance(other, GoSiteProject)]


def _file_names(name: str) -> tuple[str, ...]:
    """The files that can define a unit: for `x@y.service`, also its template `x@.service`."""
    prefix, at, instance = name.removesuffix(".service").partition("@")
    return (name, f"{prefix}@.service") if at and instance else (name,)


def _find(name: str, directories: tuple[Path, ...]) -> Path | None:
    for file_name in _file_names(name):
        for directory in directories:
            # A broken link counts too.
            if os.path.lexists(directory / file_name):
                return directory / file_name
    return None


def _system_unit(name: str) -> Path | None:
    """Find a unit of the system under this name, also if a local link leads there."""
    found = _find(name, SYSTEM_UNIT_DIRS)
    if found is not None:
        return found
    path = _find(name, LOCAL_UNIT_DIRS)
    for _ in range(MAX_LINKS):
        if path is None or not path.is_symlink():
            return None
        path = Path(os.path.normpath(path.parent / path.readlink()))
        directory = Path(os.path.realpath(path.parent))
        if directory in {Path(os.path.realpath(known)) for known in SYSTEM_UNIT_DIRS}:
            return path
        if directory in {Path(os.path.realpath(known)) for known in LOCAL_UNIT_DIRS}:
            # The operator's version of a system unit is still that system unit.
            found = _find(path.name, SYSTEM_UNIT_DIRS)
            if found is not None:
                return found
    return None


def _unit_with_alias(name: str) -> Path | None:
    """Find a unit that takes this name as soon as it is enabled."""
    wanted = set(_file_names(name))
    for directory in (*LOCAL_UNIT_DIRS, *SYSTEM_UNIT_DIRS):
        try:
            paths = sorted(directory.glob("*.service"))
        except OSError:
            continue
        for path in paths:
            text = _read_unit(path) or ""
            for names in re.findall(r"^Alias=(.*)$", text, re.MULTILINE):
                if wanted.intersection(names.split()):
                    return path
    return None


def _read_unit(path: Path) -> str | None:
    """Read an ordinary file. Links, devices and unreadable files give None."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        status = os.fstat(fd)
        if not stat.S_ISREG(status.st_mode) or status.st_size > MAX_UNIT_SIZE:
            return None
        with os.fdopen(os.dup(fd), encoding="utf-8", errors="replace", newline="") as handle:
            return handle.read()
    except OSError:
        return None
    finally:
        os.close(fd)
