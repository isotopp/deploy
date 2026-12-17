from __future__ import annotations

import os
import pwd
import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .apache import render_site_config
from .apache_bootstrap import run_bootstrap
from .apache_change import ApacheChange, ApacheService
from .apache_state import write_apache_state, write_tls_state_excluding
from .backups import manual_removal_advice
from .clashes import (
    check_new_site,
    existing_clash_warnings,
    project_sharing_account,
    release_site_file,
    site_content,
)
from .command_common import (
    CommonOptions,
    default_home,
    prepare_project_for_adopt,
    prepare_project_for_create,
)
from .credentials import hide_credentials
from .errors import (
    ApacheConfigError,
    BackupError,
    CommandExecutionError,
    ProjectNotFoundError,
    ProjectValidationError,
)
from .fs import FileSystem, read_text
from .gitops import build_update_plan, local_git_source
from .models import CustomProject, DeployProject, GoSiteProject, StaticSiteProject, WsgiSiteProject
from .notices import warn
from .output import dump_json, escape_controls
from .project_store import ProjectStore
from .runner import CommandResult, CommandRunner
from .runtime import RunMode, shell_join
from .service_limits import Confinement, confine_service, plan_confinement, saved_unit_path
from .service_units import (
    ServiceUnit,
    UnitOwner,
    check_existing_unit,
    ensure_unit_can_be_controlled,
    ensure_unit_can_be_written,
    inspect_service_unit,
    missing_unit_warning,
    uncovered_unit_warning,
    unit_left_alone_warning,
)
from .settings import DeploySettings
from .signals import Interruption, SignalGuard
from .source_backed import (
    GIT_ENVIRONMENT,
    AccountRemoval,
    MadeByCreate,
    account_paths,
    ensure_adoptable_source_backed_target,
    ensure_fresh_source_backed_target,
    ensure_update_safe,
    normalize_static_site_permissions,
    plan_account_removal,
    provision_source_backed_project,
    read_updater,
    remove_old_safe_directories,
    remove_saved_account,
    return_old_root_files,
    save_account,
)
from .source_bundle import bundle_path_for, read_source_branch, source_bundle
from .systemd import (
    go_site_binary_name,
    go_site_service_unit_name,
    go_site_service_unit_path,
    render_go_site_service,
)
from .validation import check_project_name, is_hostname


def stop_httpd(options: CommonOptions) -> None:
    # Never refuse: somebody may have to take the server offline just because of a mistake.
    try:
        failure = ApacheService(options).check()
    except CommandExecutionError:
        failure = None  # Without the program, nobody can tell.
    if failure is not None:
        warn(
            "Apache's configuration has a mistake. Apache will not start again until you have "
            f"corrected it. Apache says:\n{failure.error}"
        )
    CommandRunner(options.execution).run(["systemctl", "stop", "httpd.service"])


def _forced_command_warnings(result: CommandResult) -> list[str]:
    if result.returncode == 0:
        return []
    return [f"forced cleanup command failed ({result.returncode}): {' '.join(result.argv)}"]


def _go_site_checkout_path(project: GoSiteProject) -> Path:
    assert project.home is not None
    return Path(project.home) / project.project_dir


def _build_go_site_binary(project: GoSiteProject, options: CommonOptions) -> None:
    checkout_path = _go_site_checkout_path(project)
    runner = CommandRunner(options.execution)
    runner.run(
        ["go", "build", "-o", go_site_binary_name(project)],
        cwd=checkout_path,
        username=project.username,
    )


def _write_go_site_systemd_unit(project: GoSiteProject, options: CommonOptions) -> Path:
    file_system = FileSystem(options.execution)
    return file_system.replace_text(
        go_site_service_unit_path(project),
        render_go_site_service(project),
    )


def _enable_and_start_go_site_service(project: GoSiteProject, options: CommonOptions) -> None:
    runner = CommandRunner(options.execution)
    runner.run(["systemctl", "daemon-reload"])
    runner.run(["systemctl", "enable", "--now", go_site_service_unit_name(project)])


def _stop_go_site_service(
    unit: ServiceUnit, username: str, options: CommonOptions, *, force: bool
) -> list[str]:
    """Stop a service that runs as `username`, whose account is about to be saved and removed."""
    if unit.system_path is not None:
        return []
    ours = unit.owner is UnitOwner.PROJECT
    if not ours and (unit.owner is not UnitOwner.OPERATOR or unit.user != username):
        return []
    result = CommandRunner(options.execution).run(
        ["systemctl", "stop", unit.name], check=ours and not force
    )
    warnings = _forced_command_warnings(result)
    if not ours:
        warnings.insert(
            0,
            f"{unit.name} was only stopped, because it runs as {username}, "
            "the account of this site",
        )
    return warnings


def _delete_go_site_service(
    project: GoSiteProject,
    unit: ServiceUnit,
    options: CommonOptions,
    *,
    force: bool,
) -> tuple[Path | None, list[str]]:
    """Remove the unit if `deploy` wrote it. Return the removed file and warnings."""
    runner = CommandRunner(options.execution)
    if unit.owner is UnitOwner.NOBODY:
        return None, [f"{unit.name} was not found on this machine, so there was nothing to remove"]
    if unit.owner is not UnitOwner.PROJECT:
        return None, [unit_left_alone_warning(project, unit)]

    warnings = []
    if unit.system_path is None:
        result = runner.run(["systemctl", "disable", "--now", unit.name], check=not force)
        warnings.extend(_forced_command_warnings(result))
    else:
        # These commands go by name, so they could hit the service of the system.
        warnings.append(uncovered_unit_warning(unit))
    unit_path = options.execution.stage_path(go_site_service_unit_path(project))
    if options.execution.mode is not RunMode.DRY_RUN:
        unit_path.unlink(missing_ok=True)
        saved_unit_path(unit_path).unlink(missing_ok=True)
    result = runner.run(["systemctl", "daemon-reload"], check=not force)
    warnings.extend(_forced_command_warnings(result))
    return unit_path, warnings


def create_project(project: DeployProject, options: CommonOptions) -> int:
    reporter = options.execution.reporter
    with reporter.step("prepare project for create") if reporter else _noop_context():
        project = prepare_project_for_create(project)
        fragment: str | None = None
        if isinstance(project, CustomProject) and options.config_file is not None:
            fragment = read_text(options.config_file)
    with reporter.step("preflight create") if reporter else _noop_context():
        clash_warnings = check_new_site(project, options, "create", fragment=fragment)
        if isinstance(project, GoSiteProject):
            ensure_unit_can_be_written(project, options)
        ensure_fresh_source_backed_target(project, options)
    if isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        # A problem that is there already must not cost an account that has to be removed again.
        with reporter.step("check apache config") if reporter else _noop_context():
            with ApacheChange(options, _create_command(project), project.name) as change:
                change.check()
    made = MadeByCreate()
    with _telling_what_is_left(project, options, made):
        return _create_checked_project(project, options, fragment, clash_warnings, made)


def _create_command(project: DeployProject) -> str:
    return f"create {project.project_type.removesuffix('_site')} {project.name}"


@contextmanager
def _telling_what_is_left(
    project: DeployProject, options: CommonOptions, made: MadeByCreate
) -> Generator[None]:
    try:
        yield
    except ApacheConfigError:
        raise  # Its notice says it.
    except (Exception, KeyboardInterrupt) as exc:
        for line in _left_by_create(project, options, made):
            exc.add_note(line)
        raise


def _left_by_create(
    project: DeployProject, options: CommonOptions, made: MadeByCreate
) -> list[str]:
    """Say how to remove what this failed `create` has made.

    Never name what another command has made, or a site that has a record: it may be online.
    """
    if options.execution.mode is not RunMode.LIVE or not isinstance(
        project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)
    ):
        return []
    if os.path.lexists(options.project_dir / project.name):
        return []
    things: list[str] = []
    commands: list[str] = []
    if isinstance(project, GoSiteProject) and made.unit:
        unit, unit_path = go_site_service_unit_name(project), go_site_service_unit_path(project)
        if unit_path.exists():
            things.append(f"the service {unit}")
            commands += [
                shell_join(["systemctl", "disable", "--now", unit]),
                shell_join(["rm", str(unit_path)]),
                "systemctl daemon-reload",
            ]
    if made.account:
        account_home = default_home(project.username)
        things.append(f"the account {project.username} with its files in {account_home}")
        commands.append(shell_join(["userdel", "-r", project.username]))
        if project.home is not None and project.home != account_home:
            things.append(f"the directory {project.home}")
            commands.append(shell_join(["rm", "-rf", project.home]))
    if not things:
        return []
    return [
        f"This create left {', '.join(things)}. To remove this before you try again, run: "
        f"{' && '.join(commands)}"
    ]


def _create_checked_project(
    project: DeployProject,
    options: CommonOptions,
    fragment: str | None,
    clash_warnings: list[str],
    made: MadeByCreate,
) -> int:
    reporter = options.execution.reporter
    with reporter.step("provision source-backed project") if reporter else _noop_context():
        provision_source_backed_project(project, options, made)
    store = ProjectStore(options.project_dir, context=options.execution)
    fragment_file: Path | None = None
    systemd_unit_file: Path | None = None
    if isinstance(project, GoSiteProject):
        with reporter.step("build go binary") if reporter else _noop_context():
            _build_go_site_binary(project, options)
        with reporter.step("write go systemd unit") if reporter else _noop_context():
            systemd_unit_file = _write_go_site_systemd_unit(project, options)
            made.unit = True
        with reporter.step("enable and start go service") if reporter else _noop_context():
            _enable_and_start_go_site_service(project, options)
    with ApacheChange(
        options,
        _create_command(project),
        project.name,
        fragment=options.config_file if fragment is not None else None,
        left_behind=lambda: _left_by_create(project, options, made),
    ) as change:
        if fragment is not None:
            with reporter.step("store custom fragment") if reporter else _noop_context():
                fragment_file = store.save_fragment(project.name, fragment)
        with reporter.step("write apache state") if reporter else _noop_context():
            written, warnings = write_apache_state(project, options=options, store=store)
            warnings = [*clash_warnings, *warnings]
        with reporter.step("check apache config") if reporter else _noop_context():
            change.check()
        with reporter.step("restart httpd") if reporter else _noop_context():
            warnings.extend(change.restart())
    site_config = render_site_config(project, fragment_content=store.load_fragment(project.name))
    if options.json_output:
        print(
            dump_json(
                {
                    "phase": "apply",
                    "mode": options.execution.mode.value,
                    "project": project,
                    "written": written,
                    "fragment_file": fragment_file,
                    "systemd_unit_file": systemd_unit_file,
                    "apache_site": site_config,
                    "warnings": warnings,
                    "command_log": options.execution.command_log_path(),
                }
            )
        )
        return 0

    print(f"mode: {options.execution.mode.value}")
    for label, path in written.items():
        print(f"{label}: {path}")
    if fragment_file is not None:
        print(f"fragment_file: {fragment_file}")
    if systemd_unit_file is not None:
        print(f"systemd_unit_file: {systemd_unit_file}")
    for warning in warnings:
        print(f"warning: {warning}")
    if options.execution.command_log_path() is not None:
        print(f"command_log: {options.execution.command_log_path()}")
    return 0


def adopt_project(project: DeployProject, options: CommonOptions) -> int:
    reporter = options.execution.reporter
    with reporter.step("prepare project for adopt") if reporter else _noop_context():
        project = prepare_project_for_adopt(project)
    with reporter.step("preflight adopt") if reporter else _noop_context():
        clash_warnings = check_new_site(project, options, "adopt")
        ensure_adoptable_source_backed_target(project, options)
        unit_warnings: list[str] = []
        if isinstance(project, GoSiteProject):
            unit = check_existing_unit(project, options, "adopt")
            if unit.owner is UnitOwner.NOBODY:
                unit_warnings.append(missing_unit_warning(project, unit))
    store = ProjectStore(options.project_dir, context=options.execution)
    command = _create_command(project).replace("create", "adopt", 1)
    with ApacheChange(options, command, project.name) as change:
        with reporter.step("write apache state") if reporter else _noop_context():
            written, warnings = write_apache_state(project, options=options, store=store)
            warnings = [*clash_warnings, *unit_warnings, *warnings]
        with reporter.step("check apache config") if reporter else _noop_context():
            change.check()
        with reporter.step("restart httpd") if reporter else _noop_context():
            warnings.extend(change.restart())
    site_config = render_site_config(project, fragment_content=store.load_fragment(project.name))
    if options.json_output:
        print(
            dump_json(
                {
                    "phase": "adopt",
                    "mode": options.execution.mode.value,
                    "project": project,
                    "written": written,
                    "apache_site": site_config,
                    "warnings": warnings,
                    "command_log": options.execution.command_log_path(),
                }
            )
        )
        return 0

    print(f"mode: {options.execution.mode.value}")
    for label, path in written.items():
        print(f"{label}: {path}")
    for warning in warnings:
        print(f"warning: {warning}")
    if options.execution.command_log_path() is not None:
        print(f"command_log: {options.execution.command_log_path()}")
    return 0


def restart_project(name: str, options: CommonOptions, *, confine: bool = False) -> int:
    reporter = options.execution.reporter
    store = ProjectStore(options.project_dir, context=options.execution)
    with reporter.step("load project") if reporter else _noop_context():
        project = store.load_with_warning(name)
    if isinstance(project, GoSiteProject):
        with reporter.step("check go service") if reporter else _noop_context():
            ensure_unit_can_be_controlled(project, options, "restart")
    # Refuses before anything is written.
    new_limits = plan_confinement(project, options) if confine else None
    with ApacheChange(
        options,
        f"restart {name} --confine" if confine else f"restart {name}",
        name,
        fragment=_stored_fragment(project, store),
        left_behind=lambda: _left_by_confine(new_limits, written),
    ) as change:
        with reporter.step("write apache state") if reporter else _noop_context():
            written, warnings = write_apache_state(project, options=options, store=store)
            warnings = [*existing_clash_warnings(project, options), *warnings]
        with reporter.step("check apache config") if reporter else _noop_context():
            change.check()
        if isinstance(project, GoSiteProject):
            with reporter.step("restart go service") if reporter else _noop_context():
                if new_limits is not None:
                    unit_files, unit_warnings = confine_service(new_limits, options)
                    written.update(unit_files)
                    warnings = [*unit_warnings, *warnings]
                else:
                    runner = CommandRunner(options.execution)
                    runner.run(["systemctl", "restart", go_site_service_unit_name(project)])
        with reporter.step("restart httpd") if reporter else _noop_context():
            warnings.extend(change.restart())
    if options.json_output:
        print(
            dump_json(
                {
                    "phase": "restart",
                    "mode": options.execution.mode.value,
                    "project": project,
                    "written": written,
                    "warnings": warnings,
                    "command_log": options.execution.command_log_path(),
                }
            )
        )
        return 0

    print(f"mode: {options.execution.mode.value}")
    for label, path in written.items():
        print(f"{label}: {path}")
    for warning in warnings:
        print(f"warning: {warning}")
    if options.execution.command_log_path() is not None:
        print(f"command_log: {options.execution.command_log_path()}")
    return 0


def _stored_fragment(project: DeployProject, store: ProjectStore) -> Path | None:
    return store.fragment_path(project.name) if isinstance(project, CustomProject) else None


def _left_by_confine(plan: Confinement | None, written: dict[str, Path]) -> list[str]:
    """The limits work, as their own check has found. So they stay."""
    saved = written.get("previous_unit_file")
    if plan is None or saved is None:
        return []
    return [f"The service {plan.unit_name} keeps its new limits. The old file is {saved}."]


def start_project(name: str, options: CommonOptions) -> int:
    reporter = options.execution.reporter
    store = ProjectStore(options.project_dir, context=options.execution)
    with reporter.step("load project") if reporter else _noop_context():
        project = store.load_with_warning(name)
    if isinstance(project, GoSiteProject):
        with reporter.step("check go service") if reporter else _noop_context():
            ensure_unit_can_be_controlled(project, options, "start")
    with ApacheChange(
        options, f"start {name}", name, fragment=_stored_fragment(project, store)
    ) as change:
        with reporter.step("write apache state") if reporter else _noop_context():
            written, warnings = write_apache_state(project, options=options, store=store)
            warnings = [*existing_clash_warnings(project, options), *warnings]
        with reporter.step("check apache config") if reporter else _noop_context():
            change.check()
        if isinstance(project, GoSiteProject):
            with reporter.step("start go service") if reporter else _noop_context():
                runner = CommandRunner(options.execution)
                runner.run(["systemctl", "start", go_site_service_unit_name(project)])
        with reporter.step("start httpd") if reporter else _noop_context():
            warnings.extend(change.start())
    if options.json_output:
        print(
            dump_json(
                {
                    "phase": "start",
                    "mode": options.execution.mode.value,
                    "project": project,
                    "written": written,
                    "warnings": warnings,
                    "command_log": options.execution.command_log_path(),
                }
            )
        )
        return 0

    print(f"mode: {options.execution.mode.value}")
    for label, path in written.items():
        print(f"{label}: {path}")
    for warning in warnings:
        print(f"warning: {warning}")
    if options.execution.command_log_path() is not None:
        print(f"command_log: {options.execution.command_log_path()}")
    return 0


def stop_project(name: str, options: CommonOptions) -> int:
    reporter = options.execution.reporter
    store = ProjectStore(options.project_dir, context=options.execution)
    with reporter.step("load project") if reporter else _noop_context():
        project = store.load(name)
    if isinstance(project, GoSiteProject):
        with reporter.step("check go service") if reporter else _noop_context():
            ensure_unit_can_be_controlled(project, options, "stop")
    with reporter.step("stop httpd") if reporter else _noop_context():
        stop_httpd(options)
    if isinstance(project, GoSiteProject):
        with reporter.step("stop go service") if reporter else _noop_context():
            runner = CommandRunner(options.execution)
            runner.run(["systemctl", "stop", go_site_service_unit_name(project)])
    if options.json_output:
        print(
            dump_json(
                {
                    "phase": "stop",
                    "mode": options.execution.mode.value,
                    "project": project,
                    "command_log": options.execution.command_log_path(),
                }
            )
        )
        return 0

    print(f"mode: {options.execution.mode.value}")
    print(f"project: {project.name}")
    if options.execution.command_log_path() is not None:
        print(f"command_log: {options.execution.command_log_path()}")
    return 0


@dataclass(frozen=True)
class DeleteReport:
    warnings: list[str]
    project: DeployProject | None = None
    project_file: Path | None = None
    fragment_file: Path | None = None
    apache_site_file: Path | None = None
    systemd_unit_file: Path | None = None
    backup_archive: Path | None = None
    tls_file: Path | None = None


def _print_delete_report(report: DeleteReport, options: CommonOptions, *, force: bool) -> None:
    if options.json_output:
        print(
            dump_json(
                {
                    "phase": "delete",
                    "mode": options.execution.mode.value,
                    "force": force,
                    "project": report.project,
                    "deleted": {
                        "project_file": report.project_file,
                        "fragment_file": report.fragment_file,
                        "apache_site_file": report.apache_site_file,
                        "systemd_unit_file": report.systemd_unit_file,
                        "backup_archive": report.backup_archive,
                    },
                    "written": {"apache_tls_file": report.tls_file},
                    "warnings": report.warnings,
                    "command_log": options.execution.command_log_path(),
                }
            )
        )
        return

    print(f"mode: {options.execution.mode.value}")
    print(f"force: {force}")
    for label, path in (
        ("deleted project_file", report.project_file),
        ("deleted fragment_file", report.fragment_file),
        ("deleted apache_site_file", report.apache_site_file),
        ("deleted systemd_unit_file", report.systemd_unit_file),
        ("backup_archive", report.backup_archive),
        ("written apache_tls_file", report.tls_file),
    ):
        if path is not None:
            print(f"{label}: {path}")
    for warning in report.warnings:
        print(f"warning: {warning}")
    if options.execution.command_log_path() is not None:
        print(f"command_log: {options.execution.command_log_path()}")


def _delete_invalid_project(
    name: str,
    error: ProjectValidationError,
    store: ProjectStore,
    options: CommonOptions,
    *,
    force: bool,
) -> int:
    """Remove a record that failed validation without trusting what it says.

    Only the Apache site file is removed besides the record, and only if the hostname is valid
    and no other project is served from it. The record's account, home and service are left alone.
    """
    reporter = options.execution.reporter
    warnings = [
        f"project record {name} is invalid ({error}): its account, home directory and service, "
        "if any, were not touched; check them manually"
    ]
    hostname = _invalid_project_hostname(name, store)
    site_file: Path | None = None
    if hostname is None:
        warnings.append(
            "Apache site file not removed, because the record has no usable hostname; "
            f"check {options.apache_sites_dir} manually"
        )
    with ApacheChange(
        options, f"delete {name}", name, force=force,
        when_interrupted=lambda: [
            f"The record and the Apache file of project {name} are removed.",
            f"Next step: look after the rest yourself. {warnings[0]}.",
        ],
    ) as change:  # fmt: skip
        with reporter.step("delete project metadata") if reporter else _noop_context():
            project_file = store.delete(name)
            fragment_file = store.delete_fragment(name)
            if hostname is not None:
                site_file, site_warnings = release_site_file(name, hostname, options)
                warnings.extend(site_warnings)
        with reporter.step("rewrite tls state") if reporter else _noop_context():
            tls_file, tls_warnings = write_tls_state_excluding(
                options,
                store,
                excluded_names={name},
                removed_hostname=hostname if site_file is not None else None,
            )
        warnings.extend(tls_warnings)
        with reporter.step("check apache config") if reporter else _noop_context():
            warnings.extend(change.check())
        with reporter.step("restart httpd") if reporter else _noop_context():
            warnings.extend(change.restart(wait=False))
    _print_delete_report(
        DeleteReport(
            warnings=warnings,
            project_file=project_file,
            fragment_file=fragment_file,
            apache_site_file=site_file,
            tls_file=tls_file,
        ),
        options,
        force=force,
    )
    return 0


def _invalid_project_hostname(name: str, store: ProjectStore) -> str | None:
    try:
        hostname = store.load_record(name).get("hostname")
    except ProjectValidationError:
        return None
    if not isinstance(hostname, str) or not is_hostname(hostname):
        return None
    return hostname


def _kept_account_warning(project: DeployProject, reason: Exception) -> str:
    """Explain what `--force` left behind, and how to finish by hand."""
    assert isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject))
    return (
        f"{reason}. So the account {project.username} and its home directory were kept, also with "
        "--force. Solve this problem first. "
        f"{manual_removal_advice(project.username, account_paths(project))}"
    )


@dataclass
class _DeleteProgress:
    """How far a `delete` has come, to say what is true if somebody interrupts it."""

    project: DeployProject
    removal: AccountRemoval | None
    options: CommonOptions
    # After the step that removes the site from Apache.
    offline: bool = False
    apache_restarted: bool = True
    removes_service: bool = False
    archive: Path | None = None
    removes_account: bool = False

    def explain(self) -> list[str]:
        name, removal = self.project.name, self.removal
        record = self.options.project_dir / name
        if not os.path.lexists(record):
            return [f"Site {name} is deleted, and nothing is left to do."]
        lines = [
            f"Now site {name} is offline."
            if self.apache_restarted
            else f"Now site {name} is not in Apache's files any more, but Apache was not restarted."
        ]
        again = f"'deploy delete {name}'"
        if self.archive is not None:
            lines.append(f"Its backup is complete: {self.archive}.")
        if removal is None:
            lines.append("The project record is still there.")
        elif not self.removes_account:
            lines.append(
                f"The account {removal.username}, its home directory and the project record are "
                "still there."
            )
        elif _has_account(removal.username):
            lines.append(
                f"The account {removal.username} still exists, but its files may be incomplete. "
                "Keep the backup, because another delete saves only what is left."
            )
        else:
            lines.append(
                f"The account {removal.username} is gone, but the project record is still there. "
                f"Files may be left in {', '.join(map(str, removal.paths))}."
            )
        if self.removes_service or self.removes_account:
            lines.append(f"Next step: run {again} again to finish.")
        else:
            lines.append(
                f"Next step: run {again} again to finish, or 'deploy restart {name}' to bring the "
                "site back."
            )
        return lines


def _has_account(username: str) -> bool:
    try:
        pwd.getpwnam(username)
    except KeyError:
        return False
    return True


@contextmanager
def _explaining_interruptions(
    progress: _DeleteProgress, options: CommonOptions
) -> Generator[None]:
    """Also a lost connection ends `delete` with an explanation, and without half a backup."""
    signals = SignalGuard()
    if options.execution.mode is RunMode.LIVE:
        signals.install()
    try:
        yield
    except Interruption as stop:
        if progress.offline and not stop.explained:
            stop.explain(progress.explain())
        raise
    finally:
        signals.uninstall()


def delete_project(name: str, options: CommonOptions, *, force: bool = False) -> int:
    reporter = options.execution.reporter
    check_project_name(name)
    store = ProjectStore(options.project_dir, context=options.execution)
    try:
        with reporter.step("load project") if reporter else _noop_context():
            project = store.load(name)
    except ProjectNotFoundError:
        if not force:
            raise
        _print_delete_report(
            DeleteReport(warnings=[f"project already absent: {name}"]), options, force=force
        )
        return 0
    except ProjectValidationError as exc:
        return _delete_invalid_project(name, exc, store, options, force=force)
    unit = inspect_service_unit(project, options) if isinstance(project, GoSiteProject) else None
    content = site_content(project, options)
    record = (options.project_dir / name).absolute()
    with reporter.step("plan account removal") if reporter else _noop_context():
        try:
            removal, removal_warnings = plan_account_removal(
                project, project_sharing_account(project, options), record, options
            )
        except BackupError as exc:
            if not force:
                raise BackupError(f"cannot delete {name}: {exc}. Nothing was changed.") from exc
            removal, removal_warnings = None, [_kept_account_warning(project, exc)]

    progress = _DeleteProgress(project, removal, options)
    with _explaining_interruptions(progress, options):
        return _delete_planned_project(
            project, unit, content, removal_warnings, progress, options, force=force
        )


def _delete_planned_project(
    project: DeployProject,
    unit: ServiceUnit | None,
    content: str,
    removal_warnings: list[str],
    progress: _DeleteProgress,
    options: CommonOptions,
    *,
    force: bool,
) -> int:
    reporter = options.execution.reporter
    name, removal = project.name, progress.removal
    store = ProjectStore(options.project_dir, context=options.execution)
    warnings: list[str] = []
    # First take the site offline, so that its data no longer changes. All of this can be undone
    # with `deploy restart`.
    change = ApacheChange(
        options, f"delete {name}", name, force=force, when_interrupted=progress.explain
    )
    with change:
        with reporter.step("delete apache site file") if reporter else _noop_context():
            deleted_site_file, site_warnings = release_site_file(
                name, project.hostname, options, content=content
            )
        with reporter.step("rewrite tls state") if reporter else _noop_context():
            tls_file, tls_warnings = write_tls_state_excluding(
                options,
                store,
                excluded_names={name},
                removed_hostname=project.hostname if deleted_site_file is not None else None,
            )
        with reporter.step("check apache config") if reporter else _noop_context():
            apache_warnings = change.check()
        with reporter.step("restart httpd") if reporter else _noop_context():
            apache_warnings += change.restart(wait=False)
        progress.apache_restarted = not change.leave_apache_alone
    progress.offline = True
    with reporter.step("remove old git safe directories") if reporter else _noop_context():
        safe_directory_warnings = remove_old_safe_directories(project, options, force=force)
    warnings.extend([*site_warnings, *tls_warnings, *apache_warnings, *safe_directory_warnings])

    # Then save the data. Nothing is lost up to here, and the record stays until the end, so
    # that a failed `delete` can be repeated.
    deleted_unit_file: Path | None = None
    service_warnings: list[str] = []
    if unit is not None and unit.system_path is not None:
        # The unit must go first, because systemctl could reach the service that it hides.
        assert isinstance(project, GoSiteProject)
        progress.removes_service = True
        deleted_unit_file, service_warnings = _delete_go_site_service(
            project, unit, options, force=force
        )
        unit = None
    backup_archive: Path | None = None
    if removal is not None:
        try:
            if unit is not None:
                with reporter.step("stop go service") if reporter else _noop_context():
                    service_warnings += _stop_go_site_service(
                        unit, removal.username, options, force=force
                    )
            with reporter.step("save account") if reporter else _noop_context():
                removal = progress.removal = save_account(removal, options)
            backup_archive = progress.archive = removal.archive
        except (BackupError, CommandExecutionError) as exc:
            if not force:
                failure = BackupError(str(exc))
                for note in getattr(exc, "__notes__", ()):
                    failure.add_note(note)
                for warning in service_warnings:
                    failure.add_note(f"warning: {warning}")
                failure.add_note(
                    f"The account {removal.username}, its home directory and the project record "
                    "were kept, but the site is offline. Solve the problem, then run "
                    f"'deploy delete {name}' again, or 'deploy restart {name}' to bring the site "
                    "back."
                )
                raise failure from exc
            removal_warnings = [_kept_account_warning(project, exc)]
            removal = None
    warnings.extend(removal_warnings)

    # From here on, nothing can be undone without the archive.
    if isinstance(project, GoSiteProject) and unit is not None:
        progress.removes_service = True
        with reporter.step("delete go service") if reporter else _noop_context():
            deleted_unit_file, unit_warnings = _delete_go_site_service(
                project, unit, options, force=force
            )
        service_warnings += unit_warnings
    warnings.extend(service_warnings)
    if removal is not None:
        progress.removes_account = True
        with reporter.step("remove account") if reporter else _noop_context():
            try:
                warnings.extend(remove_saved_account(removal, options))
            except CommandExecutionError as exc:
                if not force:
                    # A service that is still running can be the cause.
                    for warning in service_warnings:
                        exc.add_note(f"warning: {warning}")
                    exc.add_note(
                        "The project record was kept. Solve the problem, then run "
                        f"'deploy delete {name}' again, which makes another backup."
                    )
                    raise
                warnings.append(f"{exc}. To finish, run: userdel -r {removal.username}")
    with reporter.step("delete project metadata") if reporter else _noop_context():
        deleted_project_file = store.delete(name)
        deleted_fragment_file = store.delete_fragment(name)
    _print_delete_report(
        DeleteReport(
            warnings=warnings,
            project=project,
            project_file=deleted_project_file,
            fragment_file=deleted_fragment_file,
            apache_site_file=deleted_site_file,
            systemd_unit_file=deleted_unit_file,
            backup_archive=backup_archive,
            tls_file=tls_file,
        ),
        options,
        force=force,
    )
    return 0


def _warn_about_short_source_path(
    project: StaticSiteProject | WsgiSiteProject | GoSiteProject, store: ProjectStore
) -> None:
    """Up to 1.0.5, records kept a local source as typed."""
    if project.source_type != "local_git" or project.source.startswith("/"):
        return
    print(
        f"warning: the source of project {project.name} is {project.source!r}, which depends on "
        f"how you run deploy. This update uses {local_git_source(project)}. If that is right, "
        f"write it as \"source\" into {store.project_dir / project.name}.",
        file=sys.stderr,
    )


def update_project(name: str, options: CommonOptions) -> int:
    reporter = options.execution.reporter
    store = ProjectStore(options.project_dir, context=options.execution)
    with reporter.step("load project") if reporter else _noop_context():
        project = store.load_with_warning(name)
    bundle: Path | None = None
    source_backed = isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject))
    if source_backed:
        bundle = bundle_path_for(project)
        _warn_about_short_source_path(project, store)
    if isinstance(project, GoSiteProject):
        with reporter.step("check go service") if reporter else _noop_context():
            ensure_unit_can_be_controlled(project, options, "update")
    for warning in existing_clash_warnings(project, options):
        print(f"warning: {warning}", file=sys.stderr)
    with reporter.step("build update plan") if reporter else _noop_context():
        plan = build_update_plan(project, bundle=bundle)
    if source_backed:
        with reporter.step("remove old git safe directories") if reporter else _noop_context():
            remove_old_safe_directories(project, options)
        with reporter.step("update safety checks") if reporter else _noop_context():
            ensure_update_safe(project, options)
            if bundle is not None:
                read_source_branch(project, options)
        with reporter.step("return root-owned files") if reporter else _noop_context():
            return_old_root_files(project, options)
    commands: list[tuple[str, ...]] = []
    if source_backed and plan.supported and plan.working_tree is not None:
        runner = CommandRunner(options.execution)

        def run_as_site_user(command: tuple[str, ...], env: dict[str, str] | None = None) -> None:
            runner.run(
                list(command),
                cwd=plan.working_tree,
                username=project.username,
                env=env,
                # Git asks for a password by showing the address of a checkout, with its token.
                hide_in_errors=env is GIT_ENVIRONMENT,
            )
            commands.append(tuple(hide_credentials(part) for part in command))

        with reporter.step("run update commands") if reporter else _noop_context():
            with source_bundle(project, bundle, options):
                for command in plan.pull_commands:
                    run_as_site_user(command, GIT_ENVIRONMENT)
            # Go sites have no updater.
            updater = None if isinstance(project, GoSiteProject) else read_updater(project, options)
            for command in plan.build_commands:
                run_as_site_user(command)
            if updater is not None:
                run_as_site_user(updater)
            if plan.restart_command is not None:
                # The only command for root. It must not start in a directory of the site.
                runner.run(list(plan.restart_command))
                commands.append(plan.restart_command)
        with reporter.step("normalize static site permissions") if reporter else _noop_context():
            normalize_static_site_permissions(project, options)
    if options.json_output:
        print(
            dump_json(
                {
                    "phase": "update",
                    "mode": options.execution.mode.value,
                    "project": project,
                    "supported": plan.supported,
                    "working_tree": plan.working_tree,
                    "commands": commands,
                    "reason": plan.reason,
                    "command_log": options.execution.command_log_path(),
                }
            )
        )
        return 0

    print(f"mode: {options.execution.mode.value}")
    print(f"supported: {plan.supported}")
    if plan.reason is not None:
        print(f"reason: {plan.reason}")
    if plan.working_tree is not None:
        print(f"working_tree: {plan.working_tree}")
    for command in commands:
        print("command:", escape_controls(" ".join(command)))
    if options.execution.command_log_path() is not None:
        print(f"command_log: {options.execution.command_log_path()}")
    return 0


def _warn_about_unreadable_logs(paths: list[Path], options: CommonOptions) -> None:
    """Explain why `logs` stays silent. Somebody may still be allowed to read one of them."""
    if options.execution.mode is not RunMode.LIVE:
        return
    for path in paths:
        try:
            path.open("rb").close()
        except PermissionError:
            print(
                f"warning: you are not allowed to read {path}, so its lines do not appear here. "
                "Become root to see them, for example with 'sudo -i'.",
                file=sys.stderr,
            )
        except OSError:
            pass  # tail says so.


def logs_project(name: str, options: CommonOptions) -> int:
    reporter = options.execution.reporter
    store = ProjectStore(options.project_dir, context=options.execution)
    with reporter.step("load project") if reporter else _noop_context():
        project = store.load(name)
    with reporter.step("resolve log paths") if reporter else _noop_context():
        error_log = DeploySettings().paths.apache_log_dir / f"error-{project.hostname}.log"
        access_log = DeploySettings().paths.apache_log_dir / f"access-{project.hostname}.log"
    _warn_about_unreadable_logs([error_log, access_log], options)
    runner = CommandRunner(options.execution)
    with reporter.step("open logs") if reporter else _noop_context():
        commands = [["tail", "-F", str(error_log), str(access_log)]]
        if isinstance(project, GoSiteProject):
            unit_name = go_site_service_unit_name(project)
            commands.append(["journalctl", "--no-pager", "-u", unit_name, "-f"])
        runner.follow(commands)
    if options.json_output:
        print(
            dump_json(
                {
                    "phase": "logs",
                    "mode": options.execution.mode.value,
                    "project": project,
                    "files": {
                        "error_log": error_log,
                        "access_log": access_log,
                    },
                    "service_unit": (
                        go_site_service_unit_name(project)
                        if isinstance(project, GoSiteProject)
                        else None
                    ),
                    "command_log": options.execution.command_log_path(),
                }
            )
        )
        return 0

    print(f"mode: {options.execution.mode.value}")
    print(f"error_log: {error_log}")
    print(f"access_log: {access_log}")
    if options.execution.command_log_path() is not None:
        print(f"command_log: {options.execution.command_log_path()}")
    return 0


class _noop_context:
    def __enter__(self):
        return None

    def __exit__(self, exc_type, exc, tb):
        return False


CERTIFICATE_TERMS = """\
Certificates come from Let's Encrypt. The configuration accepts its Subscriber Agreement
in your name (MDCertificateAgreement in ssldomain.conf). By running
`deploy bootstrap-apache`, you accept this agreement. Read it here:
https://letsencrypt.org/repository/
If you do not accept it, do not restart Apache."""


def bootstrap_apache(
    mode_all: bool,
    mode_ip_only: bool,
    options: CommonOptions,
    *,
    look_up_ip: bool,
    additional_ips: list[str],
    admin_email: str | None,
) -> int:
    flag = " --all" if mode_all else " --ip" if mode_ip_only else ""
    with ApacheChange(options, f"bootstrap-apache{flag}", None) as change:
        result = run_bootstrap(
            settings=DeploySettings(),
            context=options.execution,
            mode_all=mode_all,
            mode_ip_only=mode_ip_only,
            admin_email=admin_email,
            look_up_ip=look_up_ip,
            additional_ips=additional_ips,
            check=change.check,
        )
    # A question here could block a script forever, so this only informs.
    if result.first_run:
        print(CERTIFICATE_TERMS, file=sys.stderr)
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if options.json_output:
        print(
            dump_json(
                {
                    "phase": "bootstrap_apache",
                    "mode": options.execution.mode.value,
                    "all": mode_all,
                    "ip_only": mode_ip_only,
                    "additional_ips": result.additional_ips,
                    "written": result.written,
                    "external_ip": result.external_ip,
                    "admin_email": result.admin_email,
                    "warnings": result.warnings,
                    "command_log": options.execution.command_log_path(),
                }
            )
        )
        return 0

    print(f"mode: {options.execution.mode.value}")
    print(f"bootstrap_all: {mode_all}")
    print(f"bootstrap_ip_only: {mode_ip_only}")
    print(f"admin_email: {result.admin_email}")
    if result.additional_ips:
        print(f"additional_ips: {', '.join(result.additional_ips)}")
    if result.external_ip is not None:
        print(f"external_ip: {result.external_ip}")
    for label, path in result.written.items():
        print(f"{label}: {path}")
    if options.execution.command_log_path() is not None:
        print(f"command_log: {options.execution.command_log_path()}")
    return 0
