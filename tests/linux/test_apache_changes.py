"""A site that Apache refuses must not take the others down, and people must hear about it.

Apache and its check are real here. systemd does not run in the container, so the fixture
`systemd` is a stand-in.
"""

from __future__ import annotations

import fcntl
import json
import os
import pwd
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

SITES = Path("/etc/httpd/conf.sites.d")
PROJECTS = Path("/etc/projects")
MACROS = Path("/etc/httpd/conf.d/macros.conf")
BROKEN = Path("/etc/httpd/conf.d/zz-broken.conf")
STATE = Path("/var/lib/deploy")
MOTD = Path("/etc/motd.d/deploy-action-needed")
RESTARTED = [
    "reset-failed httpd.service",
    "kill --kill-whom=all --signal=SIGKILL httpd.service",
    "restart httpd.service",
]
EMAIL = ("--admin-email", "operator@deploy-tests.arpa")
CREATE = (
    "create", "redirect", "moved", "--hostname", "moved.example.net",
    "--to-hostname", "good.example.net",
)  # fmt: skip

# Passes `httpd -t`, but names a host that the TLS configuration of deploy has already.
OVERLAP = "MDomain good.example.net other.example.net\n"
VHOST = """\
<VirtualHost *:80>
    ServerName bad.example.net
    {line}
</VirtualHost>
"""


def files_of_apache() -> dict[str, tuple]:
    """Everything that a failed command must leave as it was."""
    found = {}
    roots = [PROJECTS, Path("/etc/deploy"), Path("/etc/logrotate.d"), *Path("/etc").glob("httpd*")]
    for root in roots:
        for path in [root, *root.rglob("*")]:
            info = path.lstat()
            content: str | bytes | None = None
            if stat.S_ISLNK(info.st_mode):
                content = os.readlink(path)
            elif stat.S_ISREG(info.st_mode):
                content = path.read_bytes()
            found[str(path)] = (info.st_mode, info.st_uid, info.st_gid, content)
    return found


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def succeed(result: subprocess.CompletedProcess[str]) -> subprocess.CompletedProcess[str]:
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def program(directory: Path, name: str, script: str) -> Path:
    path = write(directory / name, f"#!/bin/sh\n{script}\n")
    path.chmod(0o755)
    return path


def changing(calls: list[str]) -> list[str]:
    """Leave out the question whether Apache runs."""
    return [call for call in calls if not call.startswith("is-active")]


def create_bad(deploy_cli, fragment: str, *flags: str) -> subprocess.CompletedProcess[str]:
    path = write(Path("/root/bad.conf"), fragment)
    return deploy_cli(
        *flags, "create", "custom", "bad", "--hostname", "bad.example.net",
        "--config-file", str(path),
    )  # fmt: skip


@dataclass(frozen=True)
class Mailbox:
    """Stand-ins for the programs that bring a notice to people."""

    directory: Path

    def mails(self) -> list[str]:
        return [path.read_text("utf-8") for path in sorted(self.directory.glob("mail.*"))]

    def recipients(self) -> set[str]:
        path = self.directory / "recipients"
        return set(path.read_text("utf-8").splitlines()) if path.exists() else set()

    def log(self) -> str:
        path = self.directory / "syslog"
        return path.read_text("utf-8") if path.exists() else ""


@pytest.fixture
def mailbox(systemctl, tmp_path: Path) -> Mailbox:
    box = tmp_path / "box"
    box.mkdir()
    program(systemctl.directory, "logger", f"cat >> {box}/syslog")
    program(
        systemctl.directory, "sendmail",
        f'echo "$*" >> {box}/recipients; cat > {box}/mail.$(ls {box} | wc -l)',
    )  # fmt: skip
    return Mailbox(box)


@pytest.fixture
def server(deploy_cli, apache, mailbox) -> Iterator[Callable[..., subprocess.CompletedProcess]]:
    """A bootstrapped server with the site good.example.net."""
    succeed(
        deploy_cli("create", "proxy", "good", "--hostname", "good.example.net",
                   "--upstream-port", "3000")
    )  # fmt: skip
    yield deploy_cli
    for name in ("bad", "bad.conf", "moved"):
        (Path("/root") / name).unlink(missing_ok=True)


# The check fails -------------------------------------------------------------------------


def add_status_addresses() -> None:
    """Write the line of httpd.conf that deploy changes for --ip and --additional-ip."""
    path = Path("/etc/httpd/conf/httpd.conf")
    line = 'Define server-status-addresses "127.0.0.1 ::1"\n'
    path.write_text(line + path.read_text("utf-8"), encoding="utf-8")


def prepare_for(command: str) -> list[str]:
    """Return the arguments of a command that would work on a sound server."""
    address = "https://git.example.net/site.git"
    if command == "import":
        record = {
            "type": "redirect_site", "project": "moved", "hostname": "moved.example.net",
            "to_hostname": "good.example.net",
        }  # fmt: skip
        write(Path("/root/moved"), json.dumps(record))
    if command == "bootstrap addresses":
        add_status_addresses()
    if command == "adopt":
        checkout = "/home/kris/checkout"
        subprocess.run(["useradd", "--create-home", "kris"], check=True)
        for git in (
            ["init", "--quiet", checkout],
            ["-C", checkout, "remote", "add", "origin", address],
        ):
            subprocess.run(["sudo", "-u", "kris", "git", *git], check=True, cwd="/")
    return {
        "create": [*CREATE],
        "adopt": [
            "adopt", "static", "site", "--hostname", "site.example.net", "--source-type", "git",
            "--source", address, "--username", "kris",
        ],
        "import": ["import", "moved"],
        "restart": ["restart", "good"],
        "start": ["start", "good"],
        "delete": ["delete", "good"],
        "bootstrap": ["bootstrap-apache", "--admin-email", "new@deploy-tests.arpa"],
        "bootstrap addresses": ["bootstrap-apache", "--additional-ip", "192.0.2.1"],
        "bootstrap all": ["bootstrap-apache", "--all"],
    }[command]  # fmt: skip


@pytest.mark.parametrize(
    "command",
    ["create", "adopt", "import", "restart", "start", "delete", "bootstrap",
     "bootstrap addresses", "bootstrap all"],
)  # fmt: skip
def test_sr11_a_failed_check_changes_nothing(server, systemctl, mailbox, command) -> None:
    arguments = prepare_for(command)
    write(BROKEN, "\nNoSuchDirective on\n")
    # What the commands would overwrite or remove, if they did not put it back.
    write(SITES / "good.example.net.conf", "# an older file\n").chmod(0o640)
    write(Path("/etc/httpd.bak/conf/httpd.conf"), "# an older backup\n")
    before, calls = files_of_apache(), len(systemctl.calls())

    result = server("--json", *arguments, cwd="/root")

    assert result.returncode == 1
    assert files_of_apache() == before
    assert changing(systemctl.calls()[calls:]) == []
    error = json.loads(result.stdout)["error"]
    assert error["type"] == "apache_config"
    assert error["apache"]["broken_before"] is True
    assert error["apache"]["apache_running"] is True
    assert f"line 2 of {BROKEN}" in error["apache"]["apache_error"]
    assert "ACTION NEEDED" in result.stderr and "was there before" in result.stderr
    assert "not undone" not in result.stderr
    assert len(mailbox.mails()) == 1

    # The operator corrects the problem and repeats the command.
    BROKEN.unlink()
    succeed(server(*arguments, cwd="/root"))
    shutil.rmtree("/etc/httpd.bak")


def test_sr11_a_failed_check_of_the_address_lookup(server, systemctl, monkeypatch) -> None:
    from deploy import apache_bootstrap, cli
    from deploy.errors import ApacheConfigError

    add_status_addresses()
    write(BROKEN, "NoSuchDirective on\n")
    monkeypatch.setattr(apache_bootstrap, "fetch_external_ip", lambda: "192.0.2.7")
    monkeypatch.setenv("PATH", f"{systemctl.directory}:{os.environ['PATH']}")
    before = files_of_apache()

    with pytest.raises(ApacheConfigError):
        cli.main(["bootstrap-apache", "--ip"])
    assert files_of_apache() == before

    BROKEN.unlink()
    assert cli.main(["bootstrap-apache", "--ip"]) == 0
    assert files_of_apache() != before


def test_sr11_a_broken_fragment_is_explained_and_can_be_corrected(server, systemctl) -> None:
    before, calls = files_of_apache(), len(systemctl.calls())

    result = create_bad(server, VHOST.format(line="Typo on"))

    assert result.returncode == 1
    assert files_of_apache() == before
    assert changing(systemctl.calls()[calls:]) == []
    assert "site bad" in result.stderr and "The other sites are online" in result.stderr
    assert "Invalid command 'Typo'" in result.stderr
    # The site file is gone, so its line numbers mean nothing to the operator.
    assert "line 3 of /root/bad.conf" in result.stderr
    assert "was there before" not in result.stderr
    # The notice is the last thing on the screen, with the next step.
    assert "deploy create custom bad' again" in result.stderr.rsplit("Next step: ", 1)[1]

    succeed(create_bad(server, VHOST.format(line="")))
    # Apache does not really run here, so deploy cannot see how far a certificate is.
    assert systemctl.calls()[-7:] == [*RESTARTED, *RESTARTED, "--no-pager status httpd.service"]


def test_sr11_a_broken_import_keeps_the_previous_site(server) -> None:
    succeed(create_bad(server, VHOST.format(line="")))
    record = json.loads((PROJECTS / "bad").read_text("utf-8"))
    write(Path("/root/bad"), json.dumps({**record, "hostname": "new.example.net"}))
    write(Path("/root/bad.conf"), VHOST.format(line="Typo on"))
    before = files_of_apache()

    result = server("import", "bad", "--accept-fragment", cwd="/root")

    assert result.returncode == 1 and "line 3 of /root/bad.conf" in result.stderr
    assert files_of_apache() == before


def test_sr11_a_fragment_that_was_broken_by_hand(server) -> None:
    succeed(create_bad(server, VHOST.format(line="")))
    write(PROJECTS / "bad.conf", VHOST.format(line="Typo on"))
    before = files_of_apache()

    for command in ("restart", "start"):
        result = server(command, "bad")
        assert result.returncode == 1 and "line 3 of /etc/projects/bad.conf" in result.stderr
        assert files_of_apache() == before


def test_sr11_links_and_owners_come_back(server) -> None:
    """Some operators link a file to their own tree, or own the records themselves."""
    subprocess.run(["useradd", "--create-home", "kris"], check=True)
    kris = pwd.getpwnam("kris")
    os.chown(PROJECTS / "good", kris.pw_uid, kris.pw_gid)
    site = SITES / "good.example.net.conf"
    target = write(Path("/home/kris/good.conf"), "# my file\n")
    site.unlink()
    site.symlink_to(target)
    write(BROKEN, "Typo on\n")
    before = files_of_apache()

    assert server("restart", "good").returncode == 1
    assert files_of_apache() == before

    BROKEN.unlink()
    succeed(server("restart", "good"))
    assert (PROJECTS / "good").stat().st_uid == kris.pw_uid
    assert target.read_text("utf-8") == "# my file\n"


def test_sr11_a_failed_create_says_what_is_left(server, source_repository) -> None:
    source = source_repository({"index.html": "hello\n"})
    create = (
        "create", "static", "blog", "--hostname", "blog.example.net", "--source-type",
        "local_git", "--source", str(source.path), "--username", "blog",
    )  # fmt: skip
    macros = MACROS.read_text("utf-8")
    MACROS.write_text(macros.replace("<Macro StaticVHost", "<Macro Other"), encoding="utf-8")
    before = files_of_apache()

    result = server(*create)

    assert result.returncode == 1
    assert files_of_apache() == before
    assert pwd.getpwnam("blog").pw_dir == "/home/blog"
    assert "left the account blog with its files in /home/blog" in result.stderr
    command = re.search(r"try again, run: (.*)", result.stderr)
    assert command is not None and command[1] == "userdel -r blog"
    subprocess.run(["sh", "-c", command[1]], check=True)
    MACROS.write_text(macros, encoding="utf-8")
    succeed(server(*create))


def test_every_failed_create_says_what_is_left(server) -> None:
    result = server(
        "create", "static", "shop", "--hostname", "shop.example.net", "--source-type", "git",
        "--source", "https://git.example.net/no.git", "--username", "shop", "--home", "/srv/shop",
    )  # fmt: skip

    assert result.returncode == 1 and "ACTION NEEDED" not in result.stderr
    command = re.search(r"try again, run: (.*)", result.stderr)
    assert command is not None and command[1] == "userdel -r shop && rm -rf /srv/shop"
    subprocess.run(["sh", "-c", command[1]], check=True)
    assert not Path("/srv/shop").exists()


def test_a_failed_create_never_advises_to_remove_the_account_of_another_one(
    server, systemctl, source_repository
) -> None:
    source = source_repository({"index.html": "hello\n"})
    create = (
        "create", "static", "blog", "--hostname", "blog.example.net", "--source-type",
        "local_git", "--source", str(source.path), "--username", "blog",
    )  # fmt: skip
    # Both have passed their first checks when the lock lets them go on.
    with (STATE / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        processes = [deploy_in_background(systemctl, *create) for _ in range(2)]
        time.sleep(3)
    errors = [process.communicate(timeout=60)[1] for process in processes]

    assert sorted(process.returncode for process in processes) == [0, 1]
    assert (PROJECTS / "blog").exists() and pwd.getpwnam("blog").pw_dir == "/home/blog"
    assert "userdel" not in "".join(errors)


def test_a_create_on_a_broken_server_makes_no_account(server, source_repository) -> None:
    source = source_repository({"index.html": "hello\n"})
    write(BROKEN, "Typo on\n")

    result = server(
        "create", "static", "blog", "--hostname", "blog.example.net", "--source-type",
        "local_git", "--source", str(source.path), "--username", "blog",
    )  # fmt: skip

    assert result.returncode == 1 and "was there before" in result.stderr
    with pytest.raises(KeyError):
        pwd.getpwnam("blog")


def test_delete_is_the_way_out_if_the_site_itself_is_broken(server) -> None:
    succeed(create_bad(server, VHOST.format(line="")))
    write(SITES / "bad.example.net.conf", "Typo on\n")
    assert server("restart", "good").returncode == 1
    assert MOTD.exists()

    succeed(server("delete", "bad"))

    assert not (PROJECTS / "bad").exists()
    assert not MOTD.exists()


def test_forced_delete_works_although_another_file_is_broken(server, systemctl) -> None:
    write(BROKEN, "Typo on\n")
    refused = server("delete", "good")
    assert refused.returncode == 1 and "deploy delete --force good" in refused.stderr
    assert (PROJECTS / "good").exists() and (SITES / "good.example.net.conf").exists()
    calls = len(systemctl.calls())

    forced = succeed(server("--json", "delete", "--force", "good"))

    warnings = json.loads(forced.stdout)["warnings"]
    assert any("Apache was not restarted" in text and "Typo" in text for text in warnings)
    assert not (PROJECTS / "good").exists() and not (SITES / "good.example.net.conf").exists()
    assert changing(systemctl.calls()[calls:]) == []
    assert "ACTION NEEDED" in forced.stderr
    assert "ACTION NEEDED" in server("show", "projects").stderr


def test_forced_delete_does_not_break_a_sound_configuration(server) -> None:
    """Another project has the same host name, so delete writes its file, which is broken."""
    record = {"type": "custom", "project": "twin", "hostname": "good.example.net", "config": True}
    write(PROJECTS / "twin", json.dumps(record))
    write(PROJECTS / "twin.conf", "Typo on\n")
    before = files_of_apache()

    result = server("delete", "--force", "good")

    assert result.returncode == 1 and "was there before" not in result.stderr
    assert files_of_apache() == before


def test_stop_warns_about_a_broken_configuration_but_stops(server, systemctl) -> None:
    write(BROKEN, "Typo on\n")

    result = succeed(server("stop", "good"))

    assert "will not start again" in result.stderr and str(BROKEN) in result.stderr
    assert systemctl.calls()[-1] == "stop httpd.service"


def test_a_server_whose_apache_never_ran_gets_its_first_certificate(deploy_cli, systemctl) -> None:
    certificate = Path("/etc/pki/tls/certs/localhost.crt")
    key = Path("/etc/pki/tls/private/localhost.key")
    certificate.unlink()
    key.unlink()
    with (systemctl.directory / "systemctl").open("a", encoding="utf-8") as script:
        script.write('[ "$*" != "start httpd-init.service" ] || /usr/libexec/httpd-ssl-gencerts\n')

    succeed(deploy_cli("bootstrap-apache", *EMAIL))

    assert certificate.exists() and key.exists()


# Apache accepts the configuration, but does not start ------------------------------------


@pytest.fixture
def running_server(systemd, server) -> Callable[..., subprocess.CompletedProcess[str]]:
    assert site_is_up()
    return server


def site_is_up(name: str = "good.example.net") -> bool:
    result = subprocess.run(
        ["curl", "--silent", "--max-time", "5", "--output", "/dev/null", "--write-out",
         "%{http_code}", "--header", f"Host: {name}", "http://127.0.0.1/"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    return result.stdout == "301"


def test_sr11_apache_comes_back_if_it_does_not_start(running_server, systemctl, mailbox) -> None:
    before, calls = files_of_apache(), len(systemctl.calls())

    result = create_bad(running_server, OVERLAP, "--json")

    assert result.returncode == 1
    assert files_of_apache() == before
    assert site_is_up()
    error = json.loads(result.stdout)["error"]
    assert error["type"] == "apache_start"
    assert error["apache"]["apache_running"] is True
    assert "overlap in domain 'good.example.net'" in error["apache"]["apache_error"]
    assert "The other sites are online" in result.stderr
    # One failed restart and one with the old files, whose names the certificate has already.
    recovery = [
        call for call in systemctl.calls()[calls:] if call.startswith(("kill", "restart", "re"))
    ]
    assert recovery == [*RESTARTED, *RESTARTED]

    # Every command repeats the notice, and nothing else is on standard output.
    again = running_server("--json", "show", "good")
    assert "ACTION NEEDED for site bad" in again.stderr and "overlap" in again.stderr
    assert json.loads(again.stdout)["project"]["name"] == "good"
    assert "ACTION NEEDED" in running_server("show", "nosuch").stderr
    assert "ACTION NEEDED" in running_server("--dry-run", "restart", "good").stderr
    assert MOTD.exists()

    succeed(running_server("restart", "good"))
    assert "ACTION NEEDED" not in running_server("show", "good").stderr
    assert not MOTD.exists() and not (STATE / "incident.json").exists()
    assert len(mailbox.mails()) == 1


def test_sr11_if_nothing_starts_the_notice_says_so_first(running_server, systemd, mailbox) -> None:
    write(BROKEN, OVERLAP)
    assert site_is_up()
    before = files_of_apache()

    result = running_server("restart", "good")

    assert result.returncode == 1 and not site_is_up()
    assert files_of_apache() == before
    assert "\nerror: all sites on this server are down" in f"\n{result.stderr}"
    assert "\nACTION NEEDED: ALL SITES ON THIS SERVER ARE DOWN.\n" in result.stderr
    assert "overlap in domain" in result.stderr
    assert MOTD.read_text("utf-8").startswith("ACTION NEEDED: ALL SITES ON THIS SERVER ARE DOWN.")
    (mail,) = mailbox.mails()
    assert "Subject: ACTION NEEDED on" in mail and "all sites are down" in mail

    # Apache is not running now, so there is nothing to kill.
    BROKEN.unlink()
    assert systemd("kill", "httpd.service").returncode != 0
    succeed(running_server("restart", "good"))
    assert site_is_up() and not MOTD.exists()


def test_sr11_delete_of_the_site_that_stops_apache(running_server, systemd) -> None:
    succeed(create_bad(running_server, VHOST.format(line="")))
    write(SITES / "bad.example.net.conf", OVERLAP)
    assert systemd("restart", "httpd.service").returncode != 0
    assert not site_is_up()

    succeed(running_server("delete", "bad"))

    assert site_is_up()


def test_forced_delete_if_apache_is_down_for_another_reason(running_server) -> None:
    write(BROKEN, "MDomain x.example.net y.example.net\nMDomain y.example.net z.example.net\n")

    result = succeed(running_server("delete", "--force", "good"))

    assert not (PROJECTS / "good").exists() and not (SITES / "good.example.net.conf").exists()
    assert "ALL SITES ON THIS SERVER ARE DOWN" in result.stderr


def test_the_start_limit_of_systemd_does_not_stop_the_recovery(running_server, systemd) -> None:
    while systemd("restart", "httpd.service").returncode == 0:
        pass
    assert "too quickly" in systemd("restart", "httpd.service").stderr
    assert not site_is_up()

    result = create_bad(running_server, OVERLAP)
    assert result.returncode == 1 and "The other sites are online" in result.stderr
    assert site_is_up()


def test_start_clears_the_notice_only_if_it_started_apache(running_server, systemd) -> None:
    assert create_bad(running_server, OVERLAP).returncode == 1
    succeed(running_server("start", "good"))
    assert MOTD.exists()

    systemd("stop", "httpd.service")
    succeed(running_server("start", "good"))
    assert site_is_up() and not MOTD.exists()


# The notice --------------------------------------------------------------------------------


def test_the_notice_reaches_people_without_the_error_of_apache(server, mailbox) -> None:
    secret = "Typo\x1b[2Jsecret\x07 on"
    result = create_bad(server, VHOST.format(line=secret))
    assert create_bad(server, VHOST.format(line=secret)).returncode == 1

    assert mailbox.recipients() == {"-i root"}
    (mail,) = mailbox.mails()
    assert re.search(r"(?m)^To: root$", mail) and "Auto-Submitted: auto-generated" in mail
    for text in (result.stderr, mail, mailbox.log()):
        assert "secret" in text and "bad" in text
        assert "\x1b" not in text and "\x07" not in text
    motd = MOTD.read_text("utf-8")
    assert "site bad" in motd and "Next step: " in motd
    assert "secret" not in motd and "Invalid" not in motd
    assert stat.S_IMODE(MOTD.stat().st_mode) == 0o644
    assert stat.S_IMODE((STATE / "incident.json").stat().st_mode) == 0o600

    # Another user sees what everybody may know.
    nobody = pwd.getpwnam("nobody")
    shown = subprocess.run(
        [sys.executable, "-m", "deploy.cli", "show", "good"],
        user=nobody.pw_uid, group=nobody.pw_gid, extra_groups=[], cwd="/",
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert shown.returncode == 0, shown.stderr
    assert "ACTION NEEDED for site bad" in shown.stderr and "secret" not in shown.stderr


def test_the_mail_never_goes_to_the_configured_address(server, mailbox) -> None:
    create_bad(server, VHOST.format(line="Typo on"))
    write(BROKEN, "Typo on\n")
    server("restart", "good")
    assert len(mailbox.mails()) == 2  # Another site, so another problem.
    assert mailbox.recipients() == {"-i root"}
    assert "@" not in "".join(re.findall(r"(?m)^(?:To|Cc|Bcc):.*$", "".join(mailbox.mails())))


def test_a_notice_that_fails_does_not_stop_the_rollback(server, systemctl, tmp_path) -> None:
    for name in ("logger", "sendmail"):
        program(systemctl.directory, name, "echo broken; exit 1")
    shutil.rmtree(MOTD.parent)
    MOTD.parent.write_text("not a directory", encoding="utf-8")
    shutil.rmtree(STATE)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    STATE.symlink_to(elsewhere)
    before = files_of_apache()

    result = create_bad(server, VHOST.format(line="Typo on"))

    assert list(elsewhere.iterdir()) == []
    assert result.returncode == 1 and files_of_apache() == before
    assert "ACTION NEEDED for site bad" in result.stderr
    for what in ("the system log", "a mail to root", str(MOTD), str(STATE)):
        assert re.search(f"warning: .*{what}", result.stderr), what


def test_previews_tell_nobody(server, mailbox, tmp_path) -> None:
    write(BROKEN, "Typo on\n")
    before = files_of_apache()
    stage = tmp_path / "stage"

    for flags in (("--dry-run",), ("--configtest", str(stage))):
        for command in (["restart", "good"], ["delete", "good"], ["bootstrap-apache", "--all"]):
            assert "ACTION NEEDED" not in succeed(server(*flags, *command)).stderr

    assert files_of_apache() == before
    assert mailbox.mails() == [] and mailbox.log() == "" and not MOTD.exists()
    commands = (stage / "cmdlog.sh").read_text("utf-8").splitlines()
    assert commands.index("apachectl configtest") < commands.index(
        "systemctl restart httpd.service"
    )


# Several notices ---------------------------------------------------------------------------


def custom_site(deploy_cli, name: str) -> Path:
    """Create a custom site, and return its stored fragment."""
    fragment = write(Path("/root/bad.conf"), VHOST.format(line="").replace("bad.", f"{name}."))
    succeed(
        deploy_cli("create", "custom", name, "--hostname", f"{name}.example.net",
                   "--config-file", str(fragment))
    )  # fmt: skip
    return PROJECTS / f"{name}.conf"


def break_site(deploy_cli, fragment: Path) -> str:
    """Make a mistake in a stored fragment, let deploy find it, and return the good text."""
    good = fragment.read_text("utf-8")
    fragment.write_text(good.replace("    \n", "    Typo on\n"), encoding="utf-8")
    assert deploy_cli("restart", fragment.stem).returncode == 1
    return good


def noticed(deploy_cli) -> list[str]:
    """Return the first line of each notice that a command repeats, also as the motd shows it."""
    headlines = [
        line for line in succeed(deploy_cli("show", "good")).stderr.splitlines()
        if line.startswith("ACTION NEEDED")
    ]  # fmt: skip
    motd = MOTD.read_text("utf-8").splitlines() if MOTD.exists() else []
    assert [line for line in motd if line.startswith("ACTION NEEDED")] == headlines
    return headlines


def test_a_notice_stays_until_its_own_problem_is_solved(server, mailbox) -> None:
    one, two = custom_site(server, "one"), custom_site(server, "two")
    good_one = break_site(server, one)
    good_two = break_site(server, two)
    both = [
        f"ACTION NEEDED for site {name}. The other sites are online." for name in ("one", "two")
    ]
    assert noticed(server) == both
    assert len(mailbox.mails()) == 2

    # A command that fails shows its own notice once, and still repeats the other.
    result = server("restart", "two")
    assert result.returncode == 1 and result.stderr.count("ACTION NEEDED") == 2
    assert len(mailbox.mails()) == 2

    # This says nothing about the mistakes in the other fragments.
    succeed(server("restart", "good"))
    assert noticed(server) == both

    write(two, good_two)
    succeed(server("restart", "two"))
    assert noticed(server) == both[:1]
    assert "until a deploy command for site one has restarted" in server("show", "good").stderr

    write(one, good_one)
    succeed(server("restart", "one"))
    assert noticed(server) == [] and not MOTD.exists()


def test_deleting_the_site_solves_its_problem(server) -> None:
    break_site(server, custom_site(server, "one"))
    succeed(server("delete", "one"))
    assert noticed(server) == []


def test_a_notice_about_all_sites_goes_when_apache_starts(running_server) -> None:
    one = custom_site(running_server, "one")
    write(BROKEN, OVERLAP)
    assert running_server("restart", "good").returncode == 1
    BROKEN.unlink()
    good_one = break_site(running_server, one)
    assert len(noticed(running_server)) == 2
    assert all("ALL SITES ON THIS SERVER ARE DOWN" in line for line in noticed(running_server))
    assert "systemctl start httpd.service" in MOTD.read_text("utf-8")

    succeed(running_server("restart", "good"))

    assert noticed(running_server) == [
        "ACTION NEEDED for site one. The other sites are online."
    ]
    assert "systemctl start" not in MOTD.read_text("utf-8")
    write(one, good_one)
    succeed(running_server("restart", "one"))
    assert noticed(running_server) == []


def test_a_rollback_that_starts_apache_also_shows_that_it_runs(running_server) -> None:
    write(BROKEN, OVERLAP)
    assert running_server("restart", "good").returncode == 1
    BROKEN.unlink()
    assert create_bad(running_server, OVERLAP).returncode == 1
    assert noticed(running_server) == ["ACTION NEEDED for site bad. The other sites are online."]


def test_a_problem_of_bootstrap_stays_until_bootstrap_works(server) -> None:
    """Somebody has added a macro to a file that bootstrap-apache replaces."""
    old = MACROS.read_text("utf-8")
    write(MACROS, old + "<Macro Mine>\n</Macro>\n")
    by_hand = write(SITES / "by-hand.conf", "Use Mine\n")
    assert server("bootstrap-apache").returncode == 1
    shared = ["ACTION NEEDED for the shared Apache configuration. The sites are online."]

    succeed(server("restart", "good"))
    assert noticed(server) == shared
    assert "until 'deploy bootstrap-apache' has succeeded" in server("show", "good").stderr

    by_hand.unlink()
    succeed(server("bootstrap-apache"))
    assert noticed(server) == []


# Interruptions -----------------------------------------------------------------------------


def deploy_in_background(systemctl, *arguments: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "deploy.cli", *arguments],
        env={**os.environ, "PATH": f"{systemctl.directory}:{os.environ['PATH']}"},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd="/", start_new_session=True,
    )  # fmt: skip


def wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


@pytest.fixture
def hanging_check(systemctl) -> Iterator[Path]:
    """A check that does not end. The file appears as soon as deploy has written and waits."""
    started = systemctl.directory / "check-started"
    path = program(systemctl.directory, "apachectl", f"touch {started}; exec sleep 60")
    yield started
    path.unlink(missing_ok=True)


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_a_signal_before_the_restart_puts_the_files_back(
    server, systemctl, hanging_check, number
) -> None:
    before = files_of_apache()
    process = deploy_in_background(systemctl, *CREATE)
    wait_until(hanging_check.exists)
    assert (SITES / "moved.example.net.conf").exists()

    process.send_signal(number)
    _, errors = process.communicate(timeout=20)

    assert process.returncode == 128 + number
    assert files_of_apache() == before
    assert "back as they were" in errors and "not undone" not in errors
    (systemctl.directory / "apachectl").unlink()
    succeed(server(*CREATE))


def prepare_interruption(command: str, source_repository) -> list[str]:
    """Return the arguments of a command that succeeds."""
    if command == "create":
        source = source_repository({"index.html": "hello\n"})
        return [
            "create", "static", "blog", "--hostname", "blog.example.net", "--source-type",
            "local_git", "--source", str(source.path), "--username", "blog",
        ]  # fmt: skip
    return prepare_for(command)


@pytest.mark.parametrize(
    ("command", "number"),
    [("create", signal.SIGINT), ("create", signal.SIGTERM), ("adopt", signal.SIGHUP),
     ("import", signal.SIGINT), ("restart", signal.SIGINT), ("start", signal.SIGINT)],
)  # fmt: skip
def test_a_signal_during_the_restart_keeps_the_complete_site(
    server, systemctl, source_repository, command, number
) -> None:
    arguments = prepare_interruption(command, source_repository)
    verb = "start httpd.service" if command == "start" else "restart httpd.service"
    script = systemctl.directory / "systemctl"
    # Apache is being started at this moment. The operator presses Ctrl-C, for example.
    script.write_text(
        f"{script.read_text('utf-8')}"
        f'[ "$*" != "{verb}" ] || [ -e {script}.sent ] || '
        f"{{ touch {script}.sent; kill -{number} $PPID; sleep 0.2; }}\n",
        encoding="utf-8",
    )

    result = server("--json", *arguments, cwd="/root")

    assert result.returncode == 128 + number
    site = {"create": "blog", "adopt": "site", "import": "moved"}.get(command, "good")
    assert (PROJECTS / site).exists()
    notes = " ".join(json.loads(result.stdout)["error"]["notes"])
    assert f"site {site} is set up and stays" in notes and "Next step: " in notes
    for wrong in ("not undone", "left", "userdel", "back as they were", "ACTION NEEDED"):
        assert wrong not in notes + result.stderr, wrong
    if command == "create":
        assert pwd.getpwnam("blog").pw_dir == "/home/blog"
    # Apache was restarted completely before the command ended.
    assert systemctl.calls()[-1] == "--no-pager status httpd.service"


def test_a_killed_command_is_reported_by_the_next_one(
    server, systemctl, mailbox, hanging_check
) -> None:
    process = deploy_in_background(systemctl, *CREATE)
    wait_until(hanging_check.exists)
    assert "ACTION NEEDED" not in server("show", "good").stderr  # It is still at work.

    process.kill()
    process.communicate(timeout=20)
    (systemctl.directory / "apachectl").unlink()

    shown = server("show", "good").stderr
    assert "ACTION NEEDED for site moved" in shown and "was killed" in shown
    # Bootstrap does not restart Apache, so the problem may still be there.
    assert "was killed" in succeed(server("bootstrap-apache")).stderr
    assert "was killed" in mailbox.mails()[0]
    succeed(server("restart", "moved"))
    assert "ACTION NEEDED" not in server("show", "good").stderr


def test_two_changes_wait_for_each_other(server, systemctl) -> None:
    with (STATE / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        process = deploy_in_background(systemctl, *CREATE)
        time.sleep(3)
        assert process.poll() is None and not (PROJECTS / "moved").exists()
    _, errors = process.communicate(timeout=30)
    assert process.returncode == 0 and "another deploy command" in errors
