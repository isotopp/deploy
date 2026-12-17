from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .errors import CommandExecutionError
from .runtime import ExecutionContext, RunMode, shell_join

FOLLOW_POLL_SECONDS = 0.1
FOLLOW_STOP_SECONDS = 2.0


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int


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
    ) -> CommandResult:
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
        if reporter is not None:
            started_at = reporter.command_started(command_text)
        if self.context.mode is RunMode.LIVE:
            subprocess_env = None
            if effective_env is not None:
                subprocess_env = os.environ.copy()
                subprocess_env.update(effective_env)
            completed = subprocess.run(
                effective_command,
                cwd=effective_cwd,
                check=False,
                env=subprocess_env,
            )
            result = CommandResult(argv=effective_command, returncode=completed.returncode)
            if reporter is not None and started_at is not None:
                reporter.command_finished(command_text, started_at, completed.returncode)
            if check and completed.returncode != 0:
                joined_command = shell_join(effective_command)
                raise CommandExecutionError(
                    f"command failed with exit code {completed.returncode}: {joined_command}"
                )
            return result

        if self.context.mode is RunMode.CONFIGTEST:
            log_path = self.context.command_log_path()
            assert log_path is not None
            log_path.parent.mkdir(parents=True, exist_ok=True)
            if not log_path.exists():
                log_path.write_text("#!/bin/sh\nset -eu\n\n", encoding="utf-8")
            with log_path.open("a", encoding="utf-8") as handle:
                if cwd is not None and username is None:
                    handle.write(f"cd {shell_join([str(cwd)])}\n")
                if env is not None and username is None:
                    logged_env_prefix = " ".join(
                        shell_join([f"{key}={value}"]) for key, value in sorted(env.items())
                    )
                    handle.write(f"env {logged_env_prefix} ")
                handle.write(f"{shell_join(effective_command)}\n")
            if reporter is not None and started_at is not None:
                reporter.command_finished(command_text, started_at, 0)
            return CommandResult(argv=effective_command, returncode=0)

        if reporter is not None and started_at is not None:
            reporter.command_finished(command_text, started_at, 0)
        return CommandResult(argv=effective_command, returncode=0)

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
