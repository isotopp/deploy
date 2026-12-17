"""Live updates of a site whose old record and checkout contain a token."""

import base64
import json
import subprocess
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

MARKER = "ghpMARKERtoken"
CHECKOUT = Path("/home/blog/checkout")
RECORD = Path("/etc/projects/blog")


class TokenHandler(SimpleHTTPRequestHandler):
    """Serves files to a client that sends the token as its password."""

    def do_GET(self) -> None:
        expected = base64.b64encode(f"kris:{MARKER}".encode()).decode()
        if self.headers.get("Authorization") == f"Basic {expected}":
            super().do_GET()
            return
        self.send_response(401)
        self.send_header("WWW-Authenticate", "Basic realm=git")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def site(deploy_cli, source_repository):
    """A site whose origin is a Git server on this host. Returns its source and the address."""
    source = source_repository({"index.html": "one\n"})
    created = deploy_cli(
        "create", "static", "blog",
        "--hostname", "blog.example.invalid",
        "--source-type", "local_git",
        "--source", str(source.path),
        "--username", "blog",
    )  # fmt: skip
    assert created.returncode == 0, created.stderr
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(TokenHandler, directory=str(source.path))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield source, f"127.0.0.1:{server.server_port}/.git"
    server.shutdown()
    server.server_close()


def set_origin(address: str) -> None:
    subprocess.run(
        ["sudo", "-u", "blog", "git", "-C", CHECKOUT, "remote", "set-url", "origin", address],
        check=True,
    )


def set_source(source: str, **fields: object) -> None:
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    record |= {"source_type": "git", "source": source, **fields}
    RECORD.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.parametrize("flag", ["--json", "--verbose"])
def test_sr14_update_uses_a_token_without_showing_it(deploy_cli, site, flag) -> None:
    source, address = site
    set_source(f"https://kris:{MARKER}@{address}")
    set_origin(f"http://kris:{MARKER}@{address}")
    source.commit({"index.html": "two\n"})
    source.git("update-server-info")

    updated = deploy_cli(flag, "update", "blog")

    assert updated.returncode == 0, updated.stderr
    assert (CHECKOUT / "index.html").read_text(encoding="utf-8") == "two\n"
    assert MARKER not in updated.stdout + updated.stderr
    assert "contains a password or token" in updated.stderr
    restarted = deploy_cli(flag, "restart", "blog")
    assert restarted.returncode == 0, restarted.stderr
    assert MARKER not in restarted.stdout + restarted.stderr
    assert MARKER in RECORD.read_text(encoding="utf-8"), "a restart must not change the source"


def test_sr14_update_hides_a_token_that_git_prints(deploy_cli, site) -> None:
    _, address = site
    set_source(f"https://{MARKER}@{address}")
    set_origin(f"http://{MARKER}@{address}")

    failed = deploy_cli("update", "blog")

    assert failed.returncode != 0
    assert f"'http://<hidden>@{address.removesuffix('/.git')}'" in failed.stderr
    assert MARKER not in failed.stdout + failed.stderr


@pytest.mark.parametrize(
    ("source", "only_the_token"),
    [(f"https://old{MARKER}@git.example.net/x.git", True), ("git@git.example.net:x.git", False)],
)
def test_sr14_a_different_origin_is_reported_without_its_token(
    deploy_cli, site, source, only_the_token
) -> None:
    set_source(source, managed_checkout=False)
    set_origin(f"https://{MARKER}@git.example.net/x.git")

    refused = deploy_cli("update", "blog")

    assert refused.returncode != 0
    assert "origin 'https://<hidden>@git.example.net/x.git' does not match" in refused.stderr
    assert ("Only the hidden password or token differs" in refused.stderr) is only_the_token
    assert MARKER not in refused.stdout + refused.stderr
