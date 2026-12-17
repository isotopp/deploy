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
| `--upstream-port` | 1 to 65535. A `go` site needs [1024 or higher](#limits-of-go-services). |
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
Define check-links-www.snackbag.net /home/snackbag
Use StaticVHost www.snackbag.net /home/snackbag/checkout
```

The checkout is the document root, so every file in it is public, with these exceptions:

- Files and directories whose name starts with a dot are refused at any depth. Only
  `/.well-known/` at the top level works, and dotted names inside it are refused too.
- A symbolic link works only if the link and its target have the same owner. `deploy`
  gives the checkout, links included, to the site user, so links to files of other users
  are refused. This is also true for
  [links on the way to the checkout](#links-on-the-way-to-the-checkout).
- A directory without an `index.html` is refused; its contents are not listed unless you
  allow [directory listings](#directory-listings).

Do not rely on this to hide secrets. Keep passwords and keys out of the repository.
**A link with a normal name to a hidden file of the same owner publishes that file.** If
`settings.txt` is a link to `.env`, visitors can read your `.env` at `/settings.txt`.

### Links On The Way To The Checkout

Somebody who broke into a site can replace its checkout, or a directory above it in the home,
with a symbolic link. So Apache checks these links like those inside the checkout: the link and
its target must have the same owner. Otherwise the whole site answers 403. This also applies to
the static files and `app.wsgi` of `wsgi` sites.

The line `Define check-links-<hostname>` in the site file names the first directory that others
than root can change. This is normally the home. Links above it are not checked, because only
root can make them. So `/home/blog` itself may be a link to `/data/blog` on a larger disk.

If **you** made a link inside the home as root, for example from `/home/blog/checkout` to
`/data/blog`, give the link to the owner of the target. `-h` changes the link itself:

```sh
chown -h blog:blog /home/blog/checkout
```

Do this only if you know that you made the link. `ls -l /home/blog` shows where it leads. If you
do not know it, somebody may have broken into the site.

`deploy delete` does not follow such links either. See
[Delete](03-site-lifecycle.md#links-in-the-home).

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
Define check-links-downloads.example.net /home/downloads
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
Define check-links-webauthn.example.net /home/webauthn
Use PyApp webauthn.example.net webauthn /home/webauthn/checkout webauthn webauthn
```

Expected project layout:

- `pyproject.toml`
- `uv lock`
- WSGI entrypoint such as `app.wsgi`
- deployed tree readable by Apache

Apache serves `<checkout>/<project name>/static` under `/static`, with the same rules as a
static site, but without an exception for `.well-known`. The application answers every
other address, except [hidden ones](#hidden-addresses). Apache serves no other file from the
checkout.

### Hidden Addresses

A `wsgi` or `go` application runs in its checkout, next to `.git` and perhaps `.env`. A
mistake in its code could publish them. So from version 2.0.0 on, Apache answers 403 to
every address with a part that starts with a dot, such as `/.env` or `/docs/.git/config`,
and the application never sees the request. Two things still reach it:

- `/.well-known/` at the top level, but not dotted names inside it
- dots elsewhere, as in `/page.html` or `/search?file=.env`

If the application needs such addresses, give `create` or `adopt` the option
`--allow-dotfiles`:

```sh
deploy create wsgi files \
  --hostname files.example.net \
  --source-type git \
  --source https://git.example.net/files.git \
  --username files \
  --allow-dotfiles
```

Then the application gets all addresses and has to protect its own files. The option does
not open `/static` of a `wsgi` site: Apache serves that from the checkout and still refuses
hidden names there.

The record stores `"allow_dotfiles": true`. Without this field, hidden addresses are
refused. `deploy show files` displays the setting. To change it for an existing site, add or
remove the field in `/etc/projects/<name>`, then run `deploy restart <name>`.

The rule is in the shared macros. After upgrading `deploy`, follow
[step 2 of the upgrade](06-upgrading-from-1.0.5.md#step-2-hide-private-files), which also
says what to do for `go` sites. With older macros, sites work as before, but hidden addresses
reach the application.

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

The backend gets every address unchanged, including those with names that start with a dot.
It has to protect its own files.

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
Define refuse-dotfiles-wiki.snackbag.net
Use ProxyVHost wiki.snackbag.net 3001
```

Apache refuses [hidden addresses](#hidden-addresses), unless you add `--allow-dotfiles`.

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

### Limits Of Go Services

systemd limits what the service of a `go` site can do. If somebody breaks into the
application, they do not get much further. For the application this means:

- **It can write only in its home**, which includes the checkout. `/tmp`, `/var/tmp` and
  `/dev/shm` are its own. Others do not see the files there, and they are deleted when the
  service stops. So keep databases in the home.
- **It sees no other directory below `/home`**, and nothing in `/root`. `HOME` is the home in
  the record.
- **It cannot get more rights.** `sudo`, and programs like `sendmail` that work with the rights
  of another account, fail. Send mail over SMTP instead, for example to port 25 of this server.
- **It cannot open a port below 1024.** The application listens on the port that you gave as
  `--upstream-port`, so use 1024 or higher. Apache provides 80 and 443.

The network, DNS, certificates, time zones, sockets of other services such as a database in
`/run`, and other programs on the server work as usual.

Homes of other sites outside `/home`, such as `/srv/shop`, stay visible. The application can
read there what the file permissions allow, but it cannot write.
[Hide such a home](#loosen-a-limit) if it contains anything private.

The whole file, for a site `wiki` with the home `/home/wiki`:

```ini
# Written by deploy. The next line tells deploy that this file is its own.
# deploy-project: wiki
[Unit]
Description=wiki.snackbag.net Go service
After=network.target

[Service]
Type=simple
User=wiki
Group=wiki
WorkingDirectory=/home/wiki/checkout
ExecStart=/home/wiki/checkout/wiki
Restart=always
RestartSec=5
Environment=HOME=/home/wiki
BindPaths=/home/wiki
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectSystem=strict
ProtectHome=tmpfs
PrivateTmp=yes
TemporaryFileSystem=/dev/shm:mode=1777
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
ProtectKernelLogs=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK

[Install]
WantedBy=multi-user.target
```

`man systemd.exec` explains each setting. Services from earlier versions get these limits only
[when you ask for it](06-upgrading-from-1.0.5.md#limit-your-go-sites).

### Loosen A Limit

If an application needs more, add only that. Do not change the file of `deploy`. This opens an
editor for a file of your own, which systemd reads in addition:

```sh
systemctl edit deploy-wiki.service
```

Write the settings between the comments at the top, below a line `[Service]`. For example:

```ini
[Service]
ReadWritePaths=/srv/photos
```

| The application needs | Setting |
|---|---|
| to write in a directory outside `/home` | `ReadWritePaths=/srv/photos` |
| to read a directory below `/home` | `BindReadOnlyPaths=/home/kris/photos` |
| to write in a directory below `/home` | `BindPaths=/home/kris/photos` |
| an environment variable | `Environment=NAME=value` |
| not to see the home of another site | `InaccessiblePaths=-/srv/shop` |

The file permissions still apply: the user of the site must also be allowed to read or write
there. If a directory may be missing, write a `-` before its path. Otherwise the service does
not start without it. Then restart the site and look at the service:

```sh
deploy restart wiki
systemctl status deploy-wiki.service
```

If it does not run, `journalctl -u deploy-wiki.service -n 50` shows why. "Read-only file
system" means that the application wanted to write outside its home.

`deploy` keeps your file in `/etc/systemd/system/deploy-wiki.service.d` and does not change it.
`deploy delete` leaves it behind too, and `create` then refuses the name. Remove the directory
when you no longer need it.

## When To Use Custom Instead Of A Typed Site

Use `custom` when:

- the vhost already exists as a hand-written Apache file
- the site needs complicated path-based proxy rules
- the site needs unusual headers or rewrites
- you want deploy to manage the file without first designing a schema

A `custom` project can contain anything, so read [Hidden Files In Hand-Written
Sites](#hidden-files-in-hand-written-sites) before you publish a directory with one.

Examples:

- a complex `openwebui` proxy
- a mixed static and alias-heavy site
- a manual Artifactory vhost

## Hidden Files In Hand-Written Sites

This section is about Apache configuration that you wrote yourself: in a `custom` project,
in a file of your own, or the default site in `/var/www/html`.

**Versions before 2.0.0 do not protect hidden files in these sites.** `deploy version` shows
which one you have. With 1.1.0, add `Use ServeFiles`, described below, or make sure that the
directory contains nothing private.

From version 2.0.0 on, Apache refuses hidden files on the whole server, as soon as you have
run `deploy bootstrap-apache` and restarted Apache:

- Files whose name starts with a dot, and everything in directories whose name starts with
  a dot, answer 403. Rules such as `Require all granted` do not change that, and neither do
  `.htaccess` files.
- `/.well-known/` at the top level works, but not hidden names inside it.
- A document root may be below a hidden directory, such as `/home/kris/.sites/www`. Only
  names below the document root count. For an `Alias`, the whole path counts: one that leads
  to `/home/kris/.photos` answers 403 until you allow it as shown below.
- The rule is about files. Requests that Apache passes to another server with `ProxyPass`,
  or to an application, are not affected.
- A link with a normal name to a hidden file is still served.

In any version since 1.1.0, `Use ServeFiles /path/to/document-root` inside the virtual host
grants access to a directory under the same rules as a static site. It also refuses links to
files of other users, and directory listings. We recommend it for every directory that you
publish.

To publish one hidden name anyway, allow it with an `<If>` section inside the virtual host.
This site publishes the file `/.config.json` and the directory `/.downloads/`:

```apache
<VirtualHost *:443>
    ServerName www.example.net
    SSLEngine On
    DocumentRoot /var/www/www.example.net
    Use ServeFiles /var/www/www.example.net

    <If "%{REQUEST_URI} == '/.config.json' || %{REQUEST_URI} =~ m#^/\.downloads/#">
        Require all granted
    </If>
</VirtualHost>
```

It must be an `<If>` section. Apache ignores the permission in a `<Directory>`, `<Files>` or
`<Location>` section here. Name exactly what you want to publish. An `<If>` section with
`Require all granted` and a wider condition opens hidden files as well, also one that you
wrote earlier for another purpose.
