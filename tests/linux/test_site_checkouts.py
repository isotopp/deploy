"""Root never runs Git, or changes files, where the site user can redirect it."""

from __future__ import annotations

import hashlib
import os
import pwd
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

import pytest

from deploy.ownership import return_root_owned_files

HOME = Path("/home/blog")
CHECKOUT = HOME / "checkout"
BUNDLES = Path("/var/tmp")
# Git runs each of these at some point while it resets, pulls or rebases.
HOOKS = (
    "post-checkout",
    "post-index-change",
    "post-merge",
    "post-rewrite",
    "pre-auto-gc",
    "pre-rebase",
    "reference-transaction",
)


def run(*argv: str | Path, user: str | None = None) -> str:
    prefix = ("sudo", "-u", user, "--") if user else ()
    command = [*prefix, *map(str, argv)]
    return subprocess.run(command, cwd="/", check=True, capture_output=True, text=True).stdout


def site_git(*args: str, user: str = "blog") -> str:
    return run("git", "-C", CHECKOUT, *args, user=user).strip()


def safe_directories() -> list[str]:
    completed = subprocess.run(
        ["git", "config", "--global", "--get-all", "safe.directory"],
        cwd="/",
        check=False,
        capture_output=True,
        text=True,
    )
    return completed.stdout.splitlines()


def tree_state(root: Path) -> dict[str, tuple[int, int, int, int, str]]:
    """Describe owner, mode, link count and content of everything below `root`."""
    state: dict[str, tuple[int, int, int, int, str]] = {}
    for path in [root, *root.rglob("*")]:
        info = path.lstat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
        state[str(path)] = (info.st_uid, info.st_gid, info.st_mode, info.st_nlink, digest)
    return state


def create(deploy_cli, source: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return deploy_cli(
        "create", "static", "blog",
        "--hostname", "blog.example.invalid",
        "--source-type", "local_git",
        "--source", str(source),
        "--username", "blog",
        *options,
    )  # fmt: skip


@pytest.fixture
def blog(deploy_cli, source_repository):
    """A site made by this version, with its source."""
    source = source_repository({"index.html": "one\n"})
    result = create(deploy_cli, source.path)
    assert result.returncode == 0, result.stderr
    yield source
    for path in BUNDLES.glob("deploy-*"):
        shutil.rmtree(path)


@pytest.fixture
def old_blog(deploy_cli, source_repository):
    """A site made and updated once with the commands that deploy 1.0.5 ran."""
    source = source_repository({"index.html": "one\n"})
    result = create(deploy_cli, source.path)
    assert result.returncode == 0, result.stderr
    run("rm", "-rf", CHECKOUT)
    (Path("/root") / ".gitconfig").unlink(missing_ok=True)
    for path in (source.path, source.path / ".git", CHECKOUT, CHECKOUT / ".git"):
        run("git", "config", "--global", "--add", "safe.directory", path)
    run("git", "clone", source.path, CHECKOUT)
    run("chown", "-R", "blog:blog", HOME)
    source.commit({"index.html": "two\n", "pages/about.html": "two\n"})
    run("git", "-C", CHECKOUT, "reset", "--hard")
    run("git", "-C", CHECKOUT, "pull", "--rebase")
    run("chmod", "-R", "a+rX", CHECKOUT)
    assert (CHECKOUT / "pages").stat().st_uid == 0
    return source


def plant_programs(log: Path) -> None:
    """Let the site user plant programs that record the user id they run with."""
    log.touch(mode=0o666)
    log.chmod(0o666)
    program = HOME / "planted.sh"
    program.write_text(f"#!/bin/sh\nid -u >> {log}\n", encoding="utf-8")
    program.chmod(0o755)
    for name in HOOKS:
        hook = CHECKOUT / ".git/hooks" / name
        shutil.copy(program, hook)
    run("chown", "-R", "blog:blog", program, CHECKOUT / ".git/hooks")
    for key in ("core.fsmonitor", "core.pager", "core.editor", "core.sshCommand", "pager.remote"):
        site_git("config", key, str(program))
    # Both filters run when Git writes or compares a file.
    site_git("config", "filter.planted.smudge", f"{program}; cat")
    site_git("config", "filter.planted.clean", f"{program}; cat")
    attributes = CHECKOUT / ".git/info/attributes"
    attributes.write_text("* filter=planted\n", encoding="utf-8")
    run("chown", "blog:blog", attributes)


def test_create_hands_over_the_source_without_touching_it(deploy_cli, source_repository) -> None:
    source = source_repository({"index.html": "one\n"})
    before = tree_state(source.path)

    result = create(deploy_cli, source.path)

    assert result.returncode == 0, result.stderr
    assert (CHECKOUT / "index.html").read_text(encoding="utf-8") == "one\n"
    assert tree_state(source.path) == before
    owners = {path.lstat().st_uid for path in [CHECKOUT, *CHECKOUT.rglob("*")]}
    assert owners == {pwd.getpwnam("blog").pw_uid}
    assert site_git("remote", "get-url", "origin") == str(source.path)
    assert safe_directories() == []
    assert list(BUNDLES.glob("deploy-*")) == []


def test_create_runs_git_as_the_site_user(deploy_cli, source_repository) -> None:
    source = source_repository({"index.html": "one\n"})
    hooks = Path("/etc/skel/hooks")
    log = Path("/var/tmp/planted-create.log")
    log.touch()
    log.chmod(0o666)
    hooks.mkdir()
    (hooks / "post-checkout").write_text(f"#!/bin/sh\nid -u >> {log}\n", encoding="utf-8")
    (hooks / "post-checkout").chmod(0o755)
    Path("/etc/skel/.gitconfig").write_text("[core]\nhooksPath = ~/hooks\n", encoding="utf-8")
    try:
        result = create(deploy_cli, source.path)
        assert result.returncode == 0, result.stderr
        assert set(log.read_text().split()) == {str(pwd.getpwnam("blog").pw_uid)}
    finally:
        shutil.rmtree(hooks)
        Path("/etc/skel/.gitconfig").unlink()
        log.unlink()


def test_create_follows_the_branch_of_a_private_source_owned_by_the_operator(
    deploy_cli, clean_system
) -> None:
    run("useradd", "-m", "operator1")
    source = Path("/home/operator1/site")
    script = (
        "cd ~ && git init -q -b main site && cd site && echo one > index.html && git add . && "
        "git -c user.name=O -c user.email=o@example.invalid commit -q -m one && "
        "git switch -q -c draft"
    )
    run("sh", "-c", script, user="operator1")
    Path("/home/operator1").chmod(0o700)
    before = tree_state(source)

    result = create(deploy_cli, source)

    assert result.returncode == 0, result.stderr
    assert site_git("branch", "--show-current") == "draft"
    assert tree_state(source) == before


@pytest.mark.parametrize("state", ["detached", "empty", "shallow"])
def test_create_explains_an_unusable_source_and_changes_nothing(
    deploy_cli, source_repository, state
) -> None:
    source = source_repository({"index.html": "one\n"})
    if state == "detached":
        source.git("checkout", "--quiet", "--detach")
    elif state == "empty":
        shutil.rmtree(source.path / ".git")
        source.git("init", "--quiet")
    else:
        source.commit({"index.html": "two\n"})
        shallow = source_repository({"index.html": "one\n"}, name="shallow")
        shutil.rmtree(shallow.path)
        run("git", "clone", "--quiet", "--depth=1", f"file://{source.path}", shallow.path)
        source = shallow

    result = create(deploy_cli, source.path)

    assert result.returncode != 0
    expected = {"detached": "no branch", "empty": "commit", "shallow": "--unshallow"}
    assert expected[state] in result.stderr.splitlines()[-1]
    assert not HOME.exists()
    assert list(BUNDLES.glob("deploy-*")) == []


def test_planted_programs_never_run_as_root(deploy_cli, blog) -> None:
    log = Path("/var/tmp/planted.log")
    try:
        plant_programs(log)
        (CHECKOUT / "index.html").write_text("local change\n", encoding="utf-8")
        blog.commit({"index.html": "two\n"})

        updated = deploy_cli("update", "blog")

        assert updated.returncode == 0, updated.stderr
        assert (CHECKOUT / "index.html").read_text(encoding="utf-8") == "two\n"
        site_user = str(pwd.getpwnam("blog").pw_uid)
        assert set(log.read_text().split()) == {site_user}

        deleted = deploy_cli("delete", "blog")

        assert deleted.returncode == 0, deleted.stderr
        assert set(log.read_text().split()) == {site_user}
    finally:
        log.unlink(missing_ok=True)
        Path("/home/blog.tgz").unlink(missing_ok=True)


def test_a_relative_source_stays_the_same_repository(deploy_cli, source_repository) -> None:
    source = source_repository({"index.html": "one\n"})
    other = Path("/home/elsewhere") / source.path.name
    run("git", "init", "--quiet", other)
    created = deploy_cli(
        "create", "static", "blog",
        "--hostname", "blog.example.invalid",
        "--source-type", "local_git",
        "--source", source.path.name,
        "--username", "blog",
        cwd=str(source.path.parent),
    )  # fmt: skip
    assert created.returncode == 0, created.stderr
    source.commit({"index.html": "two\n"})

    updated = deploy_cli("update", "blog", cwd=str(other.parent))

    assert updated.returncode == 0, updated.stderr
    assert (CHECKOUT / "index.html").read_text(encoding="utf-8") == "two\n"


def test_update_follows_rewritten_history(deploy_cli, blog) -> None:
    blog.commit({"index.html": "mistake\n"})
    assert deploy_cli("update", "blog").returncode == 0
    (blog.path / "index.html").write_text("better\n", encoding="utf-8")
    blog.git("commit", "--quiet", "--all", "--amend", "--no-edit")
    before = tree_state(blog.path)

    result = deploy_cli("update", "blog")

    assert result.returncode == 0, result.stderr
    assert site_git("rev-parse", "HEAD") == blog.git("rev-parse", "HEAD").strip()
    assert tree_state(blog.path) == before


def test_update_works_on_a_checkout_made_by_1_0_5(deploy_cli, old_blog) -> None:
    others = ["/srv/other", f"{CHECKOUT}-old", f"{CHECKOUT}/.gitx", "/home/blogxcheckout"]
    for path in others:
        run("git", "config", "--global", "--add", "safe.directory", path)
    old_blog.commit({"index.html": "three\n", "pages/about.html": "three\n"})
    # The operator took back the object files that 1.0.5 gave away. They are still
    # hard-linked into the checkout.
    run("chown", "-R", "root:root", old_blog.path)
    before = tree_state(old_blog.path)
    assert any(links > 1 for _, _, _, links, digest in before.values() if digest)

    result = deploy_cli("update", "blog")

    assert result.returncode == 0, result.stderr
    assert (CHECKOUT / "pages/about.html").read_text(encoding="utf-8") == "three\n"
    assert site_git("rev-parse", "HEAD") == old_blog.git("rev-parse", "HEAD").strip()
    assert tree_state(old_blog.path) == before
    owned_by_root = {path for path in CHECKOUT.rglob("*") if path.lstat().st_uid == 0}
    assert all(path.lstat().st_nlink > 1 for path in owned_by_root)
    assert safe_directories() == [str(old_blog.path), f"{old_blog.path}/.git", *others]


def test_delete_removes_only_the_old_entries_of_that_site(deploy_cli, old_blog) -> None:
    run("git", "config", "--global", "--add", "safe.directory", "/home/blogxcheckout")

    result = deploy_cli("delete", "blog")

    Path("/home/blog.tgz").unlink()
    assert result.returncode == 0, result.stderr
    assert safe_directories() == [
        str(old_blog.path),
        f"{old_blog.path}/.git",
        "/home/blogxcheckout",
    ]


def test_update_gives_away_no_file_that_was_not_the_sites(deploy_cli, blog) -> None:
    private = CHECKOUT / "private.txt"
    private.write_text("secret\n", encoding="utf-8")
    private.chmod(0o600)
    outside = Path("/home/outside")
    outside.mkdir()
    (outside / "shared.txt").write_text("shared\n", encoding="utf-8")
    (outside / "target.txt").write_text("target\n", encoding="utf-8")
    os.link(outside / "shared.txt", CHECKOUT / "shared.txt")
    (CHECKOUT / "link").symlink_to(outside / "target.txt")
    (CHECKOUT / "directory-link").symlink_to(outside)
    (CHECKOUT / "ordinary.txt").write_text("ordinary\n", encoding="utf-8")

    result = deploy_cli("update", "blog")

    assert result.returncode == 0, result.stderr
    site_user = pwd.getpwnam("blog").pw_uid
    for name in ("ordinary.txt", "link", "directory-link"):
        assert (CHECKOUT / name).lstat().st_uid == site_user
    assert {path.lstat().st_uid for path in [private, outside, *outside.iterdir()]} == {0}
    assert str(private) in result.stderr


@pytest.mark.parametrize("swapped", ["checkout", "parent"])
def test_update_changes_no_owner_behind_a_swapped_path(
    deploy_cli, source_repository, swapped
) -> None:
    source = source_repository({"index.html": "one\n"})
    created = create(deploy_cli, source.path, "--project-dir-name", "web/checkout")
    assert created.returncode == 0, created.stderr
    target = Path("/home/target")
    for directory in (target, target / "checkout", target / "checkout/.git"):
        directory.mkdir(mode=0o755)
        (directory / "file").write_text("root's\n", encoding="utf-8")
    before = tree_state(target)
    user = pwd.getpwnam("blog")
    link, points_to = {
        "checkout": (HOME / "web/checkout", target / "checkout"),
        "parent": (HOME / "web", target),
    }[swapped]
    run("mv", link, HOME / "moved", user="blog")
    run("ln", "-s", points_to, link, user="blog")

    result = deploy_cli("update", "blog")

    assert result.returncode != 0
    assert tree_state(target) == before
    # The update stops at an earlier check. The site user could swap the path after that
    # check, so the step that changes owners must be safe by itself.
    return_root_owned_files(HOME, "web/checkout", user.pw_uid, user.pw_gid)
    assert tree_state(target) == before


def test_site_user_can_read_but_not_change_the_bundle(deploy_cli, blog) -> None:
    report = HOME / "report"
    hook = HOME / "look.sh"
    hook.write_text(
        "#!/bin/sh\n"
        f"exec >> {report} 2>&1\n"
        "for bundle in /var/tmp/deploy-*/source.bundle; do\n"
        "  stat -c '%a %U %G' $(dirname $bundle) $bundle\n"
        "  test -w $bundle || test -w $(dirname $bundle) || echo read-only\n"
        "done\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    run("chown", "blog:blog", hook)
    site_git("config", "core.fsmonitor", str(hook))
    blog.commit({"index.html": "two\n"})

    assert deploy_cli("update", "blog").returncode == 0

    lines = report.read_text(encoding="utf-8").splitlines()
    assert set(lines) == {"750 root blog", "640 root blog", "read-only"}
    assert list(BUNDLES.glob("deploy-*")) == []


def test_bundle_is_removed_when_the_pull_fails(deploy_cli, blog) -> None:
    blog.git("branch", "--move", "renamed")

    result = deploy_cli("update", "blog")

    assert result.returncode != 0
    assert "pull --rebase" in result.stderr
    assert list(BUNDLES.glob("deploy-*")) == []


def test_bundle_is_removed_on_ctrl_c(deploy_cli, blog) -> None:
    waiting, release = HOME / "waiting", HOME / "release"
    hook = HOME / "wait.sh"
    hook.write_text(
        f"#!/bin/sh\ntouch {waiting}\nwhile ! test -e {release}; do sleep 0.1; done\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    run("chown", "blog:blog", hook)
    site_git("config", "core.fsmonitor", str(hook))
    update = threading.Thread(target=deploy_cli, args=("update", "blog"))
    update.start()
    try:
        wait_until(waiting.exists)
        assert len(list(BUNDLES.glob("deploy-*"))) == 1
        pid = int(run("pgrep", "--oldest", "--full", "deploy.cli update blog"))

        os.kill(pid, signal.SIGINT)

        wait_until(lambda: not list(BUNDLES.glob("deploy-*")))
    finally:
        release.touch()
        update.join()


def wait_until(condition) -> None:
    deadline = time.monotonic() + 15
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def test_update_of_an_adopted_site_checks_origin_as_the_site_user(deploy_cli, blog) -> None:
    record = Path("/etc/projects/blog")
    record.write_text(
        record.read_text().replace('"managed_checkout": true', '"managed_checkout": false')
    )
    blog.commit({"index.html": "two\n"})

    accepted = deploy_cli("--verbose", "update", "blog")

    assert accepted.returncode == 0, accepted.stderr
    assert (CHECKOUT / "index.html").read_text(encoding="utf-8") == "two\n"
    checks = [line for line in accepted.stdout.splitlines() if "remote get-url" in line]
    assert checks and all("sudo -u blog -- " in line for line in checks)

    site_git("remote", "set-url", "origin", "/srv/elsewhere")
    refused = deploy_cli("update", "blog")

    assert refused.returncode != 0
    assert "/srv/elsewhere" in refused.stderr
