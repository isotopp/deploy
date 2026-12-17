# Security review

Reviewed revision: `5996a9a` (deploy 1.0.5), 2026-12-17. All of `src/deploy`,
the documentation and the locked dependencies were read.

## Who we protect, and from whom

The operator runs `deploy` as root and may be 16 and new to servers. They copy
commands from guides, accept files from friends, and do not know which mistakes
are dangerous. Safe behaviour has to be the default.

| Actor | Can control | Must not be able to |
|---|---|---|
| Internet visitor | HTTP requests | read anything but the published site |
| Author of a site's repository, or whoever takes over their GitHub account | repository contents, the `updater` command | leave the site's Unix user |
| Compromised site process | everything its Unix user owns, including the checkout and `.git` | become root, or read other sites |
| Friend who shares an exported project | the JSON record and `.conf` fragment | surprise the operator |
| Operator, by mistake | all arguments | destroy or expose the server unawares |

Two things are accepted by design. A repository's code runs as that site's
user: pushing to the repository means running code there. A `custom` fragment is
arbitrary Apache configuration, and so is as powerful as root.

## Evidence

- **Reproduced**: ran against this revision in a scratch directory.
- **Proven as root**: ran the real commands as root in a Fedora container with
  real users, GNU coreutils 9.11 and Git 2.56.1. Only `systemctl` was a stub.
- **Rendered**: `--configtest` accepted the input and produced the dangerous
  file or command. The command itself was not run.
- **Read**: follows from the code and the documented behaviour of other tools.

No test used a host with a running systemd, real certificates or SELinux.

## Findings

| ID | Severity | Finding | Evidence |
|---|---|---|---|
| SR-01 | Critical | `update` runs Git as root inside a checkout the site user owns | Proven as root |
| SR-02 | Critical | `update` runs `chmod -R` as root on a path the site user can replace | Proven as root |
| SR-23 | Critical | A repository can run `systemctl` as root through its `updater` | Read; found during T-03 |
| SR-03 | High | Static sites publish `.git`, `.env` and other hidden files | Reproduced |
| SR-04 | High | A symlink in a repository publishes files outside it | Reproduced |
| SR-05 | High | Names, hostnames and paths are not validated | Rendered |
| SR-06 | High | `logs` builds a shell command from record fields | Rendered |
| SR-07 | High | `import` trusts every field and skips all preflight checks | Rendered |
| SR-08 | High | A Go site can replace a system service such as `sshd` | Rendered |
| SR-09 | High | Backups of deleted homes are world-readable | Proven as root |
| SR-10 | High | `delete` can destroy data that is not in the backup | Read |
| SR-11 | High | Apache is killed before its new configuration is checked | Read |
| SR-12 | Medium | Creating a site silently replaces another with the same name or hostname | Rendered |
| SR-13 | Medium | Cloning a local tree shares files with the operator's repository | Proven as root |
| SR-14 | Medium | GitHub tokens in source URLs leak | Reproduced (over HTTP) |
| SR-15 | Medium | The author's email address is built into every installation | Read |
| SR-16 | Medium | Server status access is too wide and its input unchecked | Read |
| SR-17 | Medium | All sites share one certificate | Read |
| SR-18 | Medium | Go services run without systemd confinement | Read |
| SR-19 | Medium | Unencrypted Git sources are accepted | Rendered |
| SR-20 | Low | Directory listings are on for every site | Reproduced |
| SR-21 | Low | Expected errors end in Python tracebacks | Reproduced |
| SR-22 | Low | `export` ignores `--dry-run` and overwrites files | Read |

### SR-01: Git runs as root in a checkout the site user owns

`command_handlers.py:495-504` runs `git reset --hard` and `git pull --rebase`
without `sudo -u` when `source_type` is `local_git`. The checkout belongs to the
site user after `chown -R` (`source_backed.py:99`). Git runs programs named in
`.git/config` and `.git/hooks`, so a compromised site can plant one and wait for
the next update.

Git normally refuses to work in another user's repository. `deploy` turns that
protection off by adding the checkout to root's global `safe.directory`
(`source_backed.py:118-131`). It does so for `git` sources as well, which do not
need it, so even a plain `git status` by root in such a checkout is dangerous.
`_git_output` also runs Git as root in adopted checkouts. Entries are never
removed on delete.

**Reproduced:** a `core.fsmonitor` entry in the checkout ran four times, as the
user who called `deploy update`. In the container, a hook planted by the site
user ran with uid 0.

**Fix:** never run Git as root in a site's checkout. Let root read only the
operator's source tree and hand the commits over in a form the site user can
fetch. Stop adding checkouts to `safe.directory`, and remove the old entries.

### SR-02: Recursive `chmod` follows a replaced checkout

After the update commands, root runs `chmod -R a+rX <checkout>`
(`source_backed.py:219-230`, called at `command_handlers.py:505`). The site
user owns the parent directory. The repository's `updater` runs as that user
just before, so it can swap the checkout for a symlink to `/etc`. GNU `chmod -R`
follows a symlink named on the command line and descends into the target. That
would make `/etc/shadow` and private TLS keys readable by all local users.

No race is needed, and a repository author can do this without first breaking
into the server.

**Proven as root:** one `deploy update` changed `/etc/shadow` from mode 000 to
444, and the user `nobody` could then read it. `deploy` reported success.

**Fix:** run the permission change as the site user.

The same trust problem applies to `discover_updater` (`gitops.py:49`): root
opens `pyproject.toml` in the checkout, which may be a symlink or a pipe. Read
it as the site user.

### SR-23: The updater could be root's `systemctl`

`update` ran every command named `systemctl` as root (`command_handlers.py:499`),
including one that a static or WSGI repository names as its `updater` in
`pyproject.toml`. `systemctl` can install and start a unit file from any path, so
a repository author could become root. This was missed in the review and found
and fixed in T-03.

**Fix:** only the service restart that `deploy` itself plans for Go sites runs as
root.

### SR-03 and SR-04: Static sites publish too much

The document root is the Git checkout itself. `macros_conf_content`
(`apache_bootstrap.py:293-327`) grants access to all of it with
`Options Indexes FollowSymLinks`, and `chmod a+rX` makes every file readable.
The baseline denies only `.ht*`.

**Reproduced** with Apache 2.4.67 and the real `StaticVHost` macro, without TLS:

| Request | Result |
|---|---|
| `/.git/config` | 200, including a token embedded in the remote URL |
| `/.git/` | 200, browsable listing |
| `/.env` | 200, file contents |
| `/leak.txt`, a symlink to a file outside the checkout | 200, the outside file's contents |

The whole history of a private repository can be downloaded this way. The
symlink exposes anything the `apache` user can read.

**Fix:** deny hidden files and directories except `.well-known`, and replace
`FollowSymLinks` with `SymLinksIfOwnerMatch`. Deployed servers are exposed until
the operator runs `deploy bootstrap-apache` again **and restarts Apache**.

### SR-05: Missing validation

Only proxy upstream fields are checked (`models.py:63-77`). Everything else goes
straight into file paths, Apache configuration, systemd units and commands.
`--configtest` accepted all of these:

| Input | Effect |
|---|---|
| `--hostname ../../../escaped/evil` | file written outside `conf.sites.d` |
| `--to-hostname` containing a newline and `CustomLog "\|/bin/evil"` | extra Apache directive, run as root |
| absolute project name | path escapes both the project directory and the `--configtest` prefix |
| `--source=--upload-pack=/bin/evil` | passed to Git as an option |
| `--upstream-port -5` for a Go site | accepted |
| `--username '#0'` | `sudo -u '#0'`, which means root; `useradd` stops this on create, nothing stops it on import |

`project_dir`, `home`, `binary_name` and `service_name` are unchecked too.

**Fix:** validate in the models, so that the command line, stored records and
imports share the same rules. Pass `--` before positional Git arguments.

### SR-06: Shell injection in `logs`

`command_handlers.py:548-552` puts the hostname and service name into an
`sh -lc` string without quoting. An imported Go record with the hostname
`h;touch /tmp/x;` produced a root shell command containing `touch /tmp/x`.

**Fix:** run `tail` and `journalctl` from argument lists, without a shell.

### SR-07: `import` trusts the file

`import_project` (`cli.py:461`) writes the record without the checks `create`
and `adopt` perform. A record with `home: "/"` and `project_dir: "etc"` was
accepted and would publish `/etc`. `username` may be `root`. A fragment is
installed without being shown, even for project types that do not use one.

**Fix:** validate ownership and paths as `adopt` does, refuse system accounts,
and show a fragment and ask before installing it.

### SR-08: Go sites can replace system services

The unit file is `/etc/systemd/system/<service_name or project name>.service`.
That location overrides the distribution's units. `deploy create go sshd ...`
rendered `sshd.service`; `delete` would later disable and remove it. The operator
could lock themselves out of the server.

**Fix:** use a prefix such as `deploy-<name>.service` for new sites, and refuse
to touch a unit that `deploy` did not write.

### SR-09 and SR-10: Backup on delete

`purge_source_backed_project` (`source_backed.py:134`) writes
`/home/<user>.tgz` with root's umask, normally readable by every local user. It
contains SSH keys and application secrets. In the container its mode was 0644.

It leaves the checkout out of the archive, then deletes the home directory.
Uploads, SQLite databases and `.env` files in the checkout are lost, and the
output does not say so. A previous archive of that name is removed first. With
`--force`, the user and home are deleted **even if the backup failed**.

**Fix:** create the archive with mode 0600 under a unique name, include files
Git does not track, and never delete the home unless the backup succeeded.

### SR-11: One bad site stops all sites

`restart_httpd` (`command_handlers.py:47`) sends SIGKILL to Apache and then
starts it. Nothing runs `apachectl configtest` first. A typo in one fragment, or
a port conflict, takes every site down, with the old configuration already
overwritten. Files are not written atomically.

**Fix:** check the new configuration before touching the running server, and
restore the previous files if the check fails.

### SR-12: Silent replacement

Only the Unix user and home are checked for collisions, and only for
source-backed sites. `create proxy imp` replaced the record of an existing
static site `imp`, orphaning its user. A second project with the same hostname
replaced the first one's Apache file; deleting either removes the file for both.
Two sites may also claim the same local port.

**Fix:** refuse a name, hostname, unit or managed port that is already in use.

### SR-13: Local clones share files with the source

`git clone /path` hard-links object files when both are on one filesystem.
The following `chown -R` then also changes the owner of the files in the
operator's own repository, and lets the site user alter them.

**Proven as root:** after `create`, every object file in the source repository
belonged to the site user.

**Fix:** clone with `--no-hardlinks`.

### SR-14: Tokens in source URLs

Beginners often use `https://<token>@github.com/...`. The token is then stored
in `/etc/projects/<name>` (mode 0644), in `.git/config`, and in `cmdlog.sh`, and
shown by `show`, `export`, `--json`, `--verbose` and the process list. With SR-03
it was also public on the web.

**Fix:** refuse credentials in source URLs and explain how to use a read-only
deploy key.

### SR-15: The author's email address

`SERVER_ADMIN` and every macro contain the author's address. `mod_md` uses
`ServerAdmin` as the Let's Encrypt contact, so other people's servers register
under it and their operators miss the expiry warnings. The generated
configuration also accepts the certificate authority's terms without telling the
operator (`apache.py:92`).

**Fix:** ask for the operator's address at bootstrap, and mention the terms.

### SR-16: Server status

`/server-status` and `/server-info` show visitors' addresses, requests and the
full configuration. They are open to all of `192.168.0.0/16`, the external IP and
localhost. Any local process can therefore read them. The external IP comes from
`api.ipify.org` and goes into root-owned Apache configuration unchecked, as does
`--additional-ip`.

**Fix:** parse addresses with `ipaddress`, default to localhost, drop
`/server-info`.

### SR-17: One certificate for all sites

`render_ssldomain_config` writes a single `MDomain` line. One wrong hostname can
block renewal for every site. The certificate also tells every visitor which
other sites the server hosts. Names are taken from any `*.conf` file name in the
site directory.

**Accepted risk** (operator, 2026-12-17). Mail servers on the same host may use
the shared certificate and need its names. Splitting it would break them at the
next renewal.

### SR-18 to SR-22

- **SR-18:** `render_go_site_service` sets no `NoNewPrivileges`, `PrivateTmp`,
  `ProtectSystem` or similar. Paths are also not escaped for systemd.
- **SR-19:** `http://` and `git://` sources let anyone on the network path supply
  code that the server then runs. Accept HTTPS, SSH and local trees.
- **SR-20:** `Options Indexes` is set for all sites, so forgotten uploads and
  backups are easy to find.
- **SR-21:** `main` does not catch `DeployError`. The helpful message is the last
  line of a traceback, which a beginner will not read.
- **SR-22:** `export` writes to the current directory regardless of mode and
  replaces any file of the same name.

## Checked and found sound

- Commands are run from argument lists; `logs` is the only unquoted shell string.
- Git, `uv`, `go build` and the updater run as the site user for `git` sources.
- HTTPS proxying verifies the upstream certificate and name.
- Proxies overwrite `X-Forwarded-For` rather than trusting the visitor's.
- `create` refuses existing users and homes; `delete` checks the account's GECOS
  marker before removing it.
- `chown -R` does not follow symlinks.
- OSV lists no known vulnerabilities for the seven locked runtime packages.
