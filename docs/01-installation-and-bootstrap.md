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
`httpd.conf` only changes if it does not include `conf.sites.d/*.conf` yet.

### IP Refresh Only

`deploy bootstrap-apache --ip`

This only refreshes the `/server-status` and `/server-info` ACL lines in `httpd.conf`.

By default it discovers the external IP by HTTP request.

Example:

```sh
deploy bootstrap-apache --ip
```

You can add extra permitted IPs:

```sh
deploy bootstrap-apache --ip --additional-ip 62.166.154.246 --additional-ip 5.9.55.232
```

### Full Baseline Replacement

`deploy bootstrap-apache --all`

This is the heavy bootstrap path.

Behavior:

- removes `/etc/httpd.bak` if it already exists
- moves `/etc/httpd` to `/etc/httpd.bak`
- recreates `/etc/httpd`
- writes the managed baseline directly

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

For an existing host where only the status ACL changed:

```sh
deploy --configtest /root/httpd-ip bootstrap-apache --ip --additional-ip 5.9.55.232
diff -u /etc/httpd/conf/httpd.conf /root/httpd-ip/etc/httpd/conf/httpd.conf
deploy bootstrap-apache --ip --additional-ip 5.9.55.232
```

## Upgrading A Running Server

If the server runs version 1.0.5 or earlier, follow
[Upgrading From 1.0.5 Or Earlier](06-upgrading-from-1.0.5.md). `deploy version` prints the
installed version.

For later versions, [step 1](06-upgrading-from-1.0.5.md#step-1-install-the-new-version) and
[step 2](06-upgrading-from-1.0.5.md#step-2-hide-private-files) of that page are enough.
Step 2 is needed because a new version of `deploy` does not change the Apache configuration
on disk by itself. Version 2.0.0 needs your email address there once, and a restart of each
`go` site.

If you go back to an older version, `deploy restart` with that version removes
`allow_dotfiles` and other settings that it does not know from the project record. Keep a
copy of `/etc/projects`.
