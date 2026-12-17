# Code review of the epic

Reviewed from the starting commit `5996a9a`. The first pass covers everything up to the merge of
T-15 (`fa5ae41`). T-25 and T-21 are reviewed when they are merged.

## Standards

| # | Finding | Kind | Resolution |
|---|---|---|---|
| ST-01 | `ty check` fails with 7 errors in the laboratory of the double restart. | Violation | open: part of T-25 |
| ST-02 | `AGENTS.md` does not list `Define allow-dotfiles-<hostname>` and `Define refuse-dotfiles-<hostname>`. | Violation | open: part of T-21 |
| ST-03 | Nothing calls `existing_ssldomain_hostnames`, `merge_hostnames`, `write_tls_state` and `project_type_to_command_name`, or reads `CommonOptions.verbose`. All are older than the epic. | Dead code | open |
| ST-04 | `ApacheService.is_running()` returns `"up"`, `"down"` or `"unknown"`, so it is always true as a condition. `Incident.sites` has the same value but describes Apache. | Judgement | open |
| ST-05 | The output of results, text and JSON, is written out in each command. | Judgement | open |
| ST-06 | `reporter.step(...) if reporter else _noop_context()` appears about 80 times, with three copies of `_noop_context`. | Judgement | open |
| ST-07 | The three types with a checkout have no common type. About 18 `isinstance` checks list them. | Judgement | open |
| ST-08 | Small duplicates: forced warnings, the name of a Go binary, opening untrusted files, ignoring Ctrl-C. | Judgement | open |
| ST-09 | `apache_change.py` looks for `"delete "` in a command text, and `adopt` is made from `create` by replacing a word. | Judgement | open |
| ST-10 | `clashes.py` uses tuples of three values where a small type would say more. | Judgement | open |
| ST-11 | `show`, `export` and `import` are in `cli.py`, the other commands in `command_handlers.py`. | Judgement | open |
| ST-12 | `run_bootstrap` gets `mode_ip_only` and `look_up_ip`, and one follows from the other. | Judgement | open |
| ST-13 | `delete_project` has about 130 lines. | Judgement | open |
| ST-14 | `CommandRunner.note` uses plain `print`, so a lost terminal can stop a command halfway. | Judgement | open |
