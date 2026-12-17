from __future__ import annotations

import re
from pathlib import Path

from .errors import ProjectValidationError
from .models import GoSiteProject
from .settings import DeploySettings

MARKER = "# deploy-project: "


def go_site_binary_name(project: GoSiteProject) -> str:
    return project.binary_name or project.name


def go_site_service_basename(project: GoSiteProject) -> str:
    # Records from versions up to 1.0.5 have no service_name. Their unit has the project's name.
    return project.service_name or project.name


def new_go_site_service_name(project: GoSiteProject) -> str:
    """The prefix keeps a site named `sshd` away from the service of that name."""
    return project.service_name or f"deploy-{project.name}"


def unit_marker(text: str) -> set[str]:
    """Return the projects that a unit file names in its marker, normally one or none."""
    return set(re.findall(rf"^{MARKER}(\S+)$", text, re.MULTILINE))


def go_site_service_unit_name(project: GoSiteProject) -> str:
    return f"{go_site_service_basename(project)}.service"


def go_site_service_unit_path(project: GoSiteProject) -> Path:
    return DeploySettings().paths.systemd_unit_dir / go_site_service_unit_name(project)


# Only limits that a web application does not notice. docs/04-site-types.md explains each of
# them, and how an operator loosens them.
SERVICE_LIMITS = """\
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectSystem=strict
ProtectHome=tmpfs
PrivateTmp=yes
TemporaryFileSystem=/dev/shm:mode=1777
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
ProtectKernelLogs=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
"""


def render_go_site_service(project: GoSiteProject) -> str:
    if project.home is None:
        raise ProjectValidationError(
            f'the record of project {project.name} has no "home", which its service needs'
        )
    home = Path(project.home)
    checkout_path = home / project.project_dir
    _refuse_unsafe_value("project", project.name)
    binary = _unit_word("binary_name", f"{checkout_path}/{go_site_binary_name(project)}")
    username = _unit_value("username", project.username)
    return (
        "# Written by deploy. The next line tells deploy that this file is its own.\n"
        f"{MARKER}{project.name}\n"
        "[Unit]\n"
        f"Description={_unit_value('hostname', project.hostname)} Go service\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"User={username}\n"
        f"Group={username}\n"
        # systemd takes this path as it is, with quotes as part of it.
        f"WorkingDirectory={_unit_value('project_dir', str(checkout_path))}\n"
        f"ExecStart={binary}\n"
        "Restart=always\n"
        "RestartSec=5\n"
        # The account may have another home, which the service cannot see.
        f"Environment={_unit_word('home', f'HOME={home}')}\n"
        # Makes the home visible and writable wherever it is, also if it is a link or a mount.
        # ReadWritePaths= fails below /home, which ProtectHome= empties.
        f"BindPaths={_unit_word('home', str(home))}\n"
        f"{SERVICE_LIMITS}\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )


def _refuse_unsafe_value(field: str, value: str) -> None:
    """Refuse what has no safe form in a unit file. The validation lets none of it through, yet.

    A line break starts another setting. systemd refuses quotes and backslashes in the path of a
    program, and a colon ends a path in BindPaths=.
    """
    if not value.isprintable() or value != value.strip() or re.search(r"""["'\\:]""", value):
        raise ProjectValidationError(
            f"invalid field: {field}: {value!r}: systemd cannot take quotes, backslashes, colons, "
            "control characters, or spaces at the start or end"
        )


def _unit_value(field: str, value: str) -> str:
    """Escape a value for a unit file. systemd expands `%`, but no `$` in the settings used here."""
    _refuse_unsafe_value(field, value)
    return value.replace("%", "%%")


def _unit_word(field: str, value: str) -> str:
    """Escape a value for a setting that takes a list separated by spaces."""
    escaped = _unit_value(field, value)
    return f'"{escaped}"' if re.search(r"[\s;]", escaped) else escaped


def render_go_site_service_1_0_5(project: GoSiteProject) -> str | None:
    """What every version up to 1.0.5 wrote for this record. Never change this text."""
    if project.home is None:
        return None
    checkout_path = Path(project.home) / project.project_dir
    binary_path = checkout_path / go_site_binary_name(project)
    return (
        "[Unit]\n"
        f"Description={project.hostname} Go service\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"User={project.username}\n"
        f"Group={project.username}\n"
        f"WorkingDirectory={checkout_path}\n"
        f"ExecStart={binary_path}\n"
        "Restart=always\n"
        "RestartSec=5\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )
