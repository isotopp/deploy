"""Passwords and tokens in source addresses, tested through the command line."""

import json
from pathlib import Path

import pytest

from deploy.cli import main
from deploy.errors import CommandExecutionError, ProjectValidationError
from deploy.runner import CommandRunner
from deploy.runtime import ExecutionContext, RunMode

# Parts of it must not appear either.
MARKER = "ghpMARKERtoken"
DRY_RUN = ("--dry-run",)
CONFIGTEST = ("--configtest", "stage")
CREDENTIALS = [
    f"https://{MARKER}@github.com/example/site.git",
    f"https://kris:{MARKER}@github.com/example/site.git",
    f"https://{MARKER}:x-oauth-basic@github.com/example/site.git",
    f"https://kris:{MARKER}'\"$@github.com/example/site.git",
    f"https://git.example.net/site.git?private_token={MARKER}",
    f"ssh://git:{MARKER}@github.com/example/site.git",
    f"kris:{MARKER}@github.com:example/site.git",
    f"{MARKER}:x-oauth-basic@github.com/example/site.git",
]
CLEAN = [
    "https://github.com/example/site.git",
    "https://git.example.net/~kris/site@2.git",
    "git@github.com:example/site.git",
    "ssh://git@github.com/example/site.git",
    "ssh://kris@git.example.net:2222/site.git",
    "github-work:example/site.git",
    "/srv/git/site@2.git",
]
TYPES = {"static": "static_site", "wsgi": "wsgi_site", "go": "go_site"}


class Host:
    """A temporary server below the current directory."""

    record = Path("server/projects/site")

    def run(self, *argv: str, options: tuple[str, ...] = CONFIGTEST) -> int:
        return main(
            [
                *options,
                "--project-dir", "server/projects",
                "--apache-sites-dir", "server/sites",
                "--apache-tls-config", "server/ssldomain.conf",
                *argv,
            ]
        )  # fmt: skip

    def store(self, source: str, kind: str = "static", path: Path | None = None) -> None:
        record = {
            "type": TYPES[kind], "project": "site", "hostname": "site.example.net",
            "source_type": "git", "source": source, "username": "site-owner",
            "home": "/home/site-owner", "project_dir": "checkout", "managed_user": True,
            "managed_checkout": True,
        }  # fmt: skip
        if kind == "go":
            record["upstream_port"] = 3000
        (path or self.record).write_text(json.dumps(record), encoding="utf-8")

    def files(self) -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in Path().rglob("*") if path.is_file()}

    def new_text(self, before: dict[Path, bytes]) -> str:
        return "".join(
            f"{path}\n{content.decode()}\n"
            for path, content in self.files().items()
            if before.get(path) != content
        )


@pytest.fixture
def host(tmp_path, monkeypatch) -> Host:
    monkeypatch.chdir(tmp_path)
    Host.record.parent.mkdir(parents=True)
    Path("server/sites").mkdir()
    return Host()


def new_site(command: str, kind: str, source: str) -> list[str]:
    port = ["--upstream-port", "3000"] if kind == "go" else []
    return [
        command, kind, "site", "--hostname", "site.example.net", "--source-type", "git",
        f"--source={source}", "--username", "site-owner", "--home", "/home/site-owner", *port,
    ]  # fmt: skip


def assert_explained(message: str) -> None:
    assert MARKER not in message
    assert "deploy key" in message and "git@github.com:" in message
    assert "docs/04-site-types.md#private-repositories" in message


@pytest.mark.parametrize("command", ["create", "adopt"])
@pytest.mark.parametrize("source", CREDENTIALS)
def test_sr14_new_sites_refuse_credentials(host, capsys, command, source) -> None:
    for kind in TYPES:
        for options in (DRY_RUN, CONFIGTEST, ("--json", *DRY_RUN), ("--verbose", *CONFIGTEST)):
            with pytest.raises(ProjectValidationError) as caught:
                host.run(*new_site(command, kind, source), options=options)
            assert_explained(str(caught.value))

    output = capsys.readouterr()
    assert MARKER not in output.out + output.err
    assert host.files() == {}


@pytest.mark.parametrize("source", CREDENTIALS)
def test_sr14_import_refuses_credentials(host, capsys, source) -> None:
    host.store(source, path=Path("site"))
    before = host.files()

    for options in (DRY_RUN, CONFIGTEST):
        with pytest.raises(ProjectValidationError) as caught:
            host.run("import", "site", options=options)
        assert_explained(str(caught.value))

    output = capsys.readouterr()
    assert MARKER not in output.out + output.err
    assert host.files() == before


def test_sr14_import_refuses_credentials_in_the_old_github_field(host) -> None:
    host.store(CREDENTIALS[0], path=Path("site"))
    record = json.loads(Path("site").read_text())
    record["github"] = record.pop("source")
    Path("site").write_text(json.dumps(record))

    with pytest.raises(ProjectValidationError) as caught:
        host.run("import", "site")

    assert_explained(str(caught.value))


@pytest.mark.parametrize("source", CLEAN)
def test_addresses_without_credentials_stay_valid_and_visible(host, capsys, source) -> None:
    assert host.run(*new_site("create", "static", source), options=("--json", *CONFIGTEST)) == 0
    assert json.loads(capsys.readouterr().out)["project"]["source"] == source
    assert host.run(*new_site("adopt", "static", source)) == 0
    host.store(source)
    assert host.run("update", "site") == 0
    assert "warning" not in capsys.readouterr().err
    assert host.run("export", "site", options=()) == 0
    assert host.run("import", "site") == 0
    assert json.loads(Path("stage/server/projects/site").read_text())["source"] == source


@pytest.mark.parametrize("source", CREDENTIALS)
@pytest.mark.parametrize("kind", TYPES)
def test_sr14_existing_records_work_without_showing_credentials(
    host, capsys, kind, source
) -> None:
    host.store(source, kind)
    before = host.files()

    for command in ("show", "restart", "start", "update", "stop", "logs", "delete"):
        for flags in ((), ("--json",), ("--verbose",)):
            for mode in (DRY_RUN, CONFIGTEST):
                assert host.run(command, "site", options=(*flags, *mode)) == 0
                output = capsys.readouterr()
                assert MARKER not in output.out + output.err
                if flags == ("--json",):
                    shown = json.loads(output.out)["project"]["source"]
                    assert "<hidden>" in shown and "example" in shown
                if command in ("show", "restart", "start", "update"):
                    assert "warning: the source of project site contains a password" in output.err
                    assert "server/projects/site" in output.err
    assert MARKER not in host.new_text(before)
    assert before.items() <= host.files().items()


def test_sr14_show_projects_names_records_with_credentials(host, capsys) -> None:
    host.store(CREDENTIALS[0])

    assert host.run("show", "projects", options=("--json",)) == 0

    output = capsys.readouterr()
    assert json.loads(output.out) == [{"name": "site", "type": "static_site"}]
    assert "the source of project site contains a password or token" in output.err
    assert MARKER not in output.err


def test_a_hidden_credential_is_not_mistaken_for_an_address(host, capsys) -> None:
    for source in CREDENTIALS:
        host.store(source)
        assert host.run("show", "site", options=("--json",)) == 0
        shown = json.loads(capsys.readouterr().out)["project"]["source"]
        with pytest.raises(ProjectValidationError, match="password or token"):
            host.run(*new_site("create", "static", shown))


@pytest.mark.parametrize("source", CREDENTIALS)
def test_sr14_export_refuses_credentials_until_corrected(host, capsys, source) -> None:
    host.store(source)
    before = host.files()

    with pytest.raises(ProjectValidationError) as caught:
        host.run("export", "site", options=())

    message = str(caught.value)
    assert MARKER not in message
    assert "server/projects/site" in message
    assert "docs/06-upgrading-from-1.0.5.md#a-token-in-the-repository-address" in message
    assert host.files() == before

    host.store(CLEAN[0])
    assert host.run("export", "site", options=()) == 0
    assert json.loads(Path("site").read_text())["source"] == CLEAN[0]


def test_sr14_a_credential_in_another_field_is_not_repeated(host) -> None:
    argv = new_site("create", "static", CLEAN[0])
    argv[argv.index("site.example.net")] = CREDENTIALS[0]

    with pytest.raises(ProjectValidationError, match="hostname") as caught:
        host.run(*argv)

    assert MARKER not in str(caught.value)


# No command of the previous tests has an address among its arguments. An updater may have one.
@pytest.mark.parametrize("username", [None, "site-owner"])
@pytest.mark.parametrize("source", CREDENTIALS)
def test_the_command_log_says_that_a_credential_is_missing(tmp_path, source, username) -> None:
    runner = CommandRunner(ExecutionContext(mode=RunMode.CONFIGTEST, configtest_prefix=tmp_path))

    runner.run(["true"], cwd=Path("/srv"), username=username)
    runner.run(["git", "fetch", source], cwd=Path("/srv"), username=username)

    log = (tmp_path / "cmdlog.sh").read_text(encoding="utf-8")
    assert MARKER not in log
    assert log.count("does not work as it is") == 1
    assert log.index("true") < log.index("does not work as it is") < log.index("git fetch")


def test_a_command_gets_the_credential_that_its_error_hides(tmp_path) -> None:
    runner = CommandRunner(ExecutionContext(mode=RunMode.LIVE))
    script = 'printf %s "$1" > "$2"; exit 1'

    with pytest.raises(CommandExecutionError) as caught:
        runner.run(["sh", "-c", script, "sh", CREDENTIALS[0], str(tmp_path / "seen")])

    assert (tmp_path / "seen").read_text() == CREDENTIALS[0]
    assert MARKER not in str(caught.value)
