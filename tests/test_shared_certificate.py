"""Other services, such as mail, may use the shared certificate and need all its names."""

from deploy.cli import main
from deploy.settings import DeployPaths


def test_all_sites_share_one_certificate_named_after_the_server(tmp_path) -> None:
    server = DeployPaths().machine_fqdn
    sites = tmp_path / "conf.sites.d"
    sites.mkdir()
    (sites / "smtp.example.net.conf").write_text("# written by hand\n", encoding="utf-8")
    prefix = tmp_path / "staging"
    options = ["--configtest", str(prefix), "--project-dir", str(tmp_path / "projects")]
    options += ["--apache-sites-dir", str(sites)]

    for name in ("wiki", "blog"):
        arguments = ["--hostname", f"{name}.example.net", "--upstream-port", "3000"]
        assert main([*options, "create", "proxy", name, *arguments]) == 0

    staged = prefix / "etc/httpd/conf.d/ssldomain.conf"
    assert staged.read_text(encoding="utf-8").splitlines() == [
        f"Servername {server}",
        "MDCertificateAgreement accepted",
        "MDPrivateKeys RSA 4096",
        f"MDomain {server} blog.example.net smtp.example.net wiki.example.net",
    ]
