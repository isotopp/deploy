"""A site that replaces its checkout with a link gains nothing: not in `delete`, not in Apache."""

from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import subprocess
import tarfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_served_files import make_wsgi_application

HOSTNAME = "blog.example.org"
RECORD = Path("/etc/projects/blog")
SITE_FILE = Path("/etc/httpd/conf.sites.d") / f"{HOSTNAME}.conf"
MACROS = Path("/etc/httpd/conf.d/macros.conf")
HOME = Path("/home/blog")
BACKUPS = Path("/var/backups/deploy")
SECRET = "only for Apache"


def succeed(result: subprocess.CompletedProcess[str]) -> str:
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout + result.stderr


def as_site(script: str, user: str = "blog") -> None:
    subprocess.run(["sudo", "-u", user, "sh", "-ec", script], cwd="/", check=True)


def link_checkout(target: str) -> None:
    subprocess.run(
        ["sudo", "-u", "blog", "sh", "-ec", 'mv ~/checkout ~/old; ln -s "$1" ~/checkout', "sh",
         target],
        cwd="/", check=True,
    )  # fmt: skip


def account_exists() -> bool:
    return "blog" in {user.pw_name for user in pwd.getpwall()}


def saved() -> set[str]:
    [archive] = BACKUPS.iterdir()
    with tarfile.open(archive) as tar:
        return set(tar.getnames())


@pytest.fixture
def create(apache, deploy_cli, source_repository):
    source = source_repository({"index.html": "hello\n", "www/page.html": "page\n"}).path

    def create(*options: str) -> None:
        succeed(deploy_cli(
            "create", "static", "blog", "--hostname", HOSTNAME, "--source-type", "local_git",
            "--source", str(source), "--username", "blog", *options,
        ))  # fmt: skip

    return create


@pytest.fixture
def blog(create) -> None:
    create()


@pytest.fixture
def places() -> Iterator[Path]:
    """A directory for data outside the homes, removed afterwards."""
    path = Path("/srv/places")
    path.mkdir()
    yield path
    shutil.rmtree(path)


@pytest.fixture
def private(places) -> Path:
    """Files that Apache can read and the site cannot."""
    path = places / "private"
    path.mkdir()
    (path / "secret.txt").write_text(SECRET)
    for entry, mode in ((path, 0o750), (path / "secret.txt", 0o640)):
        os.chown(entry, 0, pwd.getpwnam("apache").pw_gid)
        entry.chmod(mode)
    return path


# delete


def change_record(**fields: object) -> None:
    record = json.loads(RECORD.read_text())
    record.update(fields)
    RECORD.write_text(json.dumps({k: v for k, v in record.items() if v is not None}))


@pytest.mark.parametrize("record", ["new", "legacy"])
@pytest.mark.parametrize("name", ["data", "x;touch PWNED;", "two\nlines\x1b[2J"])
def test_se01_delete_neither_saves_nor_names_for_removal_what_a_link_leads_to(
    deploy_cli, blog, places, name, record
) -> None:
    other = places / name
    other.mkdir()
    (other / "database").write_text("precious")
    link_checkout(str(other))
    if record == "legacy":
        change_record(home=None, project_dir=str(HOME / "checkout"))

    output = succeed(deploy_cli("delete", "blog"))

    assert not account_exists() and not RECORD.exists() and not HOME.exists()
    assert (other / "database").read_text() == "precious"
    assert "rm -rf" not in output
    assert "\x1b" not in output
    assert not [line for line in output.splitlines() if line.startswith("lines")]
    names = saved()
    assert "home/blog/old/index.html" in names and "home/blog/checkout" in names
    assert not [entry for entry in names if entry.startswith("srv")]
    # The operator learns that the backup lacks something.
    assert "/home/blog/checkout is a symbolic link" in output


def test_the_commands_for_an_adopted_site_do_not_follow_the_link_either(
    deploy_cli, blog, places
) -> None:
    (places / "database").write_text("precious")
    link_checkout(str(places))
    change_record(managed_user=False)

    output = succeed(deploy_cli("delete", "blog"))

    assert "/home/blog/checkout is a symbolic link" in output
    commands = [line for line in output.splitlines() if line.startswith("  ")]
    assert "userdel -r blog" in commands[-1] and "srv/places" not in "".join(commands)


@pytest.mark.parametrize("target", ["/", "/home", "/var/backups", "/srv/missing", "checkout"])
def test_se01_no_link_keeps_the_account(deploy_cli, blog, target) -> None:
    subprocess.run(["useradd", "-m", "friend"], check=True)
    link_checkout(target)

    succeed(deploy_cli("delete", "blog"))

    assert not account_exists() and not RECORD.exists() and not HOME.exists()
    assert not [entry for entry in saved() if entry.startswith(("home/friend", "etc/passwd"))]


def test_se01_a_linked_directory_above_the_checkout_is_not_followed(
    deploy_cli, blog, places
) -> None:
    (places / "site").mkdir()
    (places / "site/database").write_text("precious")
    as_site(f"mkdir ~/www; mv ~/checkout ~/www/site; mv ~/www ~/old; ln -s {places} ~/www")
    change_record(project_dir="www/site")

    output = succeed(deploy_cli("delete", "blog"))

    assert "rm -rf" not in output and "/home/blog/www is a symbolic link" in output
    assert not [entry for entry in saved() if entry.startswith("srv")]
    assert (places / "site/database").exists()


def test_se01_a_home_inside_the_home_of_the_account_is_not_followed(
    deploy_cli, create, places
) -> None:
    """The account's user can replace it, although the operator named it."""
    create("--home", "/home/blog/www")
    (places / "database").write_text("precious")
    as_site(f"mv ~/www ~/old; ln -s {places} ~/www")

    output = succeed(deploy_cli("delete", "blog"))

    assert "rm -rf" not in output and not account_exists()
    assert not [entry for entry in saved() if entry.startswith("srv")]


@pytest.fixture
def outside(deploy_cli, blog, places) -> Path:
    """A site as old records describe it: the checkout is not in the home."""
    area = places / "area"
    (area / "sites").mkdir(parents=True)
    shutil.move(HOME / "checkout", area / "sites/blog")
    subprocess.run(["chown", "-R", "blog:blog", area], check=True)
    change_record(home=None, project_dir=str(area / "sites/blog"))
    return area


def test_a_checkout_that_the_record_puts_elsewhere_is_saved(deploy_cli, outside) -> None:
    output = succeed(deploy_cli("delete", "blog"))

    assert "srv/places/area/sites/blog/index.html" in saved()
    assert f"rm -rf --one-file-system {outside}/sites/blog" in output


def test_se01_the_directory_of_such_a_checkout_cannot_be_exchanged(
    deploy_cli, outside, places
) -> None:
    (places / "others/blog").mkdir(parents=True)
    (places / "others/blog/database").write_text("precious")
    as_site(f"mv {outside}/sites {outside}/old; ln -s {places}/others {outside}/sites")

    output = succeed(deploy_cli("delete", "blog"))

    assert "rm -rf" not in output and f"{outside}/sites is a symbolic link" in output
    assert not [entry for entry in saved() if "database" in entry]


def test_a_moved_directory_of_root_is_not_trusted(deploy_cli, blog, places) -> None:
    """Older versions left directories of root in homes. The site can give them a new name."""
    (places / "database").write_text("precious")
    (HOME / "left").mkdir(mode=0o755)
    (HOME / "left/checkout").symlink_to(places)
    as_site("mv ~/left ~/sites")
    change_record(home=None, project_dir=str(HOME / "sites/checkout"))

    output = succeed(deploy_cli("delete", "blog"))

    assert "rm -rf" not in output and "sites/checkout is a symbolic link" in output
    assert not [entry for entry in saved() if "database" in entry]


def test_se01_an_exchange_after_the_plan_changes_nothing(
    deploy_cli, outside, places, systemctl
) -> None:
    """Until its programs have ended, the site can still change its directories."""
    (places / "others/blog").mkdir(parents=True)
    (places / "others/blog/database").write_text("precious")
    stub = systemctl.directory / "systemctl"
    stub.write_text(
        f"#!/bin/sh\n[ -L {outside}/sites ] || {{ mv {outside}/sites {outside}/old; "
        f"sudo -u blog ln -s {places}/others {outside}/sites; }}\n"
    )

    output = succeed(deploy_cli("delete", "blog"))

    assert (outside / "sites").is_symlink()
    assert "rm -rf" not in output
    assert not [entry for entry in saved() if "database" in entry]


def test_se01_a_hidden_home_of_another_account_still_counts(deploy_cli, blog) -> None:
    subprocess.run(["useradd", "-M", "-d", "/home/blog/friend", "friend"], check=True)
    as_site("mkdir ~/friend; mv ~/friend ~/elsewhere; ln -s /tmp ~/friend")

    output = succeed(deploy_cli("delete", "blog"))

    assert "account friend" in output and account_exists()


# Apache


def restart(apache, deploy_cli) -> None:
    succeed(deploy_cli("restart", "blog"))
    apache.restart()


def test_se04_a_replaced_checkout_publishes_nothing(apache, blog, private) -> None:
    apache.restart()
    assert apache.get(HOSTNAME, "/index.html").body == "hello\n"

    link_checkout(str(private))

    assert apache.get(HOSTNAME, "/secret.txt").status == 403


def test_se04_a_replaced_directory_above_the_checkout(apache, create, private) -> None:
    create("--home", "/home/blog/www")
    as_site("chmod 711 ~")
    apache.restart()
    assert apache.get(HOSTNAME, "/index.html").body == "hello\n"

    (private / "checkout").mkdir()
    (private / "checkout/secret.txt").write_text(SECRET)
    private.chmod(0o755)
    as_site(f"mv ~/www ~/old; ln -s {private} ~/www")

    assert apache.get(HOSTNAME, "/secret.txt").status == 403


def test_a_link_to_a_directory_of_the_site_still_works(apache, blog) -> None:
    apache.restart()
    as_site("mv ~/checkout ~/release-2; ln -s release-2 ~/checkout")
    assert apache.get(HOSTNAME, "/index.html").body == "hello\n"


def test_a_home_that_root_linked_to_another_disk_still_works(
    apache, deploy_cli, blog, places, private
) -> None:
    shutil.move(HOME, places / "blog")
    HOME.symlink_to(places / "blog")
    restart(apache, deploy_cli)
    assert apache.get(HOSTNAME, "/index.html").body == "hello\n"

    link_checkout(str(private))

    assert apache.get(HOSTNAME, "/secret.txt").status == 403


def test_links_in_directories_of_root_still_work(apache, deploy_cli, blog, places) -> None:
    """Root may put the checkout on another disk, too, where only root can put a link."""
    shutil.move(HOME / "checkout", places / "data")
    (places / "link").symlink_to(places / "data")
    change_record(home=None, project_dir=str(places / "link"))
    restart(apache, deploy_cli)
    assert apache.get(HOSTNAME, "/index.html").body == "hello\n"


def test_the_documented_command_keeps_a_link_that_root_made_in_the_home(
    apache, blog, places
) -> None:
    shutil.move(HOME / "checkout", places / "data")
    (HOME / "checkout").symlink_to(places / "data")
    apache.restart()
    assert apache.get(HOSTNAME, "/index.html").status == 403

    text = (Path(__file__).parents[2] / "docs/04-site-types.md").read_text(encoding="utf-8")
    [command] = re.findall(r"(?m)^chown -h .*$", text)
    subprocess.run(["bash", "-ec", command], check=True)

    assert apache.get(HOSTNAME, "/index.html").body == "hello\n"


def test_se04_other_sites_keep_their_links(apache, blog, places) -> None:
    """A site file written by hand or by an older version does not name the directory."""
    other = places / "other"
    other.mkdir()
    (other / "index.html").write_text("other\n")
    (HOME / "linked").symlink_to(other)
    os.chown(HOME / "linked", *pwd.getpwnam("blog")[2:4], follow_symlinks=False)
    apache.add_site("old.example.org", f"Use StaticVHost old.example.org {HOME}/linked")
    apache.restart()

    assert apache.get("old.example.org", "/index.html").body == "other\n"
    assert apache.get(HOSTNAME, "/index.html").body == "hello\n"


@pytest.mark.parametrize("version", ["1.0.5", "without the name"])
def test_a_new_site_file_works_with_older_macros(
    apache, old_deploy_cli, blog, version
) -> None:
    if version == "1.0.5":
        succeed(old_deploy_cli("bootstrap-apache"))
    else:
        text = re.sub(r"(?m)^ *Use CheckLinks .*\n", "", MACROS.read_text())
        assert text != MACROS.read_text()
        MACROS.write_text(text)
    assert "Define check-links-" in SITE_FILE.read_text()
    apache.restart()
    assert apache.get(HOSTNAME, "/index.html").body == "hello\n"


@pytest.fixture
def application(apache, deploy_cli) -> None:
    """A WSGI site as `create` leaves it, without the network that `uv sync` needs."""
    make_wsgi_application("blog")
    RECORD.parent.mkdir(exist_ok=True)
    RECORD.write_text(json.dumps({
        "type": "wsgi_site", "project": "blog", "hostname": HOSTNAME, "source_type": "git",
        "source": "https://git.example.net/blog.git", "username": "blog", "home": "/home/blog",
        "project_dir": "checkout",
    }))  # fmt: skip
    restart(apache, deploy_cli)


@pytest.mark.parametrize("replaced", ["checkout", "checkout/blog", "checkout/blog/static"])
def test_se04_static_files_of_an_application(apache, application, private, replaced) -> None:
    assert apache.get(HOSTNAME, "/anything").body.startswith("application")
    private.chmod(0o755)
    for name in ("blog/static", "static", "."):
        (private / name).mkdir(parents=True, exist_ok=True)
        (private / name / "secret.txt").write_text(SECRET)

    as_site(f"mv ~/{replaced} ~/old; ln -s {private} ~/{replaced}")

    assert apache.get(HOSTNAME, "/static/secret.txt").status == 403


def test_the_script_of_an_application_is_read_with_the_rights_of_the_site(
    apache, application, private
) -> None:
    script = private / "other.wsgi"
    script.write_text(f"raise SystemExit({SECRET!r})\n")
    script.chmod(0o640)
    os.chown(script, 0, pwd.getpwnam("apache").pw_gid)
    as_site(f"mv ~/checkout/app.wsgi ~/old.wsgi; ln -s {script} ~/checkout/app.wsgi")

    answer = apache.get(HOSTNAME, "/")

    assert answer.status in (403, 500) and SECRET not in answer.body
