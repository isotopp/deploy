from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from socket import getfqdn

from .errors import SettingsError


@dataclass(frozen=True)
class DeployPaths:
    project_dir: Path = Path("/etc/projects")
    deploy_config: Path = Path("/etc/deploy/config.json")
    systemd_unit_dir: Path = Path("/etc/systemd/system")
    httpd_conf: Path = Path("/etc/httpd/conf/httpd.conf")
    apache_sites_dir: Path = Path("/etc/httpd/conf.sites.d")
    apache_log_dir: Path = Path("/var/log/httpd")
    apache_tls_config: Path = Path("/etc/httpd/conf.d/ssldomain.conf")
    apache_macros_config: Path = Path("/etc/httpd/conf.d/macros.conf")
    ssl_conf: Path = Path("/etc/httpd/conf.d/ssl.conf")
    brotli_module_conf: Path = Path("/etc/httpd/conf.modules.d/00-brotli.conf")
    dav_module_conf: Path = Path("/etc/httpd/conf.modules.d/00-dav.conf")
    cgi_module_conf: Path = Path("/etc/httpd/conf.modules.d/01-cgi.conf")
    httpd_logrotate: Path = Path("/etc/logrotate.d/httpd")
    apache_sites_include: str = "IncludeOptional conf.sites.d/*.conf"
    machine_fqdn: str = field(default_factory=getfqdn)


@dataclass(frozen=True)
class DeploySettings:
    paths: DeployPaths = field(default_factory=DeployPaths)


def load_stored_settings(path: Path) -> dict[str, object]:
    """Read the settings that `deploy` keeps on this server. A missing file has none."""
    try:
        # Without O_NONBLOCK, a pipe at this path would block forever.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with open(fd, encoding="utf-8") as handle:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise SettingsError(f"{path} is not a regular file")
            record = json.load(handle)
    except FileNotFoundError:
        if path.is_symlink():
            raise SettingsError(_symlink_message(path)) from None
        return {}
    except OSError as exc:
        if path.is_symlink():
            raise SettingsError(_symlink_message(path)) from exc
        raise SettingsError(f"cannot read {path}: {exc.strerror}") from exc
    except (ValueError, RecursionError) as exc:
        raise SettingsError(
            f"{path} is not valid JSON: {exc}. Correct the file, or move it away and give "
            "the settings again"
        ) from exc
    if not isinstance(record, dict):
        raise SettingsError(f"{path} is not a JSON object")
    return record


def _symlink_message(path: Path) -> str:
    return f"{path} is a symbolic link, which deploy does not follow. Put the file itself there"
