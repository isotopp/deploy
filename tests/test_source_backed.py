from deploy.command_common import CommonOptions
from deploy.models import StaticSiteProject
from deploy.runtime import ExecutionContext, RunMode
from deploy.source_backed import (
    ensure_update_safe,
    managed_user_gecos,
    managed_user_matches_hostname,
)


def test_managed_user_gecos_matches_exact_hostname() -> None:
    hostname = "keks.home.koehntopp.de"

    assert managed_user_gecos(hostname) == "Website owner keks.home.koehntopp.de"
    assert managed_user_matches_hostname(
        gecos="Website owner keks.home.koehntopp.de",
        hostname=hostname,
    )
    assert not managed_user_matches_hostname(
        gecos="Kris Koehntopp",
        hostname=hostname,
    )
    assert not managed_user_matches_hostname(
        gecos="Website owner other.home.koehntopp.de",
        hostname=hostname,
    )


def test_update_safe_accepts_adopted_checkout_matching_origin(monkeypatch, tmp_path) -> None:
    project = StaticSiteProject(
        name="keks",
        project_type="static_site",
        hostname="keks.home.koehntopp.de",
        source_type="git",
        source="git@github.com:snackbag/keks.git",
        username="keks",
        project_dir="site",
        home="/home/keks",
        managed_user=False,
        managed_checkout=False,
    )
    options = CommonOptions(
        json_output=False,
        verbose=False,
        execution=ExecutionContext(mode=RunMode.LIVE),
        project_dir=tmp_path / "projects",
        apache_sites_dir=tmp_path / "sites",
        apache_tls_config=tmp_path / "conf.d" / "ssldomain.conf",
        machine_fqdn="server.home.koehntopp.de",
    )

    monkeypatch.setattr("pathlib.Path.exists", lambda self: True)
    monkeypatch.setattr(
        "deploy.source_backed._git_output",
        lambda checkout_path, *args, **kwargs: "git@github.com:snackbag/keks.git",
    )

    ensure_update_safe(project, options)
