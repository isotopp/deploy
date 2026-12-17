import json
import os
import pty
import subprocess
import sys
from pathlib import Path

import pytest

PROJECTS = Path("/etc/projects")
WATCHED = (PROJECTS, Path("/etc/httpd"), Path("/etc/passwd"))


def files() -> dict[Path, bytes]:
    found = {}
    for root in WATCHED:
        for path in [root, *root.rglob("*")]:
            if path.is_file():
                found[path] = path.read_bytes()
    return found


@pytest.fixture
def import_site(deploy_cli, tmp_path, systemctl):
    """Import one record live, from a directory of its own."""

    def run(fields: dict[str, object], *, mode: tuple[str, ...] = ()):
        record = {
            "type": "static_site", "project": "site", "hostname": "site.example.net",
            "source_type": "git", "source": "https://example.net/site.git",
            "project_dir": "checkout", **fields,
        }  # fmt: skip
        directory = tmp_path / "import"
        directory.mkdir(exist_ok=True)
        (directory / "site").write_text(json.dumps(record), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-m", "deploy.cli", *mode, "import", "site"],
            cwd=directory,
            env={**os.environ, "PATH": f"{systemctl.directory}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=False,
        )

    return run


def useradd(*args: str) -> None:
    subprocess.run(["useradd", "-m", *args], check=True, capture_output=True)


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"username": "root", "home": "/home/site"}, "system account"),
        ({"username": "apache"}, "system account"),
        ({"username": "daemon", "home": "/home/site"}, "system account"),
        ({"username": "nobody", "home": "/home/site"}, "system account"),
        ({"username": "second-root"}, "system account"),
        ({"username": "nosuch"}, "user does not exist"),
        ({"username": "owner", "home": "/home/elsewhere"}, "has home /home/owner"),
        ({"username": "owner", "project_dir": "missing"}, "checkout does not exist"),
        ({"username": "owner", "project_dir": "/srv"}, "project_dir"),
    ],
)
def test_import_refuses_accounts_and_paths_that_do_not_fit(
    import_site, systemctl, fields, reason
) -> None:
    useradd("owner")
    useradd("--non-unique", "--uid", "0", "second-root")
    Path("/home/owner/checkout").mkdir()
    before = files()

    result = import_site(fields)

    assert result.returncode != 0
    assert reason in result.stderr.splitlines()[-1]
    assert files() == before
    assert systemctl.calls() == []


@pytest.mark.parametrize("username", ["root", "apache", "daemon", "nobody", "second-root"])
def test_adopt_refuses_system_accounts(deploy_cli, systemctl, username) -> None:
    useradd("--non-unique", "--uid", "0", "second-root")
    before = files()

    result = deploy_cli(
        "adopt", "static", "site", "--hostname", "site.example.net",
        "--source-type", "git", "--source", "https://example.net/site.git",
        "--username", username, "--home", "/home/site",
    )  # fmt: skip

    assert result.returncode != 0
    assert f"{username} is a system account" in result.stderr.splitlines()[-1]
    assert files() == before
    assert systemctl.calls() == []


def test_the_normal_user_range_comes_from_login_defs(import_site, systemctl) -> None:
    useradd("--uid", "1500", "owner")
    Path("/home/owner/checkout").mkdir()
    login_defs = Path("/etc/login.defs")
    saved = login_defs.read_text(encoding="utf-8")
    try:
        login_defs.write_text("#UID_MIN 1\nUID_MIN\t2000\nUID_MAX 3000\n", encoding="utf-8")
        result = import_site({"username": "owner"})
        assert "2000 to 3000" in result.stderr.splitlines()[-1]
        assert not (PROJECTS / "site").exists()
        login_defs.unlink()
        assert import_site({"username": "owner"}).returncode == 0
    finally:
        login_defs.write_text(saved, encoding="utf-8")


def test_import_attaches_to_an_existing_account(import_site, systemctl) -> None:
    useradd("owner")
    Path("/home/owner/checkout").mkdir()

    result = import_site({"username": "owner", "managed_user": True, "managed_checkout": True})

    assert result.returncode == 0, result.stderr
    assert "not checked" not in result.stdout
    record = json.loads((PROJECTS / "site").read_text(encoding="utf-8"))
    assert record["home"] == "/home/owner"
    assert record["managed_user"] is False
    assert record["managed_checkout"] is False
    assert "restart httpd.service" in systemctl.calls()


def test_delete_after_an_import_never_removes_another_managed_account(
    deploy_cli, import_site, source_repository
) -> None:
    source = source_repository({"index.html": "hello\n"})
    for name in ("site", "victim"):
        result = deploy_cli(
            "create", "static", name, "--hostname", f"{name}.example.net",
            "--source-type", "local_git", "--source", str(source.path), "--username", name,
        )  # fmt: skip
        assert result.returncode == 0, result.stderr

    result = import_site({"username": "victim", "hostname": "victim.example.net"})
    assert "already used by project victim" in result.stderr.splitlines()[-1]
    result = import_site({"username": "victim"})
    assert result.returncode == 0, result.stderr
    assert "no longer" in result.stdout
    assert deploy_cli("delete", "site").returncode == 0

    assert Path("/home/victim/checkout/index.html").exists()
    assert Path("/home/site/checkout/index.html").exists()


@pytest.mark.parametrize(("answer", "installed"), [(b"\n", False), (b"y\n", True)])
def test_a_fragment_is_confirmed_at_a_real_terminal(
    clean_system, systemctl, tmp_path, answer, installed
) -> None:
    (tmp_path / "site").write_text(
        '{"type":"custom","project":"site","hostname":"site.example.net","config":true}'
    )
    (tmp_path / "site.conf").write_text("# a fragment\n")
    before = files()
    master, terminal = pty.openpty()
    os.write(master, answer)
    result = subprocess.run(
        [sys.executable, "-m", "deploy.cli", "import", "site"],
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{systemctl.directory}:{os.environ['PATH']}"},
        stdin=terminal,
        stdout=subprocess.PIPE,
        stderr=terminal,
        check=False,
    )
    os.close(terminal)
    shown = os.read(master, 65536).decode()
    os.close(master)

    assert "# a fragment" in shown
    assert "[y/N]" in shown
    assert result.returncode == (0 if installed else 1)
    assert (PROJECTS / "site.conf").exists() == installed
    assert (files() == before) == (not installed)
    assert (systemctl.calls() != []) == installed
