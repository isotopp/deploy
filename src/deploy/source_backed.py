from __future__ import annotations

import os
import pwd
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from .accounts import refuse_system_account
from .backups import (
    manual_removal_advice,
    new_archive_path,
    paths_of_account,
    prepare_backup_directory,
    removal_hazard,
    users_sharing,
    wait_for_processes,
    write_archive,
)
from .command_common import CommonOptions, source_backed_home
from .credentials import hide_credentials
from .errors import (
    AdoptPreflightError,
    BackupError,
    CommandExecutionError,
    CreatePreflightError,
    OutputLimitError,
    SiteFileError,
    UpdatePreflightError,
)
from .gitops import (
    clone_command,
    local_git_source,
    normalize_runtime_command,
    resolved_uv_executable,
    set_origin_command,
    updater_from_toml,
)
from .models import DeployProject, GoSiteProject, StaticSiteProject, WsgiSiteProject
from .ownership import return_root_owned_files
from .runner import CommandRunner, OutputLimit
from .runtime import RunMode, shell_join
from .site_paths import follow_links_of_root
from .source_bundle import (
    SourceBackedProject,
    bundle_path_for,
    require_source_branch,
    source_bundle,
)
from .systemd import go_site_service_unit_name

MANAGED_USER_GECOS_PREFIX = "Website owner "
# Fail instead of waiting for a user name or password.
GIT_ENVIRONMENT = {"GIT_TERMINAL_PROMPT": "0"}
# Git looks at the current directory first and fails if that is in a broken repository.
GLOBAL_GIT_CONFIG = ("git", "-C", "/", "config", "--global")
PYPROJECT_LIMIT = OutputLimit(size=256 * 1024, seconds=10)
# Prints a file's content; the exit code tells a missing file from an unusable one.
READ_FILE = 'test -e "$1" || test -L "$1" || exit 3; test -f "$1" && exec cat -- "$1"'
READ_FILE_MISSING = 3
# Name only this many unreadable files, because the site decides how many there are.
MAX_PATHS_SHOWN = 10


def ensure_fresh_source_backed_target(project: DeployProject, options: CommonOptions) -> None:
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return

    if options.execution.mode is not RunMode.LIVE:
        return

    assert project.home is not None
    home_path = Path(project.home)
    checkout_path = home_path / project.project_dir

    # No project uses the account: that was checked before.
    try:
        user_record = pwd.getpwnam(project.username)
    except KeyError:
        pass
    else:
        advice = _existing_user_advice(project, user_record)
        raise CreatePreflightError(
            f"user already exists: {project.username}. {advice} Nothing was changed."
        )

    if home_path.exists():
        raise CreatePreflightError(
            f"home already exists: {home_path}. Look at what is in it. Then move it away, or "
            "choose another directory with --home. Nothing was changed."
        )
    if checkout_path.exists():
        raise CreatePreflightError(f"checkout already exists: {checkout_path}")


def _existing_user_advice(project: SourceBackedProject, user: pwd.struct_passwd) -> str:
    if user.pw_gecos != managed_user_gecos(project.hostname):
        return "Choose another --username, or use 'deploy adopt' for a site that exists already."
    stop = ""
    if isinstance(project, GoSiteProject):
        # userdel refuses while a process of the account runs.
        stop = f"systemctl disable --now {go_site_service_unit_name(project)}; "
    return (
        "An earlier create of this site probably failed and left it behind. If so, run "
        f"'{stop}userdel -r {project.username}', which removes it with its home directory, "
        "and try again."
    )


def ensure_adoptable_source_backed_target(project: DeployProject, options: CommonOptions) -> None:
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return
    live = options.execution.mode is RunMode.LIVE
    refuse_system_account(project.username, live=live)
    if not live:
        return

    assert project.home is not None
    home_path = Path(project.home)
    checkout_path = home_path / project.project_dir

    try:
        user_record = pwd.getpwnam(project.username)
    except KeyError as exc:
        raise AdoptPreflightError(
            f"user does not exist: {project.username}. Create or verify the account manually, "
            f"then try again after checking {home_path} and {checkout_path}."
        ) from exc

    if user_record.pw_dir != str(home_path):
        raise AdoptPreflightError(
            f"user {project.username} has home {user_record.pw_dir}, not {home_path}. "
            "Adjust the project metadata or fix the account manually first."
        )
    if not home_path.exists():
        raise AdoptPreflightError(
            f"home does not exist: {home_path}. Create or restore it manually first."
        )
    if not checkout_path.exists():
        raise AdoptPreflightError(
            f"checkout does not exist: {checkout_path}. Clone or move the existing tree there "
            "manually first."
        )


@dataclass
class MadeByCreate:
    """What this process has made itself. Only this may be removed if `create` fails."""

    account: bool = False
    unit: bool = False


def provision_source_backed_project(
    project: DeployProject, options: CommonOptions, made: MadeByCreate
) -> None:
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return

    assert project.home is not None
    home_path = Path(project.home)
    checkout_path = home_path / project.project_dir
    runner = CommandRunner(options.execution)

    # Before anything is created: a source that cannot be deployed leaves nothing behind.
    bundle = bundle_path_for(project)
    branch = require_source_branch(project, options) if bundle is not None else None
    runner.run(["useradd", "-m", "-c", managed_user_gecos(project.hostname), project.username])
    made.account = True
    runner.run(["mkdir", "-p", str(home_path)])
    # The home is new, so the site user has had no chance to change anything in it.
    runner.run(["chown", f"{project.username}:{project.username}", str(home_path)])
    with source_bundle(project, bundle, options):
        runner.run(
            list(clone_command(project, checkout_path, bundle=bundle, branch=branch)),
            cwd=home_path,
            username=project.username,
            env=GIT_ENVIRONMENT,
        )
    if bundle is not None:
        runner.run(
            list(set_origin_command(local_git_source(project))),
            cwd=checkout_path,
            username=project.username,
            env=GIT_ENVIRONMENT,
        )
    updater = read_updater(project, options)
    if isinstance(project, WsgiSiteProject):
        runner.run([resolved_uv_executable(), "sync"], cwd=checkout_path, username=project.username)
        runner.run(["ln", "-sfn", ".venv", "venv"], cwd=checkout_path, username=project.username)
    if updater is not None:
        runner.run(list(updater), cwd=checkout_path, username=project.username)
    # Last, so that it covers what the updater made.
    normalize_static_site_permissions(project, options)


def read_updater(project: SourceBackedProject, options: CommonOptions) -> tuple[str, ...] | None:
    """Read the updater from the checkout as the site user, who may have put anything there.

    Without live execution nothing is read, and the result describes the updater.
    """
    assert project.home is not None
    path = Path(project.home) / project.project_dir / "pyproject.toml"
    problem = f"project {project.name}: cannot use {path}"
    try:
        result = CommandRunner(options.execution).run(
            ["sh", "-c", READ_FILE, "sh", str(path)],
            username=project.username,
            check=False,
            limit=PYPROJECT_LIMIT,
        )
    except OutputLimitError as exc:
        raise SiteFileError(f"{problem}: cannot read it: {exc}") from None
    if result.stdout is None:
        return (f"<updater named in {path}, if any>",)
    if result.returncode == READ_FILE_MISSING:
        return None
    if result.returncode != 0:
        raise SiteFileError(
            f"{problem}: cannot read it. It must be an ordinary file that "
            f"{project.username} may read, or a link to one."
        )
    try:
        updater = updater_from_toml(result.stdout)
    except ValueError as exc:
        raise SiteFileError(f"{problem}: {exc}. Correct it in the repository.") from None
    return normalize_runtime_command(updater) if updater is not None else None


def remove_old_safe_directories(
    project: DeployProject, options: CommonOptions, *, force: bool = False
) -> list[str]:
    """Undo what deploy 1.0.5 did: trust this site's checkout when root runs Git.

    Root's Git configuration is read in every mode, so a preview shows the real commands.
    """
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return []
    home_path = source_backed_home(project)
    if home_path is None:
        return []
    checkout_path = home_path / project.project_dir
    runner = CommandRunner(options.execution)
    existing = _existing_safe_directories()
    warnings: list[str] = []
    for entry in (str(checkout_path), str(checkout_path / ".git")):
        if entry not in existing:
            continue
        result = runner.run(
            [
                *GLOBAL_GIT_CONFIG, "--fixed-value",
                "--unset-all", "safe.directory", entry,
            ],
            check=not force,
        )  # fmt: skip
        warnings.extend(_forced_warnings(result, force))
    return warnings


def return_old_root_files(project: DeployProject, options: CommonOptions) -> None:
    """Let the site user change what root's pulls left in the checkout up to 1.0.5."""
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return
    if project.source_type != "local_git" or project.home is None:
        return
    checkout_path = Path(project.home) / project.project_dir
    CommandRunner(options.execution).note(
        f"give files in {checkout_path} that belong to root to {project.username}, "
        "except private and hard-linked ones"
    )
    if options.execution.mode is not RunMode.LIVE:
        return
    user = pwd.getpwnam(project.username)
    left_alone = return_root_owned_files(
        Path(project.home), project.project_dir, user.pw_uid, user.pw_gid
    )
    for path in left_alone[:MAX_PATHS_SHOWN]:
        # The site chooses the names, which must not control the terminal.
        print(
            f"warning: {str(path)!r} belongs to root and only root can read it; left unchanged",
            file=sys.stderr,
        )
    _warn_about_more_paths(len(left_alone))


@dataclass(frozen=True)
class AccountRemoval:
    """An account that `delete` may remove, after it saved `paths` in `archive`."""

    project: SourceBackedProject
    paths: tuple[Path, ...]
    record: Path
    archive: Path
    # What the operator must know about the backup.
    warnings: tuple[str, ...] = ()

    @property
    def username(self) -> str:
        return self.project.username


def account_paths(project: SourceBackedProject) -> tuple[Path, ...]:
    """Return everything that a backup of this account must contain, as found on this machine."""
    home = source_backed_home(project)
    assert home is not None
    account = _find_account(project.username)
    if account is None:
        return (home,)
    # With --home, the account has another home.
    homes = [home, Path(account.pw_dir)]
    if project.project_dir.startswith("/"):
        # A legacy record, which may put the checkout outside the home.
        homes.append(Path(project.project_dir))
    return paths_of_account(homes, project.username)


def _checkout_not_saved(project: SourceBackedProject, paths: tuple[Path, ...]) -> list[str]:
    """Warn if `paths` have only a link to the checkout."""
    home = source_backed_home(project)
    assert home is not None
    checkout = home / project.project_dir
    for path in (*reversed(checkout.parents), checkout):
        inside = any(saved in path.parents for saved in paths)
        if path.is_symlink() and (inside or follow_links_of_root(path).is_symlink()):
            return [
                f"{path} is a symbolic link to {os.readlink(path)!r}. A backup contains only the "
                "link. deploy leaves alone what it leads to, because the site may have made it"
            ]
    return []


def plan_account_removal(
    project: DeployProject, other_project: str | None, record: Path, options: CommonOptions
) -> tuple[AccountRemoval | None, list[str]]:
    """Decide whether the account goes with its site. If not, a warning says why.

    `other_project` uses the account or home too. Raises BackupError if the account should go
    but cannot be saved. Nothing has been changed then.
    """
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return None, []
    username = project.username
    if other_project is not None:
        return None, [
            f"the account and home directory of {project.name} were left alone, because project "
            f"{other_project} uses them too"
        ]
    home = source_backed_home(project)
    assert home is not None
    live = options.execution.mode is RunMode.LIVE
    account = _find_account(username) if live else None
    # A preview may run on another machine, so it shows only what the record says.
    paths = account_paths(project) if live else (home,)
    if account is not None:
        others = users_sharing(paths, username)
        if others:
            return None, [
                f"the account {username} and its home directory were left alone, because the home "
                f"directory of the account {', '.join(others)} is the same or inside it"
            ]
    if not project.managed_user:
        return None, [
            f"refusing to delete unmanaged user {username}: deploy did not create this account, "
            "which may have files that do not belong to the site. Check it first. "
            f"{manual_removal_advice(username, paths)}",
            *(_checkout_not_saved(project, paths) if account is not None else []),
        ]
    if live and account is None:
        return None, [
            f"the account {username} does not exist. If {home} is still there, look at it and "
            "remove it yourself"
        ]
    if account is not None and not managed_user_matches_hostname(
        gecos=account.pw_gecos, hostname=project.hostname
    ):
        return None, [
            f"refusing to delete unmanaged user {username}: gecos {account.pw_gecos!r} does not "
            f"match {managed_user_gecos(project.hostname)!r}. Check the account first. "
            f"{manual_removal_advice(username, paths)}",
            *_checkout_not_saved(project, paths),
        ]
    if live:
        hazard = removal_hazard(paths)
        if hazard is not None:
            raise BackupError(hazard)
        prepare_backup_directory()
    return AccountRemoval(project, paths, record, new_archive_path(username)), []


def save_account(removal: AccountRemoval, options: CommonOptions) -> AccountRemoval:
    """Write the archive and return what it contains. The site's services must be stopped."""
    if options.execution.mode is RunMode.LIVE:
        wait_for_processes(removal.username)
        # Look again, because the site could exchange its directories until now.
        paths = account_paths(removal.project)
        hazard = removal_hazard(paths)
        if hazard is not None:
            raise BackupError(hazard)
        warnings = tuple(_checkout_not_saved(removal.project, paths))
        removal = replace(removal, paths=paths, warnings=warnings)
    # With the record, the archive also says how the site was set up.
    write_archive(
        CommandRunner(options.execution), (*removal.paths, removal.record), removal.archive
    )
    return removal


def remove_saved_account(removal: AccountRemoval, options: CommonOptions) -> list[str]:
    """Remove an account after `save_account` has succeeded, and return warnings."""
    command = ["userdel", "-r", removal.username]
    result = CommandRunner(options.execution).run(command, check=False)
    if options.execution.mode is not RunMode.LIVE:
        return []
    if _find_account(removal.username) is not None:
        raise CommandExecutionError(
            f"command failed with exit code {result.returncode}: {shell_join(command)}. The backup "
            f"is complete: {removal.archive}"
        )
    left = [
        path
        for path in removal.paths
        # A link of the site has its own warning.
        if os.path.lexists(path) and not follow_links_of_root(path).is_symlink()
    ]
    return [
        *removal.warnings,
        *(
            f"{path} was not removed and belongs to no account now. Everything in it is saved in "
            f"{removal.archive}. If you do not need it here, run: "
            f"{shell_join(['rm', '-rf', '--one-file-system', str(path)])}"
            for path in left
        ),
    ]


def _find_account(username: str) -> pwd.struct_passwd | None:
    try:
        return pwd.getpwnam(username)
    except KeyError:
        return None


def normalize_static_site_permissions(project: DeployProject, options: CommonOptions) -> None:
    """Let Apache read the checkout, without its `.git` directories.

    The site user decides what the paths lead to, so only that user's rights are used. Files of
    others stay as they are. A warning names those that Apache may be unable to read.
    """
    if not isinstance(project, StaticSiteProject):
        return
    home_path = source_backed_home(project)
    if home_path is None:
        return
    checkout_path = home_path / project.project_dir
    owned = ("-user", project.username)

    # (path, mode) of each directory on the way to the checkout.
    way = [(home_path, "711")]
    way += [(path, "a+x") for path in reversed(checkout_path.parents) if home_path in path.parents]
    for path, mode in way:
        _change_modes(
            project, options, path,
            "-maxdepth", "0", "(",
            *owned, "-exec", "chmod", mode, "{}", "+",
            "-o", "!", "-perm", "-001", "-print0",
            ")",
        )  # fmt: skip
    _change_modes(
        project, options, checkout_path,
        "-name", ".git", "-prune",
        # One by one, because `find` enters a directory right after this.
        "-o", "-type", "d", *owned, "!", "-perm", "-555",
        "!", "-exec", "chmod", "a+rX", "{}", ";", "-print0",
        "-o", "-type", "f", *owned, "-exec", "chmod", "a+rX", "{}", "+",
        "-o", "!", *owned,
        "(", "-type", "d", "!", "-perm", "-005", "-o", "-type", "f", "!", "-perm", "-004", ")",
        "-print0", "-prune",
    )  # fmt: skip


def _change_modes(
    project: StaticSiteProject, options: CommonOptions, path: Path, *expression: str
) -> None:
    """Run `find` as the site user and warn about the paths it prints."""
    result = CommandRunner(options.execution).run(
        # GNU find fails if it cannot return to the directory it was started in, like /root.
        ["env", "--chdir=/", "find", "-H", str(path), *expression],
        username=project.username,
        capture=True,
    )
    unchanged = [name for name in (result.stdout or "").split("\0") if name]
    for name in unchanged[:MAX_PATHS_SHOWN]:
        # The site chooses the names, which must not control the terminal.
        print(
            f"warning: {project.username} cannot open {name!r} to everybody, because it belongs "
            "to another user or is protected; Apache may be unable to read it",
            file=sys.stderr,
        )
    _warn_about_more_paths(len(unchanged))


def _warn_about_more_paths(count: int) -> None:
    if count > MAX_PATHS_SHOWN:
        print(
            f"warning: the same is true for {count - MAX_PATHS_SHOWN} more paths",
            file=sys.stderr,
        )


def _forced_warnings(result, force: bool) -> list[str]:
    if not force or result.returncode == 0:
        return []
    return [f"forced cleanup command failed ({result.returncode}): {' '.join(result.argv)}"]


def managed_user_gecos(hostname: str) -> str:
    return f"{MANAGED_USER_GECOS_PREFIX}{hostname}"


def managed_user_matches_hostname(*, gecos: str, hostname: str) -> bool:
    expected = managed_user_gecos(hostname)
    return gecos.startswith(MANAGED_USER_GECOS_PREFIX) and gecos == expected


def ensure_update_safe(project: DeployProject, options: CommonOptions) -> None:
    if not isinstance(project, (StaticSiteProject, WsgiSiteProject, GoSiteProject)):
        return
    if options.execution.mode is not RunMode.LIVE:
        return

    working_tree = Path(project.home or "") / project.project_dir
    git_dir = working_tree / ".git"
    if not git_dir.exists():
        raise UpdatePreflightError(
            f"working tree is not a git checkout: {working_tree}. "
            "Inspect it manually before running update."
        )
    if project.source_type == "local_git":
        _require_checkout_of_site_user(working_tree, project.username)
    if project.managed_checkout:
        return

    configured_origin = _git_output(
        working_tree, "remote", "get-url", "origin", username=project.username, options=options
    )
    if configured_origin is None:
        raise UpdatePreflightError(
            f"adopted checkout has no origin remote: {working_tree}. "
            "Verify and repair the repo manually before update."
        )

    expected_source = project.source
    if project.source_type == "local_git":
        expected_source = str(local_git_source(project))
    if configured_origin != expected_source:
        difference = ""
        if hide_credentials(configured_origin) == hide_credentials(expected_source):
            difference = "Only the hidden password or token differs. "
        raise UpdatePreflightError(
            f"adopted checkout origin {configured_origin!r} does not match "
            f"configured source {expected_source!r}. "
            f"{difference}Inspect and reconcile the checkout manually before update."
        )


def _require_checkout_of_site_user(working_tree: Path, username: str) -> None:
    uid = working_tree.stat().st_uid
    try:
        expected = pwd.getpwnam(username).pw_uid
    except KeyError as exc:
        raise UpdatePreflightError(
            f"the user {username}, who updates {working_tree}, does not exist. Create the account "
            "again, or delete the project if it is no longer used."
        ) from exc
    if uid == expected:
        return
    try:
        owner = pwd.getpwuid(uid).pw_name
    except KeyError:
        owner = f"user id {uid}"
    raise UpdatePreflightError(
        f"{working_tree} belongs to {owner}, not to {username}, who updates it. "
        "Check that it is the right checkout and correct its owner before update."
    )


def _existing_safe_directories() -> set[str]:
    try:
        completed = subprocess.run(
            [*GLOBAL_GIT_CONFIG, "--null", "--get-all", "safe.directory"],
            check=False,
            stdout=subprocess.PIPE,
            encoding="utf-8",
            errors="surrogateescape",
        )
    except OSError:  # Without Git, a project can still be deleted.
        completed = None
    if completed is None or completed.returncode not in {0, 1}:
        print(
            "warning: cannot read Git's global configuration; "
            "old safe.directory entries may remain",
            file=sys.stderr,
        )
        return set()
    return {entry for entry in completed.stdout.split("\0") if entry}


def _git_output(
    checkout_path: Path, *args: str, username: str, options: CommonOptions
) -> str | None:
    result = CommandRunner(options.execution).run(
        ["git", "-C", str(checkout_path), *args],
        username=username,
        env=GIT_ENVIRONMENT,
        check=False,
        capture=True,
    )
    if result.returncode != 0 or result.stdout is None:
        return None
    return result.stdout.strip() or None
