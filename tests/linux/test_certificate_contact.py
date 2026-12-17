"""The real Apache accepts the generated configuration and uses the operator's address."""

import json
import re
import subprocess
import time
from pathlib import Path

import pytest

from deploy.apache_bootstrap import run_bootstrap
from deploy.runtime import ExecutionContext, RunMode
from deploy.settings import DeploySettings

# The `apache` fixture gives this address.
ADMIN_EMAIL = "operator@deploy-tests.arpa"
HTTPD_CONF = Path("/etc/httpd/conf/httpd.conf")
DOMAINS = Path("/var/lib/httpd/md/domains")
OLD_ADDRESS = "somebody.else@old-server.arpa"


def check_configuration() -> None:
    result = subprocess.run(["httpd", "-t"], capture_output=True, text=True, check=False)
    assert "Syntax OK" in result.stderr, result.stderr


def certificate_contacts() -> list[str]:
    """Start Apache until mod_md has stored the contact that it gives the authority."""
    process = subprocess.Popen(["httpd", "-DFOREGROUND"])
    try:
        deadline = time.monotonic() + 15
        while not (found := list(DOMAINS.glob("*/md.json"))):
            assert process.poll() is None, "Apache refused to start; see its output"
            assert time.monotonic() < deadline, "mod_md stored nothing in time"
            time.sleep(0.1)
    finally:
        process.terminate()
        process.wait(timeout=15)
    return [contact for path in found for contact in json.loads(path.read_text())["contacts"]]


def test_certificates_use_the_operators_address_on_an_upgraded_server(deploy_cli, apache) -> None:
    text = HTTPD_CONF.read_text(encoding="utf-8")
    text = re.sub("(?m)^ServerAdmin .*", f"ServerAdmin {OLD_ADDRESS}", text)
    HTTPD_CONF.write_text(text, encoding="utf-8")
    created = deploy_cli(
        "create", "redirect", "wiki",
        "--hostname", "wiki.example.net", "--to-hostname", "www.example.net",
    )  # fmt: skip
    assert created.returncode == 0, created.stderr

    bootstrapped = deploy_cli("bootstrap-apache")

    assert bootstrapped.returncode == 0, bootstrapped.stderr
    assert HTTPD_CONF.read_text(encoding="utf-8") == text
    check_configuration()
    assert certificate_contacts() == [f"mailto:{ADMIN_EMAIL}"]


@pytest.mark.usefixtures("apache")
def test_apache_accepts_the_complete_baseline() -> None:
    # The command line would look up the external address, which needs a network.
    run_bootstrap(
        settings=DeploySettings(),
        context=ExecutionContext(mode=RunMode.LIVE),
        mode_all=True,
        mode_ip_only=False,
        admin_email=ADMIN_EMAIL,
        external_ip="192.0.2.1",
    )

    check_configuration()
    text = HTTPD_CONF.read_text(encoding="utf-8")
    assert re.findall(r"(?m)^ServerAdmin (.*)", text) == [ADMIN_EMAIL]
