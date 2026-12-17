"""Visitors of a generated site reach the website and nothing else."""

import subprocess
from pathlib import Path

import pytest

SECRET = "top-secret"

HIDDEN_PATHS = (
    "/.git/config",
    "/.git/",
    "/.git",
    "/.env",
    "/.hidden/page.html",
    "/sub/.git/HEAD",
    "/sub/.env",
    "/sub/deeper/.env",
    # Other spellings of the same files.
    "/%2egit/config",
    "/%2Eenv",
    "/sub/%2e%67it/HEAD",
    "//.git/config",
    "/sub//.env",
    "/./.env",
    "/sub/../.env",
    "/sub/%2e%2e/.env",
    "/.well-known/../.env",
    "/a%0ab/.env",
    # Only the top-level .well-known is public, and only its visible names.
    "/.well-known/.env",
    "/.well-known/sub/.env",
    "/.well-known-backup/page.html",
    "/sub/.well-known/page.html",
)

# The path below the document root behind each public request.
PUBLIC_PATHS = {
    "/index.html": "index.html",
    "/": "index.html",
    "/sub/page.v1.html": "sub/page.v1.html",
    "/.well-known/security.txt": ".well-known/security.txt",
    "/.well-known/sub/page.html": ".well-known/sub/page.html",
}


def write_site(root: Path) -> None:
    hidden = (
        ".env", ".hidden/page.html", "sub/.git/HEAD", "sub/.env", "sub/deeper/.env",
        ".git/config", "a\nb/.env", ".well-known/.env", ".well-known/sub/.env",
        ".well-known-backup/page.html", "sub/.well-known/page.html",
    )  # fmt: skip
    for name in hidden:
        write(root / name, f"{SECRET}\n")
    for name in PUBLIC_PATHS.values():
        write(root / name, f"public {name}\n")
    write(root / "listing" / "forgotten-upload.zip", "upload\n")


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def add_symlinks(root: Path, owner: str) -> None:
    """Add links to a file of the same owner and to a file of somebody else."""
    (root / "own.txt").symlink_to("index.html")
    foreign = Path("/var/www/foreign")
    write(foreign / "file.txt", f"{SECRET}\n")
    (root / "leak.txt").symlink_to(foreign / "file.txt")
    (root / "leak").symlink_to(foreign)
    for link in ("own.txt", "leak.txt", "leak"):
        subprocess.run(["chown", "-h", f"{owner}:{owner}", root / link], check=True)


def add_user(name: str) -> Path:
    subprocess.run(["useradd", "--create-home", name], check=True)
    home = Path("/home") / name
    home.chmod(0o755)
    return home


def assert_only_the_website_is_public(
    apache, hostname: str, *, prefix: str = "", public: dict[str, str] = PUBLIC_PATHS
) -> None:
    for path, name in public.items():
        response = apache.get(hostname, prefix + path)
        assert (response.status, response.body) == (200, f"public {name}\n"), path
    assert apache.get(hostname, f"{prefix}/own.txt").body == "public index.html\n"

    refused = (*HIDDEN_PATHS, "/leak.txt", "/leak/file.txt", "/listing/")
    responses = {path: apache.get(hostname, prefix + path) for path in refused}
    reached = {path: r.status for path, r in responses.items() if r.status != 403}
    assert reached == {}
    # Apache answers "not found" to an encoded slash.
    assert apache.get(hostname, f"{prefix}/.git%2fconfig").status in (403, 404)
    for path, response in responses.items():
        assert SECRET not in response.body, path
        assert "forgotten-upload" not in response.body, path


def test_static_site_publishes_only_the_website(deploy_cli, apache, source_repository) -> None:
    source = source_repository({"index.html": "placeholder\n"})
    created = deploy_cli(
        "create", "static", "shop",
        "--hostname", "shop.example.invalid",
        "--source-type", "local_git",
        "--source", str(source.path),
        "--username", "shop",
    )  # fmt: skip
    assert created.returncode == 0, created.stderr
    checkout = Path("/home/shop/checkout")
    write_site(checkout)
    subprocess.run(["chown", "-R", "shop:shop", checkout], check=True)
    add_symlinks(checkout, "shop")

    apache.restart()

    assert_only_the_website_is_public(apache, "shop.example.invalid")


def test_plain_virtual_host_publishes_only_the_website(apache) -> None:
    root = Path("/var/www/plain.example.invalid")
    write_site(root)
    subprocess.run(["useradd", "plain"], check=True)
    subprocess.run(["chown", "-R", "plain:plain", root], check=True)
    add_symlinks(root, "plain")
    apache.add_site("plain.example.invalid", "Use VHost plain.example.invalid")

    apache.restart()

    assert_only_the_website_is_public(apache, "plain.example.invalid")


def make_wsgi_application(name: str) -> Path:
    """Lay out an application as `deploy create wsgi` does, without the network."""
    appdir = add_user(name) / "checkout"
    write(
        appdir / "app.wsgi",
        "def application(environ, start_response):\n"
        "    start_response('200 OK', [('Content-Type', 'text/plain')])\n"
        "    return [('application ' + environ['PATH_INFO']).encode()]\n",
    )
    write(appdir / ".env", f"{SECRET}\n")
    write(appdir / "settings.py", f"PASSWORD = '{SECRET}'\n")
    write_site(appdir / name / "static")
    venv = ["/usr/bin/python3", "-m", "venv", "--without-pip", appdir / "venv"]
    subprocess.run(venv, check=True)
    subprocess.run(["chown", "-R", f"{name}:{name}", appdir], check=True)
    add_symlinks(appdir / name / "static", name)
    return appdir


def test_wsgi_site_publishes_static_files_and_the_application(apache) -> None:
    hostname = "app.example.invalid"
    appdir = make_wsgi_application("app")
    apache.add_site(hostname, f"Use PyApp {hostname} app {appdir} app app")

    apache.restart()

    static_public = {path: name for path, name in PUBLIC_PATHS.items() if ".well" not in path}
    assert_only_the_website_is_public(apache, hostname, prefix="/static", public=static_public)
    # Static files have no .well-known exception: that name is special only at the top.
    assert apache.get(hostname, "/static/.well-known/security.txt").status == 403
    # The application answers every other address, hidden names included.
    for path in ("/", "/users/.profile", "/.well-known/webfinger", "/.env", "/settings.py"):
        response = apache.get(hostname, path)
        assert (response.status, response.body) == (200, f"application {path}")


def test_wsgi_site_without_its_application_does_not_publish_the_source(apache) -> None:
    hostname = "app.example.invalid"
    appdir = make_wsgi_application("app")
    macros = Path("/etc/httpd/conf.d/macros.conf")
    text = macros.read_text(encoding="utf-8")
    assert "        WSGIScriptAlias " in text
    broken = text.replace("        WSGIScriptAlias ", "        #WSGIScriptAlias ")
    macros.write_text(broken, encoding="utf-8")
    apache.add_site(hostname, f"Use PyApp {hostname} app {appdir} app app")

    apache.restart()

    for path in ("/.env", "/settings.py", "/app/static/.env", "/venv/pyvenv.cfg"):
        response = apache.get(hostname, path)
        assert response.status in (403, 404), path
        assert SECRET not in response.body, path


def test_proxied_site_leaves_hidden_names_to_its_backend(apache) -> None:
    apache.add_site(
        "backend.example.invalid",
        "Listen 127.0.0.1:8099\n"
        "<VirtualHost 127.0.0.1:8099>\n"
        "    Redirect 410 /\n"
        "</VirtualHost>",
    )
    apache.add_site("proxy.example.invalid", "Use ProxyVHost proxy.example.invalid 8099")

    apache.restart()

    assert apache.get("proxy.example.invalid", "/.env").status == 410


def test_certificate_challenges_are_answered(apache) -> None:
    hostname = "plain.example.invalid"
    write_site(Path("/var/www") / hostname)
    apache.add_site(
        hostname,
        f"MDCertificateAgreement accepted\nMDomain {hostname}\nUse VHost {hostname}",
    )
    # mod_md keeps the answer for the certificate authority here.
    challenges = Path("/var/lib/httpd/md/challenges")
    write(challenges / hostname / "acme-http-01.txt", "challenge-answer")
    subprocess.run(["chown", "-R", "apache:apache", challenges], check=True)

    apache.restart()

    response = apache.get(hostname, "/.well-known/acme-challenge/token", scheme="http")
    assert (response.status, response.body) == (200, "challenge-answer")


@pytest.mark.parametrize("path", ["/.env", "/index.html"])
def test_unencrypted_site_only_redirects(apache, path) -> None:
    write_site(Path("/var/www/plain.example.invalid"))
    apache.add_site("plain.example.invalid", "Use VHost plain.example.invalid")

    apache.restart()

    assert apache.get("plain.example.invalid", path, scheme="http").status == 301
