from __future__ import annotations

import pwd
from dataclasses import dataclass, replace
from pathlib import Path

from .gitops import local_git_source
from .models import DeployProject, GoSiteProject, StaticSiteProject, WsgiSiteProject
from .runtime import ExecutionContext
from .validation import check_new_source


@dataclass(frozen=True)
class CommonOptions:
    json_output: bool
    verbose: bool
    execution: ExecutionContext
    project_dir: Path
    apache_sites_dir: Path
    apache_tls_config: Path
    machine_fqdn: str
    config_file: Path | None = None


def default_home(username: str) -> str:
    try:
        return pwd.getpwnam(username).pw_dir
    except KeyError:
        return f"/home/{username}"


def prepare_project_for_create(project: DeployProject) -> DeployProject:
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
    return prepare_project_for_create(project)


def source_backed_home(project: DeployProject) -> Path | None:
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return None
    home = project.home or default_home(project.username)
    return Path(home)


def source_backed_backup_path(project: DeployProject) -> Path | None:
    home_path = source_backed_home(project)
    if home_path is None:
        return None
    return home_path.with_suffix(".tgz")
