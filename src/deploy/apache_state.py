from __future__ import annotations

from pathlib import Path

from .apache import collect_tls_hostnames, render_site_config, render_ssldomain_config
from .clashes import release_site_file
from .command_common import CommonOptions
from .fs import FileSystem
from .models import DeployProject
from .project_store import ProjectStore


def write_apache_state(
    project: DeployProject,
    *,
    options: CommonOptions,
    store: ProjectStore,
    previous: DeployProject | None = None,
) -> tuple[dict[str, Path], list[str]]:
    """Write the record, Apache site and TLS state of a project.

    `previous` is the stored project that this one replaces. If it has another host name, its
    Apache file goes.
    """
    file_system = FileSystem(options.execution)
    site_config = render_site_config(project, fragment_content=store.load_fragment(project.name))
    project_file = store.save(project)
    apache_site_file = file_system.replace_text(
        options.apache_sites_dir / site_config.filename,
        site_config.content,
    )
    removed_hostname: str | None = None
    release_warnings: list[str] = []
    if previous is not None and previous.hostname != project.hostname:
        removed, release_warnings = release_site_file(
            project.name, previous.hostname, options, keep=apache_site_file
        )
        if removed is not None:
            removed_hostname = previous.hostname
            release_warnings.append(
                f"{removed} was removed, because {project.name} now uses {project.hostname}"
            )
    apache_tls_file, warnings = write_tls_state_excluding(
        options, store, excluded_names=set(), removed_hostname=removed_hostname
    )
    return (
        {
            "project_file": project_file,
            "apache_site_file": apache_site_file,
            "apache_tls_file": apache_tls_file,
        },
        [*release_warnings, *warnings],
    )


def write_tls_state(options: CommonOptions, store: ProjectStore) -> tuple[Path, list[str]]:
    return write_tls_state_excluding(options, store, excluded_names=set())


def write_tls_state_excluding(
    options: CommonOptions,
    store: ProjectStore,
    *,
    excluded_names: set[str],
    removed_hostname: str | None = None,
) -> tuple[Path, list[str]]:
    """Write the TLS state. `removed_hostname` is one whose Apache file this command removes.

    With --configtest, that file is still in the real directory.
    """
    file_system = FileSystem(options.execution)
    all_projects, project_warnings = store.load_supported_projects(excluded_names=excluded_names)
    apache_sites_dirs = [options.apache_sites_dir]
    staged_sites_dir = file_system.context.stage_path(options.apache_sites_dir)
    if staged_sites_dir != options.apache_sites_dir:
        apache_sites_dirs.append(staged_sites_dir)
    hostnames, manual_hostnames = collect_tls_hostnames(
        all_projects,
        apache_sites_dirs=apache_sites_dirs,
        fqdn=options.machine_fqdn,
    )
    if removed_hostname is not None:
        hostnames = [name for name in hostnames if name != removed_hostname]
        manual_hostnames = [name for name in manual_hostnames if name != removed_hostname]
    return (
        file_system.replace_text(
            options.apache_tls_config,
            render_ssldomain_config(hostnames, fqdn=options.machine_fqdn),
        ),
        project_warnings + manual_domain_warnings(manual_hostnames),
    )


def manual_domain_warnings(hostnames: list[str]) -> list[str]:
    return [f"manual site domain included in ssldomain.conf: {hostname}" for hostname in hostnames]
