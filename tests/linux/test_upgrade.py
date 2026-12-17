"""Follow docs/06-upgrading-from-1.0.5.md on a server that the real deploy 1.0.5 set up.

Every command that `Guide.follow` runs must be in that document, word for word.
"""

from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

DOCUMENT = Path(__file__).parents[2] / "docs/06-upgrading-from-1.0.5.md"
CHECKOUT = Path("/home/blog/checkout")
SOURCE = Path("/home/kris/Source/blog")
RECORD = Path("/etc/projects/shortlink")
# The reader replaces this address, which `deploy` refuses.
PLACEHOLDER = "you@example.net"
ADMIN_EMAIL = "operator@deploy-tests.arpa"
OLD_ADDRESS = "somebody.else@old-server.arpa"


@dataclass(frozen=True)
class Guide:
    commands: tuple[str, ...]
    environment: dict[str, str]

    def follow(self, command: str) -> subprocess.CompletedProcess[str]:
        """Run a documented command as an operator would, in root's home."""
        assert command in self.commands, f"not in {DOCUMENT.name}: {command}"
        return subprocess.run(
            ["bash", "-c", command.replace(PLACEHOLDER, ADMIN_EMAIL)],
            cwd="/root",
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

    def succeed(self, command: str) -> str:
        result = self.follow(command)
        assert result.returncode == 0, f"{command}: {result.stdout}{result.stderr}"
        return result.stdout


@pytest.fixture
def guide(clean_system, systemctl, tmp_path) -> Iterator[Guide]:
    # Blocks in lists are indented.
    blocks = re.findall(
        r"^ *```sh\n(.*?)^ *```", DOCUMENT.read_text("utf-8"), re.DOTALL | re.MULTILINE
    )
    # The container has no DNS, and Apache uses a self-signed certificate.
    (tmp_path / ".curlrc").write_text('insecure\nconnect-to = "::127.0.0.1:"\n', encoding="utf-8")
    path = f"{systemctl.directory}:{os.environ['PATH']}"
    yield Guide(
        commands=tuple(
            line.strip() for block in blocks for line in block.replace("\\\n", "").splitlines()
        ),
        environment={**os.environ, "PATH": path, "CURL_HOME": str(tmp_path)},
    )
    shutil.rmtree("/root/upgrade", ignore_errors=True)
    shutil.rmtree("/root/limits", ignore_errors=True)


def kris(*command: str) -> str:
    identity = "GIT_AUTHOR_NAME=Kris GIT_AUTHOR_EMAIL=kris@example.invalid "
    identity += "GIT_COMMITTER_NAME=Kris GIT_COMMITTER_EMAIL=kris@example.invalid"
    return subprocess.run(
        ["sudo", "-u", "kris", "env", *identity.split(), *command],
        cwd="/",
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def kris_commits(files: dict[str, str]) -> None:
    for name, content in files.items():
        kris("sh", "-c", 'mkdir -p "$(dirname "$1")"; printf %s "$2" > "$1"', "sh",
             str(SOURCE / name), content)  # fmt: skip
    kris("git", "-C", str(SOURCE), "add", "--all")
    kris("git", "-C", str(SOURCE), "commit", "--quiet", "--message", "Update the site")


def owned_by_others(root: Path, owner: str) -> list[Path]:
    """Return what does not belong to `owner`, without files shared by hard links."""
    uid = pwd.getpwnam(owner).pw_uid
    paths = [root, *root.rglob("*")]
    return [
        path
        for path in paths
        if path.lstat().st_uid != uid and (path.is_dir() or path.lstat().st_nlink == 1)
    ]


@pytest.fixture
def old_server(old_deploy_cli, apache) -> None:
    """A site from a local Git tree that 1.0.5 created, updated and published."""

    def old_deploy(*args: str) -> None:
        result = old_deploy_cli(*args)
        assert result.returncode == 0, result.stderr

    # Replaces the macros that the `apache` fixture wrote with the new version.
    old_deploy("bootstrap-apache")
    shutil.rmtree("/etc/deploy")
    # `bootstrap-apache --all` wrote such a line, but needs a network in 1.0.5.
    httpd_conf = Path("/etc/httpd/conf/httpd.conf")
    httpd_conf.write_text(
        re.sub("(?m)^ServerAdmin .*", f"ServerAdmin {OLD_ADDRESS}", httpd_conf.read_text("utf-8")),
        encoding="utf-8",
    )
    subprocess.run(["useradd", "--create-home", "kris"], check=True)
    kris("git", "init", "--quiet", "--initial-branch=main", str(SOURCE))
    kris_commits({"index.html": "one\n", "old.html": "one\n", ".env": "PASSWORD=secret\n"})
    old_deploy(
        "create", "static", "blog",
        "--hostname", "www.example.net",
        "--source-type", "local_git",
        "--source", str(SOURCE),
        "--username", "blog",
    )  # fmt: skip
    kris("ln", "-s", "old.html", str(SOURCE / "link.html"))
    kris_commits({"index.html": "two\n", "pages/about.html": "two\n"})
    old_deploy("update", "blog")
    old_deploy(
        "create", "redirect", "shortlink",
        "--hostname", "example.net",
        "--to-hostname", "www.example.net:443",
    )  # fmt: skip
    apache.restart()

    # This is what the upgrade has to repair.
    assert apache.get("www.example.net", "/.git/config").status == 200
    assert apache.get("www.example.net", "/.env").body == "PASSWORD=secret\n"
    assert CHECKOUT.joinpath("pages").owner() == "root"
    assert owned_by_others(CHECKOUT, "blog")


def test_the_documented_upgrade_repairs_a_server_made_by_1_0_5(old_server, guide, apache) -> None:
    # Step 1 installs the package, which needs a network. The image holds the new version.
    assert guide.succeed("deploy version") == "2.0.0\n"

    # Step 2: hide private files.
    without_address = subprocess.run(
        ["bash", "-c", "deploy bootstrap-apache"],
        env=guide.environment, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert without_address.returncode == 1
    assert "--admin-email" in without_address.stderr
    guide.succeed(
        "deploy --configtest /root/upgrade bootstrap-apache --admin-email you@example.net"
    )
    difference = guide.follow(
        "diff -u /etc/httpd/conf.d/macros.conf /root/upgrade/etc/httpd/conf.d/macros.conf"
    )
    assert "+<Macro ServeFiles $docroot>" in difference.stdout
    assert apache.get("www.example.net", "/.env").status == 200
    applied = guide.follow("deploy bootstrap-apache --admin-email you@example.net")
    assert applied.returncode == 0, applied.stderr
    assert "ServerAdmin" in applied.stderr and "httpd.conf" in applied.stderr
    assert "Syntax OK" in guide.follow("apachectl configtest").stderr
    guide.succeed("systemctl restart httpd")
    apache.restart()
    for path in (".git/config", ".env"):
        answer = guide.succeed(f"curl -sI https://www.example.net/{path}")
        assert answer.split()[1] == "403"
    assert guide.succeed("curl -sI https://www.example.net/").split()[1] == "200"

    # The old address is gone once the operator has edited httpd.conf.
    assert OLD_ADDRESS in guide.succeed("grep -n '^ServerAdmin' /etc/httpd/conf/httpd.conf")
    guide.succeed(
        "sed -i 's/^ServerAdmin .*/ServerAdmin you@example.net/' /etc/httpd/conf/httpd.conf"
    )
    assert "Syntax OK" in guide.follow("apachectl configtest").stderr
    for path in ("conf/httpd.conf", "conf.d/macros.conf"):
        content = (Path("/etc/httpd") / path).read_text(encoding="utf-8")
        assert set(re.findall(r"ServerAdmin (\S+)", content)) == {ADMIN_EMAIL}
    again = guide.follow(
        "deploy bootstrap-apache && apachectl configtest && systemctl restart httpd"
    )
    assert again.returncode == 0 and "warning" not in again.stderr

    # Step 3: the log shows the requests that `old_server` made.
    requests = guide.succeed(
        "zgrep -hE '/[.](git|env)[^\"]*\" 200 ' $(find /var/log/httpd -name 'access*')"
    )
    assert "/.git/config" in requests and "/.env" in requests
    assert "403" not in requests

    # Step 4: find and correct a record that is refused now.
    listed = guide.follow("deploy show projects")
    assert re.search(r"^shortlink +<invalid>$", listed.stdout, re.MULTILINE)
    assert "to_hostname" in listed.stderr and "blog" not in listed.stderr
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    RECORD.write_text(json.dumps({**record, "to_hostname": "www.example.net"}), encoding="utf-8")
    assert guide.follow("deploy show projects").stderr == ""
    assert str(SOURCE) in guide.succeed("grep '\"source\":' /etc/projects/*")
    origin = guide.succeed("sudo -H -u blog git -C /home/blog/checkout remote get-url origin")
    assert origin == f"{SOURCE}\n"
    guide.succeed("deploy restart shortlink")

    # Step 5: repair the operator's own repository.
    damaged = guide.succeed("find /home/kris/Source/blog/.git ! -user kris")
    assert "/.git/objects/" in damaged
    guide.succeed("chown -R kris:kris /home/kris/Source/blog/.git")
    assert guide.succeed("find /home/kris/Source/blog/.git ! -user kris") == ""
    guide.succeed("sudo -u kris git -C /home/kris/Source/blog fsck")

    # Step 6: update the site.
    assert str(CHECKOUT) in guide.succeed("git config --global --get-all safe.directory")
    kris_commits({"index.html": "three\n", "pages/about.html": "three\n"})
    guide.succeed("deploy update blog")
    entries = guide.succeed("git config --global --get-all safe.directory").splitlines()
    assert entries == [str(SOURCE), f"{SOURCE}/.git"]

    apache.restart()
    assert owned_by_others(CHECKOUT, "blog") == []
    assert owned_by_others(SOURCE, "kris") == []
    public = {"/": "three\n", "/pages/about.html": "three\n", "/link.html": "one\n"}
    for path, body in public.items():
        response = apache.get("www.example.net", path)
        assert (response.status, response.body) == (200, body), path
    for path in ("/.git/config", "/.env", "/pages/"):
        assert apache.get("www.example.net", path).status == 403, path
    assert apache.get("example.net", "/").status == 301


def test_documented_command_protects_a_go_site(old_deploy_cli, guide, apache) -> None:
    record = {
        "type": "go_site", "project": "wiki", "hostname": "wiki.example.net",
        "source_type": "git", "source": "https://git.example.net/wiki.git",
        "username": "wiki", "home": "/home/wiki", "project_dir": "checkout", "upstream_port": 3001,
    }  # fmt: skip
    Path("/etc/projects").mkdir(exist_ok=True)
    Path("/etc/projects/wiki").write_text(json.dumps(record), encoding="utf-8")
    restarted = old_deploy_cli("restart", "wiki")
    assert restarted.returncode == 0, restarted.stderr
    apache.restart()
    # Nothing listens on the port, so an address that Apache passes on answers 503.
    assert apache.get("wiki.example.net", "/.env").status == 503

    listed = guide.succeed("grep -lE '\"type\": \"(static|wsgi|go)_site\"' /etc/projects/*")
    assert listed == "/etc/projects/wiki\n"
    guide.succeed("deploy restart wiki")
    apache.restart()

    assert apache.get("wiki.example.net", "/.env").status == 403
    assert apache.get("wiki.example.net", "/").status == 503


def test_documented_corrections_keep_a_refused_site(
    old_deploy_cli, deploy_cli, guide, source_repository
) -> None:
    source = source_repository({"index.html": "one\n"})
    created = old_deploy_cli(
        "create", "static", "blog",
        "--hostname", "my_site.example.net",
        "--source-type", "git",
        "--source", f"file://{source.path}",
        "--username", "blog",
    )  # fmt: skip
    assert created.returncode == 0, created.stderr
    record = Path("/etc/projects/blog")
    assert "<invalid>" in guide.succeed("deploy show projects")
    data = json.loads(record.read_text(encoding="utf-8"))
    data |= {"hostname": "www.example.net", "source_type": "local_git", "source": str(source.path)}
    record.write_text(json.dumps(data), encoding="utf-8")
    Path("/etc/httpd/conf.sites.d/my_site.example.net.conf").unlink()
    guide.succeed("usermod -c 'Website owner www.example.net' blog")
    assert "<invalid>" not in guide.succeed("deploy show projects")

    restarted = deploy_cli("restart", "blog")
    source.commit({"index.html": "two\n"})
    updated = guide.follow("deploy update blog")

    assert restarted.returncode == 0, restarted.stderr
    assert updated.returncode == 0, updated.stderr
    assert (CHECKOUT / "index.html").read_text(encoding="utf-8") == "two\n"
    domains = Path("/etc/httpd/conf.d/ssldomain.conf").read_text(encoding="utf-8")
    assert "www.example.net" in domains and "my_site" not in domains
    deleted = deploy_cli("delete", "blog")
    assert deleted.returncode == 0, deleted.stderr
    assert not Path("/home/blog").exists()


def test_documented_commands_hide_old_backups(old_deploy_cli, guide, source_repository) -> None:
    source = source_repository({"index.html": "one\n"})
    for command in (
        ["create", "static", "blog", "--hostname", "www.example.net", "--source-type", "local_git",
         "--source", str(source.path), "--username", "blog"],
        ["delete", "blog"],
    ):  # fmt: skip
        result = old_deploy_cli(*command)
        assert result.returncode == 0, result.stderr
    assert guide.succeed("ls -l /home/*.tgz").startswith("-rw-r--r--")

    guide.succeed("install -d -m 0700 /var/backups/deploy")
    guide.succeed("chmod 600 /home/*.tgz")
    guide.succeed("mv -n /home/*.tgz /var/backups/deploy/")

    moved = Path("/var/backups/deploy/blog.tgz")
    assert moved.stat().st_mode & 0o777 == 0o600
    assert moved.parent.stat().st_mode & 0o777 == 0o700
    assert guide.follow("ls -l /home/*.tgz").returncode != 0


def test_documented_checks_find_and_repair_opened_system_files(guide) -> None:
    key = Path("/etc/ssh/ssh_host_test_key")
    files = [
        Path("/etc") / name for name in ("shadow", "gshadow", "shadow-", "gshadow-", "sudoers")
    ]
    modes = {path: path.stat().st_mode & 0o7777 for path in files}
    look = "stat -c '%a %U:%G %n' /etc/shadow /etc/gshadow /etc/sudoers /root"
    compare = "rpm -Va 2>/dev/null | grep '^.M'"
    find_keys = next(line for line in guide.commands if "PRIVATE KEY" in line)
    normal = guide.succeed(look)
    assert [line.split()[0] for line in normal.splitlines()] == ["0", "0", "440", "550"]
    assert "/etc/shadow" not in guide.follow(compare).stdout
    key.parent.mkdir(exist_ok=True)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
    assert str(key) not in guide.follow(find_keys).stdout
    try:
        for path in (*files, key):
            path.chmod(path.stat().st_mode | 0o444)

        assert "444 root:root /etc/shadow" in guide.succeed(look)
        damaged = guide.succeed(compare)
        assert "/etc/shadow" in damaged and "/etc/sudoers" in damaged
        assert str(key) in guide.follow(find_keys).stdout.splitlines()

        assert guide.succeed("rpm -qf /etc/shadow /etc/sudoers").startswith("setup-")
        guide.succeed("rpm --restore setup sudo")
        guide.succeed("chmod 000 /etc/shadow- /etc/gshadow-")

        assert guide.succeed(look) == normal
        assert {path: path.stat().st_mode & 0o7777 for path in files} == modes
    finally:
        for path, mode in modes.items():
            path.chmod(mode)
        key.unlink()
        key.with_suffix(".pub").unlink()


def test_documented_steps_free_a_system_service_and_mark_a_changed_one(
    old_deploy_cli, deploy_cli, guide, source_repository, systemctl
) -> None:
    units = Path("/etc/systemd/system")
    packaged = Path("/usr/lib/systemd/system/sshd.service")
    go = Path("/usr/local/bin/go")
    source = source_repository({"main.go": "package main\n"})
    try:
        go.write_text("#!/bin/sh\ntrue\n", encoding="utf-8")
        go.chmod(0o755)
        packaged.write_text("[Service]\nExecStart=/usr/sbin/sshd -D\n", encoding="utf-8")
        for name in ("sshd", "wiki"):
            created = old_deploy_cli(
                "create", "go", name,
                "--hostname", f"{name}.example.net",
                "--source-type", "local_git",
                "--source", str(source.path),
                "--username", f"{name}-site",
                "--upstream-port", "3001",
            )  # fmt: skip
            assert created.returncode == 0, created.stderr
        listed = guide.succeed(r"""grep -lE '"type": *"go_site"' /etc/projects/*""")
        assert listed.split() == ["/etc/projects/sshd", "/etc/projects/wiki"]
        guide.succeed("ls /usr/lib/systemd/system/sshd.service")
        assert guide.follow("deploy restart sshd").returncode != 0

        for command in (
            "mv /etc/systemd/system/sshd.service /etc/systemd/system/deploy-sshd.service",
            "systemctl daemon-reload",
            "systemctl restart sshd.service",
            "systemctl enable --now deploy-sshd.service",
        ):
            guide.succeed(command)
        line = '  "service_name": "deploy-sshd",\n'
        assert line in DOCUMENT.read_text(encoding="utf-8")
        record = Path("/etc/projects/sshd")
        record.write_text(record.read_text("utf-8").replace("{\n", "{\n" + line, 1), "utf-8")
        guide.succeed("deploy restart sshd")
        assert "restart deploy-sshd.service" in systemctl.calls()
        deleted = deploy_cli("delete", "sshd")
        assert deleted.returncode == 0, deleted.stderr
        assert not (units / "deploy-sshd.service").exists()

        unit = units / "wiki.service"
        old = unit.read_text("utf-8")
        guide.succeed("deploy --configtest /root/limits restart wiki --confine")
        assert unit.read_text("utf-8") == old
        compared = guide.follow(
            "diff -u /etc/systemd/system/wiki.service "
            "/root/limits/etc/systemd/system/wiki.service"
        )
        assert "\n+ProtectSystem=strict\n" in compared.stdout
        guide.succeed("deploy restart wiki --confine")
        assert "ProtectSystem=strict\n" in unit.read_text("utf-8")
        guide.succeed(
            "mv /etc/systemd/system/wiki.service.before-confine /etc/systemd/system/wiki.service"
        )
        assert unit.read_text("utf-8") == old

        unit.write_text(unit.read_text("utf-8").replace("RestartSec=5", "RestartSec=9"), "utf-8")
        guide.succeed("sed -i '1i # deploy-project: wiki' /etc/systemd/system/wiki.service")
        deleted = deploy_cli("delete", "wiki")
        assert deleted.returncode == 0, deleted.stderr
        assert not unit.exists()
    finally:
        go.unlink(missing_ok=True)
        packaged.unlink(missing_ok=True)
