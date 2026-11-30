# HIL I/O tests without loopback wiring

Design for hardware-in-the-loop tests (see [testing.md](testing.md)) of pads
that read themselves back through their own I/O logic, with no wires between
header pins. They check themselves: the reference is the value the design
drives or the pull it expects, never a captured output. Toolchain for every
measurement below: nextpnr b4faf934, Yosys 0.70+ fbe6f4d66, Apicula e6dc4a6.
Each rig result is one load.

## `iob-ireg`: an input register in the pad's I/O logic

**Design.** `examples/hil/iob-ireg.v`, module `iob_ireg_test`, report 3 bits,
reference `0x7`. A counter bit drives a pad through an `(* IOBFF *) IOBUF`
(`OEN=0`), and the same pad's input buffer feeds a flip-flop that nextpnr packs
into the pad's IOLOGIC. The register must equal the driven value.
`pass[0]`: never disagreed; `pass[1]`: read a 1; `pass[2]`: read a 0.
#668 shows as `0x4`: the register stuck at 0.

Stage 2 changed when it checks. The pad changes every 8 clocks and is checked
only in the last 2 of them, and only from 1024 clocks after reset. The
design-stage version (a one-clock check from the second clock) failed its own
control on the 25K: `0x6` with the register in the fabric, and so did the
8-clock window alone. A diagnostic build with the window, reporting mismatch
times and levels, found them all early: the pad read 1 while 0 was driven,
between clocks 6 and 39 after reset, and never after. With the warm-up the
25K control passes. The 9K and 20K controls passed in every version.

**No `ioreg_in_iob` batch.** nextpnr packs per cell when the IOBUF has the
`IOBFF` attribute (read from `pack_io.cc`), so the test needs no
`--vopt ioreg_in_iob`, which would apply to the whole batch.

**Pad.** `hil.v` gets an `` `ifdef HIL_iob_ireg `` `inout hil_pad` on `top`,
constrained in each board's CST:

| board | pad | why it is safe |
|---|---|---|
| tangnano9k | pin 10, LED0, IOL15A, LVCMOS18 (bank 3 is 1.8 V) | an LED is meant to be driven by the FPGA: a resistor to the rail, nothing else drives it |
| tangnano20k | pin 15, LED0, IOL47A, LVCMOS33 | as above |
| primer25k | G5, Dock PMOD | nothing is connected to any rig board (Pepijn) |

The SDRAM DQ0 that #668 used was rejected: its safety rests on CS_n. Header pins
were avoided because #651 will wire them.

**Measured** (final version, one load each): 9K, 20K and 25K `0x4` with
`IOBFF` (one IOLOGICI packed), `0x7` without (register in the fabric). The
25K's symptom is #668's; its cause in the GW5A packer was not traced.

**Batch.** `HIL_BROKEN_tangnano9k`, `HIL_BROKEN_tangnano20k` and
`HIL_BROKEN_primer25k`, comment `#668`. Once #668 is fixed, it moves into
`gw1n9-a`, `gw2a-a` and `gw5a-a`; it is a few cells.

## #534 is not testable on the rig

The freeze was fixed by #535, confirmed by the reporter. What stays open needs
an HDMI sink or loopback wiring, or is a packing difference the vendor fuzzer
catches better. The Tang Nano 20K's bank-0 true-LVDS pairs (pins 83/84, 85/86,
from the chipdb) go to the BL616 or the SD slot.
