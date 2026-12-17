# Testing And Safe Generation

`deploy` has two built-in safe modes:

- `--dry-run`
- `--configtest <prefix>`

These are the normal ways to validate changes before touching live Apache or system state.

## Dry Run

`--dry-run` does not write files and does not run commands.

Use it for:

- quick CLI validation
- checking parsed project data
- checking whether a command is supported

Example:

```sh
deploy --dry-run create proxy grafana --hostname grafana.example.net --upstream-port 3000
```

Example with JSON:

```sh
deploy --json --dry-run create wsgi webauthn \
  --hostname webauthn.example.net \
  --source-type git \
  --source git@github.com:example/webauthn.git \
  --username webauthn
```

## Config Test

`--configtest <prefix>` writes staged output under a prefix and logs commands to `cmdlog.sh` instead of running them.
Lines that start with `# deploy itself:` describe steps without an external command.
`<current branch of ...>` and `<updater named in ..., if any>` stand for values that only
a real run reads.

`delete` shows the name of the backup for the time of the preview. A real run has its own time,
so two previews differ in this name.

`<hidden>` stands for a password or token in an address, also in the copy of a project record.
In `cmdlog.sh`, a comment comes before each command that does not work for this reason.

Use it for:

- diffing generated Apache config
- previewing systemd units
- previewing site deletion effects
- previewing TLS regeneration

Example:

```sh
deploy --configtest /root/testconfig restart wiki
```

This will stage files such as:

- `/root/testconfig/etc/httpd/conf.sites.d/wiki.example.net.conf`
- `/root/testconfig/etc/httpd/conf.d/ssldomain.conf`
- `/root/testconfig/cmdlog.sh`

Example inspection:

```sh
find /root/testconfig -type f | sort
sed -n '1,80p' /root/testconfig/etc/httpd/conf.sites.d/wiki.example.net.conf
sed -n '1,40p' /root/testconfig/etc/httpd/conf.d/ssldomain.conf
sed -n '1,200p' /root/testconfig/cmdlog.sh
```

`export` normally writes to the current directory. With `--configtest` it writes to the same
place below the prefix: in `/root`, `deploy --configtest /root/testconfig export wiki` writes
`/root/testconfig/root/wiki`. [Export](03-site-lifecycle.md#export) says which files it refuses
to replace.

## JSON Output

Most read-oriented commands support `--json`.

Use it when:

- you want structured output for scripts
- you want to inspect warnings precisely
- you want to validate staged file locations

Example:

```sh
deploy --json --configtest /root/testconfig restart wiki
```

Standard output then has one JSON document and nothing else. Warnings, and the output of
programs such as `git` and `systemctl`, go to standard error. With `logs`, the lines of the
logs go there too. Options such as `--json` and `--dry-run` come before the command.

### What A Preview Leaves Out

`--dry-run` and `--configtest` wait for nothing. They show the
[wait for the certificate](03-site-lifecycle.md#certificates-of-new-sites) and the reload after
it, although a live command needs them only if the certificate lacks a name.

## Errors And Exit Status

If something is wrong, `deploy` prints a line that starts with `error:` to standard error. It
says what is wrong and, where `deploy` can know it, what to do. More lines may follow. The
messages of `git` or `systemctl` appear above it.

| Exit status | Meaning |
|---|---|
| 0 | It worked. `logs` also ends with 0 after Ctrl-C. |
| 1 | It failed, or you declined the question of `import`. |
| 2 | The arguments are wrong, for example a missing option. |
| 130 | You pressed Ctrl-C. |
| 129, 143 | The connection was lost (SIGHUP), or another program ended `deploy` (SIGTERM). |
| 141 | The program that read the output ended early, as in `deploy show wiki \| head -1`. |

`--verbose` also prints the Python traceback, which helps developers. Passwords and tokens in
addresses are hidden there too. But read it before you publish it: it may show names and paths
of your server.

If a message says "this is a bug in deploy", please report it with the lines below it. They
name the place in the program.

### Commands That Need Root

`create`, `adopt`, `import`, `restart`, `start`, `stop`, `update`, `delete` and
`bootstrap-apache` change the server. Without root, they stop before they do anything.
`--dry-run` and `--configtest` work without root, and so do `show`, `export` and `version`.
`logs` also starts without root, but prints a warning if you may not read the files.

There is one exception, for tests and unusual servers. If `--project-dir`, `--apache-sites-dir`
and `--apache-tls-config` all name other places than the usual ones, `deploy` does not ask for
root, and you need your own arrangement for `systemctl`. `bootstrap-apache` always needs root.

### Errors For Scripts

With `--json`, the JSON document on standard output describes the error. The text still goes
to standard error.

```json
{
  "error": {
    "message": "project wiki does not exist. 'deploy show projects' lists those that do.",
    "notes": [],
    "type": "project_not_found"
  },
  "mode": "live"
}
```

Check the exit status first, then `error.type`. The words in `message` and `notes` can change
in any version. `mode` is `live`, `dry_run` or `configtest`, or `null` if the arguments were
wrong.

If Apache refuses a change or does not start, `error` also has an object `apache`:

| Field | Meaning |
|---|---|
| `site` | The project, or `null` for `bootstrap-apache`. |
| `apache_running` | Whether Apache runs now, and with it all sites. `null` if `deploy` cannot find out. |
| `broken_before` | `true` if Apache has the problem without this command too. |
| `apache_error` | What Apache said. |
| `next_step` | What a person should do. |

| `type` | Meaning |
|---|---|
| `usage` | The arguments are wrong. Exit status 2. |
| `interrupted` | Ctrl-C (exit status 130), SIGTERM (143) or a lost connection (129). The notes say what is true now. |
| `root_required` | The command needs root. Nothing was changed. |
| `project_not_found` | There is no such project, or no such file to import. |
| `project_validation` | A value is not allowed, in an option or in a project record. |
| `create_preflight`, `adopt_preflight`, `import_preflight`, `update_preflight` | The command refuses to start, because the server or the file to import does not fit. |
| `site_clash` | A name, host name, port or account is [in use](03-site-lifecycle.md#names-and-ports-in-use). |
| `service_unit` | The service belongs to the system or to another site, cannot be replaced, or does not keep running with `--confine`. |
| `backup` | `delete` could not save the data of a site, so it kept the account and its files. |
| `apache_config` | Apache refuses the configuration. The files are as before, and Apache was [left alone](03-site-lifecycle.md#if-apache-refuses-a-change). |
| `apache_start` | Apache did not start after the change. The files are as before. Or it stopped later, while `deploy` waited for the certificate. Then the change stays. `apache_running` says whether Apache runs again. |
| `apache_busy` | Another `deploy` command was [at work](03-site-lifecycle.md#two-commands-at-once) for more than 30 minutes. This one has changed nothing. |
| `source_repository` | The local Git tree cannot be used. |
| `site_file` | A file in the site's checkout cannot be used, such as `pyproject.toml`. |
| `settings` | `/etc/deploy/config.json` is missing a value or damaged. |
| `export` | `export` could not write its files. |
| `file` | A file is missing, not permitted, or the disk is full or read-only. |
| `file_content` | A file is not UTF-8 text. |
| `missing_program` | A program such as `git`, `uv` or `go` is not installed. |
| `command_execution` | A program failed. Its messages are on standard error. |
| `output_limit` | A program printed too much or took too long. |
| `address_lookup` | `bootstrap-apache` could not find out the external IP address. |
| `internal` | A bug in `deploy`. |

Later versions may add more types.

A certificate that does not come is not an error. The exit status is 0, and `warnings` in the
result has the reason. See
[If The Certificate Does Not Come](03-site-lifecycle.md#if-the-certificate-does-not-come).

### After A Failed Command

`deploy` puts the project record and the files of Apache back if a step fails before Apache was
restarted, or if Apache [refuses the change](03-site-lifecycle.md#if-apache-refuses-a-change). It
does not undo other steps, such as a new account. First correct what the message names. Then:

- **`import`, `restart`, `start`, `stop`, `update`, `bootstrap-apache`:** run the same command
  again.
- **`adopt`:** run it again. If it says that the project exists already, run
  `deploy restart <name>` instead.
- **`delete`:** run it again. It removes the project record last, so this works until everything
  is gone. [Delete](03-site-lifecycle.md#delete) explains what is saved, and when.
- **`create`:** the message says what this command has made, such as the account, and has the
  command that removes it. Do that, then run `create` again. If it says that the project exists
  already, the site is complete, so run `deploy restart <name>` instead.

After Ctrl-C or a lost connection, read the message first. If it says that the change is
complete, the site is set up and stays, and there is nothing to repeat or to remove. See
[Interruptions](03-site-lifecycle.md#interruptions).

Removing an account deletes all its files. So before you do it by hand, make sure that `deploy`
made it for this site. The output of this command must contain `Website owner`, followed by the host name of the
site:

```sh
getent passwd blog
```

Only then remove it:

```sh
userdel -r blog
```

A failed `create go` may also leave its service. Remove the service before the account:

```sh
systemctl disable --now deploy-blog.service
rm /etc/systemd/system/deploy-blog.service
systemctl daemon-reload
```

## Comparing Generated Config To Live Config

Typical workflow:

```sh
deploy --project-dir ~/projects --configtest ~/testconfig restart extras
diff -u /etc/httpd/conf.sites.d/extras.example.net.conf \
  ~/testconfig/etc/httpd/conf.sites.d/extras.example.net.conf
```

For the TLS domain set:

```sh
grep '^MDomain ' /etc/httpd/conf.d/ssldomain.conf | tr ' ' '\n' | sort > /tmp/live-domains
grep '^MDomain ' ~/testconfig/etc/httpd/conf.d/ssldomain.conf | tr ' ' '\n' | sort > /tmp/test-domains
diff -u /tmp/live-domains /tmp/test-domains
```

## Local Test Suite

The repository uses:

- `pytest`
- `ty`
- `ruff`

Run all checks:

```sh
uv run pytest
uv run ty check
uv run ruff check --fix src tests
```

Example before a host rollout:

```sh
uv run pytest
deploy --configtest /root/testconfig restart snackbag
apachectl configtest
```

## Linux Test Group

Some tests need root, GNU tools, Apache or systemd. They carry the `linux` marker
and run in a Fedora container, so they work from a Mac or a Linux workstation
with Podman. On a Mac, start the Podman virtual machine first with
`podman machine start`.

One command builds the image and runs the group:

```sh
tests/linux/run.sh
```

Arguments go to `pytest`, for example `tests/linux/run.sh -k smoke -x`. The first
build downloads packages and needs a network connection. The container itself has
no network, sees the source read-only and is removed after the run.

The upgrade tests start from the real version 1.0.5, which `run.sh` takes from the Git
history. So it needs a full clone, not a shallow one or a downloaded archive.

These tests create users and change `/etc`, so they run only where the test image
has left its marker file. Anywhere else, even as root, they are skipped.
Plain `uv run pytest` lists them with the reason:

```text
SKIPPED [2] tests/linux/test_smoke.py:9: needs the Linux test container: run tests/linux/run.sh
```

Put new tests in `tests/linux`; they get the marker automatically. These fixtures
from `tests/linux/conftest.py` are available:

- `deploy_cli("create", "static", ...)` runs the real command line as root and
  returns the completed process. Users, homes, Apache and systemd configuration
  are put back after each test.
- `old_deploy_cli(...)` does the same with version 1.0.5.
- `systemctl.calls()` lists the calls `deploy` made to a stub `systemctl`, which
  always succeeds. The container runs no systemd. `apachectl configtest` is the real one.
- `systemd` replaces that stub by one that starts and reloads the real Apache, with systemd's
  limit of five starts in ten seconds.
- `host` and `server` in `test_certificates.py` have a certificate authority of their own, Pebble,
  which a test can make slow or let refuse. Nothing contacts Let's Encrypt.
- `source_repository({"index.html": "hello"})` creates a Git repository under
  `/srv`. Use its `path`, `commit({...})` and `git(...)` to change it.
