"""The user `apache` can write the files that tell how far a certificate is."""

import json
import ssl
import time
from pathlib import Path

import pytest

from deploy import certificates
from deploy.certificates import CertificateWatch

NAME = "www.deploy-tests.arpa"


def test_a_strange_certificate_file_does_not_hold_up_deploy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(certificates, "STORE", tmp_path / "md")
    domains, staging = (tmp_path / "md" / part / NAME for part in ("domains", "staging"))
    for directory in (domains, staging):
        directory.mkdir(parents=True)
        (directory / "md.json").write_text(json.dumps({"domains": [NAME]}))
    (staging / "job.json").write_text(json.dumps({"finished": True}))
    (staging / "pubcert.pem").write_text(ssl.DER_cert_to_PEM_cert(b"the new one"))
    for number in range(100):
        beginnings = "-----BEGIN CERTIFICATE-----\n" * 30_000
        (staging / f"pubcert.x{number}.pem").write_text(beginnings)
    tls_config = tmp_path / "ssldomain.conf"
    tls_config.write_text(f"MDomain {NAME}\n")

    def reload() -> None:
        (domains / "pubcert.pem").write_bytes((staging / "pubcert.pem").read_bytes())

    began = time.monotonic()
    assert CertificateWatch(tls_config, str).wait(reload) == []
    assert time.monotonic() - began < 10
