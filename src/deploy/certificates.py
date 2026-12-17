"""Find out whether Apache has its certificate, and wait for it.

Apache's module mod_md asks a certificate authority for one certificate with the names of all
sites. It does so in the background, after Apache has started, and a finished certificate takes
effect at the next start or reload. Only its own files say how far it is:

    domains/<first name>/md.json    what mod_md thinks about the active certificate
    staging/<first name>/job.json   how the current attempt goes
    staging/<first name>/md.json    the names of the certificate in this attempt

The format of these files is internal. If they do not look as expected, the answer is UNKNOWN.
The user `apache` can write to `staging`, so nothing there is trusted: links are not followed,
sizes are limited, and text is made printable.
"""

from __future__ import annotations

import json
import os
import re
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from enum import Enum
from pathlib import Path

from .fs import read_untrusted
from .output import printable

STORE = Path("/var/lib/httpd/md")
WAIT_SECONDS = 90
# mod_md starts its work at once, but not after an earlier error. See `wait`.
START_SECONDS = 3
POLL_SECONDS = 0.5
# After a reload, until the new processes of Apache answer.
SERVE_SECONDS = 15
CONNECT_SECONDS = 2
MAX_FILE_SIZE = 1_000_000
MAX_REASON_LENGTH = 300
MAX_NAMES_SHOWN = 5
MAX_CERTIFICATE_FILES = 10

# The values of mod_md in md.json.
INCOMPLETE, COMPLETE = 1, 2
RENEW_MANUAL = 0

PEM_BEGIN, PEM_END = "-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----"
CERTIFICATE_FILE = re.compile(r"pubcert(\.[\w-]+)?\.pem")
FALLBACK_FILE = re.compile(r"fallback-(pub)?cert(\.[\w-]+)?\.pem")
FAILED_NAME = re.compile(r"domain authorization for (\S+) failed")
# How the lines of mod_md's own work begin. Visitors can put any text into other lines, and the
# lines about them name the client here.
OWN_LINE = re.compile(r"\[[^\]]*\] \[md:error\] \[pid [^\]]*\] (?!\[client )")
# mod_md writes the whole answer of the authority into Apache's error log. Apache doubles the
# backslashes in it. Each text can match in only one way, or a search could take forever.
REFUSED_NAME = re.compile(
    r"challenge 'invalid' for (?P<name>\S+) at .*?"
    r'"error":\{"type":"urn:ietf:params:acme:error:(?P<kind>\w+)",'
    r'"detail":"(?P<detail>(?:[^"\\]|\\+[^\\])*)"'
)


class Status(Enum):
    # The active certificate has all names.
    READY = "ready"
    # Apache asks for one that has all names.
    MISSING = "missing"
    # A name is missing, but Apache does not ask for certificates by itself.
    MANUAL = "manual"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Refusal:
    """Why an attempt failed. All text is safe to show."""

    reason: str
    # Such as `dns`, or empty if the authority gave none.
    kind: str
    names: tuple[str, ...]

    def text(self) -> str:
        return (
            f"Apache got no certificate: {self.reason.rstrip('.')}. {self._advice()} One "
            "certificate has the names of all sites, so this problem can come from another site, "
            "and it holds up all new ones."
        )

    def _advice(self) -> str:
        names = ", ".join(self.names) or "the site"
        reachable = (
            f"The authority must reach this server from the internet, as {names} and on port 80. "
            f"Check that the DNS entry of {names} has the address of this server, and that no "
            "firewall or router blocks port 80."
        )
        return {
            "dns": f"Check the DNS entry of {names}. It must have the address of this server. A "
            "new entry can take some hours until everybody sees it.",
            "connection": reachable,
            "unauthorized": reachable,
            "tls": reachable,
            "caa": f"A CAA entry in the DNS of {names} does not allow this authority. Add the "
            "authority there, or remove the entry.",
            "rateLimited": "The authority allows only some certificates and some failed attempts "
            "in a time. Wait as long as it says, and do not try again before.",
            "rejectedIdentifier": f"The authority does not give certificates for {names}. It "
            "needs a public name, which you own.",
            "alreadyReplaced": "The authority still has an earlier request of this server. This "
            "ends by itself, but it can take days. To go on now, write the line "
            "'MDRenewViaARI off' into /etc/httpd/conf.d/renew.conf, and remove the file later.",
        }.get(self.kind, reachable if self.names else "Check that this server has internet access.")


@dataclass
class CertificateWatch:
    """The certificate for the `MDomain` line that deploy wrote to `tls_config`.

    Create it before Apache restarts, because it tells the errors of this attempt from older ones.
    """

    tls_config: Path
    # Returns what Apache has written to its error log since the restart.
    new_errors: Callable[[], str]
    began: float = field(default_factory=time.time)

    def status(self) -> Status:
        """Ask after a start of Apache, which brings mod_md's files up to date."""
        wanted = self._configured_names()
        record = self._domain_record()
        mode = record.get("renew-mode")
        if not wanted or not wanted <= _names_in(record) or not isinstance(mode, int):
            return Status.UNKNOWN
        if record.get("state") == COMPLETE:
            return Status.READY
        if record.get("state") != INCOMPLETE:
            return Status.UNKNOWN
        return Status.MANUAL if mode == RENEW_MANUAL else Status.MISSING

    def wait(self, reload: Callable[[], str | None]) -> list[str]:
        """Wait until Apache uses the new certificate. Return what went wrong, for the operator.

        `reload` makes Apache load it, and returns an error.
        """
        deadline = time.monotonic() + WAIT_SECONDS
        starts_until = time.monotonic() + START_SECONDS
        told_to_start = loaded_old_one = False
        while time.monotonic() < deadline:
            job = self._json("staging", "job.json")
            attempt = self._json("staging", "md.json")
            if not attempt and time.monotonic() > starts_until:
                if told_to_start:
                    return ["Apache has not asked for a new certificate yet."]
                # After an error, mod_md pauses before it tries again, for half a minute up to
                # a day. The restart has removed its notes about that, so now it starts anew.
                told_to_start = True
                starts_until = time.monotonic() + 2 * START_SECONDS
                error = reload()
                if error is not None:
                    return [f"Apache could not be reloaded: {error.strip()}"]
            refusal = self._refusal(job)
            if refusal is not None:
                return [refusal.text()]
            if job.get("finished") is True:
                if _names_in(attempt) >= _names_in(self._domain_record()):
                    return self._load(reload)
                if not loaded_old_one:
                    # This one is from an earlier command and lacks the newest name. mod_md asks
                    # for the next one only after it has been loaded.
                    loaded_old_one = True
                    error = reload()
                    if error is not None:
                        return [_reload_failed(error)]
            time.sleep(POLL_SECONDS)
        return [f"Apache has no complete certificate after {WAIT_SECONDS} seconds."]

    def _load(self, reload: Callable[[], str | None]) -> list[str]:
        new = self._certificates("staging", CERTIFICATE_FILE)
        outdated = self._certificates("domains", CERTIFICATE_FILE) | self._certificates(
            "domains", FALLBACK_FILE
        )
        error = reload()
        if error is not None:
            return [_reload_failed(error)]
        names = sorted(_names_in(self._domain_record()))
        deadline = time.monotonic() + SERVE_SECONDS
        while True:
            loaded = bool(new) and new <= self._certificates("domains", CERTIFICATE_FILE)
            stale = _still_served(names, outdated) if loaded else []
            if loaded and not stale:
                return []
            if time.monotonic() > deadline:
                break
            time.sleep(POLL_SECONDS)
        where = f" for {_some(stale)}" if stale else ""
        return [f"the new certificate is there, but Apache still uses the old one{where}."]

    def _refusal(self, job: dict[str, object]) -> Refusal | None:
        """Return the error of this attempt. Between two attempts, mod_md keeps the last one."""
        last = job.get("last")
        if not job.get("errors") or not isinstance(last, dict) or last.get("status") in (0, None):
            return None
        if _seconds(job.get("last-run")) < int(self.began):
            return None  # From before the restart.
        kind = str(last.get("problem") or "").rpartition(":")[2]
        reasons: list[str] = []
        names: list[str] = []
        wanted = self._configured_names()
        own_lines = [line for line in self.new_errors().split("\n") if OWN_LINE.match(line)]
        for found in (match for line in own_lines for match in REFUSED_NAME.finditer(line)):
            if found["name"] in wanted and found["name"] not in names:
                names.append(found["name"])
                kind = found["kind"]
                said = re.sub(r'\\+(["\\])', r"\1", found["detail"])
                reasons.append(f"{found['name']}: {said}")
        if not names:
            log = job.get("log")
            entries = log.get("entries") if isinstance(log, dict) else None
            for entry in entries if isinstance(entries, list) else []:
                text = str(entry.get("detail")) if isinstance(entry, dict) else ""
                found_name = FAILED_NAME.search(text)
                if found_name and found_name[1] in wanted and found_name[1] not in names:
                    names.append(found_name[1])
                    reasons.append(text.rpartition(": ")[2])
        if not reasons:
            reasons = [str(last.get("detail") or last.get("status-description") or "no reason")]
        return Refusal(
            reason="; ".join(_shown(reason) for reason in reasons[:MAX_NAMES_SHOWN]),
            kind=kind,
            names=tuple(_shown(name) for name in names[:MAX_NAMES_SHOWN]),
        )

    # Files -----------------------------------------------------------------------------------

    def _configured_names(self) -> set[str]:
        return set(self._name_line())

    def _name_line(self) -> list[str]:
        try:
            lines = self.tls_config.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):
            return []
        found = [line.split()[1:] for line in lines if line.startswith("MDomain ")]
        # deploy writes exactly one line.
        return [name.lower() for name in found[0]] if len(found) == 1 else []

    def _domain_record(self) -> dict[str, object]:
        return self._json("domains", "md.json")

    def _json(self, part: str, name: str) -> dict[str, object]:
        try:
            record = json.loads(self._read(part, name))
        except (OSError, ValueError, RecursionError):
            return {}
        return record if isinstance(record, dict) else {}

    def _certificates(self, part: str, pattern: re.Pattern[str]) -> set[bytes]:
        """Return the server's own certificate of each file. The others belong to the authority."""
        found = set()
        try:
            directory = self._open_directory(part)
            try:
                files = [name for name in os.listdir(directory) if pattern.fullmatch(name)]
            finally:
                os.close(directory)
            for name in sorted(files)[:MAX_CERTIFICATE_FILES]:
                _, begin, rest = self._read(part, name).decode("ascii").partition(PEM_BEGIN)
                body, end, _ = rest.partition(PEM_END)
                if end:
                    found.add(ssl.PEM_cert_to_DER_cert(begin + body + end))
        except (OSError, ValueError):
            return set()
        return found

    def _open_directory(self, part: str) -> int:
        """Open a directory below the store. The user `apache` could replace parts of the path."""
        first = next(iter(self._name_line()), "")
        if not first or "/" in first or first.startswith("."):
            raise FileNotFoundError(first)
        flags = os.O_RDONLY | os.O_DIRECTORY
        directory = os.open(STORE.parent, flags)
        for name in (STORE.name, part, first):
            try:
                below = os.open(name, flags | os.O_NOFOLLOW, dir_fd=directory)
            finally:
                os.close(directory)
            directory = below
        return directory

    def _read(self, part: str, name: str) -> bytes:
        directory = self._open_directory(part)
        try:
            return read_untrusted(name, MAX_FILE_SIZE, dir_fd=directory)
        finally:
            os.close(directory)


def _names_in(record: dict[str, object]) -> set[str]:
    names = record.get("domains")
    return {str(name).lower() for name in names} if isinstance(names, list) else set()


def _seconds(text: object) -> float:
    try:
        return parsedate_to_datetime(str(text)).timestamp()
    except (ValueError, OverflowError):
        return 0


def _shown(text: str) -> str:
    return printable(text.replace("\n", " "))[:MAX_REASON_LENGTH]


def _some(names: list[str]) -> str:
    more = len(names) - MAX_NAMES_SHOWN
    shown = ", ".join(_shown(name) for name in names[:MAX_NAMES_SHOWN])
    return f"{shown} and {more} more" if more > 0 else shown


def _reload_failed(error: str) -> str:
    return f"the new certificate is there, but Apache could not load it: {error.strip()}"


def _still_served(names: list[str], outdated: set[bytes]) -> list[str]:
    """Return the names for which visitors get one of the `outdated` certificates."""
    found = []
    for name in names:
        certificate = _served(name)
        if certificate is None:
            break  # Apache may listen on another address or port, so this proves nothing.
        if certificate in outdated:
            found.append(name)
    return found


def _served(name: str) -> bytes | None:
    """Return the certificate that a visitor of `name` gets. None: nobody can tell from here."""
    # Nothing is sent, and the caller compares the certificate. So it need not be trusted.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with (
            socket.create_connection(("localhost", 443), timeout=CONNECT_SECONDS) as connection,
            context.wrap_socket(connection, server_hostname=name) as encrypted,
        ):
            return encrypted.getpeercert(binary_form=True)
    except (OSError, ValueError):
        return None
