"""Tell people what is wrong with Apache, until each problem is solved.

The notices are kept in a directory that only root can change. Everybody may read the message of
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
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from socket import getfqdn

from .credentials import hide_credentials
from .output import printable
from .saved_files import replace_file

STATE_DIRECTORY = Path("/var/lib/deploy")
# See command_lock.py.
SERVER_LOCK = STATE_DIRECTORY / "lock"
MOTD_FILE = Path("/etc/motd.d/deploy-action-needed")
SENDMAIL_PLACES = "/usr/sbin:/usr/lib:/usr/local/sbin"
SEND_SECONDS = 30
MAX_FILE_SIZE = 200_000
MAX_ERROR_LINES = 20
MAX_LINE_LENGTH = 400

# Apache says the first at each start without a ServerName, and the second at each good start.
HARMLESS = ("AH00558", "Server configured, listening on")
HEADLINE = "ACTION NEEDED"
# In front of another step, if Apache is down but its files are in order.
START_FIRST = "run 'systemctl start httpd.service' to bring the sites online. Then "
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
    # Apache as a whole has the problem. If it starts, with whatever command, that is solved.
    about_apache: bool = False
    # The project record of the site.
    record: str = ""
    # Empty if nothing keeps the notice, because deploy does not run as root.
    since: str = ""

    @property
    def slot(self) -> tuple[bool, str | None]:
        """Two incidents with the same slot are solved by the same thing. The newer one counts."""
        return self.about_apache, None if self.about_apache else self.site

    def ends_with_any_start(self) -> bool:
        """A site that does not exist, as after a failed `create`, has nothing left to correct."""
        return self.about_apache or (self.site is not None and not os.path.lexists(self.record))

    def _solved_when(self) -> str:
        if self.ends_with_any_start():
            return "a deploy command has restarted Apache successfully"
        if self.site is None:
            return "'deploy bootstrap-apache' has succeeded"
        return f"a deploy command for site {self.site} has restarted Apache successfully"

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
                f"Every deploy command repeats this notice of {self.since}, until "
                f"{self._solved_when()}."
            )
        return "\n".join(lines)

    def public_text(self) -> str:
        lines = [self.headline()]
        if self.sites == DOWN and self.site is not None:
            lines.append(f"This happened with site {self.site}.")
        lines.append(f"Next step: {self.next_step}")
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
    """The notices of this server. Only root has them; for others nothing here has an effect."""

    def __init__(self) -> None:
        self.incident_file = STATE_DIRECTORY / "incident.json"
        self.running_file = STATE_DIRECTORY / "running.json"
        self._at_work = False

    # While a command changes Apache's configuration ------------------------------------------

    def begin(self, command: str, site: str | None, record: str) -> None:
        """Note that a command is at work. If deploy is killed, the next command finds the note.

        The command must have the lock of the server. See command_lock.py.
        """
        if os.geteuid() != 0:
            return
        self._at_work = True
        try:
            prepare_directory()
            # Not asdict of an incident: at this point nothing is wrong.
            _write_private(self.running_file, {"command": command, "site": site, "record": record})
        except (OSError, NoticeError) as exc:
            warn(f"deploy cannot note that it is at work: {exc}")

    def end(self) -> None:
        """Apache runs with complete files, so from now on the end of deploy would do no harm."""
        if not self._at_work:
            return
        self._at_work = False
        self._forget_command()

    def report_killed_command(self) -> None:
        """Make a notice of the note of a killed command. This needs the lock of the server."""
        killed = self._read_note()
        if killed is not None:
            self.raise_incident(killed)
            self._forget_command()

    def _forget_command(self) -> None:
        try:
            self.running_file.unlink(missing_ok=True)
        except OSError as exc:
            warn(f"deploy cannot remove {self.running_file}: {exc.strerror}")

    # The notices themselves ------------------------------------------------------------------

    def raise_incident(self, incident: Incident) -> Incident:
        """Keep the notice and tell everybody. A failure here never stops a rollback."""
        if os.geteuid() != 0:
            return incident
        incident = replace(incident, since=f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC")
        previous = self._load()
        known = any(
            (old.slot, old.sites) == (incident.slot, incident.sites) for old in previous
        )
        self._keep(_with(previous, incident))
        _send(["logger", "--tag", "deploy", "--priority", "user.err"], incident.text().encode(),
              "the system log")  # fmt: skip
        # One mail is enough while the same problem lasts.
        if not known:
            _send_mail(incident)
        return incident

    def apache_started(self) -> None:
        """Apache has loaded the whole configuration. So remove the notices that this settles."""
        self._remove(Incident.ends_with_any_start, apache_runs=True)

    def succeeded(self, site: str | None) -> None:
        """A command for `site`, or for the shared configuration, has done what it should."""
        self._remove(lambda incident: incident.slot == (False, site))

    def _remove(self, solved: Callable[[Incident], bool], *, apache_runs: bool = False) -> None:
        if os.geteuid() != 0:
            return
        left = [incident for incident in self._load() if not solved(incident)]
        if apache_runs:
            left = [
                replace(
                    incident, sites=UP, next_step=incident.next_step.removeprefix(START_FIRST)
                )
                for incident in left
            ]
        self._keep(left)

    def _keep(self, incidents: list[Incident]) -> None:
        if not incidents:
            for path in (self.incident_file, MOTD_FILE):
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    warn(f"deploy cannot remove the old notice {path}: {exc.strerror}")
            return
        try:
            prepare_directory()
            _write_private(
                self.incident_file, {"notices": [asdict(incident) for incident in incidents]}
            )
        except (OSError, NoticeError) as exc:
            warn(f"deploy cannot keep this notice for later: {exc}")
        texts = [incident.public_text() for incident in incidents]
        texts.append("As root, 'deploy show projects' shows what Apache says.\n")
        try:
            MOTD_FILE.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            replace_file(MOTD_FILE, "\n".join(texts).encode(), 0o644)
        except OSError as exc:
            warn(f"deploy cannot write the message of the day {MOTD_FILE}: {exc.strerror}")

    def open_notices(self) -> list[str]:
        """Return what still needs attention, as far as this user may know it."""
        if os.geteuid() != 0:
            content = _read_file(MOTD_FILE)
            if content is None:
                return []
            lines = content.decode("utf-8", errors="replace").splitlines()
            return ["\n".join(printable(line) for line in lines)]
        try:
            incidents = self._load()
            killed = self._read_note()
            if killed is not None and self._has_ended():
                incidents = _with(incidents, killed)
        except OSError as exc:
            warn(f"deploy cannot read its notices in {STATE_DIRECTORY}: {exc.strerror}")
            return []
        return [incident.text() for incident in incidents]

    def _load(self) -> list[Incident]:
        record = _read_record(self.incident_file)
        notices = record.get("notices") if record is not None else None
        if not isinstance(notices, list):
            return []
        return [_incident(notice) for notice in notices if isinstance(notice, dict)]

    def _has_ended(self) -> bool:
        """Whether the command that wrote the note does not run any more."""
        try:
            fd = os.open(SERVER_LOCK, os.O_RDWR | os.O_NOFOLLOW)
        except FileNotFoundError:
            return False
        try:
            # It may have finished since the note was read.
            return try_lock(fd) and self.running_file.exists()
        finally:
            os.close(fd)

    def _read_note(self) -> Incident | None:
        """Describe a command that was killed before it put Apache in order, as by `kill -9`."""
        note = _read_record(self.running_file)
        if note is None:
            return None
        command = printable(str(note.get("command")))
        site = note.get("site")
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
            record=str(note.get("record", "")),
            since="an earlier command",
        )


def _with(incidents: list[Incident], new: Incident) -> list[Incident]:
    """Add an incident. The most urgent ones come first, then the older ones."""
    others = [incident for incident in incidents if incident.slot != new.slot]
    return sorted([*others, new], key=lambda incident: incident.sites != DOWN)


def _incident(record: dict[str, object]) -> Incident:
    site, remarks = record.get("site"), record.get("remarks")
    words = {
        key: str(record.get(key, ""))
        for key in ("command", "situation", "next_step", "apache_error", "record", "since")
    }
    return Incident(
        **words,
        site=site if isinstance(site, str) else None,
        sites=DOWN if record.get("sites") == DOWN else UP if record.get("sites") == UP
        else UNKNOWN,
        remarks=tuple(map(str, remarks)) if isinstance(remarks, list) else (),
        broken_before=record.get("broken_before") is True,
        about_apache=record.get("about_apache") is True,
    )  # fmt: skip


def prepare_directory() -> None:
    STATE_DIRECTORY.mkdir(mode=0o755, parents=True, exist_ok=True)
    info = STATE_DIRECTORY.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise NoticeError(f"{STATE_DIRECTORY} must be a directory that only root can change")


def try_lock(fd: int) -> bool:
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
