"""A certificate authority for tests: Pebble from Fedora, behind a proxy that can be slow.

The proxy also does what the source of Let's Encrypt's server does and Pebble does not: it asks
clients to come back in three seconds, and refuses a second order that replaces the same
certificate. See developer/2026-12-17-double-restart/diagnosis.md.
"""

from __future__ import annotations

import base64
import http.client
import json
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ERROR = "urn:ietf:params:acme:error:"
# Pebble sends Retry-After where Let's Encrypt does not.
DROPPED = ("content-length", "transfer-encoding", "connection", "retry-after")


class Authority:
    """Change the attributes to make the authority slow or to let it refuse."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        # Between the request for a certificate and the certificate.
        self.issue_seconds = 0.0
        # What every order gets instead of a certificate: the kind of error and its text.
        self.refusal: tuple[str, str] | None = None
        self.orders = 0
        # What Apache asked for, such as `/order-plz`.
        self.requests: list[str] = []
        self._ready: dict[str, float] = {}
        self._replaced: dict[str, str] = {}
        self._failed: set[str] = set()
        self._order_of: dict[str, str] = {}
        self._processes: list[subprocess.Popen[bytes]] = []
        self._server: ThreadingHTTPServer | None = None

    def start(self) -> None:
        certificate, key = self.directory / "ca.crt", self.directory / "ca.key"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3",
             "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
             "-keyout", key, "-out", certificate],
            check=True, capture_output=True,
        )  # fmt: skip
        settings = {"pebble": {
            "listenAddress": "127.0.0.1:15000", "managementListenAddress": "127.0.0.1:15001",
            "certificate": str(certificate), "privateKey": str(key),
            "httpPort": 80, "tlsPort": 443, "ocspResponderURL": "",
            "externalAccountBindingRequired": False,
            "profiles": {"default": {"description": "90 days", "validityPeriod": 7776000}},
        }}  # fmt: skip
        (self.directory / "pebble.json").write_text(json.dumps(settings))
        self._run(
            ["pebble-challtestsrv", "-defaultIPv6", "", "-dnsserver", "127.0.0.1:8053",
             "-doh", "", "-http01", "", "-https01", "", "-tlsalpn01", "",
             "-management", "127.0.0.1:8055"]
        )  # fmt: skip
        self._run(
            ["pebble", "-config", str(self.directory / "pebble.json"),
             "-dnsserver", "127.0.0.1:8053"]
        )  # fmt: skip
        server = ThreadingHTTPServer(("127.0.0.1", 14000), _handler(self))
        server.daemon_threads = True
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        # Without a thread for the handshake, one open connection would block all others.
        server.socket = context.wrap_socket(
            server.socket, server_side=True, do_handshake_on_connect=False
        )
        self._server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for port in (15000, 8055):
            _wait_for_port(port)

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        for process in self._processes:
            process.kill()
            process.wait()

    def hurry(self) -> None:
        """Finish all orders now."""
        self.issue_seconds = 0.0
        self._ready.clear()

    def lose_address(self, hostname: str) -> None:
        """Make the DNS entry of a site wrong: nobody listens at this address."""
        self._manage("add-a", {"host": f"{hostname}.", "addresses": ["127.0.0.9"]})

    def fail_dns(self, hostname: str) -> None:
        self._manage("set-servfail", {"host": f"{hostname}."})

    def repair_dns(self, hostname: str) -> None:
        self._manage("clear-servfail", {"host": f"{hostname}."})

    def configuration(self) -> str:
        """Lines for Apache. They must be there before it starts for the first time."""
        return (
            "MDCertificateAuthority https://localhost:14000/dir\n"
            f"MDCACertificateFile {self.directory}/ca.crt\n"
        )

    def _run(self, command: list[str]) -> None:
        log = (self.directory / f"{command[0]}.log").open("wb")
        environment = {
            "PATH": "/usr/bin", "PEBBLE_VA_NOSLEEP": "1", "PEBBLE_WFE_NONCEREJECT": "0",
            # Like Let's Encrypt, do not check a name again that was checked recently.
            "PEBBLE_AUTHZREUSE": "100",
        }  # fmt: skip
        self._processes.append(
            subprocess.Popen(command, env=environment, stdout=log, stderr=subprocess.STDOUT)
        )

    def _manage(self, action: str, content: dict[str, object]) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", 8055, timeout=10)
        connection.request("POST", f"/{action}", json.dumps(content))
        assert connection.getresponse().status == 200
        connection.close()

    # What the proxy does -------------------------------------------------------------------

    def answer(
        self, method: str, path: str, body: bytes, sent: dict[str, str]
    ) -> tuple[int, dict[str, str], bytes]:
        self.requests.append(path)
        replaces = None
        if path == "/order-plz":
            self.orders += 1
            payload = json.loads(body)["payload"]
            replaces = json.loads(base64.urlsafe_b64decode(payload + "==")).get("replaces")
            earlier = self._replaced.get(replaces)
            if self.refusal is not None:
                return self._problem(*self.refusal)
            if earlier is not None and earlier not in self._failed:
                return self._problem(
                    "alreadyReplaced", "the certificate already has a replacement order"
                )
        status, headers, content = _ask_pebble(method, path, body, sent)
        order = path.rpartition("/")[2]
        if path == "/order-plz" and status == 201:
            new = headers["Location"].rpartition("/")[2]
            if replaces:
                self._replaced[replaces] = new
            for address in json.loads(content)["authorizations"]:
                self._order_of[address.rpartition("/")[2]] = new
        # An order fails with the check of any of its names.
        if order in self._order_of and json.loads(content).get("status") == "invalid":
            self._failed.add(self._order_of[order])
        if "/finalize-order/" in path:
            self._ready[order] = time.monotonic() + self.issue_seconds
        if time.monotonic() < self._ready.get(order, 0) and status == 200:
            waiting = {**json.loads(content), "status": "processing"}
            waiting.pop("certificate", None)
            content = json.dumps(waiting).encode()
            headers["Retry-After"] = "3"
        return status, headers, content

    def _problem(self, kind: str, detail: str) -> tuple[int, dict[str, str], bytes]:
        status = 429 if kind == "rateLimited" else 409
        _, headers, _ = _ask_pebble("HEAD", "/nonce-plz", b"", {})
        headers["Content-Type"] = "application/problem+json"
        problem = {"type": ERROR + kind, "status": status, "detail": detail}
        return status, headers, json.dumps(problem).encode()


def _handler(authority: Authority) -> type[BaseHTTPRequestHandler]:
    class Proxy(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def forward(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            sent = {
                name: value
                for name, value in self.headers.items()
                if body or not name.lower().startswith("content-")
            }
            status, headers, content = authority.answer(self.command, self.path, body, sent)
            try:
                self.send_response_only(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(content)
            except OSError:
                pass  # Apache was stopped while it waited.

        do_GET = do_POST = do_HEAD = forward

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Proxy


def _ask_pebble(
    method: str, path: str, body: bytes, sent: dict[str, str]
) -> tuple[int, dict[str, str], bytes]:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    pebble = http.client.HTTPSConnection("127.0.0.1", 15000, context=context, timeout=30)
    pebble.request(method, path, body, sent)
    answer = pebble.getresponse()
    content = answer.read()
    headers = {name: value for name, value in answer.getheaders() if name.lower() not in DROPPED}
    pebble.close()
    return answer.status, headers, content


def _wait_for_port(port: int) -> None:
    deadline = time.monotonic() + 15
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            assert time.monotonic() < deadline, f"nothing listens on port {port}"
            time.sleep(0.05)
