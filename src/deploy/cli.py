from __future__ import annotations

import argparse
import importlib.metadata
import io
import json
import os
import sys
import tomllib
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from .apache import render_site_config
from .apache_change import ApacheChange
from .apache_state import write_apache_state
from .clashes import check_changed_site
from .command_common import CommonOptions
from .command_handlers import (
    adopt_project,
    bootstrap_apache,
    create_project,
    delete_project,
    restart_project,
    update_project,
)
from .command_lock import command_lock
from .credentials import hide_credentials
from .error_output import ErrorReport, describe_error, print_error, print_error_document
from .errors import (
    ImportPreflightError,
    ProjectNotFoundError,
    ProjectValidationError,
    RootRequiredError,
)
from .export_files import write_export
from .import_checks import check_imported_project, confirm_fragment, read_fragment
from .models import (
    CustomProject,
    DeployProject,
    GoSiteProject,
    ProxyProject,
    RedirectSiteProject,
    StaticSiteProject,
    WsgiSiteProject,
    fragment_path,
    project_from_record,
    project_path,
)
from .notices import NoticeBoard
from .output import dump_json
from .project_store import ProjectStore
from .runtime import ExecutionContext, RunMode, VerboseReporter
from .settings import DeploySettings
from .signals import Interruption

# Exit statuses, as shells report a program that such a signal ended.
INTERRUPTED = 130
SIGNALLED = 128
CLOSED_PIPE = 141

GLOBAL_OPTIONS = ("--json", "--verbose", "--dry-run", "--configtest")
CHANGING_COMMANDS = frozenset(
    {
        "create", "adopt", "import", "restart", "start", "stop", "update", "delete",
        "bootstrap-apache",
    }
)  # fmt: skip


class UsageError(SystemExit):
    """Raised for wrong arguments, after argparse has explained them."""

    def __init__(self, message: str) -> None:
        super().__init__(2)
        self.message = message


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        message = hide_credentials(message)
        misplaced = [option for option in GLOBAL_OPTIONS if option in message.split()]
        if message.startswith("unrecognized arguments: ") and misplaced:
            option = misplaced[0]
            message += f". Put {option} before the command, as in 'deploy {option} show ...'"
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise UsageError(message)


def build_parser() -> argparse.ArgumentParser:
    settings = DeploySettings()
    parser = Parser(prog="deploy")
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="emit JSON output",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="print top-level steps, command timing, and a final timing summary",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="preview without writing or running",
    )
    mode_group.add_argument(
        "--configtest",
        type=Path,
        help="write generated files under a prefix and log commands to cmdlog.sh",
    )
    parser.add_argument("--project-dir", type=Path, default=settings.paths.project_dir)
    parser.add_argument(
        "--apache-sites-dir",
        type=Path,
        default=settings.paths.apache_sites_dir,
    )
    parser.add_argument(
        "--apache-tls-config",
        type=Path,
        default=settings.paths.apache_tls_config,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    show_parser = subparsers.add_parser("show", help="show a project or list projects")
    show_parser.add_argument("name", help="project name or 'projects'")

    export_parser = subparsers.add_parser(
        "export",
        help="export a project to ./<project> and optional ./<project>.conf",
    )
    export_parser.add_argument("name", help="project name")
    export_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace existing files; links and directories are still refused",
    )

    import_parser = subparsers.add_parser(
        "import",
        help="import ./<project> and optional ./<project>.conf, then restart httpd",
    )
    import_parser.add_argument("name", help="project name")
    import_parser.add_argument(
        "--accept-fragment",
        action="store_true",
        help="import ./<project>.conf without asking; it can do anything on this server",
    )

    subparsers.add_parser("version", help="print the deploy package version")

    delete_parser = subparsers.add_parser(
        "delete",
        help="remove project metadata and apache config, then restart httpd",
    )
    delete_parser.add_argument("name", help="project name")
    delete_parser.add_argument(
        "--force",
        action="store_true",
        help="continue cleanup even if restart or purge commands fail",
    )

    restart_parser = subparsers.add_parser(
        "restart",
        help="regenerate apache config and restart httpd",
    )
    restart_parser.add_argument("name", help="project name")
    restart_parser.add_argument(
        "--confine",
        action="store_true",
        help="also give the service of an older go site the limits that new ones have",
    )

    start_parser = subparsers.add_parser(
        "start",
        help="regenerate apache config and start httpd",
    )
    start_parser.add_argument("name", help="project name")

    stop_parser = subparsers.add_parser(
        "stop",
        help="stop httpd",
    )
    stop_parser.add_argument("name", help="project name")

    update_parser = subparsers.add_parser(
        "update",
        help="update a source-backed deployed working tree",
    )
    update_parser.add_argument("name", help="project name")

    logs_parser = subparsers.add_parser(
        "logs",
        help="tail apache access and error logs for a project",
    )
    logs_parser.add_argument("name", help="project name")

    create_parser = subparsers.add_parser(
        "create",
        help="validate and preview a project definition",
    )
    create_subparsers = create_parser.add_subparsers(dest="project_type", required=True)

    adopt_parser = subparsers.add_parser(
        "adopt",
        help="attach deploy metadata to an existing source-backed site",
    )
    adopt_subparsers = adopt_parser.add_subparsers(dest="project_type", required=True)

    proxy_parser = create_subparsers.add_parser("proxy", help="create a proxied site preview")
    add_common_create_args(proxy_parser)
    proxy_parser.add_argument("--upstream-host", default="127.0.0.1")
    proxy_parser.add_argument("--upstream-port", "--port", type=int, required=True)
    proxy_parser.add_argument("--upstream-scheme", choices=("http", "https"), default="http")
    proxy_parser.add_argument("--upstream-ca-file", help="CA bundle on the Apache host")

    custom_parser = create_subparsers.add_parser(
        "custom",
        help="create a custom site from an Apache config fragment",
    )
    add_common_create_args(custom_parser)
    custom_parser.add_argument("--config-file", type=Path, required=True)

    go_parser = create_subparsers.add_parser(
        "go",
        help="create a Go service site behind the Apache proxy",
    )
    add_common_create_args(go_parser)
    go_parser.add_argument("--source-type", choices=("git", "local_git"), required=True)
    go_parser.add_argument("--source", required=True)
    go_parser.add_argument("--username", required=True)
    go_parser.add_argument("--upstream-port", "--port", type=int, required=True)
    go_parser.add_argument("--project-dir-name", default=None)
    go_parser.add_argument("--home", default=None)
    go_parser.add_argument("--binary-name", default=None)
    go_parser.add_argument("--service-name", default=None)
    add_allow_dotfiles_arg(go_parser)

    adopt_go_parser = adopt_subparsers.add_parser(
        "go",
        help="adopt an existing Go service site behind the Apache proxy",
    )
    add_common_create_args(adopt_go_parser)
    adopt_go_parser.add_argument("--source-type", choices=("git", "local_git"), required=True)
    adopt_go_parser.add_argument("--source", required=True)
    adopt_go_parser.add_argument("--username", required=True)
    adopt_go_parser.add_argument("--upstream-port", "--port", type=int, required=True)
    adopt_go_parser.add_argument("--project-dir-name", default=None)
    adopt_go_parser.add_argument("--home", default=None)
    adopt_go_parser.add_argument("--binary-name", default=None)
    adopt_go_parser.add_argument("--service-name", default=None)
    add_allow_dotfiles_arg(adopt_go_parser)

    redirect_parser = create_subparsers.add_parser(
        "redirect",
        help="create a redirect site preview",
    )
    add_common_create_args(redirect_parser)
    redirect_parser.add_argument("--to-hostname", required=True)

    static_parser = create_subparsers.add_parser(
        "static",
        help="create a static site preview",
    )
    add_common_create_args(static_parser)
    static_parser.add_argument("--source-type", choices=("git", "local_git"), required=True)
    static_parser.add_argument("--source", required=True)
    static_parser.add_argument("--username", required=True)
    static_parser.add_argument("--project-dir-name", default=None)
    static_parser.add_argument("--home", default=None)
    add_directory_listing_arg(static_parser)

    adopt_static_parser = adopt_subparsers.add_parser(
        "static",
        help="adopt an existing static site checkout",
    )
    add_common_create_args(adopt_static_parser)
    adopt_static_parser.add_argument("--source-type", choices=("git", "local_git"), required=True)
    adopt_static_parser.add_argument("--source", required=True)
    adopt_static_parser.add_argument("--username", required=True)
    adopt_static_parser.add_argument("--project-dir-name", default=None)
    adopt_static_parser.add_argument("--home", default=None)
    add_directory_listing_arg(adopt_static_parser)

    wsgi_parser = create_subparsers.add_parser(
        "wsgi",
        help="create a WSGI site preview",
    )
    add_common_create_args(wsgi_parser)
    wsgi_parser.add_argument("--source-type", choices=("git", "local_git"), required=True)
    wsgi_parser.add_argument("--source", required=True)
    wsgi_parser.add_argument("--username", required=True)
    wsgi_parser.add_argument("--project-dir-name", default=None)
    wsgi_parser.add_argument("--home", default=None)
    add_allow_dotfiles_arg(wsgi_parser)

    adopt_wsgi_parser = adopt_subparsers.add_parser(
        "wsgi",
        help="adopt an existing WSGI site checkout",
    )
    add_common_create_args(adopt_wsgi_parser)
    adopt_wsgi_parser.add_argument("--source-type", choices=("git", "local_git"), required=True)
    adopt_wsgi_parser.add_argument("--source", required=True)
    adopt_wsgi_parser.add_argument("--username", required=True)
    adopt_wsgi_parser.add_argument("--project-dir-name", default=None)
    adopt_wsgi_parser.add_argument("--home", default=None)
    add_allow_dotfiles_arg(adopt_wsgi_parser)

    bootstrap_parser = subparsers.add_parser(
        "bootstrap-apache",
        help="manage the shared apache baseline",
    )
    bootstrap_parser.add_argument(
        "--all",
        action="store_true",
        dest="bootstrap_all",
        help="replace the managed apache baseline after rotating /etc/httpd to /etc/httpd.bak",
    )
    bootstrap_parser.add_argument(
        "--ip",
        action="store_true",
        dest="look_up_ip",
        help="look up the external address of this server and let it see /server-status; "
        "without --all, change nothing else",
    )
    bootstrap_parser.add_argument(
        "--additional-ip",
        action="append",
        default=[],
        dest="additional_ips",
        metavar="ADDRESS",
        help="IP address or network that may see /server-status, besides this server; may be "
        "repeated. The new list replaces the old one",
    )
    bootstrap_parser.add_argument(
        "--admin-email",
        metavar="ADDRESS",
        help="email address of the person who runs this server; required the first time, "
        "then remembered in /etc/deploy/config.json",
    )

    return parser


def add_common_create_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("name")
    parser.add_argument("--hostname", required=True)


def add_directory_listing_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--directory-listing",
        action="store_true",
        help="let visitors list directories that have no index.html (default: off)",
    )


def add_allow_dotfiles_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--allow-dotfiles",
        action="store_true",
        help="let the application answer addresses with a name that starts with a dot, "
        "such as /.env (default: Apache refuses them, except /.well-known/)",
    )


def run_mode(args: argparse.Namespace) -> RunMode:
    if args.configtest is not None:
        return RunMode.CONFIGTEST
    return RunMode.DRY_RUN if args.dry_run else RunMode.LIVE


def changes_server(args: argparse.Namespace) -> bool:
    return args.command in CHANGING_COMMANDS and run_mode(args) is RunMode.LIVE


def check_root(args: argparse.Namespace) -> None:
    """Stop before a command that would fail halfway.

    Somebody who points all three path options elsewhere works on files of their own, so there
    the system decides what they may do. bootstrap-apache ignores these options.
    """
    if not changes_server(args) or os.geteuid() == 0:
        return
    system = DeploySettings().paths
    uses_system_files = (
        args.command == "bootstrap-apache"
        or os.path.realpath(args.project_dir) == os.path.realpath(system.project_dir)
        or os.path.realpath(args.apache_sites_dir) == os.path.realpath(system.apache_sites_dir)
        or os.path.realpath(args.apache_tls_config) == os.path.realpath(system.apache_tls_config)
    )
    if uses_system_files:
        raise RootRequiredError(
            f"'deploy {args.command}' needs root, because it changes this server. Nothing was "
            "changed. Become root, for example with 'sudo -i', and run the command again. "
            f"For a preview without root, write --dry-run before {args.command}."
        )


def common_options(args: argparse.Namespace) -> CommonOptions:
    settings = DeploySettings()
    reporter = None
    if args.verbose and not args.json_output:
        reporter = VerboseReporter(phase=args.command)
    execution = ExecutionContext(
        mode=run_mode(args),
        configtest_prefix=args.configtest,
        reporter=reporter,
        json_output=args.json_output,
    )
    return CommonOptions(
        json_output=args.json_output,
        verbose=args.verbose,
        execution=execution,
        project_dir=args.project_dir,
        apache_sites_dir=args.apache_sites_dir,
        apache_tls_config=args.apache_tls_config,
        machine_fqdn=settings.paths.machine_fqdn,
        config_file=getattr(args, "config_file", None),
    )


def build_project_from_args(args: argparse.Namespace) -> DeployProject:
    if args.project_type == "custom":
        return CustomProject(
            name=args.name,
            project_type="custom",
            hostname=args.hostname,
            config=True,
        )
    if args.project_type == "go":
        return GoSiteProject(
            name=args.name,
            project_type="go_site",
            hostname=args.hostname,
            source_type=args.source_type,
            source=args.source,
            username=args.username,
            project_dir=args.project_dir_name or "checkout",
            upstream_port=args.upstream_port,
            home=args.home,
            managed_user=args.command != "adopt",
            managed_checkout=args.command != "adopt",
            binary_name=args.binary_name,
            service_name=args.service_name,
            allow_dotfiles=args.allow_dotfiles,
        )
    if args.project_type == "redirect":
        return RedirectSiteProject(
            name=args.name,
            project_type="redirect_site",
            hostname=args.hostname,
            to_hostname=args.to_hostname,
        )
    if args.project_type == "static":
        return StaticSiteProject(
            name=args.name,
            project_type="static_site",
            hostname=args.hostname,
            source_type=args.source_type,
            source=args.source,
            username=args.username,
            project_dir=args.project_dir_name or "checkout",
            home=args.home,
            managed_user=args.command != "adopt",
            managed_checkout=args.command != "adopt",
            directory_listing=args.directory_listing,
        )
    if args.project_type == "wsgi":
        return WsgiSiteProject(
            name=args.name,
            project_type="wsgi_site",
            hostname=args.hostname,
            source_type=args.source_type,
            source=args.source,
            username=args.username,
            project_dir=args.project_dir_name or "checkout",
            home=args.home,
            managed_user=args.command != "adopt",
            managed_checkout=args.command != "adopt",
            allow_dotfiles=args.allow_dotfiles,
        )
    return ProxyProject(
        name=args.name,
        project_type="proxy",
        hostname=args.hostname,
        upstream_host=args.upstream_host,
        upstream_port=args.upstream_port,
        upstream_scheme=args.upstream_scheme,
        upstream_ca_file=args.upstream_ca_file,
    )


def show_project(
    store: ProjectStore,
    name: str,
    *,
    json_output: bool,
    reporter: VerboseReporter | None = None,
) -> int:
    if name == "projects":
        with reporter.step("list projects") if reporter else _noop_context():
            summaries = store.list_summaries()
        if json_output:
            print(
                dump_json(
                    [
                        {"name": summary.name, "type": summary.project_type}
                        for summary in summaries
                    ]
                )
            )
        else:
            name_width = max((len(summary.name) for summary in summaries), default=4)
            print(f"{'NAME':<{name_width}}  TYPE")
            for summary in summaries:
                print(f"{summary.name:<{name_width}}  {summary.project_type}")
        for summary in summaries:
            if summary.error is not None:
                print(
                    f"warning: invalid project record {summary.name}: {summary.error}",
                    file=sys.stderr,
                )
            elif summary.source_has_credentials:
                store.warn_about_credentials(summary.name)
        return 0

    with reporter.step("load project") if reporter else _noop_context():
        project = store.load_with_warning(name)
    with reporter.step("load fragment") if reporter else _noop_context():
        fragment_content = store.load_fragment(name)
    with reporter.step("render apache site") if reporter else _noop_context():
        site_config = render_site_config(project, fragment_content=fragment_content)
    if json_output:
        print(
            dump_json(
                {
                    "project": project,
                    "apache_site": site_config,
                    "fragment": fragment_content,
                }
            )
        )
        return 0

    print(f"project: {project.name}")
    print(f"type: {project.project_type}")
    print(f"hostname: {project.hostname}")
    if isinstance(project, StaticSiteProject):
        print(f"directory listing: {'on' if project.directory_listing else 'off'}")
    if isinstance(project, (WsgiSiteProject, GoSiteProject)):
        print(f"dotfiles: {'allowed' if project.allow_dotfiles else 'refused'}")
    print()
    if fragment_content is not None:
        print("fragment:")
        print(fragment_content.rstrip())
        print()
    if not isinstance(project, CustomProject):
        print(site_config.content.rstrip())
    return 0


def export_project(
    store: ProjectStore,
    name: str,
    *,
    options: CommonOptions,
    overwrite: bool = False,
    reporter: VerboseReporter | None = None,
) -> int:
    with reporter.step("load project") if reporter else _noop_context():
        project = store.load(name)
        store.check_exportable(project)
    with reporter.step("load fragment") if reporter else _noop_context():
        fragment_content = store.load_fragment(name)
    record_name = project_path(Path(), name).name
    fragment_name = fragment_path(Path(), name).name
    files = {record_name: dump_json(project.to_record()) + "\n"}
    # Import refuses a fragment beside a type that does not use one.
    if fragment_content is not None and isinstance(project, CustomProject):
        files[fragment_name] = fragment_content
    with reporter.step("write export files") if reporter else _noop_context():
        written = write_export(files, context=options.execution, overwrite=overwrite)
    fragment_file = written.get(fragment_name)
    if fragment_content is not None and fragment_file is None:
        print(
            f"warning: {store.fragment_path(name)} was not exported, "
            f"because a {project.project_type} project does not use a fragment",
            file=sys.stderr,
        )
    if options.json_output:
        print(
            dump_json(
                {
                    "mode": options.execution.mode.value,
                    "project": project,
                    "export_file": written[record_name],
                    "fragment_file": fragment_file,
                }
            )
        )
        return 0
    print(f"mode: {options.execution.mode.value}")
    print(f"project_file: {written[record_name]}")
    if fragment_file is not None:
        print(f"fragment_file: {fragment_file}")
    return 0


def import_project(
    store: ProjectStore,
    name: str,
    *,
    options: CommonOptions,
    accept_fragment: bool = False,
    reporter: VerboseReporter | None = None,
) -> int:
    import_path = project_path(Path(), name)
    import_fragment_path = fragment_path(Path(), name)
    with reporter.step("load import file") if reporter else _noop_context():
        try:
            record = json.loads(import_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ProjectNotFoundError(
                f"import file {import_path} does not exist in the current directory, "
                f"{Path.cwd()}. Change to the directory that has the file."
            ) from exc
        except (ValueError, RecursionError) as exc:
            raise ImportPreflightError(
                f"import file {import_path} is not valid JSON: {exc}. Correct it, or export the "
                "project again."
            ) from exc
    with reporter.step("validate import file") if reporter else _noop_context():
        if not isinstance(record, dict):
            raise ImportPreflightError("import file must contain a JSON object")
        project_name = record.get("project")
        if project_name != name:
            raise ImportPreflightError(
                "import file project field does not match command name: "
                f"{project_name!r} != {name!r}"
            )
        imported_project = project_from_record(record, name=name)
        fragment_content = read_fragment(import_fragment_path, imported_project)
        # So that nobody answers a question for nothing.
        _plan_import(imported_project, fragment_content, store, options)
    if fragment_content is not None:
        with reporter.step("confirm fragment") if reporter else _noop_context():
            if not confirm_fragment(
                import_fragment_path,
                fragment_content,
                accepted=accept_fragment,
                json_output=options.json_output,
            ):
                return 1
    # Everything above only reads. The question can stay open for long, so others need not wait
    # for the answer. But then they may have changed something.
    with command_lock(options, f"import {name}", name):
        plan = _plan_import(imported_project, fragment_content, store, options)
        return _import_planned_project(
            plan, fragment_content, import_fragment_path, options, reporter=reporter
        )


@dataclass(frozen=True)
class ImportPlan:
    project: DeployProject
    existing: DeployProject | None
    warnings: list[str]


def _plan_import(
    project: DeployProject, fragment: str | None, store: ProjectStore, options: CommonOptions
) -> ImportPlan:
    """Compare an imported project with this server, and refuse it if it does not fit."""
    existing: DeployProject | None
    try:
        existing = store.load(project.name)
    except ProjectNotFoundError:
        existing = None
    except ProjectValidationError as exc:
        raise ImportPreflightError(
            f"the stored record {project_path(store.project_dir, project.name)} is invalid, not "
            f"the file you are importing: {exc}. Correct the stored record, or remove it with "
            f"'deploy delete {project.name}', which leaves its account and files in place. "
            "Then import again."
        ) from exc
    if existing is not None and existing.project_type != project.project_type:
        raise ImportPreflightError(
            "project type changes are not allowed: "
            f"{existing.project_type} -> {project.project_type}"
        )
    project, warnings = check_imported_project(project, existing, options)
    clash_warnings = check_changed_site(project, existing, options, fragment=fragment)
    return ImportPlan(project, existing, [*warnings, *clash_warnings])


def _import_planned_project(
    plan: ImportPlan,
    fragment_content: str | None,
    import_fragment_path: Path,
    options: CommonOptions,
    *,
    reporter: VerboseReporter | None = None,
) -> int:
    name = plan.project.name
    import_store = ProjectStore(options.project_dir, context=options.execution)
    with ApacheChange(
        options,
        f"import {name}",
        name,
        fragment=import_fragment_path if fragment_content is not None else None,
    ) as change:
        with reporter.step("store imported fragment") if reporter else _noop_context():
            fragment_file: Path | None = None
            if fragment_content is not None:
                fragment_file = import_store.save_fragment(name, fragment_content)
            elif plan.existing is not None:
                import_store.delete_fragment(name)
        with reporter.step("write apache state") if reporter else _noop_context():
            written, warnings = write_apache_state(
                plan.project,
                options=options,
                store=import_store,
                previous=plan.existing,
            )
            warnings = [*plan.warnings, *warnings]
        with reporter.step("check apache config") if reporter else _noop_context():
            change.check()
        with reporter.step("restart httpd") if reporter else _noop_context():
            warnings.extend(change.restart())
    site_config = render_site_config(plan.project, fragment_content=fragment_content)
    if options.json_output:
        print(
            dump_json(
                {
                    "phase": "import",
                    "mode": options.execution.mode.value,
                    "project": plan.project,
                    "written": written,
                    "fragment_file": fragment_file,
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
    for warning in warnings:
        print(f"warning: {warning}")
    if options.execution.command_log_path() is not None:
        print(f"command_log: {options.execution.command_log_path()}")
    return 0


def deploy_version() -> str:
    try:
        return importlib.metadata.version("deploy")
    except importlib.metadata.PackageNotFoundError:
        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        with pyproject.open("rb") as handle:
            data = tomllib.load(handle)
        return str(data["project"]["version"])


class _noop_context:
    def __enter__(self):
        return None

    def __exit__(self, exc_type, exc, tb):
        return False


def run_command(args: argparse.Namespace) -> int:
    options = common_options(args)
    if args.command not in CHANGING_COMMANDS or args.command == "import":
        # `import` takes the lock itself, after it has asked its question.
        return _run_command(args, options)
    kind, name = getattr(args, "project_type", None), getattr(args, "name", None)
    with command_lock(
        options,
        " ".join(filter(None, (args.command, kind, name))),
        name,
        # It changes only the checkout and the service of one site.
        server=args.command != "update",
        # Somebody may have to take the server offline at once.
        wait=args.command != "stop",
    ):
        return _run_command(args, options)


def _run_command(args: argparse.Namespace, options: CommonOptions) -> int:
    store = ProjectStore(options.project_dir)

    if args.command == "show":
        result = show_project(
            store,
            args.name,
            json_output=options.json_output,
            reporter=options.execution.reporter,
        )
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "export":
        result = export_project(
            store,
            args.name,
            options=options,
            overwrite=args.overwrite,
            reporter=options.execution.reporter,
        )
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "import":
        result = import_project(
            store,
            args.name,
            options=options,
            accept_fragment=args.accept_fragment,
            reporter=options.execution.reporter,
        )
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "version":
        version = deploy_version()
        if options.json_output:
            print(dump_json({"version": version}))
        else:
            print(version)
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return 0

    if args.command == "create":
        result = create_project(build_project_from_args(args), options)
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "adopt":
        result = adopt_project(build_project_from_args(args), options)
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "delete":
        result = delete_project(args.name, options, force=args.force)
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "restart":
        result = restart_project(args.name, options, confine=args.confine)
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "start":
        from .command_handlers import start_project

        result = start_project(args.name, options)
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "stop":
        from .command_handlers import stop_project

        result = stop_project(args.name, options)
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "update":
        result = update_project(args.name, options)
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "logs":
        from .command_handlers import logs_project

        result = logs_project(args.name, options)
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    if args.command == "bootstrap-apache":
        result = bootstrap_apache(
            args.bootstrap_all,
            args.look_up_ip and not args.bootstrap_all,
            options,
            look_up_ip=args.look_up_ip,
            additional_ips=args.additional_ips,
            admin_email=args.admin_email,
        )
        if options.execution.reporter is not None:
            options.execution.reporter.print_summary()
        return result

    raise AssertionError(f"unsupported command: {args.command}")


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command. Errors reach the caller as exceptions; `run` explains them."""
    return run_command(build_parser().parse_args(argv))


def run(argv: Sequence[str] | None = None) -> int:
    """Run one command for the operator, and explain every error. This is the entry point."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    # Until the arguments are understood, look for the words themselves.
    json_output, verbose = "--json" in arguments, "--verbose" in arguments
    mode: str | None = None
    changing = False
    status: int | None = None
    report: ErrorReport | None = None
    if isinstance(sys.stdout, io.TextIOWrapper):
        # A character that the terminal cannot show must not stop a command halfway.
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        args = build_parser().parse_args(arguments)
        json_output, verbose = args.json_output, args.verbose
        mode = run_mode(args).value
        check_root(args)
        changing = changes_server(args)
        if args.command == "logs":
            # It runs until somebody stops it, so the end would be too late.
            repeat_notices(None)
        status = run_command(args)
        sys.stdout.flush()
        return status
    except UsageError as exc:
        # argparse has explained it on stderr.
        if json_output:
            report = ErrorReport("usage", exc.message)
            print_error_document(report, mode=None)
        raise
    except KeyboardInterrupt as exc:
        report = describe_error(exc, changing=changing)
        print_error(report, json_output=json_output, mode=mode)
        return SIGNALLED + exc.number if isinstance(exc, Interruption) else INTERRUPTED
    except BrokenPipeError as exc:
        # The reader of the output has gone, as after `| head -1`.
        if not changing:
            return CLOSED_PIPE
        if status is not None:
            return status
        report = describe_error(exc, changing=changing)
        print_error(report, exc if verbose else None, json_output=json_output, mode=mode)
        return 1
    except Exception as exc:
        report = describe_error(exc, changing=changing)
        print_error(report, exc if verbose else None, json_output=json_output, mode=mode)
        return 1
    finally:
        repeat_notices(report)
        _drop_unwritable_output()


def repeat_notices(report: ErrorReport | None) -> None:
    """Show the notices of earlier commands. `report` may have shown the one of this command."""
    shown = report.notes if report is not None else ()
    for notice in NoticeBoard().open_notices():
        if notice not in shown:
            with suppress(OSError):
                print(notice, file=sys.stderr, flush=True)


def _drop_unwritable_output() -> None:
    """Keep Python from failing again at its exit, when it writes what is left."""
    try:
        sys.stdout.flush()
    except OSError:
        with open(os.devnull, "w") as nowhere:
            os.dup2(nowhere.fileno(), sys.stdout.fileno())


if __name__ == "__main__":
    raise SystemExit(run())
