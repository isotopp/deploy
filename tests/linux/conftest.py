"""Fixtures for tests that change the system. They run only in the test container."""

from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

# What `deploy` changes besides users and their homes.
SYSTEM_PATHS = (
    Path("/etc/projects"),
    Path("/etc/httpd"),
    Path("/etc/systemd/system"),
    Path("/etc/logrotate.d"),
    Path("/root/.gitconfig"),
)


@pytest.fixture
def clean_system(linux_container: None, tmp_path: Path) -> Iterator[None]:
    """Put users, homes and configuration back after the test."""
    saved = tmp_path / "saved-system"
    saved.mkdir()
    for path in SYSTEM_PATHS:
        if path.exists():
            subprocess.run(["cp", "-a", path, saved / path.name], check=True)
    users = {user.pw_name for user in pwd.getpwall()}
    homes = set(Path("/home").iterdir())

    yield

    for user in pwd.getpwall():
        if user.pw_name not in users:
            subprocess.run(["userdel", "-f", user.pw_name], check=True)
    for path in set(Path("/home").iterdir()) - homes:
        _remove(path)
    for path in SYSTEM_PATHS:
        _remove(path)
        if (saved / path.name).exists():
            subprocess.run(["cp", "-a", saved / path.name, path], check=True)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


@dataclass(frozen=True)
class StubSystemctl:
    """A `systemctl` that always succeeds and records its arguments."""

    directory: Path

    @property
    def _log(self) -> Path:
        return self.directory / "calls.log"

    def install(self) -> None:
        self.directory.mkdir()
        self._log.touch()
        script = self.directory / "systemctl"
        script.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{self._log}'\n", encoding="utf-8")
        script.chmod(0o755)

    def calls(self) -> list[str]:
        """Return one string per call, such as `restart httpd.service`."""
        return self._log.read_text(encoding="utf-8").splitlines()


@pytest.fixture
def systemctl(linux_container: None, tmp_path: Path) -> StubSystemctl:
    stub = StubSystemctl(tmp_path / "stub-bin")
    stub.install()
    return stub


@pytest.fixture
def deploy_cli(
    clean_system: None, systemctl: StubSystemctl
) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Run the real command line as root, with the stub `systemctl` first in PATH."""

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "deploy.cli", *args],
            cwd="/",
            env={**os.environ, "PATH": f"{systemctl.directory}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=False,
        )

    return run


@dataclass(frozen=True)
class SourceRepository:
    """An operator's Git repository. Change files under `path`, then call `commit`."""

    path: Path

    def git(self, *args: str) -> str:
        identity = ("-c", "user.name=Operator", "-c", "user.email=operator@example.invalid")
        return subprocess.run(
            ["git", *identity, *args],
            cwd=self.path,
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def commit(self, files: Mapping[str, str] | None = None) -> None:
        """Write `files`, then commit everything in the working tree."""
        for name, content in (files or {}).items():
            target = self.path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "Update the site")


@pytest.fixture
def source_repository(
    linux_container: None,
) -> Iterator[Callable[..., SourceRepository]]:
    """Create root-owned repositories under /srv, which other users can read."""
    created: list[Path] = []

    def create(files: Mapping[str, str], name: str = "source") -> SourceRepository:
        path = Path("/srv") / name
        path.mkdir(mode=0o755)
        created.append(path)
        repository = SourceRepository(path)
        repository.git("init", "--quiet", "--initial-branch=main")
        repository.commit(files)
        return repository

    yield create

    for path in created:
        _remove(path)
