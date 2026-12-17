from __future__ import annotations

import re
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errors import SourceRepositoryError
from .models import DeployProject, GoSiteProject, StaticSiteProject, WsgiSiteProject
from .systemd import go_site_service_unit_name


@dataclass(frozen=True)
class UpdatePlan:
    """What to run in a checkout, as the site user except for `restart_command`.

    The updater is missing here, because it is known only after `pull_commands`.
    """

    supported: bool
    working_tree: Path | None
    pull_commands: tuple[tuple[str, ...], ...] = ()
    build_commands: tuple[tuple[str, ...], ...] = ()
    restart_command: tuple[str, ...] | None = None
    reason: str | None = None


def _resolved_source_path(source: str) -> Path:
    try:
        path = Path(source).expanduser()
        return path if path.is_absolute() else path.resolve()
    except RuntimeError as exc:
        # A name after "~" that is no user here, or links that lead in a circle.
        raise SourceRepositoryError(
            f"cannot find the source {source!r}. A name after '~' must be a user of this server, "
            "and links must not lead in a circle. Write its full path, which starts with '/'."
        ) from exc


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


def updater_from_toml(text: str) -> tuple[str, ...] | None:
    """Return the updater that a `pyproject.toml` names, if any.

    Raises ValueError for invalid TOML. The message says only where the mistake is, because
    the text may come from a file that the repository had no right to show.
    """
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("not UTF-8 text") from None
    try:
        data = tomllib.loads(text)
    except (ValueError, RecursionError) as exc:
        position = re.search(r"\(at (line \d+, column \d+|end of document)\)$", str(exc))
        where = f" ({position[1]})" if position else ""
        raise ValueError(f"not valid TOML{where}") from None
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
    if any("\0" in item for item in updater):
        raise ValueError("not valid: the updater contains a null character")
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
            reason="project type has no source-backed update workflow",
        )

    working_tree = project_working_tree(project)
    if working_tree is None:
        return UpdatePlan(
            supported=False,
            working_tree=None,
            reason="project has no deployed working tree location",
        )

    pull_commands: list[tuple[str, ...]] = [("git", "reset", "--hard")]
    # Git's clean-up must not go on in the background, where files would vanish under `find`.
    pull = ("git", "-c", "gc.autoDetach=false")
    if bundle is None:
        pull_commands.append((*pull, "pull", "--rebase"))
    else:
        source = local_git_source(project)
        pull_commands.append(set_origin_command(source))
        # For this one command, Git reads the bundle wherever the configuration says `source`.
        pull_commands.append(
            (*pull, "-c", f"url.{bundle}.insteadOf={source}", "pull", "--rebase"),
        )
    build_commands: tuple[tuple[str, ...], ...] = ()
    restart_command: tuple[str, ...] | None = None
    if isinstance(project, WsgiSiteProject):
        build_commands = ((resolved_uv_executable(), "sync"),)
    elif isinstance(project, GoSiteProject):
        build_commands = (("go", "build", "-o", project.binary_name or project.name),)
        restart_command = ("systemctl", "restart", go_site_service_unit_name(project))

    return UpdatePlan(
        supported=True,
        working_tree=working_tree,
        pull_commands=tuple(pull_commands),
        build_commands=build_commands,
        restart_command=restart_command,
    )
