"""Turn an exception into words for the operator, or into JSON for a script."""

from __future__ import annotations

import errno
import json
import os
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path

from .credentials import hide_credentials
from .errors import ApacheConfigError, CommandExecutionError, DeployError
from .output import escape_controls
from .signals import Interruption

ISSUES = "https://github.com/isotopp/deploy/issues"
NOT_UNDONE = "What deploy did before this error was not undone."
RESTORED = (
    "deploy has put the project record and the files of Apache back as they were, and did not "
    "stop or restart Apache."
)
_PACKAGE = Path(__file__).parent
# The calls nearest to a bug. More would be a wall of text.
_BUG_FRAMES = 4


@dataclass(frozen=True)
class ErrorReport:
    """What is wrong. Every field is free of credentials."""

    # Scripts rely on this name.
    type: str
    message: str
    # What to know or to do besides, one line each.
    notes: tuple[str, ...] = ()
    # For scripts: what Apache said and whether it runs.
    apache: dict[str, object] | None = None


def describe_error(error: BaseException, *, changing: bool) -> ErrorReport:
    """Explain an error. `changing` means that the command may have changed the server.

    An exception can bring lines of its own, see `BaseException.add_note`.
    """
    notes: list[str] = list(getattr(error, "__notes__", ()))
    if isinstance(error, DeployError):
        kind, message = error.error_type, str(error)
        # The others are refusals, or say themselves what is left.
        unfinished = isinstance(error, CommandExecutionError)
    elif isinstance(error, OSError):
        kind, message = "file", _explain_os_error(error)
        unfinished = True
    elif isinstance(error, KeyboardInterrupt):
        kind, message = "interrupted", str(error) or "stopped by Ctrl-C"
        unfinished = not (isinstance(error, Interruption) and error.explained)
    else:
        kind = "internal"
        message = f"this is a bug in deploy: {type(error).__name__}: {error}"
        notes.append(f"It happened in {_place(error)}.")
        notes.append(
            f"Please report it at {ISSUES} with these lines. "
            "--verbose before the command shows more."
        )
        unfinished = True
    # First, so that the last line is what an exception brought, such as the next step.
    if RESTORED in notes:
        notes.remove(RESTORED)
        notes.insert(0, RESTORED)
    elif changing and unfinished:
        notes.insert(0, NOT_UNDONE)
    apache = None
    if isinstance(error, ApacheConfigError):
        # Last, because a person has to act.
        notes.append(error.notice)
        apache = error.details
    return ErrorReport(
        kind, _for_terminal(message), tuple(_for_terminal(note) for note in notes), apache
    )


def _for_terminal(text: str) -> str:
    """Hide credentials. Names of files can be chosen by a site, so escape control characters."""
    return "\n".join(escape_controls(line) for line in hide_credentials(text).split("\n"))


def print_error(
    report: ErrorReport,
    error: BaseException | None = None,
    *,
    json_output: bool,
    mode: str | None,
) -> None:
    """Print a report to stderr, after the traceback of `error` if there is one.

    With `json_output`, stdout gets the report too, as its only document.
    """
    lines = [f"error: {report.message}", *report.notes]
    if error is not None:
        # This includes the causes of the error and their messages.
        lines.insert(0, _for_terminal("".join(traceback.format_exception(error))).rstrip())
    _print_if_possible("\n".join(lines), sys.stderr)
    if json_output:
        print_error_document(report, mode=mode)


def print_error_document(report: ErrorReport, *, mode: str | None) -> None:
    error: dict[str, object] = {
        "type": report.type, "message": report.message, "notes": report.notes,
    }  # fmt: skip
    if report.apache is not None:
        error["apache"] = report.apache
    document = {"error": error, "mode": mode}
    _print_if_possible(json.dumps(document, indent=2, sort_keys=True), sys.stdout)


def _print_if_possible(text: str, stream) -> None:
    try:
        print(text, file=stream, flush=True)
    except OSError:
        pass  # Nobody reads this stream any more. The exit status still tells.


def _place(error: BaseException) -> str:
    frames = [
        f"{Path(frame.filename).name}:{frame.lineno}"
        for frame in traceback.extract_tb(error.__traceback__)
        if Path(frame.filename).is_relative_to(_PACKAGE)
    ]
    return " > ".join(frames[-_BUG_FRAMES:]) or "an unknown place"


def _explain_os_error(error: OSError) -> str:
    """Say which file is meant and what to do, as far as `deploy` can know it."""
    if error.filename is None:
        if error.errno == errno.ENOENT and not _current_directory_exists():
            return (
                "the current directory no longer exists. Change to another one, for example "
                "with 'cd', and try again."
            )
        subject = "a file or connection"
    else:
        subject = os.fsdecode(error.filename) if not isinstance(error.filename, int) else "a file"
    if error.errno == errno.ENOENT:
        if subject.startswith("/etc/httpd/"):
            return f"{subject} does not exist. It belongs to Apache. Is Apache installed?"
        return f"{subject} does not exist. Check the path."
    if error.errno in (errno.EACCES, errno.EPERM):
        if os.geteuid() != 0:
            return (
                f"you are not allowed to use {subject}. Become root, for example with 'sudo -i', "
                "and try again."
            )
        return (
            f"not even root is allowed to use {subject}. 'lsattr' shows whether the file is "
            "locked, and 'ausearch -m avc' whether SELinux forbids it."
        )
    if error.errno == errno.EROFS:
        return (
            f"{subject} cannot be written, because its file system is read-only. Linux does "
            "this after a disk error, among other reasons. 'dmesg' may show it."
        )
    if error.errno in (errno.ENOSPC, errno.EDQUOT):
        return (
            f"{subject} cannot be written, because the disk is full. 'df -h' shows how full "
            "each disk is. Make room first."
        )
    if error.errno == errno.EISDIR:
        return f"{subject} is a directory, but deploy needs a file there."
    if error.errno == errno.ENOTDIR:
        return f"{subject} cannot be used, because a part of this path is not a directory."
    if error.errno == errno.EEXIST:
        return f"{subject} already exists and is not what deploy needs there."
    return f"cannot use {subject}: {error.strerror or error}."


def _current_directory_exists() -> bool:
    try:
        os.getcwd()
    except FileNotFoundError:
        return False
    return True
