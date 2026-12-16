# GW5AT-60B and GW5AST-138C

IDE 1.9.10.03. The two devices share PLL logic but differ in the clock network, IO
and configuration.

## PLL: effectively the same

Read from code. `setPllAttrInPll_GW5AT` selects the handler by device type:

- `setPllAttrInPllgrid`: GW5AT-138, every 138B and 138C part, GW5AT-75B and 75C.
- `setPllAttrInPll(pll*)`: everything else, including 25A, 25B, 60B and 15A.

After normalising names, the two handlers make the same assignments under the same
conditions. The one difference is `VR_EN`: the 138 path tests for `1'b0` and the
other for `1'b1`, which only matters for a value that is neither.

Checked against data: the `PLL` logicinfo tables differ, with 2512 rows on 60B and
2531 on 138C. In Apicula's databases the PLL table for 60B is in slot 1024, while
138C has `PLL` tables on ordinary tile types. Only GW5A-25A has been compared with
a vendor bitstream.

## Clock network: separate code

Read from symbol names in `fusegenMem`; bodies not traced.

| Area | 138 | 60 |
|---|---|---|
| Central mux | `setCmux5AT138*`, `setCmuxBridge5AT138*`, top, bottom and bridge grids | `setCmuxMap_5AT60`, `setCmuxWireFuse_5AT60`, `setCenMuxFuse_5AT60` |
| HCLK | `set5AT138HclkWireFuse`, `setHclkMrccMap_5AT138` | `set5AT60HclkWireFuse`, `setHclkMrccMap_5AT60` |
| Clock enable tables | `5A_PCLK_ENABLE_*` | `5A_60_PCLK_ENABLE_*` |

`GW5AST_138C` in `gowin_pack` matches this shape, with its top, bottom and bridge
areas.

## IO

Read from symbol names; apart from the I/O logic rows below, bodies not traced. The 138 has its own
`setGW5AT138IolAttrInIologic`, `setGW5AT138IolIDDR`, `setGW5AT138IolODDR`,
`setGW5AT138IDelay`, `setGW5AT138ODelay` and `setGw5at138PioPadAttr`. Checked
against data: `IOB` logicinfo has 199 rows on 60B and 285 on 138C, `IOLOGIC` 659
and 648.

The name `isDeviceBeforeGW5AT138` is misleading: 25A, 60B, 75 and 15A return false
along with the 138 parts, so it separates GW5 from earlier families.

### I/O logic LSR, GSR and clock rows

This holds for the whole GW5 family, 25A included.

Read from code (IDE 1.9.10.03). `setIolAttrInIologic` @0x3083e12 sends GW5 parts
to `setGW5AIolAttrInIologic` @0x3084010 or `setGW5AT138IolAttrInIologic`
@0x3084522. Both run `initIolAttr` @0x308d1fe, `setIolLsrmux` @0x308e660,
`setGW5AT138IolIDDR` @0x30894d2 and `setGW5AT138IolODDR` @0x308a15a. They differ
only in the delay handler: `setGW5AIodelay` @0x308c44a against
`setGW5AT138IDelay` @0x308c80e, which writes `IDEL_*` rows. So 60B takes the same
LSR and GSR rule whichever branch it uses.

- `setIolLsrmux` takes the reset pin of the I/O register (or of the delay cell)
  and asks `getPinSrcType` @0x3098cec where it comes from. A `GND` instance
  leaves `LSRIMUX_0`/`LSROMUX_0` off. `VCC`, a signal or an inverted signal
  turn it on. A primitive without a reset port gets no assignment and keeps the
  `initIolAttr` default, which is off.
- Unlike `setIolIDDR` @0x308898e on GW1N/GW2A, the GW5 handlers never read
  `GSREN` or `LSREN`. The vendor rejects both parameters on GW5A
  (`PA2066 Invalid parameter name`, checked on 25A).

Checked against vendor bitstreams on GW5A-25A (4 cases per primitive, pin A and
B) and GW5AST-138C (2 cases from a pin, 1 from `GND`), with the reset from a pin, from `GND` (both parts)
and from `VCC` (25A). Both parts give the same rows:

| Primitive | Sites with rows | LSRxMUX_0, reset from a pin or VCC | LSRxMUX_0, reset = GND | Clock row | GSR |
|---|---|---|---|---|---|
| IDES4/8/10, IVIDEO, IDDRC | the pin site | LSRIMUX_0 on | off | CLKIMUX=ENABLE | ENGSR |
| IDES16 | main only; the other site has no LSR or clock rows | LSRIMUX_0 on | off | CLKIMUX=ENABLE | ENGSR |
| IDDR (no reset port) | the pin site | off | n/a | CLKIMUX=ENABLE | ENGSR |
| OSER4, ODDRC | the pin site | LSROMUX_0 on | off | CLKOMUX=ENABLE | ENGSR |
| OSER8 | main only; **no helper cell** | LSROMUX_0 on | off | CLKOMUX=ENABLE | ENGSR |
| OSER10, OSER16 | both sites | LSROMUX_0 on, both | off, both | CLKOMUX=ENABLE, both | ENGSR |
| ODDR (no reset port) | the pin site | off | n/a | CLKOMUX=ENABLE | ENGSR |
| IODELAY (standalone) | the pin site | both off | n/a | none | ENGSR; INDEL=ENABLE |

- `GSR=DISGSR` never appears: GSR is always enabled.
- `CLKOMUX_1` has only the value `0` in the chipdb of all three GW5 parts, so it
  has no fuse.
- OVIDEO is not measured: the vendor wants an LVDS output buffer (`PR1016`) and
  the fuzzer harness gives it a plain one.

So on GW5 the LSR mux follows the reset net, where on GW1N/GW2A `LSREN` decides.
`Device.iologic_lsr(cell)` in `gowin_pack` writes `'0'` when the main cell has no
RESET/CLEAR connection or it is on the GND net, and `'1'` otherwise. GW5's
logicinfo only knows `LSRxMUX_0='0'`, so `'1'` leaves the `!LSRxMUX_0=0` row set.
Input `DDRENABLE` sites keep `'0'`, as the table has rows only at the pin site,
and the OSER8 aux cell is not written at all.

## PLL input select follows the clock pin

Read from code: `A_CLKIN_SEL` comes from the internal `IN_SEL` value, which the
placer sets from the input buffer's dedicated function (`placeOneFixIOBBufInst`,
`isCfgPllClkin*TypeForGW5A25`).

Checked against vendor bitstreams, GW5A-25A in MBGA121N with only the clock pin
changed:

| Clock pin | Function | `A_CLKIN_SEL` |
|---|---|---|
| A10, A1, B3 | none | 18 (`CLKIN0`) |
| C2 | `LPLL1_C_FB0` | 18 |
| C11 | `GCLKT_13`, `LPLL0_T_IN1` | 21 |
| A11 | `LPLL1_T_IN0` | 22 |
| E11 | `GCLKT_14`, `LPLL0_T_IN2` | 22 |
| C10 | `GCLKC_13`, `LPLL0_C_FB1` | 19 |
| E10 | `GCLKC_14`, `LPLL0_C_FB0` | 52 |
| E1 | `GCLKC_10B`, `LPLL1_C_IN1` | 53 |
| F1, F2 | `GCLK*_9B` | 52 |

`gowin_pack` always writes 18. With every pin matched to the vendor's on A10, all
56 attributes agree. The same holds for rPLL `INSEL` on GW1NR-9C: `CLKIN1` on plain
pins 3, 11 and 13, as `gowin_pack` writes, but `CLKIN0` on `LPLL_T_IN` and
`RPLL_T_IN`, and `CLKIN4` on `GCLKT_4`.

## B-site I/O logic fuses

The B I/O logic cell has its fuses in the same cell as the B I/O buffer. On
every GW5 part (25A, 60B, 138C, checked in the chipdb), the real `IOLOGICB`
table (661–678 rows) is in the IOBB `fuse_cell_offset` tile, (0,1) or (1,0). The
main tile's `IOLOGICB` table has only 2–3 stub rows, on the `IOLOGICA` fuses.
`gowin_pack` and `gowin_unpack` read and write the B cell through the offset.

In the vendor (IDE 1.9.10.03), `fusegenMem::setGridFusemap @0x301aa52` takes
the head grid from `fusegenMem::getHeadGrid @0x3090918` and passes it to
`fusegenMem::setFseTableFuse @0x3016fac`. For table type 22 (`IOLOGICB`) and 24
(`IOBB`), that function reads the head grid instead of the grid itself when
`!isDeviceBeforeGW5AT138`. `fusegenMem::getIolBTableFuse @0x3013d08` then
writes the head I/O buffer's block B I/O logic into the fuse grid. Not checked:
`getHeadGrid`'s offsets against `_gw5_fuse_cell_offset`, and the meaning of
`globalMem::getVlgFlag`, which guards the head grid lookup.

## SSRAM

Read from code (IDE 1.9.10.03):

- **Vendor `-enable_dsrm` gate.** `IDE/data/device/device_info.csv` leaves the
  SSRAM column empty on all `GW5A-25A` parts (`180Kb` on `GW5A-25B`).
  `VLGPARSE::isSupportInst @0x1391f14` checks `NETLIST::deviceInfo::getSsramNum()`
  for `INS_TYPE` `0x5c`–`0x62` (`RAM16S1`–`RAM16SDP4`, `ROM16`), and then for
  GW5A parts calls `VLGPARSE::is5atSupportInst @0x1394b34`. For `GW5A-25A`,
  `GW5AR-25A`, `GW5AS-25A`, `GW5AT-75B` and `GW5A/AT/AS/AST-138B`,
  `is5atSupportInst` rejects `RAM16S1`–`RAM16SDP4` (`0x5c`–`0x61`, not `ROM16`)
  unless `-enable_dsrm 1` is passed (`GW_ARG::ArgParser::hasArguments(ARG_ENABLE_DSRM)`
  and `globalMem::getEnableDsrm() @0x1be5f54`, whose only call site in
  `libgowin.so` is `0x1395960` inside `is5atSupportInst`).
- **Slice `MODE=SSRAM` code.** `fusegenMem::setClsSramMode @0x30b49dc` sets
  `MODE=SSRAM` on `CLS0`–`3` unconditionally; `fusegenMem::setClsSramAttr @0x30b53e0`
  sets `CLS2` CLK/WRE muxes and `REG0/1_REGSET=UNKNOWN` unconditionally. Checked
  against `.fse` data: `SLICE` `logicinfo[12]` puts `MODE=SSRAM` at code `1` on
  GW5A-25A, GW5AT-60B and GW5AST-138C (vs code `2` on GW1N/GW2A), giving `CLS3`
  `shortval[28]` entry `(1, 0)` fuses `{(9,0), (9,32), (10,16), (11,116)}` (25A,
  5 ttyps), `{(9,0), (9,32)}` (60B, 23 ttyps) and `{(9,0), (9,32), (10,16)}`
  (138C, 9 ttyps).
- **LUT usage (`LUT4`/`LUT5` and unused data LUTs).** `fusegenMem::checkLut4Used
  @0x303de52` gates SSRAM LUT marking on `isDeviceBeforeGW5AT138 @0x300c97f`.
  When `!isDeviceBeforeGW5AT138`, it marks only the variant's data LUTs plus
  `LUT4` and `LUT5` as SSRAM (`0x10`): `RAM16S1`/`RAM16SDP1` → `{0, 4, 5}`,
  `RAM16S2`/`RAM16SDP2` → `{0, 1, 4, 5}`, `RAM16S4`/`RAM16SDP4` → `{0..5}`
  (older devices mark `{0..3}` for every variant). `fusegenMem::getlut4Fuse
  @0x303ea0e` initializes all 8×16 LUT bits to `0`, calls
  `fusegenMem::setSsramMemory @0x303ef30` (which only loads `INIT_i` for `i < 4`),
  and emits a fuse for every `0` bit of every marked LUT. Hence `LUT4` and `LUT5`
  always get all 16 fuses set (`INIT=0`), while unused data LUTs (`LUT2`/`LUT3` on
  `RAM16SDP2`, `LUT1`–`3` on `RAM16SDP1`) stay unset. Checked against IDE 1.9.10.03
  bitstreams on GW5A-25A with `-enable_dsrm 1` for `RAM16SDP1`, `RAM16SDP2` and
  `RAM16SDP4` (60/60 fuzzer cases match bit-for-bit).

## Open

- 60B and 138C can't be fuzzed yet. nextpnr fails to route the clock to any I/O
  logic (`Failed to find a route for arc 0 of net clk`, or the router1.cc:347
  assert for ODDR). The harness picks 60B pins without an IOB bel and finds no
  `GCLK*` pin on 138C, whose clock pins are `MGCLKT`/`SGCLKT`. And `bslib` reads
  917 rows from 60B bitstreams where the chipdb has 918.
- The vendor bitstream omits `ODIV1_SEL` and `ODIV6_SEL` when the channel is
  disabled, although the handler sets them unconditionally. The cause is unknown.
  `gowin_pack` still writes them.
