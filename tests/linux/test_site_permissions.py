"""Root reads no file where the site user can redirect it."""

from __future__ import annotations

import json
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
    message = result.stderr.splitlines()[-1]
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
