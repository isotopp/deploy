from __future__ import annotations

import json
import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .credentials import has_credentials, hide_credentials
from .errors import ProjectNotFoundError, ProjectValidationError
from .fs import naming, read_text
from .models import (
    DeployProject,
    GoSiteProject,
    StaticSiteProject,
    WsgiSiteProject,
    fragment_path,
    project_from_record,
    project_path,
)
from .runtime import ExecutionContext, RunMode
from .validation import TOKEN_STEPS


@dataclass(frozen=True)
class ProjectSummary:
    name: str
    project_type: str
    error: str | None = None
    source_has_credentials: bool = False


@dataclass
class ProjectStore:
    project_dir: Path
    context: ExecutionContext | None = None

    @staticmethod
    def _is_project_file(path: Path) -> bool:
        return path.is_file() and not path.name.endswith(".conf")

    def fragment_path(self, name: str) -> Path:
        return fragment_path(self._target_dir(), name)

    def _target_dir(self) -> Path:
        if self.context is not None and self.context.mode is RunMode.CONFIGTEST:
            return self.context.stage_path(self.project_dir)
        return self.project_dir

    def list_names(self) -> list[str]:
        if self.context is not None and self.context.mode is RunMode.CONFIGTEST:
            names = set[str]()
            for directory in (self.project_dir, self._target_dir()):
                if directory.exists():
                    names.update(
                        path.name for path in directory.iterdir() if self._is_project_file(path)
                    )
            return sorted(names)

        target_dir = self._target_dir()
        if not target_dir.exists():
            return []
        return sorted(path.name for path in target_dir.iterdir() if self._is_project_file(path))

    def load(self, name: str) -> DeployProject:
        path, record = self._read_record(name)
        with _naming_record(path):
            return project_from_record(record, name=name)

    def load_record(self, name: str) -> dict[str, object]:
        return self._read_record(name)[1]

    def _read_record(self, name: str) -> tuple[Path, dict[str, object]]:
        path = project_path(self._target_dir(), name)
        try:
            try:
                content = path.read_bytes()
            except FileNotFoundError:
                if path.parent == self.project_dir:
                    raise
                # A preview falls back to the record of the server.
                path = project_path(self.project_dir, name)
                content = path.read_bytes()
        except FileNotFoundError as exc:
            raise ProjectNotFoundError(
                f"project {name} does not exist. 'deploy show projects' lists those that do."
            ) from exc
        with _naming_record(path):
            try:
                record = json.loads(content.decode("utf-8"))
            except (ValueError, RecursionError) as exc:
                raise ProjectValidationError(f"project {name} is not valid JSON: {exc}") from exc
            if not isinstance(record, dict):
                raise ProjectValidationError(f"project {name} is not a JSON object")
        return path, record

    def load_with_warning(self, name: str) -> DeployProject:
        """Load the project that a command is about, and warn about a credential in it."""
        project = self.load(name)
        if _source_has_credentials(project):
            self.warn_about_credentials(name)
        return project

    def warn_about_credentials(self, name: str) -> None:
        print(
            f"warning: the source of project {name} contains a password or token. It is hidden "
            f"here, but other users of this server may be able to read it in "
            f"{self.project_dir / name}. Switch it off and use a deploy key: {TOKEN_STEPS}",
            file=sys.stderr,
        )

    def check_exportable(self, project: DeployProject) -> None:
        if _source_has_credentials(project):
            raise ProjectValidationError(
                f"project {project.name} was not exported, because its source contains a "
                "password or token. Switch it off and correct "
                f"{self.project_dir / project.name} first. The steps are in {TOKEN_STEPS}"
            )

    def list_summaries(self) -> list[ProjectSummary]:
        summaries: list[ProjectSummary] = []
        for name in self.list_names():
            try:
                project = self.load(name)
            except ProjectValidationError as exc:
                summaries.append(
                    ProjectSummary(name=name, project_type="<invalid>", error=str(exc))
                )
                continue
            summaries.append(
                ProjectSummary(
                    name=name,
                    project_type=project.project_type,
                    source_has_credentials=_source_has_credentials(project),
                )
            )
        return summaries

    def load_supported_projects(
        self,
        *,
        excluded_names: set[str] | None = None,
    ) -> tuple[list[DeployProject], list[str]]:
        projects: list[DeployProject] = []
        warnings: list[str] = []
        excluded = excluded_names or set()
        for name in self.list_names():
            if name in excluded:
                continue
            try:
                projects.append(self.load(name))
            except ProjectValidationError as exc:
                warnings.append(f"skipping unsupported project record {name}: {exc}")
        return projects, warnings

    def save(self, project: DeployProject) -> Path:
        target = project_path(self._target_dir(), project.name)
        if self.context is not None and self.context.mode is RunMode.DRY_RUN:
            return target
        record = project.to_record()
        if self.context is not None and self.context.mode is RunMode.CONFIGTEST:
            # A preview is for reading. It must not spread a credential to another directory.
            if "source" in record:
                record["source"] = hide_credentials(record["source"])
        target.parent.mkdir(parents=True, exist_ok=True)
        with naming(target), target.open("w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=2, sort_keys=True)
            handle.write("\n")
        return target

    def delete(self, name: str) -> Path:
        target = project_path(self._target_dir(), name)
        if self.context is not None and self.context.mode is RunMode.DRY_RUN:
            return target
        target.unlink(missing_ok=True)
        return target

    def load_fragment(self, name: str) -> str | None:
        path = self.fragment_path(name)
        if (
            self.context is not None
            and self.context.mode is RunMode.CONFIGTEST
            and not path.exists()
        ):
            path = fragment_path(self.project_dir, name)
        if not path.exists():
            return None
        return read_text(path)

    def save_fragment(self, name: str, content: str) -> Path:
        target = self.fragment_path(name)
        if self.context is not None and self.context.mode is RunMode.DRY_RUN:
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        with naming(target):
            target.write_text(content, encoding="utf-8")
        return target

    def delete_fragment(self, name: str) -> Path:
        target = self.fragment_path(name)
        if self.context is not None and self.context.mode is RunMode.DRY_RUN:
            return target
        target.unlink(missing_ok=True)
        return target


@contextmanager
def _naming_record(path: Path) -> Generator[None]:
    """Say which file to correct, where the whole error is shown."""
    try:
        yield
    except ProjectValidationError as exc:
        exc.add_note(f"The mistake is in the file {path}. Correct it there.")
        raise


def _source_has_credentials(project: DeployProject) -> bool:
    return isinstance(
        project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)
    ) and has_credentials(project.source)
