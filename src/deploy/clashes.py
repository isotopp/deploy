"""What sites must not share: names, host names, Apache files, local ports and accounts.

New sites are checked before anything is created. Versions up to 1.0.5 checked nothing, so
existing sites can already clash. They keep working with a warning, and removing one of them
must not take the other offline.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from ipaddress import ip_address
from pathlib import Path

from .apache import render_site_config
from .command_common import CommonOptions, source_backed_home
from .errors import DeployError, ProjectNotFoundError, ProjectValidationError, SiteClashError
from .fs import FileSystem
from .models import DeployProject, SourceBackedProject
from .project_store import ProjectStore


@dataclass(frozen=True)
class Site:
    """What one project claims. An invalid record may still be served, so it counts too."""

    name: str
    project: DeployProject | None  # None if the record is invalid.
    hostname: str | None = None
    names: frozenset[str] = frozenset()  # In lower case, with those in a custom fragment.
    port: int | None = None  # Only a port on this server.
    is_go: bool = False
    username: str | None = None
    home: str | None = None
    copy_of: str | None = None  # The project field, if the file has another name.


@dataclass(frozen=True)
class Owner:
    """A project or a file that has something already."""

    identity: str
    description: str
    advice: str  # How to make it give that up.


@dataclass(frozen=True)
class Claim:
    """Something that a project wants and somebody else has."""

    owner: str  # The identity of the owner.
    what: str


@dataclass(frozen=True)
class Clash:
    claim: Claim
    problem: str
    advice: str
    # Otherwise the sites can work side by side, and a new one gets a warning.
    refused: bool = True
    # What goes wrong if both sites exist already. Empty if both work.
    damage: str = ""
    # The project would replace the Apache file of the other one.
    overwrites: bool = False


def names_in_config(text: str) -> frozenset[str]:
    """Return the host names in Apache configuration, in lower case, with wildcards.

    Like Apache, join continued lines first and treat only whole lines as comments.
    Anything else that this does not understand is skipped.
    """
    names: set[str] = set()
    for line in re.sub(r"\\\r?\n", "", text).splitlines():
        words = [
            quoted or single or plain
            for quoted, single, plain in re.findall(r'"([^"]*)"|\'([^\']*)\'|(\S+)', line)
        ]
        if len(words) < 2:
            continue
        directive = words[0].lower()
        if directive == "servername":
            found = words[1:2]
        elif directive == "serveralias":
            found = words[1:]
        elif directive == "use":
            found = words[2:3]
        else:
            continue
        for word in found:
            # ServerName may have a scheme and a port.
            match = re.fullmatch(r"(?:https?://)?([a-z0-9_.*?-]+?)\.?(?::[0-9]+)?", word.lower())
            if match is not None:
                names.add(match[1])
    return frozenset(names)


def refuse_existing_project(name: str, options: CommonOptions, action: str) -> None:
    """A record below a --configtest prefix does not count: it is an earlier preview."""
    record = options.project_dir / name
    if not os.path.lexists(record):
        return
    start = f"cannot {action} {name}"
    try:
        if not record.is_file():
            raise SiteClashError(
                f"{start}: {record} exists, but is not a project record. Find out what it is, "
                "then move it away. Nothing was changed."
            )
        project = ProjectStore(options.project_dir).load(name)
    except ProjectValidationError as exc:
        raise SiteClashError(
            f"{start}: the record {record} exists already, but is invalid: {exc}. Correct it, or "
            f"remove it with 'deploy delete {name}', which leaves its account and files in "
            "place. Nothing was changed."
        ) from exc
    raise SiteClashError(
        f"{start}: project {name} exists already, for {project.hostname}. Choose another name. "
        f"If an earlier create or adopt of this site failed at the end, finish it with "
        f"'deploy restart {name}'. To replace the site, run 'deploy delete {name}' first. "
        "Nothing was changed."
    )


def check_new_site(
    project: DeployProject, options: CommonOptions, action: str, *, fragment: str | None = None
) -> list[str]:
    """Refuse a site that takes something from another one. Return warnings."""
    refuse_existing_project(project.name, options, action)
    clashes = _find_clashes(project, options, fragment, own_file=None)
    if action == "create":
        clashes += _account_clashes(project, options)
    return _refuse(project, clashes, action)


def check_changed_site(
    project: DeployProject,
    existing: DeployProject | None,
    options: CommonOptions,
    *,
    fragment: str | None,
) -> list[str]:
    """Refuse an import that takes something from another site. Return warnings."""
    own_file = existing.hostname if existing is not None else None
    clashes = _find_clashes(project, options, fragment, own_file=own_file)
    if existing is None:
        return _refuse(project, clashes, "import")
    old_fragment = _load_fragment(_store(options), project.name)
    known = {
        (clash.claim, clash.overwrites)
        for clash in _find_clashes(existing, options, old_fragment, own_file=own_file)
    }
    new = [clash for clash in clashes if (clash.claim, clash.overwrites) not in known]
    return [
        *_refuse(project, new, "import"),
        *(_existing_warning(clash) for clash in clashes if clash not in new and clash.damage),
    ]


def existing_clash_warnings(project: DeployProject, options: CommonOptions) -> list[str]:
    """Describe clashes between sites that are there already."""
    fragment = _load_fragment(_store(options), project.name)
    clashes = _find_clashes(project, options, fragment, own_file=project.hostname)
    return [_existing_warning(clash) for clash in clashes if clash.damage]


def project_sharing_account(project: DeployProject, options: CommonOptions) -> str | None:
    """Return another project that uses the account or home of this one, or lives inside it."""
    mine = _site(project.name, project.to_record(), project, None, options)
    return next(
        (
            other.name
            for other in _other_sites(project.name, options)
            if _same(mine.username, other.username) or _is_inside(other.home, mine.home)
        ),
        None,
    )


def site_content(project: DeployProject, options: CommonOptions) -> str:
    """Return what `deploy` writes for a stored project, also if its fragment is unreadable."""
    fragment = _load_fragment(_store(options), project.name)
    return render_site_config(project, fragment_content=fragment).content


def release_site_file(
    name: str,
    hostname: str,
    options: CommonOptions,
    *,
    content: str | None = None,
    keep: Path | None = None,
) -> tuple[Path | None, list[str]]:
    """Remove the Apache file of a project that no longer uses `hostname`.

    If another project uses this name too, make sure that it is served instead. `content` is
    what `deploy` writes for the leaving project. `keep` is a file that must stay, which can be
    the same one if the file system ignores case. Return the removed file and warnings.
    """
    file_system = FileSystem(options.execution)
    path = options.execution.stage_path(options.apache_sites_dir / f"{hostname}.conf")
    others = [
        site
        for site in _other_sites(name, options)
        if site.hostname is not None and site.hostname.lower() == hostname.lower()
    ]
    # The one with the same file name first, then one that deploy can write a file for.
    others.sort(key=lambda site: (site.project is None, site.hostname != hostname))
    if others:
        other = others[0]
        if other.project is None:
            own = options.execution.stage_path(options.apache_sites_dir / f"{other.hostname}.conf")
            separate = os.path.lexists(own) and not _same_file(own, path)
            if not separate and (content is None or _read(path) != content):
                return None, [
                    f"{path} was left in place, because the invalid record "
                    f"{options.project_dir / other.name} uses the host name {other.hostname} "
                    "too. Correct that record, or remove the file if you do not need it"
                ]
            warnings = []
        else:
            keep = file_system.replace_text(
                options.apache_sites_dir / f"{other.hostname}.conf",
                site_content(other.project, options),
            )
            warnings = [
                f"project {other.name} uses the host name {other.hostname} too, so {keep} now "
                "serves that project"
            ]
    else:
        warnings = []
    if keep is not None and (keep == path or _same_file(keep, path)):
        return None, warnings
    return file_system.remove(options.apache_sites_dir / f"{hostname}.conf"), warnings


def _store(options: CommonOptions) -> ProjectStore:
    return ProjectStore(options.project_dir, context=options.execution)


def _other_sites(name: str, options: CommonOptions) -> list[Site]:
    store = _store(options)
    sites: list[Site] = []
    for other in store.list_names():
        if other == name:
            continue
        project: DeployProject | None = None
        record: dict[str, object] = {}
        try:
            record = store.load_record(other)
            project = store.load(other)
        except ProjectNotFoundError:
            continue
        except ProjectValidationError:
            pass
        site = _site(other, record, project, _load_fragment(store, other), options)
        # A backup copy such as wiki.bak does not compete with wiki.
        if site.copy_of != name:
            sites.append(site)
    return sites


def _site(
    name: str,
    record: dict[str, object],
    project: DeployProject | None,
    fragment: str | None,
    options: CommonOptions,
) -> Site:
    def text(value: object) -> str | None:
        return value if isinstance(value, str) and value else None

    hostname = text(record.get("hostname"))
    kind = (text(record.get("type")) or "").replace("-", "_")
    names = {hostname.lower()} if hostname is not None else set[str]()
    if fragment is not None and kind in {"", "custom"}:
        names |= names_in_config(fragment)
    port = record.get("upstream_port", record.get("port"))
    if not isinstance(port, int) or not (
        kind == "go_site"
        or (kind == "proxy" and _is_this_server(text(record.get("upstream_host")), options))
    ):
        port = None
    home: str | Path | None = text(record.get("home"))
    if project is not None:
        home = source_backed_home(project) if isinstance(project, SourceBackedProject) else None
    copy_of = text(record.get("project"))
    return Site(
        name=name,
        project=project,
        hostname=hostname,
        names=frozenset(names),
        port=port,
        is_go=kind == "go_site",
        username=text(record.get("username")),
        home=os.path.normpath(home) if home is not None else None,
        copy_of=copy_of if copy_of != name else None,
    )


def _is_this_server(host: str | None, options: CommonOptions) -> bool:
    """Recognize the usual names of this server, without asking the network."""
    host = (host or "127.0.0.1").strip("[]").rstrip(".").lower()
    if host in {"localhost", "localhost.localdomain", options.machine_fqdn.lower()}:
        return True
    try:
        address = ip_address(host)
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_loopback or address.is_unspecified


def _load_fragment(store: ProjectStore, name: str) -> str | None:
    try:
        return store.load_fragment(name)
    except (OSError, DeployError):
        return None


def _read(path: Path) -> str | None:
    try:
        # Apache reads ordinary files. Anything else, such as a pipe, could block.
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
    except OSError:
        return None


def _same(one: str | None, other: str | None) -> bool:
    return one is not None and one == other


def _is_inside(path: str | None, directory: str | None) -> bool:
    """Also true if both are the same."""
    return path is not None and directory is not None and Path(path).is_relative_to(directory)


def _same_file(one: Path, other: Path) -> bool:
    try:
        return one.samefile(other)
    except OSError:
        return False


def _find_clashes(
    project: DeployProject, options: CommonOptions, fragment: str | None, *, own_file: str | None
) -> list[Clash]:
    """Compare a project with all others and with the files in the Apache sites directory.

    `own_file` is the host name whose file belongs to the project already.
    """
    mine = _site(project.name, project.to_record(), project, fragment, options)
    others = _other_sites(project.name, options)
    clashes: list[Clash] = []
    for other in others:
        clashes += _hostname_clashes(mine, other.names, other.hostname, _owner(other, options))
        clashes += _port_clashes(mine, other, options)

    seen = {clash.claim for clash in clashes}
    unreadable = [other.name for other in others if other.hostname is None]
    # Below a --configtest prefix, all files belong to records there, which were compared above.
    for path in sorted(options.apache_sites_dir.glob("*.conf")):
        stem = path.name.removesuffix(".conf")
        if stem == own_file or path.name.startswith("."):  # Apache skips hidden files.
            continue
        names = names_in_config(_read(path) or "") | {stem.lower()}
        other = next((other for other in others if other.hostname == stem), None)
        if other is not None:
            owner = _owner(other, options)
            owner = replace(owner, description=f"{owner.identity}, in {path}")
        else:
            owner = _file_owner(path, unreadable, options)
        clashes += [
            clash
            for clash in _hostname_clashes(mine, names, stem, owner)
            if clash.claim not in seen
        ]
    return clashes


def _owner(other: Site, options: CommonOptions) -> Owner:
    name = f"project {other.name}"
    if other.project is not None:
        return Owner(
            name, name, f"or remove that project first with 'deploy delete {other.name}'"
        )
    record = options.project_dir / other.name
    return Owner(
        name, f"{name}, whose record is invalid", f"or correct or remove {record} first"
    )


def _file_owner(path: Path, unreadable: list[str], options: CommonOptions) -> Owner:
    description = f"{path}, which belongs to no project"
    if unreadable:
        description = (
            f"{path}, which belongs to no project that deploy can read. These records in "
            f"{options.project_dir} have no readable host name: {', '.join(unreadable)}"
        )
    return Owner(
        str(path),
        description,
        "or look at that file. Somebody wrote it by hand, or an earlier site left it behind. If "
        "you do not need it, or want this project to replace it, move it to another directory, "
        "such as /root. If it has other sites too, remove only the part for this host name",
    )


def _hostname_clashes(
    mine: Site, names: frozenset[str], file_stem: str | None, owner: Owner
) -> list[Clash]:
    clashes: list[Clash] = []
    for name in sorted(mine.names & names):
        # On most file systems, files whose names differ only in case are two files.
        overwrites = file_stem == mine.hostname and name == (file_stem or "").lower()
        clashes.append(
            Clash(
                Claim(owner.identity, name),
                f"the host name {name} is already used by {owner.description}",
                f"Choose another host name, {owner.advice}.",
                damage="Visitors of this name reach only one of the two sites",
                overwrites=overwrites,
            )
        )
    if clashes:
        return clashes
    for pattern, name in [
        *((pattern, name) for pattern in sorted(names) for name in sorted(mine.names)),
        *((pattern, name) for pattern in sorted(mine.names) for name in sorted(names)),
    ]:
        if _matches_wildcard(pattern, name):
            return [
                Clash(
                    Claim(owner.identity, f"{pattern} {name}"),
                    f"{pattern} and {name} overlap, and one of them is used by "
                    f"{owner.description}. Apache serves the one whose file name comes first in "
                    "the alphabet",
                    "",
                    refused=False,
                )
            ]
    return []


def _matches_wildcard(pattern: str, name: str) -> bool:
    if not set("*?") & set(pattern) or set("*?") & set(name):
        return False
    expression = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    return re.fullmatch(expression, name) is not None


def _port_clashes(mine: Site, other: Site, options: CommonOptions) -> list[Clash]:
    if mine.port is None or mine.port != other.port:
        return []
    owner = _owner(other, options)
    claim = Claim(owner.identity, f"port {mine.port}")
    problem = f"port {mine.port} on this server is already used by {owner.description}"
    if not mine.is_go and not other.is_go:
        return [
            Clash(
                claim,
                f"{problem}. Both host names show the same application",
                "",
                refused=False,
            )
        ]
    if mine.is_go:
        # A service needs its port for itself.
        advice = f"Choose another port, {owner.advice}."
    else:
        advice = (
            f"Choose the port of your own application, {owner.advice}. To give the Go site a "
            f"second host name, use 'deploy create redirect' with --to-hostname {other.hostname}."
        )
    damage = "Only one of the two services can run" if mine.is_go and other.is_go else ""
    return [Clash(claim, problem, advice, damage=damage)]


def _account_clashes(project: DeployProject, options: CommonOptions) -> list[Clash]:
    other = project_sharing_account(project, options)
    if other is None:
        return []
    return [
        Clash(
            Claim(f"project {other}", "account"),
            f"project {other} already uses this account or home directory",
            "Choose another --username and --home. To add a second site to an existing account, "
            "use 'deploy adopt'.",
        )
    ]


def _refuse(project: DeployProject, clashes: list[Clash], action: str) -> list[str]:
    for clash in clashes:
        if clash.refused:
            raise SiteClashError(
                f"cannot {action} {project.name}: {clash.problem}. {clash.advice} "
                "Nothing was changed."
            )
    return [clash.problem for clash in clashes]


def _existing_warning(clash: Clash) -> str:
    return f"{clash.problem}. {clash.damage}. {clash.advice.rstrip('.')}"
