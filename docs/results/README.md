# Results log

One dated entry per measured result. Each entry records the commit, the
simulator version, the exact commands, the numbers, and the limits, so any
result can be reproduced from its entry alone. Entries are not edited after the
fact; a later result gets a new entry that refers back.

Labels: **MEASURED** = run on the stated commit and tools.
**PREDICTED** = estimated, not run.

| Date | Entry | Headline |
|---|---|---|
| 2026-11-27 | [Digit recognition, dense vs 2:4 per tile](2026-11-27-digits-sparsity.md) | All tiles 2:4: 1.31× fewer cycles per image (4,573 → 3,488), 95.8% vs 96.4% accuracy, chip bit-exact on 360/360 at every point |
