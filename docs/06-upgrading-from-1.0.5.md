# Upgrading From 1.0.5 Or Earlier

Version 1.1.0 closes serious security holes. **Installing it is not enough.** Your sites
stay exposed until you have also finished step 2.

Do steps 1 and 2 now. They take a few minutes. Then work through the rest in order. Until
you have finished step 1, do not run `deploy update`.

Run all commands as root. The examples use a site `blog` with the address
`www.example.net`, the Unix user `blog` and the checkout `/home/blog/checkout`. Replace
these with your own values.

If you already think that somebody broke into the server, read
[step 7](#step-7-check-whether-somebody-became-root) first.

## What Was Wrong

| Problem | Who is affected |
|---|---|
| Apache served every file in a site's checkout. Anybody could download the Git history (`.git`), files such as `.env`, and any password or token in them. | Every `static` site. For `wsgi` sites, only hidden files in the `static` directory. |
| `deploy update` trusted the site's files too much. Somebody who could push to the site's repository, or had broken into the site, could become root. | `static` and `wsgi` sites, and every site made from a Git tree on the same server (`"source_type": "local_git"`). The risk is highest if people you do not fully trust could push. |
| Files in your own source repository could end up belonging to the site's user, who could then change them. | Sites made from a Git tree on the same server. |
| Project records and imported files were hardly checked. | Everybody who imported a file from somebody else. |

`proxy` and `redirect` projects do not have the first three problems. If a `custom` project
serves files, [look at its fragment](#sites-with-their-own-apache-configuration).

This command shows the type and source of each project:

```sh
grep -E '"(type|source_type|source|github)":' /etc/projects/*
```

## Step 1: Install The New Version

```sh
cd ~/Source/deploy
git pull
uv tool install --reinstall .
deploy version
```

The last command must print `1.1.0` or a higher version. If it prints something else,
`deploy` was installed in another way or for another user. `command -v deploy` shows which one you are running.
If Git complains about "dubious ownership", another user owns the directory. Run `git pull`
as that user.

## Step 2: Hide Private Files

The rules for Apache are in a file that `deploy` writes only when you ask for it. First
look at what will change.

From version 2.0.0 on, `deploy` needs your email address here once. Write your real address
instead of `you@example.net` in all commands. Version 1.1.0 does not know this option: leave
out `--admin-email you@example.net` there.

```sh
deploy --configtest /root/upgrade bootstrap-apache --admin-email you@example.net
diff -u /etc/httpd/conf.d/macros.conf /root/upgrade/etc/httpd/conf.d/macros.conf
```

Lines with `-` go away and lines with `+` are new. If you see lines with `-` that you
wrote yourself, save them. `deploy` replaces the whole file.

The command also prints a link to the terms of Let's Encrypt, which issues your
certificates. By running it without `--configtest`, you accept them.
[Your Email Address](01-installation-and-bootstrap.md#your-email-address) explains both.
Then apply the change:

```sh
deploy bootstrap-apache --admin-email you@example.net
apachectl configtest
```

Do not use `--all` here. It would replace your whole Apache configuration.

`apachectl configtest` must print `Syntax OK`. If it reports an error, do not restart.
Apache keeps running with the old rules until you have corrected the line that it names.
If it prints `Syntax OK`, restart Apache:

```sh
systemctl restart httpd
```

Now check each static site:

```sh
curl -sI https://www.example.net/.git/config
curl -sI https://www.example.net/.env
curl -sI https://www.example.net/
```

The first line of the answer must contain `403` for the first two, also if the site has no
such file. The last one must work as before. Some other addresses may now answer 403 too,
such as directory listings. [What Works Differently](#what-works-differently) explains why.

### Replace The Old Address

Earlier versions wrote the address of the author of `deploy` into `macros.conf`. Version
2.0.0 replaces it. If you ever used `deploy bootstrap-apache --all`, that address is also in
`httpd.conf`, and your certificates were requested with it. Version 2.0.0 gives Let's
Encrypt your address instead, but does not change `httpd.conf`, because you may have edited
that file. It prints a warning. This command shows the line:

```sh
grep -n '^ServerAdmin' /etc/httpd/conf/httpd.conf
```

If the address is not yours, and not `root@localhost`, replace it:

```sh
sed -i 's/^ServerAdmin .*/ServerAdmin you@example.net/' /etc/httpd/conf/httpd.conf
apachectl configtest
systemctl restart httpd
```

### Status Page

If you ever used `deploy bootstrap-apache --all`, every site shows Apache's status page at
`/server-status`, and the whole configuration at `/server-info`, to some computers: to this
server, its external IP address, all addresses that start with `192.168.`, and those that you
added. From version 2.0.0 on, the steps above close both pages. Only the server itself can
still see the status page:

```sh
curl -k https://localhost/server-status
```

The old lines stay in `httpd.conf`, and a warning says so. They can no longer show a page, but
they still refuse visitors if an application has its own address `/server-status` or
`/server-info`. This removes them:

```sh
deploy bootstrap-apache --additional-ip 127.0.0.1
apachectl configtest
systemctl restart httpd
```

If other computers need the page, name their addresses instead of `127.0.0.1`, for example
`192.168.0.0/16` for the addresses that were allowed before. They have to use the IP address of
the server, not a name. [Status Page](01-installation-and-bootstrap.md#status-page) explains it.

If `deploy` does not recognize the lines because you have edited them, it changes nothing and
says what to write.

### New Site Files

From version 2.0.0 on, each `static`, `wsgi` and `go` site also needs a new site file. Until
then, two protections are missing:

- **`static` and `wsgi` sites:** somebody who broke into a site could replace its checkout with
  a symbolic link to a directory of somebody else. If Apache can read that directory, it would
  publish the files. The new site file prevents this.
- **`go` sites:** Apache refuses addresses such as `/.env`, because the application runs next to
  these files. For `wsgi` sites, the steps above already did this. If an application needs hidden
  addresses, [allow them](04-site-types.md#hidden-addresses) for this site.

Skip this with version 1.1.0. This command lists the records of these sites:

```sh
grep -lE '"type": "(static|wsgi|go)_site"' /etc/projects/*
```

Run this once for each of them, here with a site `wiki`. It restarts Apache, and the service of
a `go` site:

```sh
deploy restart wiki
```

`deploy update` does not do this. Until you run the command, the site works as before.

If a `static` or `wsgi` site answers 403 to everything after this, look for a symbolic link in
its home. [Links On The Way To The Checkout](04-site-types.md#links-on-the-way-to-the-checkout)
says what to do.

### Log Files

Skip this if you never used `deploy bootstrap-apache --all`. Up to version 1.1.0, that command
told the program `logrotate` to put old logs of Apache into a directory that did not exist. Then
`logrotate` does nothing, and the logs grow until the disk is full. Create the directory once:

```sh
mkdir -p -m 0700 /var/log/httpd/OLD
```

The logs are then rotated every night and kept for 30 days. To check it, run
`logrotate --debug /etc/logrotate.d/httpd`. This changes nothing, and must not print `error:`.

### Sites With Their Own Apache Configuration

This is about Apache configuration that you wrote yourself, in a `custom` project or in a
file of your own, and about `/var/www/html`.

**Version 2.0.0 and later** refuse hidden files there as well, after the steps above. Check
these sites with the `curl` commands above. If a site has to publish a name that starts with
a dot, [allow that name](04-site-types.md#hidden-files-in-hand-written-sites).

**Version 1.1.0** does not protect them. If such a site serves files from a directory, add
`Use ServeFiles /path/to/document-root` to its virtual host, or make sure that there is
nothing private in that directory.

## Step 3: Replace Exposed Secrets

Hiding a file does not help if somebody has already copied it. Scanners look for `.git`
and `.env` all the time. So treat every secret that a static site published as stolen.

This command shows requests that got such a file:

```sh
zgrep -hE '/[.](git|env)[^"]*" 200 ' $(find /var/log/httpd -name 'access*')
```

Any line means that somebody downloaded something. No line proves nothing, because old
logs are deleted and an address can be written in other ways.

Make a list of the passwords, tokens and keys that were

- in the repository, **including every old commit**. Deleting a file from Git does not
  delete it from the history.
- in files in the checkout, such as `.env`, also if Git does not know them
- in the address of the repository, as in `https://<token>@github.com/...`

For each one, create a new secret where it came from, put it in place, and switch the old
one off. If the repository itself was private, its whole contents may be known now.

### A Token In The Repository Address

From version 2.0.0, `deploy show projects` prints a warning for each project whose record
contains a password or token. The sites keep working, and `deploy` shows `<hidden>` instead
of the token. But the token is still in two files, where other users of the server may be able
to read it. `deploy export` refuses such a project until you have corrected it.

Switch the token off at GitHub. Until you have finished the steps below, `deploy update` fails.

Give the server a deploy key, which can only read this one repository. Create it as the
site's user:

```sh
sudo -H -u blog ssh-keygen -t ed25519 -N '' -f /home/blog/.ssh/id_ed25519
cat /home/blog/.ssh/id_ed25519.pub
```

Add the line that `cat` prints at GitHub, under "Deploy keys" in the settings of the
repository. Leave "Allow write access" off. Connect once, and compare the fingerprint with
the one that GitHub publishes before you answer `yes`:

```sh
sudo -H -u blog ssh -T git@github.com
```

Then write the new address, without a token, in two places: as `source` in
`/etc/projects/blog`, and in the checkout:

```sh
sudo -H -u blog git -C /home/blog/checkout remote set-url origin git@github.com:kris/blog.git
```

Check that it works. There must be no more warning about a password or token:

```sh
deploy update blog
```

For a new site, do not put a token into the address at all. Version 2.0.0 refuses it in
`create`, `adopt` and `import`. [Private Repositories](04-site-types.md#private-repositories)
shows what to do instead.

### Old Backups Of Deleted Sites

Before version 2.0.0, `deploy delete` saved the home directory of a site as `/home/<user>.tgz`.
Usually every user of the server could read this file, with the passwords and SSH keys in it.
**It does not contain the checkout.** This lists the files:

```sh
ls -l /home/*.tgz
```

If `ls` finds nothing, there is nothing to do. A site with a home elsewhere, such as
`/srv/blog`, has its file beside that home, such as `/srv/blog.tgz`. Move the files to a place
that only root can open:

```sh
install -d -m 0700 /var/backups/deploy
chmod 600 /home/*.tgz
mv -n /home/*.tgz /var/backups/deploy/
```

If the list showed `-rw-r--r--` and other people have accounts on the server, or a site was
broken into, replace the secrets in these files too. Remove the files that you no longer need.

## Step 4: Correct Refused Records

The new version checks every project record and refuses some that 1.0.5 accepted. Their
sites stay online, but `deploy` cannot manage them until you correct the record.

```sh
deploy show projects
```

Each refused record has the type `<invalid>`. Below the list, a warning names the field and
says what is allowed. If no project is `<invalid>`, go on with step 5. For a warning about a
password or token, see [step 3](#a-token-in-the-repository-address). Otherwise edit the file
`/etc/projects/<name>`:

| What is refused | What to do |
|---|---|
| A source with `http://` or `git://`. Others could change the code on its way to you. | Use the `https://` or SSH address. |
| A source with `file://` | Write the plain path, such as `/srv/blog`, and set `source_type` to `local_git`. |
| A `to_hostname` with a port or a path | Write the host name only. For anything else, use a `custom` project. |
| A host name that is an IP address, or has an underscore, a wildcard or a dot at the end | Use a normal host name, see below. For a wildcard, create one project for each name. |
| A `project_dir` of `.` or with a part that starts with a dot | Create the site again, see below. |
| A project name, user, home or directory with other characters, such as spaces, `@` or accents | Create the site again, see below. |
| A home in a system directory, such as `/etc` | Create the site again, see below. |

The [field rules](04-site-types.md#field-rules) have all details.

If you changed a source, change it in the checkout too, as in
[step 3](#a-token-in-the-repository-address), with the new `source` at the end.

If you change the host name of a project, remove its old Apache file, such as
`/etc/httpd/conf.sites.d/my_site.example.net.conf`. If `deploy` created the account, update
its comment too. `deploy delete` compares it before it removes an account:

```sh
usermod -c 'Website owner www.example.net' blog
```

For a `go` site, also [mark its service](#go-sites-whose-service-file-was-changed).

### Sources Without A Full Path

A Git tree on this server should be named by its full path, such as
`/home/kris/Source/blog`. Version 1.0.5 also stored paths such as `../blog` or `~/blog`.
They lead somewhere else if you run `deploy` from another directory or as another user.
`deploy` still accepts such a record, so check the projects that `deploy show projects`
lists:

```sh
grep '"source":' /etc/projects/*
```

A path must start with `/`. Addresses such as `https://...` and `git@github.com:...` are
fine. Where a path does not start with `/`, write the full path into `"source"` in
`/etc/projects/<name>`. The checkout remembers which path was used before:

```sh
sudo -H -u blog git -C /home/blog/checkout remote get-url origin
```

Do this before you update the site. `deploy update` still works with an old path, but it
prints a warning with the path that it uses, and the checkout then remembers that one.

### Apply The Corrections

When `deploy show projects` prints no more warnings, apply each changed record. This also
restarts Apache:

```sh
deploy restart shortlink
```

To create a site again, remove the project with `deploy delete <name>` and run
`deploy create` with a new user name. The site is offline in between. Deleting a refused
record leaves the old account and its files alone. Remove them yourself when the new site
works and you need nothing from them.

### Go Sites Named Like A System Service

Up to 1.0.5, the service of a `go` site had the name of the site. A site named `sshd`
replaced the SSH server of the system. This lists your `go` sites:

```sh
grep -lE '"type": *"go_site"' /etc/projects/*
```

Look for a system service with the same name, and do this for each site. If there is
none, `ls` says "No such file or directory", and there is nothing to do:

```sh
ls /usr/lib/systemd/system/sshd.service
```

If there is one, `deploy` refuses to start, stop, restart or update the site, because it
could hit the wrong service. The site itself keeps running. Give it a service of its own.
**Keep a second root shell open until you have checked that you can still log in.** The
example is a site `sshd`:

```sh
mv /etc/systemd/system/sshd.service /etc/systemd/system/deploy-sshd.service
systemctl daemon-reload
systemctl restart sshd.service
systemctl enable --now deploy-sshd.service
```

The third command starts the service of the system again. If you do not want that service,
run `systemctl disable --now` with its name instead. Then add this line to
`/etc/projects/sshd`, after the first `{`:

```json
  "service_name": "deploy-sshd",
```

Check the result:

```sh
deploy restart sshd
```

### Go Sites Whose Service File Was Changed

`deploy delete` removes the service of a `go` site only if `deploy` wrote its file. It
recognizes files from 1.0.5 by their content. If you changed the file in
`/etc/systemd/system`, or the host name, user or directories in the record, `delete` leaves
the service alone and says how to remove it. Everything else works as before. If the file
serves only this site, you can mark it as the file of `deploy`. For a site `wiki`:

```sh
sed -i '1i # deploy-project: wiki' /etc/systemd/system/wiki.service
```

Do not mark a service that another program or site needs.

## Step 5: Check Your Own Repositories

Skip this step if no site has a Git tree on this server as its source. Otherwise do it once
for each of these trees. The example belongs to the user `kris`. Earlier versions could give
some of its Git files to the site's user. For a bare repository, leave out `/.git`.

```sh
find /home/kris/Source/blog/.git ! -user kris
```

If this prints nothing, no file has to be given back. Otherwise take the files back:

```sh
chown -R kris:kris /home/kris/Source/blog/.git
```

Run `find` again. It must print nothing now. In both cases, let Git check that no file was
damaged or changed:

```sh
sudo -u kris git -C /home/kris/Source/blog fsck
```

Lines that start with `dangling` are harmless. If Git reports an error or something
`missing` or `corrupt`, do not deploy from this repository any more. Replace it with a good
copy, for example from GitHub or from your own computer.

## Step 6: Update Your Sites

Update each `static`, `wsgi` and `go` site once:

```sh
deploy update blog
```

This delivers new commits as usual. It also cleans up in the checkout:

- If the source is a Git tree on this server, files that belong to root are given to the
  site's user. Private files, which only root can read, stay as they are, and a warning
  names them.
- `deploy` used to tell root's Git to trust the checkout. That setting is removed.

Sites that were deleted earlier can leave such a setting behind. This shows what is left:

```sh
git config --global --get-all safe.directory
```

`deploy` keeps the entries for your own repositories. If there is one for the checkout of a
site that no longer exists, remove it:

```sh
git config --global --fixed-value --unset-all safe.directory /home/oldsite/checkout
```

If `update` refuses a Git tree on this server, see
[What Works Differently](#what-works-differently).

### Limit Your Go Sites

From version 2.0.0 on, systemd limits what new `go` sites can do: they can write only in their
home and do not see other homes. [Limits Of Go Services](04-site-types.md#limits-of-go-services)
has the details. Services that exist already stay as they are until you change them, because an
application may need something that the limits forbid. Do this for one `go` site after the
other. The example is a site `wiki` with the user `wiki` and the home `/home/wiki`.

First look for files that the application keeps outside its home:

```sh
find /srv /var /opt /tmp -user wiki
```

`/var/spool/mail/wiki` is normal. For other files, move them into the home and tell the
application, or [allow the directory](04-site-types.md#loosen-a-limit). Also do this for
directories of others that it uses below `/home`. Files in `/tmp` disappear from its view.

Then look at what will change. Use the name of the service from the output. It is
`wiki.service` for sites from 1.0.5:

```sh
deploy --configtest /root/limits restart wiki --confine
diff -u /etc/systemd/system/wiki.service /root/limits/etc/systemd/system/wiki.service
```

Apply it. The site is offline for a moment:

```sh
deploy restart wiki --confine
```

Open the site in a browser and try what writes something, such as a login or an upload. If it
fails, look for the reason:

```sh
journalctl -u wiki.service -n 50
```

"Read-only file system" or "no such file or directory" names what the application needs.
[Loosen A Limit](04-site-types.md#loosen-a-limit) shows how to allow it. If you need the site
back at once, put the old file back:

```sh
mv /etc/systemd/system/wiki.service.before-confine /etc/systemd/system/wiki.service
systemctl daemon-reload
systemctl restart wiki.service
```

The command refuses a file that contains anything that `deploy` did not write:

- **It says that the file was not written by `deploy`, or was changed.** If the file serves
  only this site, [mark it](#go-sites-whose-service-file-was-changed) and try again.
- **It names lines of the file.** Copy the settings that you need to a file of your own with
  `systemctl edit wiki.service`, below a line `[Service]`. Some replace a setting of `deploy`
  that can exist only once, such as `ExecStart`. Write an empty `ExecStart=` before it. Then
  remove the named lines from `/etc/systemd/system/wiki.service` and try again. Lines that only
  had an old host name or user can simply go.
- **It says that a file from an earlier run still exists.** Remove the file whose name ends in
  `.before-confine` if you no longer need it.

## Step 7: Check Whether Somebody Became Root

**No check can prove that nobody did.** Somebody with root access can remove all traces. But
if you find something, you know. Take this step seriously if people you do not fully trust
could push to a site's repository, or if a site was ever broken into.

### File Permissions

One way to abuse `deploy update` left private system files readable for every user of the
server. Look at the most important ones:

```sh
stat -c '%a %U:%G %n' /etc/shadow /etc/gshadow /etc/sudoers /root
```

On Fedora and RHEL, the numbers must be `0`, `0`, `440` and `550`. Next, compare all
installed packages with the files on disk. This can take some minutes:

```sh
rpm -Va 2>/dev/null | grep '^.M'
```

Each line is a file or directory whose permissions differ from its package. One or two are
normal, such as `/etc/machine-id`, and so are files that you changed yourself. Many lines
from the same directory are a bad sign. Packages do not know about your private keys, so
look for those that every user can read:

```sh
find /etc /root /home /srv /opt /var -xdev -type f -perm -004 -exec grep -lE 'BEGIN ([A-Z]+ )*PRIVATE KEY' {} +
```

It should print nothing. Also look at `ls -ld /home/*`. Only the homes of sites should
be open to others, normally with `drwx--x--x`.

### Other Traces

```sh
awk -F: '$3 == 0' /etc/passwd
cat /root/.ssh/authorized_keys
ls -lt /etc/systemd/system /etc/cron.d
find /home -path '*/.git/hooks/*' ! -name '*.sample'
```

- The first command must print only the line for `root`.
- `authorized_keys` must contain only your own keys.
- Do you know the newest services and cron jobs?
- The last command should print nothing. A program there may be harmless in your own
  repository. In the checkout of a site, nobody should have put one.

Also look at `pyproject.toml` in each site's repository, and at its old versions. An
`updater` should only build the site. It has no business with system services.

### If You Find Something

If files were opened, or you find a key, account, service or program that nobody can
explain, assume that somebody had root access. Such a server cannot be cleaned reliably.
**Rebuild it.** Ask somebody with experience to help you.

1. Take the server off the network. Keep a copy of its disk if you want to find out what
   happened.
2. Install a new server. Do not copy programs, system files or settings from the old one.
3. Get the sites from repositories you trust. Check who can push to them, and read the
   latest commits. Look at data from the old server before you copy it.
4. Replace every password, token, SSH key and TLS key that was on the old server. Change
   passwords that you also used elsewhere.
5. Tell the other people who had an account or data on the server.

If you cannot rebuild the server today, repair the permissions until then. This does not
make it trustworthy again. `rpm -qf` names the package of a file, and `rpm --restore` puts the
permissions of that package back:

```sh
rpm -qf /etc/shadow /etc/sudoers
rpm --restore setup sudo
chmod 000 /etc/shadow- /etc/gshadow-
```

Do the same for the packages of the other files in the list. `rpm --restore` also undoes
permissions that you changed on purpose. Files without a package need `chmod`: `chmod 600`
for a private key, `chmod 700` for the home of a person.

## What Works Differently

- **Directory listings are off.** A directory without `index.html` answers 403. For a
  download site, [turn them on](04-site-types.md#directory-listings), after step 2.
- **Hidden files in hand-written sites answer 403**, from version 2.0.0 on. So do addresses
  such as `/.env` in `wsgi` and `go` sites. See [step 2](#new-site-files).
- **Apache's configuration is checked before Apache restarts**, from version 2.0.0 on. If it has a
  mistake, the command changes nothing and fails, and the other sites stay online. Before, all
  sites went down. The mistake can be old: Apache reads its files only when it starts. So check
  once, before you use the new version:

  ```sh
  apachectl configtest
  ```

  If it does not print `Syntax OK`, correct the file that it names. Until then, most commands
  refuse to work. See [If Apache Refuses A Change](03-site-lifecycle.md#if-apache-refuses-a-change).
- **A new site has its certificate when the command ends**, from version 2.0.0 on. Before, Apache
  restarted twice with a pause of five seconds, which was often too short. Now `deploy` restarts
  once and waits for the certificate, at most 90 seconds. Then it reloads Apache. Other commands
  are quicker. See [Certificates Of New Sites](03-site-lifecycle.md#certificates-of-new-sites).
- **A notice that starts with `ACTION NEEDED`** comes back with every command and at each login
  until its problem is solved. See [The Notice](03-site-lifecycle.md#the-notice). `deploy` keeps it
  in `/var/lib/deploy`.
- **Two commands at once** wait for each other, from version 2.0.0 on, for at most 30 minutes. Only
  `update` of different sites can run at the same time. See
  [Two Commands At Once](03-site-lifecycle.md#two-commands-at-once).
- **Files are replaced as a whole**, from version 2.0.0 on. If you made a file of Apache or a
  project record a symbolic link, `deploy` puts a normal file in its place when it writes it. The
  file that the link named stays, but `deploy` no longer changes it.
- **The status page of Apache** is for the server itself, from version 2.0.0 on. Sites no
  longer show it, and `/server-info` is gone. See [step 2](#status-page).
- **Symbolic links to files of another user answer 403**, for example to a shared
  directory for pictures. Copy the files into the site. From version 2.0.0 on, this is also true
  if the checkout itself is such a link, or a directory above it in the home. See
  [Links On The Way To The Checkout](04-site-types.md#links-on-the-way-to-the-checkout).
- **WSGI applications** see `/var/www/<hostname>` as `DOCUMENT_ROOT`, not the checkout.
  Apache serves only `/static` from the checkout.
- **Git trees on this server** need at least one commit and their full history. To create
  a site, they also need a checked-out branch. `deploy` says what is missing.
  [Local Source Trees](03-site-lifecycle.md#local-source-trees) has the details.
- **The updater** comes from the commit that was just pulled, not from the one before. If
  `pyproject.toml` cannot be read, `deploy` stops. See [Updater](03-site-lifecycle.md#updater).
- **Full paths for Git trees on this server.** `create` and `adopt` still accept a path such
  as `../blog` or `~/blog`, but store the full path. `import` refuses it.
- **`adopt` refuses system accounts**, as `import` does: `root`, `apache`, and every account
  whose user ID is not in the range for normal users. Sites that you adopted earlier keep
  working.
- **New `go` sites** get a service named `deploy-<name>.service`. Sites from earlier versions
  keep theirs. `deploy` no longer touches services of the system or of other sites, and
  `delete` leaves services alone that it did not write. See
  [Services Of Go Sites](03-site-lifecycle.md#services-of-go-sites).
- **New `go` sites have limits**, from version 2.0.0 on. An application that writes outside its
  home or uses `sudo` does not work without changes. See
  [Limits Of Go Services](04-site-types.md#limits-of-go-services).
- **`delete` makes better backups**, from version 2.0.0 on: in `/var/backups/deploy`, for root
  only, with the checkout, and never in place of an older one. It takes the site offline first.
  It does not save what a symbolic link in the home leads to, and says so if the checkout is one.
  If the backup fails, the account and its home stay, even with `--force`. See
  [Delete](03-site-lifecycle.md#delete).
- **Names in use are refused.** `create` no longer replaces a project of the same name, and
  `create`, `adopt` and `import` refuse a host name or port of another site. This includes
  Apache files that you wrote by hand. If two of your sites share a host name already, they
  keep working as before, and `deploy restart` prints a warning. See
  [Names And Ports In Use](03-site-lifecycle.md#names-and-ports-in-use).
- **`import`** wants an existing normal account and checkout, and shows you the fragment of
  a `custom` project before it installs it. It also warns about settings that publish more than
  usual. See [Import](03-site-lifecycle.md#import).

## If You Run `deploy` From Scripts

- **Passwords and tokens in source addresses**, from version 2.0.0: `create`, `adopt`,
  `import` and `export` refuse them with exit status 1. The output of `--json` has `<hidden>`
  in their place, so a script cannot copy `source` from it.
- **Errors**, from version 2.0.0: they are one line that starts with `error:` on standard error,
  without a Python traceback. The exit status is still 1, and 2 for wrong arguments. Ctrl-C now
  gives 130. With `--json`, standard output has a JSON document with `error` and `mode`, so
  check the exit status or look for `error` before you read other fields.
  [Errors For Scripts](02-testing-and-safe-generation.md#errors-for-scripts) lists the types.
- **`--json` prints only JSON to standard output**, from version 2.0.0. The output of `git`,
  `uv`, `systemctl` and other programs goes to standard error. Before, it came first on
  standard output.
- **Root**, from version 2.0.0: commands that change the server stop at once with exit status 1
  if you are not root. See
  [Commands That Need Root](02-testing-and-safe-generation.md#commands-that-need-root).
- **`bootstrap-apache` needs `--admin-email` once**, from version 2.0.0 on. Without a stored
  address it stops with exit status 1 and changes nothing. It never asks a question. A run
  with `--configtest` stores the address below its prefix only. So a script that only uses
  `--configtest` and copies the files itself, for example with Ansible, must give the option
  every time:

  ```sh
  deploy --configtest /root/stage bootstrap-apache --admin-email you@example.net
  ```

  Or run `deploy bootstrap-apache --admin-email` once on the server itself. Plain
  `bootstrap-apache` writes no new file below `/etc/httpd`. It still leaves `httpd.conf`
  alone if that includes `conf.sites.d/*.conf`.
- **The status page**, from version 2.0.0: `--ip` and `--additional-ip` no longer allow
  `192.168.0.0/16` by themselves, and they replace one line, `Define server-status-addresses`,
  in `httpd.conf`. Monitoring must use the IP address of the server, as in
  `https://192.0.2.1/server-status?auto`. If your script does not install `httpd.conf`, the page
  is closed to other computers as soon as `macros.conf` is installed.
- **Options of `bootstrap-apache`**, from version 2.0.0: `--all` adds the external IP address
  only together with `--ip`. `--additional-ip` without `--ip` now takes effect. Addresses
  that are not valid, and very large networks, stop the command with exit status 1. So does an
  `httpd.conf` with other settings for the status page, where `--ip` used to do nothing. If the
  file has no such settings, `--ip` and `--additional-ip` add the line.
- **`export` into the same directory again**, from version 2.0.0: it stops with exit status 1
  if a file exists. Add `--overwrite` to replace the files, as before. It does not replace
  symbolic links. If your script wants a link, export elsewhere and copy the files.
  With `--dry-run`, `export` now writes nothing, and with `--configtest` only below the prefix.
  The normal output starts with a new line `mode: live`, and the JSON output has `mode`.
- **`import` of a `custom` project** needs `--accept-fragment`. Without it, a script stops
  with exit status 1 and nothing is changed. The option accepts whatever is in the file, so
  use it only for files that nobody else can change.
- **`import` of a `static`, `wsgi` or `go` site** fails unless the account and the checkout
  exist. The account must have a normal user ID. On a new server, use `create`, or prepare
  both first. `import` also ignores `managed_user` and `managed_checkout` in the file.
- **`import` needs the full path** of a Git tree on this server. Correct `source` in files
  that you exported with 1.0.5.
- **`create` and `adopt` of a project that exists** fail with exit status 1. A script that
  runs them again to change a site must use `import`. Importing the same file again works
  and prints no new warnings.
- **`import` with a new host name** removes the old Apache file.
- **`adopt`** fails for accounts outside the range `UID_MIN` to `UID_MAX` in
  `/etc/login.defs`. `--dry-run` and `--configtest` refuse only `root` and `apache`.
- **A mistake in Apache's configuration** stops `create`, `adopt`, `import`, `restart`, `start`,
  `delete` and `bootstrap-apache` with exit status 1, from version 2.0.0. With `--json`,
  `error.apache` [has the details](02-testing-and-safe-generation.md#errors-for-scripts). Show
  standard error to a person, also if the command succeeds: it may repeat a notice. A lost
  connection now gives 129 and SIGTERM gives 143.
- **`create`, `adopt`, `import` and `restart`** can take up to two minutes, from version 2.0.0 on,
  if the authority for certificates is slow. If another command is at work, they first
  [wait for it](03-site-lifecycle.md#two-commands-at-once), up to 30 minutes. Give them enough time.
  If no certificate comes, they end with status 0 and have the reason in `warnings`.
- **`bootstrap-apache`** checks the configuration from version 2.0.0 on, and puts the old files back
  if Apache refuses them. `--all` makes the copy `/etc/httpd.bak` as before, but replaces an older
  copy only when Apache has accepted the new files. It still does not restart Apache. A script
  must do this, or the new rules have no effect. This works with every version, with the address
  already stored:

  ```sh
  deploy bootstrap-apache && apachectl configtest && systemctl restart httpd
  ```

- **`create go`** writes `deploy-<name>.service`. Scripts that use `<name>.service` need the
  new name, or `--service-name <name>`. It does not check that the service keeps running.
- **Backups of `delete`**, from version 2.0.0, have a new place and a name with the time. Read
  `backup_archive` in the JSON output. `delete` now fails with exit status 1 if the backup is not
  possible or a program of the site's user still runs. With `--force` it ends with status 0, but
  `backup_archive` is `null` and `warnings` has the reason.
- **`delete` of a `go` site** succeeds if it leaves a service alone or finds none.
  `systemd_unit_file` in its JSON output is `null` then, and `warnings` has the reason.
- **Refused values:** commands that 1.0.5 accepted can now fail with exit status 1, before
  they change anything. `deploy show projects` still ends with status 0 if a record is
  invalid. Look for the type `<invalid>`.
- **Warnings** of `show projects`, `export` and `update`, and the fragment that `import`
  shows, go to standard error. So `deploy --json show` prints only JSON to standard output.
- **`logs`** ends with status 0 after Ctrl-C.
- **`commands` in the JSON output of `update`** lists what really ran. In a preview it has
  `<updater named in ..., if any>` instead of the updater.
