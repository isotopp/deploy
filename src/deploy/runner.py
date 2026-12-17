from __future__ import annotations

import os
import select
import subprocess
import sys
import threading
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from .credentials import HIDDEN, hide_credentials
from .errors import CommandExecutionError, MissingProgramError, OutputLimitError
from .output import escape_controls
from .runtime import ExecutionContext, RunMode, shell_join
from .signals import ignore_ctrl_c

FOLLOW_POLL_SECONDS = 0.1
FOLLOW_STOP_SECONDS = 2.0
ERROR_OUTPUT_STOP_SECONDS = 2.0
STDERR = 2
# What shells, sudo and env report if they cannot start a program.
NOT_EXECUTABLE = 126
NOT_FOUND = 127
# The Fedora packages of programs that a server may lack.
PACKAGES = {
    "apachectl": "httpd", "git": "git", "go": "golang", "journalctl": "systemd", "sudo": "sudo",
    "systemctl": "systemd", "tar": "tar", "uv": "uv",
}  # fmt: skip


@dataclass(frozen=True)
class CommandResult:
    # As shown to the operator: passwords and tokens in addresses are hidden.
    argv: tuple[str, ...]
    returncode: int
    # Set only when the command really ran and its output was captured.
    stdout: str | None = None

    def forced_warnings(self) -> list[str]:
        """Report a failed command that --force went on after."""
        if self.returncode == 0:
            return []
        return [f"forced cleanup command failed ({self.returncode}): {shell_join(self.argv)}"]


@dataclass(frozen=True)
class OutputLimit:
    """How much a command may write, and how long it may run."""

    size: int
    seconds: float
    # Capture standard error as well, and keep Ctrl-C and a lost terminal away from the command.
    whole: bool = False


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
        hide_in_errors: bool = False,
    ) -> CommandResult:
        """Run a command, or only show it outside live mode.

        `stdout_path` names a new file for the output. It is opened by `deploy` itself,
        not by `username`. `limit` captures the output and raises OutputLimitError when the
        command exceeds it, whatever the command does. Captured bytes that are not UTF-8
        become surrogates. `hide_in_errors` passes the command's standard error through a
        filter that hides passwords and tokens in addresses.
        """
        command = tuple(argv)
        shown = _without_credentials(command)
        effective_command = command
        shown_command = shown
        effective_env = env
        effective_cwd = cwd
        if username is not None:
            effective_command = _as_user(username, command, cwd=cwd, env=env)
            shown_command = _as_user(username, shown, cwd=cwd, env=env)
            effective_env = None
            effective_cwd = None
        reporter = self.context.reporter
        started_at: float | None = None
        command_text = shell_join(shown_command)
        shown_text = escape_controls(command_text)
        if stdout_path is not None:
            command_text += f" > {shell_join([str(stdout_path)])}"
        logged_command = command_text
        # A site chooses its updater.
        command_text = escape_controls(command_text)
        if reporter is not None:
            started_at = reporter.command_started(command_text)
        if self.context.mode is RunMode.LIVE:
            subprocess_env = None
            if effective_env is not None:
                subprocess_env = os.environ.copy()
                subprocess_env.update(effective_env)
            if limit is not None:
                with _explain_start(effective_command, command_text):
                    completed = _run_limited(
                        effective_command, effective_cwd, subprocess_env, limit
                    )
            else:
                with (
                    self._output_target(capture, stdout_path) as stdout,
                    _error_target(hide_in_errors) as stderr,
                    _explain_start(effective_command, command_text),
                ):
                    completed = subprocess.run(
                        effective_command,
                        cwd=effective_cwd,
                        check=False,
                        env=subprocess_env,
                        stdout=stdout,
                        stderr=stderr,
                        encoding="utf-8",
                        errors="surrogateescape",
                    )
            result = CommandResult(
                argv=shown_command,
                returncode=completed.returncode,
                stdout=completed.stdout,
            )
            if reporter is not None and started_at is not None:
                reporter.command_finished(command_text, started_at, completed.returncode)
            if check and completed.returncode != 0:
                raise _failure(completed.returncode, command[0], shown_text)
            return result

        if self.context.mode is RunMode.CONFIGTEST:
            with self._open_command_log() as handle:
                if shown != command:
                    handle.write(
                        "# The next command does not work as it is: "
                        f"{HIDDEN} stands for a password or token.\n"
                    )
                if cwd is not None and username is None:
                    handle.write(f"cd {shell_join([str(cwd)])}\n")
                if env is not None and username is None:
                    logged_env_prefix = " ".join(
                        shell_join([f"{key}={value}"]) for key, value in sorted(env.items())
                    )
                    handle.write(f"env {logged_env_prefix} ")
                handle.write(f"{logged_command}\n")
            if reporter is not None and started_at is not None:
                reporter.command_finished(command_text, started_at, 0)
            return CommandResult(argv=shown_command, returncode=0)

        if reporter is not None and started_at is not None:
            reporter.command_finished(command_text, started_at, 0)
        return CommandResult(argv=shown_command, returncode=0)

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

    @contextmanager
    def _output_target(self, capture: bool, path: Path | None) -> Generator[int | None]:
        if path is None:
            shown = STDERR if self.context.json_output else None
            yield subprocess.PIPE if capture else shown
            return
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            yield fd
        finally:
            os.close(fd)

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
                with (
                    self._output_target(False, None) as stdout,
                    _explain_start(command, command_text),
                ):
                    processes.append(subprocess.Popen(tuple(command), stdout=stdout))
            while all(process.poll() is None for process in processes):
                time.sleep(FOLLOW_POLL_SECONDS)
            for command, process in zip(commands, processes, strict=True):
                if process.returncode:
                    raise _failure(process.returncode, command[0], shell_join(command))
        except KeyboardInterrupt:
            pass
        finally:
            _stop_processes(processes)
            if reporter is not None:
                # A command that could not be started has no process to report.
                for (command_text, started_at), process in zip(started, processes, strict=False):
                    reporter.command_finished(command_text, started_at, process.returncode)


@contextmanager
def _explain_start(command: Sequence[str], command_text: str) -> Generator[None]:
    try:
        yield
    except OSError as exc:
        problem = f"could not start command: {command_text}"
        if isinstance(exc, FileNotFoundError):
            raise MissingProgramError(
                f"{problem}: the program {command[0]} was not found.{_install_hint(command[0])}"
            ) from exc
        raise CommandExecutionError(f"{problem}: {exc.strerror}") from exc


def _failure(returncode: int, program: str, command_text: str) -> CommandExecutionError:
    message = f"command failed with exit code {returncode}: {command_text}"
    if returncode == NOT_FOUND:
        missing = MissingProgramError(message)
        missing.add_note(
            "This exit code means that a program was not found. The messages above name it."
            f"{_install_hint(program)}"
        )
        return missing
    error = CommandExecutionError(message)
    error.add_note("The command's own messages are above. They usually say why.")
    if returncode == NOT_EXECUTABLE:
        error.add_note(
            "This exit code often means that the user of the command may not run the program, "
            "for example because it is installed below /root."
        )
    return error


def _install_hint(program: str) -> str:
    package = PACKAGES.get(Path(program).name)
    return f" On Fedora, 'dnf install {package}' installs it." if package is not None else ""


def _without_credentials(argv: Sequence[str]) -> tuple[str, ...]:
    return tuple(hide_credentials(part) for part in argv)


def _as_user(
    username: str, command: tuple[str, ...], *, cwd: Path | None, env: dict[str, str] | None
) -> tuple[str, ...]:
    if cwd is not None:
        script = f"cd {shell_join([str(cwd)])} && exec {shell_join(command)}"
        command = ("sh", "-lc", script)
    env_prefix: tuple[str, ...] = ()
    if env is not None:
        env_prefix = ("env", *(f"{key}={value}" for key, value in sorted(env.items())))
    return ("sudo", "-u", username, "--", *env_prefix, *command)


@contextmanager
def _error_target(hide: bool) -> Generator[int | None]:
    if not hide:
        yield None
        return
    reader, writer = os.pipe()
    copier = threading.Thread(target=_copy_errors, args=(reader,), daemon=True)
    copier.start()
    try:
        yield writer
    finally:
        os.close(writer)
        # Not forever: a helper that the command left running may keep the pipe open.
        copier.join(ERROR_OUTPUT_STOP_SECONDS)


def _copy_errors(reader: int) -> None:
    with open(reader, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            print(hide_credentials(line), end="", file=sys.stderr, flush=True)


def _run_limited(
    command: tuple[str, ...], cwd: Path | None, env: dict[str, str] | None, limit: OutputLimit
) -> subprocess.CompletedProcess[str]:
    deadline = time.monotonic() + limit.seconds
    output = bytearray()
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if limit.whole else None,
        start_new_session=limit.whole,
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
    with ignore_ctrl_c():
        for process in processes:
            process.terminate()
        deadline = time.monotonic() + FOLLOW_STOP_SECONDS
        for process in processes:
            try:
                process.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
