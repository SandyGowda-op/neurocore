# 2026-11-28: synthesis after the DMA and 2:4 changes; area −18%, first whole-design clock estimate

**Status:** MEASURED on the author's machine (OSS CAD Suite: Yosys with the
slang front-end, OpenSTA; Nangate45 typical; `scripts/synth_nangate.sh`). The
area results were cross-checked in a second environment (Yosys 0.71, YoWASP
build, slang built in), which agreed within 0.6%.
**Commits:** `d8584ba` (area), `c7a62d4` (adds the `BUFFER=1` option; timing).
Comparison baseline: `3e54bee`, the last commit before the 2026-11-28 DMA and
2:4 changes.
**Follows:** [DMA](2026-11-28-dma-one-beat-per-cycle.md) and
[2:4 start-up](2026-11-28-sparse-operand-capture.md). Both changed hardware,
and synthesis had not been run since write-back.

## 1. A synthesis-only bug

The first synthesis of the 2:4-capture commit failed in yosys-slang with
`cannot infer memory from a variable despite 'ram_style' attribute`.

- **Cause:** testbench helper tasks (`poke`/`peek`) had been added inside
  `scratchpad_bank`. They write the bank's storage, which an `always_ff`
  block also writes, so the storage can no longer be inferred as a memory.
- **Why it slipped through:** Icarus 12 and 14, Verilator lint, and plain
  slang (`pyslang`) all accepted the code; only the synthesis front-end
  rejects it.
- **Fix:** the helpers moved into the one testbench that uses them.
- **Process change:** RTL changes are now also synthesised with yosys-slang
  before delivery, not just simulated and linted.

## 2. Area

Whole accelerator, author's toolchain, descriptor memory as an SRAM black box:

| Commit | Area (µm²) |
|---|---|
| `3e54bee` (before the 2026-11-28 changes) | 284,411 |
| `d8584ba` (after) | **232,321 (−18.3%)** |

Attribution, from per-module areas in the second environment (295,229 → 233,648
there, −20.9%; the two tool versions differ slightly in absolute numbers):

| Change | Area effect |
|---|---|
| one-beat DMA: even/odd bank halves, pipelined controller | −4,600 µm² (each bank's read path got smaller) |
| 2:4 operands captured from the DMA write stream | +12,500 µm² (a second write path into ~3,000 register bits) |
| 2:4 scratchpad removed, since nothing read it after the capture change | −66,000 µm² |

Before the capture change, the 2:4 path held every operand twice: once in its
scratchpad and once in the operand registers the engine actually reads. It
now holds them once. The scratchpad is built only in the `-DSPARSE_READBACK`
negative-control build. Cycle counts are unaffected: neurocore regression
40/40, neurocore-accel 23/23.

## 3. Timing: making whole-design timing mean something

Unbuffered, as all earlier runs were, the worst slack was **−24.6 ns** before
the changes and **−75.3 ns** after. The critical paths are only about
5 gates deep, but one gate drives about 2,800 fF (roughly a thousand inputs)
and the next about 1,100 fF. In the second environment's netlist, the largest
nets are the write-back read-index bits, which select one of 64 64-bit results
and drive about 4,300 fF each. That logic dates from the write-back change.

Yosys picks each gate for its logic function only and never sizes or buffers
for load. So whichever small gate lands on the biggest net sets the slack,
and unrelated changes swing it by tens of nanoseconds. The number says little
about the design.

`synth_nangate.sh` now has `BUFFER=1`, which passes ABC a constraints file
(driving cell `BUF_X4`, output load 3 fF) so that it buffers and sizes gates.
The default is unchanged, so earlier numbers stay comparable.

| `accelerator_top`, 10 ns target | unbuffered | `BUFFER=1` |
|---|---|---|
| area | 232,321 µm² | 243,460 µm² (+4.8%) |
| worst slack | −75.3 ns | **+5.4 ns** |
| Fmax | (not meaningful) | **≈ 217 MHz** (pre-layout) |

With buffering, the worst path is about 4.6 ns: a register, a chain of
`BUF_X1` stages (≈0.08 ns each) fanning a signal out, a few levels of logic
and muxing, and another buffer chain. This is the first whole-accelerator
clock estimate in the project. It is pre-layout: no wire capacitance, no
placement, an ideal clock, the typical corner and ABC's simple buffering. A
placed and routed design will be slower, by an unknown amount.

Dispatch control (descriptor fetch unit 5,147 µm² + controller 2,280 µm² +
sequencer ≈92 µm²) is unchanged and is now 3.2% of the accelerator area, up
from 2.7%, because the rest shrank.

## Limits

- Everything here is post-synthesis and pre-layout; timing uses one corner
  and no wire model.
- The area attribution comes from the second environment's per-module report.
  The author's report confirms the total change, not each line.
- Scratchpads and operand registers are synthesised as flip-flops (no SRAM
  macros), and they dominate the area. Real SRAM macros would change the
  picture.

## Reproduce

```sh
git checkout c7a62d4
sh scripts/synth_nangate.sh accelerator_top 10              # area, unbuffered timing
BUFFER=1 sh scripts/synth_nangate.sh accelerator_top 10     # area with buffers, timing estimate
git worktree add -f /tmp/nc_before 3e54bee && (cd /tmp/nc_before && sh scripts/synth_nangate.sh accelerator_top 10)
```

## Next

- With a working clock estimate, cycles can now be turned into an estimated
  time per image (pre-layout): digits all-2:4 at 2,638 cycles is ≈12 µs at
  217 MHz.
- An OpenROAD placement and routing run would replace the estimate with a real
  post-layout figure.
- The write-back read index has the highest fanout in the design. A registered
  or banked result read would shrink that cone.
