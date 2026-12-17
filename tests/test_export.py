"""Where export writes and what it refuses, tested through the command line."""

import json
import os
import resource
import signal
from collections.abc import Iterator
from pathlib import Path

import pytest

from deploy.cli import main
from deploy.errors import DeployError

FRAGMENT = "# fragment of wiki\n"
LIVE = ()
DRY_RUN = ("--dry-run",)
MODES = (LIVE, DRY_RUN, ("--configtest", "../stage"))
KINDS = ("symlink", "dangling", "directory", "pipe")


class Server:
    """A temporary server. The current directory is `work`, beside the others."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.work = root / "work"
        self.staged = root / "stage" / self.work.relative_to("/")
        self.projects = root / "projects"
        self.victim = root / "victim"
        self.work.mkdir()
        self.projects.mkdir()
        self.victim.write_text("precious\n")
        record = {"type": "custom", "project": "wiki", "hostname": "wiki.example.net"}
        (self.projects / "wiki").write_text(json.dumps({**record, "config": True}))
        (self.projects / "wiki.conf").write_text(FRAGMENT)
        proxy = {**record, "type": "proxy", "project": "chat", "upstream_port": 3000}
        (self.projects / "chat").write_text(json.dumps(proxy))

    def export(self, *argv: str, mode: tuple[str, ...] = LIVE, name: str = "wiki") -> int:
        return main([*mode, "--project-dir", str(self.projects), "export", name, *argv])

    def files(self) -> dict[str, object]:
        """Return every path with its content, or with what it is."""
        return {
            str(path.relative_to(self.root)): (
                os.readlink(path) if path.is_symlink()
                else path.read_text() if path.is_file()
                else path.lstat().st_mode
            )
            for path in self.root.rglob("*")
        }  # fmt: skip

    def refuses(self, *argv: str, match: str, mode: tuple[str, ...] = LIVE) -> str:
        before = self.files()
        with pytest.raises(DeployError, match=match) as caught:
            self.export(*argv, mode=mode)
        assert self.files() == before
        return str(caught.value)

    def obstruct(self, path: Path, kind: str) -> None:
        if kind == "symlink":
            path.symlink_to(self.victim)
        elif kind == "dangling":
            path.symlink_to(self.root / "planted")
        elif kind == "directory":
            path.mkdir()
        else:
            os.mkfifo(path)


@pytest.fixture
def server(tmp_path, monkeypatch) -> Server:
    server = Server(tmp_path.resolve())
    monkeypatch.chdir(server.work)
    return server


@pytest.fixture(autouse=True)
def time_limit() -> Iterator[None]:
    """Version 1.0.5 waits for somebody to read from a pipe."""

    def stop(signum: int, frame: object) -> None:
        raise TimeoutError

    previous = signal.signal(signal.SIGALRM, stop)
    signal.alarm(10)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


def assert_exported(directory: Path) -> None:
    assert sorted(path.name for path in directory.iterdir()) == ["wiki", "wiki.conf"]
    assert json.loads((directory / "wiki").read_text())["hostname"] == "wiki.example.net"
    assert (directory / "wiki.conf").read_text() == FRAGMENT


# Existing files


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("existing", ["wiki", "wiki.conf"])
def test_sr22_export_refuses_to_replace_a_file(server, existing, mode) -> None:
    (server.work / existing).write_text("mine\n")
    message = server.refuses(match="--overwrite", mode=mode)
    assert str(server.work / existing) in message
    assert "Nothing was exported" in message


def test_sr22_the_refusal_names_both_files(server) -> None:
    for name in ("wiki", "wiki.conf"):
        (server.work / name).write_text("mine\n")
    message = server.refuses(match="--overwrite")
    assert f"{server.work}/wiki and {server.work}/wiki.conf" in message


def test_a_file_that_export_would_not_write_is_no_obstacle(server) -> None:
    (server.work / "chat.conf").write_text("mine\n")
    assert server.export(name="chat") == 0
    assert (server.work / "chat.conf").read_text() == "mine\n"


def test_overwrite_replaces_both_files(server) -> None:
    for name in ("wiki", "wiki.conf"):
        (server.work / name).write_text("old\n" * 1000)
    assert server.export("--overwrite") == 0
    assert_exported(server.work)


def test_overwrite_also_works_without_existing_files(server) -> None:
    assert server.export("--overwrite") == 0
    assert_exported(server.work)


def test_overwrite_leaves_other_names_of_the_old_file_alone(server) -> None:
    os.link(server.victim, server.work / "wiki")
    assert server.export("--overwrite") == 0
    assert_exported(server.work)
    assert server.victim.read_text() == "precious\n"


# Anything that is not a regular file


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("flags", [(), ("--overwrite",)])
@pytest.mark.parametrize("name", ["wiki", "wiki.conf"])
@pytest.mark.parametrize("kind", KINDS)
def test_sr22_export_never_writes_through_something_else(server, kind, name, flags, mode) -> None:
    server.obstruct(server.work / name, kind)
    message = server.refuses(*flags, match="not a regular file", mode=mode)
    assert str(server.work / name) in message


@pytest.mark.parametrize("flags", [(), ("--overwrite",)])
def test_sr22_a_link_planted_after_the_check_is_not_followed(server, monkeypatch, flags) -> None:
    real_open = os.open

    def plant_then_open(path, *args, **kwargs):
        if not os.path.lexists("wiki"):
            os.symlink(server.victim, "wiki")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", plant_then_open)
    if flags:
        assert server.export(*flags) == 0
        assert_exported(server.work)
    else:
        with pytest.raises(DeployError, match="Nothing was exported"):
            server.export()
        assert (server.work / "wiki").is_symlink()
    assert server.victim.read_text() == "precious\n"


# Failures halfway


@pytest.fixture
def full_disk(server) -> Iterator[None]:
    """Let the write of a large fragment fail, as on a full disk."""
    (server.projects / "wiki.conf").write_text("#" * 100_000)
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (50_000, hard))
    yield
    resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))


@pytest.mark.parametrize("overwrite", [False, True])
def test_no_half_export_remains_if_the_fragment_does_not_fit(server, full_disk, overwrite) -> None:
    if overwrite:
        (server.work / "wiki").write_text("old\n")
    flags = ("--overwrite",) if overwrite else ()
    message = server.refuses(*flags, match="Nothing was exported")
    assert str(server.work / "wiki.conf") in message


def test_a_half_replaced_export_is_reported(server, monkeypatch) -> None:
    """Somebody puts a directory in place of the second file at the last moment."""
    real_replace = os.replace

    def obstruct_then_replace(source, target, **kwargs):
        if target == "wiki.conf":
            os.mkdir("wiki.conf")
        real_replace(source, target, **kwargs)

    monkeypatch.setattr(os, "replace", obstruct_then_replace)
    with pytest.raises(DeployError) as caught:
        server.export("--overwrite")
    message = str(caught.value)
    assert f"could not write {server.work}/wiki.conf" in message
    assert f"{server.work}/wiki was already written" in message
    assert "Nothing was exported" not in message
    assert sorted(path.name for path in server.work.iterdir()) == ["wiki", "wiki.conf"]


# Previews


@pytest.mark.parametrize("flags", [(), ("--overwrite",)])
def test_sr22_dry_run_writes_nothing_and_reports_the_files(server, capsys, flags) -> None:
    if flags:
        (server.work / "wiki").write_text("mine\n")
    before = server.files()
    assert server.export(*flags, mode=DRY_RUN) == 0
    assert server.files() == before
    output = capsys.readouterr().out
    assert "mode: dry_run\nproject_file: wiki\nfragment_file: wiki.conf\n" == output


@pytest.mark.parametrize("prefix", ["../stage", "absolute"])
def test_sr22_configtest_writes_below_its_prefix(server, capsys, prefix) -> None:
    prefix = str(server.root / "stage") if prefix == "absolute" else prefix
    (server.work / "wiki").write_text("mine\n")
    for _ in range(2):  # An earlier preview is no obstacle.
        assert server.export("--overwrite", mode=("--configtest", prefix)) == 0
    assert_exported(server.staged)
    assert server.files()["work/wiki"] == "mine\n"
    assert not (server.work / "wiki.conf").exists()
    shown = capsys.readouterr().out.splitlines()[-2]
    assert Path(shown.removeprefix("project_file: ")).samefile(server.staged / "wiki")


def test_an_earlier_preview_does_not_need_overwrite(server) -> None:
    for _ in range(2):
        assert server.export(mode=("--configtest", "../stage")) == 0
    assert_exported(server.staged)
    assert list(server.work.iterdir()) == []


@pytest.mark.parametrize("kind", KINDS)
def test_configtest_does_not_follow_a_link_in_the_stage(server, kind) -> None:
    server.staged.mkdir(parents=True)
    server.obstruct(server.staged / "wiki", kind)
    server.refuses("--overwrite", match="not a regular file", mode=("--configtest", "../stage"))


def test_configtest_does_not_leave_its_prefix_through_a_link(server) -> None:
    server.staged.parent.mkdir(parents=True)
    server.staged.symlink_to(server.work)
    server.refuses(match="Nothing was exported", mode=("--configtest", "../stage"))


@pytest.mark.parametrize("flags", [(), ("--overwrite",)])
def test_configtest_below_the_root_directory_is_no_preview(server, flags) -> None:
    if flags:
        (server.work / "wiki").write_text("mine\n")
    server.refuses(*flags, match="Choose another prefix", mode=("--configtest", "/"))


# Output and permissions


@pytest.mark.parametrize("mode", MODES)
def test_json_names_the_files(server, capsys, mode) -> None:
    assert server.export(mode=("--json", *mode)) == 0
    payload = json.loads(capsys.readouterr().out)
    directory = Path("../stage" + str(server.work)) if "--configtest" in mode else Path()
    assert payload["export_file"] == str(directory / "wiki")
    assert payload["fragment_file"] == str(directory / "wiki.conf")
    assert payload["mode"] == {0: "live", 1: "dry_run", 2: "configtest"}[len(mode)]


def test_json_refusal_leaves_standard_output_empty(server, capsys) -> None:
    (server.work / "wiki").write_text("mine\n")
    server.refuses(match="--overwrite", mode=("--json",))
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(("before", "after"), [(None, 0o644), (0o600, 0o600), (0o666, 0o644)])
def test_permissions_are_the_usual_ones_or_narrower(server, before, after) -> None:
    if before is not None:
        (server.work / "wiki").touch()
        (server.work / "wiki").chmod(before)
    old_umask = os.umask(0o022)
    try:
        assert server.export("--overwrite") == 0
    finally:
        os.umask(old_umask)
    assert (server.work / "wiki").stat().st_mode & 0o7777 == after
