"""The limits that systemd puts on Go sites, and the command that gives them to an old one."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deploy.cli import main
from deploy.errors import ProjectValidationError, ServiceUnitError
from deploy.models import GoSiteProject
from deploy.systemd import render_go_site_service

UNIT_FROM_1_0_5 = """\
[Unit]
Description=wiki.example.net Go service
After=network.target

[Service]
Type=simple
User=wiki
Group=wiki
WorkingDirectory=/home/wiki/checkout
ExecStart=/home/wiki/checkout/wiki
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""
MARKER = "# deploy-project: wiki\n"


def site(**fields) -> GoSiteProject:
    """A site whose fields skip the validation, so that the renderer stands alone."""
    project = GoSiteProject(
        name="wiki", project_type="go_site", hostname="wiki.example.net", source_type="git",
        source="https://example.net/wiki.git", username="wiki", project_dir="checkout",
        upstream_port=3001, home="/home/wiki",
    )  # fmt: skip
    for field, value in fields.items():
        object.__setattr__(project, field, value)
    return project


class Preview:
    """`deploy --configtest` on a machine whose only unit is the one staged here."""

    def __init__(self, root: Path) -> None:
        self.stage = root / "stage"
        self.records = root / "projects"
        self.records.mkdir()
        self.unit = self.stage / "etc/systemd/system/wiki.service"
        self.unit.parent.mkdir(parents=True)
        self.saved = self.unit.with_name("wiki.service.before-confine")

    def record(self, **fields: object) -> None:
        data = {
            "type": "go_site", "project": "wiki", "hostname": "wiki.example.net",
            "source_type": "git", "source": "https://example.net/wiki.git", "username": "wiki",
            "project_dir": "checkout", "home": "/home/wiki", "upstream_port": 3001, **fields,
        }  # fmt: skip
        (self.records / "wiki").write_text(json.dumps(data), encoding="utf-8")

    def run(self, *args: str) -> int:
        return main(["--configtest", str(self.stage), "--project-dir", str(self.records), *args])

    def service_commands(self) -> list[str]:
        log = (self.stage / "cmdlog.sh").read_text(encoding="utf-8")
        words = ("wiki.service", "daemon-reload")
        return [line for line in log.splitlines() if any(word in line for word in words)]


@pytest.fixture
def preview(tmp_path) -> Preview:
    found = Preview(tmp_path)
    found.record()
    return found


def test_create_writes_a_confined_unit(tmp_path) -> None:
    stage = tmp_path / "stage"
    arguments = [
        "--configtest", str(stage), "--project-dir", str(tmp_path / "projects"),
        "create", "go", "wiki", "--hostname=wiki.example.net", "--source-type=git",
        "--source=https://example.net/wiki.git", "--username=wiki", "--upstream-port=3001",
        "--home=/home/wiki",
    ]  # fmt: skip
    assert main(arguments) == 0

    unit = (stage / "etc/systemd/system/deploy-wiki.service").read_text(encoding="utf-8")
    assert unit.splitlines()[1] == "# deploy-project: wiki"
    for line in (
        "User=wiki",
        "WorkingDirectory=/home/wiki/checkout",
        "ExecStart=/home/wiki/checkout/wiki",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "AmbientCapabilities=",
        "ProtectSystem=strict",
        "ProtectHome=tmpfs",
        "BindPaths=/home/wiki",
        "Environment=HOME=/home/wiki",
        "PrivateTmp=yes",
        "PrivateDevices=yes",
    ):
        assert line in unit.splitlines()


def test_values_are_escaped_even_if_validation_let_them_through() -> None:
    # `%h` is the home of root for systemd. A space ends a path unless it is quoted.
    unit = render_go_site_service(site(home="/srv/a %h$HOME", hostname="50%n.example.net"))

    assert "Description=50%%n.example.net Go service\n" in unit
    assert "WorkingDirectory=/srv/a %%h$HOME/checkout\n" in unit
    assert 'ExecStart="/srv/a %%h$HOME/checkout/wiki"\n' in unit
    assert 'BindPaths="/srv/a %%h$HOME"\n' in unit
    assert 'Environment="HOME=/srv/a %%h$HOME"\n' in unit


@pytest.mark.parametrize(
    "fields",
    [
        {"home": '/srv/a"b'},
        {"home": "/srv/a'b"},
        {"home": "/srv/a\\"},
        {"home": "/srv/a:/etc"},
        {"home": "/srv/a\nUser=root"},
        {"home": None},
        {"name": "wiki\nUser=root"},
        {"username": "wiki\nUser=root"},
        {"hostname": "x\\"},
        {"binary_name": "wiki\r"},
        {"project_dir": "checkout "},
    ],
)
def test_values_that_systemd_cannot_take_are_refused(fields) -> None:
    with pytest.raises(ProjectValidationError):
        render_go_site_service(site(**fields))


@pytest.mark.parametrize("old", [UNIT_FROM_1_0_5, MARKER + UNIT_FROM_1_0_5])
def test_restart_confine_replaces_the_unit_and_keeps_the_old_one(preview, old, capsys) -> None:
    preview.unit.write_text(old, encoding="utf-8")

    assert preview.run("restart", "wiki", "--confine") == 0

    assert preview.unit.read_text("utf-8") == render_go_site_service(site())
    assert preview.saved.read_text("utf-8") == old
    assert preview.service_commands() == [
        "systemctl daemon-reload",
        "systemctl restart wiki.service",
        "systemctl is-active --quiet wiki.service",
    ]
    out = capsys.readouterr().out
    assert f"systemd_unit_file: {preview.unit}\n" in out
    assert f"previous_unit_file: {preview.saved}\n" in out


@pytest.mark.parametrize("command", ["restart", "start", "stop", "update"])
def test_other_commands_leave_an_old_unit_as_it_is(preview, command) -> None:
    preview.unit.write_text(UNIT_FROM_1_0_5, encoding="utf-8")

    assert preview.run(command, "wiki") == 0

    assert preview.unit.read_text("utf-8") == UNIT_FROM_1_0_5
    assert not preview.saved.exists()
    assert "systemctl daemon-reload" not in preview.service_commands()


def test_restart_confine_changes_nothing_the_second_time(preview, capsys) -> None:
    preview.unit.write_text(render_go_site_service(site()), encoding="utf-8")

    assert preview.run("restart", "wiki", "--confine") == 0

    assert not preview.saved.exists()
    assert "systemctl daemon-reload" not in preview.service_commands()
    assert "already" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("unit", "reason"),
    [
        (None, "no unit file"),
        (UNIT_FROM_1_0_5.replace("RestartSec=5", "RestartSec=9"), "deploy-project: wiki"),
        (MARKER + UNIT_FROM_1_0_5 + "Environment=KEY=hunter2\n", "line 17 (Environment)"),
        (f"# deploy-project: blog\n{UNIT_FROM_1_0_5}", "project blog"),
    ],
)
def test_restart_confine_refuses_a_unit_that_is_not_only_its_own(preview, unit, reason) -> None:
    if unit is not None:
        preview.unit.write_text(unit, encoding="utf-8")

    with pytest.raises(ServiceUnitError) as refused:
        preview.run("restart", "wiki", "--confine")

    assert reason in str(refused.value)
    # It can be a password.
    assert "hunter2" not in str(refused.value)
    assert (preview.unit.read_text("utf-8") if unit is not None else None) == unit
    assert not preview.saved.exists()
    assert not (preview.stage / "cmdlog.sh").exists()


def test_restart_confine_is_only_for_go_sites(preview) -> None:
    (preview.records / "www").write_text(
        '{"type":"proxy","project":"www","hostname":"www.example.net","upstream_port":3000}',
        encoding="utf-8",
    )
    with pytest.raises(ServiceUnitError, match="only go sites"):
        preview.run("restart", "www", "--confine")


def test_the_documented_unit_is_the_real_one() -> None:
    document = Path(__file__).parents[1] / "docs/04-site-types.md"
    unit = render_go_site_service(site(hostname="wiki.snackbag.net"))
    assert f"```ini\n{unit}```\n" in document.read_text("utf-8")
