from __future__ import annotations

import pwd
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from .gitops import local_git_source
from .models import DeployProject, GoSiteProject, StaticSiteProject, WsgiSiteProject
from .output import dump_json
from .runtime import ExecutionContext
from .systemd import go_site_service_basename, new_go_site_service_name
from .validation import check_new_source


@dataclass(frozen=True)
class CommonOptions:
    json_output: bool
    execution: ExecutionContext
    project_dir: Path
    apache_sites_dir: Path
    apache_tls_config: Path
    machine_fqdn: str
    config_file: Path | None = None


def print_result(
    options: CommonOptions,
    phase: str,
    result: dict[str, object],
    lines: Iterable[tuple[str, object]],
) -> int:
    """Print what a command did: `result` for scripts, or `lines` for people. Return 0.

    Lines without a value are left out.
    """
    mode, command_log = options.execution.mode.value, options.execution.command_log_path()
    if options.json_output:
        print(dump_json({"phase": phase, "mode": mode, **result, "command_log": command_log}))
        return 0
    for label, value in [("mode", mode), *lines, ("command_log", command_log)]:
        if value is not None:
            print(f"{label}: {value}")
    return 0


def warning_lines(warnings: Iterable[str]) -> list[tuple[str, object]]:
    return [("warning", warning) for warning in warnings]


def default_home(username: str) -> str:
    try:
        return pwd.getpwnam(username).pw_dir
    except KeyError:
        return f"/home/{username}"


def prepare_project_for_create(project: DeployProject) -> DeployProject:
    if isinstance(project, GoSiteProject):
        project = replace(project, service_name=new_go_site_service_name(project))
    return _prepare_project(project)


def _prepare_project(project: DeployProject) -> DeployProject:
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return project
    check_new_source(project.name, project.source)
    if project.home is None:
        project = replace(project, home=default_home(project.username))
    if project.source_type == "local_git":
        # Later commands may run in another directory, where a short path means another tree.
        project = replace(project, source=str(local_git_source(project)))
    return project


def prepare_project_for_adopt(project: DeployProject) -> DeployProject:
    if isinstance(project, GoSiteProject):
        # The operator's unit exists already, normally under the name of the site.
        project = replace(project, service_name=go_site_service_basename(project))
    return _prepare_project(project)


def source_backed_home(project: DeployProject) -> Path | None:
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return None
    home = project.home or default_home(project.username)
    return Path(home)
