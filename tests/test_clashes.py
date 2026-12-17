"""Sites must not take names, ports or files from each other. Tested through the command line.

Everything runs with --configtest or --dry-run. tests/linux/test_live_clashes.py has live runs.
"""

import io
import json
from pathlib import Path

import pytest

from deploy.cli import main
from deploy.errors import DeployError

PREVIEWS = ("--configtest", "--dry-run")
FRAGMENT = """\
<VirtualHost *:80>
    ServerName https://Artifacts.example.net:80
    ServerAlias files.example.net \\
        "downloads.example.net"
</VirtualHost>
"""


class Server:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.projects = root / "projects"
        self.sites = root / "sites"
        self.stage = root / "stage"
        self.imports = root / "imports"
        for directory in (self.projects, self.sites, self.imports):
            directory.mkdir()

    def run(self, *argv: str, mode: str = "--configtest") -> int:
        return main(
            [
                *((mode, str(self.stage)) if mode == "--configtest" else (mode,)),
                "--project-dir", str(self.projects),
                "--apache-sites-dir", str(self.sites),
                "--apache-tls-config", str(self.root / "ssldomain.conf"),
                *argv,
            ]
        )  # fmt: skip

    def files(self) -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def refuses(self, *argv: str, match: str) -> str:
        """Run in both previews, and check that no file changed and no command was logged."""
        before = self.files()
        message = ""
        for mode in PREVIEWS:
            with pytest.raises(DeployError, match=match) as caught:
                self.run(*argv, mode=mode)
            message = str(caught.value)
        assert self.files() == before
        assert "Nothing was changed." in message
        return message

    def project(self, name: str, site: bool = True, **fields: object) -> None:
        """Store a project, with a site file like the one that `deploy` writes."""
        record = {"type": "proxy", "project": name, "hostname": f"{name}.example.net",
                  "upstream_port": 3000, **fields}  # fmt: skip
        (self.projects / name).write_text(json.dumps(record), encoding="utf-8")
        if site:
            self.site(str(record["hostname"]), f"Use ProxyVHost {record['hostname']} 3000\n")

    def site(self, stem: str, content: str) -> Path:
        path = self.sites / f"{stem}.conf"
        path.write_text(content, encoding="utf-8")
        return path

    def import_file(self, name: str, fragment: str | None = None, **fields: object) -> None:
        record = {"type": "proxy", "project": name, "hostname": f"{name}.example.net",
                  "upstream_port": 3000, **fields}  # fmt: skip
        (self.imports / name).write_text(json.dumps(record), encoding="utf-8")
        if fragment is not None:
            (self.imports / f"{name}.conf").write_text(fragment, encoding="utf-8")

    def staged(self, path: Path) -> Path:
        return self.stage / path.relative_to("/")

    def stage_everything(self) -> None:
        """Put the projects and sites below the prefix too, so that delete can remove them."""
        for path, content in self.files().items():
            target = self.staged(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

    def tls(self) -> str:
        return self.staged(self.root / "ssldomain.conf").read_text(encoding="utf-8")


@pytest.fixture
def server(tmp_path, monkeypatch) -> Server:
    root = tmp_path / "server"
    root.mkdir()
    server = Server(root)
    monkeypatch.chdir(server.imports)
    return server


def proxy(name: str, hostname: str, port: int = 4000, host: str = "127.0.0.1") -> list[str]:
    return ["create", "proxy", name, "--hostname", hostname, "--port", str(port),
            "--upstream-host", host]  # fmt: skip


def source_backed(
    kind: str, name: str, hostname: str, *, command: str = "create", port: int = 4000,
    username: str = "owner",
) -> list[str]:  # fmt: skip
    return [command, kind, name, "--hostname", hostname, "--source-type", "git",
            "--source", "https://git.example.net/x.git", "--username", username,
            "--home", f"/home/{username}",
            *(["--port", str(port)] if kind == "go" else [])]  # fmt: skip


GO = {
    "type": "go_site", "source_type": "git", "source": "https://git.example.net/x.git",
    "username": "wiki", "home": "/home/wiki", "project_dir": "checkout", "upstream_port": 3001,
}  # fmt: skip


def warnings(capsys) -> list[str]:
    return json.loads(capsys.readouterr().out)["warnings"]


# create and adopt: project names


def test_sr12_create_refuses_a_project_name_in_use(server) -> None:
    server.project("imp")
    message = server.refuses(*proxy("imp", "new.example.net"), match="project imp exists already")
    assert "imp.example.net" in message
    assert "deploy restart imp" in message
    assert "deploy delete imp" in message


def test_sr12_adopt_refuses_a_project_name_in_use(server) -> None:
    server.project("imp")
    server.refuses(
        *source_backed("static", "imp", "new.example.net", command="adopt"), match="exists already"
    )


@pytest.mark.parametrize("content", ["{", '{"type": "proxy", "hostname": "bad host"}', "[]"])
def test_create_refuses_the_name_of_an_invalid_record(server, content) -> None:
    (server.projects / "imp").write_text(content, encoding="utf-8")
    message = server.refuses(*proxy("imp", "new.example.net"), match="is invalid")
    assert "deploy delete imp" in message


def test_create_refuses_a_name_that_is_not_a_record(server) -> None:
    (server.projects / "imp").mkdir()
    server.refuses(*proxy("imp", "new.example.net"), match="not a project record")


def test_a_preview_can_be_repeated(server) -> None:
    for _ in range(2):
        assert server.run(*proxy("imp", "new.example.net")) == 0


# create and adopt: host names


@pytest.mark.parametrize("hostname", ["wiki.example.net", "WIKI.Example.Net"])
@pytest.mark.parametrize("site", [True, False])
@pytest.mark.parametrize("kind", ["proxy", "static", "adopt"])
def test_sr12_refuses_a_hostname_of_another_project(server, hostname, site, kind) -> None:
    server.project("wiki", site=site)
    argv = {
        "proxy": proxy("new", hostname),
        "static": source_backed("static", "new", hostname),
        "adopt": source_backed("wsgi", "new", hostname, command="adopt"),
    }[kind]
    message = server.refuses(*argv, match="wiki.example.net is already used by project wiki")
    assert "deploy delete wiki" in message


@pytest.mark.parametrize(
    "content",
    [
        "servername www.example.net\n",
        "ServerName https://WWW.example.net:443\n",
        "ServerName 'www.example.net'\n",
        "ServerName other.example.net\nServerAlias a.example.net WWW.example.net\n",
        "ServerAlias a.example.net \\\n  www.example.net\n",
        "ServerAlias a.example.net \\\r\n  www.example.net\r\n",
        "  USE ProxyVHost www.example.net 3000\n",
        "Use VHost one.example.net\nUse VHost www.example.net\n",
        "\x00\xff <broken ServerName\n\"\nServerName www.example.net\n",
    ],
)
def test_sr12_refuses_a_hostname_in_a_hand_written_file(server, content) -> None:
    path = server.site("00-by-hand", content)
    message = server.refuses(*proxy("new", "www.example.net"), match="already used by")
    assert str(path) in message
    assert "belongs to no project" in message


@pytest.mark.parametrize("content", ["", "# ServerName www.example.net\n", "ServerName x.net\n"])
def test_sr12_refuses_to_overwrite_a_site_file_without_a_project(server, content) -> None:
    server.site("WWW.example.net", content)
    server.refuses(*proxy("new", "www.example.net"), match="move it to another directory")


def test_a_broken_link_counts_as_a_site_file(server) -> None:
    (server.sites / "www.example.net.conf").symlink_to(server.root / "missing")
    server.refuses(*proxy("new", "www.example.net"), match="belongs to no project")


@pytest.mark.parametrize(
    "content",
    [
        "# ServerName www.example.net\n",
        "# continued \\\nServerName www.example.net\n",
        "Use RedirectVHost old.example.net www.example.net\n",
        "ServerName\nUse\nServerAlias $host ${NAME}\nUse ServeFiles /srv/www.example.net\n",
    ],
)
def test_other_mentions_of_a_hostname_do_not_count(server, capsys, content) -> None:
    server.site("by-hand", content)
    (server.sites / "directory.conf").mkdir()
    (server.sites / "saved.conf.bak").write_text("ServerName www.example.net\n", encoding="utf-8")
    assert server.run("--json", *proxy("new", "www.example.net")) == 0
    assert not any("www" in warning for warning in warnings(capsys))


def test_a_wildcard_allows_a_new_site_with_a_warning(server, capsys) -> None:
    server.site("zz-catchall", "ServerName example.net\nServerAlias *.example.net\n")
    assert server.run("--json", *proxy("new", "www.example.net")) == 0
    assert any("*.example.net and www.example.net overlap" in text for text in warnings(capsys))


def test_the_servers_own_name_is_allowed(server, monkeypatch) -> None:
    monkeypatch.setattr("deploy.cli.DeploySettings", _settings("www.example.net"))
    assert server.run(*proxy("new", "www.example.net")) == 0


def _settings(fqdn: str):
    from deploy.settings import DeployPaths, DeploySettings

    return lambda: DeploySettings(DeployPaths(machine_fqdn=fqdn))


def custom(server: Server, name: str, hostname: str, fragment: str) -> list[str]:
    path = server.imports / "fragment"
    path.write_text(fragment, encoding="utf-8")
    return ["create", "custom", name, "--hostname", hostname, "--config-file", str(path)]


@pytest.mark.parametrize(
    "hostname", ["artifacts.example.net", "files.example.net", "downloads.example.net"]
)
def test_names_in_a_custom_fragment_count(server, hostname) -> None:
    server.project("artifacts", type="custom", config=True, hostname="a.example.net")
    (server.projects / "artifacts.conf").write_text(FRAGMENT, encoding="utf-8")
    server.refuses(*proxy("new", hostname), match="already used by project artifacts")


def test_sr12_a_new_custom_fragment_cannot_take_a_name(server) -> None:
    server.project("files")
    argv = custom(server, "new", "a.example.net", FRAGMENT)
    server.refuses(*argv, match="files.example.net is already used by project files")


def test_the_two_ports_of_one_site_are_no_clash(server) -> None:
    fragment = "ServerName a.example.net\n" * 2
    assert server.run(*custom(server, "new", "a.example.net", fragment)) == 0


# create and adopt: ports and accounts


@pytest.mark.parametrize("command", ["create", "adopt"])
@pytest.mark.parametrize(
    "fields", [GO, {"upstream_port": 3001}, {"upstream_port": 3001, "upstream_host": "::1"}]
)
def test_sr12_a_go_site_needs_a_port_of_its_own(server, command, fields) -> None:
    server.project("wiki", **fields)
    argv = source_backed("go", "new", "new.example.net", command=command, port=3001)
    server.refuses(*argv, match="port 3001 on this server is already used by project wiki")


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]", "LOCALHOST", "127.0.1.1"])
def test_sr12_a_proxy_cannot_use_the_port_of_a_go_site(server, host) -> None:
    server.project("wiki", **GO)
    message = server.refuses(
        *proxy("new", "new.example.net", 3001, host), match="already used by project wiki"
    )
    assert "create redirect" in message


def test_the_servers_own_name_means_a_local_port(server, monkeypatch) -> None:
    monkeypatch.setattr("deploy.cli.DeploySettings", _settings("host.example.net"))
    server.project("wiki", **GO)
    server.refuses(*proxy("new", "new.example.net", 3001, "Host.example.net"), match="port 3001")


def test_two_names_for_one_local_application_get_a_warning(server, capsys) -> None:
    server.project("grafana")
    assert server.run("--json", *proxy("second", "second.example.net", 3000)) == 0
    assert any("used by project grafana" in text for text in warnings(capsys))


def test_ports_of_other_servers_are_free(server, capsys) -> None:
    server.project("one", upstream_host="192.168.1.2")
    server.project("wiki", **GO)
    for number, port in enumerate((3000, 3001)):
        argv = proxy(f"new{number}", f"new{number}.example.net", port, "192.168.1.2")
        assert server.run("--json", *argv) == 0
        assert not any("port" in text for text in warnings(capsys))
    assert server.run(*source_backed("go", "go", "go.example.net", port=3000)) == 0


def test_create_refuses_the_account_of_another_project(server) -> None:
    server.project("wiki", **GO)
    argv = source_backed("static", "new", "new.example.net", username="wiki")
    server.refuses(*argv, match="project wiki already uses this account")


def test_two_adopted_sites_can_share_an_account_and_checkout(server) -> None:
    server.project("wiki", **GO)
    argv = source_backed("static", "new", "new.example.net", command="adopt", username="wiki")
    assert server.run(*argv) == 0


# Invalid records


def test_an_invalid_record_still_holds_its_hostname_and_port(server) -> None:
    server.project("broken", **{**GO, "home": "/"})
    message = server.refuses(*proxy("new", "Broken.example.net"), match="whose record is invalid")
    assert str(server.projects / "broken") in message
    argv = source_backed("go", "new", "new.example.net", port=3001)
    server.refuses(*argv, match="project broken, whose record is invalid")


def test_an_unreadable_record_blocks_only_its_site_file(server) -> None:
    (server.projects / "broken").write_text("{", encoding="utf-8")
    server.site("www.example.net", "Use VHost www.example.net\n")
    server.refuses(*proxy("new", "www.example.net"), match="no readable host name: broken")
    assert server.run(*proxy("new", "new.example.net")) == 0


# import


def test_sr12_import_cannot_take_the_hostname_of_another_project(server) -> None:
    server.project("wiki")
    server.project("new")
    for existing in (True, False):
        if not existing:
            (server.projects / "new").unlink()
            (server.sites / "new.example.net.conf").unlink()
        server.import_file("new", hostname="WIKI.example.net", upstream_port=4000)
        server.refuses("import", "new", match="already used by project wiki")


def test_sr12_import_cannot_take_a_hand_written_file(server) -> None:
    server.project("new")
    server.site("www.example.net", "by hand\n")
    server.import_file("new", hostname="www.example.net")
    server.refuses("import", "new", match="belongs to no project")


def test_sr12_import_cannot_take_the_port_of_a_go_site(server) -> None:
    server.project("wiki", **GO)
    server.project("new")
    server.import_file("new", upstream_port=3001)
    server.refuses("import", "new", match="port 3001")


def test_sr12_import_checks_the_names_in_a_fragment(server, capsys) -> None:
    server.project("files")
    server.import_file("new", FRAGMENT, type="custom", config=True)
    server.refuses("import", "new", "--accept-fragment", match="already used by project files")
    assert "ServerName" not in capsys.readouterr().err


def test_an_unchanged_import_is_quiet(server, capsys, monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    server.project("wiki", **GO)
    server.project("alias", upstream_port=3001)  # Made before ports were checked.
    server.project("second", upstream_port=3001)
    server.import_file("alias", upstream_port=3001)
    for _ in range(2):
        assert server.run("--json", "import", "alias") == 0
        assert warnings(capsys) == []


def test_sr12_import_with_a_new_hostname_removes_the_old_site(server, capsys) -> None:
    server.project("wiki")
    server.stage_everything()
    server.import_file("wiki", hostname="new.example.net")

    assert server.run("--json", "import", "wiki") == 0

    assert sorted(path.name for path in server.staged(server.sites).iterdir()) == [
        "new.example.net.conf"
    ]
    assert "new.example.net" in server.tls()
    assert "wiki.example.net" not in server.tls()
    assert any("wiki.example.net.conf was removed" in text for text in warnings(capsys))


def test_import_can_change_the_case_of_a_hostname(server) -> None:
    server.project("wiki")
    server.stage_everything()
    server.import_file("wiki", hostname="Wiki.example.net")
    assert server.run("import", "wiki") == 0
    files = list(server.staged(server.sites).iterdir())
    assert len(files) == 1
    assert "Use ProxyVHost Wiki.example.net 3000" in files[0].read_text(encoding="utf-8")


def test_import_that_leaves_a_shared_hostname_keeps_the_other_site(server) -> None:
    server.project("one", hostname="www.example.net", upstream_port=3000)
    server.project("two", hostname="www.example.net", upstream_port=4000)
    server.stage_everything()
    server.import_file("two", hostname="two.example.net", upstream_port=4000)

    assert server.run("import", "two") == 0

    site = server.staged(server.sites / "www.example.net.conf").read_text(encoding="utf-8")
    assert "Use ProxyVHost www.example.net 3000" in site
    assert "www.example.net" in server.tls()


def test_import_of_a_new_hostname_explains_the_account_comment(server, capsys) -> None:
    server.project("wiki", **GO, managed_user=True, managed_checkout=True)
    server.import_file("wiki", **{**GO, "hostname": "new.example.net"})
    assert server.run("--json", "import", "wiki") == 0
    assert any("usermod -c 'Website owner new.example.net' wiki" in t for t in warnings(capsys))


# Sites that clash already


@pytest.mark.parametrize("command", ["restart", "start", "import"])
def test_existing_clashes_keep_working_with_a_warning(server, capsys, command) -> None:
    server.project("one", hostname="www.example.net")
    server.project("two", hostname="WWW.example.net", upstream_port=4000)
    server.import_file("two", hostname="WWW.example.net", upstream_port=4000)
    assert server.run("--json", command, "two") == 0
    found = [text for text in warnings(capsys) if "already used by project one" in text]
    assert len(found) == 1


def test_update_warns_about_an_existing_clash(server, capsys) -> None:
    server.project("one", **GO)
    server.project("two", **{**GO, "username": "two", "home": "/home/two"})
    assert server.run("--json", "update", "two") == 0
    assert "Only one of the two services can run" in capsys.readouterr().err


def test_a_backup_copy_of_a_record_is_no_clash(server, capsys) -> None:
    server.project("wiki")
    for name in ("wiki.bak", "wiki~"):
        (server.projects / name).write_bytes((server.projects / "wiki").read_bytes())
    server.stage_everything()
    assert server.run("--json", "restart", "wiki") == 0
    assert not any("already used" in text for text in warnings(capsys))
    assert server.run("delete", "wiki") == 0
    assert not server.staged(server.sites / "wiki.example.net.conf").exists()


@pytest.mark.parametrize("force", [[], ["--force"]])
def test_sr12_delete_keeps_the_other_site_with_the_hostname(server, capsys, force) -> None:
    server.project("one", hostname="www.example.net", upstream_port=3000)
    server.project("two", hostname="www.example.net", upstream_port=4000)
    server.site("www.example.net", "Use ProxyVHost www.example.net 4000\n")
    server.stage_everything()

    assert server.run("--json", "delete", "two", *force) == 0

    site = server.staged(server.sites / "www.example.net.conf").read_text(encoding="utf-8")
    assert "Use ProxyVHost www.example.net 3000" in site
    assert "www.example.net" in server.tls()
    report = json.loads(capsys.readouterr().out)
    assert report["deleted"]["apache_site_file"] is None
    assert any("project one uses the host name" in text for text in report["warnings"])


@pytest.mark.parametrize("served", ["deleted", "other"])
def test_delete_beside_an_invalid_record_with_the_hostname(server, capsys, served) -> None:
    server.project("broken", hostname="www.example.net", upstream_port=0)
    server.project("two", hostname="www.example.net", upstream_port=4000)
    if served == "deleted":
        server.stage_everything()
        assert server.run("restart", "two") == 0
    else:
        server.site("www.example.net", "the site of the invalid record\n")
        server.stage_everything()
    capsys.readouterr()

    assert server.run("--json", "delete", "two") == 0

    path = server.staged(server.sites / "www.example.net.conf")
    if served == "deleted":
        # It would go on serving a site whose account may be gone.
        assert not path.exists()
    else:
        assert path.read_text(encoding="utf-8") == "the site of the invalid record\n"
        assert any("left in place" in text for text in warnings(capsys))


def test_delete_removes_the_hostname_from_a_preview_of_the_tls_state(server) -> None:
    server.project("wiki")
    assert server.run("delete", "wiki") == 0
    assert "wiki.example.net" not in server.tls()


def test_delete_keeps_an_account_that_another_project_uses(server, capsys) -> None:
    server.project("wiki", **GO, managed_user=True, managed_checkout=True)
    server.project("docs", **{**GO, "type": "static_site", "project_dir": "docs"})
    assert server.run("--json", "delete", "wiki") == 0
    assert "userdel" not in (server.stage / "cmdlog.sh").read_text(encoding="utf-8")
    assert any("project docs uses them too" in text for text in warnings(capsys))


def test_an_unreadable_fragment_of_another_project_blocks_nothing(server) -> None:
    server.project("legacy", type="custom", config=True)
    (server.projects / "legacy.conf").write_bytes(b"ServerAlias caf\xe9.example.net\n")
    assert server.run(*proxy("new", "new.example.net")) == 0
