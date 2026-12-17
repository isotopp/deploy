from __future__ import annotations

import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .models import DeployProject, GoSiteProject, StaticSiteProject, WsgiSiteProject


@dataclass(frozen=True)
class UpdatePlan:
    supported: bool
    working_tree: Path | None
    commands: tuple[tuple[str, ...], ...]
    reason: str | None = None


def _resolved_source_path(source: str) -> Path:
    path = Path(source).expanduser()
    if path.is_absolute():
        return path
    return path.resolve()


def local_git_source(project: StaticSiteProject | WsgiSiteProject | GoSiteProject) -> Path:
    return _resolved_source_path(project.source)


def clone_command(
    project: StaticSiteProject | WsgiSiteProject | GoSiteProject,
    checkout_path: Path,
    *,
    bundle: Path | None = None,
    branch: str | None = None,
) -> tuple[str, ...]:
    """Clone the source, or for a local tree the bundle that was made from it."""
    if bundle is not None:
        # A bundle does not say which branch is checked out in its source.
        return ("git", "clone", f"--branch={branch}", "--", str(bundle), str(checkout_path))
    return ("git", "clone", "--", project.source, str(checkout_path))


def set_origin_command(source: Path) -> tuple[str, ...]:
    return ("git", "remote", "set-url", "origin", str(source))


def discover_updater(project_root: Path) -> tuple[str, ...] | None:
    pyproject_path = project_root / "pyproject.toml"
    if not pyproject_path.exists():
        return None
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    tool = data.get("tool")
    if not isinstance(tool, dict):
        return None
    deploy = tool.get("deploy")
    if not isinstance(deploy, dict):
        return None
    updater = deploy.get("updater")
    if (
        not isinstance(updater, list)
        or not updater
        or not all(isinstance(item, str) for item in updater)
    ):
        return None
    return tuple(updater)


def resolved_uv_executable() -> str:
    return shutil.which("uv") or "uv"


def normalize_runtime_command(command: tuple[str, ...]) -> tuple[str, ...]:
    if command and command[0] == "uv":
        return (resolved_uv_executable(), *command[1:])
    return command


def project_working_tree(project: DeployProject) -> Path | None:
    if (
        isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject))
        and project.home is not None
    ):
        return Path(project.home) / project.project_dir
    return None


def build_update_plan(project: DeployProject, *, bundle: Path | None = None) -> UpdatePlan:
    """Plan an update; a local tree is pulled from `bundle` instead of its origin."""
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return UpdatePlan(
            supported=False,
            working_tree=None,
            commands=(),
            reason="project type has no source-backed update workflow",
        )

    working_tree = project_working_tree(project)
    if working_tree is None:
        return UpdatePlan(
            supported=False,
            working_tree=None,
            commands=(),
            reason="project has no deployed working tree location",
        )

    commands: list[tuple[str, ...]] = [("git", "reset", "--hard")]
    # Git's clean-up must not go on in the background, where files would vanish under `chmod -R`.
    pull = ("git", "-c", "gc.autoDetach=false")
    if bundle is None:
        commands.append((*pull, "pull", "--rebase"))
    else:
        source = local_git_source(project)
        commands.append(set_origin_command(source))
        # For this one command, Git reads the bundle wherever the configuration says `source`.
        commands.append(
            (*pull, "-c", f"url.{bundle}.insteadOf={source}", "pull", "--rebase"),
        )
    if isinstance(project, WsgiSiteProject):
        commands.append((resolved_uv_executable(), "sync"))
    elif isinstance(project, GoSiteProject):
        binary_name = project.binary_name or project.name
        commands.append(("go", "build", "-o", binary_name))
        service_name = project.service_name or project.name
        commands.append(("systemctl", "restart", f"{service_name}.service"))
    updater = discover_updater(working_tree)
    if updater is not None and not isinstance(project, GoSiteProject):
        commands.append(normalize_runtime_command(updater))

    return UpdatePlan(
        supported=True,
        working_tree=working_tree,
        commands=tuple(commands),
    )
