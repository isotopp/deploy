"""Errors that need root, other users or a real file system."""

import json
import os
import pwd
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

import pytest

PROXY = (
    "create", "proxy", "wiki", "--hostname", "wiki.example.invalid", "--upstream-port", "3000",
)  # fmt: skip


def new_site(kind: str, source: Path) -> list[str]:
    port = ["--upstream-port", "3000"] if kind == "go" else []
    return [
        "create", kind, "blog", "--hostname", "blog.example.invalid", "--source-type", "local_git",
        "--source", str(source), "--username", "blog", *port,
    ]  # fmt: skip


def assert_explained(result: subprocess.CompletedProcess[str], *parts: str) -> None:
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "error: " in result.stderr
    for part in parts:
        assert part in result.stderr


def test_live_runs_with_json_print_only_json(deploy_cli, source_repository) -> None:
    source = source_repository({"index.html": "one\n"})

    for command in (
        new_site("static", source.path), ["update", "blog"], ["restart", "blog"],
        ["start", "blog"], ["stop", "blog"], ["delete", "blog"],
    ):  # fmt: skip
        result = deploy_cli("--json", *command)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["mode"] == "live"
        if command[0] == "update":
            assert "HEAD is now at" in result.stderr


def test_sr21_a_failed_create_does_not_claim_that_nothing_changed(
    deploy_cli, source_repository
) -> None:
    source = source_repository({"main.go": "package main\n"})

    result = deploy_cli("--json", *new_site("go", source.path))

    # The image has no Go compiler.
    assert_explained(result, "go build", "dnf install golang", "not undone")
    assert "Nothing was changed" not in result.stderr
    assert json.loads(result.stdout)["error"]["type"] == "missing_program"
    assert pwd.getpwnam("blog").pw_dir == "/home/blog"
    assert list(Path("/var/tmp").glob("deploy-*")) == []
    again = deploy_cli(*new_site("go", source.path))
    assert_explained(again, "user already exists", "userdel -r blog")


def test_sr21_a_site_whose_account_is_gone(deploy_cli, source_repository) -> None:
    source = source_repository({"index.html": "one\n"})
    assert deploy_cli(*new_site("static", source.path)).returncode == 0
    subprocess.run(["userdel", "blog"], check=True)

    assert_explained(deploy_cli("update", "blog"), "the user blog", "does not exist")


@pytest.fixture
def full_disk() -> Iterator[Path]:
    """A small file system without any room."""
    directory = Path("/dev/shm/full")
    directory.mkdir()
    with suppress(OSError), (directory / "ballast").open("wb", buffering=0) as ballast:
        while ballast.write(bytes(4096)):
            pass
    yield directory
    shutil.rmtree(directory)


def test_sr21_a_full_disk_and_a_read_only_one(deploy_cli, full_disk) -> None:
    tls_config = str(full_disk / "ssldomain.conf")
    full = deploy_cli("--apache-tls-config", tls_config, *PROXY)
    assert_explained(full, tls_config, "the disk is full", "df -h", "back as they were")
    assert not Path("/etc/projects/wiki").exists()

    device = deploy_cli("--apache-tls-config", "/dev/full", *PROXY)
    assert_explained(device, "/dev/full", "already exists")

    # The source of deploy is mounted read-only.
    other = ("create", "proxy", "shop", "--hostname", "shop.example.invalid", *PROXY[5:])
    read_only = deploy_cli("--project-dir", "/src/nosuch", *other)
    assert_explained(read_only, "/src/nosuch", "read-only")


def test_output_that_cannot_be_written_is_an_error(deploy_cli) -> None:
    with open("/dev/full", "w") as full:
        result = subprocess.run(
            [sys.executable, "-m", "deploy.cli", "version"],
            stdout=full, stderr=subprocess.PIPE, text=True, cwd="/",
        )  # fmt: skip
    assert_explained(result, "the disk is full")


@pytest.fixture
def as_kris(deploy_cli):
    subprocess.run(["useradd", "--create-home", "kris"], check=True)
    account = pwd.getpwnam("kris")

    def run(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            # Without --foreground, it signals the whole group too, like pressing Ctrl-C twice.
            ["timeout", "--foreground", "--preserve-status", "--signal=INT", "3",
             sys.executable, "-m", "deploy.cli", *argv],
            cwd="/home/kris", user=account.pw_uid, group=account.pw_gid, extra_groups=[],
            env={**os.environ, "HOME": "/home/kris"}, capture_output=True, text=True,
        )  # fmt: skip

    return run


def test_sr21_a_normal_user(deploy_cli, as_kris) -> None:
    assert deploy_cli(*PROXY).returncode == 0
    before = sorted(Path("/etc/projects").iterdir())

    assert_explained(as_kris("create", "proxy", "shop", *PROXY[3:]), "needs root")
    assert_explained(as_kris("delete", "wiki"), "needs root")
    assert as_kris("show", "projects").returncode == 0
    assert sorted(Path("/etc/projects").iterdir()) == before

    # Root is not required for the logs, but Fedora lets only root read them.
    logs = as_kris("logs", "wiki")
    assert logs.returncode == 0, logs.stderr
    assert "not allowed to read /var/log/httpd/access-wiki.example.invalid.log" in logs.stderr
