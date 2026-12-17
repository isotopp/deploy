"""Give the service of an existing Go site the limits that new ones have.

Only `restart --confine` does this, because an application may depend on what the limits take
away. The old unit is kept beside the new one.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path

from .command_common import CommonOptions
from .errors import ServiceUnitError
from .fs import FileSystem
from .models import DeployProject, GoSiteProject
from .runner import CommandRunner
from .runtime import RunMode
from .service_units import UnitOwner, inspect_service_unit
from .systemd import render_go_site_service, render_go_site_service_1_0_5
from .validation import DOCS

# systemd restarts a service that ended after RestartSec=5. Looking once a second for this long
# finds each one that ends within the first seconds, and does not mistake a new start for success.
CHECKS = 5
CHECK_INTERVAL_SECONDS = 1
MAX_LINES_SHOWN = 10


@dataclass(frozen=True)
class Confinement:
    unit_name: str
    path: Path
    old_text: str
    new_text: str


def saved_unit_path(unit_path: Path) -> Path:
    """Where the previous unit is kept. systemd ignores files with such an ending."""
    return unit_path.with_name(f"{unit_path.name}.before-confine")


def plan_confinement(project: DeployProject, options: CommonOptions) -> Confinement:
    """Check that the unit can be replaced without losing anything of the operator."""
    start = f"cannot confine {project.name}"
    if not isinstance(project, GoSiteProject):
        raise ServiceUnitError(f"{start}: only go sites have a service. Nothing was changed.")
    unit = inspect_service_unit(project, options)
    if unit.owner is UnitOwner.NOBODY:
        raise ServiceUnitError(
            f"{start}: this machine has no unit file {unit.name}. Nothing was changed."
        )
    if unit.owner is not UnitOwner.PROJECT or unit.path is None or unit.text is None:
        raise ServiceUnitError(
            f"{start}: {unit.describe()}. If it serves only this site, put the line "
            f"'# deploy-project: {project.name}' at its top and try again. {DOCS}"
            "/06-upgrading-from-1.0.5.md#limit-your-go-sites has the steps. "
            "Nothing was changed."
        )
    new_text = render_go_site_service(project)
    added = _lines_of_the_operator(unit.text, new_text, render_go_site_service_1_0_5(project) or "")
    if added:
        raise ServiceUnitError(
            f"{start}: {unit.path} has settings that deploy did not write or that no longer "
            f"match the record: {', '.join(added)}. Move those you need to a file of your own "
            f"with 'systemctl edit {unit.name}', remove all of them from {unit.path}, and try "
            "again. Nothing was changed."
        )
    saved = saved_unit_path(unit.path)
    if new_text != unit.text and os.path.lexists(saved) and not _is_copy(saved, unit.text):
        raise ServiceUnitError(
            f"{start}: {saved} still has the unit from an earlier run. Move it away or remove "
            "it, and try again. Nothing was changed."
        )
    return Confinement(unit.name, unit.path, unit.text, new_text)


def confine_service(plan: Confinement, options: CommonOptions) -> tuple[dict[str, Path], list[str]]:
    """Write the unit, restart the service and check that it stays up.

    Return the written files and warnings.
    """
    written: dict[str, Path] = {}
    warnings: list[str] = []
    runner = CommandRunner(options.execution)
    if plan.new_text == plan.old_text:
        warnings.append(f"{plan.path} already has the current limits and was not changed")
    else:
        written["previous_unit_file"] = _save_old_unit(plan, options)
        with options.execution.saved_files.paused():
            written["systemd_unit_file"] = FileSystem(options.execution).replace_text(
                plan.path, plan.new_text
            )
        runner.run(["systemctl", "daemon-reload"])
    restarted = runner.run(["systemctl", "restart", plan.unit_name], check=False)
    if restarted.returncode != 0 or not _stays_up(plan.unit_name, runner, options):
        raise ServiceUnitError(_failure_message(plan))
    return written, warnings


def _save_old_unit(plan: Confinement, options: CommonOptions) -> Path:
    saved = saved_unit_path(plan.path)
    if options.execution.mode is not RunMode.LIVE:
        return FileSystem(options.execution).replace_text(saved, plan.old_text)
    if not os.path.lexists(saved):
        # A second name for the same file keeps its owner and permissions. The new unit then
        # takes over the first name, so there is a complete unit at every moment.
        os.link(plan.path, saved)
    return saved


def _stays_up(unit_name: str, runner: CommandRunner, options: CommonOptions) -> bool:
    """`systemctl restart` succeeds even if the application ends a moment later."""
    live = options.execution.mode is RunMode.LIVE
    for _ in range(CHECKS if live else 1):
        if live:
            time.sleep(CHECK_INTERVAL_SECONDS)
        result = runner.run(["systemctl", "is-active", "--quiet", unit_name], check=False)
        if result.returncode != 0:
            return False
    return True


def _failure_message(plan: Confinement) -> str:
    message = (
        f"{plan.unit_name} does not keep running with the limits. Look for the reason with "
        f"'journalctl -u {plan.unit_name} -n 50'. {DOCS}/04-site-types.md#loosen-a-limit shows "
        "how to allow what the application needs."
    )
    saved = saved_unit_path(plan.path)
    if os.path.lexists(saved):
        message += (
            f" To go back to the old unit: mv {saved} {plan.path} && systemctl daemon-reload "
            f"&& systemctl restart {plan.unit_name}"
        )
    return message


def _lines_of_the_operator(text: str, *known_texts: str) -> list[str]:
    """Name the lines that no version of `deploy` wrote, without values, which can be secret."""
    known = {line for known_text in known_texts for line in known_text.splitlines()}
    found = [
        f"line {number} ({line.split('=', 1)[0].strip()})"
        for number, line in enumerate((line.strip() for line in text.splitlines()), start=1)
        if line and line not in known and not line.startswith(("#", ";"))
    ]
    if len(found) > MAX_LINES_SHOWN:
        found[MAX_LINES_SHOWN:] = [f"{len(found) - MAX_LINES_SHOWN} more"]
    return found


def _is_copy(path: Path, text: str) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    return path.read_bytes() == text.encode("utf-8", errors="replace")
