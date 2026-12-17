# Code review of the epic

Reviewed from the starting commit `5996a9a`. The first pass covers everything up to the merge of
T-15 (`fa5ae41`). A second pass covers T-25, T-27 and T-28.

## Standards

| # | Finding | Kind | Resolution |
|---|---|---|---|
| ST-01 | `ty check` fails with 7 errors in the laboratory of the double restart. | Violation | fixed in T-25, which removed the laboratory |
| ST-02 | `AGENTS.md` does not list `Define allow-dotfiles-<hostname>` and `Define refuse-dotfiles-<hostname>`. | Violation | open: part of T-21 |
| ST-03 | Nothing calls `existing_ssldomain_hostnames`, `merge_hostnames`, `write_tls_state` and `project_type_to_command_name`, or reads `CommonOptions.verbose`. All are older than the epic. | Dead code | fixed in T-28 |
| ST-04 | `ApacheService.is_running()` returns `"up"`, `"down"` or `"unknown"`, so it is always true as a condition. `Incident.sites` has the same value but describes Apache. | Judgement | fixed in T-28 |
| ST-05 | The output of results, text and JSON, is written out in each command. | Judgement | fixed in T-28 |
| ST-06 | `reporter.step(...) if reporter else _noop_context()` appears about 80 times, with three copies of `_noop_context`. | Judgement | fixed in T-28 |
| ST-07 | The three types with a checkout have no common type. About 18 `isinstance` checks list them. | Judgement | fixed in T-28 |
| ST-08 | Small duplicates: forced warnings, the name of a Go binary, opening untrusted files, ignoring Ctrl-C. | Judgement | fixed in T-28 |
| ST-09 | `apache_change.py` looks for `"delete "` in a command text, and `adopt` is made from `create` by replacing a word. | Judgement | fixed in T-28 |
| ST-10 | `clashes.py` uses tuples of three values where a small type would say more. | Judgement | fixed in T-28 |
| ST-11 | `show`, `export` and `import` are in `cli.py`, the other commands in `command_handlers.py`. | Judgement | declined: only moves code, and makes the history harder to read |
| ST-12 | `run_bootstrap` gets `mode_ip_only` and `look_up_ip`, and one follows from the other. | Judgement | fixed in T-28 |
| ST-13 | `delete_project` has about 130 lines. | Judgement | partly fixed in T-25, which split it. The rest stays: the order of its steps matters and is easier to check in one place |
| ST-14 | `CommandRunner.note` uses plain `print`, so a lost terminal can stop a command halfway. | Judgement | fixed in T-28 |

## Spec

No criterion is missing entirely. Checked without findings: T-01 to T-12, T-14, T-16, T-19, T-20, T-22 to T-24.

| # | Severity | Ticket | Finding | Resolution |
|---|---|---|---|---|
| SP-01 | High | T-15 | Ctrl-C while Apache restarts for a successful `create` ends with advice to remove the new account. Following it deletes a live site without a backup. | fixed in T-25 |
| SP-02 | Medium | T-13, T-15 | An interrupted `delete` does not say that the site is offline and how to bring it back. | fixed in T-25 |
| SP-03 | Low | T-15 | A second problem replaces the notice of the first one, which is then no longer repeated. | fixed in T-28 |
| SP-04 | Medium | T-17 | `--ip` and `--additional-ip` fail on a server that never used `bootstrap-apache --all`, because `httpd.conf` has no line to replace. docs/01 says that they work. | fixed in T-27 |

Not asked for, and kept, because the reports explain them and they do no harm: more limits for
`go` services than T-19 lists, the lock, the search for killed commands and the check in `stop`
(T-15), refusing a shared account in `create` (T-11), refusing query strings in sources (T-10).

## Security

A third reviewer looked for what an attacker or a mistake can still do. "Proven" means: run as
root in the test container.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| SE-01 | High, proven | A site replaces its checkout with a symbolic link. `delete` then saves the target too, and prints `rm -rf` for it, not quoted. So the operator can delete other data or run a command of the site as root. A link to `/`, or one that leads nowhere, keeps the account. | fixed in T-27 |
| SE-02 | High, proven | The same as SP-01. A second `create` of the same site, started at the same time, gives the same wrong advice. | fixed in T-25 |
| SE-03 | Medium, proven | Commands read and check before they take the lock, and `delete` gives it back early. Two `create` at once can use the same host name. `restart` during `delete` brings the site back while it is removed. | fixed in T-28 |
| SE-04 | Medium, proven | A checkout replaced with a symbolic link publishes files of others that Apache can read. Inside the checkout, such links are refused. | fixed in T-27 |
| SE-05 | Low | `bootstrap-apache --all` names a directory for old logs that nothing creates, which probably stops log rotation. | fixed in T-27 |
| SE-06 | Hardening | `import` does not point out `allow_dotfiles` and `directory_listing` in a record from somebody else. | fixed in T-27 |
| SE-07 | Hardening | A warning prints paths that the site chose without escaping them. | fixed in T-27 |

Found sound: Git and permission changes in checkouts, the rollback, notices, how backups are
written, validation, service units, the status page, hidden credentials, `export`.

## Second pass: Standards

| # | Finding | Kind | Resolution |
|---|---|---|---|
| ST-15 | The notice after a failed `bootstrap-apache` leaves out options. Following it removes addresses from the list of the status page. | Duplicated text of a command | fixed in T-29 |
| ST-16 | `_has_account` repeats `_find_account`, and three warnings do not use `warn`. | Judgement | fixed in T-29 |
| ST-17 | A test helper nobody uses, and an older test that `test_two_commands.py` covers better. | Judgement | fixed in T-29 |
| ST-18 | Four test files have their own `wait_until`. | Judgement | declined: five lines, with different limits |

## Second pass: Spec and security

No criterion of T-25, T-27 and T-28 is missing. "Proven" means: run in the test container.

| # | Severity | Finding | Resolution |
|---|---|---|---|
| SE-08 | Medium, proven | A visitor writes text into Apache's log that `deploy` takes for an answer of the certificate authority. It appears in a warning, or `deploy` hangs with the lock. Needs a refused certificate at that moment. | fixed in T-29 |
| SE-09 | Medium, proven | `stop` calls a running command killed and removes its note. | fixed in T-29 |
| SE-10 | Low to medium, proven | SIGTERM or a lost connection ends `create` and `update` without a message. | fixed in T-29 |
| SE-11 | Low | The user `apache` can make `deploy` read a certificate file for minutes. | fixed in T-29 |
| SE-12 | Hardening by the reviewer. Proven afterwards, so: medium | A site renames a directory of root in its home, and `delete` prints `rm -rf` for what a link in it leads to. | fixed in T-29 |

SE-08, SE-09 and SE-11 exist only in code that was never released.
