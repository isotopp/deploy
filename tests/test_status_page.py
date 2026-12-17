"""Who may see Apache's status page: the options, the lookup and the lines in httpd.conf."""

import json
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from deploy.cli import main
from deploy.errors import DeployError
from deploy.settings import DeployPaths, DeploySettings

PUBLIC = "8.8.8.8"
BEFORE = 'ServerRoot "/etc/httpd"\n# my own comment\n\n'
# What `bootstrap-apache --all` of 1.x wrote.
OLD_STATUS = """\
<IfModule status_module>
    <Location "/server-status">
        SetHandler server-status
        Require ip 203.0.113.7 127.0.0.1 192.168.0.0/16
    </Location>
</IfModule>
"""
OLD_INFO = OLD_STATUS.replace("status", "info")
AFTER = """
EnableSendfile on

IncludeOptional conf.d/*.conf
IncludeOptional conf.sites.d/*.conf
"""
OLD_CONF = f"{BEFORE}{OLD_STATUS}\n{OLD_INFO}{AFTER}"


class Host:
    def __init__(self, root: Path) -> None:
        httpd = root / "etc/httpd"
        self.root = root
        self.httpd_conf = httpd / "conf/httpd.conf"
        self.macros = httpd / "conf.d/macros.conf"
        self.paths = DeployPaths(
            project_dir=root / "etc/projects",
            deploy_config=root / "etc/deploy/config.json",
            httpd_conf=self.httpd_conf,
            apache_sites_dir=httpd / "conf.sites.d",
            apache_tls_config=httpd / "conf.d/ssldomain.conf",
            apache_macros_config=self.macros,
            ssl_conf=httpd / "conf.d/ssl.conf",
            brotli_module_conf=httpd / "conf.modules.d/00-brotli.conf",
            dav_module_conf=httpd / "conf.modules.d/00-dav.conf",
            cgi_module_conf=httpd / "conf.modules.d/01-cgi.conf",
            httpd_logrotate=root / "etc/logrotate.d/httpd",
            machine_fqdn="server.example.net",
        )
        self.httpd_conf.parent.mkdir(parents=True)
        self.httpd_conf.write_text(OLD_CONF, encoding="utf-8")
        self.paths.deploy_config.parent.mkdir()
        self.paths.deploy_config.write_text('{"admin_email": "operator@deploy-tests.arpa"}')

    def files(self) -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def text(self) -> str:
        return self.httpd_conf.read_text(encoding="utf-8")


def allowed(httpd_conf: str) -> list[str]:
    (value,) = re.findall(r'(?m)^Define server-status-addresses "(.*)"$', httpd_conf)
    return value.split()


def reply(text: str, status: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    # With `text=`, httpx would count the answer as already read.
    stream = httpx.ByteStream(text.encode())
    return httpx.Response(status, headers=headers, stream=stream)


class Service:
    """The address service. It answers without a network."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.answer: Callable[[], httpx.Response] = lambda: reply(PUBLIC)

    def handle(self, _transport: object, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        return self.answer()


@pytest.fixture
def host(tmp_path, monkeypatch) -> Host:
    host = Host(tmp_path / "host")
    monkeypatch.setattr(
        "deploy.command_handlers.DeploySettings", lambda: DeploySettings(paths=host.paths)
    )
    return host


@pytest.fixture(autouse=True)
def service(monkeypatch) -> Service:
    service = Service()
    monkeypatch.setattr(
        httpx.HTTPTransport, "handle_request", lambda *args: service.handle(*args)
    )
    return service


def bootstrap(*options: str) -> int:
    """Return the exit status. The real entry point also wants root, which tests are not."""
    try:
        return main(["bootstrap-apache", *options])
    except DeployError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def test_plain_bootstrap_leaves_httpd_conf_alone_and_names_the_old_lines(
    host, service, capsys
) -> None:
    assert bootstrap() == 0

    warning = capsys.readouterr().err
    assert f"line 5 of {host.httpd_conf}" in warning
    assert "deploy bootstrap-apache --additional-ip 127.0.0.1" in warning
    assert host.text() == OLD_CONF
    assert service.requests == []


def test_added_addresses_replace_the_old_blocks_and_nothing_else(host, service, capsys) -> None:
    assert bootstrap("--additional-ip", "192.168.1.0/24", "--additional-ip", "2001:DB8::7") == 0

    text = host.text()
    assert allowed(text) == ["192.168.1.0/24", "2001:db8::7", "127.0.0.1", "::1"]
    assert text.startswith(BEFORE) and text.endswith(AFTER)
    assert "<Location" not in text and "server-info" not in text
    assert host.macros.exists()
    assert service.requests == []
    assert "warning" not in capsys.readouterr().err


def test_each_run_replaces_the_list(host) -> None:
    assert bootstrap("--ip", "--additional-ip", "192.0.2.7") == 0
    assert allowed(host.text()) == [PUBLIC, "192.0.2.7", "127.0.0.1", "::1"]
    first = host.text()

    assert bootstrap() == 0
    assert host.text() == first
    assert bootstrap("--additional-ip", "127.0.0.1") == 0
    assert allowed(host.text()) == ["127.0.0.1", "::1"]
    # Everything else stays as it was.
    assert re.sub("Define server.*", "", host.text()) == re.sub("Define server.*", "", first)


def test_the_ip_option_alone_changes_only_httpd_conf(host, capsys) -> None:
    before = host.files()

    assert bootstrap("--ip") == 0

    assert {path for path, data in host.files().items() if before.get(path) != data} == {
        host.httpd_conf
    }
    assert allowed(host.text()) == [PUBLIC, "127.0.0.1", "::1"]
    # Only macros.conf defines the page.
    assert "Run `deploy bootstrap-apache` as well" in capsys.readouterr().err
    assert bootstrap() == 0
    capsys.readouterr()
    assert bootstrap("--ip") == 0
    assert "warning" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("options", "addresses", "external"),
    [
        (["--all"], ["127.0.0.1", "::1"], None),
        (["--all", "--additional-ip", "192.0.2.7"], ["192.0.2.7", "127.0.0.1", "::1"], None),
        (["--all", "--ip"], [PUBLIC, "127.0.0.1", "::1"], PUBLIC),
    ],
)
def test_the_baseline_looks_up_the_address_only_with_the_ip_option(
    host, service, tmp_path, capsys, options, addresses, external
) -> None:
    stage = tmp_path / "stage"

    assert main(["--json", "--configtest", str(stage), "bootstrap-apache", *options]) == 0

    staged = (stage / host.httpd_conf.relative_to("/")).read_text(encoding="utf-8")
    assert allowed(staged) == addresses
    assert "server-info" not in staged and "<Location" not in staged
    assert staged.index("Define server-status") < staged.index("IncludeOptional conf.d/")
    result = json.loads(capsys.readouterr().out)
    assert (result["all"], result["ip_only"]) == (True, False)
    assert result["external_ip"] == external
    assert len(service.requests) == (1 if external else 0)


def test_output_shows_the_addresses_that_were_written(host, capsys) -> None:
    options = ("--additional-ip", "2001:DB8:0::7", "--additional-ip", "2001:db8::7/128")

    assert main(["--json", "bootstrap-apache", *options]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["additional_ips"] == ["2001:db8::7"]
    assert result["external_ip"] is None

    assert bootstrap("--ip", *options) == 0
    output = capsys.readouterr().out
    assert "additional_ips: 2001:db8::7\n" in output and f"external_ip: {PUBLIC}\n" in output

    assert bootstrap() == 0
    output = capsys.readouterr().out
    assert "additional_ips" not in output and "external_ip" not in output


@pytest.mark.parametrize(
    "address",
    [
        "0.0.0.0/0", "::/0", "0.0.0.0/1", "8000::/1", "10.0.0.0/7", "2000::/3", "0.0.0.0", "::",
        "0.0.0.0/0.0.0.0", "", " ", "all", "granted", "example.net", "192.168", "1.2.3",
        "1.2.3.4 5.6.7.8", "1.2.3.4,5.6.7.8", " 1.2.3.4", "1.2.3.4\n",
        "1.2.3.4\nRequire all granted",
        '1.2.3.4"', "${HOME}", "16909060", "010.0.0.1", "1.2.3.4/33", "1.2.3.4/", "/8",
        "192.168.1.5/24", "fe80::1%eth0", "fe80::1%eth0/64", "::ffff:192.0.2.7", "::ffff:0:0/96",
        "[2001:db8::1]", "1.2.3.4:80", "٣.2.3.4",
    ],
)  # fmt: skip
@pytest.mark.parametrize("mode", [[], ["--ip"], ["--all"]])
def test_unusable_addresses_are_refused(host, service, capsys, mode, address) -> None:
    before = host.files()

    assert bootstrap(*mode, f"--additional-ip={address}") == 1

    assert "--additional-ip" in capsys.readouterr().err
    assert host.files() == before
    assert service.requests == []


def test_networks_that_cover_everything_together_are_refused(host, capsys) -> None:
    before = host.files()
    parts = [f"--additional-ip={first}.0.0.0/8" for first in range(256)]

    assert bootstrap(*parts) == 1

    assert "0.0.0.0/0" in capsys.readouterr().err
    assert host.files() == before


def test_a_refused_network_with_host_bits_comes_with_both_readings(host, capsys) -> None:
    assert bootstrap("--additional-ip", "192.168.1.5/24") == 1
    message = capsys.readouterr().err
    assert "192.168.1.5 for one address" in message and "192.168.1.0/24" in message


class Endless(httpx.SyncByteStream):
    def __init__(self) -> None:
        self.chunks = 0

    def __iter__(self) -> Iterator[bytes]:
        while True:
            self.chunks += 1
            assert self.chunks < 100, "the whole answer was read"
            yield b" " * 1000


def unreachable() -> httpx.Response:
    raise httpx.ConnectError("no route to host")


def answers(text: str) -> Callable[[], httpx.Response]:
    return lambda: reply(text)


@pytest.mark.parametrize(
    "answer",
    [
        *map(answers, [
            "", "<html>Log in</html>", "8.8.8.8\nRequire all granted", "8.8.8.8 1.1.1.1",
            "8.8.8.0/24", "0.0.0.0/0", "0.0.0.0", "127.0.0.1", "192.168.1.5", "10.0.0.1",
            "100.64.0.1", "169.254.1.1", "224.0.0.1", "::1", "::", "fd00::1", "fe80::1",
            "2a00:1450::1%eth0", "::ffff:8.8.8.8", "ü",
        ]),
        lambda: reply("", 302, {"Location": "https://other.example.net/"}),
        lambda: reply(PUBLIC, 203),
        lambda: reply(PUBLIC, 500),
        lambda: httpx.Response(200, stream=Endless()),
        unreachable,
    ],
)  # fmt: skip
@pytest.mark.parametrize("mode", [["--ip"], ["--all", "--ip"]])
def test_a_useless_lookup_changes_nothing(host, service, capsys, mode, answer) -> None:
    before = host.files()
    service.answer = answer

    assert bootstrap(*mode) == 1

    message = capsys.readouterr().err
    assert "deploy bootstrap-apache --additional-ip" in message
    assert "<html>" not in message and "Require" not in message
    assert host.files() == before
    assert service.requests == ["https://api.ipify.org"]


@pytest.mark.parametrize("answer", ["8.8.8.8\n", " 8.8.8.8 \r\n", "2001:4860:4860::8888"])
def test_the_answer_may_have_spaces_around_it(host, service, answer) -> None:
    service.answer = answers(answer)
    assert bootstrap("--ip") == 0
    assert allowed(host.text())[0] == answer.strip()


DEFINE = 'Define server-status-addresses "127.0.0.1"\n'
# The parts of Fedora's own httpd.conf that matter here.
FEDORA_CONF = """\
ServerRoot "/etc/httpd"
Listen 80
Include conf.modules.d/*.conf
<Directory />
    AllowOverride none
    Require all denied
</Directory>
<IfModule mime_module>
    TypesConfig /etc/mime.types
</IfModule>
<IfModule mime_magic_module>
    MIMEMagicFile conf/magic
</IfModule>
EnableSendfile on

# Supplemental configuration
#
# Load config files in the "/etc/httpd/conf.d" directory, if any.
IncludeOptional conf.d/*.conf
"""


@pytest.mark.parametrize("options", [["--ip"], ["--ip", "--additional-ip", "192.0.2.7"]])
def test_sp04_a_server_that_never_used_all_gets_the_line(host, capsys, options) -> None:
    host.httpd_conf.write_text(FEDORA_CONF, encoding="utf-8")

    assert bootstrap(*options) == 0

    assert allowed(host.text()) == [PUBLIC, *options[2:], "127.0.0.1", "::1"]
    # macros.conf uses the name, so Apache must read the line first.
    before, _, after = host.text().partition("Define server-status-addresses")
    assert "IncludeOptional conf.d" not in before and "\nIncludeOptional conf.d/*.conf\n" in after
    added = [line for line in host.text().splitlines() if line not in FEDORA_CONF.splitlines()]
    assert all("status" in line or "macros.conf" in line for line in added)
    without = [line for line in host.text().splitlines() if line not in added]
    assert without == FEDORA_CONF.splitlines()

    first = host.text()
    assert bootstrap(*options) == 0
    assert host.text() == first


def test_sp04_a_plain_run_with_addresses_also_adds_the_sites(host, service) -> None:
    host.httpd_conf.write_text(FEDORA_CONF, encoding="utf-8")

    assert bootstrap("--additional-ip", "192.0.2.7") == 0

    assert allowed(host.text()) == ["192.0.2.7", "127.0.0.1", "::1"]
    assert host.text().endswith("conf.d/*.conf\nIncludeOptional conf.sites.d/*.conf\n")
    assert service.requests == []


@pytest.mark.parametrize(
    "text",
    [
        BEFORE,
        BEFORE + AFTER.replace("IncludeOptional conf.d", "# IncludeOptional conf.d"),
        f"{BEFORE}<IfModule ssl_module>{AFTER}</IfModule>\n",
        f"{BEFORE}# a comment that goes on \\\nIncludeOptional conf.d/*.conf\n{AFTER}",
        f'{BEFORE}<Location "/status">\nSetHandler server-status\n</Location>\n{AFTER}',
        OLD_CONF.replace("        Require ip", "        AuthType Basic\n        Require ip"),
        OLD_CONF.replace("SetHandler server-info", "# SetHandler server-info"),
        f"{BEFORE}{OLD_STATUS}{OLD_STATUS}{AFTER}",
        f"{BEFORE}{DEFINE}{DEFINE}{AFTER}",
        f"{BEFORE}{DEFINE}{OLD_STATUS}{AFTER}",
        f"{BEFORE}{AFTER}{OLD_STATUS}",
        f"{BEFORE}{AFTER}{DEFINE}",
        f'{BEFORE}{DEFINE}<Location "/server-info">\nSetHandler server-info\n</Location>\n{AFTER}',
    ],
    ids=["no-include", "include-in-comment", "include-in-section", "include-continues-a-line",
         "own-page", "login", "comment", "twice", "two-lists", "list-and-block", "block-too-late",
         "list-too-late", "own-info"],
)  # fmt: skip
@pytest.mark.parametrize("options", [["--ip"], ["--additional-ip", "192.0.2.7"]])
def test_an_edited_httpd_conf_is_not_changed(host, capsys, options, text) -> None:
    host.httpd_conf.write_text(text, encoding="utf-8")
    before = host.files()

    assert bootstrap(*options) == 1

    message = capsys.readouterr().err
    assert str(host.httpd_conf) in message and "Nothing was changed" in message
    assert host.files() == before


def test_the_line_from_the_message_works(host, capsys) -> None:
    host.httpd_conf.write_text(f"{BEFORE}{DEFINE}{DEFINE}{AFTER}", encoding="utf-8")
    assert bootstrap("--additional-ip", "192.0.2.7") == 1
    (line,) = re.findall(r'Define server-status-addresses "[^"]*"', capsys.readouterr().err)

    host.httpd_conf.write_text(f"{BEFORE}{line}\n{AFTER}", encoding="utf-8")

    assert allowed(host.text()) == ["192.0.2.7", "127.0.0.1", "::1"]
    assert bootstrap("--additional-ip", "192.0.2.8") == 0
    assert allowed(host.text()) == ["192.0.2.8", "127.0.0.1", "::1"]


def test_plain_bootstrap_does_not_promise_anything_about_edited_blocks(host, capsys) -> None:
    host.httpd_conf.write_text(f"{BEFORE}{AFTER}{OLD_STATUS}", encoding="utf-8")

    assert bootstrap() == 0

    warning = capsys.readouterr().err
    assert "check who can see" in warning and "can no longer" not in warning


def test_a_removed_info_block_is_no_problem(host) -> None:
    host.httpd_conf.write_text(f"{BEFORE}{OLD_STATUS}{AFTER}", encoding="utf-8")
    assert bootstrap("--additional-ip", "192.0.2.7") == 0
    assert host.text().startswith(BEFORE) and host.text().endswith(AFTER)
