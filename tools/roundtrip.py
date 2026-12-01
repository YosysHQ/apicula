#!/usr/bin/env python3
"""Round trip: prove that what gowin_unpack reads back from a bitstream is the
design that was synthesised. No IDE, no board.

    python3 tools/roundtrip.py -d GW1N-9C -g logic [-n 10] [--seed 0] [-j 4] [-o roundtrip-out]
    python3 tools/roundtrip.py -d GW1N-9C --replay roundtrip-out/GW1N-9C/logic/3/design.json

Hypothesis draws small random RTL designs in four groups (GROUPS). Each goes
through Yosys synth_gowin, nextpnr (with a drawn seed and, for `ioreg`, one of
the *reg_in_iob options), gowin_pack and gowin_unpack. Then:

- the flip-flops are paired through nextpnr's NEXTPNR_BEL, and both netlists
  are cut there: Q becomes an input, D/CE/CLK/SR outputs; a pin one side lacks
  is its neutral constant. I/O buffers are cut the same way, keyed by the port
  bit they serve.
- both sides are elaborated with Yosys' cells_sim.v only, undriven nets become
  free ($anyseq), and a SAT miter proves them equal.

A differing point is classified (see classify()): `unpack-gap` when its value
on the unpacked side depends on an undriven net of one of #585's classes
(gaps()), `lost-iob-reg` when the gold side reads a register that nextpnr
packed into a pad's I/O logic and the bitstream has no register for. An
unpacked ALU with an I2 port is recorded as `alu-i2` (#288) and checked
without it, and a buffer unpacked as an ELVDS pair as `iobuf-elvds` (#672),
checked on its own pad's wires. Classified points are dropped and the miter
rerun, so a known gap in one point cannot hide a miscompute in another. The
design is in doc/agent/roundtrip.md.

Tools: YOSYS and NEXTPNR environment variables, as in tiled_fuzzer.py.
"""
import argparse
import collections
import concurrent.futures
import dataclasses
import functools
import json
import os
import random
import re
import shutil
import subprocess
import sys

from hypothesis import strategies as st

TOOLS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(TOOLS)
sys.path[:0] = [REPO, TOOLS]
import primitive_strategies as ps  # noqa: E402
import tiled_fuzzer as tf  # noqa: E402
from gowin_primitives import tool  # noqa: E402
from apycula import attrids, bslib, chipdb, gowin_unpack  # noqa: E402

GROUPS = ('logic', 'alu', 'ff', 'ioreg')
# nextpnr packs each only into its own buffer (pack_io.cc): IBUF, OBUF, IOBUF
IOB_VOPTS = ('ireg_in_iob', 'oreg_in_iob', 'ioreg_in_iob')
# the value of a flip-flop pin the flip-flop does not have
ABSENT = {'CE': '1', 'SET': '0', 'RESET': '0', 'PRESET': '0', 'CLEAR': '0'}
# a register nextpnr packs into a pad's I/O logic (pack_io.cc): the attribute
# that records its kind on the IOLOGIC cell `<buffer>_iobff$<n>`, and which of
# its pins meets which pin of the buffer. lost-iob-reg trusts the pnr JSON: it
# does not read the IOLOGIC fuses from the bitstream.
IOB_REGS = (('IREG_TYPE', 'D', 'O'), ('OREG_TYPE', 'Q', 'I'), ('TREG_TYPE', 'Q', 'OEN'))
TILE_WIRE = re.compile(r'R(\d+)C(\d+)_(\w+)')
PIP = re.compile(r'assign (\w+) = (\w+);')
# #585's wires gowin_unpack never connects, by name: long wires (unpack
# decodes the tap LT<-A6, not the run LT->LB) and the clock network
# (`define aliases, GT taps)
NAMED_GAPS = {'long wire': re.compile(r'LT\d\d|LBO\d|LB\d\d'),
              'clock': re.compile(r'SPINE\d+|GT[01]0|GBO?\d+')}
# the kind of failure (classify()) of each class of undriven wire (gaps()):
# #585's four, and two GW5A-25A shows
GAP_KIND = {'long wire': 'unpack-gap', 'clock': 'unpack-gap', 'empty tile': 'unpack-gap',
            'alone-node': 'unpack-gap', 'node alias': 'node-alias', 'DFF control': 'dff-control'}
DEFINE = re.compile(r'^`define (\w+) (\w+)$', re.M)


# ---------------------------------------------------------------- generator

@dataclasses.dataclass(frozen=True)
class Design:
    group: str
    verilog: str
    seed: int         # nextpnr --seed, and the pin shuffle
    vopt: str = None  # one of IOB_VOPTS, or None

    def to_json(self):
        return dataclasses.asdict(self)


class Rtl:
    """A module under construction: ports, registers and statements."""

    def __init__(self, draw, width):
        self.draw, self.w = draw, width
        self.ports, self.body, self.names, self.bits = [], [], [], []

    def port(self, direction, name, width=None):
        width = self.w if width is None else width
        self.ports.append(f'{direction} {f"[{width - 1}:0] " if width > 1 else ""}{name}')
        return name

    def inputs(self, n):
        self.names += [self.port('input', f'i{k}') for k in range(n)]

    def const(self):
        return f"{self.w}'d{self.draw(st.integers(0, (1 << self.w) - 1))}"

    def leaf(self):
        if self.draw(st.integers(0, 4)) == 0:
            return self.const()
        return self.draw(st.sampled_from(self.names))

    def bit(self):
        name = self.draw(st.sampled_from(self.names))
        return f'{name}[{self.draw(st.integers(0, self.w - 1))}]' if self.w > 1 else name

    def expr(self, ops, depth):
        if depth == 0 or self.draw(st.integers(0, 5)) == 0:
            return self.leaf()
        op = self.draw(st.sampled_from(ops))
        a = lambda: self.expr(ops, depth - 1)
        if op == '~':
            return f'(~{a()})'
        if op == '?:':
            return f'({self.bit()} ? {a()} : {a()})'
        if op == '>>':  # by a variable: a mux tree
            return f'({a()} >> {self.bit()})'
        if op == 'table':  # a function of up to 8 bits: wide LUTs
            n = self.draw(st.integers(5, 8))
            sel = ', '.join(self.bit() for _ in range(n))
            table = self.draw(st.integers(0, (1 << (1 << n)) - 1))
            return f"({1 << n}'h{table:x} >> {{{sel}}})"
        if op in ('<', '>=', '=='):
            return f'(({a()} {op} {a()}) ? {a()} : {a()})'
        if op == 'cnst':  # constant operand, for nextpnr's constant ALU rewrite
            return f'({a()} {self.draw(st.sampled_from(["+", "-"]))} {self.const()})'
        return f'({a()} {op} {a()})'

    def output(self, ops, depth, k):
        self.port('output', f'o{k}')
        self.body.append(f'assign o{k} = {self.expr(ops, depth)};')

    def register(self, name, d, kind, edge, init, control):
        """Register `name`. kind: plain or ce; sreset, sset, areset or aset
        (sync or async), optionally with _ce."""
        decl = f'reg {f"[{self.w - 1}:0] " if self.w > 1 else ""}{name}'
        self.body.insert(0, f'{decl}{"" if init is None else f" = {init}"};')
        en, rst, val = control
        sens = f'{edge} clk'
        stmt = f'{name} <= {d};'
        if kind.endswith('ce'):
            stmt = f'if ({en}) {stmt}'
        if kind.startswith(('s', 'a')):
            if kind.startswith('a'):
                sens += f' or posedge {rst}'
            stmt = f'if ({rst}) {name} <= {val}; else {stmt}'
        self.body.append(f'always @({sens}) {stmt}')

    def control(self):
        ctl = [f'c{k}' for k in range(3)]
        return self.draw(st.sampled_from(ctl)), self.draw(st.sampled_from(ctl)), self.const()

    def reg_kind(self, kinds):
        return (self.draw(st.sampled_from(kinds)), self.draw(st.sampled_from(['posedge', 'negedge'])),
                self.draw(st.one_of(st.none(), st.integers(0, (1 << self.w) - 1).map(lambda v: f"{self.w}'d{v}"))))

    def verilog(self):
        return 'module top(\n  ' + ',\n  '.join(self.ports) + ');\n  ' + '\n  '.join(self.body) + '\nendmodule\n'


LOGIC_OPS = ['&', '|', '^', '~^', '~', '?:', '>>', 'table', '==']
ALU_OPS = ['+', '-', '<', '>=', '==', 'cnst', '&', '^', '?:']
FF_KINDS = ['plain', 'ce', 'sreset', 'sreset_ce', 'sset', 'sset_ce', 'areset', 'areset_ce', 'aset', 'aset_ce']


def registers(rtl, ops, n, depth, reg_kinds):
    """`n` registers fed by expressions of the inputs and the registers."""
    regs = [f'r{k}' for k in range(n)]
    rtl.names += regs
    control = [rtl.control() for _ in regs]
    for r, ctl in zip(regs, control):
        kind, edge, init = rtl.reg_kind(reg_kinds)
        if kind.startswith(('s', 'a')):
            init = None  # synth_gowin's dfflegalize takes a reset only with init = reset value ('r')
        rtl.register(r, rtl.expr(ops, depth), kind, edge, init, ctl)


@st.composite
def design(draw, group):
    # alu: wider operands, so that more arithmetic becomes carry chains than
    # LUTs. At most 33 port bits: GW1N-9C's package has 34 plain pins.
    rtl = Rtl(draw, draw(st.integers(1, 4) if group != 'alu' else st.integers(3, 6)))
    vopt = None
    if group != 'logic':
        rtl.port('input', 'clk', 1)
        for k in range(3):
            rtl.port('input', f'c{k}', 1)
    rtl.inputs(draw(st.integers(1, 3)))
    if group == 'logic':
        for k in range(draw(st.integers(1, 3))):
            rtl.output(LOGIC_OPS, 4, k)
    elif group == 'alu':
        registers(rtl, ALU_OPS, draw(st.integers(1, 3)), 3, ['plain', 'ce', 'sreset', 'areset_ce'])
        for k in range(draw(st.integers(1, 2))):
            rtl.output(ALU_OPS, 2, k)
    elif group == 'ff':
        registers(rtl, LOGIC_OPS[:5], draw(st.integers(1, 4)), 2, FF_KINDS)
        for k in range(draw(st.integers(1, 2))):
            rtl.output(LOGIC_OPS[:5], 1, k)
    else:
        vopt = draw(st.sampled_from(IOB_VOPTS))
        ioregs(draw, rtl)
    return Design(group, rtl.verilog(), draw(st.integers(1, 1 << 16)), vopt)


def ioregs(draw, rtl):
    """Registers next to pads: an input pad into a register, a register onto an
    output pad, or both on one inout pad. One bit each: a register in I/O
    logic is one bit."""
    one = Rtl(draw, 1)
    one.names, one.body, one.ports = rtl.names, rtl.body, rtl.ports
    for k in range(draw(st.integers(1, 3))):
        side = draw(st.sampled_from(['in', 'out', 'inout']))
        kind, edge, init = one.reg_kind(['plain', 'ce', 'sreset', 'areset', 'aset_ce'])
        if kind != 'plain':
            init = None
        ctl = one.control()
        if side in ('in', 'inout'):
            pad = one.port('input' if side == 'in' else 'inout', f'p{k}', 1)
            one.register(f'q{k}', pad, kind, edge, init, ctl)
        if side in ('out', 'inout'):
            d = one.expr(['&', '^', '~'], 1)
            if side == 'out':
                one.port('output', f'p{k}', 1)
                one.register(f'p{k}', d, kind, edge, init, ctl)
            else:
                one.register(f'd{k}', d, kind, edge, init, ctl)
                one.port('input', f'oe{k}', 1)
                one.body.append(f"assign p{k} = oe{k} ? d{k} : 1'bz;")
        if side != 'out':
            one.names.append(f'q{k}')
    qs = [f'q{k}' for k in range(10) if f'q{k}' in one.names]
    if qs:
        one.port('output', 'o0', 1)
        one.body.append(f'assign o0 = {" ^ ".join(qs)};')


# ---------------------------------------------------------------- flow

def run(cmd, cwd, log):
    subprocess.run(cmd, cwd=cwd, check=True, stdout=log, stderr=subprocess.STDOUT,
                   env={**os.environ, 'PYTHONPATH': REPO})


def yosys(script, cwd, log):
    run([tool('YOSYS', 'yosys', 'yowasp-yosys'), '-q', '-p', script], cwd, log)


def constraints(device, seed, ports):
    """IO_LOC lines: clk on a clock pin, every other port bit on a random
    plain pin."""
    vendor_device, _, package = tf.DEVICES[device]
    db = _db(device)
    pins = tf.package_pins(db, vendor_device, device, package)
    clk = tf.pick_pins(db, pins)['clk']
    plain = sorted((p for p, (_, funcs) in pins.items() if not funcs and p != clk), key=str)
    random.Random(seed).shuffle(plain)
    out = []
    for name, p in ports.items():
        for i in range(len(p['bits'])):
            pin = clk if name == 'clk' else plain.pop()
            out.append(f'IO_LOC "{name if len(p["bits"]) == 1 else f"{name}[{i}]"}" {pin};')
    return '\n'.join(out) + '\n'


_dbs = {}


def _db(device):
    if device not in _dbs:
        _dbs[device] = chipdb.load_chipdb(os.path.join(os.path.dirname(chipdb.__file__), f'{device}.msgpack.xz'))
    return _dbs[device]


def flow(device, d, workdir):
    """synth.json, pnr.json and gate.json (the unpacked netlist) in `workdir`."""
    os.makedirs(workdir, exist_ok=True)
    with open(os.path.join(workdir, 'design.json'), 'w') as f:
        json.dump(d.to_json(), f, indent=1)
    with open(os.path.join(workdir, 'top.v'), 'w') as f:
        f.write(d.verilog)
    with open(os.path.join(workdir, 'flow.log'), 'w') as log:
        yosys(f'read_verilog top.v; synth_gowin -family {ps.family(device)} -nodsp -nobram -nolutram '
              f'-top top -json synth.json', workdir, log)
        with open(os.path.join(workdir, 'synth.json')) as f:
            ports = json.load(f)['modules']['top']['ports']
        with open(os.path.join(workdir, 'top.cst'), 'w') as f:
            f.write(constraints(device, d.seed, ports))
        # --timing-allow-fail: the round trip checks function, and nextpnr
        # fails GW5A-25A designs with a clock through logic on hold time
        run([tool('NEXTPNR', 'nextpnr-himbaechel', 'yowasp-nextpnr-himbaechel-gowin'),
             '--json', 'synth.json', '--write', 'pnr.json', '--device', tf.DEVICES[device][1],
             '--vopt', f'family={device}', '--vopt', 'cst=top.cst', '--seed', str(d.seed), '--timing-allow-fail']
            + (['--vopt', d.vopt] if d.vopt else []), workdir, log)
        run([sys.executable, '-m', 'apycula.gowin_pack', '-d', device, '-o', 'top.fs', 'pnr.json'], workdir, log)
        run([sys.executable, '-m', 'apycula.gowin_unpack', '-d', device, '-o', 'unpacked.v', 'top.fs'], workdir, log)
        yosys('read_verilog unpacked.v; write_json gate.json', workdir, log)


# ---------------------------------------------------------------- cut

class Cut:
    """Both netlists cut at registers and buffers, with the same port names.
    `points` describes each cut for the report, `problems` lists (kind, text)
    of what could not be paired, `lost` maps the Q ports of gold registers
    the bitstream has no register for to their kind, and `lost_alus` holds the
    gold ALUs that gowin_unpack cannot decode from their slice (alus()).
    `tiles` is the bitstream's tile bitmap."""

    def __init__(self, device, gold, gate, pnr, tiles):
        self.device, self.gold, self.gate = device, gold['cells'], gate['cells']
        self.gate_nets = gate['netnames']
        self.points, self.problems, self.lost = {}, [], {}
        self.fresh = max(b for m in (gold, gate) for c in m['cells'].values()
                         for bits in c['connections'].values() for b in bits if isinstance(b, int))
        self.ports = {'gold': {}, 'gate': {}}
        self.alus(pnr, tiles)
        self.registers(pnr)
        self.buffers(pnr)
        for name in self.ports['gate'].keys() - self.ports['gold'].keys():
            self.port('gold', name, 'input', self.new())
        gold['ports'], gate['ports'] = self.ports['gold'], self.ports['gate']

    def new(self):
        self.fresh += 1
        return self.fresh

    def port(self, side, name, direction, bit):
        self.ports[side][name] = {'direction': direction, 'bits': [bit]}

    def wire(self, name):
        """The gate bit of wire `name`, a fresh one if unpack has no such wire."""
        return self.gate_nets[name]['bits'][0] if name in self.gate_nets else self.new()

    def cut(self, side, cell, key, pins, ins=()):
        """Remove `cell` from `side`. Its `pins` become ports `<key>_<pin>`:
        inputs if in `ins`, else outputs. A pin the cell lacks is its neutral
        value."""
        conns = (self.gold if side == 'gold' else self.gate).pop(cell)['connections']
        for p in pins:
            bit = conns[p][0] if p in conns else ABSENT.get(p, 'x')
            self.port(side, f'{key}_{p.lower()}', 'input' if p in ins else 'output', bit)

    def problem(self, kind, text):
        self.problems.append((kind, text))

    def alus(self, pnr, tiles):
        """Gold ALUs with no ALU decoded at their bel (neither an ALU cell nor
        a RAW ALU's P and G LUTs, gowin_unpack's ALU names) whose slice records
        the mode only as MODE_5A_<k%2>=ALU, which gowin_unpack does not read
        (#685): the GW5A slice encoding. Any other missing ALU is unexplained."""
        self.lost_alus = {}
        db = _db(self.device)
        alu = attrids.cls_attrvals['ALU']
        for name, c in pnr['cells'].items():
            m = re.fullmatch(r'X(\d+)Y(\d+)/ALU(\d)', c['attributes'].get('NEXTPNR_BEL', ''))
            if not m or self.gold.get(name, {}).get('type') != 'ALU':
                continue
            x, y, k = map(int, m.groups())
            cell = f'R{y + 1}C{x + 1}_ALU_{k}'
            if cell in self.gate or f'{cell}_P' in self.gate:
                continue
            # the slice attributes as gowin_unpack parses them
            attrs = gowin_unpack.parse_attrvals(tiles[y, x], db.rev_logicinfo('SLICE'),
                                                db.shortval[db[y, x].ttyp][f'CLS{k // 2}'], attrids.cls_attrids, 'CLS')
            if attrs.get(f'MODE_5A_{k % 2}') == alu and attrs.get('MODE') != alu:
                self.lost_alus[name] = m[0]
            else:
                self.problem(None, f'{name} (ALU): placed at {m[0]}, no ALU there in the unpacked netlist')
        if self.lost_alus:
            name, bel = next(iter(self.lost_alus.items()))
            self.problem('lost-alu', f'{len(self.lost_alus)} ALUs have no ALU at their bel in the unpacked '
                                     f'netlist and only MODE_5A=ALU in their slice, as {name} at {bel}')

    def registers(self, pnr):
        gold, gate = self.gold, self.gate
        for name, c in pnr['cells'].items():
            m = re.fullmatch(r'X(\d+)Y(\d+)/DFF(\d)', c['attributes'].get('NEXTPNR_BEL', ''))
            if not m or name not in gold:
                continue
            x, y, k = map(int, m.groups())
            twin = f'R{y + 1}C{x + 1}_DFFE_{k}'
            if twin not in gate:
                self.problem(None, f'{name} ({gold[name]["type"]}): placed at {m[0]}, no register there '
                                   f'in the unpacked netlist')
                continue
            key = f"ff{len(self.points)}"  # only registers so far
            gt, tt = gold[name]['type'], gate[twin]['type']
            # the kind (edge, set or reset, sync or async) and INIT, unless x; CE is a cut pin
            (gk, gi), (tk, ti) = dff_kind(gold[name]), dff_kind(gate[twin])
            if gk != tk or gi not in (None, ti):
                self.problem(None, f'{name}: {gt} {gk} INIT {gi} unpacked as {tt} {tk} INIT {ti} at {twin}')
            self.points[key] = f'register {name} ({gt}, {_src(gold[name])}) / {twin} ({tt})'
            pins = set(gold[name]['connections']) | set(gate[twin]['connections'])
            self.cut('gold', name, key, pins, {'Q'})
            self.cut('gate', twin, key, pins, {'Q'})
        buffers = {n: c for n, c in gold.items() if c['type'] in tf.IO_PAD}
        for name in [n for n, c in gold.items() if c['type'].startswith('DFF')]:
            # no register in the bitstream: Q is free on both sides, D is not checked
            n = len(self.lost)
            key, c = f'lost{n}_q', gold.pop(name)
            self.points[f'lost{n}'] = f'register {name} ({c["type"]}, {_src(c)})'
            self.port('gold', key, 'input', c['connections']['Q'][0])
            self.port('gate', key, 'input', self.new())
            if name in pnr['cells']:
                self.lost[key] = None
                self.problem(None, f'{name}: register placed at '
                                   f'{pnr["cells"][name]["attributes"].get("NEXTPNR_BEL")}, not in a slice')
                continue
            # the I/O logic of the buffer next to it holds a register of its kind
            iob = [f'{iologic} {attr}' for attr, pin, bpin in IOB_REGS for b, bc in buffers.items()
                   if bc['connections'].get(bpin) == c['connections'][pin]
                   for iologic in (f'{b}_iobff${k or ""}' for k in range(3))  # GowinUtils::create_aux_name
                   if pnr['cells'].get(iologic, {}).get('attributes', {}).get(attr) == c['type']]
            self.lost[key] = 'lost-iob-reg' if iob else None
            self.problem(self.lost[key], f'{name}: no register in the bitstream; '
                         + (f'nextpnr packed it into {iob[0]}' if iob else 'not in I/O logic either'))

    def buffers(self, pnr):
        """Pair the I/O buffers through their IOB bels; key them by port bit."""
        bit_of = {b: (p, i, len(port['bits'])) for p, port in pnr['ports'].items() for i, b in enumerate(port['bits'])}
        gold, gate = self.gold, self.gate
        elvds_of = {}  # tile -> the ELVDS cell that #672 made of its buffers
        for name, c in pnr['cells'].items():
            m = re.fullmatch(r'X(\d+)Y(\d+)/IOB([AB])', c['attributes'].get('NEXTPNR_BEL', ''))
            if not m or c['type'] not in tf.IO_PAD:
                continue
            pad = tf.IO_PAD[c['type']]
            x, y, ab = m.groups()
            rc = f'R{int(y) + 1}C{int(x) + 1}'
            twin = f'{rc}_{c["type"]}_{ab}'
            elvds = elvds_of.get(rc) or next((n for n in gate if re.fullmatch(rf'{rc}_ELVDS_\w+_A', n)), None)
            port, i, width = bit_of[c['connections'][pad][0]]
            key = f'pad_{port}' + (f'_{i}' if width > 1 else '')
            self.points[key] = f'pad {port}{f"[{i}]" if width > 1 else ""} / {twin}'
            if twin not in gate and elvds and mipi_lp_pad(self.device, int(x), int(y)):
                # gowin_unpack reads the buffers of this tile, on either pad,
                # as one ELVDS pair on pad A's wires (#672): check each pad on
                # its own wires instead
                self.problem('iobuf-elvds', f'{name} ({c["type"]}) at {m[0]}: unpacked as {elvds}')
                gate.pop(elvds, None)  # once per tile
                elvds_of[rc] = elvds
                wires = _db(self.device)[int(y), int(x)].bels[f'IOB{ab}'].portmap
                gate[twin] = {'type': c['type'], 'connections': {
                    p: [self.wire(f'{rc}_{wires[{"OEN": "OE"}.get(p, p)]}')]
                    for p in c['connections'] if p != pad}}
            if name not in gold or twin not in gate:
                self.problem(None, f'{name} ({c["type"]}) at {m[0]}: '
                                   + ('added by nextpnr' if name not in gold else f'no {twin} in the unpacked netlist'))
                continue
            pins = (set(gold[name]['connections']) | set(gate[twin]['connections'])) - {pad}
            self.cut('gold', name, key, pins, {'O'})
            self.cut('gate', twin, key, pins, {'O'})
        for name in [n for n, c in gold.items() if c['type'] in tf.IO_PAD]:
            c = gold.pop(name)
            ins = [b for p, bits in c['connections'].items() if c['port_directions'][p] == 'input' for b in bits]
            if ins and set(ins) == {'x'}:
                continue  # drives x, which nextpnr may legally drop
            self.problem(None, f'{name} ({c["type"]}): buffer not placed on a pad')
        # unused pads become inputs of their own, so reading a wrong pad is a difference, not a free net
        for name in [n for n, c in gate.items() if c['type'] in tf.IO_PAD]:
            if gate[name]['type'] != 'IBUF':
                pin = unbonded(self.device, name)
                self.problem('unbonded-pad' if pin else None, f'{name}: an output buffer the design does not have'
                             + (f', on {pin}, which the package does not bond' if pin else ''))
            self.cut('gate', name, name, {'O'}, {'O'})


def _src(cell):
    return cell['attributes'].get('src', '?').split('|')[0]


def mipi_lp_pad(device, x, y):
    """Whether the IOBB fuse table of tile (x, y) has a key that is
    IOBUF_MIPI_LP=ENABLE alone. A plain buffer sets its fuses too, and
    gowin_unpack then reads it as an ELVDS pair (#672): every top-row I/O
    tile of GW1N-9C."""
    db = _db(device)
    li, mipi = db.rev_logicinfo('IOB'), attrids.iob_attrids['IOBUF_MIPI_LP']
    keys = db.longval.get(db[y, x].ttyp, {}).get('IOBB', {})
    enable = attrids.iob_attrvals['ENABLE']
    return any([tuple(li[k]) if k > 0 else None for k in key if k] == [(mipi, enable)] for key in keys)


def unbonded(device, buffer):
    """The pad of unpacked `buffer` (R<row>C<col>_<type>_<A|B>) if the
    device's package does not bond it, else None. nextpnr cannot place a
    buffer there, so one there was read from fuses no design cell set: on
    GW5A-25A, IOB65B (DOUT on larger packages) reads as an OBUF in every
    bitstream, the vendor's as well."""
    m = re.fullmatch(r'R(\d+)C(\d+)_\w+_([AB])', buffer)
    db = _db(device)
    pad = chipdb.loc2pin_name(db, int(m[1]) - 1, int(m[2]) - 1) + m[3]
    vendor_device, _, package = tf.DEVICES[device]
    bonded = {name for name, _ in db.pinout.get(vendor_device, db.pinout[device])[package].values()}
    return None if pad in bonded else pad


def nets(module):
    """bit -> the names of its net."""
    names = collections.defaultdict(set)
    for name, n in module['netnames'].items():
        for b in n['bits']:
            names[b].add(name)
    return names


def dff_kind(dff):
    """A flip-flop's kind without CE, and its INIT, None if x. gowin_unpack
    writes no INIT: the kind carries it (REGSET), as cells_sim.v's defaults
    do."""
    k = dff['type'].removesuffix('E')
    init = dff['parameters'].get('INIT', '1' if k[-1] in 'SP' else '0')
    return k, None if 'x' in init else int(init, 2)


# ---------------------------------------------------------------- prove

CELLS = 'read_verilog -lib +/gowin/cells_xtra_{family}.v; read_verilog +/gowin/cells_sim.v; '


def elaborate(workdir, side, module, family):
    """Flatten `module` onto cells_sim.v; returns the flat netlist, or raises
    CalledProcessError with Yosys' log in `output`."""
    path = os.path.join(workdir, f'{side}_cut.json')
    with open(path, 'w') as f:
        json.dump({'modules': {'top': module}}, f)
    out = os.path.join(workdir, f'{side}_flat.json')
    r = subprocess.run([tool('YOSYS', 'yosys', 'yowasp-yosys'), '-q', '-p',
                        f'read_json {path}; {CELLS.format(family=family)}hierarchy -check -top top; proc; flatten; '
                        f'opt_clean; write_json {out}'], capture_output=True, text=True)
    if r.returncode:
        raise subprocess.CalledProcessError(r.returncode, 'yosys', r.stdout + r.stderr)
    with open(out) as f:
        return json.load(f)['modules']['top']


def prove(workdir, outputs, tag):
    """SAT miter of gold_flat.json and gate_flat.json restricted to `outputs`;
    None if equal, else the counterexample {port: (gold, gate)} plus the
    inputs under 'in'."""
    script = ''
    for side in ('gold', 'gate'):
        drop = [p for p in outputs['all'] if p not in outputs['keep']]
        script += (f'read_json {os.path.join(workdir, side + "_flat.json")}; '
                   + ''.join(f'delete -port top/{p}; ' for p in drop) +
                   f'setundef -undriven -anyseq; rename top {side}; design -stash {side}; ')
    script += ('design -copy-from gold -as gold gold; design -copy-from gate -as gate gate; '
               'miter -equiv -flatten -make_outputs -ignore_gold_x gold gate miter; hierarchy -top miter; '
               'sat -verify -prove trigger 0 -show-ports -set-init-zero miter')
    log = os.path.join(workdir, f'sat_{tag}.log')
    r = subprocess.run([tool('YOSYS', 'yosys', 'yowasp-yosys'), '-q', '-l', log, '-p', script],
                       capture_output=True, text=True)
    with open(log) as f:
        text = f.read()
    if r.returncode == 0:
        return None
    if 'proof did fail' not in text:
        raise RuntimeError(f'SAT run failed: {(r.stdout + r.stderr)[-2000:]}')
    vals = dict(re.findall(r'^\s+\\(\S+)\s+\S+\s+\S+\s+([01xz]+)\s*$', text, re.M))
    diff = {k[5:]: (v, vals.get('gate_' + k[5:])) for k, v in vals.items()
            if k.startswith('gold_') and vals.get('gate_' + k[5:]) != v}
    if not diff:
        raise RuntimeError(f'SAT proof failed, but no differing port in {log}')
    diff['in'] = {k[3:]: v for k, v in vals.items() if k.startswith('in_')}
    return diff


def drivers(module):
    """bit -> the cell that drives it."""
    return {b: c for c in module['cells'].values() for p, bits in c['connections'].items()
            if c['port_directions'].get(p) == 'output' for b in bits}


def cone(module, port):
    """Input ports, undriven bits and cells in the fan-in cone of `port`."""
    inputs = {b: p for p, d in module['ports'].items() if d['direction'] == 'input' for b in d['bits']}
    driver = {b: n for n, c in module['cells'].items() for p, bits in c['connections'].items()
              if c['port_directions'].get(p) == 'output' for b in bits}
    seen, todo, ins, undriven, cells = set(), list(module['ports'][port]['bits']), set(), set(), set()
    while todo:
        b = todo.pop()
        if not isinstance(b, int) or b in seen:
            continue
        seen.add(b)
        if b in inputs:
            ins.add(inputs[b])
        elif b in driver:
            cells.add(driver[b])
            c = module['cells'][driver[b]]
            todo += [x for p, bits in c['connections'].items() if c['port_directions'].get(p) == 'input' for x in bits]
        else:
            undriven.add(b)
    return ins, undriven, cells


def gaps(device, workdir, module, tiles):
    """The undriven bits of the unpacked `module`: bit -> (class or None, a
    name of it), the classes those of GAP_KIND. Only the net's roots count,
    its wires that no decoded pip drives: a net whose source pip is lost but
    that feeds LT02 through a decoded pip is not a long-wire gap.
    - #585's: long wires and the clock network go by name (NAMED_GAPS),
      empty tiles and alone-node fuses by the bitstream (undecoded()).
    - 'node alias': gowin_unpack writes the wires of a Himbaechel node as
      `define aliases of one root wire, but names the alias without the
      backtick in cell ports. Yosys then makes the alias a net of its own,
      apart from the root: on GW5A-25A, every IOBB port (IOBB_Q6 is R<n>C<c+1>_Q6).
    - 'DFF control': a CLK, CE or LSR wire of a DFF in the chip database that
      no pip can drive (GW5A-25A's DFF6/7 on CLK3/CE3/LSR3; nextpnr routes
      them on CLK2/CE2/LSR2)."""
    driven = drivers(module).keys() | {b for p in module['ports'].values() if p['direction'] == 'input'
                                       for b in p['bits']}
    used = {b for c in module['cells'].values() for bits in c['connections'].values() for b in bits}
    used |= {b for p in module['ports'].values() for b in p['bits']}
    with open(os.path.join(workdir, 'unpacked.v')) as f:
        text = f.read()
    pip_dests = {m[1] for m in PIP.finditer(text)}
    # an alias is a net of the module only if a cell port names it without the backtick
    aliases = {a: root for a, root in DEFINE.findall(text) if a in module['netnames']}
    alias_wires = aliases.keys() | set(aliases.values())
    names, db, res = nets(module), _db(device), {}
    for b in sorted(b for b in used - driven if isinstance(b, int)):
        wires = sorted((m for m in map(TILE_WIRE.fullmatch, names[b] - pip_dests) if m), key=lambda m: m[0])
        found = [(cls, m[0]) for m in wires for cls, wire in NAMED_GAPS.items() if wire.fullmatch(m[3])]
        found = found or [('node alias', m[0]) for m in wires if m[0] in alias_wires]
        found = found or [('DFF control', m[0]) for m in wires if dead_control(db, m)]
        if not found and wires:
            found = [(cls, m[0]) for m in wires for cls in [undecoded(db, tiles, m[0])] if cls]
        res[b] = (found or [(None, wires[0][0] if wires else min(names[b], default=f'${b}'))])[0]
    return res


def dead_control(db, wire):
    """Whether tile wire `wire` (a TILE_WIRE match) is the CLK, CE or LSR of
    a DFF in the chip database, and no pip in its tile drives it."""
    td = db[int(wire[1]) - 1, int(wire[2]) - 1]
    return wire[3] not in td.pips and any(
        wire[3] in (bel.portmap.get(p) for p in ('CLK', 'CE', 'LSR'))
        for name, bel in td.bels.items() if name.startswith('DFF'))


def undecoded(db, tiles, wire):
    """'empty tile' or 'alone-node' if the bitstream selects one source for
    `wire` in the tile it starts in, by gowin_pack's rule (the pip's fuses
    plus the alone-node fuses of the sources not taken, get_alonenode_fuses),
    but gowin_unpack does not: it skips tiles with no fuse set, and matches
    the pip fuses alone (#585)."""
    m = TILE_WIRE.fullmatch(wire)
    row, col = int(m[1]), int(m[2])
    tile, td = tiles[row - 1, col - 1], db[row - 1, col - 1]
    empty = not any(map(any, tile))
    for dest in (d for d in td.pips if chipdb.wire2global(row, col, db, d) == wire):
        srcs, alone = td.pips[dest], td.alonenode.get(dest, [])
        used = {(r, c) for r, c in set().union(*srcs.values()) if tile[r][c]}
        if not empty and any(bits == used for bits in srcs.values()):
            continue  # unpack decodes it: the gap, if any, is upstream
        want = [set(bits).union(*(f for s, f in alone if src not in s)) for src, bits in srcs.items()]
        used = {(r, c) for r, c in set().union(*want) if tile[r][c]}
        if sum(w == used for w in want) == 1:
            return 'empty tile' if empty else 'alone-node'
    return None


def dependent(workdir, points, undriven, free):
    """The `points` whose value on the unpacked side depends on its undriven
    bits `free`: two copies of it, each with its own free values for those,
    differ. Any other undriven net is the same in both copies: a pip that
    gowin_pack drops, or a chain head that reads its carry-in (as #541's
    0x505a head did), is a miscompute, not a gap."""
    if not points or not free:
        return set()
    with open(os.path.join(workdir, 'gate_flat.json')) as f:
        gate = json.load(f)['modules']['top']
    for b in undriven.keys() - free:
        gate['ports'][f'undriven{b}'] = {'direction': 'input', 'bits': [b]}
    flat = os.path.join(workdir, 'gate_dep.json')
    with open(flat, 'w') as f:
        json.dump({'modules': {'top': gate}}, f)
    script = ''.join(f'read_json {flat}; setundef -undriven -anyseq; rename top {s}; design -stash {s}; '
                     for s in 'ab')
    script += ('design -copy-from a -as a a; design -copy-from b -as b b; '
               'miter -equiv -flatten -make_outputs a b m; hierarchy -top m; '
               + ''.join(f'sat -prove gold_{p} gate_{p} m; ' for p in points))
    log = os.path.join(workdir, 'dependent.log')
    subprocess.run([tool('YOSYS', 'yosys', 'yowasp-yosys'), '-q', '-l', log, '-p', script],
                   check=True, capture_output=True)
    with open(log) as f:
        found = re.findall(r'SAT proof finished - (no model found|model found)', f.read())
    return {p for p, r in zip(points, found) if r == 'model found'}


def classify(cut, gold, gate, point, dependent, undriven):
    """Why a cut point differs, with the evidence: 'lost-iob-reg' (the gold
    side reads a register nextpnr packed into I/O logic), 'lost-alu' (the
    gold side has an ALU that gowin_unpack cannot decode from its slice's
    MODE_5A fuses, alus()), a GAP_KIND kind
    from `dependent` (the unpacked side depends on undriven nets of its
    classes), or None."""
    ins, _, cells = cone(gold, point)
    lost = sorted((ins | {point}) & cut.lost.keys())
    if lost:
        return ('lost-iob-reg' if all(cut.lost[k] for k in lost) else None), lost
    # the cells cells_sim.v's ALU flattens into
    alus = sorted(a for a in cut.lost_alus if any(c.startswith(f'$flatten\\{a}.') for c in cells))
    if alus:
        return 'lost-alu', alus
    _, bits, _ = cone(gate, point)
    evidence = sorted(f'{name} ({cls or "unclassed"})' for cls, name in map(undriven.get, bits))
    return dependent.get(point), evidence


def check(device, workdir, mutate=None):
    """Check a design whose flow ran in `workdir`. Returns {'status': 'proved'
    | 'failed' | 'error', 'points': [...], 'problems': [...], 'error', 'kind'}.
    Each point and problem has a 'kind'; None means unexplained."""
    load = lambda n: json.load(open(os.path.join(workdir, n)))['modules']['top']
    gold, gate = load('synth.json'), load('gate.json')
    bitmap = bslib.read_bitstream(os.path.join(workdir, 'top.fs'))[0]
    tiles = chipdb.tile_bitmap(_db(device), bitmap, empty=True)
    cut = Cut(device, gold, gate, load('pnr.json'), tiles)
    luts = sorted(n for n, c in gate['cells'].items() if re.fullmatch(r'LUT[1-4]', c['type']))
    res = {'problems': [{'kind': k, 'text': t} for k, t in cut.problems], 'points': [], 'luts': len(luts)}
    # #288: gowin_unpack gives ALU an I2 port, which Yosys' ALU does not have.
    # Drop it, so that the rest of the design is still checked.
    i2 = [n for n, c in gate['cells'].items() if c['type'] == 'ALU' and c['connections'].pop('I2', None)]
    if i2:
        res['problems'].append({'kind': 'alu-i2', 'text': f'{len(i2)} ALUs with an I2 port, as {i2[0]}'})
    if mutate is not None:
        # a control: invert LUT number `mutate`, and the check must fail
        params = gate['cells'][luts[mutate]]['parameters']
        params['INIT'] = ''.join('1' if b == '0' else '0' for b in params['INIT'])
        res['mutated'] = luts[mutate]
    family = ps.family(device)
    try:
        gold = elaborate(workdir, 'gold', gold, family)
        gate = elaborate(workdir, 'gate', gate, family)
    except subprocess.CalledProcessError as e:
        m = re.search(r'ERROR: .*', e.output)
        return {**res, 'status': 'error', 'error': m[0] if m else e.output[-500:]}
    outputs = {'all': [p for p, d in gold['ports'].items() if d['direction'] == 'output']}
    outputs['keep'], undriven = list(outputs['all']), None
    # drop the explained points and prove again, until equal or unexplained
    for i in range(len(outputs['all']) + 1):
        diff = prove(workdir, outputs, i)
        if diff is None:
            break
        inputs = diff.pop('in')
        if undriven is None:
            undriven = gaps(device, workdir, gate, tiles)
        # each point gets the first kind, in GAP_KIND's order, whose gaps it depends on
        dep = {}
        for kind in dict.fromkeys(GAP_KIND.values()):
            free = {b for b, (cls, _) in undriven.items() if GAP_KIND.get(cls) == kind}
            dep |= dict.fromkeys(dependent(workdir, sorted(diff.keys() - dep.keys()), undriven, free), kind)
        for point, (g, t) in sorted(diff.items()):
            kind, evidence = classify(cut, gold, gate, point, dep, undriven)
            res['points'].append({'point': point, 'what': cut.points.get(point.rsplit('_', 1)[0], point),
                                  'kind': kind, 'evidence': evidence, 'gold': g, 'gate': t, 'in': inputs})
            outputs['keep'].remove(point)
        if mutate is not None or any(p['kind'] is None for p in res['points']):
            break
    res['status'] = 'failed' if res['points'] or res['problems'] else 'proved'
    return res


# ---------------------------------------------------------------- driver

def kinds(res):
    """The kinds of failure in a result; None among them if any is unexplained."""
    return {p['kind'] for p in res['points'] + res['problems']} | ({None} if res['status'] == 'error' else set())


def run_design(device, d, workdir):
    try:
        flow(device, d, workdir)
        res = check(device, workdir)
    except subprocess.CalledProcessError as e:
        with open(os.path.join(workdir, 'flow.log')) as f:
            tail = f.read()[-1500:]
        res = {'status': 'error', 'error': f'flow: {os.path.basename(e.cmd[0])} {e.cmd[1:3]} failed\n{tail}',
               'points': [], 'problems': []}
    except Exception as e:  # a checker error loses one design, not the group's report
        res = {'status': 'error', 'error': f'{type(e).__name__}: {e}', 'points': [], 'problems': []}
    with open(os.path.join(workdir, 'result.json'), 'w') as f:
        json.dump(res, f, indent=1)
    return res


CONTROL_TRIES = 8


def control(device, workdir):
    """The mutation control on a design that proved, in a copy of its
    directory: invert one LUT, and the check must fail. A LUT can be dead
    logic (an ALU's G half that feeds only an unused carry-out), so try the
    LUTs in order until one gives an unexplained failure, at most
    CONTROL_TRIES. If none does, the control is an error: the design gives
    the control nothing observable to hit."""
    copy = workdir + '-control'
    tried = []
    try:
        os.makedirs(copy, exist_ok=True)
        for name in ('synth.json', 'pnr.json', 'gate.json', 'top.fs', 'unpacked.v'):
            shutil.copy(os.path.join(workdir, name), copy)
        for i in range(CONTROL_TRIES):
            res = check(device, copy, mutate=i)
            tried.append(res['mutated'])
            if None in kinds(res) or i + 1 == res['luts']:
                break
        if None not in kinds(res):
            res = {**res, 'status': 'error', 'error': f'none of the LUTs {tried} is observable'}
    except Exception as e:  # as in run_design: keep the group's report
        res = {'status': 'error', 'error': f'{type(e).__name__}: {e}', 'points': [], 'problems': []}
    res['mutated'] = tried
    with open(os.path.join(copy, 'result.json'), 'w') as f:
        json.dump(res, f, indent=1)
    return copy, res


def tidy(workdir):
    """Keep only what replays and reports a design: about 12 MB less each."""
    for name in os.listdir(workdir):
        if name not in ('design.json', 'top.v', 'result.json'):
            os.remove(os.path.join(workdir, name))


def roundtrip(device, group, out, count=10, seed=0, jobs=1, replay=None, keep=False):
    """Run `count` designs of `group`, or the `replay` design files. Returns
    [(workdir, result)] and the mutation control (workdir, result), or None.
    The control runs on the proved designs with a LUT in index order, until
    one fails as it should. Unless `keep`, a design that proved, and a
    control that failed, keep only their small files."""
    # dict.fromkeys drops repeated draws and keeps their order
    designs = ([Design(**json.load(open(p))) for p in replay] if replay
               else list(dict.fromkeys(ps.draw(design(group), count, seed))))
    dirs = [os.path.join(out, device, d.group, str(i)) for i, d in enumerate(designs)]
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        results = list(pool.map(functools.partial(run_design, device), designs, dirs))
    ctl = None
    for w, r in zip(dirs, results):
        if not replay and r['status'] == 'proved' and r['luts']:
            ctl = control(device, w)
            if ctl[1]['status'] == 'failed':
                break
    if not keep:
        if ctl and ctl[1]['status'] == 'failed':
            tidy(ctl[0])
        for w, r in zip(dirs, results):
            if r['status'] == 'proved':
                tidy(w)
    return list(zip(dirs, results)), ctl


def describe(workdir, res):
    """A design's result, for logs: the problems and each differing point with
    its kind and evidence (undriven nets, lost registers)."""
    lines = [f'{workdir}: {res["status"]}' + (f' (UNEXPLAINED: {res["error"]})' if res.get('error') else '')]
    lines += [f'  {p["kind"] or "UNEXPLAINED"}: {p["text"]}' for p in res['problems']]
    for p in res['points']:
        ev = ', '.join(p['evidence'][:6]) + (' ...' if len(p['evidence']) > 6 else '')
        lines.append(f'  {p["kind"] or "UNEXPLAINED"}: {p["point"]}: {p["what"]}: gold {p["gold"]} gate {p["gate"]}'
                     + (f'; {ev}' if ev else ''))
    if any(p['kind'] is None for p in res['points']):
        lines.append(f'  inputs: {res["points"][0]["in"]}')
    return '\n'.join(lines)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-d', '--device', required=True, choices=sorted(tf.DEVICES))
    ap.add_argument('-g', '--group', choices=GROUPS, default='logic')
    ap.add_argument('-n', '--count', type=int, default=10)
    ap.add_argument('--seed', type=int, default=0)
    ap.add_argument('-j', '--jobs', type=int, default=1)
    ap.add_argument('-o', '--out', default='roundtrip-out')
    ap.add_argument('--replay', nargs='*', help="designs' design.json files")
    ap.add_argument('--keep', action='store_true', help='keep the netlists of designs that proved')
    args = ap.parse_args(argv)
    results, ctl = roundtrip(args.device, args.group, args.out, args.count, args.seed, args.jobs, args.replay,
                             args.keep)
    for w, r in results:
        print(describe(w, r))
    if ctl:
        print(f'control: {ctl[0]} with {ctl[1]["mutated"]} inverted: {ctl[1]["status"]}')
    print('summary:', dict(collections.Counter(r['status'] for _, r in results)))
    return 0 if all(r['status'] == 'proved' for _, r in results) else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
