from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from ipaddress import IPv6Address
from pathlib import Path
from typing import Any, Literal

from .errors import ProjectValidationError
from .validation import (
    check_binary_name,
    check_home,
    check_hostname,
    check_port,
    check_project_dir,
    check_project_name,
    check_service_name,
    check_source,
    check_username,
)

# Records hold these only when they are on, so that other records do not change.
SITE_OPTIONS = ("directory_listing", "allow_dotfiles")

ProjectType = Literal["static_site", "redirect_site", "wsgi_site", "proxy", "custom", "go_site"]
SourceType = Literal["git", "local_git"]


@dataclass(frozen=True)
class BaseProject:
    name: str
    project_type: ProjectType
    hostname: str

    def __post_init__(self) -> None:
        check_project_name(self.name)
        check_hostname("hostname", self.hostname)
        for option in SITE_OPTIONS:
            # Records may hold any JSON value, and "off" would count as true.
            if not isinstance(getattr(self, option, False), bool):
                raise ProjectValidationError(f"invalid field: {option}")

    def to_record(self) -> dict[str, Any]:
        data = asdict(self)
        data["type"] = data.pop("project_type")
        data["project"] = data.pop("name")
        return {
            key: value
            for key, value in data.items()
            if value is not None and not (key in SITE_OPTIONS and value is False)
        }


@dataclass(frozen=True)
class StaticSiteProject(BaseProject):
    source_type: SourceType
    source: str
    username: str
    project_dir: str
    home: str | None = None
    managed_user: bool = True
    managed_checkout: bool = True
    directory_listing: bool = False

    def __post_init__(self) -> None:
        super().__post_init__()
        _check_source_backed(self)


@dataclass(frozen=True)
class RedirectSiteProject(BaseProject):
    to_hostname: str

    def __post_init__(self) -> None:
        super().__post_init__()
        check_hostname("to_hostname", self.to_hostname)


@dataclass(frozen=True)
class WsgiSiteProject(BaseProject):
    source_type: SourceType
    source: str
    username: str
    project_dir: str
    home: str | None = None
    managed_user: bool = True
    managed_checkout: bool = True
    allow_dotfiles: bool = False

    def __post_init__(self) -> None:
        super().__post_init__()
        _check_source_backed(self)


@dataclass(frozen=True)
class ProxyProject(BaseProject):
    upstream_host: str
    upstream_port: int
    upstream_scheme: Literal["http", "https"] = "http"

    upstream_ca_file: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", self.upstream_host):
            try:
                IPv6Address(self.upstream_host.strip("[]"))
            except ValueError as exc:
                raise ProjectValidationError("invalid field: upstream_host") from exc
            if "%" in self.upstream_host:
                raise ProjectValidationError("invalid field: upstream_host")
        check_port("upstream_port", self.upstream_port)
        if self.upstream_ca_file is not None and (
            self.upstream_scheme != "https"
            or not re.fullmatch(r"/[A-Za-z0-9_./+-]+", self.upstream_ca_file)
        ):
            raise ProjectValidationError("invalid field: upstream_ca_file")

    @property
    def upstream_address(self) -> str:
        host = self.upstream_host
        if ":" in host:
            host = f"[{host.strip('[]')}]"
        return f"{host}:{self.upstream_port}"


@dataclass(frozen=True)
class CustomProject(BaseProject):
    config: bool = True


@dataclass(frozen=True)
class GoSiteProject(BaseProject):
    source_type: SourceType
    source: str
    username: str
    project_dir: str
    upstream_port: int
    home: str | None = None
    managed_user: bool = True
    managed_checkout: bool = True
    binary_name: str | None = None
    service_name: str | None = None
    allow_dotfiles: bool = False

    def __post_init__(self) -> None:
        super().__post_init__()
        _check_source_backed(self)
        check_port("upstream_port", self.upstream_port)
        check_binary_name(self.binary_name)
        check_service_name(self.service_name)


DeployProject = (
    StaticSiteProject
    | RedirectSiteProject
    | WsgiSiteProject
    | ProxyProject
    | CustomProject
    | GoSiteProject
)


def _check_source_backed(project: StaticSiteProject | WsgiSiteProject | GoSiteProject) -> None:
    check_source(project.source_type, project.source)
    check_username(project.username)
    check_home(project.home)
    check_project_dir(project.project_dir, home=project.home)


def project_type_to_command_name(project_type: ProjectType) -> str:
    return project_type.replace("_", "-")


def command_name_to_project_type(name: str) -> ProjectType:
    normalized = name.replace("-", "_")
    if normalized not in {
        "static_site",
        "redirect_site",
        "wsgi_site",
        "proxy",
        "custom",
        "go_site",
    }:
        raise ProjectValidationError(f"unsupported project type: {name}")
    return normalized


def _require_str(record: dict[str, Any], key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value:
        raise ProjectValidationError(f"missing or invalid field: {key}")
    return value


def _optional_str(record: dict[str, Any], key: str) -> str | None:
    value = record.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProjectValidationError(f"invalid field: {key}")
    return value


def _optional_bool(record: dict[str, Any], key: str) -> bool | None:
    value = record.get(key)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ProjectValidationError(f"invalid field: {key}")
    return value


def _managed_user_value(record: dict[str, Any]) -> bool:
    value = _optional_bool(record, "managed_user")
    if value is None:
        return False
    return value


def _managed_checkout_value(record: dict[str, Any]) -> bool:
    value = _optional_bool(record, "managed_checkout")
    if value is None:
        return False
    return value


def _project_dir_value(record: dict[str, Any]) -> str:
    project_dir = _optional_str(record, "project_dir")
    if project_dir:
        return project_dir
    legacy = _optional_str(record, "projectdir")
    if legacy and not _managed_checkout_value(record):
        return legacy
    if legacy and "source" not in record and "github" in record:
        return legacy
    if legacy:
        raise ProjectValidationError(
            "legacy field projectdir is only accepted for adopted or legacy "
            "source-backed projects; use project_dir in managed records"
        )
    return "checkout"


def _source_value(record: dict[str, Any]) -> str:
    source = _optional_str(record, "source")
    if source:
        return source
    github = _optional_str(record, "github")
    if github:
        return github
    raise ProjectValidationError("missing or invalid field: source")


def _source_type_value(record: dict[str, Any]) -> SourceType:
    source_type = _optional_str(record, "source_type")
    if source_type is None:
        source = _source_value(record)
        if source.startswith("/"):
            return "local_git"
        return "git"
    if source_type not in {"git", "local_git"}:
        raise ProjectValidationError("invalid field: source_type")
    return source_type


def project_from_record(record: dict[str, Any], *, name: str | None = None) -> DeployProject:
    project_name = name or _require_str(record, "project")
    project_type = command_name_to_project_type(_require_str(record, "type"))
    hostname = _require_str(record, "hostname")

    if project_type == "static_site":
        return StaticSiteProject(
            name=project_name,
            project_type=project_type,
            hostname=hostname,
            source_type=_source_type_value(record),
            source=_source_value(record),
            username=_require_str(record, "username"),
            project_dir=_project_dir_value(record),
            home=_optional_str(record, "home") or None,
            managed_user=_managed_user_value(record),
            managed_checkout=_managed_checkout_value(record),
            directory_listing=record.get("directory_listing", False),
        )

    if project_type == "redirect_site":
        to_hostname = _optional_str(record, "to_hostname") or _optional_str(record, "to_hostame")
        if not to_hostname:
            raise ProjectValidationError("missing or invalid field: to_hostname")
        return RedirectSiteProject(
            name=project_name,
            project_type=project_type,
            hostname=hostname,
            to_hostname=to_hostname,
        )

    if project_type == "wsgi_site":
        return WsgiSiteProject(
            name=project_name,
            project_type=project_type,
            hostname=hostname,
            source_type=_source_type_value(record),
            source=_source_value(record),
            username=_require_str(record, "username"),
            project_dir=_project_dir_value(record),
            home=_optional_str(record, "home") or None,
            managed_user=_managed_user_value(record),
            managed_checkout=_managed_checkout_value(record),
            allow_dotfiles=record.get("allow_dotfiles", False),
        )

    if project_type == "custom":
        config = record.get("config")
        if config is not True:
            raise ProjectValidationError("missing or invalid field: config")
        return CustomProject(
            name=project_name,
            project_type=project_type,
            hostname=hostname,
            config=True,
        )

    if project_type == "go_site":
        upstream_port = record.get("upstream_port", record.get("port"))
        if not isinstance(upstream_port, int):
            raise ProjectValidationError("missing or invalid field: upstream_port")
        return GoSiteProject(
            name=project_name,
            project_type=project_type,
            hostname=hostname,
            source_type=_source_type_value(record),
            source=_source_value(record),
            username=_require_str(record, "username"),
            project_dir=_project_dir_value(record),
            upstream_port=upstream_port,
            home=_optional_str(record, "home") or None,
            managed_user=_managed_user_value(record),
            managed_checkout=_managed_checkout_value(record),
            binary_name=_optional_str(record, "binary_name") or None,
            service_name=_optional_str(record, "service_name") or None,
            allow_dotfiles=record.get("allow_dotfiles", False),
        )

    upstream_port = record.get("upstream_port", record.get("port"))
    if not isinstance(upstream_port, int):
        raise ProjectValidationError("missing or invalid field: upstream_port")
    upstream_host = _optional_str(record, "upstream_host") or "127.0.0.1"
    upstream_scheme = _optional_str(record, "upstream_scheme") or "http"
    if upstream_scheme not in {"http", "https"}:
        raise ProjectValidationError("invalid field: upstream_scheme")
    return ProxyProject(
        name=project_name,
        project_type=project_type,
        hostname=hostname,
        upstream_host=upstream_host,
        upstream_port=upstream_port,
        upstream_scheme=upstream_scheme,
        upstream_ca_file=_optional_str(record, "upstream_ca_file"),
    )


def project_path(project_dir: Path, name: str) -> Path:
    check_project_name(name)
    return project_dir / name


def fragment_path(project_dir: Path, name: str) -> Path:
    check_project_name(name)
    return project_dir / f"{name}.conf"
