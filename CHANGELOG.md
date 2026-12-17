# Changelog

What each version of `deploy` changes for you. The newest version comes first.
`deploy version` prints the version that you have.

**Installing a new version is not enough.** Both versions below need a few steps on the
server. [Upgrading From 1.0.5 Or Earlier](docs/06-upgrading-from-1.0.5.md), called "the
upgrade guide" here, explains them.

## 2.0.0 (not released yet)

This version protects your sites from each other and from mistakes. It is a new major
version, because `bootstrap-apache` needs a new option and some scripts must change.

### ⚠️ Incompatible Changes

**For your sites:**

- **Hidden files and addresses**, such as `/.env`, answer 403 on the whole server, also in sites
  that you wrote by hand. Only `/.well-known/` stays open, and `proxy` sites pass on everything.
  You can allow them for [`go` and `wsgi` sites](docs/04-site-types.md#hidden-addresses) and for
  [sites that you wrote by hand](docs/04-site-types.md#hidden-files-in-hand-written-sites).
- **New `go` sites** can write only in their own home and cannot use `sudo`. Existing ones stay
  as they are. See [Limits Of Go Services](docs/04-site-types.md#limits-of-go-services).
- **The status page of Apache** no longer answers other computers, also not those in
  `192.168.0.0/16`. Monitoring needs `bootstrap-apache --additional-ip`, and must use the IP
  address of the server. See [Status Page](docs/01-installation-and-bootstrap.md#status-page).
  `/server-info` is gone.

**For your commands and scripts:**

- **A mistake in Apache's configuration** stops most commands before they change anything, also
  if the mistake is old. Before, Apache was restarted anyway, and all sites went down. Run
  `apachectl configtest` before you upgrade.
- **`bootstrap-apache`** fails until you have given it `--admin-email` once. With `--configtest`,
  it needs the option every time. `--all` looks up the external address only together with `--ip`.
- **`create` and `adopt`** fail if the project exists, or if another site has the host name or
  port. Use `import` to change a project.
- **Passwords and tokens** in repository addresses are refused by `create`, `adopt`, `import` and
  `export`.
- **`export`** fails if a file exists, unless you add `--overwrite`.
- **`delete`** fails if the backup is not possible. Backups are in `/var/backups/deploy`, no longer
  in `/home`.
- **`--json`** prints errors as JSON too. Check the exit status before you read other fields. The
  output of other programs goes to standard error.
- **`create`, `adopt`, `import` and `restart`** can take up to two minutes, because they wait for
  the certificate. If it does not come, they end with status 0 and a warning.
- **Two commands at once** wait for each other, for at most 30 minutes. Only `update` of different
  sites can run at the same time. See
  [Two Commands At Once](docs/03-site-lifecycle.md#two-commands-at-once).
- **Linked files:** if you made a file of Apache or a project record a symbolic link, `deploy`
  replaces the link with a normal file.
- **Root** is needed for all commands that change the server. They stop at once without it.
- **The service** of a new `go` site is named `deploy-<name>.service`.

The upgrade guide has [the details for scripts](docs/06-upgrading-from-1.0.5.md#if-you-run-deploy-from-scripts).

### Do This When You Upgrade From 1.1.0

1. Run `apachectl configtest`. Correct what it names until it prints `Syntax OK`.
2. Run `deploy bootstrap-apache --admin-email you@example.net` with your own address, check
   the configuration and restart Apache. Most of the new protection needs this.
   See [step 2](docs/06-upgrading-from-1.0.5.md#step-2-hide-private-files).
3. Run `deploy restart <name>` once for each `static`, `wsgi` and `go` site.
   See [New Site Files](docs/06-upgrading-from-1.0.5.md#new-site-files).
4. If you ever ran `deploy bootstrap-apache --all`, create the directory for old logs.
   See [Log Files](docs/06-upgrading-from-1.0.5.md#log-files).
5. Run `deploy show projects` and read the warnings. They name projects with a password or
   token in the address of the repository.
   See [A Token In The Repository Address](docs/06-upgrading-from-1.0.5.md#a-token-in-the-repository-address).
6. Move old backups, `/home/*.tgz`, to a private place.
   See [Old Backups Of Deleted Sites](docs/06-upgrading-from-1.0.5.md#old-backups-of-deleted-sites).
7. Check whether a `go` site has the name of a system service, such as `sshd`.
   See [Go Sites Named Like A System Service](docs/06-upgrading-from-1.0.5.md#go-sites-named-like-a-system-service).
8. If you want, [limit your existing `go` sites](docs/06-upgrading-from-1.0.5.md#limit-your-go-sites).

### Security Fixes

- **Backups** of deleted sites could usually be read by every user of the server. Now only
  root can read them.
- **Passwords and tokens** in repository addresses are refused in new projects. For existing
  ones, `deploy` shows `<hidden>` in their place.
- **Services:** a `go` site could replace a service of the system, such as the SSH server. Now
  `deploy` changes only services that it wrote itself.
- **Hidden files**, such as `.env`, are no longer published by sites that you wrote by hand,
  unless you allow it.
- **The status page of Apache** is only for the server itself. Before, sites showed it to other
  computers, together with the whole configuration of Apache, if you had used
  `bootstrap-apache --all`.
- **Links:** a site that somebody broke into could replace its checkout with a link, and so publish
  files of others. Apache now refuses that.
- **New `go` sites** can do less harm if somebody breaks into them.

### Better

- **One bad site does not stop the others.** `deploy` asks Apache about the new configuration
  before it restarts it. If Apache refuses it or does not start, `deploy` puts the old files back
  and says [what you must do](docs/03-site-lifecycle.md#if-apache-refuses-a-change): on the screen,
  at each login, in the system log and by mail to `root`.
- **A new site has its certificate** when `create` ends. Before, `deploy` gave it five seconds,
  which was often too short. If no certificate comes, `deploy`
  [says why](docs/03-site-lifecycle.md#if-the-certificate-does-not-come). Other commands take
  less than a second now instead of six.
- **`delete` does not lose data.** The [backup](docs/03-site-lifecycle.md#backups) contains the
  checkout, and no backup replaces an older one. Without a complete backup, the account and
  its files stay.
- **`create` does not replace another site.** `create`, `adopt` and `import` refuse a
  [name, host name or port that is in use](docs/03-site-lifecycle.md#names-and-ports-in-use).
- **Errors are easier to read.** They say what is wrong and what to do next, without a Python
  traceback. [After A Failed Command](docs/02-testing-and-safe-generation.md#after-a-failed-command)
  helps if a command stopped halfway.
- **Your email address**, and not that of the author of `deploy`, is used for certificates.
- **Log rotation** works after `bootstrap-apache --all`. Before, a missing directory stopped it.
- **`import`** warns if a file turns on directory listings or hidden addresses.
- **`export`** does not overwrite files, and its previews write nothing.

### New Options

| Option | What it does |
|---|---|
| `bootstrap-apache --admin-email` | Sets your [email address](docs/01-installation-and-bootstrap.md#your-email-address). Needed once. |
| `create` and `adopt` with `--allow-dotfiles` | Lets [hidden addresses](docs/04-site-types.md#hidden-addresses) through to a `go` or `wsgi` site. |
| `restart --confine` | Puts the [limits](docs/04-site-types.md#limits-of-go-services) on a `go` site that exists already. |
| `export --overwrite` | Replaces existing files, as before. |

## 1.1.0 (2026-12-17)

**This version closes serious security holes. Upgrade from 1.0.5 or earlier now**, and follow
the [upgrade guide](docs/06-upgrading-from-1.0.5.md). Your sites stay exposed until you have
finished its step 2.

### ⚠️ Incompatible Changes

- **Directory listings are off.** Turn them on for one site with
  [`--directory-listing`](docs/04-site-types.md#directory-listings).
- **Some old project records are refused.** The sites stay online, but you must
  [correct the record](docs/06-upgrading-from-1.0.5.md#step-4-correct-refused-records) before
  `deploy` can manage them.
- **`import` of a `custom` project** shows its Apache configuration and asks first. Scripts need
  `--accept-fragment`.
- **`import` of a `static`, `wsgi` or `go` site** needs an existing account and checkout.
- **Git trees on the same server** are stored with their full path. `import` refuses others.
- **Symbolic links** to files of another user answer 403.
- **Repository addresses** with `http://` or `git://` are refused.

The upgrade guide lists [all differences](docs/06-upgrading-from-1.0.5.md#what-works-differently).

### Security Fixes

- **Private files were public.** Every `static` site published its whole checkout, with the Git
  history and files such as `.env`. Symbolic links could publish files from other places. Treat
  passwords and tokens in these files [as stolen](docs/06-upgrading-from-1.0.5.md#step-3-replace-exposed-secrets).
- **`deploy update` could give root access** to somebody who could push to the repository of a
  site, or had broken into the site. It now works in the checkout as the user of the site.
- **`deploy logs`** could run commands that were hidden in a project record.
- **Project records and imported files** are checked before they are used. `import` and `adopt`
  refuse system accounts such as `root`.
- **Git trees on the same server** no longer share files with the checkout of the site, whose
  user could change them.
- **Repository addresses** must be encrypted. With `http://` or `git://`, others could change the
  code on its way to the server.
