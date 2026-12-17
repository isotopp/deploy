"""`deploy` as root beside units of the system, the operator and other sites.

No systemd runs here. The tests check the unit files and what `deploy` asks `systemctl` to do.
"""

from __future__ import annotations

import json
import pwd
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from deploy.models import GoSiteProject
from deploy.systemd import render_go_site_service

UNITS = Path("/etc/systemd/system")
PACKAGED = Path("/usr/lib/systemd/system")
RECORDS = Path("/etc/projects")
WATCHED = (UNITS, RECORDS, Path("/etc/httpd"), Path("/etc/passwd"))
SSHD = "[Service]\nExecStart=/usr/sbin/sshd -D\n"
OPERATORS = "[Service]\nUser=wiki\nExecStart=/home/wiki/run --my-option\n"


def state() -> dict[Path, object]:
    """Everything that a refused command must leave as it was."""
    found: dict[Path, object] = {home: None for home in Path("/home").iterdir()}
    for root in WATCHED:
        for path in [root, *root.rglob("*")]:
            if path.is_symlink():
                found[path] = path.readlink()
            elif path.is_file():
                found[path] = path.read_bytes()
    return found


@pytest.fixture
def unit():
    """Write a unit file or link, and remove those outside /etc again."""
    created: list[Path] = []

    def write(path: Path, content: str | Path) -> Path:
        assert not path.exists(), path
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, Path):
            path.symlink_to(content)
        else:
            path.write_text(content, encoding="utf-8")
        created.append(path)
        return path

    yield write

    for path in created:
        path.unlink(missing_ok=True)
        if path.parent.name.endswith(".d"):
            path.parent.rmdir()


@pytest.fixture
def sshd(unit) -> Path:
    return unit(PACKAGED / "sshd.service", SSHD)


@pytest.fixture
def source(source_repository, systemctl) -> Iterator[str]:
    """A source for Go sites, and a `go` that only makes the file it was asked for."""
    go = Path("/usr/local/bin/go")
    go.write_text('#!/bin/sh\ntest "$1 $2" = "build -o" && echo built > "$3"\n', encoding="utf-8")
    go.chmod(0o755)
    yield str(source_repository({"main.go": "package main\n"}).path)
    go.unlink()


def go_site(source: str, name: str = "wiki", command: str = "create", **options: str) -> list[str]:
    values = {
        "hostname": f"{name}.example.net", "source-type": "local_git", "source": source,
        "username": "wiki", "upstream-port": "3001",
        **{key.replace("_", "-"): value for key, value in options.items()},
    }  # fmt: skip
    return [command, "go", name, *(f"--{key}={value}" for key, value in values.items())]


def record(name: str = "wiki", **fields: object) -> dict[str, object]:
    """A record from 1.0.5 for a site that was adopted, unless `fields` say otherwise."""
    data: dict[str, object] = {
        "type": "go_site", "project": name, "hostname": f"{name}.example.net",
        "source_type": "git", "source": "https://example.net/wiki.git", "username": "wiki",
        "project_dir": "checkout", "home": "/home/wiki", "upstream_port": 3001,
        "managed_user": False, "managed_checkout": False, **fields,
    }  # fmt: skip
    RECORDS.mkdir(exist_ok=True)
    (RECORDS / name).write_text(json.dumps(data), encoding="utf-8")
    return data


def service_calls(systemctl) -> list[str]:
    return [call for call in systemctl.calls() if "httpd.service" not in call]


def succeed(result: subprocess.CompletedProcess[str]) -> str:
    assert result.returncode == 0, result.stderr
    return result.stdout


def refused(result: subprocess.CompletedProcess[str], reason: str) -> None:
    assert result.returncode != 0
    # The error can have several lines, such as the next step.
    assert reason in result.stderr[result.stderr.rindex("error: ") :]


# A site named like a system service


def test_a_site_named_sshd_leaves_the_system_service_alone(
    deploy_cli, systemctl, source, sshd
) -> None:
    succeed(deploy_cli(*go_site(source, "sshd")))

    assert not (UNITS / "sshd.service").exists()
    assert json.loads((RECORDS / "sshd").read_text())["service_name"] == "deploy-sshd"
    written = UNITS / "deploy-sshd.service"
    assert "ExecStart=/home/wiki/checkout/sshd\n" in written.read_text()
    assert written.stat().st_mode & 0o777 == 0o644
    for command in ("restart", "stop", "start", "update"):
        succeed(deploy_cli(command, "sshd"))
    succeed(deploy_cli("delete", "sshd"))

    assert not written.exists()
    assert not (UNITS / "sshd.service").exists()
    assert sshd.read_text() == SSHD
    assert service_calls(systemctl) == [
        "daemon-reload",
        "enable --now deploy-sshd.service",
        "restart deploy-sshd.service",
        "stop deploy-sshd.service",
        "start deploy-sshd.service",
        "restart deploy-sshd.service",
        "stop deploy-sshd.service",
        "disable --now deploy-sshd.service",
        "daemon-reload",
    ]


@pytest.mark.parametrize("mode", [(), ("--dry-run",), ("--configtest", "/tmp/never-written")])
@pytest.mark.parametrize(
    ("service", "path", "content"),
    [
        ("sshd", PACKAGED / "sshd.service", SSHD),
        ("sshd", Path("/run/systemd/system/sshd.service"), SSHD),
        ("login@tty9", PACKAGED / "login@.service", SSHD),
        ("display", PACKAGED / "sddm.service", "[Install]\nAlias=x.service display.service\n"),
        ("ssh", UNITS / "ssh.service", PACKAGED / "sddm.service"),
        ("backup", UNITS / "backup.service", OPERATORS),
        ("backup", UNITS / "backup.service", Path("/srv/victim")),
        ("backup", Path("/usr/local/lib/systemd/system/backup.service"), OPERATORS),
        ("backup@one", UNITS / "backup@.service", OPERATORS),
        ("backup", UNITS / "backup.service.d/limits.conf", "[Service]\nNice=5\n"),
        ("deploy-blog", UNITS / "deploy-blog.service", "# deploy-project: blog\n" + OPERATORS),
    ],
)  # fmt: skip
def test_create_refuses_a_service_that_is_not_its_own_before_anything_else(
    deploy_cli, systemctl, source, unit, mode, service, path, content
) -> None:
    unit(path, content)
    before = state()

    result = deploy_cli(*mode, *go_site(source, service_name=service))

    refused(result, f"{service}.service")
    assert state() == before
    assert not Path("/srv/victim").exists() and not Path("/tmp/never-written").exists()
    assert systemctl.calls() == []


def test_create_refuses_the_service_of_another_project(deploy_cli, systemctl, source) -> None:
    record("blog", service_name="shared")
    before = state()

    refused(deploy_cli(*go_site(source, service_name="shared")), "project blog")

    assert state() == before
    assert systemctl.calls() == []


# Units from 1.0.5


def test_a_site_from_1_0_5_keeps_its_unit_until_it_is_deleted(
    old_deploy_cli, deploy_cli, systemctl, source
) -> None:
    succeed(old_deploy_cli(*go_site(source)))
    path = UNITS / "wiki.service"
    written = path.read_text()
    stored = (RECORDS / "wiki").read_bytes()
    assert b"service_name" not in stored
    calls = len(systemctl.calls())

    for command in ("restart", "stop", "start", "update"):
        succeed(deploy_cli(command, "wiki"))

    assert path.read_text() == written
    assert b"service_name" not in (RECORDS / "wiki").read_bytes()
    report = succeed(deploy_cli("delete", "wiki"))
    assert f"deleted systemd_unit_file: {path}" in report
    assert not path.exists()
    assert "wiki" not in {user.pw_name for user in pwd.getpwall()}
    assert [call for call in systemctl.calls()[calls:] if "httpd" not in call] == [
        "restart wiki.service",
        "stop wiki.service",
        "start wiki.service",
        "restart wiki.service",
        "stop wiki.service",
        "disable --now wiki.service",
        "daemon-reload",
    ]


def test_export_and_import_keep_the_service_of_a_site_from_1_0_5(
    old_deploy_cli, deploy_cli, systemctl, source, tmp_path
) -> None:
    succeed(old_deploy_cli(*go_site(source)))
    tmp_path.chmod(0o755)
    succeed(deploy_cli("export", "wiki", cwd=str(tmp_path)))
    assert "service_name" not in json.loads((tmp_path / "wiki").read_text())

    succeed(deploy_cli("import", "wiki", cwd=str(tmp_path)))
    succeed(deploy_cli("restart", "wiki"))

    assert "service_name" not in json.loads((RECORDS / "wiki").read_text())
    others = [call for call in systemctl.calls() if "httpd" not in call]
    assert others[-1] == "restart wiki.service"


@pytest.mark.parametrize("force", [(), ("--force",)])
def test_delete_leaves_a_changed_unit_and_removes_the_rest(
    old_deploy_cli, deploy_cli, systemctl, source, force
) -> None:
    succeed(old_deploy_cli(*go_site(source)))
    path = UNITS / "wiki.service"
    path.write_text(path.read_text() + "# a change of the operator\n")
    changed = path.read_text()
    calls = len(systemctl.calls())

    report = succeed(deploy_cli("delete", "wiki", *force))

    assert path.read_text() == changed
    assert "deleted systemd_unit_file" not in report
    assert f"systemctl disable --now wiki.service; rm {path}" in report
    assert not (RECORDS / "wiki").exists()
    assert not Path("/etc/httpd/conf.sites.d/wiki.example.net.conf").exists()
    assert "wiki" not in {user.pw_name for user in pwd.getpwall()}
    # Its account is going away, and userdel fails while the service runs.
    assert [call for call in systemctl.calls()[calls:] if "httpd" not in call] == [
        "stop wiki.service"
    ]


def test_a_unit_with_the_marker_is_deleted_even_if_it_was_changed(
    old_deploy_cli, deploy_cli, source
) -> None:
    """Later versions render other settings, and an operator may add some."""
    succeed(old_deploy_cli(*go_site(source)))
    path = UNITS / "wiki.service"
    path.write_text("# deploy-project: wiki\n" + path.read_text() + "# a change\n")

    succeed(deploy_cli("delete", "wiki"))

    assert not path.exists()


def test_sshd_replaced_by_1_0_5_comes_back_with_delete(
    old_deploy_cli, deploy_cli, systemctl, source, sshd
) -> None:
    succeed(old_deploy_cli(*go_site(source, "sshd")))
    replaced = UNITS / "sshd.service"
    assert replaced.exists()
    calls = len(systemctl.calls())
    for command in ("restart", "stop", "start", "update"):
        refused(deploy_cli(command, "sshd"), str(sshd))
    assert systemctl.calls()[calls:] == []

    report = succeed(deploy_cli("delete", "sshd"))

    assert not replaced.exists()
    assert sshd.read_text() == SSHD
    # Stopping or disabling would now hit the real sshd.
    assert [call for call in systemctl.calls()[calls:] if "httpd" not in call] == ["daemon-reload"]
    assert "systemctl restart sshd.service" in report


def test_delete_explains_why_an_account_cannot_be_removed(
    old_deploy_cli, deploy_cli, systemctl, source, sshd
) -> None:
    succeed(old_deploy_cli(*go_site(source, "sshd")))
    # userdel fails like this while a process of the user runs. It cannot see that in a container.
    userdel = systemctl.directory / "userdel"
    userdel.write_text("#!/bin/sh\nexit 8\n")
    userdel.chmod(0o755)

    refused(deploy_cli("delete", "sshd"), "systemctl restart sshd.service")


def test_a_failed_backup_keeps_the_service(deploy_cli, systemctl, source) -> None:
    succeed(deploy_cli(*go_site(source)))
    calls = len(systemctl.calls())
    tar = systemctl.directory / "tar"
    tar.write_text("#!/bin/sh\nexit 2\n")
    tar.chmod(0o755)

    refused(deploy_cli("delete", "wiki"), "'deploy restart wiki'")

    assert (UNITS / "deploy-wiki.service").exists()
    succeed(deploy_cli("restart", "wiki"))
    assert [call for call in systemctl.calls()[calls:] if "httpd" not in call] == [
        "stop deploy-wiki.service",
        "restart deploy-wiki.service",
    ]


# Records that name a foreign unit


@pytest.mark.parametrize(
    ("path", "content", "reason"),
    [
        (UNITS / "victim.service", PACKAGED / "sshd.service", "sshd.service"),
        (UNITS / "victim.service", Path("sshd.service"), "sshd.service"),
        (PACKAGED / "victim.service", SSHD, "victim.service"),
        (UNITS / "victim.service", "# deploy-project: blog\n" + OPERATORS, "project blog"),
        (UNITS / "victim.service", Path("/dev/null"), "victim.service"),
    ],
)
def test_no_command_reaches_a_unit_that_belongs_to_somebody_else(
    deploy_cli, systemctl, unit, sshd, path, content, reason
) -> None:
    record(service_name="victim")
    unit(path, content)
    before = state()
    for command in ("restart", "start", "stop", "update"):
        refused(deploy_cli(command, "wiki"), reason)
    assert systemctl.calls() == []
    assert state() == before

    report = succeed(deploy_cli("delete", "wiki"))

    assert not (RECORDS / "wiki").exists()
    assert "victim.service was left alone" in report
    assert service_calls(systemctl) == []
    assert path.is_symlink() == isinstance(content, Path)
    assert path.is_symlink() or path.read_text() == content


def test_a_site_cannot_use_the_unmarked_unit_of_another(
    old_deploy_cli, deploy_cli, systemctl, source
) -> None:
    succeed(old_deploy_cli(*go_site(source)))
    record("thief", service_name="wiki")
    calls = len(systemctl.calls())

    for command in ("restart", "stop"):
        refused(deploy_cli(command, "thief"), "project wiki")
    succeed(deploy_cli("stop", "wiki"))
    succeed(deploy_cli("delete", "thief"))

    assert (UNITS / "wiki.service").exists()
    assert [call for call in systemctl.calls()[calls:] if "httpd" not in call] == [
        "stop wiki.service"
    ]


def test_a_directory_in_place_of_a_unit_is_not_ours(deploy_cli, systemctl) -> None:
    record()
    (UNITS / "wiki.service").mkdir()

    refused(deploy_cli("stop", "wiki"), "wiki.service")
    succeed(deploy_cli("delete", "wiki"))

    assert (UNITS / "wiki.service").is_dir()
    assert service_calls(systemctl) == []


def test_delete_succeeds_if_the_unit_is_already_gone(deploy_cli, systemctl) -> None:
    record()

    report = succeed(deploy_cli("delete", "wiki"))

    assert "wiki.service" in report
    assert service_calls(systemctl) == []


# Adopted sites


@pytest.fixture
def adopt(deploy_cli, source):
    subprocess.run(["useradd", "-m", "wiki"], check=True, capture_output=True)
    subprocess.run(
        ["sudo", "-u", "wiki", "git", "clone", "-q", f"file://{source}", "/home/wiki/checkout"],
        cwd="/", check=True, capture_output=True,
    )  # fmt: skip
    subprocess.run(
        ["sudo", "-u", "wiki", "git", "-C", "/home/wiki/checkout",
         "remote", "set-url", "origin", source],
        check=True,
    )  # fmt: skip
    return lambda **options: deploy_cli(*go_site(source, command="adopt", **options))


@pytest.mark.parametrize(
    ("options", "path", "name"),
    [
        ({}, UNITS / "wiki.service", "wiki"),
        ({"service_name": "my-wiki"}, UNITS / "my-wiki.service", "my-wiki"),
        ({"service_name": "app@wiki"}, UNITS / "app@.service", "app@wiki"),
        ({}, Path("/usr/local/lib/systemd/system/wiki.service"), "wiki"),
    ],
)
def test_an_adopted_service_is_controlled_but_never_removed(
    deploy_cli, systemctl, adopt, unit, options, path, name
) -> None:
    unit(path, OPERATORS)
    succeed(adopt(**options))
    assert json.loads((RECORDS / "wiki").read_text())["service_name"] == name

    for command in ("restart", "stop", "start", "update"):
        succeed(deploy_cli(command, "wiki"))
    report = succeed(deploy_cli("delete", "wiki"))

    assert path.read_text() == OPERATORS
    assert f"{name}.service was left alone" in report
    assert service_calls(systemctl) == [
        f"restart {name}.service",
        f"stop {name}.service",
        f"start {name}.service",
        f"restart {name}.service",
    ]


def test_adopt_accepts_a_linked_unit(deploy_cli, systemctl, adopt, unit) -> None:
    target = unit(Path("/srv/units/wiki.service"), OPERATORS)
    unit(UNITS / "wiki.service", target)

    succeed(adopt())
    succeed(deploy_cli("stop", "wiki"))

    assert service_calls(systemctl) == ["stop wiki.service"]


def test_adopt_says_that_a_service_is_missing(adopt) -> None:
    assert "no unit file wiki.service" in succeed(adopt())


def test_adopt_refuses_a_system_service(systemctl, adopt, sshd) -> None:
    before = state()

    refused(adopt(service_name="sshd"), str(sshd))

    assert state() == before
    assert systemctl.calls() == []


def test_import_refuses_a_system_service_and_names_a_changed_one(
    deploy_cli, systemctl, adopt, unit, sshd, tmp_path
) -> None:
    tmp_path.chmod(0o755)
    file = tmp_path / "wiki"
    fields = record(service_name="deploy-wiki")
    unit(UNITS / "wiki.service", OPERATORS)
    file.write_text(json.dumps({**fields, "service_name": "sshd"}))
    before = state()
    refused(deploy_cli("import", "wiki", cwd=str(tmp_path)), str(sshd))
    assert state() == before

    del fields["service_name"]
    file.write_text(json.dumps(fields))
    report = succeed(deploy_cli("import", "wiki", cwd=str(tmp_path)))

    assert "deploy-wiki.service" in report and "wiki.service" in report
    assert service_calls(systemctl) == []


# Writing


def test_a_second_create_after_a_failure_replaces_its_own_unit(deploy_cli, source, unit) -> None:
    unit(UNITS / "deploy-wiki.service", "# deploy-project: wiki\n[Service]\n")

    succeed(deploy_cli(*go_site(source)))

    assert "ExecStart=/home/wiki/checkout/wiki\n" in (UNITS / "deploy-wiki.service").read_text()


def test_the_unit_is_valid_and_previews_show_it(deploy_cli, source, tmp_path) -> None:
    stage = tmp_path / "stage"
    succeed(deploy_cli("--configtest", str(stage), *go_site(source)))
    succeed(deploy_cli(*go_site(source)))

    path = UNITS / "deploy-wiki.service"
    assert (stage / "etc/systemd/system/deploy-wiki.service").read_bytes() == path.read_bytes()
    binary = Path("/home/wiki/checkout/wiki")
    binary.chmod(0o755)
    checked = subprocess.run(
        ["systemd-analyze", "verify", "--man=no", path], capture_output=True, text=True, check=False
    )
    assert "deploy-wiki" not in checked.stderr, checked.stderr


# The limits of Go services


def verify(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["systemd-analyze", "verify", "--man=no", path], capture_output=True, text=True, check=False
    )


def exposure(path: Path) -> subprocess.CompletedProcess[str]:
    """Fails if systemd rates the unit worse than 5.0 of 10. One without limits gets over 9."""
    return subprocess.run(
        ["systemd-analyze", "security", "--offline=true", "--threshold=50", "--no-pager", path],
        capture_output=True, text=True, check=False,
    )  # fmt: skip


@pytest.mark.parametrize("home", ["/home/wiki", "/srv/wiki", "/var/lib/wiki"])
def test_systemd_accepts_the_limits_for_each_home(deploy_cli, source, home) -> None:
    try:
        succeed(deploy_cli(*go_site(source, home=home)))
        (Path(home) / "checkout/wiki").chmod(0o755)
        path = UNITS / "deploy-wiki.service"

        checked = verify(path)
        assert "deploy-wiki" not in checked.stderr, checked.stderr
        rated = exposure(path)
        assert rated.returncode == 0, rated.stdout
        assert f"BindPaths={home}\n" in path.read_text()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_systemd_reads_escaped_paths_as_they_are_meant(tmp_path) -> None:
    home = tmp_path / "a %h $HOME ;b"
    binary = home / "checkout/wiki"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n")
    project = GoSiteProject(
        name="wiki", project_type="go_site", hostname="wiki.example.net", source_type="git",
        source="https://example.net/wiki.git", username="root", project_dir="checkout",
        upstream_port=3001, home="/home/wiki",
    )  # fmt: skip
    # The validation refuses this home.
    object.__setattr__(project, "home", str(home))
    path = tmp_path / "wiki.service"
    path.write_text(render_go_site_service(project))

    # systemd looks for the program, so this shows which path it understood.
    assert f"{binary} is not executable" in verify(path).stderr
    binary.chmod(0o755)
    assert "wiki.service" not in verify(path).stderr


def test_restart_confine_limits_a_site_from_1_0_5_and_back(
    old_deploy_cli, deploy_cli, systemctl, source
) -> None:
    succeed(old_deploy_cli(*go_site(source)))
    path = UNITS / "wiki.service"
    saved = UNITS / "wiki.service.before-confine"
    path.chmod(0o640)
    old = path.read_text()
    before = state()
    succeed(deploy_cli("--dry-run", "restart", "wiki", "--confine"))
    assert state() == before
    assert exposure(path).returncode != 0
    calls = len(systemctl.calls())

    report = succeed(deploy_cli("restart", "wiki", "--confine"))

    assert f"systemd_unit_file: {path}\n" in report
    assert f"previous_unit_file: {saved}\n" in report
    assert "ProtectSystem=strict\n" in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o640
    assert saved.read_text() == old
    assert saved.stat().st_mode & 0o777 == 0o640
    assert exposure(path).returncode == 0
    assert [call for call in systemctl.calls()[calls:] if "httpd" not in call] == [
        "daemon-reload",
        "restart wiki.service",
        *["is-active --quiet wiki.service"] * 5,
    ]
    # A second run keeps what the first one saved.
    succeed(deploy_cli("restart", "wiki", "--confine"))
    assert saved.read_text() == old

    succeed(deploy_cli("delete", "wiki"))
    assert not path.exists() and not saved.exists()


@pytest.mark.parametrize("failing", ["is-active*", "restart?wiki*"])
def test_restart_confine_says_if_the_service_does_not_run(
    old_deploy_cli, deploy_cli, systemctl, source, failing
) -> None:
    succeed(old_deploy_cli(*go_site(source)))
    path = UNITS / "wiki.service"
    old = path.read_text()
    script = systemctl.directory / "systemctl"
    working = script.read_text()
    script.write_text(f'{working}case "$*" in {failing}) exit 3 ;; esac\n')

    result = deploy_cli("restart", "wiki", "--confine")

    refused(result, "journalctl -u wiki.service")
    back = result.stderr.partition("To go back to the old unit: ")[2].splitlines()[0]
    script.write_text(working)
    subprocess.run(["sh", "-c", back.replace("systemctl", str(script))], check=True)
    assert path.read_text() == old
    assert not (UNITS / "wiki.service.before-confine").exists()


def test_restart_confine_keeps_the_limits_if_apache_does_not_start(
    old_deploy_cli, deploy_cli, systemctl, source
) -> None:
    succeed(old_deploy_cli(*go_site(source)))
    path = UNITS / "wiki.service"
    old = path.read_text()
    with (systemctl.directory / "systemctl").open("a") as script:
        script.write('case "$*" in restart?httpd*) exit 1 ;; esac\n')

    result = deploy_cli("restart", "wiki", "--confine")

    saved = UNITS / "wiki.service.before-confine"
    refused(result, f"wiki.service keeps its new limits. The old file is {saved}.")
    assert saved.read_text() == old and path.read_text() != old


def test_restart_confine_keeps_a_unit_saved_earlier(old_deploy_cli, deploy_cli, source) -> None:
    succeed(old_deploy_cli(*go_site(source)))
    saved = UNITS / "wiki.service.before-confine"
    saved.write_text("something else\n")
    before = state()

    refused(deploy_cli("restart", "wiki", "--confine"), str(saved))

    assert state() == before


def test_restart_confine_refuses_the_unit_of_an_adopted_site(deploy_cli, systemctl, unit) -> None:
    record()
    unit(UNITS / "wiki.service", OPERATORS)
    before = state()

    refused(deploy_cli("restart", "wiki", "--confine"), "not written by deploy")

    assert state() == before
    assert systemctl.calls() == []
