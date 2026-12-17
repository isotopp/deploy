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
