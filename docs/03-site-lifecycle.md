# Site Lifecycle

This page covers the normal operational commands after a project record exists.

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

If the project has a fragment, it also writes `./<name>.conf`.

Example:

```sh
cd /root
deploy export wiki
```

This produces:

- `/root/wiki`
- `/root/wiki.conf` if the project has a fragment

## Import

`import <name>` reads `./<name>` and optional `./<name>.conf`, validates the project definition, writes it to `/etc/projects`, regenerates Apache/TLS state, and restarts Apache.

Import rejects project type changes for an existing project record.

Examples:

```sh
cd /root
deploy import wiki
deploy --configtest /root/testconfig import wiki
```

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

All of these commands run as the site's Unix user, except `systemctl`. `git reset`
discards local changes to tracked files. Git never waits for a user name or password;
it fails instead.

### Local Source Trees

With `--source-type local_git`, the source is a Git repository on the same server.
The site's user needs no access to it:

- `deploy` packs all branches and tags of the source into one file, a Git bundle. It
  does so as the owner of the source and changes nothing there.
- The site's user clones or pulls from the bundle. Only root and that user's group can
  read it. It is in a private directory below `/var/tmp` and is removed afterwards.
- The checkout follows the branch that was checked out in the source at `create`.

The source needs at least one commit, a checked-out branch for `create`, and its full
history. Commit your changes, because `deploy` publishes only what is committed.

### After An Upgrade From 1.0.5 Or Earlier

Earlier versions ran Git as root in the checkout of a `local_git` site. The next
`update` cleans up after them:

- Files in the checkout that belong to root are given to the site's user. Private files,
  which only root can read, stay as they are, and `deploy` names them.
- The `safe.directory` entries for that checkout are removed from root's global Git
  configuration. `delete` removes them too. Entries for your source stay.

Earlier versions could also give files inside your source repository to the site's user.
`deploy` does not change your repository, so check it and take the files back yourself,
once for each source:

```sh
chown -R kris:kris /home/kris/Source/mysite/.git
sudo -u kris git -C /home/kris/Source/mysite fsck
```

Use the owner and path of your own source. `fsck` reports files that were altered.

### Adopted Sites

For adopted sites, `update` is conservative:

- it checks that the working tree is a git checkout
- it checks that the checkout belongs to the site's user, for local source trees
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

Force mode is for recovery cleanup:

```sh
deploy delete --force broken-site
```

`--force` continues cleanup best-effort and reports warnings instead of aborting on every failure.
