import time

import pytest

from deploy.errors import CommandExecutionError, OutputLimitError
from deploy.runner import CommandRunner, OutputLimit
from deploy.runtime import ExecutionContext, RunMode


def test_live_runner_raises_on_command_failure() -> None:
    runner = CommandRunner(ExecutionContext(mode=RunMode.LIVE))

    try:
        runner.run(["false"])
    except CommandExecutionError as exc:
        assert "command failed" in str(exc)
    else:
        raise AssertionError("expected CommandExecutionError")


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("exec yes", "more than 1000 bytes"),
        ("exec sleep 60", "no complete answer within 0.5 seconds"),
        ("exec >&-; sleep 60", "still running after 0.5 seconds"),
    ],
)
def test_limited_command_is_stopped(script, message) -> None:
    runner = CommandRunner(ExecutionContext(mode=RunMode.LIVE))
    started = time.monotonic()

    with pytest.raises(OutputLimitError, match=message):
        runner.run(["sh", "-c", script], limit=OutputLimit(size=1000, seconds=0.5))

    assert time.monotonic() - started < 10


def test_limited_command_returns_its_output_and_exit_code() -> None:
    runner = CommandRunner(ExecutionContext(mode=RunMode.LIVE))

    result = runner.run(
        ["sh", "-c", "printf 'one\\n'; exit 3"],
        check=False,
        limit=OutputLimit(size=1000, seconds=10),
    )

    assert (result.stdout, result.returncode) == ("one\n", 3)
