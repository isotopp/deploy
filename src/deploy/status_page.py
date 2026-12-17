"""Who may see Apache's status page, and how that is written into httpd.conf.

The page itself is defined in macros.conf, which every `bootstrap-apache` replaces. The list
of addresses is one `Define` line in httpd.conf, which operators edit. Without that line,
only the server itself may see the page.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from ipaddress import (
    IPv4Network,
    IPv6Address,
    IPv6Network,
    collapse_addresses,
    ip_address,
    ip_network,
)
from pathlib import Path

import httpx

from .errors import AddressLookupError, SettingsError

EXTERNAL_IP_URL = "https://api.ipify.org"
LOCALHOST = ("127.0.0.1", "::1")
DEFINED_NAME = "server-status-addresses"

# The longest address, with some space for a newline.
_MAX_ANSWER = 64
_LOOKUP_SECONDS = 10.0
# A typing error must not open the page to a large part of the Internet.
_SHORTEST_PREFIX = {4: 8, 6: 16}

_OLD_LOCATION = r"""
[ \t]*<IfModule[ \t]+{name}_module>[ \t]*
[ \t]*<Location[ \t]+"?/server-{name}"?>[ \t]*
[ \t]*SetHandler[ \t]+server-{name}[ \t]*
[ \t]*Require[ \t]+ip[ \t][^\n]*
[ \t]*</Location>[ \t]*
[ \t]*</IfModule>[ \t]*
"""
_OLD_STATUS = re.compile(
    "(?im)^" + _OLD_LOCATION.format(name="status").strip("\n") + "\n", re.ASCII
)
_OLD_INFO = re.compile(
    "(?im)^" + _OLD_LOCATION.format(name="info").strip("\n") + r"\n(?:[ \t]*\n)?", re.ASCII
)
_DEFINE = re.compile(rf"(?im)^[ \t]*Define[ \t]+{DEFINED_NAME}(?:[ \t][^\n]*)?$")
_OTHER_SETTINGS = re.compile(
    r"(?im)^[ \t]*(?:<Location(?:Match)?[ \t][^\n]*/server-(?:status|info)"
    r"|SetHandler[ \t]+[\"']?server-(?:status|info))[^\n]*$"
)
_SECTION = re.compile(r"(?m)^[ \t]*<(/?)[a-zA-Z]")
_INCLUDE = re.compile(r"(?im)^[ \t]*Include(?:Optional)?[ \t]+[\"']?(?:/etc/httpd/)?conf\.d/")


def check_additional_addresses(values: Sequence[str]) -> list[str]:
    """Return the addresses and networks in their normal form, without duplicates."""
    networks = [_parse_network(value) for value in values]
    # Two halves of everything are everything, too.
    merged = [
        *collapse_addresses(net for net in networks if isinstance(net, IPv4Network)),
        *collapse_addresses(net for net in networks if isinstance(net, IPv6Network)),
    ]
    for network in merged:
        shortest = _SHORTEST_PREFIX[network.version]
        if network.prefixlen < shortest:
            raise SettingsError(
                f"--additional-ip would open the status page to {network}. That is too much of "
                f"the Internet. The largest IPv{network.version} network allowed is /{shortest}"
            )
    return list(dict.fromkeys(_render(network) for network in networks))


def _parse_network(value: str) -> IPv4Network | IPv6Network:
    try:
        network = ip_network(value, strict=False)
        address = ip_address(value.partition("/")[0])
    except ValueError:
        raise SettingsError(
            f"--additional-ip: {value!r} is not an IP address or network. "
            "Write for example 192.0.2.7 or 192.168.1.0/24"
        ) from None
    if isinstance(address, IPv6Address):
        if address.scope_id is not None:
            raise SettingsError(
                f"--additional-ip: {value!r} names a network interface, which Apache does not "
                "understand. Leave out the part that starts with %"
            )
        if address.ipv4_mapped is not None:
            raise SettingsError(
                f"--additional-ip: {value!r} is an IPv4 address in IPv6 form. "
                f"Write the IPv4 address or network"
            )
    if address != network.network_address:
        raise SettingsError(
            f"--additional-ip: {value!r} is not clear. "
            f"Write {address} for one address, or {network} for the network"
        )
    if address.is_unspecified and network.prefixlen == network.max_prefixlen:
        raise SettingsError(f"--additional-ip: {value!r} is not the address of a computer")
    return network


def _render(network: IPv4Network | IPv6Network) -> str:
    if network.prefixlen == network.max_prefixlen:
        return str(network.network_address)
    return str(network)


def fetch_external_ip() -> str:
    """Ask an outside service for the public address of this server."""
    problem = "the answer is not a public IP address"
    try:
        answer = _read_answer()
        address = ip_address(answer.decode("ascii").strip())
        mapped = isinstance(address, IPv6Address) and (address.scope_id or address.ipv4_mapped)
        if address.is_global and not address.is_multicast and not mapped:
            return str(address)
    # The last three come from unusable proxy or certificate settings.
    except (httpx.HTTPError, httpx.InvalidURL, ImportError, OSError) as exc:
        problem = str(exc) or type(exc).__name__
    except ValueError:
        # Not repeated: the answer could contain anything.
        pass
    raise AddressLookupError(
        f"cannot find out the external IP address from {EXTERNAL_IP_URL}: {problem}. Nothing "
        "was changed. If other computers should see the status page, name their addresses "
        "instead of using --ip: deploy bootstrap-apache --additional-ip <address>"
    )


def _read_answer() -> bytes:
    deadline = time.monotonic() + _LOOKUP_SECONDS
    answer = b""
    with httpx.stream("GET", EXTERNAL_IP_URL, timeout=5.0, follow_redirects=False) as response:
        if response.status_code != httpx.codes.OK:
            raise httpx.HTTPError(f"the service answered with HTTP status {response.status_code}")
        # Raw, so that a small compressed answer cannot become a large one.
        for chunk in response.iter_raw():
            answer += chunk
            if len(answer) > _MAX_ANSWER:
                raise ValueError("the answer is too long")
            if time.monotonic() > deadline:
                raise httpx.HTTPError("the service is too slow")
    return answer


def render_status_addresses(addresses: Sequence[str]) -> str:
    """Return the lines for httpd.conf. The server itself may always see the page."""
    values = " ".join(dict.fromkeys([*addresses, *LOCALHOST]))
    return (
        "# Who may see https://localhost/server-status. `deploy bootstrap-apache --ip` and\n"
        "# `--additional-ip` replace the next line. macros.conf defines the page.\n"
        f'Define {DEFINED_NAME} "{values}"\n'
    )


def replace_status_addresses(text: str, addresses: Sequence[str], source: object) -> str:
    """Put the list into httpd.conf, in place of an earlier one or of the blocks of 1.x.

    A file without either, such as Fedora's own, gets the list above the line that includes
    conf.d, because macros.conf there uses it. `source` names the file in errors. Anything
    unexpected is an error, because a person has changed the file then.
    """
    lines = render_status_addresses(addresses)
    define = lines.splitlines()[-1]
    defined = list(_DEFINE.finditer(text))
    old = list(_OLD_STATUS.finditer(text))
    include = _INCLUDE.search(text)
    if len(defined) == 1 and not old:
        (start, end), replacement = defined[0].span(), define
    elif len(old) == 1 and not defined:
        (start, end), replacement = old[0].span(), lines
    elif not old and not defined and include and _is_separate(text[: include.start()]):
        start = end = include.start()
        replacement = lines
    else:
        raise SettingsError(
            f"deploy cannot tell where the list of addresses belongs in {source}. Either the "
            "file has it more than once, or there is no line 'IncludeOptional conf.d/*.conf' "
            "outside all sections. Nothing was changed. Remove what the file says about "
            "/server-status and /server-info, and write this line above "
            f"'IncludeOptional conf.d/*.conf': {define}"
        )
    if include and include.start() < start:
        raise SettingsError(
            f"line {_line_number(text, start)} of {source} comes after the line that "
            "includes conf.d, so it would have no effect. Nothing was changed. Remove what the "
            "file says about /server-status and /server-info, and write this line above "
            f"'IncludeOptional conf.d/*.conf': {define}"
        )
    updated = text[:start] + replacement + text[end:]
    updated = _OLD_INFO.sub("", updated)
    if other := _OTHER_SETTINGS.search(updated):
        line = other[0].strip()
        raise SettingsError(
            f"{source} has settings for /server-status or /server-info that deploy did not "
            f"write: '{line}'. Nothing was changed. Remove them, and run the command again"
        )
    return updated


def _is_separate(before: str) -> bool:
    """Tell whether a line after this text is outside all sections and no continued line."""
    ends = [match[1] for match in _SECTION.finditer(before)]
    return ends.count("/") * 2 == len(ends) and not before.endswith("\\\n")


def old_status_warnings(text: str, source: object) -> list[str]:
    """Say what is left of the blocks that an earlier `bootstrap-apache --all` wrote."""
    other = _OTHER_SETTINGS.search(text)
    if other is None:
        return []
    try:
        replace_status_addresses(text, (), source)
    except SettingsError as exc:
        return [f"check who can see the status page of Apache. {exc}"]
    return [
        f"line {_line_number(text, other.start())} of {source} is from an earlier version of "
        "deploy. The addresses there can no longer see /server-status, only this server can. "
        "To remove the old lines, run `deploy bootstrap-apache --additional-ip 127.0.0.1`. "
        "To let other computers see the page, give their addresses instead"
    ]


def defines_status_page(macros_conf: Path) -> bool:
    """Tell whether this macros.conf uses the list. Those of 1.x do not."""
    return macros_conf.is_file() and DEFINED_NAME in macros_conf.read_text("utf-8", "replace")


def _line_number(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1
