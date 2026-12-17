"""The shared Apache configuration names the person who runs the server, and nobody else."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from deploy.cli import main
from deploy.settings import DeployPaths, DeploySettings

# Nobody can register a name below .arpa, so these addresses reach no one.
OPERATOR = "operator@deploy-tests.arpa"
OTHER = "somebody.else@old-server.arpa"
TERMS = "https://letsencrypt.org/repository/"
ADDRESS = re.compile(r"[^\s\"'<>]+@[^\s\"'<>]+")


@dataclass(frozen=True)
class Host:
    root: Path
    paths: DeployPaths

    @property
    def settings_file(self) -> Path:
        return self.paths.deploy_config

    def store(self, record: object) -> None:
        self.settings_file.parent.mkdir(parents=True, exist_ok=True)
        self.settings_file.write_text(json.dumps(record), encoding="utf-8")

    def stored(self) -> dict[str, object]:
        return json.loads(self.settings_file.read_text(encoding="utf-8"))

    def files(self) -> dict[str, bytes]:
        return files_below(self.root)


def files_below(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }


def addresses_below(root: Path) -> set[str]:
    contents = files_below(root).values()
    return {found for content in contents for found in ADDRESS.findall(content.decode())}


@pytest.fixture
def host(tmp_path, monkeypatch) -> Host:
    """A server with Fedora's httpd.conf, on which no `bootstrap-apache` has run."""
    root = tmp_path / "host"
    httpd = root / "etc/httpd"
    paths = DeployPaths(
        project_dir=root / "etc/projects",
        deploy_config=root / "etc/deploy/config.json",
        httpd_conf=httpd / "conf/httpd.conf",
        apache_sites_dir=httpd / "conf.sites.d",
        apache_tls_config=httpd / "conf.d/ssldomain.conf",
        apache_macros_config=httpd / "conf.d/macros.conf",
        ssl_conf=httpd / "conf.d/ssl.conf",
        brotli_module_conf=httpd / "conf.modules.d/00-brotli.conf",
        dav_module_conf=httpd / "conf.modules.d/00-dav.conf",
        cgi_module_conf=httpd / "conf.modules.d/01-cgi.conf",
        httpd_logrotate=root / "etc/logrotate.d/httpd",
        machine_fqdn="server.example.net",
    )
    paths.httpd_conf.parent.mkdir(parents=True)
    paths.httpd_conf.write_text(
        "ServerAdmin root@localhost\n"
        'Define server-status-addresses "127.0.0.1 ::1"\n'
        "IncludeOptional conf.sites.d/*.conf\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "deploy.command_handlers.DeploySettings", lambda: DeploySettings(paths=paths)
    )
    monkeypatch.setattr("deploy.apache_bootstrap.fetch_external_ip", lambda: "192.0.2.1")
    return Host(root, paths)


def test_the_first_run_needs_an_address(host, capsys) -> None:
    before = host.files()

    assert main(["bootstrap-apache"]) == 1

    message = capsys.readouterr().err
    assert "deploy bootstrap-apache --admin-email" in message
    assert host.files() == before


def test_the_address_is_remembered_and_can_be_changed(host) -> None:
    macros = host.paths.apache_macros_config

    assert main(["bootstrap-apache", "--admin-email", OPERATOR]) == 0
    assert host.stored() == {"admin_email": OPERATOR}
    first = macros.read_text(encoding="utf-8")
    assert f"MDContactEmail {OPERATOR}\n" in first
    assert set(ADDRESS.findall(first)) == {OPERATOR}

    assert main(["bootstrap-apache"]) == 0
    assert macros.read_text(encoding="utf-8") == first

    assert main(["bootstrap-apache", "--admin-email", OTHER]) == 0
    assert host.stored() == {"admin_email": OTHER}
    assert set(ADDRESS.findall(macros.read_text(encoding="utf-8"))) == {OTHER}


def test_only_the_first_run_names_the_certificate_terms(host, capsys) -> None:
    assert main(["bootstrap-apache", "--admin-email", OPERATOR]) == 0
    first = capsys.readouterr().err
    assert "Let's Encrypt" in first and TERMS in first and "you accept" in first

    assert main(["bootstrap-apache"]) == 0
    assert TERMS not in capsys.readouterr().err


def test_json_output_stays_json(host, capsys) -> None:
    host.paths.httpd_conf.write_text(f"ServerAdmin {OTHER}\n", encoding="utf-8")

    assert main(["--json", "bootstrap-apache", "--admin-email", OPERATOR]) == 0

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["admin_email"] == OPERATOR
    assert result["written"]["settings_file"] == str(host.settings_file)
    assert "httpd.conf" in result["warnings"][0]
    assert TERMS in output.err


@pytest.mark.parametrize("mode", [[], ["--all"], ["--ip"]])
def test_every_mode_writes_only_the_given_address(host, tmp_path, mode) -> None:
    stage = tmp_path / "stage"
    before = host.files()

    arguments = ["bootstrap-apache", *mode, "--admin-email", OPERATOR]
    assert main(["--configtest", str(stage), *arguments]) == 0

    assert host.files() == before
    assert addresses_below(stage) - {"root@localhost"} == {OPERATOR}
    staged_settings = stage / host.settings_file.relative_to("/")
    assert json.loads(staged_settings.read_text(encoding="utf-8")) == {"admin_email": OPERATOR}


def test_a_preview_works_with_the_address_stored_on_the_host(host, tmp_path) -> None:
    host.store({"admin_email": OPERATOR})
    stage = tmp_path / "stage"

    assert main(["--configtest", str(stage), "bootstrap-apache"]) == 0

    assert addresses_below(stage) == {OPERATOR, "root@localhost"}


def test_dry_run_writes_nothing(host, capsys) -> None:
    before = host.files()

    assert main(["--dry-run", "bootstrap-apache", "--admin-email", OPERATOR]) == 0

    assert host.files() == before
    assert not host.settings_file.parent.exists()
    assert TERMS in capsys.readouterr().err


def test_an_old_address_in_httpd_conf_is_reported_and_left_alone(host, capsys) -> None:
    old = f'ServerRoot "/etc/httpd"\n  serveradmin "{OTHER}"\nIncludeOptional conf.sites.d/*.conf\n'
    host.paths.httpd_conf.write_text(old, encoding="utf-8")

    assert main(["bootstrap-apache", "--admin-email", OPERATOR]) == 0

    output = capsys.readouterr()
    assert host.paths.httpd_conf.read_text(encoding="utf-8") == old
    assert f"line 2 of {host.paths.httpd_conf}" in output.err
    assert f"ServerAdmin {OPERATOR}" in output.err
    assert OTHER not in output.out + output.err
    # Apache takes this one for certificates, whatever httpd.conf says.
    macros = host.paths.apache_macros_config.read_text(encoding="utf-8")
    assert f"MDContactEmail {OPERATOR}\n" in macros

    host.paths.httpd_conf.write_text(old.replace(OTHER, OPERATOR), encoding="utf-8")
    assert main(["bootstrap-apache"]) == 0
    assert "httpd.conf" not in capsys.readouterr().err


def test_the_ip_mode_says_that_it_does_not_apply_a_new_address(host, capsys) -> None:
    assert main(["bootstrap-apache", "--ip", "--admin-email", OPERATOR]) == 0

    assert not host.paths.apache_macros_config.exists()
    assert "`deploy bootstrap-apache`" in capsys.readouterr().err


# The first group would change the meaning of an Apache directive.
@pytest.mark.parametrize(
    "address",
    [
        "a b@deploy-tests.arpa", "a@deploy-tests.arpa b", 'a"@deploy-tests.arpa',
        "a'@deploy-tests.arpa", "a@deploy-tests.arpa\n", "a\nInclude@deploy-tests.arpa",
        "$host@deploy-tests.arpa", "${HOME}@deploy-tests.arpa", "%{HOST}@deploy-tests.arpa",
        "#a@deploy-tests.arpa", "<a@deploy-tests.arpa>", "a\\@deploy-tests.arpa",
        "ü@deploy-tests.arpa", "a@deploy-tests.arpa>", "a@deploy-tests.arpa\x00",
        "", "@", "operator", "operator@", "@deploy-tests.arpa", "a@b@deploy-tests.arpa",
        "a..b@deploy-tests.arpa", ".a@deploy-tests.arpa", "-a@deploy-tests.arpa",
        "a@192.0.2.1", "a@deploy_tests.arpa", "mailto:a@deploy-tests.arpa",
        f"{'a' * 65}@deploy-tests.arpa",
        # Nobody reads mail at these.
        "root@localhost", "root@localhost.localdomain", "you@example.net", "you@EXAMPLE.com",
        "you@mail.example.org", "you@site.invalid", "you@server.local", "you@server.test",
    ],
)  # fmt: skip
def test_unusable_addresses_are_refused(host, capsys, address) -> None:
    before = host.files()

    assert main(["bootstrap-apache", f"--admin-email={address}"]) == 1
    assert "--admin-email" in capsys.readouterr().err
    assert host.files() == before

    host.store({"admin_email": address})
    before = host.files()
    assert main(["bootstrap-apache"]) == 1
    message = capsys.readouterr().err
    assert str(host.settings_file) in message and "--admin-email" in message
    assert host.files() == before

    assert main(["bootstrap-apache", "--admin-email", OPERATOR]) == 0
    assert host.stored() == {"admin_email": OPERATOR}


@pytest.mark.parametrize("address", [
    "first.last+apache_1-x@sub.deploy-tests.arpa", "a@deploy-tests.arpa",
])  # fmt: skip
def test_ordinary_addresses_are_accepted(host, address) -> None:
    assert main(["bootstrap-apache", "--admin-email", address]) == 0
    assert host.stored() == {"admin_email": address}


def test_other_settings_and_the_file_mode_are_kept(host) -> None:
    other = {"future": {"list": [1, None, "ü"]}, "admin_email": OTHER}
    host.store(other)
    host.settings_file.chmod(0o640)
    inode = host.settings_file.stat().st_ino

    assert main(["bootstrap-apache", "--admin-email", OPERATOR]) == 0

    assert host.stored() == {**other, "admin_email": OPERATOR}
    assert host.settings_file.stat().st_mode & 0o777 == 0o640
    # A new file took the place of the old one, so nobody can see half of it.
    assert host.settings_file.stat().st_ino != inode
    assert list(host.settings_file.parent.iterdir()) == [host.settings_file]


@pytest.mark.parametrize("content", ["{", "[]", '"text"', "\udcff"])
def test_damaged_settings_are_reported_and_kept(host, capsys, content) -> None:
    host.settings_file.parent.mkdir(parents=True)
    host.settings_file.write_bytes(content.encode("utf-8", "surrogateescape"))
    before = host.files()

    assert main(["bootstrap-apache", "--admin-email", OPERATOR]) == 1

    assert str(host.settings_file) in capsys.readouterr().err
    assert host.files() == before


@pytest.mark.parametrize("exists", [True, False])
def test_a_symbolic_link_is_not_followed(host, tmp_path, capsys, exists) -> None:
    target = tmp_path / "target.json"
    if exists:
        target.write_text(json.dumps({"admin_email": OTHER}), encoding="utf-8")
    host.settings_file.parent.mkdir(parents=True)
    host.settings_file.symlink_to(target)

    for arguments in ([], ["--admin-email", OPERATOR]):
        assert main(["bootstrap-apache", *arguments]) == 1
        assert "symbolic link" in capsys.readouterr().err

    assert target.exists() == exists
    assert not host.paths.apache_macros_config.exists()


def test_other_commands_need_no_address(host, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("deploy.cli.DeploySettings", lambda: DeploySettings(paths=host.paths))
    command = ["create", "proxy", "wiki", "--hostname", "wiki.example.net"]

    assert main(["--configtest", str(tmp_path / "a"), *command, "--upstream-port", "3000"]) == 0
    assert main(["show", "projects"]) == 0
    assert not host.settings_file.exists()
