"""Sites that would take something from each other, with live runs as root.

tests/test_clashes.py covers the rules. These tests check that a refused command really changed
and ran nothing, what a failed `create` leaves behind, and sites that the real 1.0.5 created.
"""

from __future__ import annotations

import json
import pwd
import subprocess
from pathlib import Path

import pytest

RECORDS = Path("/etc/projects")
SITES = Path("/etc/httpd/conf.sites.d")
TLS = Path("/etc/httpd/conf.d/ssldomain.conf")
WATCHED = (RECORDS, Path("/etc/httpd"), Path("/etc/systemd/system"), Path("/etc/passwd"))


def state() -> dict[Path, bytes | None]:
    found: dict[Path, bytes | None] = {home: None for home in Path("/home").iterdir()}
    for root in WATCHED:
        for path in [root, *root.rglob("*")]:
            if path.is_file():
                found[path] = path.read_bytes()
    return found


@pytest.fixture(autouse=True)
def no_pause(monkeypatch, tmp_path) -> None:
    """Skip the pause between two Apache restarts in the new version."""
    directory = tmp_path / "site"
    directory.mkdir()
    (directory / "sitecustomize.py").write_text("import time\ntime.sleep = lambda seconds: None\n")
    monkeypatch.setenv("PYTHONPATH", str(directory))


@pytest.fixture
def source(source_repository) -> str:
    return str(source_repository({"index.html": "hello\n"}).path)


def static(source: str, name: str = "blog", command: str = "create", **options: str) -> list[str]:
    values = {"hostname": f"{name}.example.net", "source-type": "local_git", "source": source,
              "username": name, **options}  # fmt: skip
    return [command, "static", name, *(f"--{key}={value}" for key, value in values.items())]


def proxy(name: str, hostname: str, port: int = 3000) -> list[str]:
    return ["create", "proxy", name, f"--hostname={hostname}", f"--port={port}"]


def succeed(result: subprocess.CompletedProcess[str]) -> str:
    assert result.returncode == 0, result.stderr
    return result.stdout


def refused(result: subprocess.CompletedProcess[str], reason: str) -> None:
    assert result.returncode != 0
    assert reason in result.stderr.splitlines()[-1]


def break_systemctl(systemctl) -> None:
    script = systemctl.directory / "systemctl"
    script.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")


def test_sr12_refused_commands_change_and_run_nothing(deploy_cli, systemctl, source) -> None:
    succeed(deploy_cli(*static(source)))
    (SITES / "by-hand.conf").write_text("Use VHost hand.example.net\n", encoding="utf-8")
    subprocess.run(["useradd", "-m", "legacy"], check=True, capture_output=True)
    Path("/home/legacy/checkout").mkdir()
    before = state()
    calls = systemctl.calls()

    refused(deploy_cli(*proxy("blog", "new.example.net")), "project blog exists already")
    refused(deploy_cli(*proxy("new", "Blog.example.net")), "used by project blog")
    refused(deploy_cli(*static(source, "new", hostname="hand.example.net")), "by-hand.conf")
    refused(
        deploy_cli(*static(source, "legacy", "adopt", hostname="blog.example.net")),
        "used by project blog",
    )
    refused(deploy_cli(*static(source, "new", username="blog")), "already uses this account")

    assert state() == before
    assert systemctl.calls() == calls


def test_create_can_be_repeated_after_it_failed_early(deploy_cli, source) -> None:
    failing = ["create", "go", "blog", *static(source)[3:], "--port=3001"]
    # The repository has no Go program, so the build fails after the account was made.
    assert deploy_cli(*failing).returncode != 0
    assert pwd.getpwnam("blog").pw_gecos == "Website owner blog.example.net"
    assert not (RECORDS / "blog").exists()

    again = deploy_cli(*static(source))

    refused(again, "'userdel -r blog'")
    subprocess.run(["userdel", "-r", "blog"], check=True, capture_output=True)
    succeed(deploy_cli(*static(source)))


def test_the_advice_never_removes_somebody_elses_account(deploy_cli, source) -> None:
    subprocess.run(["useradd", "-m", "blog"], check=True, capture_output=True)
    result = deploy_cli(*static(source))
    refused(result, "Choose another --username")
    assert "userdel" not in result.stderr.splitlines()[-1]


def test_create_that_failed_at_the_end_is_finished_with_restart(
    deploy_cli, systemctl, source
) -> None:
    working = (systemctl.directory / "systemctl").read_text(encoding="utf-8")
    break_systemctl(systemctl)
    assert deploy_cli(*static(source)).returncode != 0
    (systemctl.directory / "systemctl").write_text(working, encoding="utf-8")

    refused(deploy_cli(*static(source)), "'deploy restart blog'")
    succeed(deploy_cli("restart", "blog"))
    assert (SITES / "blog.example.net.conf").is_file()


def test_files_that_differ_only_in_case(deploy_cli) -> None:
    """Version 1.0.5 could make both, and Linux keeps them apart."""
    SITES.mkdir(exist_ok=True)
    (SITES / "example.net.conf").write_text("by hand\n", encoding="utf-8")
    RECORDS.mkdir(exist_ok=True)
    for name, hostname in (("one", "WWW.example.net"), ("two", "www.example.net")):
        (RECORDS / name).write_text(
            json.dumps({"type": "proxy", "hostname": hostname, "port": 3000}), encoding="utf-8"
        )
    for name in ("one", "two"):
        assert "Visitors of this name" in succeed(deploy_cli("restart", name))

    succeed(deploy_cli("delete", "one"))

    assert not (SITES / "WWW.example.net.conf").exists()
    assert "Use ProxyVHost www.example.net 3000" in (SITES / "www.example.net.conf").read_text()
    assert (SITES / "example.net.conf").read_text(encoding="utf-8") == "by hand\n"


def test_sites_from_1_0_5_that_share_a_hostname(old_deploy_cli, deploy_cli, source) -> None:
    succeed(old_deploy_cli(*proxy("shop", "www.example.net")))
    succeed(old_deploy_cli(*static(source, hostname="www.example.net")))
    for command in ("restart", "start"):
        for name in ("shop", "blog"):
            assert "Visitors of this name" in succeed(deploy_cli(command, name))
    assert "Visitors of this name" in deploy_cli("update", "blog").stderr

    succeed(deploy_cli("delete", "blog"))

    assert "Use ProxyVHost www.example.net 3000" in (SITES / "www.example.net.conf").read_text()
    assert "www.example.net" in TLS.read_text(encoding="utf-8")
    assert "blog" not in {user.pw_name for user in pwd.getpwall()}
    assert "Visitors" not in succeed(deploy_cli("restart", "shop"))


def test_import_moves_a_site_to_another_hostname(deploy_cli, source, tmp_path) -> None:
    succeed(deploy_cli(*static(source)))
    succeed(deploy_cli("export", "blog", cwd=str(tmp_path)))
    path = tmp_path / "blog"
    path.write_text(path.read_text("utf-8").replace("blog.example.net", "new.example.net"), "utf-8")

    assert "usermod -c" in succeed(deploy_cli("import", "blog", cwd=str(tmp_path)))

    assert not (SITES / "blog.example.net.conf").exists()
    assert (SITES / "new.example.net.conf").is_file()
    assert "new.example.net" in TLS.read_text(encoding="utf-8")
    assert "blog.example.net" not in TLS.read_text(encoding="utf-8")


def test_delete_leaves_a_shared_account(deploy_cli, source) -> None:
    succeed(deploy_cli(*static(source)))
    succeed(deploy_cli(*static(source, "docs", "adopt", username="blog")))
    assert "project docs uses them too" in succeed(deploy_cli("delete", "blog"))
    assert Path("/home/blog/checkout/index.html").is_file()
