import json
import pwd
from pathlib import Path

import pytest


# The second run reuses the name, so it fails unless the first was cleaned up.
@pytest.mark.parametrize("run", ["first", "repeated"])
def test_root_creates_a_static_site_from_a_local_repository(
    deploy_cli, systemctl, source_repository, run
) -> None:
    source = source_repository({"index.html": "hello\n"})

    result = deploy_cli(
        "create", "static", "smoke",
        "--hostname", "smoke.example.invalid",
        "--source-type", "local_git",
        "--source", str(source.path),
        "--username", "smoke",
    )  # fmt: skip

    assert result.returncode == 0, result.stderr
    page = Path("/home/smoke/checkout/index.html")
    assert page.read_text(encoding="utf-8") == "hello\n"
    assert page.stat().st_uid == pwd.getpwnam("smoke").pw_uid
    record = json.loads(Path("/etc/projects/smoke").read_text(encoding="utf-8"))
    assert record["hostname"] == "smoke.example.invalid"
    site = Path("/etc/httpd/conf.sites.d/smoke.example.invalid.conf")
    assert "smoke.example.invalid" in site.read_text(encoding="utf-8")
    assert "restart httpd.service" in systemctl.calls()
