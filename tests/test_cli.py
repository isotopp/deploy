import json
import re
from datetime import UTC, datetime
from pathlib import Path

from deploy.cli import main
from deploy.errors import CreatePreflightError, ImportPreflightError

# How every static site ends: the updater, if any, then the permissions, all as the site user.
READ_KEKS_UPDATER = (
    "sudo -u keks -- sh -c 'test -e \"$1\" || test -L \"$1\" || exit 3; "
    "test -f \"$1\" && exec cat -- \"$1\"' sh /home/keks/checkout/pyproject.toml\n"
)
FINISH_KEKS = (
    "sudo -u keks -- sh -lc 'cd /home/keks/checkout && exec "
    """'"'"'<updater named in /home/keks/checkout/pyproject.toml, if any>'"'"''\n"""
    "sudo -u keks -- env --chdir=/ find -H /home/keks -maxdepth 0 "
    "'(' -user keks -exec chmod 711 '{}' + -o '!' -perm -001 -print0 ')'\n"
    "sudo -u keks -- env --chdir=/ find -H /home/keks/checkout -name .git -prune "
    "-o -type d -user keks '!' -perm -555 '!' -exec chmod a+rX '{}' ';' -print0 "
    "-o -type f -user keks -exec chmod a+rX '{}' + "
    "-o '!' -user keks '(' -type d '!' -perm -005 -o -type f '!' -perm -004 ')' -print0 -prune\n"
)


def test_show_projects_as_json(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "plik").write_text(
        '{"type":"proxy","project":"plik","hostname":"plik.home.koehntopp.de","port":8084}\n',
        encoding="utf-8",
    )

    exit_code = main(["--json", "--project-dir", str(project_dir), "show", "projects"])

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == [{"name": "plik", "type": "proxy"}]


def test_show_projects_prints_name_and_type_table(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "alpha").write_text(
        '{"type":"proxy","project":"alpha","hostname":"alpha.example.invalid","port":8084}\n',
        encoding="utf-8",
    )
    (project_dir / "beta").write_text(
        '{"type":"custom","project":"beta","hostname":"beta.example.invalid","config":true}\n',
        encoding="utf-8",
    )

    exit_code = main(["--project-dir", str(project_dir), "show", "projects"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "NAME" in out
    assert "TYPE" in out
    assert "alpha" in out
    assert "proxy" in out
    assert "beta" in out
    assert "custom" in out


def test_version_outputs_current_package_version(capsys) -> None:
    exit_code = main(["version"])

    assert exit_code == 0
    assert re.fullmatch(r"\d+\.\d+\.\d+", capsys.readouterr().out.strip())


def test_version_outputs_json(capsys) -> None:
    exit_code = main(["--json", "version"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert re.fullmatch(r"\d+\.\d+\.\d+", payload["version"])


def test_export_writes_json_and_fragment(tmp_path, monkeypatch) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "kris").write_text(
        '{"type":"custom","project":"kris","hostname":"kris.home.koehntopp.de","config":true}\n',
        encoding="utf-8",
    )
    (project_dir / "kris.conf").write_text(
        "<VirtualHost *:443>\n    ServerName kris.home.koehntopp.de\n</VirtualHost>\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    exit_code = main(
        [
            "--project-dir",
            str(project_dir),
            "export",
            "kris",
        ]
    )

    assert exit_code == 0
    assert (tmp_path / "kris").exists()
    assert (tmp_path / "kris.conf").exists()
    assert '"type": "custom"' in (tmp_path / "kris").read_text(encoding="utf-8")
    assert "ServerName kris.home.koehntopp.de" in (
        tmp_path / "kris.conf"
    ).read_text(encoding="utf-8")


def test_show_custom_prints_fragment_only_once(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    fragment = "<VirtualHost *:443>\n    ServerName kris.home.koehntopp.de\n</VirtualHost>\n"
    (project_dir / "kris").write_text(
        '{"type":"custom","project":"kris","hostname":"kris.home.koehntopp.de","config":true}\n',
        encoding="utf-8",
    )
    (project_dir / "kris.conf").write_text(fragment, encoding="utf-8")

    exit_code = main(["--project-dir", str(project_dir), "show", "kris"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert out.count("fragment:") == 1
    assert out.count("<VirtualHost *:443>") == 1


def test_import_writes_project_and_fragment(tmp_path, monkeypatch, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "kris").write_text(
        '{"type":"custom","project":"kris","hostname":"kris.home.koehntopp.de","config":true}\n',
        encoding="utf-8",
    )
    (tmp_path / "kris.conf").write_text(
        "<VirtualHost *:443>\n    ServerName kris.home.koehntopp.de\n</VirtualHost>\n",
        encoding="utf-8",
    )

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(tmp_path / "staging"),
            "--project-dir",
            str(project_dir),
            "import",
            "kris",
            "--accept-fragment",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"phase": "import"' in out
    assert '"fragment_file"' in out


def test_import_rejects_type_changes(tmp_path, monkeypatch) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "playout").write_text(
        '{"type":"wsgi_site","project":"playout","hostname":"playout.snackbag.net","source":"git@example.invalid:playout.git","source_type":"git","username":"playout","project_dir":"playout","managed_user":false,"managed_checkout":false}\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    (tmp_path / "playout").write_text(
        '{"type":"custom","project":"playout","hostname":"playout.snackbag.net","config":true}\n',
        encoding="utf-8",
    )
    (tmp_path / "playout.conf").write_text(
        "<VirtualHost *:443>\n</VirtualHost>\n",
        encoding="utf-8",
    )

    try:
        main(["--project-dir", str(project_dir), "import", "playout"])
    except ImportPreflightError as exc:
        assert "project type changes are not allowed" in str(exc)
    else:
        raise AssertionError("expected ImportPreflightError")


def test_create_proxy_preview_as_json(capsys) -> None:
    exit_code = main(
        [
            "--json",
            "--dry-run",
            "create",
            "proxy",
            "immich",
            "--hostname",
            "immich.home.koehntopp.de",
            "--upstream-port",
            "2283",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"phase": "apply"' in out
    assert '"mode": "dry_run"' in out
    assert '"project_type": "proxy"' in out


def test_verbose_create_reports_steps_and_summary(capsys) -> None:
    exit_code = main(
        [
            "--verbose",
            "--dry-run",
            "create",
            "proxy",
            "immich",
            "--hostname",
            "immich.home.koehntopp.de",
            "--upstream-port",
            "2283",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "verbose: start step prepare project for create" in out
    assert "verbose: done step restart httpd in " in out
    assert "verbose: summary for create" in out


def test_create_wsgi_subcommand_parses_type_specific_options(capsys) -> None:
    exit_code = main(
        [
            "--json",
            "--dry-run",
            "create",
            "wsgi",
            "webauthn",
            "--hostname",
            "webauthn.home.koehntopp.de",
            "--source-type",
            "git",
            "--source",
            "git@github.com:isotopp/webauthn-test.git",
            "--username",
            "webauthn",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"project_type": "wsgi_site"' in out
    assert '"source_type": "git"' in out
    assert '"source": "git@github.com:isotopp/webauthn-test.git"' in out


def test_create_go_subcommand_parses_type_specific_options(capsys) -> None:
    exit_code = main(
        [
            "--json",
            "--dry-run",
            "create",
            "go",
            "wiki",
            "--hostname",
            "wiki.snackbag.net",
            "--source-type",
            "git",
            "--source",
            "git@github.com:snackbag/wiki.git",
            "--username",
            "wiki",
            "--upstream-port",
            "3001",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"project_type": "go_site"' in out
    assert '"upstream_port": 3001' in out


def test_create_preview_skips_unsupported_host_projects(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "legacy-bot").write_text(
        '{"type":"discord_bot","project":"legacy-bot","hostname":"bot.example.invalid"}\n',
        encoding="utf-8",
    )

    exit_code = main(
        [
            "--json",
            "--dry-run",
            "--project-dir",
            str(project_dir),
            "create",
            "proxy",
            "immich",
            "--hostname",
            "immich.home.koehntopp.de",
            "--upstream-port",
            "2283",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"project_type": "proxy"' in out
    assert (
        "skipping unsupported project record legacy-bot: unsupported project type: discord_bot"
        in out
    )


def test_create_static_site_does_not_uv_sync(tmp_path, capsys) -> None:
    configtest_prefix = tmp_path / "staging"
    project_dir = tmp_path / "projects"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "create",
            "static",
            "keks",
            "--hostname",
            "keks.home.koehntopp.de",
            "--source-type",
            "local_git",
            "--source",
            "/home/codex/site",
            "--username",
            "keks",
        ]
    )

    assert exit_code == 0
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    private = re.search(r"/var/tmp/deploy-keks-[0-9a-f]{16}", cmdlog)
    assert private is not None
    commands = cmdlog.replace(private[0], "PRIVATE").split("\n\n", 1)[1]
    as_keks = "sudo -u keks -- env GIT_TERMINAL_PROMPT=0 sh -lc"
    assert commands.startswith(
        "apachectl configtest\n"
        "git -C /home/codex/site rev-parse --is-shallow-repository --symbolic-full-name HEAD\n"
        "useradd -m -c 'Website owner keks.home.koehntopp.de' keks\n"
        "mkdir -p /home/keks\n"
        "chown keks:keks /home/keks\n"
        "mkdir -m 0700 PRIVATE\n"
        "git -C /home/codex/site bundle create - --branches --tags > PRIVATE/source.bundle\n"
        "chgrp keks PRIVATE PRIVATE/source.bundle\n"
        "chmod u=rwX,g=rX,o= PRIVATE PRIVATE/source.bundle\n"
        f"{as_keks} 'cd /home/keks && exec git clone "
        """'"'"'--branch=<current branch of /home/codex/site>'"'"' """
        "-- PRIVATE/source.bundle /home/keks/checkout'\n"
        "rm -rf PRIVATE\n"
        f"{as_keks} 'cd /home/keks/checkout && exec "
        "git remote set-url origin /home/codex/site'\n"
        f"{READ_KEKS_UPDATER}{FINISH_KEKS}"
    )
    assert not Path(private[0]).exists()
    assert "uv sync" not in cmdlog


def test_create_redirect_only_writes_config_and_restarts(tmp_path, capsys) -> None:
    configtest_prefix = tmp_path / "staging"
    project_dir = tmp_path / "projects"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "create",
            "redirect",
            "docs",
            "--hostname",
            "docs.home.koehntopp.de",
            "--to-hostname",
            "server.home.koehntopp.de",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"project_type": "redirect_site"' in out
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "useradd " not in cmdlog
    assert "git clone " not in cmdlog
    assert "uv sync" not in cmdlog
    assert "systemctl restart httpd.service" in cmdlog
    staged_site = (
        configtest_prefix
        / apache_sites_dir.relative_to(apache_sites_dir.anchor)
        / "docs.home.koehntopp.de.conf"
    )
    assert "Use RedirectVHost docs.home.koehntopp.de server.home.koehntopp.de" in (
        staged_site.read_text(encoding="utf-8")
    )


def test_create_custom_imports_fragment_file(tmp_path, capsys) -> None:
    configtest_prefix = tmp_path / "staging"
    project_dir = tmp_path / "projects"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"
    config_file = tmp_path / "kris.conf"
    config_file.write_text(
        "<VirtualHost *:443>\n    ServerName kris.home.koehntopp.de\n</VirtualHost>\n",
        encoding="utf-8",
    )

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "create",
            "custom",
            "kris",
            "--hostname",
            "kris.home.koehntopp.de",
            "--config-file",
            str(config_file),
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"project_type": "custom"' in out
    staged_fragment = configtest_prefix / project_dir.relative_to(project_dir.anchor) / "kris.conf"
    staged_site = (
        configtest_prefix
        / apache_sites_dir.relative_to(apache_sites_dir.anchor)
        / "kris.home.koehntopp.de.conf"
    )
    assert staged_fragment.read_text(encoding="utf-8") == config_file.read_text(encoding="utf-8")
    assert "ServerName kris.home.koehntopp.de" in staged_site.read_text(encoding="utf-8")
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "useradd " not in cmdlog
    assert "git clone " not in cmdlog


def test_create_go_site_writes_systemd_unit_and_builds(tmp_path, capsys) -> None:
    configtest_prefix = tmp_path / "staging"
    project_dir = tmp_path / "projects"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "create",
            "go",
            "wiki",
            "--hostname",
            "wiki.snackbag.net",
            "--source-type",
            "local_git",
            "--source",
            "/home/kris/wiki",
            "--username",
            "wiki",
            "--upstream-port",
            "3001",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"project_type": "go_site"' in out
    assert '"systemd_unit_file"' in out
    staged_unit = configtest_prefix / "etc" / "systemd" / "system" / "deploy-wiki.service"
    assert '"service_name": "deploy-wiki"' in out
    assert "ExecStart=/home/wiki/checkout/wiki" in staged_unit.read_text(encoding="utf-8")
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "go build -o wiki" in cmdlog
    assert "systemctl daemon-reload" in cmdlog
    assert "systemctl enable --now deploy-wiki.service" in cmdlog


def test_adopt_wsgi_writes_metadata_without_provisioning(tmp_path, capsys) -> None:
    configtest_prefix = tmp_path / "staging"
    project_dir = tmp_path / "projects"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "adopt",
            "wsgi",
            "extras",
            "--hostname",
            "extras.snackbag.net",
            "--source-type",
            "git",
            "--source",
            "git@github.com:vijfhuizen-c0derz/SnackBag-Extras.git",
            "--username",
            "extras",
            "--project-dir-name",
            "extras",
            "--home",
            "/home/extras",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"phase": "adopt"' in out
    assert '"managed_user": false' in out
    assert '"project_dir": "extras"' in out
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "useradd " not in cmdlog
    assert "git clone " not in cmdlog
    assert "uv sync" not in cmdlog


def test_delete_unmanaged_source_backed_project_warns_instead_of_userdel(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "kris").write_text(
        (
            '{"type":"static_site","project":"kris","hostname":"kris.home.koehntopp.de",'
            '"source":"git@github.com:snackbag/kris.git","source_type":"git","username":"kris-web",'
            '"project_dir":"site","home":"/home/kris-web","managed_user":false,"managed_checkout":false}\n'
        ),
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "delete",
            "kris",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    [warning] = [text for text in json.loads(out)["warnings"] if "refusing" in text]
    assert "refusing to delete unmanaged user kris-web" in warning
    commands = [line[2:] for line in warning.splitlines() if line.startswith("  ")]
    documented = Path(__file__).parents[1] / "docs/05-adopting-legacy-sites.md"
    assert "\n".join(["```sh", *commands, "```"]) in documented.read_text(encoding="utf-8")
    assert commands[-1] == "userdel -r kris-web"
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "userdel -r kris-web" not in cmdlog



def test_configtest_writes_staged_files_and_command_log(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    apache_sites_dir = tmp_path / "apache-sites"
    apache_tls_config = tmp_path / "apache" / "ssldomain.conf"
    configtest_prefix = tmp_path / "staging"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "create",
            "proxy",
            "immich",
            "--hostname",
            "immich.home.koehntopp.de",
            "--upstream-port",
            "2283",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"mode": "configtest"' in out
    assert (configtest_prefix / "tmp" / "pytest-of-root").exists() is False
    assert (configtest_prefix / "cmdlog.sh").exists()
    assert "systemctl restart httpd.service" in (configtest_prefix / "cmdlog.sh").read_text(
        encoding="utf-8"
    )
    assert "systemctl --no-pager status httpd.service" in (
        configtest_prefix / "cmdlog.sh"
    ).read_text(encoding="utf-8")

    staged_project = configtest_prefix / project_dir.relative_to(project_dir.anchor) / "immich"
    staged_site = (
        configtest_prefix
        / apache_sites_dir.relative_to(apache_sites_dir.anchor)
        / "immich.home.koehntopp.de.conf"
    )
    staged_tls = configtest_prefix / apache_tls_config.relative_to(apache_tls_config.anchor)

    assert staged_project.exists()
    assert staged_site.exists()
    assert staged_tls.exists()
    assert "immich.home.koehntopp.de" in staged_tls.read_text(encoding="utf-8")


def test_restart_in_configtest_regenerates_tls_and_logs_commands(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "plik").write_text(
        '{"type":"proxy","project":"plik","hostname":"plik.home.koehntopp.de","port":8084}\n',
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "restart",
            "plik",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"phase": "restart"' in out
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    kill_command = "systemctl kill --kill-whom=all --signal=SIGKILL httpd.service"
    restart_command = "systemctl restart httpd.service"
    assert cmdlog.count(kill_command) == cmdlog.count(restart_command) == 1
    assert cmdlog.index("apachectl configtest") < cmdlog.index(kill_command)
    assert cmdlog.index(kill_command) < cmdlog.index(restart_command)
    # A comment explains the wait, because the log is a script.
    wait = cmdlog.index("# deploy itself: if the certificate does not have all names yet, wait")
    assert cmdlog.index(restart_command) < wait < cmdlog.index("systemctl reload httpd.service")
    staged_tls = configtest_prefix / apache_tls_config.relative_to(apache_tls_config.anchor)
    assert "plik.home.koehntopp.de" in staged_tls.read_text(encoding="utf-8")


def test_verbose_restart_reports_commands_and_summary(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "plik").write_text(
        '{"type":"proxy","project":"plik","hostname":"plik.home.koehntopp.de","port":8084}\n',
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--verbose",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "restart",
            "plik",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "verbose: start step write apache state" in out
    assert "verbose: start command systemctl restart httpd.service" in out
    assert "verbose: start command systemctl reload httpd.service" in out
    assert "verbose: if the certificate does not have all names yet, wait" in out
    assert "second restart" not in out
    assert "verbose: done command systemctl --no-pager status httpd.service rc=0 in " in out
    assert "verbose: summary for restart" in out


def test_start_in_configtest_regenerates_tls_and_logs_commands(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "plik").write_text(
        '{"type":"proxy","project":"plik","hostname":"plik.home.koehntopp.de","port":8084}\n',
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "start",
            "plik",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"phase": "start"' in out
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "systemctl start httpd.service" in cmdlog
    assert "systemctl --no-pager status httpd.service" in cmdlog
    assert "systemctl stop httpd.service" not in cmdlog
    staged_tls = configtest_prefix / apache_tls_config.relative_to(apache_tls_config.anchor)
    assert "plik.home.koehntopp.de" in staged_tls.read_text(encoding="utf-8")


def test_stop_in_configtest_logs_stop_command(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "plik").write_text(
        '{"type":"proxy","project":"plik","hostname":"plik.home.koehntopp.de","port":8084}\n',
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "stop",
            "plik",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"phase": "stop"' in out
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "systemctl stop httpd.service" in cmdlog
    assert "systemctl --no-pager status httpd.service" not in cmdlog


def test_logs_in_configtest_logs_tail_f(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "plik").write_text(
        '{"type":"proxy","project":"plik","hostname":"plik.home.koehntopp.de","port":8084}\n',
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "logs",
            "plik",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"phase": "logs"' in out
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert (
        "tail -F /var/log/httpd/error-plik.home.koehntopp.de.log "
        "/var/log/httpd/access-plik.home.koehntopp.de.log" in cmdlog
    )


def test_delete_in_configtest_logs_restart_and_stages_tls(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "grafana").write_text(
        '{"type":"proxy","project":"grafana","hostname":"grafana.home.koehntopp.de","port":3000}\n',
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "delete",
            "grafana",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"phase": "delete"' in out
    assert (configtest_prefix / "cmdlog.sh").exists()
    staged_tls = configtest_prefix / apache_tls_config.relative_to(apache_tls_config.anchor)
    assert staged_tls.exists()
    assert "grafana.home.koehntopp.de" not in staged_tls.read_text(encoding="utf-8")


def test_delete_custom_removes_fragment_file(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "kris").write_text(
        '{"type":"custom","project":"kris","hostname":"kris.home.koehntopp.de","config":true}\n',
        encoding="utf-8",
    )
    (project_dir / "kris.conf").write_text(
        "<VirtualHost *:443>\n    ServerName kris.home.koehntopp.de\n</VirtualHost>\n",
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "delete",
            "kris",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"fragment_file"' in out


UNIT_FROM_1_0_5 = """\
[Unit]
Description=wiki.snackbag.net Go service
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


def test_delete_go_site_removes_systemd_unit(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "wiki").write_text(
        (
            '{"type":"go_site","project":"wiki","hostname":"wiki.snackbag.net",'
            '"source_type":"git","source":"git@github.com:snackbag/wiki.git","username":"wiki",'
            '"projectdir":"checkout","home":"/home/wiki","port":3001}\n'
        ),
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"
    staged_unit = configtest_prefix / "etc" / "systemd" / "system" / "wiki.service"
    staged_unit.parent.mkdir(parents=True)
    staged_unit.write_text(UNIT_FROM_1_0_5, encoding="utf-8")
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "delete",
            "wiki",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert f'"systemd_unit_file": "{staged_unit}"' in out
    assert not staged_unit.exists()
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "systemctl disable --now wiki.service" in cmdlog
    assert "systemctl daemon-reload" in cmdlog


def test_delete_source_backed_in_configtest_logs_backup_and_userdel(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "keks").write_text(
        (
            '{"type":"static_site","project":"keks","hostname":"keks.home.koehntopp.de",'
            '"source_type":"local_git","source":"/home/kris/keks","username":"keks",'
            '"project_dir":"checkout","home":"/home/keks","managed_user":true,"managed_checkout":true}\n'
        ),
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "delete",
            "keks",
        ]
    )

    assert exit_code == 0
    archive = json.loads(capsys.readouterr().out)["deleted"]["backup_archive"]
    assert re.fullmatch(
        r"/var/backups/deploy/keks-\d{4}-\d\d-\d\dT\d{6}Z\.tar\.gz", archive
    )
    lines = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8").splitlines()
    commands = [line for line in lines if line.startswith(("tar", "gzip", "userdel", "rm"))]
    assert commands == [
        "tar -C / --sparse -czf - -- home/keks "
        f"{str(project_dir)[1:]}/keks > {archive}.partial",
        f"gzip --test {archive}.partial",
        "userdel -r keks",
    ]


def test_sr09_previews_name_the_archive_for_the_time_of_the_run(
    tmp_path, capsys, monkeypatch
) -> None:
    monkeypatch.setattr(
        "deploy.backups.utc_now", lambda: datetime(2026, 12, 17, 10, 15, 2, tzinfo=UTC)
    )
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "keks").write_text(
        '{"type":"static_site","project":"keks","hostname":"keks.example.net",'
        '"source_type":"git","source":"https://git.example.net/keks","username":"keks",'
        '"project_dir":"checkout","home":"/home/keks","managed_user":true}',
        encoding="utf-8",
    )
    before = sorted(tmp_path.rglob("*"))

    for _ in range(2):
        assert main(["--dry-run", "--project-dir", str(project_dir), "delete", "keks"]) == 0
        assert (
            "backup_archive: /var/backups/deploy/keks-2026-12-17T101502Z.tar.gz\n"
            in capsys.readouterr().out
        )

    assert sorted(tmp_path.rglob("*")) == before


def test_delete_force_in_configtest_reports_force(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "keks").write_text(
        (
            '{"type":"static_site","project":"keks","hostname":"keks.home.koehntopp.de",'
            '"source_type":"local_git","source":"/home/kris/keks","username":"keks",'
            '"project_dir":"checkout","home":"/home/keks","managed_user":true,"managed_checkout":true}\n'
        ),
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "delete",
            "--force",
            "keks",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"force": true' in out
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert cmdlog.count("systemctl kill --kill-whom=all --signal=SIGKILL httpd.service") == 1
    assert "systemctl reload" not in cmdlog and "wait for a new one" not in cmdlog
    assert "systemctl restart httpd.service" in cmdlog
    assert "systemctl --no-pager status httpd.service" in cmdlog
    assert "userdel -r keks" in cmdlog


def test_delete_force_missing_project_is_noop(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()

    exit_code = main(
        [
            "--json",
            "--dry-run",
            "--project-dir",
            str(project_dir),
            "delete",
            "--force",
            "keks",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"force": true' in out
    assert '"project": null' in out
    assert "project already absent: keks" in out


def test_restart_warns_for_manual_site_domains(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "plik").write_text(
        '{"type":"proxy","project":"plik","hostname":"plik.home.koehntopp.de","port":8084}\n',
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"
    apache_sites_dir = tmp_path / "sites"
    apache_sites_dir.mkdir()
    (apache_sites_dir / "openwebui.home.koehntopp.de.conf").write_text(
        "# manual site\n",
        encoding="utf-8",
    )
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "restart",
            "plik",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"warnings"' in out
    assert "manual site domain included in ssldomain.conf: openwebui.home.koehntopp.de" in out
    staged_tls = configtest_prefix / apache_tls_config.relative_to(apache_tls_config.anchor)
    assert "openwebui.home.koehntopp.de" in staged_tls.read_text(encoding="utf-8")


def test_update_in_configtest_logs_git_commands_for_wsgi(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "webauthn").write_text(
        (
            '{"type":"wsgi_site","project":"webauthn","hostname":"webauthn.home.koehntopp.de",'
            '"source_type":"git","source":"git@github.com:isotopp/webauthn-test.git","username":"webauthn",'
            '"projectdir":"webauthn","home":"/home/webauthn"}\n'
        ),
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "update",
            "webauthn",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"phase": "update"' in out
    assert '"supported": true' in out
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "safe.directory" not in cmdlog
    assert "sudo -u webauthn -- env GIT_TERMINAL_PROMPT=0 sh -lc " in cmdlog
    assert "sudo -u webauthn -- sh -lc " in cmdlog
    assert "cd /home/webauthn/webauthn && exec git reset --hard" in cmdlog
    assert "cd /home/webauthn/webauthn && exec git -c gc.autoDetach=false pull --rebase" in cmdlog
    assert "cd /home/webauthn/webauthn && exec " in cmdlog
    assert " sync'" in cmdlog


def test_update_local_git_pulls_a_bundle_as_the_site_user(tmp_path, git_config) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "keks").write_text(
        (
            '{"type":"static_site","project":"keks","hostname":"keks.home.koehntopp.de",'
            '"source_type":"local_git","source":"/home/kris/keks","username":"keks",'
            '"projectdir":"checkout","home":"/home/keks"}\n'
        ),
        encoding="utf-8",
    )
    git_config.write_text(
        "[safe]\n\tdirectory = /home/keks/checkout\n\tdirectory = /home/keks/checkout2\n",
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "update",
            "keks",
        ]
    )

    assert exit_code == 0
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    private = re.search(r"/var/tmp/deploy-keks-[0-9a-f]{16}", cmdlog)
    assert private is not None
    in_checkout = (
        "sudo -u keks -- env GIT_TERMINAL_PROMPT=0 sh -lc 'cd /home/keks/checkout && exec git"
    )
    unset = "git -C / config --global --fixed-value --unset-all safe.directory"
    assert cmdlog.replace(private[0], "PRIVATE").split("\n\n", 1)[1] == (
        f"{unset} /home/keks/checkout\n"
        "git -C /home/kris/keks rev-parse --is-shallow-repository --symbolic-full-name HEAD\n"
        "# deploy itself: give files in /home/keks/checkout that belong to root to keks, "
        "except private and hard-linked ones\n"
        "mkdir -m 0700 PRIVATE\n"
        "git -C /home/kris/keks bundle create - --branches --tags > PRIVATE/source.bundle\n"
        "chgrp keks PRIVATE PRIVATE/source.bundle\n"
        "chmod u=rwX,g=rX,o= PRIVATE PRIVATE/source.bundle\n"
        f"{in_checkout} reset --hard'\n"
        f"{in_checkout} remote set-url origin /home/kris/keks'\n"
        f"{in_checkout} -c gc.autoDetach=false "
        "-c url.PRIVATE/source.bundle.insteadOf=/home/kris/keks pull --rebase'\n"
        "rm -rf PRIVATE\n"
        f"{READ_KEKS_UPDATER}{FINISH_KEKS}"
    )
    assert not Path(private[0]).exists()
    # A preview leaves root's Git configuration alone.
    assert "/home/keks/checkout" in git_config.read_text(encoding="utf-8")


def test_update_preview_does_not_claim_to_know_the_updater(tmp_path, capsys) -> None:
    checkout = tmp_path / "home/checkout"
    checkout.mkdir(parents=True)
    # What is there now says nothing about the commit that a real run would pull.
    (checkout / "pyproject.toml").write_text("not valid", encoding="utf-8")
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    record = {
        "type": "wsgi_site",
        "project": "keks",
        "hostname": "keks.home.koehntopp.de",
        "source_type": "git",
        "source": "git@github.com:snackbag/keks.git",
        "username": "keks",
        "project_dir": "checkout",
        "home": str(checkout.parent),
    }
    (project_dir / "keks").write_text(json.dumps(record), encoding="utf-8")

    assert main(["--json", "--dry-run", "--project-dir", str(project_dir), "update", "keks"]) == 0

    commands = json.loads(capsys.readouterr().out)["commands"]
    assert [command[-1] for command in commands] == [
        "--hard",
        "--rebase",
        "sync",
        f"<updater named in {checkout}/pyproject.toml, if any>",
    ]


def test_update_skips_proxy_project(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "plik").write_text(
        '{"type":"proxy","project":"plik","hostname":"plik.home.koehntopp.de","port":8084}\n',
        encoding="utf-8",
    )

    exit_code = main(
        [
            "--json",
            "--dry-run",
            "--project-dir",
            str(project_dir),
            "update",
            "plik",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"supported": false' in out
    assert "source-backed update workflow" in out


def test_update_go_site_builds_and_restarts_service(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "wiki").write_text(
        (
            '{"type":"go_site","project":"wiki","hostname":"wiki.snackbag.net",'
            '"source_type":"local_git","source":"/home/kris/wiki","username":"wiki",'
            '"projectdir":"checkout","home":"/home/wiki","port":3001}\n'
        ),
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "update",
            "wiki",
        ]
    )

    assert exit_code == 0
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "git reset --hard" in cmdlog
    assert "insteadOf=/home/kris/wiki pull --rebase'" in cmdlog
    assert "cd /home/wiki/checkout && exec go build -o wiki" in cmdlog
    assert "\nsystemctl restart wiki.service\n" in cmdlog
    assert "cd /home/wiki/checkout\n" not in cmdlog
    assert "updater" not in cmdlog


def test_create_wsgi_local_git_uses_checkout_and_updater(tmp_path, capsys) -> None:
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "pyproject.toml").write_text(
        (
            '[project]\nname = "demo"\nversion = "0.1.0"\n'
            '[tool.deploy]\nupdater = ["uv", "run", "python", "-m", "demo.update"]\n'
        ),
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"
    project_dir = tmp_path / "projects"
    apache_sites_dir = tmp_path / "sites"
    apache_tls_config = tmp_path / "conf.d" / "ssldomain.conf"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "--apache-sites-dir",
            str(apache_sites_dir),
            "--apache-tls-config",
            str(apache_tls_config),
            "create",
            "wsgi",
            "demo",
            "--hostname",
            "demo.home.koehntopp.de",
            "--source-type",
            "local_git",
            "--source",
            str(source_dir),
            "--username",
            "demo",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"project_dir": "checkout"' in out
    assert '"source_type": "local_git"' in out
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert "useradd -m -c 'Website owner demo.home.koehntopp.de' demo" in cmdlog
    assert "safe.directory /home/demo" not in cmdlog
    assert f"git remote set-url origin {source_dir}'" in cmdlog
    assert "sudo -u demo -- sh -lc 'cd /home/demo/checkout && exec " in cmdlog
    assert " sync'" in cmdlog
    assert "sudo -u demo -- sh -lc 'cd /home/demo/checkout && exec ln -sfn .venv venv'" in cmdlog
    # The updater comes from the commit that is deployed, not from the operator's working tree.
    assert "demo.update" not in cmdlog
    read, sync, updater = (
        cmdlog.index(text) for text in ("exec cat -- ", " sync'", "<updater named in ")
    )
    assert read < sync < updater


def test_create_rejects_existing_user(tmp_path) -> None:
    try:
        main(
            [
                "create",
                "wsgi",
                "demo",
                "--hostname",
                "demo.home.koehntopp.de",
                "--source-type",
                "git",
                "--source",
                "git@github.com:isotopp/demo.git",
                "--username",
                "root",
            ]
        )
    except CreatePreflightError as exc:
        assert "user already exists" in str(exc)
    else:
        raise AssertionError("expected CreatePreflightError")


def test_logs_go_site_uses_apache_and_journalctl(tmp_path, capsys) -> None:
    project_dir = tmp_path / "projects"
    project_dir.mkdir()
    (project_dir / "wiki").write_text(
        (
            '{"type":"go_site","project":"wiki","hostname":"wiki.snackbag.net",'
            '"source_type":"git","source":"git@github.com:snackbag/wiki.git","username":"wiki",'
            '"projectdir":"checkout","home":"/home/wiki","port":3001}\n'
        ),
        encoding="utf-8",
    )
    configtest_prefix = tmp_path / "staging"

    exit_code = main(
        [
            "--json",
            "--configtest",
            str(configtest_prefix),
            "--project-dir",
            str(project_dir),
            "logs",
            "wiki",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"service_unit": "wiki.service"' in out
    cmdlog = (configtest_prefix / "cmdlog.sh").read_text(encoding="utf-8")
    assert (
        "tail -F /var/log/httpd/error-wiki.snackbag.net.log "
        "/var/log/httpd/access-wiki.snackbag.net.log" in cmdlog
    )
    assert "journalctl --no-pager -u wiki.service -f" in cmdlog
