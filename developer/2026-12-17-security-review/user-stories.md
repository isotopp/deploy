# User stories: security review

Status: **approved** as a whole set on 2026-12-17, including the decisions below. Findings (`SR-nn`) are described in
[security-review.md](security-review.md).

## Problem statement

People new to running servers use `deploy` as root to publish sites from GitHub.
They cannot be expected to spot a dangerous default, an unsafe value, or a file
that should not be public. Today one compromised site can take over the server,
a static site publishes its Git history, and a typo can take every site offline.
The tool should be safe when used in the obvious way, and should say plainly what
is wrong when it refuses.

## Out of scope

- Server security beyond `deploy`: SSH, firewall, SELinux policy, OS updates.
- Minecraft servers themselves; `deploy` manages only their websites.
- Vetting site code. A site's repository still runs code as that site's user.
- Restricting what a `custom` fragment may contain.
- Containers, or platforms other than Fedora/RHEL-style hosts.
- The meaning of `deploy stop`, which stops Apache for all sites.

## Done means

Each story is done when its criteria are covered by tests through the public
command line or the rendered configuration, `pytest`, `ruff` and `ty` pass on the
merged result, and the affected documentation is correct. Each fixed finding has
a test that fails on `5996a9a`. Existing valid records keep working, or the
documentation says how to migrate them.

## Stories

### US-01: A compromised site stays contained

As an operator, I want to update a site without giving its code root access, so
that one hacked site does not cost me the server. Covers SR-01, SR-02, SR-13.

- Root never runs Git, or reads or changes files, inside a site-owned checkout
  in a way that the site user can redirect.
- Sites from local Git trees can still be created and updated.
- Cloning a local tree leaves the operator's repository unchanged.
- Checkouts are no longer added to root's `safe.directory`; entries left by
  earlier versions for a site are removed on its next update or delete.

Acceptance tests: a planted Git hook and `core.fsmonitor` never run as the
operator; a checkout replaced by a symlink leaves its target's permissions
unchanged (on Linux); ownership and link counts in the source tree are unchanged.

### US-02: Only the website is public

As an operator, I want private files to stay private, so that publishing a
repository does not publish my secrets. Covers SR-03, SR-04, SR-20.

- Hidden files and directories are refused at any depth; `.well-known` works.
- Symlinks to files owned by someone else are not served.
- Directory listings are off unless the operator enables them for a site.
- The upgrade notes say how to apply this to running servers, and tell operators
  to replace any secret that was exposed.

Acceptance tests: a real Apache with the generated macros refuses `/.git/config`,
`/.env`, `/sub/.git/HEAD`, a foreign symlink and a listing, and serves normal
files and `/.well-known/`.

### US-03: Unsafe values are refused

As an operator, I want mistakes and borrowed files to be checked, so that a typo
or a friend's export cannot damage my server. Covers SR-05, SR-06, SR-07, SR-19.

- Every field has one set of rules, applied to arguments, stored records and
  imports, before anything is written or run.
- No field can add Apache or systemd directives, escape its directory, or act as
  a command option or shell code.
- Import checks accounts and paths as `adopt` does and refuses system accounts.
- Import shows an Apache fragment and needs confirmation, or an explicit flag
  when not interactive. Types that do not use a fragment refuse one.
- Git sources must use HTTPS, SSH or a local path.
- One invalid stored record does not block work on other sites.

Acceptance tests: each input in SR-05 to SR-07 is refused with no files written
and no commands logged; each example in the documentation is accepted.

### US-04: A new site cannot replace something else

As an operator, I want name clashes refused, so that adding a site never breaks
another site or the system. Covers SR-08, SR-12.

- `create` and `adopt` refuse a project name, hostname or managed local port
  already in use, and name the site that has it.
- `import` may update the project of the same name, but not take over another's
  hostname or port.
- `deploy` never overwrites, disables or removes a systemd unit it did not write.
- Go sites created by earlier versions continue to work.

Acceptance tests: each clash is refused and leaves existing files untouched; a Go
site named `sshd` does not affect `sshd.service`.

### US-05: Secrets and data survive mistakes

As an operator, I want secrets kept private and backups I can trust, so that
deleting a site is not a disaster. Covers SR-09, SR-10, SR-14, SR-22.

- Source URLs with embedded credentials are refused, with a pointer to read-only
  deploy keys. The message does not repeat the credential.
- Credentials in existing records are hidden in all output.
- Backups are readable by root only and never replace an earlier backup.
- Backups include files in the checkout that Git does not track.
- The home directory is kept if the backup fails, even with `--force`.
- `export` respects `--dry-run` and does not overwrite files unasked.

Acceptance tests: archive mode, name and contents; a failing `tar` with `--force`
runs no `userdel`; a token appears in no output or command log.

### US-06: One bad site does not stop the others

As an operator, I want a broken configuration caught before it goes live, so that
my other sites stay up. Covers SR-11.

- The complete new configuration is checked before Apache is stopped.
- If the check fails, the previous files are restored, Apache keeps running, and
  the message names the site and shows Apache's error.
- Files are replaced atomically.

Acceptance tests: with a failing check, no restart or kill is issued and all
files match their previous contents, for `create`, `adopt`, `import`, `restart`,
`start`, `delete` and `bootstrap-apache`.

### US-07: The server is set up in my name

As an operator, I want the shared configuration to be private and to use my
details, so that warnings reach me. Covers SR-15, SR-16.

- Bootstrap requires the operator's email address, remembers it, and states that
  certificates are requested under the authority's terms.
- The author's address appears nowhere in generated configuration.
- `/server-status` is limited to localhost unless addresses are added;
  `/server-info` is gone. All addresses are validated.
- The certificate configuration keeps the format that 1.0.5 writes.

Acceptance tests: rendered configuration for a fresh and an upgraded server; a
malformed IP lookup response is refused.

### US-08: Go services are confined

As an operator, I want Go sites limited by systemd, so that a bug in one has less
to work with. Covers SR-18.

- New units cannot gain privileges, write outside the site's home, or see other
  users' temporary files.
- Existing units receive the settings through a documented step, not silently.

Acceptance tests: rendered unit contents; `systemd-analyze verify` accepts the
unit on Linux.

### US-09: I understand what went wrong

As an operator new to servers, I want plain messages and a short safety guide, so
that I can fix problems without guessing. Covers SR-21.

- Expected errors print what is wrong and what to do next, with exit status 1 and
  no traceback.
- A one-page guide covers who can run code through a repository, protecting the
  GitHub account, deploy keys, why fragments need care, and what to do if a
  secret leaks or a site is hacked.
- The examples in the documentation follow that advice.

Acceptance tests: each error type yields a short message on stderr; the guide is
checked by review.

## Suggested order

US-02 first, as it closes a hole open to the whole internet. Then US-01 and
US-03, then US-04 to US-06, then US-07 to US-09.

## Decisions

1. Directory listings are off for existing sites too. A per-site
   `--directory-listing` option turns them on.
2. All sites keep sharing one certificate, with the server's own name first.
   This replaces the earlier decision to split it: other services on the server,
   such as mail, may depend on the shared certificate.
3. `/server-status` is limited to localhost by default. `--ip` and
   `--additional-ip` keep working; the `192.168.0.0/16` default goes.
4. Tests that need Linux run in a Podman container, as an optional group.
5. The epic stays local until the fixes for US-01 to US-03 are released. Review
   and fixes are then published together.

## Notes

- Operators with a static site should act before this epic is finished: check
  whether `https://<site>/.git/config` is served, block it, and replace any
  secret in the repository or its remote URL.
- Suggested for later: a read-only `deploy check` command that reports these
  problems on a running server.
