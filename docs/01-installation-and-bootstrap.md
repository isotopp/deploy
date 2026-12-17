# Installation And Bootstrap

## Install The Tool

The intended installation mode is a normal `uv` tool install from a checked out repository.

Example:

```sh
git clone <repo-url> ~/Source/deploy
cd ~/Source/deploy
uv tool install .
```

This installs the `deploy` entrypoint into your `uv` tool bin directory.

Example:

```sh
deploy --help
deploy create --help
deploy bootstrap-apache --help
```

If you prefer to run from a working tree during development:

```sh
cd ~/Source/deploy
uv run deploy --help
```

## What Bootstrap-Apache Manages

`bootstrap-apache` manages the shared Apache layer, not per-site project files.

That includes:

- `/etc/httpd/conf/httpd.conf`
- `/etc/httpd/conf.d/macros.conf`
- `/etc/httpd/conf.d/ssldomain.conf`
- `/etc/httpd/conf.d/ssl.conf`
- selected module config files such as:
  - `00-brotli.conf`
  - `00-dav.conf`
  - `01-cgi.conf`
- Apache include setup for `conf.sites.d/*.conf`

It also stores your email address in `/etc/deploy/config.json`. It does not create project
records or deploy application source trees.

## Your Email Address

The first run needs the email address of the person who runs the server:

```sh
deploy bootstrap-apache --admin-email you@example.net
```

Replace `you@example.net` with your real address. `deploy` refuses example addresses,
because nobody would get the mail, and Let's Encrypt refuses some of them. It also refuses
addresses with unusual characters, which could change the Apache configuration.

`deploy` remembers the address in `/etc/deploy/config.json`. Later runs need no option. To
change the address, give the option again and restart Apache. The address is used for:

- `MDContactEmail` in `macros.conf`, the contact for certificates
- `ServerAdmin` in `macros.conf`, which visitors can see on some error pages
- `ServerAdmin` in `httpd.conf`, but only with `--all`

Without `--all`, `deploy` does not change the address in `httpd.conf`, because you may have
edited that file. If it names another address, a warning gives the line and what to write.
With `--ip`, a new address is stored but not used until you run plain
`deploy bootstrap-apache`.

**Let's Encrypt no longer sends mail before a certificate expires.** It stopped in June 2025.
Use a monitoring service, or look at the expiry date now and then:

```sh
echo | openssl s_client -connect www.example.net:443 2>/dev/null | openssl x509 -noout -enddate
```

A certificate with the names of all sites comes when you create the first site. Let's Encrypt
must be able to reach this server on port 80, under every name. `deploy create`
[waits for the certificate](03-site-lifecycle.md#certificates-of-new-sites).

### Terms Of Let's Encrypt

Certificates come from Let's Encrypt. `ssldomain.conf` contains
`MDCertificateAgreement accepted`, which accepts its
[Subscriber Agreement](https://letsencrypt.org/repository/) in your name. By running
`deploy bootstrap-apache`, you accept that agreement. The first run reminds you of this on
standard error, also with `--json`. It asks no question, so it works in scripts.

## Bootstrap Modes

### Default

`deploy bootstrap-apache`

This writes the deploy-managed Apache shared files and ensures the site include is present.

Example, if the address is already stored:

```sh
deploy bootstrap-apache
```

It writes `macros.conf` and `ssldomain.conf`. From version 2.0.0 on, `macros.conf` also
refuses hidden files, such as `.env`, on the whole server, [including sites that you wrote
yourself](04-site-types.md#hidden-files-in-hand-written-sites).
`httpd.conf` only changes if it does not include `conf.sites.d/*.conf` yet, or if you use
`--additional-ip`.

### Status Page

Apache's status page shows the addresses of your visitors and what they request. Look at it
on the server itself:

```sh
curl -k https://localhost/server-status
```

`-k` is needed because the certificate is not for the name `localhost`. That is fine here,
because the connection does not leave the server.

Nobody sees the page under the name of a site. If a site or its application has its own
`/server-status`, visitors get that. `/server-info`, which shows the whole configuration,
is gone.

Other computers cannot see the page, unless you add their addresses. The easiest way is to
log in with SSH and run the command above. If a monitoring system needs the page, name its
address, or a network:

```sh
deploy bootstrap-apache --additional-ip 192.0.2.7 --additional-ip 192.168.1.0/24
apachectl configtest
systemctl restart httpd
```

Those computers must use the IP address of the server, as in
`https://192.0.2.1/server-status`, not a name. The certificate is not for that address, so
the program has to accept this.

- **Each run replaces the list.** Name all addresses every time. This one removes all other
  computers again: `deploy bootstrap-apache --additional-ip 127.0.0.1`
- `--ip` also adds the external IP address of the server, which is the one your whole home
  network has if the server is behind a router. `deploy` asks `api.ipify.org` for it. If that
  fails, nothing is changed. Use `--additional-ip` without `--ip` then.
- `--ip` without `--all` changes only the list in `httpd.conf`. `--additional-ip` alone also
  does what the default mode does.
- Plain `deploy bootstrap-apache` leaves the list alone.
- `deploy` refuses very large networks: more than `/8` for IPv4 or `/16` for IPv6.
- The list is the line `Define server-status-addresses` in `httpd.conf`. If there is none, as
  in Fedora's own file, `deploy` adds it above the line `IncludeOptional conf.d/*.conf` and
  changes nothing else. This works whether or not you ever used `--all`.
- If the file has other settings for the status page, or the line twice, `deploy` cannot know
  what you want. It then changes nothing and says what to correct by hand.

**The limit of "only this server":** every user and every program on the server can read the
page, also a site that was broken into. If another web server or a tunnel on the same machine
passes requests on to Apache, they come from this server too. `deploy` recognizes them by
headers such as `X-Forwarded-For`. Make sure that your program sends such a header, and
check that you cannot see `/server-status` from outside.

### Full Baseline Replacement

`deploy bootstrap-apache --all`

This is the heavy bootstrap path.

Behavior:

- copies `/etc/httpd` to `/etc/httpd.bak`, in place of an older copy
- writes the managed baseline into `/etc/httpd`
- puts everything back [if Apache refuses the new files](03-site-lifecycle.md#if-apache-refuses-a-change)
- lets the program `logrotate` move old logs to `/var/log/httpd/OLD` every night and keep them for
  30 days. Servers that used `--all` with version 1.1.0 or earlier
  [need one more command](06-upgrading-from-1.0.5.md#log-files).
- allows the status page only on the server itself. Add `--ip` or `--additional-ip` to
  [allow other computers](#status-page). Without `--ip`, it needs no outside service.

Example:

```sh
deploy bootstrap-apache --all
```

Use `--all` only when you actually want to replace the host baseline. For an already-running host, prefer config testing first.

## Typical Bootstrap Sequence

For a new host:

```sh
deploy --configtest /root/httpd-bootstrap bootstrap-apache --all --admin-email you@example.net
diff -ur /etc/httpd /root/httpd-bootstrap/etc/httpd
deploy bootstrap-apache --all --admin-email you@example.net
apachectl configtest
systemctl restart httpd
```

With `--configtest`, the address is stored below the prefix only. So the real run needs the
option again.

For an existing host where only the [status page](#status-page) gets new addresses:

```sh
deploy --configtest /root/httpd-ip bootstrap-apache --additional-ip 192.0.2.7
diff -u /etc/httpd/conf/httpd.conf /root/httpd-ip/etc/httpd/conf/httpd.conf
deploy bootstrap-apache --additional-ip 192.0.2.7
```

## Upgrading A Running Server

If the server runs version 1.0.5 or earlier, follow
[Upgrading From 1.0.5 Or Earlier](06-upgrading-from-1.0.5.md). `deploy version` prints the
installed version.

For later versions, [step 1](06-upgrading-from-1.0.5.md#step-1-install-the-new-version) and
[step 2](06-upgrading-from-1.0.5.md#step-2-hide-private-files) of that page are enough.
Run `apachectl configtest` first, because version 2.0.0 refuses most commands while the
configuration has a mistake. Step 2 is needed because a new version of `deploy` does not change the Apache configuration
on disk by itself. Version 2.0.0 needs your email address there once, and a restart of each
`static`, `wsgi` and `go` site. `CHANGELOG.md` has the [whole list](../CHANGELOG.md).

If you go back to an older version, `deploy restart` with that version removes
`allow_dotfiles` and other settings that it does not know from the project record. Keep a
copy of `/etc/projects`.
