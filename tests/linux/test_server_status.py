"""Apache's status page is for the operator. No site shows it to its visitors."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import OLD_SOURCE
from test_hidden_names import (
    PORT,
    backend,  # noqa: F401
    granted,
    handwritten,
    store,
    succeed,
)
from test_served_files import make_wsgi_application, write

INSTALLATION = Path(__file__).parents[2] / "docs/01-installation-and-bootstrap.md"
UPGRADE = INSTALLATION.with_name("06-upgrading-from-1.0.5.md")
HTTPD_CONF = Path("/etc/httpd/conf/httpd.conf")
PROXY = "proxy.example.invalid"
GO = "go.example.invalid"
WSGI = "wsgi.example.invalid"
STATIC = "static.example.invalid"
BY_HAND = "byhand.example.invalid"
SITES = (PROXY, GO, WSGI, STATIC, BY_HAND)
# The container has no network. Apache sees this address as that of another machine.
OTHER_MACHINE = "127.0.0.2"
PAGES = ("/server-status", "/server-status?auto", "/server-status/x", "//server-status",
         "/server-info", "/server-info?config")  # fmt: skip


def request(url: str, *options: str, source: str = "127.0.0.1") -> tuple[int, str]:
    """Send a request to this server from the address `source`."""
    result = subprocess.run(
        ["curl", "-sk", "--path-as-is", "--max-time", "10", "--connect-to", "::127.0.0.1:",
         "--interface", source, "-w", "\\n%{http_code}", *options, url],
        # The page about the configuration is not valid UTF-8.
        capture_output=True, text=True, errors="replace", check=True,
    )  # fmt: skip
    body, _, status = result.stdout.rpartition("\n")
    return int(status), body


def shows_internals(body: str) -> bool:
    return bool(re.search("Apache Server (Status|Information)|Scoreboard|Server Settings", body))


def leaks(source: str = "127.0.0.1") -> list[str]:
    return [
        f"{hostname}{page}"
        for hostname in SITES
        for page in PAGES
        if shows_internals(request(f"https://{hostname}{page}", source=source)[1])
    ]


def use_old_httpd_conf() -> None:
    """Install what `bootstrap-apache --all` of 1.0.5 wrote, with another machine allowed."""
    script = (
        "from deploy.apache_bootstrap import render_httpd_conf;"
        f"print(render_httpd_conf('203.0.113.7', ['{OTHER_MACHINE}']))"
    )
    text = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(OLD_SOURCE)},
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert "192.168.0.0/16" in text
    HTTPD_CONF.write_text(text, encoding="utf-8")


@pytest.fixture
def sites(apache, deploy_cli, backend):  # noqa: F811
    """One site of each kind. None of them uses the status page."""
    succeed(deploy_cli(
        "create", "proxy", "aproxy", "--hostname", PROXY, "--upstream-port", str(PORT),
    ))  # fmt: skip
    store("wiki", type="go_site", upstream_port=PORT, hostname=GO)
    succeed(deploy_cli("restart", "wiki"))
    make_wsgi_application("app")
    store("app", type="wsgi_site", hostname=WSGI)
    succeed(deploy_cli("restart", "app"))
    for hostname, macro in ((STATIC, True), (BY_HAND, False)):
        root = Path("/var/www") / hostname
        write(root / "index.html", "home\n")
        apache.add_site(
            hostname,
            f"Use StaticVHost {hostname} {root}"
            if macro
            else handwritten(hostname, root, granted(root)),
        )


def test_no_site_shows_the_page_and_applications_keep_the_address(apache, sites) -> None:
    apache.restart()

    assert leaks() == []
    for page in PAGES:
        for hostname in (PROXY, GO):
            expected = page.replace("//", "/")
            assert request(f"https://{hostname}{page}")[1].replace("//", "/") == (
                f"application {expected}"
            )
        assert request(f"https://{WSGI}{page}")[1].startswith("application /server-")
        assert request(f"https://{STATIC}{page}")[0] == 404
        assert request(f"https://{BY_HAND}{page}")[0] == 404


def documented_command(document: Path) -> str:
    blocks = re.findall(r"^ *```sh\n(.*?)^ *```", document.read_text("utf-8"), re.S | re.M)
    (line,) = [
        line for block in blocks for line in block.splitlines() if "//localhost/server-st" in line
    ]
    return line


@pytest.mark.parametrize("document", [INSTALLATION, UPGRADE], ids=["install", "upgrade"])
def test_documented_command_shows_the_page(apache, document) -> None:
    apache.restart()

    result = subprocess.run(
        ["bash", "-c", documented_command(document)], capture_output=True, text=True
    )

    assert result.returncode == 0
    assert "Apache Server Status" in result.stdout
    assert not shows_internals(request("https://localhost/server-info")[1])


def test_only_this_server_sees_the_page(apache, sites) -> None:
    apache.restart()

    for host in ("localhost", "LOCALHOST", "127.0.0.1", "localhost:443"):
        url = "https://localhost/server-status"
        assert shows_internals(request(url, "-H", f"Host: {host}")[1]), host
        status, body = request(url, "-H", f"Host: {host}", source=OTHER_MACHINE)
        assert status == 403 and not shows_internals(body)


@pytest.mark.parametrize(
    "header", ["X-Forwarded-For: 203.0.113.9", "Forwarded: for=203.0.113.9",
               "X-Real-IP: 203.0.113.9", "Via: 1.1 proxy"],
)  # fmt: skip
def test_requests_that_a_proxy_passes_on_do_not_count_as_local(apache, header) -> None:
    apache.restart()

    status, body = request("https://localhost/server-status", "-H", header)

    assert status == 404 and not shows_internals(body)


def test_proxy_site_that_points_to_this_server_does_not_show_the_page(apache, deploy_cli) -> None:
    succeed(deploy_cli(
        "create", "proxy", "loop", "--hostname", PROXY, "--upstream-port", "80",
    ))  # fmt: skip
    # Unlike the sites of deploy, this one sends "Host: localhost".
    apache.add_site(
        BY_HAND,
        handwritten(
            BY_HAND, Path("/var/www/html"),
            'SSLProxyEngine On\nSSLProxyCheckPeerName Off\nProxyPass "/" "https://localhost/"',
        ),
    )  # fmt: skip
    apache.restart()

    for hostname in (PROXY, BY_HAND):
        assert not shows_internals(request(f"https://{hostname}/server-status")[1])


def test_added_addresses_see_the_page_by_the_address_of_the_server(
    apache, deploy_cli, sites
) -> None:
    use_old_httpd_conf()
    succeed(deploy_cli("bootstrap-apache", "--additional-ip", OTHER_MACHINE))
    assert "server-info" not in HTTPD_CONF.read_text("utf-8")
    apache.restart()

    for source in ("127.0.0.1", OTHER_MACHINE):
        assert shows_internals(request("https://127.0.0.1/server-status", source=source)[1])
        assert leaks(source) == []
        assert request(f"https://{PROXY}/server-status", source=source)[1].startswith("application")
    assert request("https://127.0.0.1/server-status", source="127.0.0.3")[0] == 403


def test_sp04_added_addresses_work_with_the_file_of_fedora(apache, deploy_cli) -> None:
    # Nothing but the include of the sites has been added to the file of the package.
    before = HTTPD_CONF.read_text("utf-8").splitlines()
    assert not [line for line in before if "server-status" in line]

    succeed(deploy_cli("bootstrap-apache", "--additional-ip", OTHER_MACHINE))

    after = HTTPD_CONF.read_text("utf-8").splitlines()
    added = [line for line in after if line not in before]
    assert len(added) == 3 and added[2].startswith("Define server-status-addresses ")
    assert [line for line in after if line not in added] == before
    apache.restart()
    for source in ("127.0.0.1", OTHER_MACHINE):
        assert shows_internals(request("https://127.0.0.1/server-status", source=source)[1])
    assert request("https://127.0.0.1/server-status", source="127.0.0.3")[0] == 403


def test_plain_bootstrap_closes_both_pages_of_an_old_server(
    apache, old_deploy_cli, deploy_cli, sites
) -> None:
    use_old_httpd_conf()
    succeed(old_deploy_cli("bootstrap-apache"))
    old = HTTPD_CONF.read_bytes()
    apache.restart()
    # This version of Apache passes the addresses on at a proxy, whatever the handler is.
    exposed = [f"{hostname}{page}" for hostname in (WSGI, STATIC, BY_HAND) for page in PAGES]
    assert leaks(OTHER_MACHINE) == exposed

    bootstrapped = deploy_cli("bootstrap-apache")
    succeed(bootstrapped)
    assert "--additional-ip 127.0.0.1" in bootstrapped.stderr
    assert HTTPD_CONF.read_bytes() == old
    apache.restart()

    for source in ("127.0.0.1", OTHER_MACHINE):
        assert leaks(source) == []
        # The list in httpd.conf still applies to the address, but not to the page.
        assert request(f"https://{PROXY}/server-status", source=source)[0] == 200
        assert not shows_internals(request("https://localhost/server-info", source=source)[1])
    assert request(f"https://{PROXY}/server-status", source="127.0.0.3")[0] == 403
    assert shows_internals(request("https://localhost/server-status")[1])
    assert request("https://localhost/server-status", source=OTHER_MACHINE)[0] == 403


def test_documented_command_removes_the_old_blocks(apache, deploy_cli, sites) -> None:
    use_old_httpd_conf()
    command = "deploy bootstrap-apache --additional-ip 127.0.0.1"
    assert f"\n{command}\n" in UPGRADE.read_text("utf-8")
    succeed(deploy_cli(*command.split()[1:]))
    apache.restart()

    assert shows_internals(request("https://localhost/server-status")[1])
    for path in ("/server-status", "/server-info"):
        answer = request(f"https://{PROXY}{path}", source=OTHER_MACHINE)
        assert answer == (200, f"application {path}")


def test_complete_baseline_works_without_a_network(apache, deploy_cli, sites) -> None:
    result = deploy_cli("--json", "bootstrap-apache", "--all")
    succeed(result)
    assert json.loads(result.stdout)["external_ip"] is None
    apache.restart()

    assert leaks() == []
    assert shows_internals(request("https://localhost/server-status")[1])
    assert request("https://localhost/server-status", source=OTHER_MACHINE)[0] == 403


def test_a_site_with_its_own_rules_for_the_address_keeps_them(apache) -> None:
    root = Path("/var/www") / BY_HAND
    write(root / "server-status/index.html", "my page\n")
    write(root / "private/server-status", "private\n")
    apache.add_site(
        BY_HAND,
        handwritten(
            BY_HAND, root, f"<Directory {root}>\nRequire ip {OTHER_MACHINE}\n</Directory>"
        ),
    )
    apache.restart()

    assert request(f"https://{BY_HAND}/server-status/")[0] == 403
    assert request(f"https://{BY_HAND}/server-status/", source=OTHER_MACHINE) == (200, "my page\n")


def test_the_page_works_on_localhost_when_a_site_is_the_default(apache) -> None:
    # Without Fedora's virtual host, requests for localhost reach the first site.
    Path("/etc/httpd/conf.d/ssl.conf").write_text("Listen 443 https\n", encoding="utf-8")
    root = Path("/var/www") / STATIC
    write(root / "index.html", "home\n")
    apache.add_site(STATIC, f"Use StaticVHost {STATIC} {root}")
    apache.restart()

    assert shows_internals(request("https://localhost/server-status")[1])
    assert request("https://localhost/")[1] == "home\n"
    assert request(f"https://{STATIC}/server-status")[0] == 404
