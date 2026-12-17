import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).parent

# Uses the group's fixtures but sits outside tests/linux and has no marker.
UNMARKED_TEST = """
from pathlib import Path

def test_unmarked(deploy_cli):
    Path("ran").touch()
"""


def run_pytest(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.skipif(
    Path("/etc/deploy-linux-tests").exists(), reason="checks behaviour outside the container"
)
def test_linux_group_is_skipped_with_a_reason_outside_the_container() -> None:
    result = run_pytest("tests/linux", cwd=TESTS.parent)

    assert "tests/linux/run.sh" in result.stdout
    assert " skipped in " in result.stdout
    assert "passed" not in result.stdout
    assert "failed" not in result.stdout


@pytest.mark.skipif(
    Path("/etc/deploy-linux-tests").exists(), reason="checks behaviour outside the container"
)
def test_linux_fixtures_refuse_outside_the_container_without_the_marker(tmp_path) -> None:
    for conftest in ("conftest.py", "linux/conftest.py"):
        # Plugins, so that both apply to a test outside tests/linux.
        name = conftest.replace("/", "_").replace("conftest.py", "plugin.py")
        (tmp_path / name).write_text((TESTS / conftest).read_text(encoding="utf-8"))
    (tmp_path / "test_unmarked.py").write_text(UNMARKED_TEST, encoding="utf-8")

    result = run_pytest("-p", "plugin", "-p", "linux_plugin", cwd=tmp_path)

    assert result.returncode == 1
    assert "refusing to run" in result.stdout
    assert not (tmp_path / "ran").exists()
