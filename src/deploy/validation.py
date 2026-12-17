"""The rules for every field of a project record.

Values end up in file paths, Apache configuration, systemd units and command lines that run as
root. The models call these checks, so the command line, stored records and imports share them.
All patterns must match the whole value and name their characters explicitly: `$` would accept
a trailing newline, and `\\w` and `\\d` accept letters and digits outside ASCII.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from .credentials import has_credentials
from .errors import ProjectValidationError

DOCS = "https://github.com/isotopp/deploy/blob/main/docs"
TOKEN_STEPS = f"{DOCS}/06-upgrading-from-1.0.5.md#a-token-in-the-repository-address"

# A path component without a leading dot or dash, so "..", ".ssh" and options cannot occur.
_COMPONENT = r"[A-Za-z0-9_][A-Za-z0-9_.+-]*"
_RELATIVE_PATH = rf"{_COMPONENT}(?:/{_COMPONENT})*"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"

_SOURCE_HOST = r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*|\[[0-9A-Fa-f:.]+\])"
_SOURCE_USER = r"(?:[^@/-][^@/]*@)?"
_SOURCE_URL = rf"(?:https|ssh)://{_SOURCE_USER}{_SOURCE_HOST}(?::[0-9]{{1,5}})?/.+"
# No ":" in the user name: Git runs "ext::command" as a command, whatever follows.
_SOURCE_SCP = rf"(?:[^@:/-][^@:/]*@)?{_SOURCE_HOST}:(?!:|-|//).+"

# Leaves room for "access-<hostname>.log" and "<name>.service" in a 255 byte file name.
_MAX_HOSTNAME = 240
_MAX_NAME = 128

_SYSTEM_TREES = frozenset(
    {"bin", "boot", "dev", "etc", "lib", "lib64", "proc", "root", "run", "sbin", "sys"}
)
_SHARED_DIRECTORIES = frozenset({"/", "/home", "/usr", "/var"})

# Names that are reserved for examples, tests and local networks.
_EXAMPLE_DOMAINS = (["example", "com"], ["example", "net"], ["example", "org"])
_LOCAL_DOMAINS = frozenset(
    {"example", "internal", "invalid", "lan", "local", "localdomain", "localhost", "test"}
)


def _refuse(field: str, value: object, rule: str) -> ProjectValidationError:
    return ProjectValidationError(f"invalid field: {field}: {value!r}: {rule}")


def _matches(pattern: str, value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def check_project_name(name: str) -> None:
    if (
        not _matches(rf"[A-Za-z0-9_][A-Za-z0-9_.-]{{0,{_MAX_NAME - 1}}}", name)
        or name.endswith(".conf")
        or name == "projects"
    ):
        raise ProjectValidationError(
            f"invalid project name: {name!r}: use letters, digits, '.', '_' and '-', starting "
            "with a letter, digit or '_'; names ending in .conf and the name projects are reserved"
        )


def is_hostname(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= _MAX_HOSTNAME
        and _matches(rf"{_LABEL}(?:\.{_LABEL})*", value)
        # A last label of digits only is an IP address, which cannot get a certificate.
        and not _matches(r"(?:.*\.)?[0-9]+", value)
    )


def check_hostname(field: str, value: str) -> None:
    if not is_hostname(value):
        raise _refuse(
            field,
            value,
            "use a host name such as www.example.net, without wildcard, underscore, port, path "
            "or trailing dot; write international names in their xn-- form",
        )


def check_email(field: str, value: object) -> None:
    """Accept a plain address that a person can receive mail at.

    The value goes into Apache directives, so quotes and the characters that Apache expands
    are left out, although mail would allow them.
    """
    local, _, domain = value.rpartition("@") if isinstance(value, str) else ("", "", "")
    if (
        len(local) > 64
        or not _matches(r"[A-Za-z0-9_][A-Za-z0-9_+-]*(?:\.[A-Za-z0-9_+-]+)*", local)
        or "." not in domain
        or not is_hostname(domain)
    ):
        raise _refuse(
            field,
            value,
            "use one plain address such as name@domain, of letters, digits, '.', "
            "'_', '+' and '-'",
        )
    labels = domain.lower().split(".")
    if labels[-1] in _LOCAL_DOMAINS or labels[-2:] in _EXAMPLE_DOMAINS:
        raise _refuse(
            field,
            value,
            "nobody can receive mail there, and Let's Encrypt may refuse to issue "
            "certificates; use your real address",
        )


def check_username(value: str) -> None:
    # Commands such as chown read a name of digits as a numeric ID, and 0 is root.
    if not _matches(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}", value) or not re.search(
        "[A-Za-z]", value
    ):
        raise _refuse(
            "username",
            value,
            "use at most 32 letters, digits, '.', '_' and '-', with at least one letter, "
            "starting with a letter, digit or '_'",
        )


def _check_absolute_path(field: str, value: str) -> None:
    if not _matches(rf"/{_RELATIVE_PATH}/?", value):
        raise _refuse(
            field,
            value,
            "use an absolute path of letters, digits, '.', '_', '+' and '-'; "
            "no part may start with '.' or '-'",
        )
    path = PurePosixPath(value)
    if path.parts[1] in _SYSTEM_TREES or str(path) in _SHARED_DIRECTORIES:
        raise _refuse(field, value, "this directory belongs to the system")


def check_home(value: str | None) -> None:
    if value is None:
        return
    if value == "/":
        raise _refuse("home", value, "this directory belongs to the system")
    _check_absolute_path("home", value)


def check_project_dir(value: str, *, home: str | None) -> None:
    if home is None and isinstance(value, str) and value.startswith("/"):
        # Legacy records without a home name the whole path here.
        _check_absolute_path("project_dir", value)
    elif not _matches(rf"{_RELATIVE_PATH}/?", value):
        raise _refuse(
            "project_dir",
            value,
            "use a directory below home, of letters, digits, '.', '_', '+' and '-'; "
            "no part may start with '.' or '-'",
        )


def check_source(source_type: str, value: str) -> None:
    # The value is not repeated in messages, because a URL may contain a password.
    if source_type not in {"git", "local_git"}:
        raise ProjectValidationError("invalid field: source_type")
    # Git treats "*" in safe.directory as a wildcard.
    is_local_path = (
        isinstance(value, str)
        and value != ""
        and value.isprintable()
        and not value.startswith("-")
        and ":" not in value
        and "*" not in value
    )
    if source_type == "local_git":
        if not is_local_path:
            raise ProjectValidationError(
                "invalid field: source: local_git needs the path of a local Git tree, without "
                "':', '*' or control characters and not starting with '-'"
            )
        return
    if is_local_path and value.startswith("/"):
        return
    if not _matches(r"[!-~]+", value) or not (
        _matches(_SOURCE_URL, value) or _matches(_SOURCE_SCP, value)
    ):
        raise ProjectValidationError(
            "invalid field: source: git needs https://host/path, ssh://user@host/path, "
            "user@host:path or an absolute local path"
        )


def check_new_source(name: str, source: str) -> None:
    """Refuse credentials in the source of a new record.

    The models do not call this, because existing records must still load.
    """
    if has_credentials(source):
        raise ProjectValidationError(
            f"project {name}: the source must not contain a password or token, because other "
            "users of this server could read it. In https:// addresses, this rules out "
            "everything before an '@' and after a '?'. For a private repository, use a deploy "
            "key: an SSH key that can only read this one repository, with an address such as "
            f"git@github.com:owner/repository.git. The steps are in {DOCS}"
            "/04-site-types.md#private-repositories"
        )


def check_port(field: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise _refuse(field, value, "use a port number from 1 to 65535")


def check_binary_name(value: str | None) -> None:
    if value is not None and not _matches(_RELATIVE_PATH, value):
        raise _refuse(
            "binary_name",
            value,
            "use a file in the checkout, of letters, digits, '.', '_', '+' and '-'; "
            "no part may start with '.' or '-'",
        )


def check_service_name(value: str | None) -> None:
    if value is not None and not _matches(
        rf"[A-Za-z0-9_][A-Za-z0-9_.@-]{{0,{_MAX_NAME - 1}}}", value
    ):
        raise _refuse(
            "service_name",
            value,
            f"use at most {_MAX_NAME} letters, digits, '.', '_', '@' and '-', starting with a "
            "letter, digit or '_'",
        )
