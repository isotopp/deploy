"""Import of files that may come from somebody else, tested through the command line."""

import io
import json
from pathlib import Path

import pytest

from deploy.cli import main
from deploy.errors import DeployError

STATIC = {
    "type": "static_site",
    "project": "site",
    "hostname": "site.example.net",
    "source_type": "git",
    "source": "https://example.net/site.git",
    "username": "site-owner",
    "home": "/home/site-owner",
    "project_dir": "checkout",
}
CUSTOM = {"type": "custom", "project": "site", "hostname": "site.example.net", "config": True}
RECORDS = {
    "static": STATIC,
    "wsgi": {**STATIC, "type": "wsgi_site"},
    "go": {**STATIC, "type": "go_site", "upstream_port": 3000},
    "redirect": {
        "type": "redirect_site", "project": "site", "hostname": "site.example.net",
        "to_hostname": "www.example.net",
    },
    "proxy": {
        "type": "proxy", "project": "site", "hostname": "site.example.net", "upstream_port": 3000,
    },
    "custom": CUSTOM,
}  # fmt: skip
FRAGMENT = "<VirtualHost *:443>\n    ServerName site.example.net\n</VirtualHost>\n"
MODES = (("--dry-run",), ("--configtest", "stage"))


class Host:
    """A temporary server whose current directory holds the files to import."""

    projects = Path("server/projects")
    staged_projects = Path("stage/server/projects")

    def offer(self, record: dict[str, object], fragment: str | bytes | None = None) -> None:
        Path("site").write_text(json.dumps(record), encoding="utf-8")
        if fragment is not None:
            content = fragment.encode() if isinstance(fragment, str) else fragment
            Path("site.conf").write_bytes(content)

    def store(self, record: dict[str, object], fragment: str | None = None) -> None:
        (self.projects / "site").write_text(json.dumps(record), encoding="utf-8")
        if fragment is not None:
            (self.projects / "site.conf").write_text(fragment, encoding="utf-8")

    def run(self, *argv: str, mode: tuple[str, ...] = MODES[1]) -> int:
        return main(
            [
                *mode,
                "--project-dir", str(self.projects),
                "--apache-sites-dir", "server/sites",
                "--apache-tls-config", "server/ssldomain.conf",
                *argv,
            ]
        )  # fmt: skip

    def files(self) -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in Path().rglob("*") if path.is_file()}

    def refuses(self, *argv: str, match: str, mode: tuple[str, ...] = MODES[1]) -> None:
        before = self.files()
        with pytest.raises(DeployError, match=match):
            self.run(*argv, mode=mode)
        assert self.files() == before

    def staged_record(self) -> dict[str, object]:
        return json.loads((self.staged_projects / "site").read_text(encoding="utf-8"))


@pytest.fixture
def host(tmp_path, monkeypatch) -> Host:
    monkeypatch.chdir(tmp_path)
    Host.projects.mkdir(parents=True)
    return Host()


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def terminal(monkeypatch):
    """Type an answer at a terminal. Returns what the terminal shows."""

    def answer(text: str) -> Terminal:
        screen = Terminal()
        monkeypatch.setattr("sys.stdin", Terminal(text))
        monkeypatch.setattr("sys.stderr", screen)
        return screen

    return answer


# Accounts


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ["static", "wsgi", "go"])
@pytest.mark.parametrize("username", ["root", "apache"])
def test_sr07_import_refuses_system_accounts_by_name_in_every_mode(
    host, mode, kind, username
) -> None:
    host.offer({**RECORDS[kind], "username": username, "home": "/home/site"})
    host.refuses("import", "site", match=f"{username}.*system account", mode=mode)


@pytest.mark.parametrize("mode", MODES)
def test_sr07_import_refuses_to_publish_etc(host, mode) -> None:
    host.offer({**STATIC, "home": "/", "project_dir": "etc"})
    host.refuses("import", "site", match="home", mode=mode)


@pytest.mark.parametrize("mode", MODES)
def test_import_fills_in_the_home_before_checking_the_directory(host, mode) -> None:
    record = {key: value for key, value in STATIC.items() if key != "home"}
    host.offer({**record, "project_dir": "/srv/other"})
    host.refuses("import", "site", match="project_dir", mode=mode)

    host.offer(record)
    assert host.run("import", "site") == 0
    assert host.staged_record()["home"] == "/home/site-owner"


@pytest.mark.parametrize("mode", MODES)
def test_import_preview_says_which_checks_it_skipped(host, capsys, mode) -> None:
    host.offer(STATIC)
    assert host.run("--json", "import", "site", mode=mode) == 0
    warnings = json.loads(capsys.readouterr().out)["warnings"]
    assert any("not checked" in text and "site-owner" in text for text in warnings)


# Fragments


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", [kind for kind in RECORDS if kind != "custom"])
def test_sr07_import_refuses_a_fragment_the_type_does_not_use(host, mode, kind) -> None:
    host.offer(RECORDS[kind], FRAGMENT)
    host.refuses("import", "site", match=r"does not use a fragment.*site\.conf", mode=mode)
    host.refuses("import", "site", "--accept-fragment", match="does not use", mode=mode)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("json_flag", [(), ("--json",)])
def test_sr07_import_needs_a_flag_for_a_fragment_without_a_terminal(
    host, capsys, mode, json_flag
) -> None:
    host.store(CUSTOM, "# old\n")
    host.offer(CUSTOM, FRAGMENT)
    host.refuses(*json_flag, "import", "site", match="--accept-fragment", mode=mode)
    output = capsys.readouterr()
    assert output.out == ""
    assert "ServerName site.example.net" in output.err


def test_import_needs_the_flag_with_json_even_at_a_terminal(host, terminal) -> None:
    terminal("y\n")
    host.offer(CUSTOM, FRAGMENT)
    host.refuses("--json", "import", "site", match="--accept-fragment")


def test_accept_fragment_installs_it_and_keeps_json_clean(host, capsys) -> None:
    host.offer(CUSTOM, FRAGMENT)
    assert host.run("--json", "import", "site", "--accept-fragment") == 0
    assert FRAGMENT.strip() in json.loads(capsys.readouterr().out)["apache_site"]["content"]
    assert (host.staged_projects / "site.conf").read_text(encoding="utf-8") == FRAGMENT


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("answer", ["", "\n", "n\n", "yellow\n"])
def test_a_declined_fragment_changes_nothing(host, terminal, mode, answer) -> None:
    screen = terminal(answer)
    host.store(CUSTOM, "# old\n")
    host.offer(CUSTOM, FRAGMENT)
    before = host.files()
    assert host.run("import", "site", mode=mode) == 1
    assert host.files() == before
    assert "[y/N]" in screen.getvalue()
    assert "Nothing was changed" in screen.getvalue()


@pytest.mark.parametrize("answer", ["y\n", "YES\n"])
def test_an_accepted_fragment_is_installed(host, terminal, answer) -> None:
    screen = terminal(answer)
    host.offer(CUSTOM, FRAGMENT)
    assert host.run("import", "site") == 0
    shown = screen.getvalue()
    assert str(Path("site.conf").resolve()) in shown
    assert "can do anything on this server" in shown
    assert "    ServerName site.example.net\n" in shown
    assert (host.staged_projects / "site.conf").read_text(encoding="utf-8") == FRAGMENT


def test_a_fragment_cannot_hide_text(host, terminal) -> None:
    screen = terminal("n\n")
    hidden = (
        "# ok\x1b[2K\x1b[1A\x08\x00\x9b \u202e\u200b\u3164\u2028 \U000e0041\r\n"
        "Include /x\rUser root\n"
    )
    host.offer(CUSTOM, hidden)
    assert host.run("import", "site") == 1
    shown = screen.getvalue()
    assert all(character == "\n" or " " <= character <= "~" for character in shown)
    for escape in (r"\x1b[2K", r"\x08", r"\x00", r"\x9b", r"\u202e", r"\u3164", r"\U000e0041"):
        assert escape in shown
    lines = [line.split("| ", 1)[-1] for line in shown.splitlines()]
    assert "Include /x" in lines
    assert "User root" in lines


def test_the_shown_fragment_is_the_installed_one(host, terminal, monkeypatch) -> None:
    """Somebody replaces the file while the operator reads it."""
    terminal("")
    host.offer(CUSTOM, FRAGMENT)

    class Swap(Terminal):
        def readline(self, size: int = -1, /) -> str:
            Path("site.conf").write_text("Include /evil\n", encoding="utf-8")
            return "y\n"

    monkeypatch.setattr("sys.stdin", Swap())
    assert host.run("import", "site") == 0
    assert (host.staged_projects / "site.conf").read_text(encoding="utf-8") == FRAGMENT


def test_import_refuses_a_fragment_that_is_not_text(host) -> None:
    host.offer(CUSTOM, b"\xff\xfe")
    host.refuses("import", "--accept-fragment", "site", match="UTF-8")


def test_dry_run_reports_the_imported_fragment(host, capsys) -> None:
    host.store(CUSTOM, "# old\n")
    host.offer(CUSTOM, FRAGMENT)
    assert host.run("--json", "import", "--accept-fragment", "site", mode=MODES[0]) == 0
    content = json.loads(capsys.readouterr().out)["apache_site"]["content"]
    assert "ServerName" in content
    assert "# old" not in content


# Ownership


MANAGED = {"managed_user": True, "managed_checkout": True}
UNMANAGED = {"managed_user": False, "managed_checkout": False}


def managed_flags(host: Host) -> dict[str, object]:
    return {key: value for key, value in host.staged_record().items() if key in MANAGED}


def test_a_new_record_is_never_managed(host) -> None:
    host.offer({**STATIC, **MANAGED})
    assert host.run("import", "site") == 0
    assert managed_flags(host) == UNMANAGED


@pytest.mark.parametrize("stored", [MANAGED, UNMANAGED])
def test_an_existing_record_keeps_its_flags(host, stored) -> None:
    host.store({**STATIC, **stored})
    offered = UNMANAGED if stored is MANAGED else MANAGED
    host.offer({**STATIC, **offered, "hostname": "new.example.net", "project_dir": "checkout/"})
    assert host.run("import", "site") == 0
    assert managed_flags(host) == stored


@pytest.mark.parametrize(
    "change",
    [
        {"username": "other", "home": "/home/site-owner"},
        {"home": "/srv/site-owner"},
        {"project_dir": "data"},
    ],
)
def test_a_record_that_points_elsewhere_is_no_longer_managed(host, capsys, change) -> None:
    host.store({**STATIC, **MANAGED})
    host.offer({**STATIC, **MANAGED, **change})
    assert host.run("--json", "import", "site") == 0
    assert managed_flags(host) == UNMANAGED
    warnings = json.loads(capsys.readouterr().out)["warnings"]
    assert any("no longer" in text and "site-owner" in text for text in warnings)


# The stored record


@pytest.mark.parametrize("content", ["{", json.dumps({**STATIC, "home": "/"})])
def test_a_broken_stored_record_is_named_as_the_problem(host, content) -> None:
    (host.projects / "site").write_text(content, encoding="utf-8")
    host.offer(STATIC)
    host.refuses("import", "site", match=r"stored record .*projects/site.*deploy delete site")


@pytest.mark.parametrize("kind", RECORDS)
def test_an_exported_project_can_be_imported(host, capsys, kind) -> None:
    # Older versions of import stored a fragment for every type.
    host.store(RECORDS[kind], FRAGMENT)
    assert host.run("export", "site", mode=()) == 0
    assert Path("site.conf").exists() == (kind == "custom")
    assert ("not exported" in capsys.readouterr().err) == (kind != "custom")
    assert host.run("import", "--accept-fragment", "site") == 0
    assert host.staged_record()["hostname"] == "site.example.net"


# Settings that publish more than the default


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("kind", "option"),
    [("static", "directory_listing"), ("wsgi", "allow_dotfiles"), ("go", "allow_dotfiles")],
)
def test_se06_import_names_a_setting_that_publishes_more(host, capsys, kind, option, mode) -> None:
    host.offer({**RECORDS[kind], option: True})
    assert host.run("--json", "import", "site", mode=mode) == 0
    [warning] = [w for w in json.loads(capsys.readouterr().out)["warnings"] if option in w]
    assert "deploy import site" in warning


@pytest.mark.parametrize(
    ("kind", "option"),
    [("static", "directory_listing"), ("wsgi", "allow_dotfiles"), ("go", "allow_dotfiles")],
)
def test_se06_import_is_silent_if_nothing_more_is_published(host, capsys, kind, option) -> None:
    host.store({**RECORDS[kind], option: True})
    for value in (True, False):
        host.offer({**RECORDS[kind], option: value})
        assert host.run("import", "site") == 0
    assert option not in capsys.readouterr().out

    host.store(RECORDS[kind])
    host.offer({**RECORDS[kind], option: True})
    assert host.run("import", "site") == 0
    assert option in capsys.readouterr().out
