# Tickets: security review

Status: **approved** as a whole set on 2026-12-17; T-18
retired, T-15 extended, T-22 and T-23 added to the first release, and
T-24 to T-26 added to the second by the operator the same day.
T-27 to T-29 fix what the [code review](code-review.md) found. Derived from the approved
[user stories](user-stories.md) and the [security review](security-review.md).

- Integration branch: `claude/security-review-deploy-helper-5f461f`
- Starting commit: `5996a9a`

```mermaid
flowchart TB
  T01["T-01: Linux test group"]
  T02["T-02: Serve only the website"]
  T03["T-03: Keep root's Git out of site checkouts"]
  T04["T-04: Change permissions as the site user"]
  T05["T-05: Validate every field"]
  T06["T-06: Show logs without a shell"]
  T07["T-07: Check imported projects"]
  T08["T-08: Offer directory listings per site"]
  T09["T-09: Prepare the first release"]
  T10["T-10: Keep Git credentials out of records"]
  T11["T-11: Refuse clashes between sites"]
  T12["T-12: Protect system services"]
  T13["T-13: Make backups private and complete"]
  T14["T-14: Make export predictable"]
  T15["T-15: Check configuration before going live"]
  T16["T-16: Use the operator's email address"]
  T17["T-17: Restrict the server status page"]
  T19["T-19: Confine Go services"]
  T20["T-20: Explain errors plainly"]
  T21["T-21: Write the safety guide and finish the docs"]
  T22["T-22: Refuse system accounts in adopt"]
  T23["T-23: Store full paths of local sources"]
  T24["T-24: Refuse dotfiles everywhere"]
  T25["T-25: Wait for the certificate"]
  T26["T-26: Write a changelog"]
  T27["T-27: Fix the review findings about sites"]
  T28["T-28: Fix the review findings about commands"]
  T29["T-29: Fix the findings of the second review"]
  T01 --> T02
  T01 --> T03
  T01 --> T04
  T05 --> T07
  T02 --> T08
  T05 --> T08
  T02 --> T09
  T03 --> T09
  T04 --> T09
  T05 --> T09
  T06 --> T09
  T07 --> T09
  T08 --> T09
  T07 --> T22
  T03 --> T23
  T05 --> T23
  T22 --> T09
  T23 --> T09
  T05 --> T10
  T05 --> T11
  T07 --> T11
  T05 --> T12
  T02 --> T16
  T02 --> T17
  T01 --> T19
  T12 --> T19
  T09 --> T21
  T10 --> T21
  T11 --> T21
  T12 --> T21
  T13 --> T21
  T14 --> T21
  T15 --> T21
  T16 --> T21
  T17 --> T21
  T19 --> T21
  T20 --> T21
  T02 --> T24
  T08 --> T24
  T24 --> T21
  T15 --> T25
  T25 --> T21
  T15 --> T26
  T25 --> T26
  T25 --> T28
  T27 --> T28
  T27 --> T21
  T28 --> T21
  T28 --> T29

  classDef done fill:#2da44e,stroke:#116329,color:#ffffff,stroke-width:1px
  classDef inflight fill:#f5b942,stroke:#7d4e00,color:#000000,stroke-width:4px
  classDef todo fill:#cf222e,stroke:#82071e,color:#ffffff,stroke-width:2px,stroke-dasharray:6 4
  class T01,T02,T03,T04,T05,T06,T07,T08,T09,T10,T11,T12,T13,T14,T15,T16,T17,T19,T20,T21,T22,T23,T24,T25,T26,T27,T28,T29 done
```

🟢 done · 🔶 in flight · 🟥 not done

| Ticket | Prerequisites | Merge commit |
|---|---|---|
| 🟢 [T-01: Linux test group](#t-01) | none | `7cae630` |
| 🟢 [T-02: Serve only the website](#t-02) | [T-01](#t-01) | `1c56b98` |
| 🟢 [T-03: Keep root's Git out of site checkouts](#t-03) | [T-01](#t-01) | `4984e5c` |
| 🟢 [T-04: Change permissions as the site user](#t-04) | [T-01](#t-01) | `d307dc9` |
| 🟢 [T-05: Validate every field](#t-05) | none | `9a755f4` |
| 🟢 [T-06: Show logs without a shell](#t-06) | none | `acc6863` |
| 🟢 [T-07: Check imported projects](#t-07) | [T-05](#t-05) | `49c8030` |
| 🟢 [T-08: Offer directory listings per site](#t-08) | [T-02](#t-02), [T-05](#t-05) | `c4be67a` |
| 🟢 [T-09: Prepare the first release](#t-09) | [T-02](#t-02), [T-03](#t-03), [T-04](#t-04), [T-05](#t-05), [T-06](#t-06), [T-07](#t-07), [T-08](#t-08), [T-22](#t-22), [T-23](#t-23) | `18cf9dd` |
| 🟢 [T-10: Keep Git credentials out of records](#t-10) | [T-05](#t-05) | `74d66fd` |
| 🟢 [T-11: Refuse clashes between sites](#t-11) | [T-05](#t-05), [T-07](#t-07) | `e79dc98` |
| 🟢 [T-12: Protect system services](#t-12) | [T-05](#t-05) | `22ca659` |
| 🟢 [T-13: Make backups private and complete](#t-13) | none | `62f5496` |
| 🟢 [T-14: Make export predictable](#t-14) | none | `de6e794` |
| 🟢 [T-15: Check configuration before going live](#t-15) | none | `fa5ae41` |
| 🟢 [T-16: Use the operator's email address](#t-16) | [T-02](#t-02) | `465292b` |
| 🟢 [T-17: Restrict the server status page](#t-17) | [T-02](#t-02) | `55da19c` |
| 🟢 [T-19: Confine Go services](#t-19) | [T-01](#t-01), [T-12](#t-12) | `1505fcd` |
| 🟢 [T-20: Explain errors plainly](#t-20) | none | `52fcda7` |
| 🟢 [T-21: Write the safety guide and finish the docs](#t-21) | [T-09](#t-09), [T-10](#t-10), [T-11](#t-11), [T-12](#t-12), [T-13](#t-13), [T-14](#t-14), [T-15](#t-15), [T-16](#t-16), [T-17](#t-17), [T-19](#t-19), [T-20](#t-20), [T-24](#t-24), [T-25](#t-25), [T-27](#t-27), [T-28](#t-28) | `956bc8e` |
| 🟢 [T-22: Refuse system accounts in adopt](#t-22) | [T-07](#t-07) | `b074023` |
| 🟢 [T-23: Store full paths of local sources](#t-23) | [T-03](#t-03), [T-05](#t-05) | `88e8e77` |
| 🟢 [T-24: Refuse dotfiles everywhere](#t-24) | [T-02](#t-02), [T-08](#t-08) | `2f23818` |
| 🟢 [T-25: Wait for the certificate](#t-25) | [T-15](#t-15) | `5c7c11e` |
| 🟢 [T-26: Write a changelog](#t-26) | [T-15](#t-15), [T-25](#t-25) | `3236c5c` |
| 🟢 [T-27: Fix the review findings about sites](#t-27) | none | `9d653a8` |
| 🟢 [T-28: Fix the review findings about commands](#t-28) | [T-25](#t-25), [T-27](#t-27) | `49e9110` |
| 🟢 [T-29: Fix the findings of the second review](#t-29) | [T-28](#t-28) | `24ef8ea` |

## Shared requirements

- Work test-first with the `tdd` skill. Test through the command line, rendered
  files or real requests, not private functions. Each test for a finding must
  fail on `5996a9a`.
- A ticket is done when its criteria hold on the merged result, `uv run pytest`,
  `uv run ruff check src tests` and `uv run ty check` pass, and its `linux` tests
  pass where it has any.
- Each ticket updates the documentation of the options it changes and commits a
  short report as `reports/T-nn.md` in this directory.
- Nothing is pushed before the operator's go-ahead in T-09.

## Shared-code conflicts

These tickets do not depend on each other but edit the same code, so they run one
after another:

- `source_backed.py`, update handling: T-03, T-04, T-22, T-23, T-13
- `apache_bootstrap.py`: T-02, T-16, T-24, T-17; T-15 also touches its file writes
- `cli.py`, import and export: T-07, T-10, T-14, T-20
- `command_handlers.py`, create and delete: T-11, T-12, T-13, T-15, T-25

Safe to start together: T-01, T-05 and T-06. The first release (T-01 to T-09,
T-22 and T-23) comes before the rest.

## Tickets

<a id="t-01"></a>

### T-01: Linux test group

Stories: US-01, US-02, US-08. Prerequisites: none.

Tests that need root, GNU tools, Apache or systemd can run from a Mac or Linux workstation.

- A Fedora container holds Git, sudo, Apache with `mod_ssl` and `mod_md`, systemd tools and the project's test tools.
- Such tests carry a `linux` marker. Plain `uv run pytest` skips them and says so.
- One documented command builds the image and runs the group. The source is mounted read-only.
- No test can change the host: the group refuses to run outside the container.

**Evidence:** The group runs with one passing smoke test that creates a static site from a local repository as root.

<a id="t-02"></a>

### T-02: Serve only the website

Stories: US-02. Prerequisites: [T-01](#t-01).

Generated Apache configuration publishes the site and nothing else.

- All macros that serve files refuse hidden files and directories at any depth, except `/.well-known/`.
- `SymLinksIfOwnerMatch` replaces `FollowSymLinks`; `Indexes` is off, also in the baseline `httpd.conf`.
- The rule covers WSGI `static` directories.

**Evidence:** `linux` tests with real Apache: the five requests in SR-03/SR-04, plus `/sub/.git/HEAD`, are refused; normal files, same-owner symlinks and `/.well-known/` work.

<a id="t-03"></a>

### T-03: Keep root's Git out of site checkouts

Stories: US-01. Prerequisites: [T-01](#t-01).

Local Git trees can be deployed and updated without root running Git in a site-owned checkout.

- Root reads only the operator's source tree and passes commits on as a Git bundle, which the site user clones or fetches. This approach worked in the container.
- The bundle is readable only by root and that site's user, and is removed afterwards, also on failure.
- The adopted-checkout origin check runs as the site user.
- Checkouts are not added to `safe.directory`. Update and delete remove that site's old checkout entries only.
- Checkouts holding root-owned files from earlier versions can still be updated.
- The source tree's files, owners and link counts do not change.

**Evidence:** `linux` tests: planted hooks and `core.fsmonitor` never run as root on update; create and update deliver new commits; update works on a checkout made by 1.0.5.

<a id="t-04"></a>

### T-04: Change permissions as the site user

Stories: US-01. Prerequisites: [T-01](#t-01).

Root no longer follows paths that the site user controls.

- The recursive `chmod` and the reading of `pyproject.toml` run as the site user.
- A `pyproject.toml` that is a symlink to a private file, a pipe, or invalid TOML gives a clear error and no hang.
- The updater is read after the pull, so it matches the code being deployed.

**Evidence:** `linux` test: the SR-02 attack leaves the mode of `/etc/shadow` unchanged. Updates of static sites still end with files Apache can read.

<a id="t-05"></a>

### T-05: Validate every field

Stories: US-03. Prerequisites: none.

Invalid values are refused before anything is written or run.

- The models hold one set of rules for names, hostnames, accounts, homes, directories, sources, ports, binaries and services.
- Project names cannot contain path separators, start with a dash, end in `.conf` or be `projects`.
- Git sources are HTTPS, SSH (both forms) or local paths. Git receives `--` before positional arguments.
- An invalid stored record is reported with its name and skipped, except by commands that act on it.
- `delete` can still remove an invalid record by a valid name, without acting on its unsafe fields.

**Evidence:** CLI tests with `--configtest`: every row of SR-05 is refused, with no files and no command log; every `create` and `adopt` example in `docs/` is accepted.

<a id="t-06"></a>

### T-06: Show logs without a shell

Stories: US-03. Prerequisites: none.

`logs` cannot run commands hidden in a record.

- `tail` and `journalctl` start from argument lists.
- Both stop when the operator presses Ctrl-C; no process is left behind.

**Evidence:** Tests check the arguments for a Go and a static site, and that both processes end on interrupt.

<a id="t-07"></a>

### T-07: Check imported projects

Stories: US-03. Prerequisites: [T-05](#t-05).

Importing a friend's project is as safe as creating one.

- Import applies the checks of `adopt` to source-backed sites and refuses accounts below the host's normal user range.
- A fragment is shown and needs confirmation, or `--accept-fragment` when not interactive or with `--json`.
- A fragment beside a type that does not use one is refused.
- `managed_user` and `managed_checkout` from the file are ignored; an existing record's values are kept.

**Evidence:** CLI tests for the SR-07 inputs, a declined confirmation and an accepted one. A refusal leaves all files unchanged.

<a id="t-08"></a>

### T-08: Offer directory listings per site

Stories: US-02. Prerequisites: [T-02](#t-02), [T-05](#t-05).

A download site can turn listings on deliberately.

- `create static` and `adopt static` accept `--directory-listing`; the record stores it and `show` displays it.
- Records without the field have listings off.
- Hidden files are neither listed nor served.

**Evidence:** Rendering tests for both values and one `linux` request test.

<a id="t-09"></a>

### T-09: Prepare the first release

Stories: US-01, US-02, US-03. Prerequisites: [T-02](#t-02), [T-03](#t-03), [T-04](#t-04), [T-05](#t-05), [T-06](#t-06), [T-07](#t-07), [T-08](#t-08), [T-22](#t-22), [T-23](#t-23).

Operators can install the urgent fixes and know what to do on a running server.

- Upgrade notes cover rerunning `bootstrap-apache`, restarting Apache, checking `/.git/config`, replacing exposed secrets, and restoring ownership in local source trees changed by SR-13.
- The notes say how to repair permissions and replace secrets if SR-02 may have been used.
- The version is raised with `uv version` to 1.1.0.
- **Pushing and releasing wait for the operator's explicit go-ahead.**

**Evidence:** The upgrade steps are run in the container, starting from a site made by 1.0.5. All checks pass, including the `linux` group.

<a id="t-10"></a>

### T-10: Keep Git credentials out of records

Stories: US-05. Prerequisites: [T-05](#t-05).

Tokens no longer end up in files or output.

- `create`, `adopt` and `import` refuse source URLs with credentials, without repeating them, and explain deploy keys. `git@host:` and `ssh://git@host` stay valid.
- Existing records still load and update, with a warning. Their credentials are hidden in normal, `--json` and `--verbose` output, errors and the command log.
- `export` refuses such a record until the source is corrected.

**Evidence:** CLI tests search all output and the command log for a marker token.

<a id="t-11"></a>

### T-11: Refuse clashes between sites

Stories: US-04. Prerequisites: [T-05](#t-05), [T-07](#t-07).

A new site cannot silently replace another.

- `create` and `adopt` refuse a project name, hostname or managed local port already in use and name its owner.
- Hostnames compare without regard to case and include hand-written files in `conf.sites.d`.
- Import may update its own project but not take another's hostname or port. Changing the hostname removes the old Apache file.

**Evidence:** CLI tests for each clash confirm that existing files are unchanged and no command ran.

<a id="t-12"></a>

### T-12: Protect system services

Stories: US-04. Prerequisites: [T-05](#t-05).

`deploy` touches only systemd units it wrote.

- New Go sites use `deploy-<name>.service`, or the validated `--service-name`, and store it in the record.
- Units carry a marker. `deploy` refuses to overwrite, disable or remove a unit without it.
- Go sites from earlier versions keep their unit if its contents match what that version wrote.
- Names of units installed by the system are refused.

**Evidence:** Tests for a site named `sshd`, an unmarked unit and a 1.0.5 unit, across create and delete.

<a id="t-13"></a>

### T-13: Make backups private and complete

Stories: US-05. Prerequisites: none.

Deleting a site cannot expose or lose its data.

- The archive has mode 0600 from the moment it is created and a timestamp in its name.
- It includes the checkout, so untracked files are kept.
- The account and home stay if archiving fails, even with `--force`, and the message says so.
- The manual commands shown for adopted sites follow the same rules.

**Evidence:** Tests for mode, contents, two successive backups, and a failing `tar` with and without `--force`.

<a id="t-14"></a>

### T-14: Make export predictable

Stories: US-05. Prerequisites: none.

`export` never overwrites by surprise.

- Existing files are refused unless `--overwrite` is given; symlinks are never followed.
- `--dry-run` writes nothing, and `--configtest` writes under its prefix.

**Evidence:** CLI tests for each case.

<a id="t-15"></a>

### T-15: Check configuration before going live

Stories: US-06. Prerequisites: none.

A broken site cannot take the others down.

- Files are replaced atomically, and their previous contents are kept until the command succeeds.
- `apachectl configtest` runs before any kill, stop or restart. If it fails, all files are restored, Apache is left alone and its error is shown.
- This holds for `create`, `adopt`, `import`, `restart`, `start`, `delete` and every `bootstrap-apache` mode.
- A failed `create` says what it left behind, such as the new user, and how to remove it.
- If Apache fails to start with a configuration that passed the check, the
  previous files are restored and Apache is started again. `httpd -t` does not
  find every error, such as overlapping `MDomain` names.
- A rollback is loud, because a person has to act. `deploy` exits with an error
  and ends with an `ACTION NEEDED` notice on stderr, also with `--json`. It names
  the site, says whether the other sites are up, shows Apache's error and gives
  the next step.
- The notice also goes to the system log, and every later `deploy` command
  repeats it until a restart succeeds. Output hidden by a script or Ansible must
  not hide the problem.
- The notice reaches people who did not see the command run: a message of the day
  in `/etc/motd.d`, shown at each login until it is resolved, and one mail to
  `root` per incident if the host has a `sendmail` command. Other local users can
  read the message of the day, so it names the site and the next step only;
  Apache's error goes to the mail and the log. A failure to notify is reported
  but never stops the rollback.
- If Apache does not start with the previous files either, the notice says first
  that all sites are down.
- The deliberate double restart stays.

**Evidence:** Tests with a failing check compare all files before and after for each command. `linux` tests use a broken custom fragment, and a configuration that passes `httpd -t` but does not start. Tests check the notice, its repetition and its removal.

<a id="t-16"></a>

### T-16: Use the operator's email address

Stories: US-07. Prerequisites: [T-02](#t-02).

Certificate warnings reach the person who runs the server.

- `bootstrap-apache --admin-email` is required the first time and stored in `/etc/deploy/config.json`.
- The first run names the Let's Encrypt terms and links to them.
- Generated configuration, including `MDContactEmail`, contains only that address.

**Evidence:** Rendering tests for fresh and upgraded hosts; no generated file contains the author's address.

<a id="t-17"></a>

### T-17: Restrict the server status page

Stories: US-07. Prerequisites: [T-02](#t-02).

Visitors and neighbours cannot read server internals.

- `/server-status` allows localhost only, unless `--ip` or `--additional-ip` adds addresses. `/server-info` is gone.
- `--all` no longer looks up the external IP unless combined with the IP option.
- The lookup result and all arguments must parse as addresses or networks; networks covering everything are refused.
- Proxied and static sites do not expose the page under their own hostnames.

**Evidence:** Rendering tests, a malformed lookup response, and a `linux` request through a site's hostname.

<a id="t-18"></a>

### T-18: retired

Was "Give each site its own certificate". The operator dropped it on 2026-12-17:
mail servers may use the shared certificate, and would lose their names from it.
`ssldomain.conf` keeps its single `MDomain` line. The ID is not reused.

<a id="t-19"></a>

### T-19: Confine Go services

Stories: US-08. Prerequisites: [T-01](#t-01), [T-12](#t-12).

A bug in a Go site has less to work with.

- New units set `NoNewPrivileges`, `PrivateTmp`, `PrivateDevices`, `ProtectSystem=strict`, `ProtectHome=tmpfs` with the site's home bound in, and an empty capability set.
- Paths are escaped for systemd.
- Existing units change only through a documented command, with a preview by `--configtest`.

**Evidence:** Rendering tests and `systemd-analyze verify` in the container. Running a service under systemd is checked there if possible, otherwise listed for the operator.

<a id="t-20"></a>

### T-20: Explain errors plainly

Stories: US-09. Prerequisites: none.

A beginner sees what is wrong and what to do.

- Expected errors, including missing files, permissions and invalid JSON, print a short message to stderr and exit 1.
- `--verbose` adds the traceback. With `--json`, the error is JSON.
- Live commands that need root say so before doing anything.

**Evidence:** CLI tests for each error type and for running without root.

<a id="t-21"></a>

### T-21: Write the safety guide and finish the docs

Stories: US-09. Prerequisites: [T-09](#t-09), [T-10](#t-10), [T-11](#t-11), [T-12](#t-12), [T-13](#t-13), [T-14](#t-14), [T-15](#t-15), [T-16](#t-16), [T-17](#t-17), [T-19](#t-19), [T-20](#t-20), [T-24](#t-24), [T-25](#t-25), [T-27](#t-27), [T-28](#t-28).

The documentation teaches the safe way and matches the tool.

- A one-page guide covers the topics listed in US-09, in language a 16-year-old can follow.
- All examples in `README.md` and `docs/` match current behaviour and follow the guide.
- Upgrade notes are complete, and `AGENTS.md` is updated where it describes generated forms.
- The version is raised with `uv version` to 2.0.0, because bootstrap now requires an email address.

**Evidence:** Every documented command is accepted by the parser; links are checked; the guide is reviewed against each criterion.

<a id="t-22"></a>

### T-22: Refuse system accounts in adopt

Stories: US-04. Prerequisites: [T-07](#t-07).

`adopt` cannot hand a site to an account such as `apache` or `grafana`.

- `adopt` applies the account check of `import`: `root` and `apache` are refused in every mode, accounts outside the host's normal user range in live mode.
- A refusal changes no file and runs no command. Existing records keep working.

**Evidence:** CLI tests for the names, and container tests with real accounts for the range.

<a id="t-23"></a>

### T-23: Store full paths of local sources

Stories: US-04. Prerequisites: [T-03](#t-03), [T-05](#t-05).

A site always updates from the repository it was made from, whatever the current directory.

- `create` and `adopt` store the full path of a `local_git` source given as a relative path or with `~`.
- `import` refuses such a path, because the file cannot say which directory it meant.
- `update` of an older record with such a path still works, and warns with the path it uses.

**Evidence:** CLI tests for each command. A container test creates a site from a relative path and updates it from another directory.

<a id="t-24"></a>

### T-24: Refuse dotfiles everywhere

Stories: US-02. Prerequisites: [T-02](#t-02), [T-08](#t-08).

No site publishes a dotfile unless the operator asks for it.

- Apache refuses hidden files and everything in hidden directories on the whole server, also for `custom` and hand-written sites and `/var/www/html`. The rule is in `macros.conf`, so no new file is needed. A hand-written site can allow a name explicitly.
- `go` and `wsgi` sites refuse addresses with a hidden name by default, because they run from a checkout. `--allow-dotfiles` lets them through for one site and is stored in the record.
- `proxy` sites pass all addresses to their backend.
- The top-level `/.well-known/` stays open everywhere, and certificate challenges still work.
- A site file written by this version must not stop Apache if `macros.conf` is older.
- A link with a normal name to a dotfile of the same owner is still served. The documentation says so.

**Evidence:** `linux` requests to real Apache for each site type, including a custom site without `Use ServeFiles`, the option, and older macros.

<a id="t-25"></a>

### T-25: Wait for the certificate

Stories: none. The operator asked for it after the
[diagnosis](../2026-12-17-double-restart/diagnosis.md). Prerequisites: [T-15](#t-15).

A new site has its certificate when `deploy` says that it is ready.

- If the active certificate has all names, Apache restarts once. A certificate that is already waiting gets active with that restart.
- Otherwise Apache restarts once. `deploy` then waits until the new certificate has all names and is complete, for up to 90 seconds, and reloads Apache once. This replaces the second restart and the pause of five seconds.
- `deploy` says what it waits for. It stops early if Apache reports an error from the certificate authority, such as a missing DNS entry, and shows the error.
- After the reload, `deploy` checks that Apache serves the new certificate for the site.
- A certificate that does not arrive is a warning, not an error, and causes no rollback: the site works as soon as the certificate does. The warning has the next step, also in the JSON output.
- If `deploy` cannot read the state of the certificate, it does what it did before: pause and second restart.
- Without certificates from Apache, for example in a test environment, nobody waits.
- Many commands one after another do not leave Apache stopped by systemd's limit of five starts in ten seconds.
- Ctrl-C while waiting leaves Apache running with the new configuration, and says what to do.

**Evidence:** Tests with real Apache and the test certificate authority of the diagnosis: fast, slow and refusing, with one and several new sites in a row, and a removed site. A check with systemd for the start limit. The documentation says what cannot be tested without Let's Encrypt.

<a id="t-26"></a>

### T-26: Write a changelog

Stories: none. The operator asked for it. Prerequisites: [T-15](#t-15),
[T-25](#t-25), for the entries about them; the rest can be written before.

An operator sees at a glance what a new version changes.

- `CHANGELOG.md` in the top directory summarizes what 1.1.0 changed since 1.0.5, and what 2.0.0 changes since 1.1.0, newest version first.
- Each version starts with its incompatible changes, clearly marked.
- It names the security problems that each version fixes, and what operators must do.
- It is short and links to the [upgrade guide](../../docs/06-upgrading-from-1.0.5.md) for the steps instead of repeating them.
- `README.md` links to it.

**Evidence:** Each entry is checked against the differences between the versions, and each ticket of a release is covered or left out on purpose. Links are checked.

<a id="t-27"></a>

### T-27: Fix the review findings about sites

Stories: US-02, US-05. Prerequisites: none. Findings: SE-01, SE-04 to SE-07 and SP-04 in the
[code review](code-review.md).

- A site cannot influence what `delete` saves outside its home, nor the commands that it prints.
- A checkout that the site replaced with a symbolic link publishes nothing that its user does not own.
- Log rotation works after `bootstrap-apache --all`.
- `--ip` and `--additional-ip` work on a server that never used `--all`.
- Nothing that a site chose reaches the terminal unescaped. `import` names settings that publish more than the default.

**Evidence:** A test for each finding fails before the change, with real accounts and real Apache where the finding needs them.

<a id="t-28"></a>

### T-28: Fix the review findings about commands

Stories: US-04, US-06. Prerequisites: [T-25](#t-25), [T-27](#t-27), because they change the same code. Findings: SE-03, SP-03 and the open ST findings in the [code review](code-review.md).

- Two commands at the same time cannot undo each other's checks: what a command reads and checks stays true until it has finished.
- A notice stays until its own problem is solved, also if another one follows.
- The accepted findings about code quality are fixed without changing behaviour.

**Evidence:** Tests run two real commands at once. All older tests pass unchanged, except where the criteria change behaviour.

<a id="t-29"></a>

### T-29: Fix the findings of the second review

Stories: those of the changed tickets. Prerequisites: [T-28](#t-28). Findings: the accepted ones of the second pass in the [code review](code-review.md).

- Each accepted finding is fixed, and no criterion of an earlier ticket breaks.

**Evidence:** A test for each finding about behaviour fails before the change.

## Notes

- T-13 archives the whole home, including tracked files. That makes larger
  backups than the story needs, but cannot miss anything.
- `SymLinksIfOwnerMatch` breaks sites that link to files owned by another user.
  T-09 mentions this in the upgrade notes.
- T-19 has steps that only a real server can confirm. They will be listed in
  `demo.md` as awaiting operator verification.
