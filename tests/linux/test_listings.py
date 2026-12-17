"""Visitors can list a site's directories only where the operator allows it."""

import re
import subprocess
from pathlib import Path

import pytest

HOSTNAME = "files.example.invalid"
MACROS = Path("/etc/httpd/conf.d/macros.conf")
SECRET = "top-secret"
HIDDEN = (
    ".env", ".a", "..b", ".git/config", "downloads/.env", "downloads/.a",
    "downloads/.git/config", "downloads/.well-known/page.html",
)  # fmt: skip


@pytest.fixture
def create_site(deploy_cli, apache, source_repository):
    """Create a site without index.html in its top directory."""

    def create(*options: str) -> None:
        source = source_repository({"notes.txt": "placeholder\n"})
        created = deploy_cli(
            "create", "static", "files",
            "--hostname", HOSTNAME,
            "--source-type", "local_git",
            "--source", str(source.path),
            "--username", "files",
            *options,
        )  # fmt: skip
        assert created.returncode == 0, created.stderr
        checkout = Path("/home/files/checkout")
        for name in HIDDEN:
            write(checkout / name, SECRET)
        write(checkout / ".well-known/security.txt", "contact\n")
        write(checkout / "downloads/release-with-a-rather-long-file-name.zip", "release\n")
        write(checkout / "downloads/more/deep.txt", "deep\n")
        write(checkout / "pages/index.html", "the page\n")
        write(checkout / "pages/draft.html", "draft\n")
        foreign = Path("/var/www/foreign")
        write(foreign / "file.txt", SECRET)
        for directory in (checkout, checkout / "downloads"):
            (directory / "leak.txt").symlink_to(foreign / "file.txt")
            (directory / "leak").symlink_to(foreign)
        subprocess.run(["chown", "-Rh", "files:files", checkout], check=True)

    return create


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def listed(apache, path: str) -> set[str]:
    """Return the names that the listing of `path` links to."""
    response = apache.get(HOSTNAME, path)
    assert response.status == 200, path
    # Links that start with "?" change the sort order.
    return {link for link in re.findall(r'href="([^"]+)"', response.body) if link[0] != "?"}


def assert_private_files_are_refused(apache) -> None:
    for path in (*HIDDEN, "leak.txt", "leak/", "leak/file.txt", "downloads/leak.txt"):
        response = apache.get(HOSTNAME, f"/{path}")
        assert response.status == 403, path
        assert SECRET not in response.body, path
    for path in ("/.git/", "/downloads/.git/", "/.well-known/", "//.well-known//"):
        assert apache.get(HOSTNAME, path).status == 403, path
    assert apache.get(HOSTNAME, "/.well-known/security.txt").body == "contact\n"


@pytest.mark.parametrize("packaged_defaults", [True, False])
def test_site_with_listings_shows_only_public_names(apache, create_site, packaged_defaults) -> None:
    create_site("--directory-listing")
    if not packaged_defaults:
        # Not every server has these. welcome.conf turns listings off for "/", and
        # autoindex.conf hides some names.
        for name in ("autoindex.conf", "welcome.conf"):
            Path("/etc/httpd/conf.d", name).unlink()
        # An option of the server that would list names which Apache refuses to serve.
        write(Path("/etc/httpd/conf.d/listings.conf"), "IndexOptions +ShowForbidden\n")

    apache.restart()

    assert listed(apache, "/") == {"notes.txt", "downloads/", "pages/"}
    assert listed(apache, "/downloads/") == {
        "/", "more/", "release-with-a-rather-long-file-name.zip",
    }  # fmt: skip
    assert listed(apache, "/downloads/more/") == {"/downloads/", "deep.txt"}
    assert apache.get(HOSTNAME, "/pages/").body == "the page\n"
    assert_private_files_are_refused(apache)


def test_listings_of_one_site_do_not_reach_another(apache, create_site) -> None:
    create_site("--directory-listing")
    write(Path("/srv/quiet/downloads/forgotten.zip"), "upload\n")
    try:
        apache.add_site("quiet.example.invalid", "Use StaticVHost quiet.example.invalid /srv/quiet")
        apache.restart()
        for path in ("/", "/downloads/"):
            assert apache.get("quiet.example.invalid", path).status == 403
    finally:
        subprocess.run(["rm", "-r", "/srv/quiet"], check=True)


def test_site_without_the_option_has_no_listings(apache, create_site) -> None:
    create_site()

    apache.restart()

    for path in ("/", "/downloads/", "/downloads/more/"):
        response = apache.get(HOSTNAME, path)
        assert response.status == 403, path
        assert "deep.txt" not in response.body
    assert apache.get(HOSTNAME, "/downloads/more/deep.txt").body == "deep\n"
    assert apache.get(HOSTNAME, "/pages/").body == "the page\n"
    assert_private_files_are_refused(apache)


def test_macros_from_before_the_option_keep_the_site_up_without_listings(
    apache, create_site
) -> None:
    create_site("--directory-listing")
    current = MACROS.read_text(encoding="utf-8")
    older = re.sub(r"(?ms)^ *<IfDefine listing-.*?</IfDefine>\n", "", current)
    assert older != current
    MACROS.write_text(older, encoding="utf-8")

    apache.restart()

    assert apache.get(HOSTNAME, "/downloads/").status == 403
    assert apache.get(HOSTNAME, "/downloads/more/deep.txt").body == "deep\n"
    assert_private_files_are_refused(apache)
