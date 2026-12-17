# Decisions made while the operator was away

On 2026-12-17 the operator asked to complete the epic without them and to document the
decisions. This file lists what was decided from then on, newest last. The decisions of a
single ticket are in its [report](reports/).

**Not decided here:** nothing is pushed, tagged or released. That waits for the operator.

| # | Decision | Reason | How to change it |
|---|---|---|---|
| D-01 | 2.0.0 stays on the integration branch, also when everything is finished. | The operator decides about each push. "Complete the epic" does not mention publishing. | Say that it may be pushed. |
| D-02 | The complete container suite runs in four containers at once, with different test files. | One run takes half an hour, mostly the pause between two Apache restarts. The pause itself stays. | Run `tests/linux/run.sh`, which runs everything in one container. |
