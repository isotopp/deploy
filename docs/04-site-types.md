# Site Types

This page describes the supported project types and their expected fields.

## Field Rules

`deploy` checks every value before it writes a file or runs a command. The same rules apply to the command line, to records in `/etc/projects` and to imported files. "Letters" means A to Z and a to z.

| Field | Rule |
|---|---|
| project name | Letters, digits, `.`, `_` and `-`, at most 128. Starts with a letter, digit or `_`. Does not end in `.conf` and is not `projects`. |
| `--hostname`, `--to-hostname` | A host name such as `www.example.net`, at most 240 characters. No wildcard, underscore, trailing dot, IP address, port or path. Write international names in their `xn--` form. |
| `--username` | Letters, digits, `.`, `_` and `-`, at most 32, with at least one letter. Starts with a letter, digit or `_`. |
| `--home` | An absolute path, but not `/`, `/home`, `/usr`, `/var`, or anything in a system directory such as `/etc` or `/root`. |
| `--project-dir-name` | A directory below the home, such as `checkout` or `sites/www`. |
| `--source` with `--source-type git` | `https://host/path`, `ssh://user@host/path`, `user@host:path`, or an absolute local path. New records must not contain a [password or token](#private-repositories). |
| `--source` with `--source-type local_git` | A local path, absolute or relative to the current directory. No `:`, `*` or control characters, and no leading `-`. |
| `--upstream-port` | 1 to 65535. |
| `--binary-name` | A file in the checkout, such as `wiki` or `bin/wiki`. |
| `--service-name` | Letters, digits, `.`, `_`, `@` and `-`, at most 128. Starts with a letter, digit or `_`. Leave out `.service`. `create` refuses names that are [already in use](03-site-lifecycle.md#services-of-go-sites). |

Project names, host names and local ports must also be [free](03-site-lifecycle.md#names-and-ports-in-use).

In `--home`, `--project-dir-name` and `--binary-name`, each part of the path consists of letters, digits, `.`, `_`, `+` and `-`, and starts with a letter, digit or `_`. This excludes `..` and hidden directories such as `.ssh`.

### Private Repositories

`create`, `adopt` and `import` refuse a source that contains a password or token. `deploy`
would store it in files that other users of the server can read. These count as one:

- everything before an `@` in an `https://` address, as in `https://<token>@github.com/...`.
  A user name alone counts too, because it is often a token.
- everything after a `?` in an `https://` address. Git cannot use such an address properly,
  so there is no good reason for one.
- a password in an SSH address, as in `ssh://user:password@host/path`.

`git@github.com:...` and `ssh://git@github.com/...` are fine. They contain only a user name.
`deploy` cannot recognize a token in another place, such as the path.

Use a deploy key instead. It is an SSH key that can only read one repository. Do these steps
with your own account, not as root. First create the key:

```sh
ssh-keygen -t ed25519 -N '' -f ~/.ssh/blog_deploy
cat ~/.ssh/blog_deploy.pub
```

Add the line that `cat` prints at GitHub, under "Deploy keys" in the settings of the
repository. Leave "Allow write access" off. GitHub accepts a key for one repository only, so
create another key for the next one. Then clone the repository with this key. Compare the
fingerprint with the one that GitHub publishes before you answer `yes`:

```sh
git clone -c core.sshCommand='ssh -i ~/.ssh/blog_deploy -o IdentitiesOnly=yes' \
  git@github.com:kris/blog.git ~/Source/blog
```

Now create the site as root, with your clone as a
[local source tree](03-site-lifecycle.md#local-source-trees). `create` makes a new user for
the site, which cannot have a key of its own yet:

```sh
deploy create static blog \
  --hostname www.example.net \
  --source-type local_git \
  --source /home/kris/Source/blog \
  --username blog
```

To publish new commits, run `git -C ~/Source/blog pull` with your own account, then
`deploy update blog` as root.

A site that already exists can have its own key.
[A Token In The Repository Address](06-upgrading-from-1.0.5.md#a-token-in-the-repository-address)
shows how. It also says how to correct a record that contains a token.

## Static

`static` is for a source-backed static web tree served directly by Apache.

Example create:

```sh
deploy create static snackbag \
  --hostname www.snackbag.net \
  --source-type git \
  --source git@github.com:snackbag-net/empty-site.git \
  --username snackbag
```

Generated Apache shape:

```apache
Use StaticVHost www.snackbag.net /home/snackbag/checkout
```

The checkout is the document root, so every file in it is public, with these exceptions:

- Files and directories whose name starts with a dot are refused at any depth. Only
  `/.well-known/` at the top level works, and dotted names inside it are refused too.
- A symbolic link works only if the link and its target have the same owner. `deploy`
  gives the checkout, links included, to the site user, so links to files of other users
  are refused.
- A directory without an `index.html` is refused; its contents are not listed unless you
  allow [directory listings](#directory-listings).

Do not rely on this to hide secrets. Keep passwords and keys out of the repository. A
link from a visible name to a hidden file of the same owner publishes that file.

### Directory Listings

Listings are off by default. For a download site, turn them on with
`--directory-listing`, which `create static` and `adopt static` accept:

```sh
deploy create static downloads \
  --hostname downloads.example.net \
  --source-type git \
  --source https://git.example.net/downloads.git \
  --username downloads \
  --directory-listing
```

Visitors can then browse every directory of the site that has no `index.html`, and find
files that no page links to. Names that start with a dot, including `.well-known`, and
links to files of other users are not listed. A directory with an `index.html` shows that
file.

Generated Apache shape:

```apache
Define listing-downloads.example.net
Use StaticVHost downloads.example.net /home/downloads/checkout
```

The record stores `"directory_listing": true`. Without this field, listings are off.
`deploy show downloads` displays the setting. To change it for an existing site, add or
remove the field in `/etc/projects/<name>`, then run `deploy restart <name>`.

After upgrading `deploy`, run `deploy bootstrap-apache`
[as described for upgrades](06-upgrading-from-1.0.5.md#step-2-hide-private-files)
before you turn listings on. With older macros, the option has no effect, and Apache and
all sites keep working. Macros from version 1.0.5 and earlier list directories on every
static site, whatever the setting.

## Wsgi

`wsgi` is for a Python WSGI application with a deployed checkout and `uv sync`.

Example create:

```sh
deploy create wsgi webauthn \
  --hostname webauthn.example.net \
  --source-type git \
  --source git@github.com:example/webauthn.git \
  --username webauthn
```

Generated Apache shape:

```apache
Use PyApp webauthn.example.net webauthn /home/webauthn/checkout webauthn webauthn
```

Expected project layout:

- `pyproject.toml`
- `uv lock`
- WSGI entrypoint such as `app.wsgi`
- deployed tree readable by Apache

Apache serves `<checkout>/<project name>/static` under `/static`, with the same rules as a
static site, but without an exception for `.well-known`. The application answers every
other address, including hidden names. Apache serves no other file from the checkout.

## Redirect

`redirect` is a pure Apache redirect site. It has no source tree and no user lifecycle.

Example:

```sh
deploy create redirect snackbagnowww \
  --hostname snackbag.net \
  --to-hostname www.snackbag.net
```

Generated Apache shape:

```apache
Use RedirectVHost snackbag.net www.snackbag.net
```

## Proxy

`proxy` forwards all paths to one HTTP or HTTPS backend, including WebSocket upgrades. It requires Apache 2.4.47 or later. Refresh the shared macros with `deploy bootstrap-apache` when upgrading an existing installation.

Example:

```sh
deploy create proxy grafana \
  --hostname grafana.snackbag.net \
  --upstream-port 3000
```

Generated Apache shape:

```apache
Use ProxyVHost grafana.snackbag.net 3000
```

Use `--upstream-host` for a backend on another address. For HTTPS, pass `--upstream-scheme https` and use an upstream host name that matches the certificate. The HTTP Host header and TLS SNI use the upstream name for HTTPS. The public request host is forwarded in `X-Forwarded-Host`. For a private CA or a self-signed backend certificate, pass `--upstream-ca-file /path/to/ca.pem`. HTTPS uses the RPM system CA bundle when that option is omitted. Use `custom` for applications that need path rewrites or multiple upstreams.

## Custom

`custom` stores a normal project record plus a sibling Apache fragment file.

Use it for:

- hand-written Apache vhosts
- odd proxy rules
- sites that do not fit the current typed schema

Example:

```sh
deploy create custom artifacts \
  --hostname artifacts.snackbag.net \
  --config-file ./artifacts.conf
```

This stores:

- `/etc/projects/artifacts`
- `/etc/projects/artifacts.conf`

## Go

`go` is a source-backed Go application managed as a systemd service and exposed through Apache proxying.

Example:

```sh
deploy create go wiki \
  --hostname wiki.snackbag.net \
  --source-type git \
  --source git@github.com:snackbag/wiki.git \
  --username wiki \
  --upstream-port 3001
```

Generated Apache shape:

```apache
Use ProxyVHost wiki.snackbag.net 3001
```

Create also handles:

- Go build
- systemd unit generation
- service enable/start

The service is named `deploy-<name>.service`, here `deploy-wiki.service`. So a site named
`sshd` does not get in the way of the SSH server. Choose another name with
`--service-name`, for example if the project name has more than 121 characters. The record
stores it as `service_name`.

`create` refuses a service name that the system, another project or a service of your own
uses, before it changes anything. It looks at the machine it runs on, also with `--dry-run`
and `--configtest`. [Services Of Go Sites](03-site-lifecycle.md#services-of-go-sites)
explains which services `deploy` touches.

## When To Use Custom Instead Of A Typed Site

Use `custom` when:

- the vhost already exists as a hand-written Apache file
- the site needs complicated path-based proxy rules
- the site needs unusual headers or rewrites
- you want deploy to manage the file without first designing a schema

A hand-written site must protect hidden files itself. Inside its virtual host,
`Use ServeFiles /path/to/document-root` grants access to that directory under the same
rules as a static site.

Examples:

- a complex `openwebui` proxy
- a mixed static and alias-heavy site
- a manual Artifactory vhost

