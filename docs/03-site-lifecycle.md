# Site Lifecycle

This page covers the normal operational commands after a project record exists. Commands that
change something need root. [Errors And Exit Status](02-testing-and-safe-generation.md#errors-and-exit-status)
explains what to do if a command fails.

## Invalid Records

A record that is not valid JSON, or breaks the [field rules](04-site-types.md#field-rules), is invalid. `deploy show projects` lists it as `<invalid>` and prints the reason as a warning. Commands on other projects skip it with a warning. Commands on the project itself refuse to run, except `delete`.

Correct the file in `/etc/projects`, or remove the project with `deploy delete <name>`. If the file name itself is not a valid project name, remove the file by hand.

## Records With A Password Or Token

Versions before 2.0.0 accepted source addresses such as `https://<token>@github.com/...`. Such a record still works, and `update` still uses the token. But every command that shows the address prints `<hidden>` instead, also with `--json` and `--verbose`, and in errors. `show`, `start`, `restart` and `update` print a warning on standard error. `deploy show projects` names all affected projects.

The token is still in `/etc/projects/<name>` and in the checkout. While Git runs, it is also in the process list, which every user of the server can see. So [switch it off and use a deploy key](06-upgrading-from-1.0.5.md#a-token-in-the-repository-address).

`create`, `adopt` and `import` refuse such an address. [Private Repositories](04-site-types.md#private-repositories) explains what counts and what to do instead.

## Names And Ports In Use

A new site must not take anything from another one. `create` and `adopt` check this before they change anything, also with `--dry-run` and `--configtest`. The message names the owner and says what to do.

| In use | `create`, `adopt` | `import` |
|---|---|---|
| project name, also of an invalid record | refuse | updates the project |
| host name | refuse | refuses |
| port of a `go` site on this server | refuse for `go` and `proxy` | refuses |
| port of a `proxy` site on this server | refuse for `go`; allow for `proxy`, with a warning | the same |
| account or home directory of another project | `create` refuses, `adopt` allows | allows |
| service of another project | [refuse](#services-of-go-sites) | refuses |

**Host names** are compared without regard to case. A host name is in use if it appears

- in a project record, also in one that is [invalid](#invalid-records)
- in the fragment of a `custom` project
- in a `.conf` file in `/etc/httpd/conf.sites.d`, also one that you wrote by hand. `ServerName`, `ServerAlias` and the first value after `Use <Macro>` count, and so does the name of the file. Comments do not count. `deploy` does not look into files that are included from there, nor into `conf.d`.

A wildcard such as `*.example.net` does not block `www.example.net`, but you get a warning. If both match, Apache serves the one whose file name comes first in the alphabet. The server's own name is free for a site.

**Ports** count if the site runs on this server: for `go` sites, and for `proxy` sites whose upstream is a loopback address, `localhost` or the server's own name. `deploy` does not recognize other addresses of the server. Two `proxy` sites may use one port, because an application can have two names. For a second name of a `go` site, create a `redirect`.

**A site file without a project** is never overwritten by `create` or `adopt`. Somebody wrote it by hand, or it was left behind. Look at it. If you do not need it, or want the new project to replace it, move it away first:

```sh
mv /etc/httpd/conf.sites.d/www.example.net.conf /root/
```

### If `create` Failed

What to do depends on how far it came. Running `create` again tells you:

- `user already exists`: it failed before the site was complete. If the message says that an earlier `create` probably left the account behind, remove the account with the command in the message. Then try again.
- `project <name> exists already`: the site is complete. Run `deploy restart <name>`.

### Sites That Clash Already

Versions up to 1.0.5 did not check this, so two of your sites may share a host name, or two `go` sites a port. Both records keep working, but only one site can be reached. `restart`, `start`, `update` and `import` print a warning. If the host names are equal, they share one Apache file, and the site that you restarted last is served. Give one of them another host name or port, or delete it. `delete` makes sure that the other one is served.

A backup copy of a record, such as `/etc/projects/wiki.bak`, does not count as a clash with `wiki`. Better keep copies elsewhere, because `deploy` treats every file there as a project.

## Certificates Of New Sites

Apache asks Let's Encrypt for one certificate with the names of all sites. It can do so only while it runs, so a new site first has no certificate. `create`, `adopt`, `import` and `restart` wait for it:

1. Restart Apache. If the certificate has all names already, that is all. A restart of an old site takes less than a second.
2. Otherwise wait until the new certificate is ready, at most 90 seconds.
3. Reload Apache, so that it uses the certificate, and check that it does.

`deploy` prints one line when it begins to wait and one at the end, on standard error. Other commands [wait in the meantime](#two-commands-at-once). You can press Ctrl-C: the site stays, and the message has the next step.

`delete` and `start` do not wait. If a name is still missing then, they print a warning.

### If The Certificate Does Not Come

This is a warning. The site is set up, Apache runs, and the exit status is 0. Browsers warn about the new site until it has its certificate. `deploy` stops waiting when Let's Encrypt reports a problem, and shows it:

| The message names | What to do |
|---|---|
| DNS, or a name that does not resolve | Give the site a DNS entry with the address of this server. A new entry can take some hours until everybody sees it. |
| a connection, a timeout, or a wrong answer | Let's Encrypt must reach this server from the internet on port 80. Look at the firewall, at the port forwarding of your router, and at the address in DNS. |
| a rate limit, or too many requests | Wait as long as the message says. More attempts make it worse. |
| an existing replacement order | Let's Encrypt still has an earlier request of this server. This ends by itself, but it can take days. The message has a way around it. |

**One bad name holds up all new sites**, because there is only one certificate. The message names the site. Correct its DNS entry, or delete that site. Old sites keep the old certificate and work.

Apache tries again by itself, but it uses a new certificate only after a reload. So run this when the problem is solved, or after ten minutes:

```sh
deploy restart wiki
```

It asks again at once. Do not repeat it without a change: Let's Encrypt allows only some failed attempts in an hour.

### What A Reload Does To Connections

Visitors do not notice it. New connections get the new certificate. Open ones, such as downloads and WebSockets of `proxy` and `go` sites, go on with the old certificate until they end. A `wsgi` application starts anew: requests that it works on get about three seconds to finish. The restart before it is harder and cuts all connections.

### If Deploy Cannot See The Certificate

`deploy` reads the files of Apache's certificate module in `/var/lib/httpd/md`. If they are elsewhere or look different, it pauses for five seconds and restarts Apache a second time, which often is enough. It does not wait at all if Apache has no such module, or if you set `MDRenewMode manual`.

## If Apache Refuses A Change

One mistake in one file can stop Apache, and with it every site. So `create`, `adopt`, `import`, `restart`, `start`, `delete` and `bootstrap-apache` work like this:

1. Remember each file before it is changed.
2. Write the new files.
3. Ask Apache with `apachectl configtest` whether it accepts the whole configuration. If not, put the old files back. Apache was not stopped, so the other sites stay online.
4. Restart Apache. `bootstrap-apache` leaves this to you, and `start` only starts Apache. Some mistakes show up only now. Then `deploy` puts the old files back and starts Apache again. All sites are offline for some seconds.

The old files are the Apache files, the project record and the fragment. So after you have corrected the mistake, you can run the same command again. `deploy` does not undo other steps:

| Command | What stays after a failure |
|---|---|
| `create` | The new account with its home, and the service of a `go` site. The message has the commands that remove them. `proxy`, `redirect` and `custom` sites leave nothing. |
| `restart`, `start` | The service of a `go` site may have been started or restarted. With `--confine`, it keeps the new limits. |
| `delete` | The whole site is still there. |
| `adopt`, `import`, `bootstrap-apache` | Nothing. |

### The Notice

In both cases, `deploy` fails and ends with a notice such as this one:

```text
ACTION NEEDED for site wiki. The other sites are online.
'deploy restart wiki' was undone, because Apache refuses the new configuration. deploy did not stop or restart Apache.
Line 5 of the site file is line 3 of /etc/projects/wiki.conf.
Apache's error:
  AH00526: Syntax error on line 5 of /etc/httpd/conf.sites.d/wiki.example.net.conf:
  Invalid command 'Typo', perhaps misspelled or defined by a module not included in the server configuration
Next step: correct the mistake that Apache names in /etc/projects/wiki.conf. Then run 'deploy restart wiki' again.
```

Follow the next step. If the notice starts with `ALL SITES ON THIS SERVER ARE DOWN`, do it at once.

The notice also appears

- at the end of every later `deploy` command, on standard error
- at each login, as the message of the day in `/etc/motd.d`. Every user can read it, so it has only the site and the next step.
- in the system log: `journalctl -t deploy`
- in one mail to the local user `root`, if the server has a `sendmail` command. To read it elsewhere, forward the mail of `root`, for example in `/etc/aliases`. `deploy` never mails your `--admin-email`.

Each problem has its own notice, which stays until that problem is solved:

| The notice is about | It goes away when |
|---|---|
| Apache as a whole: it does not start, or [the problem was there before](#if-the-problem-was-there-before) | a `deploy` command has restarted Apache successfully, for any site |
| a change of one site, also one that was killed | `create`, `adopt`, `import`, `restart` or `delete` of this site works. If the site does not exist, as after a failed `create`, any successful restart is enough. |
| `bootstrap-apache` | `bootstrap-apache` works |

`start` counts too, but only if Apache was not running. The last lines of the notice say what it waits for. If you solved the problem by hand, run `deploy restart <name>`, with the site that the notice names.

### If The Problem Was There Before

The message may say that the problem is not from your command. Then another file is wrong, which a person or another program wrote. Apache often still runs, because it read its files before the mistake. But it will not survive the next restart of the server. Apache's error names the file and the line. Correct it until this prints `Syntax OK`:

```sh
apachectl configtest
```

If the site that you are deleting is itself the problem, `deploy delete <name>` works, so this is the quickest way out. If another file is the problem, [`--force`](#force) deletes the site without restarting Apache.

### Interruptions

If you press Ctrl-C or lose the connection before Apache restarts, `deploy` puts the old files back. If it happens during the restart, `deploy` finishes the restart first, which takes some seconds. Then it stops, and the change stays: the site is set up, and you need not repeat the command. The same is true while `deploy` [waits for the certificate](#certificates-of-new-sites), which ends at once. The message says so, and has the next step. `delete` has more steps after the restart, so see [below](#if-delete-stops-halfway).

If `deploy` is killed with `kill -9`, or the server loses power, nothing can be put back. Each file is then either old or new, never half written. After `kill -9` or a restart of the server, the next `deploy` command of root says so.

### Two Commands At Once

Only one command changes the server at a time. Otherwise two new sites could take the same host name, or a `restart` could bring back a site that is being deleted. So `create`, `adopt`, `import`, `restart`, `start`, `delete` and `bootstrap-apache` wait until the other one has finished. This can take minutes, for example while `create` builds a site or `delete` packs a large home directory. The message names the command that is at work:

```text
warning: another deploy command is at work: 'deploy delete blog'. This one waits until that one has finished, for at most 30 minutes. You can press Ctrl-C: nothing was changed yet
```

After 30 minutes, the waiting command gives up with an error. It has changed nothing then, so you can run it again.

- **`update`** only waits for commands about the same site, and only they wait for it. So a slow update of one site does not hold up the others.
- **`import`** shows a fragment and asks its question first. Nobody waits while you read. Afterwards, it checks again whether the site still fits.
- **`stop`** never waits, because you may have to take the server offline at once. A warning says if another command is at work. It may start Apache again, so run `stop` again after it.
- **`show`, `logs`, `export` and previews** never wait, because they change nothing on the server.

If the other command hangs, look at it in its own terminal, or find it with `pgrep -af deploy`. If you end it, read its last message.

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

`export` refuses a record whose source contains a password or token, and writes nothing. [Correct the record first](06-upgrading-from-1.0.5.md#a-token-in-the-repository-address).

Example:

```sh
cd /root
deploy export wiki
```

This produces:

- `/root/wiki`
- `/root/wiki.conf` if `wiki` is a `custom` project

### Existing files

If one of these files exists, `export` stops, names it and writes nothing. To replace the files, add `--overwrite`:

```sh
deploy export wiki --overwrite
```

Symbolic links, directories and everything else that is not a regular file are refused even with `--overwrite`. So you can export into a directory of another user, where a link could lead to a system file. But that user can change the files afterwards, so do not import them from there without reading them.

New files are readable by every user, unless your `umask` forbids it. A replaced file never gets more permissions than it had, and belongs to you afterwards.

If a file cannot be written, for example because the disk is full, the message says whether nothing was exported or which file was already replaced.

### Previews

`--dry-run` writes nothing and names the files. `--configtest <prefix>` writes them below the prefix, at the path of the current directory:

```sh
cd /root
deploy --configtest /root/testconfig export wiki
```

This produces `/root/testconfig/root/wiki`. Both refuse what the real command would refuse, so they also need `--overwrite` if `/root/wiki` exists. They never change `/root/wiki`. Files of an earlier preview below the prefix do not count as existing and are replaced.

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

The account must also be a normal user. `root`, `apache` and every account outside the range `UID_MIN` to `UID_MAX` in `/etc/login.defs` are refused. Without that file the range is 1000 to 60000. `adopt` applies the same rule.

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

### Settings that publish more

A warning names a setting in the file that publishes more than usual: `directory_listing` for a [list of all files](04-site-types.md#directory-listings), or `allow_dotfiles` for [hidden addresses](04-site-types.md#hidden-addresses). The import works all the same. If you do not want the setting, remove it from the file and import again. There is no warning if the project has the same setting already.

### Existing projects

An import cannot change the type of an existing project.

An import cannot take a [host name or port](#names-and-ports-in-use) from another site. Importing an unchanged file again always works.

If the import changes the host name, `deploy` removes the old Apache file and takes the old name out of the TLS configuration. If `deploy` created the account, a warning shows how to correct its comment, which `delete` compares.

The fields `managed_user` and `managed_checkout` in the file are ignored. They decide whether `delete` may remove the account. A new project is never marked as managed. An existing project keeps its values, unless the import changes its account, home or directory. Then it is no longer managed, and a warning says so. `delete` leaves the accounts and their files alone, so remove them by hand if you do not need them.

If the stored record is [invalid](#invalid-records), `import` refuses to replace it and says what to do.

If an import changes the [service](#services-of-go-sites) of a `go` site, a warning names the old and the new one. A file without `service_name` means `<name>.service`.

## Services Of Go Sites

Each `go` site has a systemd service. Its name is the field `service_name` in the record, followed by `.service`. Records from version 1.0.5 and earlier may lack this field. Then the service is `<name>.service`.

`deploy` overwrites and removes only services that it wrote for the same site. It recognizes them by a line in the file in `/etc/systemd/system`:

```ini
# deploy-project: wiki
```

Do not remove this line. Put your own settings into [a separate file](04-site-types.md#loosen-a-limit), because `delete` removes this one with your changes. Files that 1.0.5 wrote have no such line. `deploy` recognizes them if nothing in them, or in the record, was changed.

What each command does depends on whose service it is:

| Service | `create` | `start`, `stop`, `restart`, `update` | `delete` |
|---|---|---|---|
| written by `deploy` for this site | replaces it | work | stops, disables and removes it |
| yours: in `/etc/systemd/system`, but not written by `deploy`, or changed without the line | refuses | work | leaves it alone |
| of another project | refuses | refuse | leaves it alone |
| of the system, also if you replaced or linked it in `/etc` | refuses | refuse | leaves it alone |
| a file that cannot be read, or is masked | refuses | refuse | leaves it alone |
| none | writes it | `systemctl` reports the error | nothing to do |

`adopt` and `import` write no service. They refuse a record in the same cases as `start`, and if another project already uses the service. `logs` only reads, so it works for every service.

A refused command changes nothing. `delete` always removes the rest of the site, and a warning names the service it left alone. One exception: if `deploy` created the account of the site and your service runs as that account, `delete` stops the service, because it cannot remove the account otherwise.

If 1.0.5 replaced a service of the system, `delete` removes only the file of `deploy` and tells you how to start the service of the system again. You can also [give the site its own service](06-upgrading-from-1.0.5.md#go-sites-named-like-a-system-service).

## Restart

`restart <name>` rewrites the project Apache site config, regenerates TLS state, [checks the configuration](#if-apache-refuses-a-change), and restarts Apache. It also works if Apache is not running.

If the certificate lacks a name, `restart` [waits for a new one](#certificates-of-new-sites). So it is also the way to get a certificate that did not come with `create`.

For `go` sites it also restarts the systemd service.

`restart <name> --confine` first gives the service of an older `go` site [the limits that new ones have](04-site-types.md#limits-of-go-services). Only this option changes the file of an existing service. Plain `restart` and `update` never do. `--confine`

- refuses services that `deploy` did not write, and files with settings of your own. It names their lines and changes nothing.
- keeps the old file beside the new one, as `<service>.service.before-confine`.
- checks for five seconds that the service keeps running. If it does not, the command fails and prints how to go back to the old file. A service that ends later is not noticed.

Follow the steps in [Limit Your Go Sites](06-upgrading-from-1.0.5.md#limit-your-go-sites).

Examples:

```sh
deploy restart snackbag
deploy restart wiki
deploy restart wiki --confine
```

Example safe preview:

```sh
deploy --configtest /root/testconfig restart wiki
```

## Start

`start <name>` writes site state, [checks the configuration](#if-apache-refuses-a-change) and starts Apache. If Apache runs already, it does not read the new files. Use `restart` then.

For `go` sites it also starts the service.

Examples:

```sh
deploy start snackbag
deploy start wiki
```

## Stop

`stop <name>` stops Apache, and with it every site on the server. It does not [wait for other commands](#two-commands-at-once). If the configuration has a mistake, a warning says that Apache will not start again until you have corrected it.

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
  - optional [updater](#updater) from `pyproject.toml`
  - open the [permissions](#permissions-of-static-sites) for Apache
- `wsgi`
  - `git reset --hard`
  - `git pull --rebase`
  - `uv sync`
  - optional [updater](#updater) from `pyproject.toml`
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

### Updater

A repository can name one command to run after each pull, for example to build pages:

```toml
[tool.deploy]
updater = ["uv", "run", "python", "-m", "mysite.build"]
```

`create` and `update` read it from the `pyproject.toml` of the commit they just deployed.
It runs in the checkout as the site's user, whatever its name. `update` ignores it for
`go` sites. It must not call `deploy` for its own site, because that would
[wait for the end](#two-commands-at-once) of this `update`. A site without `pyproject.toml` or without an updater is normal.

`deploy` stops if `pyproject.toml` is not valid TOML, is larger than 256 KiB, or is not an
ordinary file that the site's user can read. The message names the project and the line,
but does not show the content. The new commit is already in the checkout then. Correct the
file in the repository and run `deploy update` again. If this happens during `create`, the
account and its home stay behind.
[After A Failed Command](02-testing-and-safe-generation.md#after-a-failed-command) says how to
remove them before you try again.

`--dry-run` and `--configtest` pull nothing, so they cannot know the updater. They show
`<updater named in ...>` instead.

### Permissions Of Static Sites

Apache reads a static site as its own user. So `create` and `update` end by opening the
site for reading: the home gets mode 711, and everything in the checkout becomes readable
for all users. `.git` directories are left out.

The site's user makes these changes, so they cannot reach files of others. If such a file
or directory in the checkout is closed, `deploy` prints a warning with its path and goes
on. Visitors get an error for it. Look at the file first, as it may be private for a good
reason. To publish it, commit it to the site's repository.

### Local Source Trees

With `--source-type local_git`, the source is a Git repository on the same server.
The site's user needs no access to it:

- `deploy` packs all branches and tags of the source into one file, a Git bundle. It
  does so as the owner of the source and changes nothing there.
- The site's user clones or pulls from the bundle. Only root and that user's group can
  read it. It is in a private directory below `/var/tmp` and is removed afterwards.
- The checkout follows the branch that was checked out in the source at `create`.

`create` and `adopt` store the full path of the source, so `update` works from any
directory. `import` needs the full path in its file. If `update` warns that an older
record has a short path such as `../mysite`, write the full path into `source` in
`/etc/projects/<name>`.

The source needs at least one commit, a checked-out branch for `create`, and its full
history. Commit your changes, because `deploy` publishes only what is committed.

Versions up to 1.0.5 worked differently and left traces in checkouts and sources.
[Upgrading From 1.0.5 Or Earlier](06-upgrading-from-1.0.5.md) explains how to repair them.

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

On Fedora, only root may read these files. As another user, you get a warning and no lines from
them.

Examples:

```sh
deploy logs snackbag
deploy logs webauthn
deploy logs wiki
```

## Delete

`delete <name>` removes deploy metadata and Apache site config, regenerates TLS state, and restarts Apache.

If `deploy` created the account of the site, `delete` also

- saves the home directory in a [backup](#backups), **including the checkout**
- removes the Unix user and the home directory

It removes nothing before the backup is complete. It leaves the account and its files alone, with a warning, if

- another project uses the same account or home, or has its home inside this one
- another account has the same home or one inside it
- the comment of the account no longer names the site
- you adopted or imported the site. Then the warning shows [commands that do the same by hand](05-adopting-legacy-sites.md#delete-behavior-for-adopted-sites).

If another project has the same host name, `delete` writes the Apache file of that project instead of removing the name. See [Sites That Clash Already](#sites-that-clash-already).

Examples:

```sh
deploy delete snackbag
deploy delete wiki
```

If the record is [invalid](#invalid-records), `delete` removes the record and its fragment. It removes the Apache site file only if the record has a valid hostname. If another project uses the same one, that project is served instead. It does not touch the account, home directory or service, and says so in a warning.

For `go` sites, `delete` also removes the service and its `.before-confine` file, [if `deploy` wrote it](#services-of-go-sites).

### The Order Of The Steps

1. Check that the backup is possible. If not, nothing is changed.
2. Remove the site from Apache, [check the configuration](#if-apache-refuses-a-change) and restart Apache. If this fails, the site comes back and nothing is deleted. Stop the service of a `go` site.
3. Wait up to 20 seconds until no program of the site's user runs. Otherwise it could change files during the backup.
4. Write the backup and read it back.
5. Remove the service, the account with its home, and at last the project record.

### If Delete Stops Halfway

If step 3, 4 or 5 fails, or you press Ctrl-C, `delete` stops. The site is offline then. The message says what is still there and what to do:

- **Up to step 4**, all data is still there. Run `deploy delete <name>` again, or bring the site back with `deploy restart <name>`.
- **In step 5**, the backup is complete, and the service or files of the account may be gone. Run `deploy delete <name>` again to finish.

A repeated `delete` makes another backup of what is there then. So keep the first one until you have looked into both.

The usual reasons for a failed backup:

| Message | What to do |
|---|---|
| `No space left on device` | Make room, or link `/var/backups/deploy` to a directory on a larger disk. Only root may be able to change that directory and those above it. |
| `programs of ... still run` | Somebody is logged in, or a job runs. Look with `ps -u <user>`, then use the commands in the message. |
| `file changed as we read it` | Something still writes to the home. Stop it. |
| `... is mounted inside the home directory` | Unmount it. `userdel` would delete the files on it. |

A home outside `/home`, from `--home`, is in the backup but is not removed. A warning shows the command for it. Remove it soon if you do not need it, because a later account could get the same user ID and then owns these files.

### Links In The Home

A symbolic link in the home is saved as a link. `delete` neither saves nor removes what it leads to. Otherwise somebody who broke into the site could make a link to the data of another site, and you would remove that data.

If the checkout is such a link, or a directory above it in the home, a warning names the link and its target. If you made the link yourself, save and remove the target by hand. If not, leave the target alone.

A link that only root can have made is different. If you linked `/home/blog` to `/data/blog`, the backup has both, and a warning shows the command that removes `/data/blog`.

### Force

```sh
deploy delete --force broken-site
```

`--force` continues after errors and reports them as warnings. **It never removes files without a backup.** If the backup fails, the account and its home stay, also with `--force`. The project record is gone then, so the warning shows the commands that finish the work by hand.

If Apache has a problem that was there before, `--force` removes the site from the configuration but leaves Apache alone. A running Apache knows the site until you have corrected the problem and restarted it. If Apache works now and would not work without the site, `delete` stops and puts everything back, also with `--force`.

### Backups

The backup of a site with the user `blog` is a file such as

```text
/var/backups/deploy/blog-2026-12-17T101502Z.tar.gz
```

The time is in UTC. In the JSON output, the path is `backup_archive`. Previews show the name for the time of the preview.

The file contains the home with the checkout, the mailbox in `/var/spool/mail` if it is not empty, and the project record. Files of other users in the home are included. Symbolic links are saved as links. Sockets are left out, because they hold no data. It does not contain cron jobs, Apache logs, or the service file of a `go` site.

**A backup contains the secrets of the site**, such as passwords in `.env` and SSH keys. Only root can read it. Keep it that way if you copy it. `deploy` never deletes or replaces a backup. When you are sure that you do not need one any more, remove it yourself. A file that ends in `.partial` is left from a run that was killed. It is incomplete, so you can remove it.

To see what is inside:

```sh
ls -l /var/backups/deploy
tar -tvzf /var/backups/deploy/blog-2026-12-17T101502Z.tar.gz
```

### Restore A Site

First look at the old project record. It has the values for the next step:

```sh
tar -xzOf /var/backups/deploy/blog-2026-12-17T101502Z.tar.gz etc/projects/blog
```

Create the site again with the same user name. Do this before you unpack the backup, because the files need their owner:

```sh
deploy create static blog --hostname www.example.net \
  --source-type git --source git@github.com:example/blog.git --username blog
```

Unpack the backup into a private directory:

```sh
mkdir -m 0700 /root/restore
tar -C /root/restore -xpzf /var/backups/deploy/blog-2026-12-17T101502Z.tar.gz
```

This shows what the new site lacks, such as uploads, databases and `.env`:

```sh
diff -rq --no-dereference -x .git /root/restore/home/blog /home/blog | grep '^Only in /root'
```

Copy what you need, here a directory `uploads`. The files keep their owner:

```sh
cp -a --no-preserve=context /root/restore/home/blog/checkout/uploads /home/blog/checkout/
```

For a `go` site, stop the service before you copy a database, and start it afterwards. When the site works, remove the copy with your secrets:

```sh
rm -rf /root/restore
```

If somebody broke into the site, do not copy programs, SSH keys or hidden files such as `.bashrc` from the backup.
