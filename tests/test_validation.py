"""Field rules, tested through the command line with --configtest."""

import json
import re
import shlex
from pathlib import Path

import pytest

from deploy.cli import main
from deploy.errors import AdoptPreflightError, ImportPreflightError, ProjectValidationError

DOCS = sorted((Path(__file__).parents[1] / "docs").glob("*.md"))
NAME_COMMANDS = ("show", "export", "import", "delete", "restart", "start", "stop", "update", "logs")


class Host:
    """A temporary server: project records, Apache sites and a staging prefix."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.projects = root / "projects"
        self.sites = root / "sites"
        self.stage = root / "stage"
        self.projects.mkdir()
        self.sites.mkdir()

    def run(self, *argv: str, mode: tuple[str, ...] | None = None) -> int:
        return main(
            [
                *(mode or ("--configtest", str(self.stage))),
                "--project-dir",
                str(self.projects),
                "--apache-sites-dir",
                str(self.sites),
                "--apache-tls-config",
                str(self.root / "conf.d" / "ssldomain.conf"),
                *argv,
            ]
        )

    def files(self) -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def record(self, name: str, **fields: object) -> None:
        (self.projects / name).write_text(json.dumps(fields), encoding="utf-8")

    def staged(self, path: Path) -> Path:
        return self.stage / path.relative_to(path.anchor)

    def clone(self) -> list[str]:
        """The logged git clone command, unwrapped from sudo and its shell."""
        line = next(line for line in self.cmdlog().splitlines() if "git clone" in line)
        argv = shlex.split(line)
        return argv if argv[0] == "git" else shlex.split(argv[-1].partition("exec ")[2])

    def cmdlog(self) -> str:
        return (self.stage / "cmdlog.sh").read_text(encoding="utf-8")


@pytest.fixture
def host(tmp_path, monkeypatch) -> Host:
    root = tmp_path / "host"
    root.mkdir()
    cwd = root / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return Host(root)


def refuse(host: Host, argv: list[str], match: str) -> None:
    before = host.files()
    for mode in (None, ("--dry-run",)):
        with pytest.raises(ProjectValidationError, match=match):
            host.run(*argv, mode=mode)
    assert host.files() == before
    assert not host.stage.exists()


VALUES = {
    "static": {
        "--hostname": "demo.example.net",
        "--source-type": "git",
        "--source": "https://git.example.net/demo.git",
        "--username": "demo",
        "--home": "/home/demo",
    },
    "redirect": {"--hostname": "demo.example.net", "--to-hostname": "www.example.net"},
    "proxy": {"--hostname": "demo.example.net", "--upstream-port": "3000"},
}
VALUES["wsgi"] = VALUES["static"]
VALUES["go"] = {**VALUES["static"], "--upstream-port": "3000"}


def site(
    kind: str, name: str = "demo", command: str = "create", **options: str | None
) -> list[str]:
    """Command line for a valid site, with the given options replaced or removed."""
    values: dict[str, str | None] = {
        **VALUES[kind],
        **{f"--{key.replace('_', '-')}": value for key, value in options.items()},
    }
    arguments = [f"{key}={value}" for key, value in values.items() if value is not None]
    return [command, kind, name, *arguments]


# SR-05, one test for each row of the table


def test_sr05_hostname_cannot_leave_the_sites_directory(host) -> None:
    refuse(host, site("proxy", hostname="../../../escaped/evil"), "hostname")


def test_sr05_redirect_target_cannot_add_apache_directives(host) -> None:
    target = 'www.example.net\nCustomLog "|/bin/evil" combined'
    refuse(host, site("redirect", to_hostname=target), "to_hostname")


def test_sr05_project_name_cannot_be_absolute(host) -> None:
    refuse(host, site("proxy", name=str(host.root / "escaped")), "project name")


def test_sr05_source_cannot_be_a_git_option(host) -> None:
    refuse(host, site("static", source="--upload-pack=/bin/evil"), "source")


def test_sr05_go_port_must_be_a_port(host) -> None:
    refuse(host, site("go", upstream_port="-5"), "upstream_port")


def test_sr05_username_cannot_be_a_numeric_id(host) -> None:
    refuse(host, site("static", username="#0"), "username")


# Every field


@pytest.mark.parametrize(
    "name",
    ["", ".", "..", "../x", "a/b", "/etc/x", "-x", "a b", "demo\n", "demö", "a%n", "x.conf",
     "projects", ".hidden", "a" * 129],
)
def test_refuses_project_names(host, name) -> None:
    argv = site("proxy")
    argv[2:3] = []
    refuse(host, [*argv, "--", name], "project name")


@pytest.mark.parametrize("command", NAME_COMMANDS)
def test_commands_refuse_names_that_leave_the_project_directory(host, command) -> None:
    (host.root / "outside").write_text("{}", encoding="utf-8")
    (host.root / "outside.conf").write_text("x", encoding="utf-8")
    for name in ("../outside", str(host.root / "outside"), "x.conf", "demo\n"):
        refuse(host, [command, name], "project name")


def test_forced_delete_refuses_a_path_as_name(host) -> None:
    refuse(host, ["delete", "--force", "../outside"], "project name")


@pytest.mark.parametrize(
    "hostname",
    ["", "a b", "demo.example.net\n", "demo.example.net.", "*.example.net", "my_site.example.net",
     "démo.example.net", "-a.example.net", "a-.example.net", "a..net", ".example.net",
     "192.168.1.10", "demo.example.net:8443", "demo.example.net/x", "a%n.net", "$host",
     "a" * 64 + ".net", ".".join(["a" * 60] * 4)],
)
def test_refuses_hostnames(host, hostname) -> None:
    refuse(host, site("proxy", hostname=hostname), "invalid field: hostname")
    refuse(host, site("redirect", to_hostname=hostname), "invalid field: to_hostname")


@pytest.mark.parametrize(
    "hostname",
    ["www.example.net", "Example.NET", "localhost", "xn--bcher-kva.example", "4chan.org",
     "a.1password.com", "a--b.example.net"],
)
def test_accepts_hostnames(host, hostname) -> None:
    assert host.run(*site("redirect", hostname=hostname, to_hostname=hostname)) == 0
    assert host.staged(host.sites / f"{hostname}.conf").exists()


@pytest.mark.parametrize(
    "username",
    ["", "0", "1000", "٠", "-demo", "demo\n", "de mo", "démo", "a:b", "%u", "a/b",
     "x" * 33],
)
def test_refuses_usernames(host, username) -> None:
    refuse(host, site("static", username=username), "username")


@pytest.mark.parametrize("username", ["demo", "kris-web", "_svc", "Web.User", "4u"])
def test_accepts_usernames(host, username) -> None:
    assert host.run(*site("static", username=username)) == 0


@pytest.mark.parametrize(
    "home",
    ["", "/", "//", "demo", "~demo", "/home/../etc", "/home/./demo", "/home/demo\n", "/home/a b",
     "/home/%u", "/home/$x", "/etc", "/etc/", "/etc/demo", "/root", "/proc/1", "/home", "/usr",
     "/var/", "/home/démo"],
)
def test_refuses_homes(host, home) -> None:
    refuse(host, site("static", home=home), "home")


@pytest.mark.parametrize(
    "home",
    ["/home/demo", "/home/demo/", "/srv/www.example.net", "/var/lib/demo", "/opt/demo_1/x+y"],
)
def test_accepts_homes(host, home) -> None:
    assert host.run(*site("static", command="adopt", home=home)) == 0


@pytest.mark.parametrize("mode", [("--dry-run",), None])
@pytest.mark.parametrize("kind", ["static", "wsgi", "go"])
@pytest.mark.parametrize("username", ["root", "apache"])
def test_adopt_refuses_system_accounts_by_name_in_every_mode(host, mode, kind, username) -> None:
    before = host.files()
    with pytest.raises(AdoptPreflightError, match=f"{username} is a system account"):
        host.run(*site(kind, command="adopt", username=username), mode=mode)
    assert host.files() == before


@pytest.mark.parametrize(
    "directory",
    [".", "..", "../x", "a/../../x", "/etc", "a//b", "-x", "a b", "site\n", "%n", ".ssh",
     "a/.git", "sïte"],
)
def test_refuses_project_directories(host, directory) -> None:
    refuse(host, site("static", project_dir_name=directory), "project_dir")


@pytest.mark.parametrize("directory", ["site", "SnackBag-Extras", "www.example.net", "a/b", "a/"])
def test_accepts_project_directories(host, directory) -> None:
    assert host.run(*site("static", project_dir_name=directory)) == 0


@pytest.mark.parametrize(
    "source",
    ["", "-x", "http://git.example.net/x.git", "git://git.example.net/x.git", "file:///srv/x.git",
     "ext::sh -c evil", "ext::evil", "ext::sh@host:x", "HTTPS://git.example.net/x", "https://", "https:///x",
     "https://-evil/x", "https://git.example.net/a b", "https://git.example.net/x\n",
     "https://git.example.net:port/x", "ssh://-oProxyCommand=evil/x",
     "ssh://-oProxyCommand=evil@host/x", "-oProxyCommand=evil@host:x", "git@-evil:x", "git@host:",
     "git@host:-x", "git@host::x", "git@host:x\n", "git@host://x", "relative/path", "/srv/x\n",
     "/srv/*", "https://git.example.net/é"],
)
def test_refuses_git_sources(host, source) -> None:
    refuse(host, site("static", source=source), "source")


@pytest.mark.parametrize(
    "source",
    ["https://github.com/example/site.git", "https://git.example.net:8443/a/b%20c",
     "https://[::1]/x.git", "https://x.net/~me/a.git",
     "ssh://git@git.example.net:2222/x.git", "ssh://git.example.net/x.git",
     "git@github.com:example/site.git", "git@host:/srv/git/x.git", "git@host:~me/x.git",
     "github-work:example/site.git", "/srv/git/x.git"],
)
def test_accepts_git_sources(host, source) -> None:
    assert host.run(*site("static", source=source)) == 0
    assert host.clone() == ["git", "clone", "--", source, "/home/demo/checkout"]


@pytest.mark.parametrize(
    "source",
    ["", "-x", "--upload-pack=evil", "ext::sh -c evil", "https://git.example.net/x.git", "/srv/*",
     "/srv/x\n", "/srv/a\tb"],
)
def test_refuses_local_sources(host, source) -> None:
    refuse(host, site("static", source_type="local_git", source=source), "source")


@pytest.mark.parametrize("source", [".", "../tree", "tree", "my tree", "bäume/x"])
def test_accepts_local_sources_relative_to_the_current_directory(host, source) -> None:
    assert host.run(*site("static", source_type="local_git", source=source)) == 0
    resolved = str(Path(source).resolve())
    assert f"-C {shlex.quote(resolved)} bundle create " in host.cmdlog()
    *options, end_of_options, bundle, checkout = host.clone()
    assert options[:2] == ["git", "clone"]
    assert (end_of_options, checkout) == ("--", "/home/demo/checkout")
    assert bundle.endswith("/source.bundle")


@pytest.mark.parametrize("command", ["create", "adopt"])
@pytest.mark.parametrize("kind", ["static", "wsgi", "go"])
@pytest.mark.parametrize(
    ("source", "stored"),
    [("../tree", "{root}/tree"), ("tree", "{root}/cwd/tree"), ("~/tree", "{root}/home/tree"),
     ("/srv/git/x", "/srv/git/x")],
)
def test_stores_the_full_path_of_a_local_source(
    host, monkeypatch, command, kind, source, stored
) -> None:
    monkeypatch.setenv("HOME", str(host.root / "home"))
    argv = site(kind, command=command, source_type="local_git", source=source)
    assert host.run(*argv) == 0
    record = json.loads(host.staged(host.projects / "demo").read_text(encoding="utf-8"))
    assert record["source"] == stored.format(root=host.root.resolve())


def local_record(source: str) -> dict[str, object]:
    return {
        "type": "static_site", "project": "demo", "hostname": "demo.example.net",
        "source_type": "local_git", "source": source, "username": "demo",
        "home": "/home/demo", "project_dir": "checkout",
    }  # fmt: skip


@pytest.mark.parametrize("source", ["../tree", "tree", "~/tree"])
def test_import_refuses_a_local_source_without_a_full_path(host, source) -> None:
    Path("demo").write_text(json.dumps(local_record(source)), encoding="utf-8")
    before = host.files()
    for mode in (None, ("--dry-run",)):
        with pytest.raises(ImportPreflightError, match="full path"):
            host.run("import", "demo", mode=mode)
    assert host.files() == before


@pytest.mark.parametrize(("source", "warns"), [("../tree", True), ("/srv/tree", False)])
def test_update_warns_about_an_older_record_without_a_full_path(
    host, capsys, source, warns
) -> None:
    host.record("demo", **local_record(source))
    assert host.run("--json", "update", "demo") == 0
    output = capsys.readouterr()
    json.loads(output.out)
    assert ("warning: " in output.err) == warns
    if warns:
        assert str(host.root.resolve() / "tree") in output.err
        assert str(host.projects / "demo") in output.err


@pytest.mark.parametrize("port", ["0", "-1", "65536"])
@pytest.mark.parametrize("kind", ["go", "proxy"])
def test_refuses_ports(host, kind, port) -> None:
    refuse(host, site(kind, upstream_port=port), "upstream_port")


@pytest.mark.parametrize(
    "binary", ["", ".", "../x", "/bin/sh", "-x", "a b", "x\n", "%n", "$x", "bin/", ".git/x"]
)
def test_refuses_binary_names(host, binary) -> None:
    refuse(host, site("go", binary_name=binary), "binary_name")


@pytest.mark.parametrize(
    "service", ["", "../x", "/x", "a/b", "-x", "a b", "x\n", "%n", "x*", "x;y", "x" * 129]
)
def test_refuses_service_names(host, service) -> None:
    refuse(host, site("go", service_name=service), "service_name")


def test_accepts_binary_and_service_names(host) -> None:
    assert host.run(*site("go", binary_name="bin/wiki", service_name="wiki@blue")) == 0
    assert "systemctl enable --now wiki@blue.service" in host.cmdlog()


def documented_commands() -> list[list[str]]:
    commands = []
    for document in DOCS:
        for block in re.findall(r"```sh\n(.*?)```", document.read_text(encoding="utf-8"), re.S):
            for line in block.replace("\\\n", " ").splitlines():
                words = shlex.split(line)
                for command in ("create", "adopt"):
                    if words[:1] == ["deploy"] and command in words and "--help" not in words:
                        commands.append(words[words.index(command) :])
    return commands


def test_finds_the_documented_examples() -> None:
    assert len(documented_commands()) >= 11


@pytest.mark.parametrize("argv", documented_commands(), ids=lambda argv: " ".join(argv[:3]))
def test_accepts_documented_examples(host, argv) -> None:
    Path("artifacts.conf").write_text("<VirtualHost *:443>\n</VirtualHost>\n", encoding="utf-8")
    assert host.run(*argv) == 0
    assert host.staged(host.projects / argv[2]).exists()


# Stored records and imports

STATIC = {
    "type": "static_site",
    "project": "bad",
    "hostname": "bad.example.net",
    "source_type": "git",
    "source": "git@example.net:bad.git",
    "username": "bad",
    "project_dir": "checkout",
    "home": "/home/bad",
    "managed_user": True,
    "managed_checkout": True,
}
GO = {**STATIC, "type": "go_site", "upstream_port": 3000}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("hostname", "../evil"),
        ("source", "--upload-pack=evil"),
        ("username", "#0"),
        ("project_dir", "../../etc"),
        ("home", "/"),
        ("upstream_port", True),
        ("binary_name", "../x"),
        ("service_name", "x y"),
    ],
)
def test_import_and_restart_apply_the_field_rules(host, field, value) -> None:
    record = {**GO, field: value}
    Path("bad").write_text(json.dumps(record), encoding="utf-8")
    refuse(host, ["import", "bad"], field)
    host.record("bad", **record)
    refuse(host, ["restart", "bad"], field)


def test_legacy_records_still_load(host) -> None:
    legacy = {
        "webauthn": {
            "type": "wsgi_site", "hostname": "webauthn.example.net", "username": "webauthn",
            "github": "git@github.com:example/webauthn.git", "projectdir": "webauthn",
            "home": "/home/webauthn",
        },
        "homeless": {
            "type": "static_site", "hostname": "homeless.example.net", "username": "homeless",
            "github": "git@github.com:example/homeless.git", "projectdir": "/srv/homeless",
        },
        "wiki": {
            "type": "go_site", "hostname": "wiki.example.net", "username": "wiki", "port": 3001,
            "github": "/srv/git/wiki", "projectdir": "wiki", "home": "/srv/wiki",
            "binary_name": "", "service_name": "",
        },
        "old.example.net": {
            "type": "redirect_site", "hostname": "old.example.net", "to_hostame": "new.example.net",
        },
    }
    for name, record in legacy.items():
        host.record(name, project=name, **record)
    for name in legacy:
        assert host.run("restart", name) == 0
    assert "Use StaticVHost homeless.example.net /srv/homeless\n" in host.staged(
        host.sites / "homeless.example.net.conf"
    ).read_text(encoding="utf-8")
    assert "systemctl restart wiki.service" in host.cmdlog()


def broken_records(host: Host) -> None:
    host.record("bad-host", type="proxy", hostname="../evil", port=3000)
    (host.projects / "bad-json").write_text("{", encoding="utf-8")
    (host.projects / "bad-text").write_bytes(b"\xff\xfe")
    (host.projects / "bad-list").write_text("[]", encoding="utf-8")
    (host.projects / "bad name").write_text("{}", encoding="utf-8")
    host.record("good", type="proxy", hostname="good.example.net", port=3000)


BROKEN = ["bad name", "bad-host", "bad-json", "bad-list", "bad-text"]


def test_show_projects_lists_broken_records(host, capsys) -> None:
    broken_records(host)

    assert host.run("--json", "show", "projects") == 0

    output = capsys.readouterr()
    assert json.loads(output.out) == [
        *({"name": name, "type": "<invalid>"} for name in BROKEN),
        {"name": "good", "type": "proxy"},
    ]
    for name in BROKEN:
        assert name in output.err


@pytest.mark.parametrize("command", ["restart", "start", "delete"])
def test_broken_records_do_not_stop_work_on_other_sites(host, capsys, command) -> None:
    broken_records(host)

    assert host.run("--json", command, "good") == 0

    warnings = json.loads(capsys.readouterr().out)["warnings"]
    for name in BROKEN:
        assert any(f"project record {name}:" in warning for warning in warnings)
    assert "evil" not in host.staged(host.root / "conf.d" / "ssldomain.conf").read_text()


def test_commands_on_a_broken_record_refuse(host) -> None:
    broken_records(host)
    for command in ("show", "export", "restart", "start", "stop", "update", "logs"):
        for name in ("bad-json", "bad-text", "bad-host"):
            refuse(host, [command, name], "bad-|hostname")


# Deleting an invalid record


@pytest.fixture
def staged_host(host) -> Host:
    """A server whose projects and sites are already staged, so --configtest can delete them."""
    for directory in (host.projects, host.sites):
        host.staged(directory).mkdir(parents=True)
    return host


@pytest.mark.parametrize("force", [False, True])
def test_delete_of_an_invalid_record_leaves_account_and_service(
    staged_host, capsys, force
) -> None:
    host = staged_host
    record = host.staged(host.projects / "bad")
    fragment = host.staged(host.projects / "bad.conf")
    site_file = host.staged(host.sites / "bad.example.net.conf")
    record.write_text(json.dumps({**GO, "home": "/", "service_name": "sshd"}), encoding="utf-8")
    fragment.write_text("x", encoding="utf-8")
    site_file.write_text("x", encoding="utf-8")

    assert host.run("--json", "delete", "bad", *(["--force"] if force else [])) == 0

    assert not record.exists()
    assert not fragment.exists()
    assert not site_file.exists()
    commands = [line for line in host.cmdlog().splitlines() if line.startswith("systemctl")]
    assert host.cmdlog().splitlines()[3:] == commands
    assert commands and all(line.endswith(" httpd.service") for line in commands)
    report = json.loads(capsys.readouterr().out)
    assert report["project"] is None
    assert report["deleted"]["apache_site_file"] == str(site_file)
    assert report["deleted"]["backup_archive"] is None
    warning = report["warnings"][0]
    assert "bad is invalid" in warning
    assert "home" in warning
    assert "account" in warning


def test_delete_of_an_invalid_record_never_uses_a_bad_hostname(staged_host, capsys) -> None:
    host = staged_host
    outside = host.staged(host.root / "outside.conf")
    outside.write_text("keep", encoding="utf-8")
    record = host.staged(host.projects / "bad")
    record.write_text(json.dumps({**STATIC, "hostname": "../outside"}), encoding="utf-8")

    assert host.run("--json", "delete", "bad") == 0

    assert outside.read_text(encoding="utf-8") == "keep"
    assert not record.exists()
    report = json.loads(capsys.readouterr().out)
    assert report["deleted"]["apache_site_file"] is None
    assert any("Apache site file" in warning for warning in report["warnings"])


def test_delete_of_an_invalid_record_keeps_another_site_online(staged_host) -> None:
    host = staged_host
    host.record("good", type="proxy", hostname="good.example.net", port=3000)
    host.record("bad", **{**STATIC, "hostname": "GOOD.example.net", "home": "/"})
    site_file = host.staged(host.sites / "GOOD.example.net.conf")
    site_file.write_text("keep", encoding="utf-8")

    assert host.run("delete", "bad") == 0

    # These are two files where the file system tells GOOD from good.
    kept = host.staged(host.sites / "good.example.net.conf").read_text(encoding="utf-8")
    assert "Use ProxyVHost good.example.net 3000" in kept


def test_delete_of_malformed_json(staged_host) -> None:
    record = staged_host.staged(staged_host.projects / "bad")
    record.write_text("{", encoding="utf-8")
    assert staged_host.run("delete", "bad") == 0
    assert not record.exists()


def test_delete_of_an_invalid_record_in_dry_run_changes_nothing(host, capsys) -> None:
    host.record("bad", **{**STATIC, "home": "/"})
    before = host.files()
    assert host.run("delete", "bad", mode=("--dry-run",)) == 0
    assert host.files() == before
    assert "warning: project record bad is invalid" in capsys.readouterr().out
