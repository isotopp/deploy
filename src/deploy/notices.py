"""Tell people that Apache needs their attention, until a restart has succeeded.

The notice is kept in a directory that only root can change. Everybody may read the message of
the day, so it has the name of the site and the next step, but nothing that Apache said.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from socket import getfqdn

from .credentials import hide_credentials
from .errors import ApacheBusyError
from .output import printable
from .saved_files import replace_file

STATE_DIRECTORY = Path("/var/lib/deploy")
MOTD_FILE = Path("/etc/motd.d/deploy-action-needed")
SENDMAIL_PLACES = "/usr/sbin:/usr/lib:/usr/local/sbin"
SEND_SECONDS = 30
LOCK_SECONDS = 300
MAX_FILE_SIZE = 200_000
MAX_ERROR_LINES = 20
MAX_LINE_LENGTH = 400

# Apache says the first at each start without a ServerName, and the second at each good start.
HARMLESS = ("AH00558", "Server configured, listening on")
HEADLINE = "ACTION NEEDED"
UP, DOWN, UNKNOWN = "up", "down", "unknown"


class NoticeError(Exception):
    """Raised inside this module if the directory for notices cannot be used."""


@dataclass(frozen=True)
class Incident:
    """One problem with Apache that a person has to solve."""

    command: str
    # None if the command was about the shared configuration.
    site: str | None
    # Whether Apache runs now: UP, DOWN or UNKNOWN.
    sites: str
    situation: str
    next_step: str
    apache_error: str = ""
    # What else the operator has to know, such as an account that is left.
    remarks: tuple[str, ...] = ()
    # The configuration had the problem before the command.
    broken_before: bool = False
    # Empty if nothing keeps the notice, because deploy does not run as root.
    since: str = ""

    def headline(self) -> str:
        if self.sites == DOWN:
            return f"{HEADLINE}: ALL SITES ON THIS SERVER ARE DOWN."
        subject = "the shared Apache configuration" if self.site is None else f"site {self.site}"
        state = {
            UP: "The other sites are online." if self.site else "The sites are online.",
            UNKNOWN: "deploy does not know whether the other sites are online.",
        }[self.sites]
        return f"{HEADLINE} for {subject}. {state}"

    def text(self) -> str:
        lines = [self.headline()]
        if self.sites == DOWN and self.site is not None:
            lines.append(f"This happened with site {self.site}.")
        lines += [self.situation, *self.remarks]
        if self.apache_error:
            lines += ["Apache's error:", self.apache_error]
        lines.append(f"Next step: {self.next_step}")
        if self.since:
            lines.append(
                f"Every deploy command repeats this notice of {self.since}, until a deploy "
                "command has restarted Apache successfully."
            )
        return "\n".join(lines)

    def public_text(self) -> str:
        lines = [self.headline()]
        if self.sites == DOWN and self.site is not None:
            lines.append(f"This happened with site {self.site}.")
        lines.append(f"Next step: {self.next_step}")
        lines.append("As root, 'deploy show projects' shows what Apache says.")
        return "\n".join(lines)

    def details(self) -> dict[str, object]:
        """What a script gets in its JSON document."""
        return {
            "site": self.site,
            "apache_running": {UP: True, DOWN: False}.get(self.sites),
            "broken_before": self.broken_before,
            "apache_error": self.apache_error,
            "next_step": self.next_step,
        }


def clean_error(text: str) -> str:
    """Make output of Apache safe to show. The indentation tells it from lines of deploy."""
    lines = [printable(line) for line in text.splitlines() if line.strip()]
    lines = [line for line in lines if not any(words in line for words in HARMLESS)]
    lines = list(dict.fromkeys(lines))[-MAX_ERROR_LINES:]
    return "\n".join(f"  {hide_credentials(line[:MAX_LINE_LENGTH])}" for line in lines)


def warn(text: str) -> None:
    with suppress(OSError):
        print(f"warning: {text}", file=sys.stderr, flush=True)


class NoticeBoard:
    """The notice of this server. Only root has one; for others nothing here has an effect."""

    def __init__(self) -> None:
        self.incident_file = STATE_DIRECTORY / "incident.json"
        self.running_file = STATE_DIRECTORY / "running.json"
        self._lock: int | None = None

    # While a command changes Apache's configuration ------------------------------------------

    def begin(self, command: str, site: str | None) -> None:
        """Wait for other deploy commands, and note that this one is at work.

        The kernel gives the lock back if deploy is killed. The note stays then, and the next
        command finds it.
        """
        if os.geteuid() != 0:
            return
        try:
            _prepare_directory()
            self._lock = os.open(
                STATE_DIRECTORY / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
            )
            self._wait_for_lock()
            killed = self._killed_command()
            if killed is not None:
                self.raise_incident(killed)
            # Not asdict of an incident: at this point nothing is wrong.
            _write_private(self.running_file, {"command": command, "site": site})
        except (OSError, NoticeError) as exc:
            warn(f"deploy cannot note that it is at work: {exc}")

    def _wait_for_lock(self) -> None:
        assert self._lock is not None
        deadline = time.monotonic() + LOCK_SECONDS
        told = False
        while not _try_lock(self._lock):
            if not told:
                warn("another deploy command is changing Apache; waiting until it has finished")
                told = True
            if time.monotonic() > deadline:
                raise ApacheBusyError(
                    "another deploy command has been changing Apache for "
                    f"{LOCK_SECONDS // 60} minutes. Look for it with 'pgrep -af deploy'. When it "
                    "has finished, run this command again"
                )
            time.sleep(0.2)

    def nothing_to_put_in_order(self) -> None:
        """Apache runs with complete files, so the end of deploy would do no harm now.

        The lock stays until `end`.
        """
        if os.geteuid() != 0:
            return
        try:
            self.running_file.unlink(missing_ok=True)
        except OSError as exc:
            warn(f"deploy cannot remove {self.running_file}: {exc.strerror}")

    def end(self) -> None:
        if os.geteuid() != 0:
            return
        try:
            # Without the lock, the note belongs to another command.
            if self._lock is not None and _try_lock(self._lock):
                self.running_file.unlink(missing_ok=True)
        except OSError as exc:
            warn(f"deploy cannot remove {self.running_file}: {exc.strerror}")
        finally:
            if self._lock is not None:
                os.close(self._lock)
                self._lock = None

    # The notice itself -----------------------------------------------------------------------

    def raise_incident(self, incident: Incident) -> Incident:
        """Keep the notice and tell everybody. A failure here never stops a rollback."""
        if os.geteuid() != 0:
            return incident
        incident = replace(incident, since=f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC")
        previous = self._load()
        known = previous is not None and (previous.site, previous.sites) == (
            incident.site, incident.sites,
        )  # fmt: skip
        try:
            _prepare_directory()
            _write_private(self.incident_file, asdict(incident))
        except (OSError, NoticeError) as exc:
            warn(f"deploy cannot keep this notice for later: {exc}")
        try:
            MOTD_FILE.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            replace_file(MOTD_FILE, f"{incident.public_text()}\n".encode(), 0o644)
        except OSError as exc:
            warn(f"deploy cannot write the message of the day {MOTD_FILE}: {exc.strerror}")
        _send(["logger", "--tag", "deploy", "--priority", "user.err"], incident.text().encode(),
              "the system log")  # fmt: skip
        # One mail is enough while the same problem lasts.
        if not known:
            _send_mail(incident)
        return incident

    def clear(self) -> None:
        """Apache has loaded the configuration, so the problem is solved."""
        if os.geteuid() != 0:
            return
        for path in (self.incident_file, MOTD_FILE):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                warn(f"deploy cannot remove the old notice {path}: {exc.strerror}")

    def open_notice(self) -> str | None:
        """Return what still needs attention, as far as this user may know it."""
        if os.geteuid() != 0:
            content = _read_file(MOTD_FILE)
            if content is None:
                return None
            lines = content.decode("utf-8", errors="replace").splitlines()
            return "\n".join(printable(line) for line in lines)
        try:
            incident = self._killed_command() or self._load()
        except OSError as exc:
            warn(f"deploy cannot read its notices in {STATE_DIRECTORY}: {exc.strerror}")
            return None
        return incident.text() if incident is not None else None

    def _load(self) -> Incident | None:
        record = _read_record(self.incident_file)
        if record is None:
            return None
        site, remarks = record.get("site"), record.get("remarks")
        words = {
            key: str(record.get(key, ""))
            for key in ("command", "situation", "next_step", "apache_error", "since")
        }
        return Incident(
            **words,
            site=site if isinstance(site, str) else None,
            sites=DOWN if record.get("sites") == DOWN else UP if record.get("sites") == UP
            else UNKNOWN,
            remarks=tuple(map(str, remarks)) if isinstance(remarks, list) else (),
            broken_before=record.get("broken_before") is True,
        )  # fmt: skip

    def _killed_command(self) -> Incident | None:
        """Find a command that ended without putting Apache in order, as after `kill -9`."""
        record = _read_record(self.running_file)
        if record is None:
            return None
        if self._lock is None:
            try:
                fd = os.open(STATE_DIRECTORY / "lock", os.O_RDWR | os.O_NOFOLLOW)
            except FileNotFoundError:
                return None
            try:
                if not _try_lock(fd):
                    return None  # It is still at work.
            finally:
                os.close(fd)
            # It may have finished between the two steps.
            if not self.running_file.exists():
                return None
        command = printable(str(record.get("command")))
        site = record.get("site")
        return Incident(
            command=command,
            site=printable(site) if isinstance(site, str) else None,
            sites=UNKNOWN,
            situation=(
                f"'deploy {command}' was killed while it changed Apache's configuration. Some "
                "files may be new and others old, and Apache may be down."
            ),
            next_step=(
                "run 'apachectl configtest' and correct what it names. When it prints "
                "'Syntax OK', run 'systemctl restart httpd.service'. Then run "
                f"'deploy {command}' again."
            ),
            since="an earlier command",
        )


def _prepare_directory() -> None:
    STATE_DIRECTORY.mkdir(mode=0o755, parents=True, exist_ok=True)
    info = STATE_DIRECTORY.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise NoticeError(f"{STATE_DIRECTORY} must be a directory that only root can change")


def _try_lock(fd: int) -> bool:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _write_private(path: Path, record: dict[str, object]) -> None:
    replace_file(path, json.dumps(record, indent=2).encode(), 0o600)


def _read_file(path: Path) -> bytes | None:
    try:
        # Without O_NONBLOCK, a pipe at this path would block forever.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with open(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return handle.read(MAX_FILE_SIZE)


def _read_record(path: Path) -> dict[str, object] | None:
    if not os.path.lexists(path):
        return None
    content = _read_file(path)
    try:
        record = json.loads(content or b"")
    except (ValueError, RecursionError):
        record = None
    if not isinstance(record, dict):
        warn(f"{path} is damaged. Remove it when Apache works")
        return None
    return record


def _send_mail(incident: Incident) -> None:
    program = shutil.which("sendmail") or shutil.which("sendmail", path=SENDMAIL_PLACES)
    if program is None:
        return
    host = printable(getfqdn())
    subject = "all sites are down" if incident.sites == DOWN else (
        f"site {incident.site}" if incident.site else "Apache configuration"
    )  # fmt: skip
    message = EmailMessage()
    message["To"] = "root"
    message["Subject"] = f"{HEADLINE} on {host}: {subject}"
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(incident.text() + "\n")
    # The address is fixed. The operator can forward mail to root in /etc/aliases.
    _send([program, "-i", "root"], message.as_bytes(), "a mail to root")


def _send(command: Sequence[str], text: bytes, what: str) -> None:
    try:
        result = subprocess.run(
            command, input=text, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=SEND_SECONDS, check=False, start_new_session=True,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as exc:
        reason = "it took too long" if isinstance(exc, subprocess.TimeoutExpired) else exc.strerror
        warn(f"this notice did not reach {what}: {reason}")
        return
    if result.returncode != 0:
        said = printable(result.stdout.decode("utf-8", errors="replace").strip()[:200])
        warn(f"this notice did not reach {what}: {command[0]} failed ({said})")
