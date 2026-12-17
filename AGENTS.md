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
  - `Use ProxyVHost <hostname> <port>` for local HTTP upstreams and `go` sites
  - `Use ProxyHttpVHost <hostname> <upstream>` and `Use ProxyHttpsVHost <hostname> <upstream> "<ca_file>"`
  - `Use PyApp <hostname> <project> <appdir> <unixuser> <unixgroup>`
  - `Use RedirectVHost <hostname> <to_hostname>`
- `deploy bootstrap-apache` writes these macros to `/etc/httpd/conf.d/macros.conf`. It also writes `VHost <hostname>` and `ServeFiles <docroot>` for hand-written sites
