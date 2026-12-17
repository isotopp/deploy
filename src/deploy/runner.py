from __future__ import annotations

import os
import select
import signal
import subprocess
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from .errors import CommandExecutionError, OutputLimitError
from .runtime import ExecutionContext, RunMode, shell_join

FOLLOW_POLL_SECONDS = 0.1
FOLLOW_STOP_SECONDS = 2.0


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int
    # Set only when the command really ran and its output was captured.
    stdout: str | None = None


@dataclass(frozen=True)
class OutputLimit:
    """How much a command may write, and how long it may run."""

    size: int
    seconds: float


@dataclass
class CommandRunner:
    context: ExecutionContext

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        username: str | None = None,
        check: bool = True,
        env: dict[str, str] | None = None,
        capture: bool = False,
        stdout_path: Path | None = None,
        limit: OutputLimit | None = None,
    ) -> CommandResult:
        """Run a command, or only show it outside live mode.

        `stdout_path` names a new file for the output. It is opened by `deploy` itself,
        not by `username`. `limit` captures the output and raises OutputLimitError when the
        command exceeds it, whatever the command does. Captured bytes that are not UTF-8
        become surrogates.
        """
        command = tuple(argv)
        effective_command = command
        effective_env = env
        effective_cwd = cwd
        if username is not None:
            inner_command = command
            if cwd is not None:
                script = f"cd {shell_join([str(cwd)])} && exec {shell_join(command)}"
                inner_command = ("sh", "-lc", script)
                effective_cwd = None
            inline_env_prefix: tuple[str, ...] = ()
            if env is not None:
                inline_env_prefix = (
                    "env",
                    *(f"{key}={value}" for key, value in sorted(env.items())),
                )
                effective_env = None
            effective_command = ("sudo", "-u", username, "--", *inline_env_prefix, *inner_command)
        reporter = self.context.reporter
        started_at: float | None = None
        command_text = shell_join(effective_command)
        if stdout_path is not None:
            command_text += f" > {shell_join([str(stdout_path)])}"
        if reporter is not None:
            started_at = reporter.command_started(command_text)
        if self.context.mode is RunMode.LIVE:
            subprocess_env = None
            if effective_env is not None:
                subprocess_env = os.environ.copy()
                subprocess_env.update(effective_env)
            if limit is not None:
                completed = _run_limited(effective_command, effective_cwd, subprocess_env, limit)
            else:
                with _output_target(capture, stdout_path) as stdout:
                    completed = subprocess.run(
                        effective_command,
                        cwd=effective_cwd,
                        check=False,
                        env=subprocess_env,
                        stdout=stdout,
                        encoding="utf-8",
                        errors="surrogateescape",
                    )
            result = CommandResult(
                argv=effective_command,
                returncode=completed.returncode,
                stdout=completed.stdout,
            )
            if reporter is not None and started_at is not None:
                reporter.command_finished(command_text, started_at, completed.returncode)
            if check and completed.returncode != 0:
                joined_command = shell_join(effective_command)
                raise CommandExecutionError(
                    f"command failed with exit code {completed.returncode}: {joined_command}"
                )
            return result

        if self.context.mode is RunMode.CONFIGTEST:
            with self._open_command_log() as handle:
                if cwd is not None and username is None:
                    handle.write(f"cd {shell_join([str(cwd)])}\n")
                if env is not None and username is None:
                    logged_env_prefix = " ".join(
                        shell_join([f"{key}={value}"]) for key, value in sorted(env.items())
                    )
                    handle.write(f"env {logged_env_prefix} ")
                handle.write(f"{command_text}\n")
            if reporter is not None and started_at is not None:
                reporter.command_finished(command_text, started_at, 0)
            return CommandResult(argv=effective_command, returncode=0)

        if reporter is not None and started_at is not None:
            reporter.command_finished(command_text, started_at, 0)
        return CommandResult(argv=effective_command, returncode=0)

    def note(self, text: str) -> None:
        """Show a step that `deploy` performs itself, without an external command."""
        if self.context.reporter is not None:
            print(f"verbose: {text}")
        if self.context.mode is RunMode.CONFIGTEST:
            with self._open_command_log() as handle:
                handle.write(f"# deploy itself: {text}\n")

    def _open_command_log(self) -> TextIO:
        log_path = self.context.command_log_path()
        assert log_path is not None
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if not log_path.exists():
            log_path.write_text("#!/bin/sh\nset -eu\n\n", encoding="utf-8")
        return log_path.open("a", encoding="utf-8")

    def follow(self, commands: Sequence[Sequence[str]]) -> None:
        """Run commands side by side until one ends or the operator presses Ctrl-C.

        No command outlives this call. Ctrl-C is the normal way to stop, not an error.
        """
        if self.context.mode is not RunMode.LIVE:
            for command in commands:
                self.run(command)
            return

        reporter = self.context.reporter
        processes: list[subprocess.Popen[bytes]] = []
        started: list[tuple[str, float]] = []
        try:
            for command in commands:
                command_text = shell_join(command)
                if reporter is not None:
                    started.append((command_text, reporter.command_started(command_text)))
                try:
                    processes.append(subprocess.Popen(tuple(command)))
                except OSError as exc:
                    raise CommandExecutionError(
                        f"could not start command: {command_text}: {exc.strerror}"
                    ) from exc
            while all(process.poll() is None for process in processes):
                time.sleep(FOLLOW_POLL_SECONDS)
            for command, process in zip(commands, processes, strict=True):
                if process.returncode:
                    raise CommandExecutionError(
                        f"command failed with exit code {process.returncode}: {shell_join(command)}"
                    )
        except KeyboardInterrupt:
            pass
        finally:
            _stop_processes(processes)
            if reporter is not None:
                # A command that could not be started has no process to report.
                for (command_text, started_at), process in zip(started, processes, strict=False):
                    reporter.command_finished(command_text, started_at, process.returncode)


@contextmanager
def _output_target(capture: bool, path: Path | None) -> Generator[int | None]:
    if path is None:
        yield subprocess.PIPE if capture else None
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        yield fd
    finally:
        os.close(fd)


def _run_limited(
    command: tuple[str, ...], cwd: Path | None, env: dict[str, str] | None, limit: OutputLimit
) -> subprocess.CompletedProcess[str]:
    deadline = time.monotonic() + limit.seconds
    output = bytearray()
    process = subprocess.Popen(
        command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE
    )
    assert process.stdout is not None
    try:
        while True:
            remaining = max(0.0, deadline - time.monotonic())
            if not select.select([process.stdout], [], [], remaining)[0]:
                raise OutputLimitError(f"no complete answer within {limit.seconds:g} seconds")
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                break
            output += chunk
            if len(output) > limit.size:
                raise OutputLimitError(f"more than {limit.size} bytes")
        try:
            returncode = process.wait(max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise OutputLimitError(f"still running after {limit.seconds:g} seconds") from None
    finally:
        process.stdout.close()
        _stop_processes([process])
    return subprocess.CompletedProcess(
        command, returncode, output.decode("utf-8", errors="surrogateescape")
    )


def _stop_processes(processes: Sequence[subprocess.Popen[bytes]]) -> None:
    # A second Ctrl-C must not interrupt the cleanup and leave a process behind.
    previous_handler = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        for process in processes:
            process.terminate()
        deadline = time.monotonic() + FOLLOW_STOP_SECONDS
        for process in processes:
            try:
                process.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    finally:
        signal.signal(signal.SIGINT, previous_handler)
