"""Measure what a restart does to mod_md. Runs inside the test container; see run.sh.

A small TLS proxy stands between Apache and the test CA (Pebble). It writes a log with
times and adds two delays: `request` to every answer, and `issue` between the request
for the certificate and the certificate.
"""

from __future__ import annotations

import base64
import http.client
import json
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
from contextlib import redirect_stdout
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography import x509

sys.path.insert(0, "/src/src")
from deploy import command_handlers  # noqa: E402
from deploy.apache import render_ssldomain_config  # noqa: E402
from deploy.apache_bootstrap import run_bootstrap  # noqa: E402
from deploy.command_common import CommonOptions  # noqa: E402
from deploy.runtime import ExecutionContext, RunMode  # noqa: E402
from deploy.settings import DeploySettings  # noqa: E402

LAB = Path("/lab")
DELAYS = LAB / "delays.json"
CA_LOG = LAB / "ca.log"
STORE = Path("/var/lib/httpd/md")
ERROR_LOG = Path("/var/log/httpd/error.log")
SITES = Path("/etc/httpd/conf.sites.d")
SERVER = "server.lab.test"
OLD = "old.lab.test"
LIVE = ExecutionContext(RunMode.LIVE)


def sh(*args: str, check: bool = True) -> str:
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if check and result.returncode:
        raise RuntimeError(f"{args}: {result.stdout}{result.stderr}")
    return result.stdout + result.stderr


# The CA ------------------------------------------------------------------------------


FINALIZED: dict[str, float] = {}  # order -> when the certificate may be ready
REPLACED: dict[str, str] = {}  # certificate -> the order that replaces it
INVALID: set[str] = set()  # orders that failed


class Proxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def ask(self, method: str, path: str, body: bytes) -> tuple[int, dict[str, str], bytes]:
        upstream = http.client.HTTPSConnection(
            "127.0.0.1", 15000, context=ssl._create_unverified_context()
        )
        sent = {
            name: value
            for name, value in self.headers.items()
            if body or not name.lower().startswith("content-")
        }
        upstream.request(method, path, body, sent)
        answer = upstream.getresponse()
        content = answer.read()
        # Pebble sends Retry-After where Let's Encrypt does not. See below.
        dropped = ("content-length", "transfer-encoding", "connection", "retry-after")
        headers = {
            name: value for name, value in answer.getheaders() if name.lower() not in dropped
        }
        return answer.status, headers, content

    def forward(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        delays = json.loads(DELAYS.read_text())
        started = time.time()
        time.sleep(delays["request"] / 2)
        replaces = None
        if self.path == "/order-plz":
            payload = json.loads(body)["payload"]
            replaces = json.loads(base64.urlsafe_b64decode(payload + "==")).get("replaces")
        if replaces in REPLACED and REPLACED[replaces] not in INVALID:
            # Let's Encrypt refuses a second order as soon as a first one exists that has
            # not failed or expired (ReplacementOrderExists in its source, sa/saro.go).
            # Pebble does so only after the first one has led to a certificate.
            _, headers, _ = self.ask("HEAD", "/nonce-plz", b"")
            status = 409
            headers["Content-Type"] = "application/problem+json"
            content = json.dumps(
                {
                    "type": "urn:ietf:params:acme:error:alreadyReplaced",
                    "status": 409,
                    "detail": "the certificate already has a replacement order",
                }
            ).encode()
        else:
            status, headers, content = self.ask(self.command, self.path, body)
        order = self.path.rpartition("/")[2]
        if replaces and status == 201:
            REPLACED[replaces] = headers["Location"].rpartition("/")[2]
        if "/my-order/" in self.path and b'"status": "invalid"' in content:
            INVALID.add(order)
        if "/finalize-order/" in self.path:
            FINALIZED[order] = time.time() + delays["issue"]
        if time.time() < FINALIZED.get(order, 0) and status == 200:
            # Let's Encrypt answers at once as well, issues in the background, and asks
            # to come back in three seconds (orderRetryAfter in wfe2/wfe.go).
            waiting = {**json.loads(content), "status": "processing"}
            waiting.pop("certificate", None)
            content = json.dumps(waiting).encode()
            if not (LAB / "no-retry-after").exists():
                headers["Retry-After"] = "3"
        with CA_LOG.open("a") as log:
            log.write(f"{started:.3f} {time.time():.3f} {self.command} {self.path} {status}\n")
        time.sleep(delays["request"] / 2)
        try:
            self.send_response_only(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(content)
        except OSError:
            pass  # Apache was killed while it waited.

    do_GET = do_POST = do_HEAD = forward

    def log_message(self, *args: object) -> None:
        pass


def run_ca() -> None:
    pebble = {"pebble": {
        "listenAddress": "127.0.0.1:15000", "managementListenAddress": "127.0.0.1:15001",
        "certificate": str(LAB / "ca.crt"), "privateKey": str(LAB / "ca.key"),
        "httpPort": 80, "tlsPort": 443, "ocspResponderURL": "",
        "externalAccountBindingRequired": False,
        "profiles": {"default": {"description": "90 days", "validityPeriod": 7776000}},
    }}  # fmt: skip
    (LAB / "pebble.json").write_text(json.dumps(pebble))
    subprocess.Popen(
        [
            "pebble-challtestsrv",
            "-defaultIPv6",
            "",
            "-dnsserver",
            "127.0.0.1:8053",
            "-doh",
            "",
            "-http01",
            "",
            "-https01",
            "",
            "-tlsalpn01",
            "",
            "-management",
            "127.0.0.1:8055",
        ]
    )
    subprocess.Popen(
        ["pebble", "-config", str(LAB / "pebble.json"), "-dnsserver", "127.0.0.1:8053"],
        env={
            "PATH": "/usr/bin",
            "PEBBLE_VA_NOSLEEP": "1",
            "PEBBLE_WFE_NONCEREJECT": "0",
            # Like Let's Encrypt, do not check again a name that was checked recently.
            "PEBBLE_AUTHZREUSE": "100",
        },
    )
    server = ThreadingHTTPServer(("127.0.0.1", 14000), Proxy)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(LAB / "ca.crt", LAB / "ca.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


# Apache ------------------------------------------------------------------------------


def delays(issue: float = 0, request: float = 0) -> None:
    DELAYS.write_text(json.dumps({"issue": issue, "request": request}))


def configure(hostnames: list[str]) -> None:
    """Write what `deploy` writes for these static sites."""
    shutil.rmtree(SITES, ignore_errors=True)
    SITES.mkdir()
    for name in hostnames:
        docroot = Path("/var/www") / name
        docroot.mkdir(exist_ok=True)
        (docroot / "index.html").write_text(f"{name}\n")
        (SITES / f"{name}.conf").write_text(f"Use StaticVHost {name} {docroot}\n")
    Path("/etc/httpd/conf.d/ssldomain.conf").write_text(
        render_ssldomain_config(hostnames, fqdn=SERVER)
    )


def served(name: str) -> dict[str, object]:
    """What a visitor of `name` gets: the certificate and the HTTP status."""
    context = ssl._create_unverified_context()
    try:
        with (
            socket.create_connection(("127.0.0.1", 443), timeout=5) as raw,
            context.wrap_socket(raw, server_hostname=name) as tls,
        ):
            certificate = x509.load_der_x509_certificate(tls.getpeercert(binary_form=True))
            tls.sendall(f"GET / HTTP/1.1\r\nHost: {name}\r\nConnection: close\r\n\r\n".encode())
            status = tls.recv(200).split(b" ")[1].decode()
    except OSError as error:
        return {"error": str(error), "covers": False}
    names = certificate.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value.get_values_for_type(x509.DNSName)
    issuer = certificate.issuer.rfc4514_string()
    return {
        "serial": f"{certificate.serial_number:x}"[-8:],
        "names": len(names),
        "issuer": "Pebble" if "Pebble" in issuer else issuer,
        "covers": name in names,
        "http": status,
    }


def job() -> dict[str, object]:
    """The state of the renewal in the store of mod_md."""
    directory = STORE / "staging" / SERVER
    try:
        files = sorted(path.name for path in directory.iterdir())
    except OSError:
        return {}
    try:
        text = json.loads((directory / "job.json").read_text())
    except (OSError, ValueError):
        text = {}
    return {"finished": bool(text.get("finished")), "errors": text.get("errors", 0), "files": files}


def restart_httpd(pause: float) -> float:
    """Call the real function of `deploy` with another pause. Returns its duration."""
    command_handlers.time = type(
        "Clock", (), {"sleep": staticmethod(lambda _seconds: time.sleep(pause))}
    )
    options = CommonOptions(
        False,
        False,
        LIVE,
        Path("/etc/projects"),
        SITES,
        Path("/etc/httpd/conf.d/ssldomain.conf"),
        SERVER,
    )
    started = time.time()
    with (LAB / "deploy.log").open("a") as log, redirect_stdout(log):
        command_handlers.restart_httpd(options)
    return time.time() - started


def act(method: str, pause: float) -> None:
    kill = ("systemctl", "kill", "--kill-whom=all", "--signal=SIGKILL", "httpd.service")
    restart = ("systemctl", "restart", "httpd.service")
    graceful = ("systemctl", "reload", "httpd.service")
    if method == "deploy":
        restart_httpd(pause)
        return
    steps = {
        "plain": [restart, restart],
        "reload": [graceful, graceful],
        "kill+reload": [kill, restart, None, graceful],
        "kill": [kill, restart],
        "restart1": [restart],
        "reload1": [graceful],
    }[method]
    if None not in steps and len(steps) == 2 and method != "kill":
        steps.insert(1, None)
    for step in steps:
        if step is None:
            time.sleep(pause)
        else:
            sh(*step)


def wait_for(condition, limit: float) -> float | None:
    started = time.time()
    while time.time() - started < limit:
        if condition():
            return time.time() - started
        time.sleep(0.05)
    return None


def first_certificate(hostnames: list[str]) -> None:
    """Get a certificate from scratch, as on a server that runs for a long time.

    Every measurement needs a new one. The CA remembers which certificates were replaced,
    and refuses to replace one a second time.
    """
    sh("systemctl", "stop", "httpd")
    sh("systemctl", "reset-failed", "httpd", check=False)
    shutil.rmtree(STORE, ignore_errors=True)
    delays()
    configure(hostnames)
    sh("systemctl", "start", "httpd")
    if wait_for(lambda: job().get("finished"), 60) is None:
        raise RuntimeError(f"no first certificate: {job()}\n{ERROR_LOG.read_text()[-3000:]}")
    sh("systemctl", "restart", "httpd")
    if wait_for(lambda: served(hostnames[0]).get("issuer") == "Pebble", 10) is None:
        raise RuntimeError(f"not active: {served(hostnames[0])}")


def requests_since(start: float) -> list[list[str]]:
    lines = [line.split() for line in CA_LOG.read_text().splitlines()] if CA_LOG.exists() else []
    return [line for line in lines if float(line[0]) >= start]


def run(
    method: str,
    pause: float,
    issue: float,
    before: list[str],
    after: list[str],
    watch: str,
    request: float = 0.1,
    heal: bool = True,
) -> dict[str, object]:
    """One measurement: go from the sites `before` to the sites `after`."""
    first_certificate(before)
    time.sleep(1)
    old_serial = served(OLD)["serial"]
    delays(issue, request)
    configure(after)
    log_size = ERROR_LOG.stat().st_size
    started = time.time()
    act(method, pause)
    result: dict[str, object] = {"method": method, "pause": pause, "issue": issue}
    time.sleep(0.5)  # a graceful reload returns before the new processes answer
    now = served(watch)
    result.update(ok=now["covers"] and now.get("serial") != old_serial, end=now, job=job())
    result["apache"] = sh("systemctl", "is-active", "httpd", check=False).strip()
    if heal and not result["ok"]:
        staged = wait_for(lambda: job().get("finished"), 90)
        result["staged_after"] = None if staged is None else round(time.time() - started, 1)
        time.sleep(2)
        result["served_without_restart"] = served(watch)["covers"]
        sh("systemctl", "reload", "httpd")
        time.sleep(1)
        result["after_reload"] = served(watch)["covers"]
    seen = requests_since(started)
    result["orders"] = sum(line[3].endswith("/order-plz") for line in seen)
    result["finalized"] = sum("/finalize-order/" in line[3] for line in seen)
    with ERROR_LOG.open(errors="replace") as log:
        log.seek(log_size)
        text = log.read()
    result["refused"] = sum(line[4] == "409" for line in seen)
    result["log"] = sorted(set(re.findall(r"AH\d+", text)))
    ready = re.search(r"\w+ (\w+ \d+ [\d:]+\.\d+ \d+)\] .*AH10059", text)
    if ready:
        # When the certificate was complete, counted from the start of the first restart.
        result["ready"] = round(
            datetime.strptime(ready[1], "%b %d %H:%M:%S.%f %Y").timestamp() - started, 1
        )
    return result


def setup() -> None:
    """Start the CA, let deploy configure Apache, and get the first certificate."""
    LAB.mkdir(exist_ok=True)
    delays()
    sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3",
       "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
       "-keyout", str(LAB / "ca.key"), "-out", str(LAB / "ca.crt"))  # fmt: skip
    (LAB / "ca.crt").chmod(0o644)
    # Before Apache starts for the first time, so that it never knows another CA.
    Path("/etc/httpd/conf.d/00-lab.conf").write_text(
        "MDCertificateAuthority https://localhost:14000/dir\n"
        f"MDCACertificateFile {LAB}/ca.crt\n"
        '<Location "/md-status">\n    SetHandler md-status\n</Location>\n'
    )
    run_bootstrap(
        settings=DeploySettings(),
        context=LIVE,
        mode_all=True,
        mode_ip_only=False,
        admin_email="operator@deploy-tests.arpa",
        external_ip="127.0.0.1",
    )
    Path("/etc/httpd/conf.d/00-lab.conf").touch()
    sh("systemd-run", "--unit=lab-ca", sys.executable, "/lab.py", "ca")
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", 15000), timeout=1).close()
            socket.create_connection(("127.0.0.1", 14000), timeout=1).close()
            break
        except OSError:
            time.sleep(0.1)
    first_certificate([OLD])


COUNTER = iter(range(1, 10**6))


def show(result: dict[str, object], **extra: object) -> None:
    print("RESULT " + json.dumps({**extra, **result}), flush=True)


def new_name() -> str:
    """A name that the CA has not checked yet."""
    return f"new{next(COUNTER)}-{int(time.time()) % 100000}.lab.test"


def quick(repeat: int) -> None:
    """The bug in a minute: ok is false with 5 seconds and true with 10 seconds."""
    for _ in range(repeat):
        for pause in (0, 5, 10):
            name = new_name()
            show(run("deploy", pause, 2, [OLD], [OLD, name], name))


def sweep(repeat: int) -> None:
    """A new site, the real function of deploy, against a CA of different speed."""
    for _ in range(repeat):
        for issue in (0, 2, 8):
            for pause in (0, 1, 2, 5, 10):
                name = new_name()
                show(run("deploy", pause, issue, [OLD], [OLD, name], name))


def methods(repeat: int) -> None:
    """The same with other ways to restart. The CA needs 2 seconds."""
    for _ in range(repeat):
        for method in ("plain", "reload", "kill+reload"):
            for pause in (0, 2, 5, 10):
                name = new_name()
                show(run(method, pause, 2, [OLD], [OLD, name], name))


def hint(repeat: int) -> None:
    """The CA needs 2 seconds, but does not ask mod_md to wait for 3 seconds."""
    (LAB / "no-retry-after").touch()
    for _ in range(repeat):
        for pause in (5, 10):
            name = new_name()
            show(run("deploy", pause, 2, [OLD], [OLD, name], name), test="no Retry-After")
    (LAB / "no-retry-after").unlink()


def lost(repeat: int) -> None:
    """Interrupt Apache while the answer to the order is on its way."""
    for _ in range(repeat):
        for method in ("kill", "restart1", "reload1"):
            first_certificate([OLD])
            name, started = new_name(), time.time()
            delays(0, 0.4)
            configure([OLD, name])
            act("kill", 0)
            wait_for(
                lambda since=started: any(
                    line[3].endswith("/order-plz") for line in requests_since(since)
                ),
                20,
            )
            act(method, 0)
            delays(0, 0.1)
            result: dict[str, object] = {
                "method": method,
                "staged_after": wait_for(lambda: job().get("finished"), 45),
            }
            if result["staged_after"] is None:
                act("kill", 0)
                result["staged after another restart"] = wait_for(lambda: job().get("finished"), 45)
                lab = Path("/etc/httpd/conf.d/00-lab.conf")
                normal = lab.read_text()
                lab.write_text(normal + "MDRenewViaARI off\n")
                act("kill", 0)
                result["staged after MDRenewViaARI off"] = wait_for(
                    lambda: job().get("finished"), 45
                )
                lab.write_text(normal)
            seen = requests_since(started)
            result["orders"] = sum(line[3].endswith("/order-plz") for line in seen)
            result["refused"] = sum(line[4] == "409" for line in seen)
            show(result, test="answer to the order lost")


def twice(repeat: int) -> None:
    """Two new sites one after the other, as `deploy` does it, while the CA is slow."""
    for _ in range(repeat):
        for issue in (0, 8):
            first, second = new_name(), new_name()
            before = run("deploy", 5, issue, [OLD], [OLD, first], first, heal=False)
            started = time.time()
            configure([OLD, first, second])
            restart_httpd(5)
            time.sleep(0.5)
            result = {
                "issue": issue,
                "ok": served(second)["covers"],
                "job": job(),
                "first deploy ok": before["ok"],
            }
            result["staged_after"] = wait_for(lambda: job().get("finished"), 90)
            sh("systemctl", "reload", "httpd")
            time.sleep(1)
            result["after_reload"] = served(second)["covers"]
            result["first_site"] = served(first)["covers"]
            result["refused"] = sum(line[4] == "409" for line in requests_since(started))
            show(result, test="twice")


def unchanged(repeat: int) -> None:
    """A removed site, and a restart that changes no name. Are certificates ordered?"""
    for _ in range(repeat):
        for method in ("deploy", "restart1"):
            gone = new_name()
            show(run(method, 5, 0, [OLD, gone], [OLD], OLD, heal=False), test="removed")
            show(run(method, 5, 0, [OLD], [OLD], OLD, heal=False), test="same names")


def names(repeat: int) -> None:
    """How long one more name takes on a server that has `count` names already."""
    for _ in range(repeat):
        for count in (1, 5, 15, 30):
            before = [OLD, *(new_name() for _ in range(count - 1))]
            name = new_name()
            show(run("deploy", 30, 2, before, [*before, name], name), existing=count)


def limit(repeat: int) -> None:
    """Call restart_httpd again and again, with and without the pause."""
    for pause in (0, 0.5, 5):
        for _ in range(repeat):
            first_certificate([OLD])
            sh("systemctl", "reset-failed", "httpd")
            done, error = 0, ""
            started = time.time()
            try:
                for _ in range(6):
                    restart_httpd(pause)
                    done += 1
            except Exception as problem:  # noqa: BLE001
                error = str(problem)
            show(
                {
                    "pause": pause,
                    "calls that worked": done,
                    "seconds": round(time.time() - started, 1),
                    "error": error,
                    "apache": sh("systemctl", "is-active", "httpd", check=False).strip(),
                    "journal": [
                        line
                        for line in sh(
                            "journalctl", "-u", "httpd", "-n", "8", "-o", "cat", "--no-pager"
                        ).splitlines()
                        if "too quickly" in line
                    ],
                },
                test="start limit",
            )


if __name__ == "__main__":
    if sys.argv[1] == "ca":
        run_ca()
    elif sys.argv[1] == "setup":
        setup()
    else:
        globals()[sys.argv[1]](int(sys.argv[2]))
