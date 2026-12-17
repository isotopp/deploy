# Site Lifecycle

This page covers the normal operational commands after a project record exists.

## Invalid Records

A record that is not valid JSON, or breaks the [field rules](04-site-types.md#field-rules), is invalid. `deploy show projects` lists it as `<invalid>` and prints the reason as a warning. Commands on other projects skip it with a warning. Commands on the project itself refuse to run, except `delete`.

Correct the file in `/etc/projects`, or remove the project with `deploy delete <name>`. If the file name itself is not a valid project name, remove the file by hand.

## Show

`show` displays a single project or the list of projects.

Examples:

```sh
deploy show projects
deploy show snackbag
deploy --json show wiki
```

For a `custom` project, `show` also includes the stored config fragment.

## Export

`export <name>` writes the project JSON to `./<name>`.

For a `custom` project it also writes the fragment to `./<name>.conf`. Other types do not use a fragment. If an older version of `deploy` stored one for them, `export` leaves it out and prints a warning.

Example:

```sh
cd /root
deploy export wiki
```

This produces:

- `/root/wiki`
- `/root/wiki.conf` if `wiki` is a `custom` project

## Import

`import <name>` reads `./<name>` and, for a `custom` project, its fragment `./<name>.conf`. It checks them, writes them to `/etc/projects`, regenerates Apache/TLS state, and restarts Apache. If a check fails or you decline, nothing is changed.

Examples:

```sh
cd /root
deploy import wiki
deploy --configtest /root/testconfig import wiki
```

### Accounts and directories

For `static`, `wsgi` and `go` sites, `import` makes the same checks as `adopt`. The account must exist, its home must match, and the checkout must be there. If the file names no `home`, the home of the account is used.

The account must also be a normal user. `root`, `apache` and every account outside the range `UID_MIN` to `UID_MAX` in `/etc/login.defs` are refused. Without that file the range is 1000 to 60000.

`--dry-run` and `--configtest` may run on another machine, so they do not look at its accounts and directories. They refuse `root` and `apache` by name and print a warning about what was not checked.

### Fragments

A fragment becomes part of the Apache configuration. **It can do anything on the server, including running programs as root.** Import one only if you understand every line.

`import` shows the fragment and asks for confirmation. The default answer is no. Control characters and other characters that could hide text are shown as codes such as `\x1b`. What you see is what is installed, even if the file changes while you read.

Without a terminal, or with `--json`, `import` shows the fragment and stops. Read it, then repeat the command with `--accept-fragment`:

```sh
deploy --json import wiki --accept-fragment
```

The same rules apply with `--dry-run` and `--configtest`.

A file `./<name>.conf` beside any other project type is refused. Find out why it is there, then move it away.

### Existing projects

An import cannot change the type of an existing project.

The fields `managed_user` and `managed_checkout` in the file are ignored. They decide whether `delete` may remove the account. A new project is never marked as managed. An existing project keeps its values, unless the import changes its account, home or directory. Then it is no longer managed, and a warning says so. `delete` leaves the accounts and their files alone, so remove them by hand if you do not need them.

If the stored record is [invalid](#invalid-records), `import` refuses to replace it and says what to do.

## Restart

`restart <name>` rewrites the project Apache site config, regenerates TLS state, and restarts Apache.

For `go` sites it also restarts the systemd service.

Examples:

```sh
deploy restart snackbag
deploy restart wiki
```

Example safe preview:

```sh
deploy --configtest /root/testconfig restart wiki
```

## Start

`start <name>` writes site state and starts Apache.

For `go` sites it also starts the service.

Examples:

```sh
deploy start snackbag
deploy start wiki
```

## Stop

`stop <name>` stops Apache.

For `go` sites it also stops the service.

Examples:

```sh
deploy stop snackbag
deploy stop wiki
```

## Update

`update <name>` updates a source-backed deployed working tree.

Behavior depends on site type:

- `static`
  - `git reset --hard`
  - `git pull --rebase`
- `wsgi`
  - `git reset --hard`
  - `git pull --rebase`
  - `uv sync`
  - optional updater from `pyproject.toml`
- `go`
  - `git reset --hard`
  - `git pull --rebase`
  - `go build`
  - `systemctl restart <service>`
- `proxy`, `redirect`, `custom`
  - no source-backed update workflow

Examples:

```sh
deploy update snackbag
deploy update webauthn
deploy update wiki
```

For adopted sites, `update` is conservative:

- it checks that the working tree is a git checkout
- it checks that the checkout `origin` matches the configured source
- if not, it stops and tells you to inspect the repo manually

## Logs

`logs <name>` tails runtime logs.

For most sites:

- `/var/log/httpd/error-<hostname>.log`
- `/var/log/httpd/access-<hostname>.log`

For `go` sites:

- Apache logs
- `journalctl -u <service>.service -f`, shown at the same time

Press Ctrl-C to stop. If one of the programs cannot start or ends by itself,
`deploy` stops the other one too.

Examples:

```sh
deploy logs snackbag
deploy logs webauthn
deploy logs wiki
```

## Delete

`delete <name>` removes deploy metadata and Apache site config, regenerates TLS state, and restarts Apache.

For deploy-managed source-backed sites it may also:

- archive the home directory to `/home/<user>.tgz`
- remove the Unix user

This only happens when the project is marked as managing that user and the GECOS safety check matches.

Examples:

```sh
deploy delete snackbag
deploy delete wiki
```

If the record is [invalid](#invalid-records), `delete` removes the record and its fragment. It removes the Apache site file only if the record has a valid hostname that no other project uses. It does not touch the account, home directory or service, and says so in a warning.

Force mode is for recovery cleanup:

```sh
deploy delete --force broken-site
```

`--force` continues cleanup best-effort and reports warnings instead of aborting on every failure.
