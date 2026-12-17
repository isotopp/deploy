"""What an operator and a script see when `deploy` fails, tested through the real entry point."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

MARKER = "ghpMARKERtoken"
PROXY = {"type": "proxy", "project": "site", "hostname": "site.example.net", "upstream_port": 3000}
STATIC = {
    "type": "static_site", "project": "site", "hostname": "site.example.net",
    "source_type": "git", "source": "https://example.net/site.git", "username": "nobody-here",
    "home": "/home/nobody-here", "project_dir": "checkout",
}  # fmt: skip
CUSTOM = {"type": "custom", "project": "site", "hostname": "site.example.net", "config": True}
CREATE_PROXY = (
    "create", "proxy", "wiki", "--hostname", "wiki.example.net", "--upstream-port", "3000",
)  # fmt: skip
CREATE_STATIC = (
    "create", "static", "wiki", "--hostname", "wiki.example.net", "--source-type", "local_git",
    "--username", "wiki", "--source",
)  # fmt: skip
EMAIL = ("--admin-email", "operator@deploy-tests.arpa")
# Python warns about its own -m option here, because the package imports deploy.cli too.
DEPLOY = (sys.executable, "-P", "-W", "ignore::RuntimeWarning", "-m", "deploy.cli")
IS_ROOT = os.geteuid() == 0
as_normal_user = pytest.mark.skipif(IS_ROOT, reason="root ignores permissions")


class Host:
    """A server whose Apache files are all below a temporary directory, and a normal user."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.projects = root / "projects"
        self.programs = root / "bin"
        self.work = root / "work"
        for directory in (self.projects, self.programs, self.work, root / "sites"):
            directory.mkdir()
        self.program("systemctl", "echo systemctl speaks")

    @property
    def paths(self) -> tuple[str, ...]:
        return (
            "--project-dir", str(self.projects),
            "--apache-sites-dir", str(self.root / "sites"),
            "--apache-tls-config", str(self.root / "ssldomain.conf"),
        )  # fmt: skip

    @property
    def environment(self) -> dict[str, str]:
        return {**os.environ, "PATH": f"{self.programs}:/usr/bin:/bin"}

    def program(self, name: str, script: str) -> None:
        path = self.programs / name
        path.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        path.chmod(0o755)

    def store(self, record: object, name: str = "site") -> Path:
        path = self.projects / name
        path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def run(
        self, *argv: str, paths: tuple[str, ...] | None = None, **options
    ) -> subprocess.CompletedProcess[str]:
        paths = self.paths if paths is None else paths
        arguments: dict[str, Any] = {
            "cwd": self.work, "env": self.environment, "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True, "timeout": 60,
            **options,
        }  # fmt: skip
        return subprocess.run([*DEPLOY, *paths, *argv], **arguments)

    def files(self) -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}


@pytest.fixture
def host(tmp_path) -> Host:
    return Host(tmp_path)


def assert_explained(result: subprocess.CompletedProcess[str], *parts: str) -> None:
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert result.stderr.startswith("error: ") or "\nerror: " in result.stderr
    for part in parts:
        assert part in result.stderr


def assert_fails(
    host: Host, *argv: str, parts: tuple[str, ...], type: str, leftover: Path | None = None,
    **options,
) -> None:  # fmt: skip
    """Check the text, the JSON document and --verbose of one failing command.

    `leftover` is a record that each failed `create` leaves and that would stop the next one.
    """

    def run(*flags: str) -> subprocess.CompletedProcess[str]:
        result = host.run(*flags, *argv, **options)
        if leftover is not None:
            leftover.unlink()
        return result

    plain = run()
    assert_explained(plain, *parts)
    assert plain.stdout == ""

    as_json = run("--json")
    assert_explained(as_json, *parts)
    document = json.loads(as_json.stdout)
    assert document["error"]["type"] == type
    text = " ".join([document["error"]["message"], *document["error"]["notes"]])
    for part in parts:
        assert part in text

    verbose = run("--verbose")
    assert verbose.returncode == 1
    assert "Traceback (most recent call last)" in verbose.stderr
    # The explanation comes last, where a reader looks first.
    assert verbose.stderr.rindex("\nerror: ") > verbose.stderr.rindex("Traceback")


# Errors by type


def test_sr21_a_missing_project(host) -> None:
    for command in ("show", "export", "logs", "restart", "start", "stop", "update", "delete"):
        assert_fails(
            host, command, "nosuch", parts=("nosuch", "deploy show projects"),
            type="project_not_found",
        )  # fmt: skip


def test_sr21_an_invalid_record_names_its_file(host) -> None:
    record = host.store({**PROXY, "hostname": None})
    for command in ("show", "export", "logs", "restart", "start", "stop", "update"):
        assert_fails(
            host, command, "site", parts=("hostname", str(record)), type="project_validation"
        )
    record.write_text("{", encoding="utf-8")
    assert_fails(
        host, "show", "site", parts=("not valid JSON", str(record)), type="project_validation"
    )


@pytest.mark.parametrize("content", [b"{", b'"\xff"', b"[" * 100_000])
def test_sr21_an_import_file_that_is_not_json(host, content) -> None:
    (host.work / "site").write_bytes(content)
    assert_fails(
        host, "import", "site", parts=("import file site", "not valid JSON"),
        type="import_preflight",
    )  # fmt: skip


def test_sr21_a_missing_import_file(host) -> None:
    assert_fails(
        host, "import", "site", parts=("site does not exist", str(host.work)),
        type="project_not_found",
    )  # fmt: skip


def test_sr21_a_missing_file(host) -> None:
    assert_fails(
        host, "create", "custom", "wiki", "--hostname", "wiki.example.net",
        "--config-file", "nosuch.conf", parts=("nosuch.conf", "does not exist"), type="file",
    )  # fmt: skip
    assert host.files().keys() == {host.programs / "systemctl"}


@pytest.mark.parametrize("command", ["show", "export"])
def test_sr21_a_fragment_that_is_not_text(host, command) -> None:
    host.store(CUSTOM)
    fragment = host.projects / "site.conf"
    fragment.write_bytes(b"\xff\xfe")
    assert_fails(host, command, "site", parts=(str(fragment), "UTF-8"), type="file_content")


def test_sr21_a_config_file_that_is_not_text(host) -> None:
    (host.work / "wiki.conf").write_bytes(b"\xff\xfe")
    assert_fails(
        host, "create", "custom", "wiki", "--hostname", "wiki.example.net",
        "--config-file", "wiki.conf", parts=("wiki.conf", "UTF-8"), type="file_content",
    )  # fmt: skip


@as_normal_user
@pytest.mark.parametrize("command", [("show", "site"), ("show", "projects"), ("restart", "site")])
def test_sr21_a_record_that_may_not_be_read(host, command) -> None:
    record = host.store(PROXY)
    record.chmod(0)
    assert_fails(host, *command, parts=(str(record), "not allowed", "root"), type="file")


@as_normal_user
def test_sr21_a_directory_that_may_not_be_entered(host) -> None:
    host.store(PROXY)
    host.projects.chmod(0o600)
    try:
        assert_fails(host, "show", "site", parts=("not allowed", "root"), type="file")
    finally:
        host.projects.chmod(0o700)


@as_normal_user
def test_sr21_a_directory_that_may_not_be_written(host) -> None:
    host.projects.chmod(0o500)
    try:
        assert_fails(
            host, *CREATE_PROXY, parts=(str(host.projects / "wiki"), "not allowed"), type="file"
        )
    finally:
        host.projects.chmod(0o700)


def test_sr21_a_directory_in_place_of_a_file(host) -> None:
    (host.projects / "site").mkdir()
    assert_fails(
        host, "show", "site", parts=(str(host.projects / "site"), "is a directory"), type="file"
    )


def test_sr21_a_file_in_place_of_a_directory(host) -> None:
    paths = (*host.paths, "--apache-sites-dir", str(host.programs / "systemctl"))
    assert_fails(
        host, *CREATE_PROXY, parts=(str(host.programs / "systemctl"),), type="file", paths=paths,
        leftover=host.projects / "wiki",
    )  # fmt: skip


def test_sr21_a_write_that_fails_names_the_file(host) -> None:
    def no_large_files() -> None:
        import resource

        resource.setrlimit(resource.RLIMIT_FSIZE, (16, 16))

    assert_fails(
        host, *CREATE_PROXY, parts=(str(host.projects / "wiki"), "not undone"), type="file",
        preexec_fn=no_large_files, leftover=host.projects / "wiki",
    )  # fmt: skip


def test_sr21_a_current_directory_that_is_gone(host) -> None:
    host.store(PROXY)
    gone = host.root / "gone"
    script = 'cd "$1" && rmdir "$1" && shift && exec "$@"'
    for command in (("export", "site"), (*CREATE_STATIC, "../wiki")):
        gone.mkdir(exist_ok=True)
        result = subprocess.run(
            ["sh", "-c", script, "sh", str(gone), *DEPLOY,
             *host.paths, *command],
            cwd=host.work, env=host.environment, capture_output=True, text=True,
        )  # fmt: skip
        assert_explained(result, "current directory no longer exists", "cd")


def test_sr21_a_home_of_an_unknown_user(host) -> None:
    source = "~nosuchuser/wiki"
    assert_fails(
        host, *CREATE_STATIC, source, parts=(source, "full path"), type="source_repository"
    )


def test_sr21_a_program_that_is_missing(host) -> None:
    host.store(PROXY)
    (host.programs / "systemctl").unlink()
    if Path("/usr/bin/systemctl").exists():
        pytest.skip("this machine has systemctl")
    assert_fails(
        host, "restart", "site", parts=("systemctl", "was not found", "not undone"),
        type="missing_program",
    )  # fmt: skip


def test_sr21_a_program_that_fails(host) -> None:
    host.store(PROXY)
    host.program("systemctl", "echo 'the reason' >&2; exit 5")
    assert_fails(
        host, "restart", "site",
        parts=("exit code 5: systemctl kill", "own messages", "not undone"),
        type="command_execution",
    )  # fmt: skip


def test_sr21_a_program_reported_missing_by_a_shell(host) -> None:
    host.store(PROXY)
    host.program("systemctl", "exit 127")
    assert_fails(
        host, "restart", "site", parts=("exit code 127", "a program was not found"),
        type="missing_program",
    )  # fmt: skip


def test_sr21_the_address_lookup(host) -> None:
    nobody_listens = {"HTTPS_PROXY": f"http://kris:{MARKER}@127.0.0.1:9", "NO_PROXY": ""}
    for proxy in (nobody_listens, {"HTTPS_PROXY": f"nonsense://{MARKER}@127.0.0.1:9"}):
        environment = {**host.environment, **proxy, "https_proxy": proxy["HTTPS_PROXY"]}
        command = ("--dry-run", "bootstrap-apache", "--ip", *EMAIL)
        assert_fails(
            host, *command, parts=("IP address", "https://api.ipify.org", "--additional-ip"),
            type="address_lookup", env=environment,
        )  # fmt: skip
        verbose = host.run("--verbose", *command, env=environment)
        assert MARKER not in verbose.stdout + verbose.stderr


# Credentials


@pytest.mark.parametrize("flags", [(), ("--verbose",), ("--json",), ("--json", "--verbose")])
def test_sr21_no_output_shows_a_credential(host, flags) -> None:
    address = f"https://kris:{MARKER}@example.net/site.git"
    query = f"https://example.net/site.git?private_token={MARKER}"
    (host.work / "site").write_text(json.dumps({**STATIC, "source": address}), encoding="utf-8")
    custom = ("create", "custom", "wiki", "--hostname", "wiki.example.net", "--config-file")
    for command in (
        ("import", "site"),
        (*CREATE_STATIC, address),
        # pathlib turns "//" into "/".
        (*custom, address),
        (*custom, query),
        ("show", address),
        ("create", address),
        ("show", "site", address),
    ):
        result = host.run(*flags, *command)
        assert result.returncode in (1, 2)
        assert "error: " in result.stderr
        assert MARKER not in result.stdout + result.stderr


def test_causes_of_an_error_hide_credentials_too(host) -> None:
    # No command chains an exception with an address today. This one stands for a future one.
    script = """
import sys
from deploy import cli
TOKEN = "ghp" + "MARKERtoken"
def show(*args, **kwargs):
    try:
        raise OSError(5, "failed", f"https://kris:{TOKEN}@example.net/site.git")
    except OSError as exc:
        error = cli.ProjectNotFoundError("gone")
        error.add_note(f"see https://kris:{TOKEN}@example.net/")
        raise error from exc
cli.show_project = show
sys.exit(cli.run(sys.argv[1:]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, "--json", "--verbose", "show", "site"],
        capture_output=True, text=True, cwd=host.work,
    )  # fmt: skip
    assert result.returncode == 1
    assert "direct cause" in result.stderr
    assert "<hidden>@example.net/site.git" in result.stderr
    assert "<hidden>@example.net/" in json.loads(result.stdout)["error"]["notes"][0]
    assert MARKER not in result.stdout + result.stderr


# Root


CHANGING = [
    CREATE_PROXY, ("adopt", *CREATE_STATIC[1:], "/srv/wiki"), ("import", "site"),
    ("restart", "site"), ("start", "site"), ("stop", "site"), ("update", "site"),
    ("delete", "site"), ("delete", "--force", "site"), ("bootstrap-apache", *EMAIL),
]  # fmt: skip


@as_normal_user
@pytest.mark.parametrize("command", CHANGING, ids=lambda command: command[0])
def test_sr21_changing_commands_need_root(host, command) -> None:
    host.store(PROXY)
    (host.work / "site").write_text(json.dumps(PROXY), encoding="utf-8")
    before = host.files()

    # One option that points elsewhere is not enough: the others still name the real Apache.
    for paths in ((), host.paths[:2]):
        assert_fails(
            host, *command, parts=("needs root", "--dry-run", "Nothing was changed"),
            type="root_required", paths=paths,
        )  # fmt: skip
    assert host.files() == before


@as_normal_user
def test_previews_and_reading_commands_do_not_need_root(host) -> None:
    host.store(PROXY)
    paths = host.paths[:2]
    for mode in (("--dry-run",), ("--configtest", str(host.root / "stage"))):
        for command in (CREATE_PROXY, ("restart", "site"), ("delete", "site")):
            assert host.run(*mode, *command, paths=paths).returncode == 0
    for command in (("show", "site"), ("show", "projects"), ("export", "site"), ("version",)):
        assert host.run(*command, paths=paths).returncode == 0
    assert host.run("--help").returncode == 0


@as_normal_user
def test_a_server_of_ones_own_does_not_need_root(host) -> None:
    host.store(PROXY)
    assert host.run("stop", "site").returncode == 0
    # bootstrap-apache always writes to /etc.
    assert_explained(host.run("bootstrap-apache", *EMAIL), "needs root")


# JSON


def test_sr21_usage_errors(host) -> None:
    for command in ((), ("nosuch",), ("show",), ("create", "proxy", "wiki"), ("show", "a", "b")):
        plain = host.run(*command)
        assert (plain.returncode, plain.stdout) == (2, "")
        assert "usage: deploy" in plain.stderr and "error: " in plain.stderr
        as_json = host.run("--json", *command)
        assert as_json.returncode == 2
        assert as_json.stderr == plain.stderr
        document = json.loads(as_json.stdout)
        assert document["error"]["type"] == "usage"
        assert document["mode"] is None


def test_an_option_in_the_wrong_place_is_explained(host) -> None:
    result = host.run("show", "site", "--json")
    assert result.returncode == 2
    assert "before the command, as in 'deploy --json show" in result.stderr
    assert json.loads(result.stdout)["error"]["type"] == "usage"


def test_the_json_document_of_an_error(host) -> None:
    for mode, name in ((), "live"), (("--dry-run",), "dry_run"):
        result = host.run("--json", *mode, "show", "nosuch")
        document = json.loads(result.stdout)
        assert document.keys() == {"error", "mode"}
        assert document["mode"] == name
        assert document["error"].keys() == {"type", "message", "notes"}


def test_a_live_run_with_json_prints_only_json(host) -> None:
    for command in (CREATE_PROXY, ("restart", "wiki"), ("stop", "wiki"), ("delete", "wiki")):
        result = host.run("--json", *command)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["mode"] == "live"
        assert "systemctl speaks" in result.stderr
    host.store(PROXY)
    assert "systemctl speaks" in host.run("stop", "site").stdout


# Bugs


BUG = """
import sys
from deploy import cli
def show(*args, **kwargs):
    {}["https://kris:" + "MARKER" + "@example.net/"]
cli.show_project = show
sys.exit(cli.run(sys.argv[1:]))
"""


def run_with_bug(host: Host, *flags: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", BUG, *flags, "show", "site"],
        capture_output=True, text=True, cwd=host.work,
    )  # fmt: skip


def test_sr21_a_bug_is_recognizable_and_short(host) -> None:
    result = run_with_bug(host)
    assert_explained(result, "bug in deploy", "KeyError", "https://github.com/isotopp/deploy/issues")
    # Enough to find the place, because a second run may not fail in the same way.
    assert "cli.py:" in result.stderr
    assert len(result.stderr.splitlines()) <= 5
    assert "MARKER" not in result.stderr

    verbose = run_with_bug(host, "--verbose")
    assert "Traceback (most recent call last)" in verbose.stderr
    document = json.loads(run_with_bug(host, "--json").stdout)
    assert document["error"]["type"] == "internal"
    assert "MARKER@" not in verbose.stdout + verbose.stderr + json.dumps(document)


# Signals and pipes


@pytest.mark.parametrize("flags", [(), ("--json",)])
def test_sr21_ctrl_c_ends_without_a_traceback(host, flags) -> None:
    host.store(PROXY)
    host.program("systemctl", 'echo $$ > "$0.pid"; exec sleep 60')
    process = subprocess.Popen(
        [*DEPLOY, *host.paths, *flags, "restart", "site"],
        env=host.environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        start_new_session=True,
    )  # fmt: skip
    started = host.programs / "systemctl.pid"
    deadline = time.monotonic() + 20
    while not (started.exists() and started.read_text().endswith("\n")):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    os.killpg(process.pid, signal.SIGINT)
    stdout, stderr = process.communicate(timeout=20)

    assert process.returncode == 130
    assert "Traceback" not in stderr
    assert "Ctrl-C" in stderr and "not undone" in stderr
    if flags:
        assert json.loads(stdout)["error"]["type"] == "interrupted"


def test_sr21_a_closed_pipe_is_silent(host) -> None:
    host.store({**CUSTOM})
    (host.projects / "site.conf").write_text("# a long line of text\n" * 20_000, encoding="utf-8")
    for command in (("show", "projects"), ("show", "site"), ("--json", "show", "site")):
        reader, writer = os.pipe()
        os.close(reader)
        result = host.run(*command, stdout=writer)
        os.close(writer)
        assert result.stderr == ""
        # What a shell reports for a program that a closed pipe ended.
        assert result.returncode == 141


def test_a_change_that_is_complete_succeeds_although_nobody_reads_the_output(host) -> None:
    host.store(PROXY)
    # Otherwise systemctl writes to the closed pipe itself.
    host.program("systemctl", "exit 0")
    reader, writer = os.pipe()
    os.close(reader)
    result = host.run("restart", "site", stdout=writer)
    assert (result.returncode, result.stderr) == (0, "")
    # --verbose writes at each step, so this one stops on the way.
    result = host.run("--verbose", "restart", "site", stdout=writer, bufsize=0,
                      env={**host.environment, "PYTHONUNBUFFERED": "1"})  # fmt: skip
    os.close(writer)
    assert result.returncode == 1
    assert "not undone" in result.stderr


# Types


def test_the_types_of_errors_do_not_change() -> None:
    from deploy import errors

    found = {
        value.error_type
        for value in vars(errors).values()
        if isinstance(value, type) and issubclass(value, errors.DeployError)
    }
    # Scripts compare these. Add new ones here and in docs/02-testing-and-safe-generation.md.
    assert found >= {
        "deploy", "project_not_found", "project_validation", "settings", "command_execution",
        "missing_program", "output_limit", "site_file", "file_content", "export",
        "create_preflight", "adopt_preflight", "service_unit", "update_preflight",
        "source_repository", "import_preflight", "root_required", "address_lookup",
        "backup",
    }  # fmt: skip
