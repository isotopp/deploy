"""Change Apache's configuration so that one bad site cannot take the others down.

Inside `with ApacheChange(...)`, FileSystem remembers every file before its first change. `check`
asks Apache about the whole new configuration before anything is stopped. If the check or the
start fails, the previous files come back. When Apache runs with the new files, `restart` waits
for the certificate of a new site.
"""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self

from .certificates import WAIT_SECONDS, CertificateWatch, Status
from .command_common import CommonOptions
from .error_output import RESTORED
from .errors import ApacheConfigError, ApacheStartError, CommandExecutionError
from .notices import DOWN, START_FIRST, UNKNOWN, UP, Incident, NoticeBoard, clean_error
from .output import printable
from .runner import CommandResult, CommandRunner, OutputLimit
from .runtime import RunMode, shell_join
from .settings import DeployPaths
from .signals import Interruption, SignalGuard

SERVICE = "httpd.service"
CHECK_LIMIT = OutputLimit(size=1_000_000, seconds=120, whole=True)
# systemd itself gives up earlier.
SERVICE_LIMIT = OutputLimit(size=1_000_000, seconds=300, whole=True)
QUESTION_LIMIT = OutputLimit(size=1_000_000, seconds=30, whole=True)
PAUSE_SECONDS = 5
# Fedora's ssl.conf names this certificate. It is made when Apache starts for the first time.
FIRST_CERTIFICATE = Path("/etc/pki/tls/certs/localhost.crt")
# The site file of a custom project has two lines of deploy before the fragment.
LINES_BEFORE_FRAGMENT = 2
LOG_NAMES = ("error.log", "error_log")
MAX_LOG_BYTES = 50_000


@dataclass(frozen=True)
class _Failure:
    error: str


class ApacheService:
    """Run Apache's commands. Outside live mode, this only shows them."""

    def __init__(self, options: CommonOptions) -> None:
        self.options = options
        self.live = options.execution.mode is RunMode.LIVE
        self.runner = CommandRunner(options.execution)

    def check(self) -> _Failure | None:
        """Ask Apache about the configuration on disk. CommandExecutionError: it did not answer."""
        result = self._run(["apachectl", "configtest"], CHECK_LIMIT)
        output = result.stdout or ""
        if (
            result.returncode != 0
            and str(FIRST_CERTIFICATE) in output
            and not FIRST_CERTIFICATE.exists()
        ):
            # Apache has never run here, so the check fails although a start would work.
            self._run(["systemctl", "start", "httpd-init.service"], SERVICE_LIMIT)
            result = self._run(["apachectl", "configtest"], CHECK_LIMIT)
            output = result.stdout or ""
        return None if result.returncode == 0 else _Failure(clean_error(output))

    def is_running(self) -> str:
        try:
            result = self._run(["systemctl", "is-active", "--quiet", SERVICE], QUESTION_LIMIT)
        except CommandExecutionError:
            return UNKNOWN
        # 3: not running, 4: there is no such service.
        return {0: UP, 3: DOWN, 4: DOWN}.get(result.returncode, UNKNOWN)

    def restart(self) -> _Failure | None:
        """Restart Apache, and say why if it does not run afterwards.

        The kill keeps long-lived connections, such as WebSockets, from delaying the restart.
        It fails if Apache is not running, which does not matter.
        """
        self._forget_failed_starts()
        kill = ["systemctl", "kill", "--kill-whom=all", "--signal=SIGKILL", SERVICE]
        return self._start_with([kill], ["systemctl", "restart", SERVICE])

    def pause_and_restart(self) -> _Failure | None:
        """Give the certificate authority a fixed time, if deploy cannot see how far it is.

        Apache loads a new certificate only at a later start. Do not shorten the pause.
        """
        with self._step("pause before second restart"):
            time.sleep(PAUSE_SECONDS)
        return self.restart()

    def start(self) -> _Failure | None:
        self._forget_failed_starts()
        return self._start_with([], ["systemctl", "start", SERVICE])

    def reload(self) -> str | None:
        """Load the configuration and the certificates again without cutting connections."""
        try:
            result = self._run(["systemctl", "reload", SERVICE], SERVICE_LIMIT)
        except CommandExecutionError as exc:
            return clean_error(str(exc))
        if result.returncode == 0:
            return None
        return clean_error(result.stdout or "") or "systemctl gave no reason"

    def gets_certificates(self) -> bool:
        """Whether Apache has mod_md. If nobody knows, the answer is yes."""
        try:
            result = self._run(["httpd", "-M"], CHECK_LIMIT)
        except CommandExecutionError:
            return True
        return result.returncode != 0 or "md_module" in (result.stdout or "")

    def wait_for_certificate(self, watch: CertificateWatch) -> list[str]:
        with self._step("wait for the certificate"):
            return watch.wait(self.reload)

    def show_wait(self) -> None:
        """Show the steps of a wait in a preview."""
        self.runner.note(
            "if the certificate does not have all names yet, wait for a new one, at most "
            f"{WAIT_SECONDS} seconds. Only then, the next command follows"
        )
        self.reload()

    def _step(self, name: str) -> AbstractContextManager[None]:
        reporter = self.options.execution.reporter
        return reporter.step(name) if reporter else nullcontext()

    def _forget_failed_starts(self) -> None:
        """Make systemd start Apache again, whatever happened just before.

        It refuses after five starts in ten seconds. Quick commands in a row would reach that,
        and good files would look bad.
        """
        with suppress(CommandExecutionError):
            self._run(["systemctl", "reset-failed", SERVICE], QUESTION_LIMIT)

    def _start_with(self, before: list[list[str]], start: list[str]) -> _Failure | None:
        logs = _LogMarks.now() if self.live else None
        began = int(time.time())
        try:
            for command in before:
                self._run(command, SERVICE_LIMIT)
            result = self._run(start, SERVICE_LIMIT)
        except CommandExecutionError as exc:
            return _Failure(clean_error(str(exc)))
        if result.returncode == 0:
            return None
        return _Failure(self._why(result, began, logs))

    def status(self) -> _Failure | None:
        try:
            result = self._run(["systemctl", "--no-pager", "status", SERVICE], QUESTION_LIMIT)
        except CommandExecutionError as exc:
            return _Failure(clean_error(str(exc)))
        self._show(result)
        return None if result.returncode == 0 else _Failure(clean_error(result.stdout or ""))

    def _why(self, result: CommandResult, began: int, logs: _LogMarks | None) -> str:
        """Find Apache's own words. systemctl only says that the start failed."""
        said = logs.new_errors() if logs is not None else ""
        with suppress(CommandExecutionError):
            journal = self._run(
                ["journalctl", "--quiet", "--no-pager", "--output=cat", f"--since=@{began}",
                 f"--unit={SERVICE}", "SYSLOG_IDENTIFIER=httpd"],
                QUESTION_LIMIT,
            )  # fmt: skip
            if journal.returncode == 0:
                said += journal.stdout or ""
        return (
            clean_error(said)
            or clean_error(result.stdout or "")
            or f"  {shell_join(result.argv)} ended with exit code {result.returncode}"
        )

    def _run(self, command: list[str], limit: OutputLimit) -> CommandResult:
        return self.runner.run(command, check=False, limit=limit)

    def _show(self, result: CommandResult) -> None:
        stream = sys.stderr if self.options.json_output else sys.stdout
        with suppress(OSError):  # The terminal may be gone.
            for line in (result.stdout or "").splitlines():
                # systemctl draws with characters outside ASCII, so keep those that are visible.
                shown = (char if char.isprintable() else printable(char) for char in line)
                print("".join(shown), file=stream)


def _say(text: str) -> None:
    """Show progress. Standard output is for the result."""
    with suppress(OSError):
        print(text, file=sys.stderr, flush=True)


@dataclass(frozen=True)
class _LogMarks:
    """How long Apache's own error logs were before a start."""

    sizes: dict[Path, tuple[int, int]]

    @classmethod
    def now(cls) -> _LogMarks:
        sizes = {}
        for name in LOG_NAMES:
            path = DeployPaths.apache_log_dir / name
            with suppress(OSError):
                info = path.stat()
                sizes[path] = (info.st_ino, info.st_size)
        return cls(sizes)

    def new_errors(self) -> str:
        found = ""
        for name in LOG_NAMES:
            path = DeployPaths.apache_log_dir / name
            with suppress(OSError), path.open("rb") as log:
                info = path.stat()
                inode, size = self.sizes.get(path, (info.st_ino, 0))
                start = size if inode == info.st_ino and size <= info.st_size else 0
                log.seek(max(start, info.st_size - MAX_LOG_BYTES))
                text = log.read(MAX_LOG_BYTES).decode("utf-8", errors="replace")
                found += "".join(
                    f"{line}\n"
                    for line in text.splitlines()
                    if re.search(r"\[[a-z0-9_]*:(emerg|alert|crit|error)\]", line)
                )
        return found


class ApacheChange:
    """One change of Apache's configuration, which takes effect as a whole or not at all.

    The command must have the lock of the server. See command_lock.py.
    """

    def __init__(
        self,
        options: CommonOptions,
        command: str,
        site: str | None,
        *,
        fragment: Path | None = None,
        force: bool = False,
        left_behind: Callable[[], list[str]] | None = None,
        when_interrupted: Callable[[], list[str]] | None = None,
    ) -> None:
        """`command` is what to type after `deploy`, to repeat it.

        `fragment` is the file with the operator's own Apache lines. `force` goes on if the
        problem is not from this change. `left_behind` describes what stays after a failure.
        `when_interrupted` describes what is true if a signal stops the command after the change
        has taken effect. Without it, the site is complete then.
        """
        self.options = options
        self.command = command
        self.site = site
        self.fragment = fragment.absolute() if fragment is not None else None
        self.force = force
        self.left_behind = left_behind
        self.when_interrupted = when_interrupted or self._site_is_complete
        # The new configuration stays from now on.
        self.settled = False
        self.certificate_is_missing = False
        self.service = ApacheService(options)
        self.live = self.service.live
        self.files = options.execution.saved_files
        self.board = NoticeBoard()
        self.signals = SignalGuard()
        # Set if --force left a problem that Apache must not see yet.
        self.leave_apache_alone = False

    def __enter__(self) -> Self:
        if self.live:
            self.signals.install()
            try:
                self.board.begin(self.command, self.site, self._record())
            except BaseException:
                self.board.end()
                self.signals.uninstall()
                raise
            self.files.active = True
        return self

    def __exit__(self, kind, error: BaseException | None, trace) -> None:
        if not self.live:
            return
        try:
            # After a failed check or start, the files are back and nothing is remembered.
            if error is not None and self.files.active:
                self._put_back_after(error)
            self.files.forget()
            if error is None and self.site is None:
                # bootstrap-apache does not restart Apache, so nothing else says that it worked.
                self.board.succeeded(None)
        finally:
            self.board.end()
            self.signals.uninstall()
        if error is None:
            self._raise_held()
        elif isinstance(error, Interruption) and self.settled and not error.explained:
            error.explain(self.when_interrupted())

    def _raise_held(self) -> None:
        try:
            self.signals.raise_held()
        except Interruption as stop:
            if self.settled:
                stop.explain(self.when_interrupted())
            raise

    def _site_is_complete(self) -> list[str]:
        complete = f"The change is complete: site {self.site} is set up and stays, and Apache runs."
        if self.certificate_is_missing:
            return [f"{complete} Only its certificate is not ready yet.", self._look_later()]
        return [
            complete,
            f"Next step: nothing has to be repeated. 'deploy show {self.site}' shows the site.",
        ]

    def _look_later(self) -> str:
        return (
            "Until Apache has the certificate, browsers warn about new sites. Apache goes on "
            "asking for it by itself. Next step: in ten minutes, or when the problem is solved, "
            f"run 'deploy restart {self.site}'. It makes Apache use the certificate, or says why "
            "there is none."
        )

    def _put_back_after(self, error: BaseException) -> None:
        """Something else went wrong before Apache was touched, such as a full disk."""
        with self.signals.hold():
            problems = self.files.restore()
            if not problems:
                error.add_note(RESTORED)
                return
            incident = self.board.raise_incident(
                self._incident(
                    sites=self.service.is_running(),
                    situation=f"'deploy {self.command}' failed and could not be undone completely.",
                    remarks=tuple(problems),
                    next_step=(
                        "solve the problem that deploy names, then run "
                        f"'deploy {self.command}' again."
                    ),
                )
            )
            error.add_note(incident.text())

    def _record(self) -> str:
        return str((self.options.project_dir / self.site).absolute()) if self.site else ""

    def _incident(
        self, *, sites: str, situation: str, next_step: str, apache_error: str = "",
        remarks: tuple[str, ...] = (), broken_before: bool = False, about_apache: bool = False,
    ) -> Incident:  # fmt: skip
        return Incident(
            command=self.command,
            site=self.site,
            sites=sites,
            situation=situation,
            next_step=next_step,
            apache_error=apache_error,
            remarks=remarks,
            broken_before=broken_before,
            about_apache=about_apache,
            record=self._record(),
        )

    def check(self) -> list[str]:
        """Refuse a configuration that Apache cannot load. Return warnings."""
        try:
            failure = self.service.check()
        except CommandExecutionError as exc:
            if not self.force:
                raise
            self.leave_apache_alone = True
            return [f"Apache was not restarted, because deploy could not check it: {exc}"]
        if failure is None:
            return []
        with self.signals.hold():
            return self._undo_refused(failure)

    def _undo_refused(self, failure: _Failure) -> list[str]:
        new_files = self.files.current()
        problems = self.files.restore()
        try:
            before = self.service.check()
        except CommandExecutionError as exc:
            before = _Failure(clean_error(str(exc)))
        sites = self.service.is_running()
        again = f"'deploy {self.command}'"
        if before is None:
            situation = (
                f"{again} was undone, because Apache refuses the new configuration. "
                "deploy did not stop or restart Apache."
            )
            next_step = f"{self._correct_it()} Then run {again} again."
            if sites == DOWN:
                next_step = START_FIRST + next_step
        else:
            situation = (
                f"{again} was undone. Apache refuses the configuration, but this is not from "
                "this command: the problem was there before."
            )
            if sites == UP:
                situation += (
                    " Apache still runs with what it loaded earlier. All sites go down when "
                    "Apache or the server restarts."
                )
            next_step = (
                "correct the file that Apache names, until 'apachectl configtest' prints "
                f"'Syntax OK'. Then run {again} again."
            )
            if self.command.startswith("delete "):
                next_step += (
                    f" Or remove the site now with 'deploy delete --force {self.site}', which "
                    "does not restart Apache."
                )
        incident = self._incident(
            sites=sites,
            situation=situation,
            next_step=next_step,
            apache_error=(before or failure).error,
            remarks=(*self._line_in_fragment(failure), *self._what_is_left(), *problems),
            broken_before=before is not None,
            about_apache=before is not None,
        )
        if before is not None and self.force:
            return self._go_on(incident, new_files)
        raise self._failed(
            ApacheConfigError, f"'deploy {self.command}' was undone: Apache refuses the "
            "configuration", incident,
        )  # fmt: skip

    def restart(self, *, wait: bool = True) -> list[str]:
        """Let Apache load the new configuration. Return warnings.

        mod_md gets a certificate for a new name in the background, after the restart. With
        `wait`, this lasts until Apache uses it. `delete` adds no name, so it need not wait.
        """
        if self.leave_apache_alone:
            return []
        if not self.live:
            self.service.restart()
            self.service.status()
            if wait:
                self.service.show_wait()
            return []
        logs = _LogMarks.now()
        watch = CertificateWatch(self.options.apache_tls_config, logs.new_errors)
        with self.signals.hold():
            failure = self.service.restart()
            certificate = Status.UNKNOWN if failure else self._certificate(watch)
            if wait and failure is None and certificate is Status.UNKNOWN:
                failure = self.service.pause_and_restart()
            failure = failure or self.service.status()
            if failure is not None:
                return self._undo_failed_start(failure)
            self._take_effect()
            self.certificate_is_missing = certificate is Status.MISSING
        # A signal that came during the restart ends the command before the wait.
        self._raise_held()
        if certificate is Status.MISSING:
            return self._wait_for_certificate(watch) if wait else [self._missing_warning()]
        if certificate is Status.MANUAL and wait:
            return [
                "the certificate does not have all names, and Apache does not ask for a new one, "
                "because its configuration says 'MDRenewMode manual'. Until you change that, "
                "browsers warn about new sites."
            ]
        return []

    def start(self) -> list[str]:
        """Start Apache if it does not run. Return warnings."""
        loads = self.service.is_running() != UP if self.live else True
        watch = CertificateWatch(self.options.apache_tls_config, str)
        with self.signals.hold():
            failure = self.service.start() or self.service.status()
            if failure is not None:
                return self._undo_failed_start(failure)
            # A start of a running Apache loads nothing, so it proves nothing.
            self._take_effect(loaded=loads)
        if self.live and loads and watch.status() is Status.MISSING:
            return [self._missing_warning()]
        return []

    def _take_effect(self, *, loaded: bool = True) -> None:
        if self.live:
            self.files.forget()
            self.settled = True
            if loaded:
                self.board.succeeded(self.site)
                self.board.apache_started()

    def _certificate(self, watch: CertificateWatch) -> Status:
        status = watch.status()
        if status is Status.UNKNOWN and not self.service.gets_certificates():
            # Nobody asks for certificates here, so there is nothing to wait for.
            return Status.READY
        return status

    def _missing_warning(self) -> str:
        return (
            "the certificate does not have the names of all sites yet. Apache asks for a new one "
            "by itself, but does not use it at once. Next step: in ten minutes, run "
            "'deploy restart <name>' for any site"
        )

    def _wait_for_certificate(self, watch: CertificateWatch) -> list[str]:
        """Wait with the lock: another restart could make mod_md lose its order."""
        self.board.end()
        _say(
            "Apache runs with the new configuration and asks for a certificate with the names of "
            f"all sites. deploy waits for it, at most {WAIT_SECONDS} seconds. If you press "
            "Ctrl-C, the site stays."
        )
        problems = self.service.wait_for_certificate(watch)
        if not problems:
            self.certificate_is_missing = False
            _say("The certificate is ready, and Apache uses it.")
            return []
        if self.service.is_running() == DOWN:
            raise self._stopped_at_the_reload(problems[0])
        _say("The certificate is not ready. See the warning.")
        return [f"{problem} {self._look_later()}" for problem in problems]

    def _stopped_at_the_reload(self, problem: str) -> ApacheConfigError:
        return self._failed(
            ApacheStartError,
            "all sites on this server are down: Apache stopped while deploy waited for the "
            "certificate",
            self._incident(
                sites=DOWN,
                situation=(
                    f"'deploy {self.command}' was complete, and Apache ran with it. Then Apache "
                    "stopped. Nothing was undone."
                ),
                next_step=(
                    f"run 'systemctl restart {SERVICE}'. If that fails, look at "
                    f"'journalctl -u {SERVICE}' and at 'apachectl configtest'."
                ),
                apache_error=problem,
                about_apache=True,
            ),
        )

    def _undo_failed_start(self, failure: _Failure) -> list[str]:
        new_files = self.files.current()
        problems = self.files.restore()
        # No wait: the certificate has the names of the previous files already.
        before = self.service.restart() or self.service.status()
        again = f"'deploy {self.command}'"
        if before is None:
            self.board.apache_started()
            incident = self._incident(
                sites=UP,
                situation=(
                    f"{again} was undone, because Apache did not start with the new "
                    "configuration. Its check had not found the mistake. Apache runs again with "
                    "the previous files. All sites were offline for a moment."
                ),
                next_step=f"{self._correct_it()} Then run {again} again.",
                apache_error=failure.error,
                remarks=(*self._what_is_left(), *problems),
            )
            message = f"'deploy {self.command}' was undone: Apache did not start with it"
        else:
            # Without systemctl, for example, nobody knows.
            sites = self.service.is_running()
            incident = self._incident(
                sites=sites,
                situation=(
                    f"Apache did not start after {again}. deploy has undone it, but could not "
                    "start Apache with the previous files either."
                ),
                next_step=(
                    "correct the problem that Apache names. When 'apachectl configtest' prints "
                    f"'Syntax OK', run 'systemctl reset-failed {SERVICE}' and "
                    f"'systemctl restart {SERVICE}'. When the sites are back, run {again} again."
                ),
                apache_error=before.error or failure.error,
                remarks=(*self._what_is_left(), *problems),
                broken_before=True,
                about_apache=True,
            )
            message = (
                "all sites on this server are down: Apache does not start"
                if sites == DOWN
                else "deploy could not restart Apache"
            )
            if self.force:
                return self._go_on(incident, new_files)
        raise self._failed(ApacheStartError, message, incident)

    def _go_on(self, incident: Incident, new_files) -> list[str]:
        """Apply the change after all, because the problem is not from it."""
        problems = new_files.restore()
        incident = replace(
            incident,
            situation=(
                f"'deploy {self.command}' went on because of --force, but Apache does not accept "
                "its configuration. This is not from this command: the problem was there before."
            ),
            next_step=(
                "correct the file that Apache names, until 'apachectl configtest' prints "
                f"'Syntax OK'. Then run 'systemctl reset-failed {SERVICE}' and "
                f"'systemctl restart {SERVICE}'."
            ),
            remarks=tuple(problems),
        )
        self.board.raise_incident(incident)
        self.files.forget()
        self.leave_apache_alone = self.settled = True
        running = (
            f"Apache still runs with the old one and knows {self.site}, until you restart it"
            if incident.sites == UP
            else "Apache does not run"
        )
        return [
            f"Apache was not restarted, because its configuration had a problem before. {running}. "
            f"To solve it: {incident.next_step} Apache says: {incident.apache_error.strip()}"
        ]

    def _failed(
        self, kind: type[ApacheConfigError], message: str, incident: Incident
    ) -> ApacheConfigError:
        incident = self.board.raise_incident(incident)
        self.files.forget()
        return kind(message, notice=incident.text(), details=incident.details())

    def _correct_it(self) -> str:
        where = f" in {printable(str(self.fragment))}" if self.fragment is not None else ""
        return f"correct the mistake that Apache names{where}."

    def _line_in_fragment(self, failure: _Failure) -> list[str]:
        """Translate a line of the site file, which is gone, into one of the operator's file."""
        directory = re.escape(str(self.options.apache_sites_dir))
        found = re.search(rf"line (\d+) of {directory}/[^/\s]+\.conf\b", failure.error)
        if self.fragment is None or found is None:
            return []
        line = int(found[1]) - LINES_BEFORE_FRAGMENT
        return [
            f"Line {found[1]} of the site file is line {line} of {printable(str(self.fragment))}."
        ]

    def _what_is_left(self) -> list[str]:
        return self.left_behind() if self.left_behind is not None else []
