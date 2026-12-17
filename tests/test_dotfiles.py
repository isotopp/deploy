"""The option that lets hidden addresses through to an application, tested on the command line."""

import json
from pathlib import Path

import pytest

from deploy.cli import main
from deploy.errors import ProjectValidationError

HOSTNAME = "app.example.net"
SOURCE_OPTIONS = (
    "--source-type", "git",
    "--source", "https://git.example.net/app.git",
    "--username", "app",
    "--home", "/home/app",
)  # fmt: skip
OPTIONS = {
    "wsgi": SOURCE_OPTIONS,
    "go": (*SOURCE_OPTIONS, "--upstream-port", "3001"),
    "static": SOURCE_OPTIONS,
    "proxy": ("--upstream-port", "3001"),
    "redirect": ("--to-hostname", "www.example.net"),
    "custom": ("--config-file", "app.conf"),
}
RECORD = {
    "project": "app",
    "hostname": HOSTNAME,
    "source_type": "git",
    "source": "https://git.example.net/app.git",
    "username": "app",
    "project_dir": "checkout",
    "home": "/home/app",
    "managed_user": False,
    "managed_checkout": False,
}
RECORDS = {
    "wsgi": {**RECORD, "type": "wsgi_site"},
    "go": {**RECORD, "type": "go_site", "upstream_port": 3001},
}
# Every line of the site file that Apache reads, without and with the option.
SITES = {
    "wsgi": (
        [
            f"Define check-links-{HOSTNAME} /home/app",
            f"Use PyApp {HOSTNAME} app /home/app/checkout app app",
        ],
        [
            f"Define check-links-{HOSTNAME} /home/app",
            f"Define allow-dotfiles-{HOSTNAME}",
            f"Use PyApp {HOSTNAME} app /home/app/checkout app app",
        ],
    ),
    "go": (
        [f"Define refuse-dotfiles-{HOSTNAME}", f"Use ProxyVHost {HOSTNAME} 3001"],
        [f"Use ProxyVHost {HOSTNAME} 3001"],
    ),
}


@pytest.fixture
def projects(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    directory = tmp_path / "projects"
    directory.mkdir()
    return directory


def run(projects: Path, *argv: str, stage: bool = False) -> int:
    root = projects.parent
    mode = ("--configtest", str(root / "stage")) if stage else ()
    paths = (
        "--project-dir", str(projects),
        "--apache-sites-dir", str(root / "sites"),
        "--apache-tls-config", str(root / "ssldomain.conf"),
    )  # fmt: skip
    return main([*mode, *paths, *argv])


def directives(site: str) -> list[str]:
    lines = (" ".join(line.split()) for line in site.splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def staged_results(projects: Path) -> tuple[dict[str, object], list[str]]:
    """The project record and the Apache directives that the command wrote."""
    stage = projects.parent / "stage"
    site = projects.parent / "sites" / f"{HOSTNAME}.conf"
    record, content = (
        (stage / path.relative_to("/")).read_text(encoding="utf-8")
        for path in (projects / "app", site)
    )
    return json.loads(record), directives(content)


@pytest.mark.parametrize("project_type", ["wsgi", "go"])
@pytest.mark.parametrize("command", ["create", "adopt"])
def test_dotfiles_are_refused_unless_asked_for(projects, command, project_type) -> None:
    argv = (command, project_type, "app", "--hostname", HOSTNAME, *OPTIONS[project_type])

    assert run(projects, *argv, stage=True) == 0
    record, site = staged_results(projects)
    assert "allow_dotfiles" not in record
    assert site == SITES[project_type][0]


@pytest.mark.parametrize("project_type", ["wsgi", "go"])
@pytest.mark.parametrize("command", ["create", "adopt"])
def test_the_option_is_stored_and_rendered(projects, command, project_type) -> None:
    argv = (command, project_type, "app", "--hostname", HOSTNAME, *OPTIONS[project_type])

    assert run(projects, *argv, "--allow-dotfiles", stage=True) == 0
    record, site = staged_results(projects)
    assert record["allow_dotfiles"] is True
    assert site == SITES[project_type][1]


@pytest.mark.parametrize(
    ("command", "project_type"),
    [
        ("create", "static"),
        ("adopt", "static"),
        ("create", "proxy"),
        ("create", "redirect"),
        ("create", "custom"),
    ],
)
def test_other_types_refuse_the_option(projects, capsys, command, project_type) -> None:
    argv = (command, project_type, "app", "--hostname", HOSTNAME, *OPTIONS[project_type])

    with pytest.raises(SystemExit) as stopped:
        run(projects, *argv, "--allow-dotfiles", stage=True)

    assert stopped.value.code == 2
    assert "unrecognized arguments: --allow-dotfiles" in capsys.readouterr().err


@pytest.mark.parametrize("project_type", ["wsgi", "go"])
@pytest.mark.parametrize("fields", [{}, {"allow_dotfiles": False}, {"allow_dotfiles": True}])
def test_show_displays_the_setting(projects, capsys, project_type, fields) -> None:
    allowed = fields.get("allow_dotfiles", False)
    record = {**RECORDS[project_type], **fields}
    (projects / "app").write_text(json.dumps(record), encoding="utf-8")

    assert run(projects, "show", "app") == 0
    expected = "allowed" if allowed else "refused"
    assert f"dotfiles: {expected}\n" in capsys.readouterr().out

    assert run(projects, "--json", "show", "app") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project"]["allow_dotfiles"] is allowed
    assert directives(payload["apache_site"]["content"]) == SITES[project_type][allowed]


@pytest.mark.parametrize("project_type", ["wsgi", "go"])
@pytest.mark.parametrize("fields", [{}, {"allow_dotfiles": True}])
def test_export_and_import_keep_the_setting(projects, project_type, fields) -> None:
    record = {**RECORDS[project_type], **fields}
    (projects / "app").write_text(json.dumps(record), encoding="utf-8")

    assert run(projects, "export", "app") == 0
    exported = json.loads(Path("app").read_text(encoding="utf-8"))
    (projects / "app").unlink()
    assert run(projects, "import", "app", stage=True) == 0

    assert exported == record
    assert staged_results(projects) == (record, SITES[project_type][bool(fields)])


@pytest.mark.parametrize("project_type", ["wsgi", "go"])
@pytest.mark.parametrize("value", ["true", 1, 0, None, []])
def test_refuses_a_setting_that_is_not_a_boolean(projects, project_type, value) -> None:
    record = {**RECORDS[project_type], "allow_dotfiles": value}
    (projects / "app").write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(ProjectValidationError, match="allow_dotfiles"):
        run(projects, "show", "app")
