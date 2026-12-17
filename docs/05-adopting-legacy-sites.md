# Adopting Legacy Sites

`adopt` exists for the situation where the server already has:

- a real Unix user
- a real home directory
- a real checkout with state
- possibly manual service state

and you want `deploy` to begin managing Apache and metadata without recreating the world.

## Why Adopt Exists

Fresh `create` is intentionally destructive-safe:

- it expects a new user
- it expects a new home
- it expects a new checkout

That is correct for new sites, but wrong for long-lived hosts with existing application state.

`adopt` attaches deploy metadata to that existing state instead.

## Supported Adopt Types

Currently:

- `adopt static`
- `adopt wsgi`
- `adopt go`

There is no reason to adopt `redirect`, `proxy`, or `custom`, because they do not own source-backed runtime state in the same way.

## What Adopt Does

`adopt`:

- verifies the user exists and is a normal user, not a system account such as `apache`
- verifies the home directory exists and is the home of that user
- verifies the checkout path exists
- writes the project record
- writes the Apache site file
- regenerates `ssldomain.conf`
- restarts Apache

`adopt` does not:

- create the user
- clone a repo
- run `uv sync`
- run `go build`
- delete anything

## Move The Old Apache File Away First

A legacy site often has an Apache file in `/etc/httpd/conf.sites.d` that somebody wrote by
hand. `adopt` refuses to replace it, also in a preview. Move it away right before you adopt
the site:

```sh
mv /etc/httpd/conf.sites.d/extras.snackbag.net.conf /root/
```

Apache keeps serving the site until it is restarted or reloaded, so do not wait long. If you
change your mind, move the file back. If the file also has other sites, keep it and remove
only the part for this one. Compare the old file with the new one, because settings that you
made by hand are not carried over. If the site needs them, use a `custom` project instead.

`adopt` also refuses a project name, host name or port
[that another site uses](03-site-lifecycle.md#names-and-ports-in-use).
Two adopted sites may share an account, and even a checkout. Then `update` of one of them
changes the files of both.

## Example: Adopt A WSGI Site

```sh
deploy adopt wsgi extras \
  --hostname extras.snackbag.net \
  --source-type git \
  --source git@github.com:vijfhuizen-c0derz/SnackBag-Extras.git \
  --username extras \
  --project-dir-name extras \
  --home /home/extras
```

Example safe preview:

```sh
deploy --configtest /root/testconfig adopt wsgi extras \
  --hostname extras.snackbag.net \
  --source-type git \
  --source git@github.com:vijfhuizen-c0derz/SnackBag-Extras.git \
  --username extras \
  --project-dir-name extras \
  --home /home/extras
```

## Example: Adopt A Go Site

```sh
deploy adopt go wiki \
  --hostname wiki.snackbag.net \
  --source-type git \
  --source git@github.com:snackbag/wiki.git \
  --username wiki \
  --project-dir-name wiki \
  --home /home/wiki \
  --upstream-port 3001
```

`deploy` expects the service of the site as `wiki.service`. If it has another name, add
`--service-name` without `.service`, such as `--service-name my-wiki`. `adopt` refuses
services of the system and of other projects. If the service does not exist, it warns you.

`deploy` then starts, stops and restarts your service, but never changes or removes its
file. See [Services Of Go Sites](03-site-lifecycle.md#services-of-go-sites). So your service
also does not get [the limits](04-site-types.md#limits-of-go-services) that `deploy` gives its
own. You can add them yourself with `systemctl edit wiki.service`.

For `go`, the upstream port is required in the new record format because Apache needs it for `ProxyVHost`.

## Managed Flags

Adopted source-backed records are written with:

- `managed_user: false`
- `managed_checkout: false`

That means:

- `delete` will not remove the user automatically
- `update` becomes stricter and checks the checkout before making changes

This is deliberate. Adopt is for existing state you do not want deploy to destroy casually.

## Delete Behavior For Adopted Sites

If you delete an adopted source-backed site, `deploy` removes:

- the project record
- the Apache site file
- TLS references

It does not stop or remove the service of a `go` site, unless `deploy` wrote it. It names the service in a warning.

It does not remove the account, because `deploy` did not create it. It may have files that do not belong to the site, or be the account that you work with. A warning shows the commands to save and remove it by hand, here for the user `kris-web`:

```sh
f=/var/backups/deploy/kris-web-$(date -u +%Y-%m-%dT%H%M%SZ).tar.gz &&
! ps -u kris-web &&
install -d -m 0700 /var/backups/deploy &&
(umask 077; set -C; tar -C / --sparse -czf - -- home/kris-web > "$f.partial") &&
gzip --test "$f.partial" &&
mv -n "$f.partial" "$f" &&
userdel -r kris-web
```

**`userdel -r` deletes the account with all its files.** Check first that nobody needs it. Copy the commands from the output of `deploy` and paste them together into a root shell. Each `&&` makes sure that the next command runs only if the one before it worked. So the account stays if one of its programs still runs or if the backup fails.

The [backup](03-site-lifecycle.md#backups) follows the same rules as one that `deploy` makes, but has no project record. If something goes wrong, a file that ends in `.partial` can stay behind. Remove it.

## Update Behavior For Adopted Sites

For adopted source-backed sites, `update` checks:

- the working tree exists
- it is actually a git checkout
- for local source trees, it belongs to the site's Unix user
- the configured `origin` matches the project source

If those checks fail, `update` stops and tells you to inspect the repo manually.

This avoids accidental destructive updates against the wrong working tree.

## Legacy Record Migration

When migrating legacy project records:

- use `project_dir` in new records
- do not rely on old `projectdir` except for legacy compatibility
- set `managed_user: false`
- set `managed_checkout: false`
- check all values against the [field rules](04-site-types.md#field-rules); `deploy show projects` lists records that break them

Example migrated adopted record:

```json
{
  "type": "wsgi_site",
  "project": "extras",
  "hostname": "extras.snackbag.net",
  "source_type": "git",
  "source": "git@github.com:vijfhuizen-c0derz/SnackBag-Extras.git",
  "username": "extras",
  "project_dir": "extras",
  "home": "/home/extras",
  "managed_user": false,
  "managed_checkout": false
}
```

