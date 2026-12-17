# Decisions made while the operator was away

On 2026-12-17 the operator asked to complete the epic without them and to document the
decisions. This file lists what was decided from then on, newest last. The decisions of a
single ticket are in its [report](reports/).

**Not decided here:** nothing is pushed, tagged or released. That waits for the operator.

| # | Decision | Reason | How to change it |
|---|---|---|---|
| D-01 | 2.0.0 stays on the integration branch, also when everything is finished. | The operator decides about each push. "Complete the epic" does not mention publishing. | Say that it may be pushed. |
| D-02 | The complete container suite runs in four containers at once, with different test files. | One run takes half an hour, mostly the pause between two Apache restarts. The pause itself stays. | Run `tests/linux/run.sh`, which runs everything in one container. |
| D-03 | The test container starts with `--init`. | Four tests of `delete` failed at random. Finished background processes stayed visible to `ps`, because nothing in the container removed them. A trial with and without `--init` showed it. `deploy` was right. | Remove `--init` in `tests/linux/run.sh`. |
| D-04 | T-15 merged as its [report](reports/T-15.md) describes. Every command now stops if Apache's configuration was already broken, except `stop` and `delete --force`. | Otherwise the restart would take all sites down. | |
| D-05 | T-25 also brings the laboratory of the diagnosis up to date or removes it. `ty` reports seven problems there since T-15, because it replaces parts of the old code. | A check that always fails hides new problems. | |
| D-06 | The final review started before T-25 and T-21 were merged. What they add is reviewed afterwards. | It saves time, and its findings can be fixed while T-25 runs. | |
| D-07 | A third reviewer looks for security problems, besides standards and spec. | This is a security epic. | |
| D-08 | The findings are fixed in 2.0.0 as T-27 and T-28. SP-01, SP-02 and SE-02 go to T-25, which changes the same code. | Fixing findings is part of the approved workflow. They complete criteria of approved tickets and add no features. | |
| D-09 | T-25: the lock stays while `deploy` waits for the certificate, and a certificate that does not come is a warning with exit status 0. | Another restart can make mod_md lose its order. The site itself is set up and stays. | |
| D-10 | T-28 fixes the findings about code quality except ST-11 and the rest of ST-13. | These two only move code. | |
| D-11 | The Podman machine has 12 processors and 16 GB of memory. | The operator asked for it. Before, it had 6 processors and 2 GB, which is too little for several containers at once. | `podman machine set`, while the machine is stopped |
| D-12 | One lock for the whole of each changing command. A command waits for at most 30 minutes, not 5. | `create` and `delete` can take minutes. Giving up changes nothing. | `WAIT_MINUTES` in `command_lock.py` |
| D-13 | The findings of the second review are ticket T-29. | Same reason as D-08. | |
| D-14 | T-29, T-26 and T-21 are merged one after the other with the host checks. The container suite runs once, on the final result. | T-26 and T-21 change only documentation, the version and tests. | |
| D-15 | No third review of T-29. | It is small, each change has a test that failed before, and it only makes checks stricter. | `git log --grep "T-29"` shows it |
