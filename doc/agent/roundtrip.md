# Round-trip equivalence test

Design for a property test that needs no IDE and no board: random RTL goes
through Yosys `synth_gowin` → nextpnr → `gowin_pack` → `gowin_unpack`, and the
unpacked netlist is proven equivalent to the synthesised one. Status:
implemented in `tools/roundtrip.py` and `tests/test_roundtrip.py`. Measurements
below were made on Yosys 0.71+130, nextpnr b4faf934 and Apicula e6dc4a6.

The tiled fuzzer ([tiled-fuzzer.md](tiled-fuzzer.md)) compares against the
vendor, but only for primitives it instantiates and pins by hand. It never sees
what Yosys infers or what nextpnr rewrites (constant ALUs, IOB register packing).
The round trip covers that, with the synthesised netlist as the specification.
Until now the only round-trip check was the "Sanity check" step in
`toolchain.yml`, which asserts that a DFF and a BUF exist.

Prior art: mfatgg's out-of-tree harness (github.com/mfatgg/fpga-bitstream-check,
MIT), which pairs FFs and ALUs through `NEXTPNR_BEL` and runs `equiv_simple`. It
found the #541 carry head and the #514 residual. #594 and #595 were its unpack
fixes; #585 lists the remaining gaps.

## Generator

`tools/roundtrip.py`, with Hypothesis strategies (drawn like `ps.draw` in
`tools/primitive_strategies.py`) that build a small RTL AST and write it as
Verilog. Four groups, each one test id:

- `logic`: LUT/MUX trees, wide functions, constants.
- `alu`: `+`, `-`, compares, counters, constant operands. This exercises
  nextpnr's constant-ALU rewrite, where #514 and #541 lived.
- `ff`: every DFF kind Yosys infers (edge, CE, sync/async set/reset), and INIT
  (Yosys carries it in the kind: `reg q = 1` becomes DFFS). Each register pair
  is compared on its kind and INIT, CE aside, before the cut.
- `ioreg`: registers next to IBUF, OBUF and IOBUF.

Each design also draws the nextpnr seed, its pins (from `tiled_fuzzer`'s
`package_pins`) and one of `ireg_in_iob`, `oreg_in_iob`, `ioreg_in_iob`. All
three are needed: nextpnr packs `ireg` only into IBUFs, `oreg` only into OBUFs
and `ioreg` only into IOBUFs (read from nextpnr `pack_io.cc`, lines 593–655 at
b4faf934). Synthesis runs with `-nodsp -nobram -nolutram`; BSRAM, LUTRAM and
DSP need memory models on both sides and come later, if ever.

Rejected: Yosys-side random cells (`test_cell`). They give one cell per module
and no composition.

## Equivalence

Register correspondence plus one SAT miter per design:

1. Pair flip-flops through `NEXTPNR_BEL` in the pnr JSON.
2. Cut both netlists at the flip-flops, in Yosys JSON rather than by regex on
   Verilog: Q becomes a primary input; D, CE, CLK and SR become outputs. A pin
   one side lacks becomes its neutral constant.
3. Map the unpacked pads to design ports through the IOB bels.
4. Elaborate each side with Yosys' `cells_sim.v`, and `cells_xtra_*.v` as
   blackboxes. No Apicula-side models, so a port mismatch like #288 shows.
5. `setundef -undriven -anyseq` on each side. An undriven net is then free, so it
   can never be "equal undef" on both sides. Without it, an unpack gap gives a
   vacuous proof.
6. `miter -equiv` and `sat -prove`.

A gold register with no counterpart in the bitstream fails on its own (#668).
A gold output buffer driven only by `x` is a don't-care: nextpnr may drop it,
as it does for a register that only feeds itself and has no INIT.

Rejected: `equiv_make`/`equiv_simple` as the main check. It scales better but
gives no input vector and is incomplete on deep carry chains: on #514's
crtb_9699690 (1060 FFs, 3259 ALUs) it left 316 of 3336 points unproven; those
checked one by one with SAT so far all prove. It is the route for kit-sized
designs, as a follow-up. A whole-design `sat -tempinduct` cannot reach deep
states.

### Report and xfail signatures

A failure reports, for each differing point: the gold register or port with its
RTL `src`, the gate's tile, the input vector, and the undriven gate wires in its
cone, each with its class or `unclassed`. `gaps()` sorts the undriven wires
into #585's four classes and one of #685's:

- long wires and the clock network, by name (`LT`/`LBO`/`LB`; `SPINE`, `GT`,
  `GB`, `GBO`): unpack decodes the tap onto a long wire (`LT<-A6`) but not its
  run (`LT->LB`), and none of the clock network;
- empty tiles and alone-node fuses, by the bitstream (`undecoded()`): the
  tile the wire starts in selects exactly one source by `gowin_pack`'s rule
  (the pip's fuses plus the alone-node fuses of the sources not taken), but
  unpack's rule (pip fuses alone, tiles with a fuse set) selects none;
- node aliases (#685): unpack writes a node's wires as `` `define `` aliases
  of one root wire, but names an alias in a cell port without the backtick,
  so Yosys makes it a net of its own. On GW5A-25A every IOBB port is one. The
  chip databases of GW1N-9C and GW2A-18C have such ports too (BSRAM, DSP,
  rPLL, CLKDIV), which the generator doesn't make.

Only a net's roots are classed: its wires that no decoded pip drives. A net
whose own source pip is missing, but that feeds `LT02` through a decoded pip,
is not a long-wire gap.

A point is classed `unpack-gap` only if its gate value depends on wires of
#585's classes: two copies of the gate netlist, each with its own free values
for them, differ there (`dependent()`). `node-alias` is tested the same way
on the points left. Every other undriven
wire is shared by both copies, so a point that depends on it is unexplained:
a pip that `gowin_pack` drops, or a chain head that reads its carry-in
(#541's `0x505a` head did). Three sabotage runs check this, the last one
`lost-alu` (below):

- unpack's RAW ALU decode with a wrong carry-out: `alu` fails hard on both
  devices. The first classifier excused it as a gap, through the chain head's
  undriven carry-in.
- `gowin_pack` dropping the first pip that carries a signal into a 2-hop
  wire: every group fails hard on both devices. Of the 7 designs it broke in
  GW1N-9C `logic`, the classifier of 96a2ed0, which excused any undriven
  net, xfailed all 7; this one leaves 6 unexplained. The seventh dropped the
  only pip of its tile, so the wire reads the tile's default source on the
  chip, and unpack's empty-tile gap hides it.
- the ALU mode of slice 1 (ALU2/3) lost, on either side: `gowin_pack` not
  writing `MODE=ALU`, or `gowin_unpack` skipping its ALU decode. On GW1N-9C
  `alu` (seed 6, 12 designs) both fail hard, 10 designs each, with every
  missing ALU unexplained. The first `lost-alu` rule (no ALU cell at the bel)
  xfailed both as #685; the kind now reads the slice's mode fuses.

Classified points are dropped and the miter rerun, so a known gap in one point
cannot hide a miscompute in another. A miscompute in a point that also depends
on a gap stays hidden until that gap is fixed, and so does a `gowin_pack` bug
on a long wire, a clock wire, or one that leaves a tile empty.

`tests/test_roundtrip.py` xfails a group only if every failure has a kind in
its `KNOWN` map:

| kind | signature | issue |
|---|---|---|
| `unpack-gap` | the point's gate value depends on undriven wires of #585's classes | #585 |
| `lost-iob-reg` | the gold register nextpnr packed into a pad's IOLOGIC (`IREG_TYPE`/`OREG_TYPE`/`TREG_TYPE` of its kind, on its Q or D net) has no counterpart | #668 |
| `iobuf-elvds` | a buffer on either pad of a tile whose IOBB fuse table has a key that is `IOBUF_MIPI_LP=ENABLE` alone (every top-row I/O tile of GW1N-9C) has no twin, and the tile unpacks as one `ELVDS_<type>` on pad A | #672 |
| `lost-alu` | the gold side's cone has an ALU with no unpacked ALU at its bel, and its slice's `CLS` fuses, parsed as unpack parses them, have `MODE_5A_<k%2>=ALU` and not `MODE=ALU` (the GW5A encoding, which unpack doesn't read). A missing ALU whose slice has no such fuse is unexplained | #685 |
| `node-alias` | the point's gate value depends on a `` `define `` alias a cell port names without the backtick | #685 |
| `unbonded-pad` | the unpacked netlist has an output buffer on a pad the package doesn't bond (GW5A-25A's IOB65B, set in every bitstream, the IDE's too) | #685 |

For #672 the checker drops the tile's ELVDS cell and checks each buffer, on
either pad, on its own pad's wires (the `IOBA` or `IOBB` bel's port map). With
buffers on both pads, the one ELVDS cell sits on pad A's wires and stands for
both.

An unpacked `ALU` has no `I2` port: its `C` input (LUT input 2) is internal,
and Yosys' `ALU` models every `ALU_MODE` with `C=1` (its MULT computes
`(I0&I1)^I3`, which the LUT gives only with `C=1`). After decoding,
`gowin_unpack` (`check_alu_c()`) follows each ALU's `C` wire through the
module's assigns and prints `WARNING: ALU_C: <cell> (ALU_MODE <n>): C (<wire>)
resolves to <net>, not VCC` unless it ends at `1'b1`. It declares the `C` wire
in any case, so a `C` with no decoded pip is an undriven net of `gate.json`.

The round trip fails hard on that warning. `check()` reads it from `flow.log`,
marks the `C` wire `keep` so elaboration's `opt_clean` does not drop it (nothing
reads it), and passes its bit to `gaps()`: the warning is `unpack-gap` when
that net is undriven through one of #585's classes, and unexplained otherwise,
so a pack that stops tying `C` high is caught. Inferred, not measured here:
a vendor MULT, whose `C` the IDE ties to GND
(`PLACEROUTE::RouteCommon::routeVccForOneAlu` @0x28823b4, IDE 1.9.10.03),
would warn and cannot be expressed in Yosys' `ALU`.

Anything else fails hard, even while those issues are open. Each group run also
runs a mutation control on the first design, in index order, that proves: it
inverts a LUT in the unpacked netlist and expects an unexplained failure, which
keeps the check from going vacuous. A LUT can be dead logic: at seed 3 the
first LUT of an `alu` design was an ALU's G half that fed only an unused
carry-out, and inverting it proved. So the control tries the LUTs in order, at
most 8, until one fails unexplained, and records every LUT it tried. If none
does, or the control raises, it moves on to the next design that proved. The
last control tried is reported; if it is an error, the group fails. A control
that is an error keeps its netlists.

A design that proves, and a control that fails as it should, keep only
`design.json`, `top.v` and `result.json` (`--keep` keeps everything). The
netlists are about 12 MB per design.

## CI

A new dev-only `roundtrip (<device>)` job in `toolchain.yml`, in
`container: pepijndevos/apicula` with `needs: build-tools` and the wheel's
chipdb, like `fuzz`:

| job | needs IDE | needs tools | produces |
|---|---|---|---|
| example | no | yes | bitstreams, sanity unpack |
| fuzz | yes | yes | fuzz reports |
| roundtrip | no | yes | counterexample reports |

`pytest tests/test_roundtrip.py --device <dev> --roundtrip-jobs $(nproc)`, 25
designs per group per device (fewer after duplicates are dropped). Measured
here with 4 jobs: 79 s on GW1N-9C, 140 s on GW2A-18C, for all four groups.
Per small design: synth 0.3 s, pnr 0.2 s (GW1N-9C) or 2.5 s (GW2A-18C), pack
0.4–1 s, unpack 1.1–3.4 s, check 1–2 s.

On master (e6dc4a6, nextpnr b4faf934) both devices give the same counts with
`--roundtrip-seed 0`: `logic` proves 23 of 23 and passes; `alu` proves 9 of
24 and xfails with #288 and #585; `ff` proves 10 of 20 and xfails with #585;
`ioreg` proves 0 of 20 and xfails with #668 and #585. With seed 1 every group
xfails: `logic` fails 2 of 23 (GW1N-9C) or 7 of 23 (GW2A-18C) on #585, `alu`
13 of 22, `ff` 15 of 24, `ioreg` 22 of 23. The mutation control fails as it
should in `logic`, `ff` and `alu`; `ioreg` has no design that proves to run
it on.

It does not replace the sanity check yet: that step unpacks the examples (PLL,
OSER, BSRAM), which the generator doesn't produce.

Devices: GW1N-9C, GW2A-18C and GW5A-25A. On GW5A-25A no design proves yet:
of 150 designs (20 per group, seeds 1 and 2), every one fails on #685's
gaps, some also on #585 and #668, and none is unexplained. Until #685 is
fixed, every GW5A-25A group xfails and has no design to run the mutation
control on, so there the test catches only crashes and unexplained
differences. A sabotage run (one LUT inverted in the unpacked netlist of
designs that xfail, up to 8 LUTs each) was caught in `ff` (4 of 4) and
`ioreg` (2 of 2), and missed in `logic` (4 of 4, excused by `node-alias`) and
`alu` (1 of 1, `lost-alu`).

nextpnr runs with `--timing-allow-fail`: the round trip checks function, and
5 of 75 GW5A-25A `alu` designs at seeds 1 and 2 (a clock through logic) fail
hold time otherwise.

## Findings at design time

20 random designs per device, prototype generator:

| device | master proves | all #585 gaps fixed | gaps needed (designs) |
|---|---|---|---|
| GW1N-9C | 5/20 | 20/20 | clock 14, long wires 3, empty tiles 1, alone-node 0 |
| GW2A-18C | 6/20 | 20/20 | clock 14, long wires 10, alone-node 1, empty tiles 0 |

"All gaps fixed" used mfatgg's `unpack_full.py`. Every master failure had an
undriven gate wire in the cone of each differing point; no miscompute was found.
On GW1N-9C, 9 of 20 designs did not elaborate because of #288 (since fixed);
the counts above stripped `I2` to see past it.

- **#668** reproduces with nextpnr main: the issue's own design on GW2A-18C, and
  a one-register design on GW1N-9C with `ireg_in_iob`. The register has no
  counterpart in the bitstream. Output registers (`oreg_in_iob`) are lost as
  well: `get_IOLOGICO_EMPTY_fuses` writes no OREG attributes (read from code),
  and the I/O-cases fuzzer track vendor-checked it. On GW1N-9C, GW2A-18C and
  GW5A-25A, Apicula lacks the IOLOGIC rows the vendor sets (`CLKIMUX/CLKOMUX`,
  `SRMODE`, `CEIMUX_1/CEOMUX_1`, `OUTMODE=OREG`, `OREG_REGSET`,
  `*_INREGMODE/OUTREGMODE`) for DFF, DFFR, DFFRE, DFFNCE, DFFPE and DFFNS.
- **#541** does not reproduce. Its mechanism was a `0x505a` carry head without
  CIN. With nextpnr b4faf934, both of the reporter's seeds (12345, 4242) give
  heads C2L ×20, ONE2C ×42 and `0x000a` ×4, and no `0x505a`. The design uses 22
  BSRAMs, out of scope for the round trip, so it gets no dedicated test.
- **#514** does not reproduce at bitstream level. crtb_2310 seed 1 proves with
  the gaps fixed. crtb_9699690 seed 1: `equiv_simple` proved 3020 of 3336
  points, per-point SAT a further 224, no counterexample; the rest timed out.
  The residual's symptom (one bitstream passing on one load and failing on the
  next) is invisible to a round trip. The `alu` group covers the bug class.

## Blind spots

The round trip compares Apicula with itself through the bitstream. It cannot
see:

- a wrong belief shared by the chipdb and unpack, as in #607: pack writes the
  wrong fuse, and unpack reads it back as the intended function;
- a wrong `cells_sim.v` model, since both sides use it;
- timing and analog effects, such as the #514 residual;
- anything nextpnr records wrongly in `NEXTPNR_BEL`, since the register pairing
  trusts it.

The vendor comparison (tiled fuzzer) and HIL tests cover those.

Known issues also hide bugs behind them until they are fixed:

- a `gowin_pack` bug on a long wire or a clock wire, or one that leaves a tile
  empty, looks like a #585 gap;
- a `gowin_pack` bug that writes ELVDS fuses on a GW1N-9C top-row pad gives
  the same netlist as #672 and is excused with it;
- a register lost to #668 frees its Q, so a miscompute anywhere in the cone
  that reads it is excused with it; and `lost-iob-reg` takes nextpnr's IOLOGIC
  cell from the pnr JSON, without reading the IOLOGIC fuses in the bitstream;
- on GW5A-25A, #685: a point whose cone holds an undecoded ALU is excused
  whole (`lost-alu`), and a free IOBB pad frees everything it feeds
  (`node-alias`), so a LUT inverted there goes unseen (the sabotage run
  above);
- `unbonded-pad` excuses an output buffer on any unbonded pad, on any device,
  so it also hides stray `gowin_pack` fuses that make one there. Such a pad has
  no pin, so they have no effect on hardware.

## Follow-ups

- Unpack-only fixes for the four #585 gaps (clock aliases, long wires, empty
  tiles, alone-node fuses), one PR each, each flipping its xfail. No pack or
  chipdb changes (yrabbit's condition in #585).
- #668: IOLOGIC register fuses in `gowin_pack`.
- #685: the three gowin_unpack gaps above, which keep every GW5A-25A design
  from proving; each fix drops its kind from the xfail reasons.
- `node-alias` frees both an alias and its root wire. It could free an alias
  only if no cell drives it, and a root only if a cell output drives one of its
  aliases. No run has shown it excusing too much; this is a theoretical
  tightening.
- `equiv_simple` plus per-point SAT for kit-sized designs.
- Run the checker on the examples and drop the sanity step.
