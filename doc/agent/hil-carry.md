# HIL carry-chain self-check

Design for a hardware-in-the-loop test (see [testing.md](testing.md)) that
needs no wires between header pins. It checks itself: the reference is the
design's own arithmetic, never a captured output. Toolchain for every
measurement below: nextpnr b4faf934, Yosys 0.70+ fbe6f4d66, Apicula e6dc4a6.
Each rig result is one load.

## `carry-crt`: carry chains checked by arithmetic

Hardware is the only oracle when the chipdb and the simulation are wrong in the
same way, as in #514 and #541.

**Design.** `examples/hil/carry-crt.v`, module `carry_crt_test`, report 3 bits,
reference `0x7`:

- **CRT** (#514's `rad_min.v` datapath): a counter sweeps 0..N-1 once,
  N = 2·3·5·7·11·13·17 = 510510. Its residues `cnt % p` are registered and
  rebuilt into `sum(r_p * E_p) mod N`, which the Chinese remainder theorem says
  is `cnt` again. `pass[0]`: never mismatched.
- **Chunked add** (#541): a 48-bit `A + B` of two LFSRs in 2-bit chunks, the carry between
  chunks through a flip-flop so nothing merges them into one chain. Each chunk
  starts with a carry-from-logic head. Checked against the same sum computed in
  one piece. `pass[1]`: never mismatched.
- `pass[2]`: the sweep finished.
- Every register is enabled once in 16 clocks (one sweep is 0.3 s at 27 MHz).
  The CRT paths miss 27 MHz by nextpnr's own timing (about 22 MHz), and a slow
  path must not pass for a wrong carry.
- The carry flip-flops between chunks have no enable: a carry moves one chunk
  per clock, and the check samples 15 clocks after the operands change. Over
  the LFSRs' whole period (2^24 - 1 steps) the longest run of propagating
  chunks is 12, so no carry needs more than 13 clocks (counted by simulation,
  `ripple.py` in the stage-2 evidence).

**Build.** `synth_gowin -nodsp` for this test only:
`hil-carry-crt-%-synth.json: YOSYS_FLAGS += -nodsp`. Measured: with DSP
products, shifted-add products, or unregistered residues, the design no longer
caught #514 (below). `-nodsp` must not reach the DSP tests, so `carry-crt` is a
batch of its own, listed directly in `HIL_BATCHES_*` for tangnano9k,
tangnano20k and primer25k. Size on the GW1N-9C: 2926 LUT4 (33 %) + 1978 ALU
(30 %).

**Diversity.** One placement per run. The `-r` seed changes every CI run, which
over time covers placement-dependent bugs. Both bugs are placement-dependent
in this design (below): a single run catches #514 in about 3 of 5 placements.

**What it catches** (measured on the rig):

| build | 9K | 20K | 25K |
|---|---|---|---|
| nextpnr main, seed 1 | 0x7 | 0x7 | 0x7 |
| nextpnr main, 20K seeds 2–5 | | 0x7 ×4 | |
| main with nextpnr #1736 (175787b2) reverted, the #514 bug, seeds 1–5 | | 0x7, 0x6, 0x6, 0x7, 0x6 | |
| #541 emulated (below), seeds 1–5 | | 0x5 ×5 | |

The design stage's prototype with 4-bit chunks failed with #1736 reverted at
seed 1 (0x6, reloaded in stage 2); with 2-bit chunks seed 1 passes, so the
#514 catch depends on placement too.

- #514 is fixed on nextpnr main; the test is a regression guard. The issue's
  kit `rad_min_uart` agrees: main passes, the reverted build fails with the
  issue's 2/7 signature.
- #514's "residual" 8-port `crtb_9699690` passed seeds 1–6 on the 20K. nextpnr
  times it at 16.8–18.5 MHz against the 27 MHz clock. Inferred, not proven: the
  residual is a timing violation, not a carry bug.
- #541 is fixed by nextpnr 6030081a. Emulated pre-fix by setting
  `RAW_ALU_LUT` of every carry-from-logic head (`*_HEAD_ALULC`,
  `CIN_NETTYPE=LOGIC`) back from `0x000a` to `0x505a` in the routed JSON, which
  is that commit's diff. With 4-bit chunks this was caught in 1 of 4
  placements (`0x5`). Bisecting the heads: the leak comes from heads whose west
  ALU5 is empty; heads next to another chain's tail did not leak. Hence 2-bit
  chunks, for more heads (23 carry-from-logic heads).

**Gate on the #541 part** (decided by the coordinator): stage 2 measured the
emulated #541 with 2-bit chunks over 5 seeds on the 20K: caught in 5 of 5
(`0x5`), with every seed's unpatched build at `0x7`. The chunked add stays.
