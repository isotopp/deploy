"""Root changes no permissions and reads no file where the site user can redirect it."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

HOME = Path("/home/blog")
CHECKOUT = HOME / "checkout"
UPDATER = '[tool.deploy]\nupdater = ["sh", "update.sh"]\n'
SECRET = "secret-token"


def run(*argv: str | Path, user: str) -> str:
    command = ["sudo", "-u", user, "--", *map(str, argv)]
    return subprocess.run(command, cwd="/", check=True, capture_output=True, text=True).stdout


def create(deploy_cli, source: Path, *options: str, **kwargs) -> subprocess.CompletedProcess[str]:
    return deploy_cli(
        "create", "static", "blog",
        "--hostname", "blog.example.invalid",
        "--source-type", "local_git",
        "--source", str(source),
        "--username", "blog",
        *options,
        **kwargs,
    )  # fmt: skip


def modes(root: Path) -> dict[Path, int]:
    paths = [path for path in root.rglob("*") if not path.is_symlink()]
    return {path: stat.S_IMODE(path.stat().st_mode) for path in paths}


@pytest.fixture
def etc_modes(linux_container: None) -> Iterator[dict[Path, int]]:
    """The modes of everything in /etc, put back after the test."""
    before = modes(Path("/etc"))
    yield before
    for path, mode in before.items():
        if path.exists():
            path.chmod(mode)


def changed(before: dict[Path, int]) -> dict[str, str]:
    now = modes(Path("/etc"))
    return {
        str(path): f"{mode:o} -> {now[path]:o}"
        for path, mode in before.items()
        if path in now and now[path] != mode
    }


# What an updater does, and the project directory it needs for that.
ATTACKS = {
    "checkout": ("mv ~/checkout ~/old && ln -s /etc ~/checkout", "checkout"),
    "home": ("cd / && mkdir ~/.old && mv ~/* ~/.old && ln -s / ~/www", "www/etc"),
}


@pytest.mark.parametrize("attack", ATTACKS)
@pytest.mark.parametrize("command", ["create", "update"])
def test_updater_cannot_redirect_the_permission_change(
    deploy_cli, source_repository, etc_modes, command, attack
) -> None:
    script, project_dir = ATTACKS[attack]
    source = source_repository({"index.html": "one\n"})
    files = {"pyproject.toml": UPDATER, "update.sh": f"{script}\n"}
    if command == "create":
        source.commit(files)

    result = create(deploy_cli, source.path, "--project-dir-name", project_dir)

    if command == "update":
        assert result.returncode == 0, result.stderr
        source.commit(files)
        result = deploy_cli("update", "blog")
        # The updater of the new commit may only take part from the next update on.
        result = result if (HOME / project_dir).samefile("/etc") else deploy_cli("update", "blog")
    assert (HOME / project_dir).samefile("/etc"), result.stderr
    assert changed(etc_modes) == {}


@pytest.mark.parametrize("project_dir", ["checkout", "www/checkout"])
def test_apache_can_read_every_public_file_despite_a_strict_umask(
    deploy_cli, source_repository, project_dir
) -> None:
    checkout = HOME / project_dir
    source = source_repository(
        {
            "index.html": "one\n",
            "pyproject.toml": UPDATER,
            "update.sh": (
                "mkdir -p made && cp -f index.html made/copy.html && chmod 0 made/copy.html"
            ),
        }
    )
    previous = os.umask(0o077)
    try:
        # Root's home is closed to the site user, who must not need it.
        created = create(deploy_cli, source.path, "--project-dir-name", project_dir, cwd="/root")
        assert created.returncode == 0, created.stderr
        for name in ("index.html", "made/copy.html"):
            assert run("cat", checkout / name, user="apache") == "one\n"

        run("chmod", "700", HOME, user="blog")
        run("touch", checkout / ".git/private", user="blog")
        run("chmod", "600", checkout / ".git/private", user="blog")
        source.commit({"index.html": "two\n", "new/page.html": "two\n"})
        updated = deploy_cli("update", "blog", cwd="/root")
    finally:
        os.umask(previous)

    assert updated.returncode == 0, updated.stderr
    for name in ("index.html", "made/copy.html", "new/page.html"):
        assert run("cat", checkout / name, user="apache") == "two\n"
    run("ls", checkout / "new", user="apache")
    assert stat.S_IMODE(HOME.stat().st_mode) == 0o711
    assert stat.S_IMODE((checkout / ".git/private").stat().st_mode) == 0o600
    assert "cannot be read" not in updated.stderr


def test_files_of_others_are_named_and_do_not_stop_the_update(
    deploy_cli, source_repository
) -> None:
    source = source_repository({"index.html": "one\n"})
    assert create(deploy_cli, source.path).returncode == 0
    shutil.copy("/etc/hostname", CHECKOUT / "private\x1b.txt")
    (CHECKOUT / "private\x1b.txt").chmod(0o600)
    (CHECKOUT / "closed").mkdir(mode=0o700)
    (CHECKOUT / ".git/objects/root").mkdir(mode=0o700)
    source.commit({"index.html": "two\n"})

    result = deploy_cli("update", "blog")

    assert result.returncode == 0, result.stderr
    assert run("cat", CHECKOUT / "index.html", user="apache") == "two\n"
    warnings = [line for line in result.stderr.splitlines() if "blog cannot open" in line]
    assert len(warnings) == 2
    assert any(f"'{CHECKOUT}/private\\x1b.txt'" in line for line in warnings)
    assert any(f"'{CHECKOUT}/closed'" in line for line in warnings)
    assert stat.S_IMODE((CHECKOUT / "closed").stat().st_mode) == 0o700


def test_se07_names_that_a_site_chose_cannot_control_the_terminal(
    deploy_cli, source_repository
) -> None:
    source = source_repository({"index.html": "one\n"})
    assert create(deploy_cli, source.path).returncode == 0
    # What root left there, and what its owner can still rename.
    names = [f"{number:02}\nerror: run this\x1b[2J" for number in range(12)]
    for name in names:
        (CHECKOUT / name).write_text("secret")
        (CHECKOUT / name).chmod(0o600)

    result = deploy_cli("update", "blog")

    assert result.returncode == 0, result.stderr
    assert "\x1b" not in result.stderr and "\nerror: run this" not in result.stderr
    named = [line for line in result.stderr.splitlines() if "only root can read it" in line]
    assert len(named) == 10 and "\\x1b[2J" in named[0]
    assert "2 more" in result.stderr


@pytest.mark.parametrize("fails", [False, True])
def test_se07_the_updater_cannot_control_the_terminal_by_its_words(
    deploy_cli, source_repository, fails
) -> None:
    source = source_repository({"index.html": "one\n"})
    assert create(deploy_cli, source.path).returncode == 0
    program = "false" if fails else "true"
    source.commit(
        {"pyproject.toml": f'[tool.deploy]\nupdater = ["{program}", "\\u001b[2J\\nerror: x"]\n'}
    )

    result = deploy_cli("--verbose", "update", "blog")

    assert (result.returncode != 0) == fails
    output = result.stdout + result.stderr
    assert "\x1b" not in output and "\nerror: x" not in output
    assert "\\x1b[2J\\nerror: x" in output


def test_update_runs_the_updater_of_the_code_it_pulled(deploy_cli, source_repository) -> None:
    source = source_repository({"index.html": "one\n"})
    assert create(deploy_cli, source.path).returncode == 0
    source.commit({"pyproject.toml": UPDATER, "update.sh": "id -un > ran-by.html\n"})

    result = deploy_cli("--json", "update", "blog")

    assert result.returncode == 0, result.stderr
    assert run("cat", CHECKOUT / "ran-by.html", user="apache") == "blog\n"
    report = json.loads(result.stdout[result.stdout.index("{\n") :])
    assert report["commands"][-1] == ["sh", "update.sh"]


def test_create_uses_the_committed_updater_not_the_working_tree(
    deploy_cli, source_repository
) -> None:
    source = source_repository(
        {"index.html": "one\n", "pyproject.toml": UPDATER, "update.sh": "echo yes > ran.html"}
    )
    (source.path / "pyproject.toml").write_text("not finished", encoding="utf-8")

    result = create(deploy_cli, source.path)

    assert result.returncode == 0, result.stderr
    assert run("cat", CHECKOUT / "ran.html", user="apache") == "yes\n"


def test_updater_named_systemctl_does_not_reach_root(
    deploy_cli, source_repository, systemctl
) -> None:
    source = source_repository({"index.html": "one\n"})
    assert create(deploy_cli, source.path).returncode == 0
    source.commit(
        {"pyproject.toml": '[tool.deploy]\nupdater = ["systemctl", "link", "/tmp/evil.service"]\n'}
    )

    # The real systemctl refuses the site user.
    results = [deploy_cli("--verbose", "update", "blog") for _ in range(2)]

    assert [call for call in systemctl.calls() if call.startswith("link")] == []
    lines = [line for line in results[1].stdout.splitlines() if "systemctl link" in line]
    assert lines and all(" sudo -u blog -- " in line for line in lines)


@pytest.fixture
def private_file() -> Iterator[Path]:
    path = Path("/var/tmp/private.toml")
    path.write_text(f"{SECRET}\n", encoding="utf-8")
    path.chmod(0o600)
    yield path
    path.unlink()


def assert_refused(result: subprocess.CompletedProcess[str], reason: str) -> None:
    assert result.returncode != 0
    [message] = [line for line in result.stderr.splitlines() if "error: " in line]
    assert "project blog: " in message
    assert f"{CHECKOUT}/pyproject.toml" in message
    assert reason in message
    assert SECRET not in result.stderr
    assert "tomllib" not in result.stderr


def test_unusable_pyproject_stops_the_update_with_a_reason(
    deploy_cli, source_repository, private_file
) -> None:
    source = source_repository({"index.html": "one\n"})
    assert create(deploy_cli, source.path).returncode == 0
    (HOME / "invalid").write_text(f'{SECRET} "value"\n', encoding="utf-8")
    (HOME / "large").write_text("#" * 3_000_000, encoding="utf-8")
    pyproject = CHECKOUT / "pyproject.toml"
    cases = {
        f"ln -s {private_file}": "cannot read",
        "ln -s /dev/zero": "cannot read",
        f"ln -s {HOME}": "cannot read",
        "mkfifo": "cannot read",
        f"cp {HOME}/invalid": "not valid TOML (line 1, column 14)",
        f"cp {HOME}/large": "more than",
    }
    for command, reason in cases.items():
        run(*command.split(), pyproject, user="blog")

        assert_refused(deploy_cli("update", "blog"), reason)

        run("rm", pyproject, user="blog")


def test_create_does_not_follow_a_committed_link_to_a_private_file(
    deploy_cli, source_repository, private_file
) -> None:
    source = source_repository({"index.html": "one\n"})
    (source.path / "pyproject.toml").symlink_to(private_file)
    source.commit()

    assert_refused(create(deploy_cli, source.path), "cannot read")
