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
  always succeeds. The container runs no systemd.
- `source_repository({"index.html": "hello"})` creates a Git repository under
  `/srv`. Use its `path`, `commit({...})` and `git(...)` to change it.
