"""Fixtures for tests that change the system. They run only in the test container."""

from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

# Nobody can register a name below .arpa, so this address reaches no one.
ADMIN_EMAIL = "operator@deploy-tests.arpa"

# What `deploy` changes besides users and their homes.
SYSTEM_PATHS = (
    Path("/etc/projects"),
    Path("/etc/deploy"),
    Path("/etc/httpd"),
    Path("/etc/systemd/system"),
    Path("/etc/logrotate.d"),
    Path("/root/.gitconfig"),
    Path("/var/backups"),
    Path("/var/www"),
    Path("/var/lib/httpd"),
    Path("/var/lib/deploy"),
    Path("/etc/motd.d"),
)


@pytest.fixture(scope="session")
def first_certificate(linux_container: None) -> None:
    """The certificate in Fedora's ssl.conf, which systemd makes before Apache's first start."""
    subprocess.run(["/usr/libexec/httpd-ssl-gencerts"], check=True, capture_output=True)


@pytest.fixture
def clean_system(first_certificate: None, tmp_path: Path) -> Iterator[None]:
    """Put users, homes and configuration back after the test."""
    # systemd normally creates this directory.
    Path("/run/httpd").mkdir(exist_ok=True)
    saved = tmp_path / "saved-system"
    saved.mkdir()
    for path in SYSTEM_PATHS:
        if path.exists():
            subprocess.run(["cp", "-a", path, saved / path.name], check=True)
    users = {user.pw_name for user in pwd.getpwall()}
    homes = set(Path("/home").iterdir())

    yield

    for user in pwd.getpwall():
        if user.pw_name not in users:
            subprocess.run(["userdel", "-f", user.pw_name], check=True)
            # A later user of this name may get another user ID, and userdel would complain.
            _remove(Path("/var/spool/mail") / user.pw_name)
    for path in set(Path("/home").iterdir()) - homes:
        _remove(path)
    for path in SYSTEM_PATHS:
        _remove(path)
        if (saved / path.name).exists():
            subprocess.run(["cp", "-a", saved / path.name, path], check=True)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


@dataclass(frozen=True)
class StubSystemctl:
    """A `systemctl` that always succeeds and records its arguments."""

    directory: Path

    @property
    def _log(self) -> Path:
        return self.directory / "calls.log"

    def install(self) -> None:
        self.directory.mkdir()
        self._log.touch()
        script = self.directory / "systemctl"
        script.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{self._log}'\n", encoding="utf-8")
        script.chmod(0o755)

    def calls(self) -> list[str]:
        """Return one string per call, such as `restart httpd.service`."""
        return self._log.read_text(encoding="utf-8").splitlines()


@pytest.fixture
def systemctl(linux_container: None, tmp_path: Path) -> StubSystemctl:
    stub = StubSystemctl(tmp_path / "stub-bin")
    stub.install()
    return stub


# Starts the real Apache, and behaves like systemctl where deploy depends on it.
SYSTEMCTL = r"""#!/usr/bin/python3 -I
import pathlib, subprocess, sys, time
here = pathlib.Path(__file__).parent
starts, words = here / "starts", here / "words"
arguments = sys.argv[1:]
PID_FILE = pathlib.Path("/run/httpd/httpd.pid")
with open(here / "calls.log", "a") as log:
    log.write(" ".join(arguments) + "\n")


def running():
    for path in pathlib.Path("/proc").glob("[0-9]*/stat"):
        try:
            text = path.read_text()
        except OSError:
            continue
        # Nothing reaps a daemon in the container, so ignore dead ones (Z).
        if "(httpd)" in text and text.rpartition(")")[2].split()[0] != "Z":
            return True
    return False


def kill():
    subprocess.run(["pkill", "-KILL", "-x", "httpd"])
    while running():
        time.sleep(0.05)
    PID_FILE.unlink(missing_ok=True)


def start():
    recent = [float(t) for t in starts.read_text().split()] if starts.exists() else []
    recent = [t for t in recent if t > time.time() - 10]
    if len(recent) >= 5:
        sys.exit("Job for httpd.service failed. Start request repeated too quickly.")
    starts.write_text(" ".join(map(str, [*recent, time.time()])))
    with open(words, "w") as output:
        code = subprocess.run(["/usr/sbin/httpd"], stdout=output, stderr=output).returncode
    # systemd waits until Apache has read its configuration a second time and is ready.
    while not code and not PID_FILE.exists():
        code = 0 if running() else 1
        time.sleep(0.02)
    if code:
        sys.exit("Job for httpd.service failed because the control process exited.")


if "httpd.service" not in arguments:
    sys.exit(0)
if "kill" in arguments:
    if not running():
        sys.exit("Failed to kill unit httpd.service: No such process")
    kill()
elif "restart" in arguments:
    kill()
    start()
elif "start" in arguments:
    running() or start()
elif "reload" in arguments:
    # A test can let it fail, do nothing or stop Apache.
    trouble = here / "reload-trouble"
    words = trouble.read_text() if trouble.exists() else ""
    if words == "fails":
        sys.exit("Job for httpd.service failed.")
    if words == "kills":
        kill()
    if not words:
        sys.exit(subprocess.run(["/usr/sbin/httpd", "-k", "graceful"]).returncode)
elif "stop" in arguments:
    kill()
elif "reset-failed" in arguments:
    starts.unlink(missing_ok=True)
elif "is-active" in arguments or "status" in arguments:
    sys.exit(0 if running() else 3)
"""


@pytest.fixture
def systemd(systemctl) -> Iterator[Callable[..., subprocess.CompletedProcess[str]]]:
    """Replace the stub by one that runs Apache, counts its starts and fails like systemd."""
    script = systemctl.directory / "systemctl"
    script.write_text(SYSTEMCTL, encoding="utf-8")
    journal = systemctl.directory / "journalctl"
    journal.write_text(
        "#!/bin/sh\n"
        f'case "$*" in *SYSLOG_IDENTIFIER=httpd*) cat {systemctl.directory}/words;; esac\n',
        encoding="utf-8",
    )
    journal.chmod(0o755)

    def run(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([script, *arguments], capture_output=True, text=True, check=False)

    yield run
    run("stop", "httpd.service")


DeployCommand = Callable[..., subprocess.CompletedProcess[str]]
# tests/linux/run.sh mounts the source of this version from the Git history.
OLD_SOURCE = Path("/opt/deploy-1.0.5/src")


def _deploy_command(systemctl: StubSystemctl, source: Path | None = None) -> DeployCommand:
    environment = {**os.environ, "PATH": f"{systemctl.directory}:{os.environ['PATH']}"}
    if source is not None:
        environment["PYTHONPATH"] = str(source)

    def run(*args: str, cwd: str = "/") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "deploy.cli", *args],
            cwd=cwd,
            # A hang is a failure, not a reason to stop the whole run.
            timeout=120,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    return run


@pytest.fixture
def deploy_cli(clean_system: None, systemctl: StubSystemctl) -> DeployCommand:
    """Run the real command line as root, with the stub `systemctl` first in PATH."""
    return _deploy_command(systemctl)


@pytest.fixture
def old_deploy_cli(clean_system: None, systemctl: StubSystemctl) -> DeployCommand:
    """Run the real deploy 1.0.5 as root, in the same way."""
    assert (OLD_SOURCE / "deploy/cli.py").is_file(), "run the tests with tests/linux/run.sh"
    assert not (OLD_SOURCE / "deploy/validation.py").exists(), "this is not deploy 1.0.5"
    return _deploy_command(systemctl, OLD_SOURCE)


@dataclass(frozen=True)
class SourceRepository:
    """An operator's Git repository. Change files under `path`, then call `commit`."""

    path: Path

    def git(self, *args: str) -> str:
        identity = (
            "-c", "user.name=Operator", "-c", "user.email=operator@example.invalid",
            # It runs in the background and would change files while a test compares them.
            "-c", "maintenance.auto=false", "-c", "gc.auto=0",
        )  # fmt: skip
        return subprocess.run(
            ["git", *identity, *args],
            cwd=self.path,
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def commit(self, files: Mapping[str, str] | None = None) -> None:
        """Write `files`, then commit everything in the working tree."""
        for name, content in (files or {}).items():
            target = self.path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "Update the site")


@pytest.fixture
def source_repository(
    linux_container: None,
) -> Iterator[Callable[..., SourceRepository]]:
    """Create root-owned repositories under /srv, which other users can read."""
    created: list[Path] = []

    def create(files: Mapping[str, str], name: str = "source") -> SourceRepository:
        path = Path("/srv") / name
        path.mkdir(mode=0o755)
        created.append(path)
        repository = SourceRepository(path)
        repository.git("init", "--quiet", "--initial-branch=main")
        repository.commit(files)
        return repository

    yield create

    for path in created:
        _remove(path)


@dataclass(frozen=True)
class Response:
    status: int
    body: str


@dataclass
class ApacheServer:
    """The real Apache, reached over the loopback by any site's hostname."""

    certificate: Path
    _process: subprocess.Popen[bytes] | None = None

    def add_site(self, hostname: str, configuration: str) -> None:
        """Write a site file by hand, for sites that `deploy create` cannot make here."""
        sites = Path("/etc/httpd/conf.sites.d")
        (sites / f"{hostname}.conf").write_text(configuration + "\n", encoding="utf-8")

    def restart(self) -> None:
        """Start Apache with the configuration now on disk."""
        self.stop()
        # mod_md would answer 503 until it gets a certificate, which needs a network.
        Path("/etc/httpd/conf.d/ssldomain.conf").write_text(
            "ServerName localhost\n"
            f"SSLCertificateFile {self.certificate}\n"
            f"SSLCertificateKeyFile {self.certificate.with_suffix('.key')}\n",
            encoding="utf-8",
        )
        # In the foreground, because nothing in the container reaps a daemon.
        self._process = subprocess.Popen(["httpd", "-DFOREGROUND"])
        deadline = time.monotonic() + 15
        while self._curl("https://localhost/").returncode != 0:
            assert self._process.poll() is None, "Apache refused to start; see its output"
            assert time.monotonic() < deadline, "Apache did not answer in time"
            time.sleep(0.1)

    def stop(self) -> None:
        if self._process is not None:
            self._process.terminate()
            self._process.wait(timeout=15)
            self._process = None

    def get(self, hostname: str, path: str, *, scheme: str = "https") -> Response:
        """Request `path` exactly as written, without following redirects."""
        result = self._curl(f"{scheme}://{hostname}{path}")
        assert result.returncode == 0, f"{path}: {result.stderr}"
        body, _, status = result.stdout.rpartition("\n")
        return Response(int(status), body)

    @staticmethod
    def _curl(url: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "curl", "--silent", "--show-error", "--insecure", "--path-as-is", "--globoff",
                "--max-time", "10", "--connect-to", "::127.0.0.1:",
                "--write-out", "\\n%{http_code}", url,
            ],
            capture_output=True,
            text=True,
            check=False,
        )  # fmt: skip


@pytest.fixture
def apache(
    deploy_cli: Callable[..., subprocess.CompletedProcess[str]], tmp_path: Path
) -> Iterator[ApacheServer]:
    """Fedora's Apache after a plain `deploy bootstrap-apache`, not yet started.

    Create the sites first, then call `restart`.
    """
    server = ApacheServer(tmp_path / "server.crt")
    key = server.certificate.with_suffix(".key")
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=localhost", "-keyout", key, "-out", server.certificate,
        ],
        capture_output=True,
        check=True,
    )  # fmt: skip
    bootstrapped = deploy_cli("bootstrap-apache", "--admin-email", ADMIN_EMAIL)
    assert bootstrapped.returncode == 0, bootstrapped.stderr

    yield server

    server.stop()
