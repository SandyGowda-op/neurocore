# Results log

One dated entry per measured result. Each entry records the commit, the
simulator version, the exact commands, the numbers, and the limits, so any
result can be reproduced from its entry alone. Entries are not edited after the
fact; a later result gets a new entry that refers back.

Labels: **MEASURED** = run on the stated commit and tools.
**PREDICTED** = estimated, not run. **VERIFIED-HERE** = run in the development environment only, not yet on the author's machine.

| Date | Entry | Headline |
|---|---|---|
| 2026-11-27 | [Digit recognition, dense vs 2:4 per tile](2026-11-27-digits-sparsity.md) | All tiles 2:4: 1.31× fewer cycles per image (4,573 → 3,488), 95.8% vs 96.4% accuracy, chip bit-exact on 360/360 at every point |
| 2026-11-28 | [Fashion-MNIST: which tiles should go 2:4?](2026-11-28-fashion-tile-policy.md) | Without retraining, accuracy-aware tile choice keeps 85.1 ± 0.3% vs 72.1 ± 5.2% for magnitude at 75% 2:4 tiles (5 seeds); on chip 83.1% vs 75.7% at the same cycles; 5,760/5,760 bit-exact |
| 2026-11-28 | [Where a job's cycles go; DMA at one beat per cycle](2026-11-28-dma-one-beat-per-cycle.md) | Scratchpad took a 64-bit beat every 3 cycles; even/odd bank halves fix it: jobs 891/674 → 771/570, digits 1.31× → 1.34× (3,973 → 2,968 cycles/image), all bit-exact |
| 2026-11-28 | [2:4 start-up: operands captured during the DMA](2026-11-28-sparse-operand-capture.md) | 69-cycle copy into the 2:4 operand registers removed: 2:4 job 570 → 504, per-job 1.53×; digits 1.51× (3,973 → 2,638 cycles/image), Fashion 1.52×, all bit-exact |
| 2026-11-28 | [Synthesis: area −18%, first whole-design clock estimate](2026-11-28-synthesis-area-timing.md) | 284,411 → 232,321 µm² (unused 2:4 scratchpad removed); a yosys-slang-only bug fixed; with load buffering (`BUFFER=1`) the whole accelerator meets 10 ns, ≈217 MHz pre-layout |
| 2026-11-28 | [Job queue and background write-back](2026-11-28-job-queue-background-writeback.md) | One job queued, write-back overlaps the next job's fetch + DMA, read-after-write-back guard: 62 of 64 write-back cycles hidden per job; digits 3,661 / 2,326 cycles/image (1.57×), −8 to −12%, bit-exact 360/360; +1.1% area |
| 2026-11-28 | [Double-buffered operands](2026-11-28-operand-double-buffering.md) | Next job loads while the current one computes: a job behind another costs its compute + 1 cycle (582 / 327 vs 709 / 442); digits 3,041 / 1,765 cycles/image (1.72×), −17 to −24%, bit-exact 360/360; +25% area (buffered), ≈220 MHz unchanged |
| 2026-11-29 | [Cycle-budget compiler](2026-11-29-cycle-budget-compiler.md) | Budget in cycles/µs per image → fewest 2:4 tiles that fit, fine-tuned; chip cycles equal the prediction in all 5 runs; fine-tuned accuracy flat (86.7–86.9%), no-fine-tune accuracy-aware 84.6% vs magnitude 77.1% at the same budget |
| 2026-11-29 | [8 MAC lanes (build option)](2026-11-29-eight-mac-lanes.md) | 8 lanes per subsystem: digits 3,041 / 1,765 → 751 / 702 cycles/image, but jobs become load-bound and the 2:4 advantage drops from 1.72× to 1.07×; +46.5% area, ≈178 MHz (was ≈220) |
