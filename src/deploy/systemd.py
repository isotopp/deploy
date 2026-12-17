from __future__ import annotations

import re
from pathlib import Path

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


def render_go_site_service(project: GoSiteProject) -> str:
    return (
        "# Written by deploy. The next line tells deploy that this file is its own.\n"
        f"{MARKER}{project.name}\n"
        f"{render_go_site_service_1_0_5(project)}"
    )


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
