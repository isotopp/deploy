"""`delete` as root, with real accounts: what it saves before it removes them."""

from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

BACKUPS = Path("/var/backups/deploy")
RECORD = Path("/etc/projects/blog")
SITE_FILE = Path("/etc/httpd/conf.sites.d/blog.example.net.conf")
HOME = Path("/home/blog")
CHECKOUT = HOME / "checkout"
NAME = re.compile(r"blog-\d{4}-\d\d-\d\dT\d{6}Z(-\d+)?\.tar\.gz")
FORCE = [(), ("--force",)]


@pytest.fixture(autouse=True)
def python_patch(monkeypatch, tmp_path):
    """Let a test add lines that run before `deploy`."""
    directory = tmp_path / "site"
    directory.mkdir()
    file = directory / "sitecustomize.py"
    file.touch()
    monkeypatch.setenv("PYTHONPATH", str(directory))

    def add(text: str) -> None:
        file.write_text(file.read_text() + text)

    return add


def succeed(result: subprocess.CompletedProcess[str]) -> str:
    assert result.returncode == 0, result.stderr
    return result.stdout


def last_error(result: subprocess.CompletedProcess[str]) -> str:
    """Return the message with the lines that explain it."""
    assert result.returncode != 0
    _, found, text = result.stderr.rpartition("\nerror: ")
    return text if found else result.stderr


def run(*argv: str | Path) -> str:
    return subprocess.run(argv, cwd="/", check=True, capture_output=True, text=True).stdout


def account_exists(name: str = "blog") -> bool:
    return name in {user.pw_name for user in pwd.getpwall()}


@pytest.fixture
def create(deploy_cli, source_repository):
    source = source_repository({"index.html": "hello\n"}).path

    def create(*options: str) -> None:
        succeed(deploy_cli(
            "create", "static", "blog", "--hostname", "blog.example.net",
            "--source-type", "local_git", "--source", str(source), "--username", "blog",
            *options,
        ))  # fmt: skip

    return create


@pytest.fixture
def blog(create) -> None:
    create()


@pytest.fixture
def program(systemctl):
    """Put a shell script before the real program in the PATH of `deploy`."""

    def install(name: str, script: str) -> None:
        path = systemctl.directory / name
        path.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        path.chmod(0o755)

    return install


def archives() -> list[Path]:
    """Every file that an archive could be, wherever this or the old version puts it."""
    places = [BACKUPS, Path("/home")]
    files = [path for place in places if place.is_dir() for path in place.iterdir()]
    return sorted(path for path in files if path.is_file())


def members(archive: Path) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(archive) as tar:
        return {member.name: member for member in tar}


def content(archive: Path, name: str) -> bytes:
    with tarfile.open(archive) as tar:
        file = tar.extractfile(name)
        assert file is not None
        return file.read()


def test_sr09_only_root_can_read_the_archive_from_the_start(deploy_cli, blog, program) -> None:
    # The mode while tar still writes, with the most generous umask.
    program("tar", 'stat -L -c %a:%u /proc/$$/fd/1 >/tmp/seen; exec /usr/bin/tar "$@"')
    previous = os.umask(0)
    try:
        report = json.loads(succeed(deploy_cli("--json", "delete", "blog")))
        seen = Path("/tmp/seen").read_text().splitlines()
    finally:
        os.umask(previous)
        Path("/tmp/seen").unlink(missing_ok=True)

    [archive] = archives()
    assert archive.stat().st_mode & 0o7777 == 0o600
    assert archive.stat().st_uid == 0
    assert seen == ["600:0"]
    assert BACKUPS.stat().st_mode & 0o7777 == 0o700
    assert BACKUPS.parent.stat().st_mode & 0o022 == 0
    assert NAME.fullmatch(archive.name)
    assert report["deleted"]["backup_archive"] == str(archive)
    assert not account_exists() and not HOME.exists() and not RECORD.exists()


def test_sr10_the_archive_has_everything(deploy_cli, blog) -> None:
    (CHECKOUT / ".env").write_text("SECRET=1\n")
    odd = CHECKOUT / "uploads\n--checkpoint-action=exec=id"
    odd.write_bytes(b"photo")
    (HOME / "-rf").write_text("dash\n")
    closed = HOME / "root-only"
    closed.write_text("left by root\n")
    closed.chmod(0)
    os.link(closed, HOME / "second name")
    (HOME / "link").symlink_to("/etc/shadow")
    os.mkfifo(HOME / "pipe")
    with (HOME / "sparse").open("wb") as file:
        file.truncate(1 << 40)
    mail = Path("/var/spool/mail/blog")
    mail.write_text("From: somebody\n")
    run("chown", "-Rh", "blog:blog", CHECKOUT, HOME / "-rf", HOME / "link", HOME / "pipe")

    succeed(deploy_cli("delete", "blog"))

    assert not HOME.exists() and not mail.exists()
    [archive] = archives()
    found = members(archive)
    assert content(archive, "home/blog/checkout/.env") == b"SECRET=1\n"
    assert content(archive, "home/blog/checkout/index.html") == b"hello\n"
    assert "home/blog/checkout/.git/HEAD" in found
    assert content(archive, "home/blog/" + str(odd.relative_to(HOME))) == b"photo"
    assert content(archive, "home/blog/-rf") == b"dash\n"
    assert content(archive, "home/blog/root-only") == b"left by root\n"
    assert content(archive, "home/blog/second name") == b"left by root\n"
    assert found["home/blog/link"].linkname == "/etc/shadow"
    assert found["home/blog/pipe"].isfifo()
    assert found["home/blog/sparse"].size == 1 << 40
    assert content(archive, "var/spool/mail/blog") == b"From: somebody\n"
    assert json.loads(content(archive, "etc/projects/blog"))["hostname"] == "blog.example.net"
    assert archive.stat().st_size < 1 << 20


def test_sr09_a_second_backup_in_the_same_second_keeps_the_first(
    deploy_cli, create, python_patch
) -> None:
    python_patch(
        "import sys\n"
        "if any('deploy' in arg for arg in sys.orig_argv):\n"
        "    import datetime, importlib.util\n"
        "    if importlib.util.find_spec('deploy.backups'):\n"
        "        import deploy.backups\n"
        "        deploy.backups.utc_now = lambda: datetime.datetime(2026, 12, 17, 10, 15, 2)\n"
    )
    for text in ("first", "second"):
        create()
        (CHECKOUT / "note").write_text(text)
        succeed(deploy_cli("delete", "blog"))

    first, second = sorted(archives(), key=lambda path: len(path.name))
    assert first.name == "blog-2026-12-17T101502Z.tar.gz"
    assert second.name == "blog-2026-12-17T101502Z-2.tar.gz"
    assert content(first, "home/blog/checkout/note") == b"first"
    assert content(second, "home/blog/checkout/note") == b"second"


FAILURES = {
    "fails": ("tar", "echo part; exit 2"),
    "file changed": ("tar", '/usr/bin/tar "$@"; exit 1'),
    "damaged": ("gzip", "cat >/dev/null; exit 1"),
    "disk full": ("tar", '/usr/bin/tar "$@" >/dev/full'),
}


@pytest.mark.parametrize("force", FORCE)
@pytest.mark.parametrize("failure", FAILURES)
def test_sr10_account_and_home_stay_if_the_archive_fails(
    deploy_cli, systemctl, blog, program, failure, force
) -> None:
    (CHECKOUT / "upload").write_text("photo")
    program(*FAILURES[failure])
    program("userdel", f'touch {systemctl.directory}/userdel-ran; exec /usr/sbin/userdel "$@"')

    result = deploy_cli("delete", "blog", *force)

    assert account_exists()
    assert (CHECKOUT / "upload").read_text() == "photo"
    assert not (systemctl.directory / "userdel-ran").exists()
    assert archives() == []
    if force:
        output = succeed(result)
        assert "account blog and its home directory were kept" in output
        assert "backup_archive" not in output
        assert not RECORD.exists()
        return
    message = last_error(result)
    assert "account blog, its home directory and the project record were kept" in message
    assert "'deploy delete blog'" in message and "'deploy restart blog'" in message
    for name in ("tar", "gzip"):
        (systemctl.directory / name).unlink(missing_ok=True)
    succeed(deploy_cli("restart", "blog"))
    assert SITE_FILE.is_file()
    succeed(deploy_cli("delete", "blog"))
    assert not account_exists() and not RECORD.exists()
    [archive] = archives()
    assert content(archive, "home/blog/checkout/upload") == b"photo"


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
@pytest.mark.parametrize("moment", ["restart", "backup"])
def test_an_interrupted_delete_says_that_the_site_is_offline(
    deploy_cli, systemctl, blog, program, moment, number
) -> None:
    interrupt = f"kill -{number} $PPID; sleep 1"
    if moment == "restart":
        program("systemctl", f'[ "$*" != "restart httpd.service" ] || {{ {interrupt}; }}')
    else:
        program("tar", f"echo part; {interrupt}; exit 0")

    result = deploy_cli("delete", "blog")

    assert result.returncode == 128 + number
    assert archives() == []
    assert account_exists() and RECORD.exists() and not SITE_FILE.exists()
    message = last_error(result)
    assert "site blog is offline" in message
    assert "account blog, its home directory and the project record are still there" in message
    assert "'deploy delete blog'" in message and "'deploy restart blog'" in message
    assert "not undone" not in message
    # Both ways on work.
    systemctl_works_again(program)
    (systemctl.directory / "tar").unlink(missing_ok=True)
    succeed(deploy_cli("restart", "blog"))
    assert SITE_FILE.is_file()
    succeed(deploy_cli("delete", "blog"))
    assert not account_exists() and not RECORD.exists()


def systemctl_works_again(program) -> None:
    program("systemctl", "exit 0")


def test_ctrl_c_while_delete_waits_for_processes(deploy_cli, systemctl, blog) -> None:
    process = subprocess.Popen(["sudo", "-u", "blog", "sleep", "60"], cwd="/")
    deploy = subprocess.Popen(
        [sys.executable, "-m", "deploy.cli", "delete", "blog"],
        env={**os.environ, "PATH": f"{systemctl.directory}:{os.environ['PATH']}"},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd="/",
    )  # fmt: skip
    try:
        before = len(systemctl.calls())
        deadline = time.monotonic() + 30
        while "--no-pager status httpd.service" not in systemctl.calls()[before:]:
            assert time.monotonic() < deadline and deploy.poll() is None
            time.sleep(0.05)
        time.sleep(1)
        deploy.send_signal(signal.SIGINT)
        _, errors = deploy.communicate(timeout=20)
    finally:
        subprocess.run(["pkill", "-u", "blog"], check=False)
        process.wait()
    assert deploy.returncode == 130
    assert "site blog is offline" in errors and "'deploy restart blog'" in errors


@pytest.mark.parametrize("done", [False, True])
def test_ctrl_c_while_the_account_is_removed(deploy_cli, systemctl, blog, program, done) -> None:
    (HOME / "upload").write_text("photo")
    real = "/usr/sbin/userdel -r blog; " if done else ""
    program("userdel", f"{real}kill -INT $PPID; sleep 1")

    result = deploy_cli("delete", "blog")

    assert result.returncode == 130
    [archive] = archives()
    assert content(archive, "home/blog/upload") == b"photo"
    message = last_error(result)
    assert "site blog is offline" in message and str(archive) in message
    assert "'deploy delete blog'" in message and "deploy restart" not in message
    assert ("account blog is gone" in message) == done
    assert ("may be incomplete" in message) != done
    (systemctl.directory / "userdel").unlink()
    succeed(deploy_cli("delete", "blog"))
    assert not account_exists() and not RECORD.exists()


def test_the_commands_after_a_forced_delete_finish_the_work(deploy_cli, blog, program) -> None:
    program("tar", "exit 2")
    output = succeed(deploy_cli("delete", "blog", "--force"))

    paste(output)

    assert not account_exists() and not HOME.exists()
    [archive] = archives()
    assert "home/blog/checkout/index.html" in members(archive)


def paste(output: str, *, works: bool = True) -> None:
    """Run the commands that `deploy` printed, word for word, in root's shell."""
    commands = "\n".join(line for line in output.splitlines() if line.startswith("  "))
    assert "userdel" in commands
    result = subprocess.run(
        ["bash", "-i", "-c", f"umask 0; {commands}"],
        cwd="/tmp", capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert (result.returncode == 0) == works, result.stdout + result.stderr


@pytest.fixture
def adopted(deploy_cli, source_repository):
    def adopt(home: str = "/home/blog") -> str:
        run("useradd", "-m", "-d", home, "blog")
        checkout = Path(home) / "checkout"
        checkout.mkdir()
        (checkout / "upload").write_text("photo")
        source = source_repository({"index.html": "hello\n"}).path
        succeed(deploy_cli(
            "adopt", "static", "blog", "--hostname", "blog.example.net", "--home", home,
            "--source-type", "local_git", "--source", str(source), "--username", "blog",
        ))  # fmt: skip
        return succeed(deploy_cli("delete", "blog"))

    yield adopt
    shutil.rmtree("/srv/a+b", ignore_errors=True)


@pytest.mark.parametrize("home", ["/home/blog", "/srv/a+b/blog-1.0"])
def test_sr09_the_manual_commands_for_an_adopted_site_work_as_printed(adopted, home) -> None:
    Path(home).parent.mkdir(exist_ok=True)
    output = adopted(home)
    assert account_exists() and archives() == []

    paste(output)

    assert not account_exists() and not Path(home).exists()
    [archive] = archives()
    assert NAME.fullmatch(archive.name)
    assert archive.stat().st_mode & 0o7777 == 0o600
    assert BACKUPS.stat().st_mode & 0o7777 == 0o700
    assert content(archive, f"{home[1:]}/checkout/upload") == b"photo"


def test_sr10_the_manual_commands_stop_if_the_archive_fails(
    adopted, program, monkeypatch, systemctl
) -> None:
    output = adopted()
    program("tar", "echo part; exit 1")
    monkeypatch.setenv("PATH", f"{systemctl.directory}:{os.environ['PATH']}")

    paste(output, works=False)

    assert account_exists() and (CHECKOUT / "upload").exists()


def test_the_manual_commands_stop_while_a_process_runs(adopted) -> None:
    output = adopted()
    process = subprocess.Popen(["sudo", "-u", "blog", "sleep", "60"], cwd="/")
    try:
        paste(output, works=False)
    finally:
        subprocess.run(["pkill", "-u", "blog"], check=False)
        process.wait()
    assert account_exists()


def test_no_commands_that_would_remove_their_own_archive(adopted) -> None:
    output = adopted(str(BACKUPS.parent))
    assert "userdel -r" not in output
    assert "no commands" in output and str(BACKUPS) in output


@pytest.mark.parametrize("force", FORCE)
def test_a_running_process_keeps_the_account(deploy_cli, blog, python_patch, force) -> None:
    """Otherwise it could write between the backup and the removal."""
    python_patch(
        "import sys\n"
        "if any('deploy' in arg for arg in sys.orig_argv):\n"
        "    import deploy.backups\n"
        "    deploy.backups.PROCESS_WAIT_SECONDS = 0.2\n"
    )
    process = subprocess.Popen(["sudo", "-u", "blog", "sleep", "60"], cwd="/")
    try:
        result = deploy_cli("delete", "blog", *force)
        text = succeed(result) if force else last_error(result)
        assert "pkill -KILL -u blog" in text and "sleep" in text
        assert account_exists() and archives() == []
    finally:
        subprocess.run(["pkill", "-u", "blog"], check=False)
        process.wait()


def test_delete_waits_for_a_process_that_is_about_to_end(deploy_cli, blog, python_patch) -> None:
    """The user manager of systemd outlives `sudo` by about ten seconds."""
    # It ends while delete waits, which is at most 20 seconds.
    process = subprocess.Popen(["sudo", "-u", "blog", "sleep", "12"], cwd="/")
    succeed(deploy_cli("delete", "blog"))
    assert process.wait() == 0
    assert not account_exists()


def test_a_home_elsewhere_is_saved_with_the_home_of_the_account(deploy_cli, create) -> None:
    other = Path("/srv/blog-home")
    try:
        create("--home", str(other))
        (HOME / "login-file").write_text("one")
        (other / "data").write_text("two")

        output = succeed(deploy_cli("delete", "blog"))

        [archive] = archives()
        assert content(archive, "home/blog/login-file") == b"one"
        assert content(archive, "srv/blog-home/data") == b"two"
        assert "srv/blog-home/checkout/index.html" in members(archive)
        assert not HOME.exists()
        assert other.exists()
        assert f"rm -rf --one-file-system {other}" in output
    finally:
        shutil.rmtree(other, ignore_errors=True)


def test_a_linked_home_is_saved_with_its_target(deploy_cli, blog) -> None:
    target = Path("/srv/blog-data")
    try:
        shutil.move(HOME, target)
        HOME.symlink_to(target)
        output = succeed(deploy_cli("delete", "blog"))
        [archive] = archives()
        assert content(archive, "srv/blog-data/checkout/index.html") == b"hello\n"
        assert not account_exists() and not RECORD.exists()
        assert f"rm -rf --one-file-system {target}" in output
    finally:
        HOME.unlink(missing_ok=True)
        shutil.rmtree(target, ignore_errors=True)


def test_a_home_of_two_accounts_is_kept(deploy_cli, blog) -> None:
    """userdel alone would remove it."""
    subprocess.run(["useradd", "-M", "-d", str(HOME), "friend"], check=True)
    output = succeed(deploy_cli("delete", "blog"))
    assert "account friend" in output
    assert "userdel -r" not in output
    assert account_exists() and (CHECKOUT / "index.html").exists()


def test_a_home_with_the_home_of_another_site_is_kept(deploy_cli, blog, source_repository) -> None:
    source = source_repository({"index.html": "docs\n"}, name="docs").path
    succeed(deploy_cli(
        "create", "static", "docs", "--hostname", "docs.example.net", "--home", str(HOME / "docs"),
        "--source-type", "local_git", "--source", str(source), "--username", "docs",
    ))  # fmt: skip
    assert "project docs" in succeed(deploy_cli("delete", "blog"))
    assert account_exists() and (HOME / "docs/checkout/index.html").exists()


@pytest.mark.parametrize("force", FORCE)
def test_no_backup_where_others_could_replace_it(deploy_cli, systemctl, blog, force) -> None:
    BACKUPS.mkdir(parents=True)
    BACKUPS.parent.chmod(0o777)
    calls = systemctl.calls()

    result = deploy_cli("delete", "blog", *force)

    assert account_exists() and archives() == []
    if force:
        assert str(BACKUPS.parent) in succeed(result)
        assert "account blog and its home directory were kept" in result.stdout
        BACKUPS.parent.chmod(0o755)
        paste(result.stdout)
        assert not account_exists()
    else:
        assert "Nothing was changed" in last_error(result)
        assert str(BACKUPS.parent) in last_error(result)
        assert systemctl.calls() == calls and SITE_FILE.exists()


def test_delete_can_be_repeated_if_userdel_fails(deploy_cli, systemctl, blog, program) -> None:
    program("userdel", "exit 8")
    message = last_error(deploy_cli("delete", "blog"))
    [archive] = archives()
    assert str(archive) in message and "'deploy delete blog'" in message
    assert RECORD.exists() and account_exists()

    forced = succeed(deploy_cli("delete", "blog", "--force"))
    assert "userdel -r blog" in forced
    assert not RECORD.exists() and account_exists()


def test_mounts_below_the_home_are_refused(deploy_cli, blog, python_patch) -> None:
    """userdel would empty them. The container may not mount, so the list is a file."""
    table = Path("/tmp/mounts")
    table.write_text("36 35 98:0 / /home/blog/my\\040media rw - ext4 /dev/sda1 rw\n")
    python_patch(
        "import sys\n"
        "if any('deploy' in arg for arg in sys.orig_argv):\n"
        "    import deploy.backups, pathlib\n"
        f"    deploy.backups.MOUNTS = pathlib.Path('{table}')\n"
    )
    try:
        message = last_error(deploy_cli("delete", "blog"))
    finally:
        table.unlink()
    assert "/home/blog/my media" in message and "umount" in message
    assert SITE_FILE.exists() and account_exists()


def test_the_documented_steps_restore_a_site(deploy_cli, create) -> None:
    create()
    (CHECKOUT / "uploads").mkdir()
    (CHECKOUT / "uploads/photo").write_text("photo")
    run("chown", "-R", "blog:blog", CHECKOUT / "uploads")
    succeed(deploy_cli("delete", "blog"))
    create()
    text = (Path(__file__).parents[2] / "docs/03-site-lifecycle.md").read_text(encoding="utf-8")
    section = text.split("### Restore A Site\n")[1].split("\n### ")[0].split("\n## ")[0]
    blocks = re.findall(r"^```sh\n(.*?)^```", section, re.MULTILINE | re.DOTALL)
    [archive] = archives()
    work = Path("/root/restore")
    try:
        for block in blocks:
            if "deploy create" in block:
                continue
            commands = block.replace("blog-2026-12-17T101502Z.tar.gz", archive.name)
            result = subprocess.run(
                ["bash", "-ec", commands], cwd="/root", capture_output=True, text=True, check=False
            )
            assert result.returncode == 0, (commands, result.stderr)
        assert (CHECKOUT / "uploads/photo").read_text() == "photo"
        assert (CHECKOUT / "uploads/photo").owner() == "blog"
        assert not work.exists()
    finally:
        shutil.rmtree(work, ignore_errors=True)
