# Notes

## Deploy Tool

- Development constraints:
  - target runtime is `uv` with `--managed-python`, not the system Python
  - preferred CLI shape is `uv run --managed-python deploy create <type> <name> ...`,
    or later, after `uv tool install https://github.com/...`, a simple `deploy create ...`.
  - create-time options should be type-specific, not one shared option bag
  - source trees may come from local Git trees or generic repo URLs, not only `git@github.com`
  - read-oriented commands should support `--json` output
  - Python style preferences: `dataclasses`, `pathlib`, and `httpx` if HTTP is needed
  - project tooling preferences: `pytest`, `ty`, and `ruff`
  - bump `project.version` in `pyproject.toml` with `uv version ...`, not by manual file edits
  - after the final local validation pass and commit, push to `origin` unless the user says not to

## /etc/projects

- `/etc/projects` is a directory of per-project JSON files
- Confirmed entries:
  - `grafana`: proxy to port 3000
  - `immich`: proxy to port 2283
  - `navidrome`: proxy to port 4533
  - `plik`: proxy to port 8084
  - `webauthn`: WSGI app from `/home/webauthn/webauthn`

## Apache Config Generation

- `deploy` reads project JSON from `/etc/projects/<project>`
- `deploy` writes Apache snippets to `/etc/httpd/conf.sites.d/<hostname>.conf`
- Confirmed generated forms:
  - `Use StaticVHost <hostname> <appdir>`, after `Define listing-<hostname>` if the record has `directory_listing: true`
  - Static and wsgi files first have `Define check-links-<hostname> <directory>`: the first directory on the way to the checkout that others than root can change
  - `Define refuse-dotfiles-<hostname>` before the macro of a `go` site, and `Define allow-dotfiles-<hostname>` before `PyApp`, depending on `allow_dotfiles`
  - `Use ProxyVHost <hostname> <port>` for local HTTP upstreams and `go` sites
  - `Use ProxyHttpVHost <hostname> <upstream>` and `Use ProxyHttpsVHost <hostname> <upstream> "<ca_file>"`
  - `Use PyApp <hostname> <project> <appdir> <unixuser> <unixgroup>`
  - `Use RedirectVHost <hostname> <to_hostname>`
- `deploy bootstrap-apache` writes these macros to `/etc/httpd/conf.d/macros.conf`. It also writes `VHost <hostname>` and `ServeFiles <docroot>` for hand-written sites
- A site file must also work with macros of older versions: an unknown macro stops Apache for all sites, an unknown `Define` does not
- `bootstrap-apache` also writes `Define server-status-addresses "<addresses>"` to `httpd.conf`. The status page is closed to all other computers

## Changing Apache

- A command that changes the server runs inside `command_lock`, from before its first read. `update` locks only its site
- Every change of Apache's files runs inside `ApacheChange`: `apachectl configtest` before Apache stops, the old files back if Apache refuses them or does not start
- After the restart, `deploy` waits for the certificate (`certificates.py`) and reloads. The pause of five seconds and the second restart are only the fallback. Never shorten it, also not in tests
- A site's user controls its home. Do not follow its links (`site_paths.py`), open its files without `O_NOFOLLOW`, or print its names without `escape_controls`

## Tests

- `uv run --managed-python pytest` runs the tests for any computer
- `tests/linux/run.sh` runs the tests that need root, accounts and Apache in a container with Podman. All of them take more than half an hour in one container, so give it groups of test files in several containers
- `tests/test_docs.py` checks the links and the `deploy` commands in the documentation
