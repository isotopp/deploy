"""No site publishes a hidden name, unless the operator allows it."""

from __future__ import annotations

import json
import re
import shutil
import socket
import ssl
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_served_files import HIDDEN_PATHS, SECRET, make_wsgi_application, write, write_site

SITE_TYPES = Path(__file__).parents[2] / "docs/04-site-types.md"
HOSTNAME = "app.example.invalid"
PORT = 8099

# Addresses with a hidden part, in spellings that an application could understand.
HIDDEN_ADDRESSES = (
    "/.env",
    "/.git/config",
    "/sub/.git/HEAD",
    "/%2Egit/config",
    "/sub/../.env",
    "/.env?page=1",
    "/.well-known/.env",
    "/.well-known-backup/page.html",
    "/sub/.well-known/page.html",
)
# Apache leaves these for the application to decode, where it passes them on at all.
ENCODED_SLASHES = ("/sub%2F.env", "/sub%2F%2Eenv", "/.git%2Fconfig", "/.well-known%2F.env")
VISIBLE_ADDRESSES = (
    "/",
    "/page.v1.html",
    "/a..b",
    "/?file=/.env",
    "/search?q=.git/config&next=/.x",
    "/.well-known/webfinger?resource=acct:a@example.net",
    "/.well-known/sub/page.html",
)


@pytest.fixture
def backend(linux_container: None) -> Iterator[None]:
    """An application on a port of this server that answers with the address it got."""

    class Echo(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = f"application {self.path}".encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", PORT), Echo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield
    server.shutdown()
    server.server_close()


def store(name: str, **fields: object) -> None:
    record = {
        "project": name,
        "hostname": HOSTNAME,
        "source_type": "git",
        "source": "https://git.example.net/app.git",
        "username": name,
        "home": f"/home/{name}",
        "project_dir": "checkout",
        **fields,
    }
    write(Path("/etc/projects") / name, json.dumps(record))


def succeed(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, result.stderr


def statuses(apache, paths, hostname: str = HOSTNAME) -> dict[str, int]:
    return {path: apache.get(hostname, path).status for path in paths}


def raw_status(target: str) -> int:
    """Send a request line that curl would change."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with (
        socket.create_connection(("127.0.0.1", 443), timeout=10) as plain,
        context.wrap_socket(plain, server_hostname=HOSTNAME) as connection,
    ):
        request = f"GET {target} HTTP/1.1\r\nHost: {HOSTNAME}\r\nConnection: close\r\n\r\n"
        connection.sendall(request.encode())
        answer = connection.makefile("rb").read().decode()
    assert SECRET not in answer
    return int(answer.split()[1])


# Sites that the operator wrote by hand


def handwritten(hostname: str, root: Path, body: str) -> str:
    """A virtual host with its own rules, without the macros of deploy."""
    return (
        f"<VirtualHost *:443>\nServerName {hostname}\nSSLEngine On\nDocumentRoot {root}\n"
        f"{body}\n</VirtualHost>"
    )


def granted(root: Path) -> str:
    return f"<Directory {root}>\nRequire all granted\n</Directory>"


@pytest.fixture
def root(linux_container: None) -> Iterator[Path]:
    root = Path("/srv/by-hand")
    write_site(root)
    yield root
    shutil.rmtree(root)


@pytest.mark.parametrize(
    "body",
    [
        "<Directory {root}>\nRequire all granted\n</Directory>",
        '<Location "/">\nRequire all granted\n</Location>',
        "<Directory {root}>\nRequire all granted\n</Directory>\n"
        '<FilesMatch ".">\nRequire all granted\n</FilesMatch>',
        "<Directory {root}>\nOrder allow,deny\nAllow from all\nSatisfy Any\n</Directory>",
        "<Directory {root}>\nAllowOverride All\nRequire all granted\n</Directory>",
    ],
    ids=["directory", "location", "files", "apache-2.2", "htaccess"],
)
def test_handwritten_site_cannot_publish_hidden_files_by_accident(apache, root, body) -> None:
    if "AllowOverride" in body:
        write(root / ".htaccess", '<Files "*">\nRequire all granted\n</Files>\n')
        write(root / ".hidden/.htaccess", "Require all granted\n")
    apache.add_site(HOSTNAME, handwritten(HOSTNAME, root, body.format(root=root)))

    apache.restart()

    refused = statuses(apache, HIDDEN_PATHS)
    assert {path: status for path, status in refused.items() if status != 403} == {}
    assert apache.get(HOSTNAME, "/.git%2fconfig").status in (403, 404)
    for path in ("/index.html", "/sub/page.v1.html", "/.well-known/security.txt"):
        assert apache.get(HOSTNAME, path).body == f"public {path[1:]}\n"


def test_custom_project_is_protected(apache, deploy_cli, root, tmp_path) -> None:
    fragment = tmp_path / "site.conf"
    fragment.write_text(handwritten(HOSTNAME, root, granted(root)), encoding="utf-8")
    succeed(deploy_cli(
        "create", "custom", "byhand", "--hostname", HOSTNAME, "--config-file", str(fragment),
    ))  # fmt: skip

    apache.restart()

    assert set(statuses(apache, HIDDEN_PATHS).values()) == {403}
    assert apache.get(HOSTNAME, "/index.html").status == 200


def test_default_site_is_protected(apache) -> None:
    write_site(Path("/var/www/html"))

    apache.restart()

    assert set(statuses(apache, HIDDEN_PATHS, "localhost").values()) == {403}
    assert apache.get("localhost", "/index.html").body == "public index.html\n"
    assert apache.get("localhost", "/.well-known/security.txt").status == 200


def test_directories_outside_the_document_root_are_protected(apache, root) -> None:
    challenges = root / "shared/.well-known/acme-challenge"
    write(challenges / "token", "answer\n")
    write(challenges / ".token", f"{SECRET}\n")
    write(root / ".private/photo.txt", f"{SECRET}\n")
    apache.add_site(
        HOSTNAME,
        handwritten(
            HOSTNAME,
            Path("/var/www/html"),
            f"{granted(root)}\n"
            f"Alias /files {root}\n"
            f"Alias /photos {root}/.private\n"
            f"Alias /challenges {challenges}\n"
            f"Alias /.well-known/acme-challenge {challenges}\n"
            f"Alias /.well-known/photos {root}/.private",
        ),
    )

    apache.restart()

    refused = [f"/files{path}" for path in HIDDEN_PATHS]
    # The last one is hidden by the directory, not by the address.
    refused += ["/.well-known/acme-challenge/.token", "/photos/photo.txt"]
    refused += ["/.well-known/photos/photo.txt", "/challenges/token"]
    assert {p: s for p, s in statuses(apache, refused).items() if s != 403} == {}
    assert apache.get(HOSTNAME, "/files/index.html").body == "public index.html\n"
    assert apache.get(HOSTNAME, "/.well-known/acme-challenge/token").body == "answer\n"


@pytest.mark.parametrize("macro", [False, True])
def test_document_root_below_a_hidden_directory_works(apache, root, macro) -> None:
    site = root / ".sites/www"
    write_site(site)
    body = f"Use ServeFiles {site}" if macro else granted(site)
    apache.add_site(HOSTNAME, handwritten(HOSTNAME, site, body))

    apache.restart()

    assert set(statuses(apache, HIDDEN_PATHS).values()) == {403}
    assert apache.get(HOSTNAME, "/index.html").body == "public index.html\n"
    assert apache.get(HOSTNAME, "/.well-known/security.txt").status == 200


def test_documented_example_allows_one_name(apache) -> None:
    blocks = re.findall(r"^```apache\n(.*?)^```", SITE_TYPES.read_text("utf-8"), re.S | re.M)
    (example,) = [block for block in blocks if "<If " in block]
    site = Path("/var/www/www.example.net")
    write_site(site)
    write(site / ".config.json", "settings\n")
    write(site / "sub/.config.json", f"{SECRET}\n")
    write(site / ".config.json.bak", f"{SECRET}\n")
    write(site / ".downloads/tool.sh", "a tool\n")
    write(site / "sub/.downloads/tool.sh", f"{SECRET}\n")
    apache.add_site("www.example.net", example)

    apache.restart()

    assert apache.get("www.example.net", "/.config.json").body == "settings\n"
    assert apache.get("www.example.net", "/.downloads/tool.sh").body == "a tool\n"
    others = ("/sub/.config.json", "/.config.json.bak", "/sub/.downloads/tool.sh")
    refused = statuses(apache, (*HIDDEN_PATHS, *others), "www.example.net")
    assert set(refused.values()) == {403}


def test_configuration_of_the_distribution_keeps_working(apache, root) -> None:
    write(root / ".htaccess", "# private\n")
    apache.add_site(HOSTNAME, handwritten(HOSTNAME, root, granted(root)))

    apache.restart()

    # welcome.conf shows a page whose address is hidden, but not its file.
    assert "Test Page" in apache.get("localhost", "/").body
    assert apache.get(HOSTNAME, "/icons/README").status == 200
    assert apache.get(HOSTNAME, "/.htaccess").status == 403


def test_link_with_a_visible_name_publishes_a_hidden_file(apache, root) -> None:
    (root / "settings.txt").symlink_to(".env")
    apache.add_site(HOSTNAME, handwritten(HOSTNAME, root, f"Use ServeFiles {root}"))

    apache.restart()

    # The documentation warns about this.
    assert apache.get(HOSTNAME, "/settings.txt").body == f"{SECRET}\n"
    assert apache.get(HOSTNAME, "/.env").status == 403


# Applications


@pytest.fixture
def go_site(deploy_cli, apache, backend):
    def restart(**fields: object) -> None:
        store("wiki", type="go_site", upstream_port=PORT, **fields)
        succeed(deploy_cli("restart", "wiki"))
        apache.restart()

    return restart


def test_go_site_refuses_hidden_addresses(apache, go_site) -> None:
    go_site()

    refused = statuses(apache, (*HIDDEN_ADDRESSES, *ENCODED_SLASHES))
    assert {path: status for path, status in refused.items() if status != 403} == {}
    for path in (*VISIBLE_ADDRESSES, "/a%2Fb"):
        assert apache.get(HOSTNAME, path).body == f"application {path}"
    # Apache shortens these to "/" or "/x", but the application may read "/.git/config".
    # Servers also disagree about what follows a "#". Browsers send neither.
    for target in ("/sub%2f%2eenv", "//.git//config", "/x#/../.env", "/x?#/../../.env", f"https://{HOSTNAME}/.env",
                   "/.git%2Fconfig%2Fx/..", "/.git%2fconfig/%2e%2E/x"):  # fmt: skip
        assert raw_status(target) in (400, 403), target


def test_go_site_with_the_option_gets_every_address(apache, go_site) -> None:
    go_site(allow_dotfiles=True)

    for path in (*HIDDEN_ADDRESSES, *ENCODED_SLASHES, *VISIBLE_ADDRESSES):
        assert apache.get(HOSTNAME, path).body == f"application {path}"


def test_proxy_site_passes_every_address_unchanged(apache, deploy_cli, backend) -> None:
    succeed(deploy_cli(
        "create", "proxy", "backend", "--hostname", HOSTNAME, "--upstream-port", str(PORT),
    ))  # fmt: skip
    # Another site's setting must not reach this one.
    store("wiki", type="go_site", upstream_port=PORT, hostname="wiki.example.invalid")
    succeed(deploy_cli("restart", "wiki"))

    apache.restart()

    for path in (*HIDDEN_ADDRESSES, *ENCODED_SLASHES, *VISIBLE_ADDRESSES):
        assert apache.get(HOSTNAME, path).body == f"application {path}"
    assert apache.get("wiki.example.invalid", "/.env").status == 403


@pytest.mark.parametrize("allowed", [False, True])
def test_wsgi_site_and_hidden_addresses(apache, deploy_cli, allowed) -> None:
    make_wsgi_application("app")
    store("app", type="wsgi_site", **({"allow_dotfiles": True} if allowed else {}))
    succeed(deploy_cli("restart", "app"))

    apache.restart()

    for path in HIDDEN_ADDRESSES:
        response = apache.get(HOSTNAME, path)
        assert response.status == (200 if allowed else 403), path
        assert response.body.startswith("application /") is allowed
    for path in VISIBLE_ADDRESSES:
        assert apache.get(HOSTNAME, path).body == f"application {path.partition('?')[0]}"
    for target in ("/x#/../.env", "/x?#/../../.env"):
        assert allowed or raw_status(target) in (400, 403), target
    # Apache serves /static from the checkout, so the option does not open it.
    assert set(statuses(apache, [f"/static{path}" for path in HIDDEN_PATHS]).values()) == {403}
    assert apache.get(HOSTNAME, "/static/index.html").status == 200


# Upgrades


@pytest.mark.parametrize("allowed", [False, True])
def test_sites_start_with_the_macros_of_1_0_5(
    apache, deploy_cli, old_deploy_cli, backend, allowed
) -> None:
    option = {"allow_dotfiles": True} if allowed else {}
    make_wsgi_application("app")
    store("app", type="wsgi_site", hostname="wsgi.example.invalid", **option)
    store("wiki", type="go_site", upstream_port=PORT, **option)
    succeed(old_deploy_cli("bootstrap-apache"))
    succeed(deploy_cli("restart", "app"))
    succeed(deploy_cli("restart", "wiki"))

    apache.restart()

    for hostname in (HOSTNAME, "wsgi.example.invalid"):
        assert apache.get(hostname, "/page").body == "application /page"

    succeed(deploy_cli("bootstrap-apache"))
    apache.restart()

    for hostname in (HOSTNAME, "wsgi.example.invalid"):
        assert apache.get(hostname, "/page").body == "application /page"
        assert apache.get(hostname, "/.env").status == (200 if allowed else 403)


def test_site_files_of_1_0_5_start_with_the_new_macros(
    apache, deploy_cli, old_deploy_cli, backend
) -> None:
    make_wsgi_application("app")
    store("app", type="wsgi_site", hostname="wsgi.example.invalid")
    store("wiki", type="go_site", upstream_port=PORT)
    succeed(old_deploy_cli("restart", "app"))
    succeed(old_deploy_cli("restart", "wiki"))

    apache.restart()

    assert apache.get("wsgi.example.invalid", "/page").body == "application /page"
    assert apache.get("wsgi.example.invalid", "/.env").status == 403
    # The old site file looks like that of a proxy site, until this command rewrites it.
    assert apache.get(HOSTNAME, "/.env").status == 200
    succeed(deploy_cli("restart", "wiki"))
    apache.restart()
    assert apache.get(HOSTNAME, "/.env").status == 403
