import json
import os
import subprocess
import sys
import tempfile
import unittest
from itertools import product
from pathlib import Path

from apycula import attrids, bslib, chipdb, gowin_pack


def match_attrs(prim, mac, idx):
    """MATCH attributes Apicula sets for a lone pre-adder at DSP slot mac/idx."""
    dev = object.__new__(gowin_pack.GW2A)
    dev.common_dsp_handler = lambda bel, attr_vals: attr_vals
    cell = gowin_pack.CellDesc(name='p', typ=prim, parms={}, attrs={}, connections={})
    bel = gowin_pack.BelDesc(0, 0, f'{mac}{idx}', cell)
    attr_vals = getattr(dev, f'get_{prim}_fuses')(bel)
    return {av.attr for av in attr_vals if av.attr.startswith('MATCH')}


class PaddMatchTests(unittest.TestCase):
    # IDE 1.9.10.03 bitstreams on GW2A-18C, each pre-adder pinned with INS_LOC
    # R19C20[macro][slot]: only slot B of a macro (PADD9 C/D, PADD18 B) sets
    # MATCH and MATCH_SHFEN, as setPaddMuxSD @0x1fad9e3 does.
    def test_padd9(self):
        for mac in (0, 1):
            for idx, slot in enumerate('ABCD'):
                want = {'MATCH', 'MATCH_SHFEN'} if slot in 'CD' else set()
                with self.subTest(mac=mac, slot=slot):
                    self.assertEqual(match_attrs('PADD9', mac, idx), want)

    def test_padd18(self):
        for mac in (0, 1):
            for idx, slot in enumerate('AB'):
                want = {'MATCH', 'MATCH_SHFEN'} if slot == 'B' else set()
                with self.subTest(mac=mac, slot=slot):
                    self.assertEqual(match_attrs('PADD18', mac, idx), want)

ROOT = Path(__file__).resolve().parent.parent
CHIPDB = ROOT / 'apycula' / 'GW5A-25A.msgpack.xz'


def pack_one_cell(typ, bel, params):
    """ Pack a netlist holding a single placed cell with gowin_pack and return
    the tiles of the bitstream. """
    netlist = {'modules': {'top': {
        'settings': {'packer.chipdb': 'GW5A-25A'},
        'netnames': {
            '$PACKER_GND': {'bits': [2], 'attributes': {'ROUTING': ''}},
            '$PACKER_VCC': {'bits': [3], 'attributes': {'ROUTING': ''}},
        },
        'cells': {'dut': {
            'type': typ,
            'parameters': params,
            'attributes': {'NEXTPNR_BEL': bel},
            'connections': {},
        }},
    }}}
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, 'pnr.json'), 'w') as f:
            json.dump(netlist, f)
        subprocess.run([sys.executable, '-m', 'apycula.gowin_pack', '-d', 'GW5A-25A', '-o', 'top.fs', 'pnr.json'],
                       cwd=tmp, check=True, capture_output=True, env={**os.environ, 'PYTHONPATH': str(ROOT)})
        bm, _, _, _ = bslib.read_bitstream(os.path.join(tmp, 'top.fs'))
    return chipdb.tile_bitmap(chipdb.load_chipdb(str(CHIPDB)), bm, empty=True)


class GW5ADynamicCasiSelTests(unittest.TestCase):
    """ A fabric-driven CASISEL is not inverted (#665).

    The IDE sets CASISEL_PAD=INV only for an inverter absorbed into the
    CASISEL pin (fusegenMem::setAlu48Attr @0x309cf58, IDE 1.9.10.03). In its
    bitstreams for a plain DYN_CASI_SEL="TRUE" (GW5A-25A, the DSP's CASI fed
    by another DSP's CASO, CASISEL from a fabric net) the third tile of the
    DSP has (12,28) set, for DYN_CASI_SEL, and (12,37) clear, which is the
    inversion. """

    def setUp(self):
        if not CHIPDB.exists():
            self.skipTest(f'{CHIPDB.name} not built')

    def check(self, typ, col):
        tiles = pack_one_cell(typ, f'X{col}Y18/{typ}00', {'DYN_CASI_SEL': 'TRUE'})
        tile = tiles[(18, col + 2)]
        self.assertEqual((tile[12][28], tile[12][37]), (1, 0))

    def test_multaddalu12x12(self):
        self.check('MULTADDALU12X12', 16)

    def test_multalu27x18(self):
        self.check('MULTALU27X18', 28)


def pipe_reg_attrvals(mode_01, sync, ce, clk, reset):
    """The (attr, val) pairs the pipe registers of a PIPE_REG=1 MULTALU18X18
    take, per getMultAlu18X18RegContAttr @0x1fa97dd in libgowin.so (IDE
    1.9.10.03): the multiplier in use -- mode_01, 1 in modes 0/1 and 0 in
    mode 2 -- gets {CE,CLK,RST}MUX_{A,B}SIGN{mode_01}2 and
    {CE,CLK,RST}{L,H}MUX_REGP{mode_01}, and with a synchronous reset the
    RSTGEN* muxes; mode 2 additionally registers the DSIGN pipe on
    multiplier 1's BSIGN12 register."""
    m = mode_01
    want = set()
    for i in 'AB':
        want |= {(f'CEMUX_{i}SIGN{m}2', ce), (f'CLKMUX_{i}SIGN{m}2', clk), (f'RSTMUX_{i}SIGN{m}2', reset)}
    for i in 'LH':
        want |= {(f'CE{i}MUX_REGP{m}', ce), (f'CLK{i}MUX_REGP{m}', clk), (f'RST{i}MUX_REGP{m}', reset)}
    if sync:
        want |= {(f'RSTGENMUX_ASIGN{m}2', 'SYNC'), (f'RSTGENMUX_BSIGN{m}2', 'SYNC'),
                 (f'RSTGENLMUX_REGP{m}', 'SYNC'), (f'RSTGENHMUX_REGP{m}', 'SYNC')}
    if not m:
        want |= {('CEMUX_BSIGN12', ce), ('CLKMUX_BSIGN12', clk), ('RSTMUX_BSIGN12', reset)}
        if sync:
            want |= {('RSTGENMUX_BSIGN12', 'SYNC')}
    return want


def multalu_pipe_attr_pairs(mode_str, reset_mode, ce, clk, reset, mac):
    """The (attr, val) pairs get_MULTALU18X18_fuses hands to the chipdb for a
    PIPE_REG=1 cell. Each pair goes through the same attrids lookups as
    ChipDB.get_dsp_attr_val does (apycula/gowin_pack.py:706), so an attribute
    the DSP tables do not know raises KeyError there."""
    seen = []

    class ChipDbStub:
        def get_dsp_attr_val(self, attrval, av):
            val = attrval.val
            if isinstance(val, str):
                val = attrids.dsp_attrvals[val]
            av.add((attrids.dsp_attrids[attrval.attr], val))
            seen.append((attrval.attr, attrval.val))

        def get_dsp_fuses(self, x, y, av, idx_str):
            return set()

    dev = object.__new__(gowin_pack.GW2A)
    dev._ABLH = [('A', 'L'), ('A', 'H'), ('B', 'L'), ('B', 'H')]
    dev._01LH = [(0, 'L'), (1, 'H')]
    dev.chipdb = ChipDbStub()
    cell = gowin_pack.CellDesc(
        name='u', typ='MULTALU18X18',
        parms={'MULTALU18X18_MODE': mode_str, 'PIPE_REG': '1', 'MULT_RESET_MODE': reset_mode},
        attrs={'CE': ce, 'CLK': clk, 'RESET': reset}, connections={})
    dev.get_MULTALU18X18_fuses(gowin_pack.BelDesc(0, 0, f'{mac}{mac}', cell))
    return seen


class MultAlu18x18PipeRegTests(unittest.TestCase):
    """PIPE_REG=1 packs the pipe registers into the multiplier in use (#709).

    Before the fix, mode 2 with PIPE_REG=1 stopped with KeyError CLK_BSIGN12
    (the mode 2 DSIGN pipe took CLK_BSIGN12/RST_BSIGN12, attributes the DSP
    tables do not have, and no CEMUX_BSIGN12), and modes 0/1 configured the
    pipe registers of the other multiplier ({1 - mode_01}). The expected
    values come from libgowin.so (IDE 1.9.10.03), not from Apicula's output.
    """

    def test_pipe_reg_attrs(self):
        for mode_str, mode_01 in (('0', 1), ('1', 1), ('10', 0)):
            for reset_mode in ('SYNC', 'ASYNC'):
                for ce, clk, reset in product('01', repeat=3):
                    for mac in (0, 1):
                        with self.subTest(mode=mode_str, reset=reset_mode, line=(ce, clk, reset), mac=mac):
                            ce_val = f'CEIN{int(ce)}' if int(ce) else 'UNKNOWN'
                            clk_val = f'CLKIN{int(clk)}' if int(clk) else 'UNKNOWN'
                            reset_val = f'RSTIN{int(reset)}' if int(reset) else 'UNKNOWN'
                            pairs = multalu_pipe_attr_pairs(mode_str, reset_mode, ce, clk, reset, mac)
                            got = {(a, v) for a, v in pairs if 'REGP' in a or 'SIGN02' in a or 'SIGN12' in a}
                            self.assertEqual(got, pipe_reg_attrvals(mode_01, reset_mode == 'SYNC',
                                                                    ce_val, clk_val, reset_val))


class MultAlu18x18PipeRegFuseTests(unittest.TestCase):
    """The DSP0 fuse bits a PIPE_REG=1 MULTALU18X18 must set (#709).

    Packs a single cell through the real chipdb lookups -- ChipDB.get_dsp_attr_val
    and get_dsp_fuses over the nine tiles of the DSP block, as
    common_dsp_handler does -- and checks the vendor-expected bits (IDE
    1.9.10.03, getMultAlu18X18RegContAttr @0x1fa97dd): set on the multiplier
    in use (REGP1 for mode 0; REGP0 and the DSIGN pipe's BSIGN12 for mode 2),
    clear on the other. Skips where the device chipdb is not built; the
    chipdb.yml workflow builds it.
    """

    def require_chipdb(self, device):
        if not (ROOT / 'apycula' / f'{device}.msgpack.xz').exists():
            self.skipTest(f'{device}.msgpack.xz not built')

    def check(self, device, mode_str):
        db = gowin_pack.ChipDB(device)
        grid = db.db.grid
        sites = [(x, y) for y in range(len(grid)) for x in range(len(grid[y]))
                 if 'DSP0' in db.db.shortval[grid[y][x]] and x + 8 < len(grid[y])]
        self.assertTrue(sites, f'{device}: no tile with a DSP0 table')
        x, y = sites[0]

        # the attribute function is inherited by GW1N and GW2A alike
        dev = object.__new__(gowin_pack.GW2A)
        dev._ABLH = [('A', 'L'), ('A', 'H'), ('B', 'L'), ('B', 'H')]
        dev._01LH = [(0, 'L'), (1, 'H')]
        cell = gowin_pack.CellDesc(
            name='u', typ='MULTALU18X18',
            parms={'MULTALU18X18_MODE': mode_str, 'PIPE_REG': '1', 'MULT_RESET_MODE': 'SYNC'},
            attrs={'CE': '1', 'CLK': '1', 'RESET': '1'}, connections={})
        attr_vals = dev.set_multalu18x18_attrvals(gowin_pack.BelDesc(x, y, '00', cell))
        av = set()
        for attrval in attr_vals:
            db.get_dsp_attr_val(attrval, av)
        full = set()
        for off in range(9):
            full.update((off, f) for f in db.get_dsp_fuses(x + off, y, av, '00'))

        mode_01 = int(mode_str != '10')
        ce, clk, reset = 'CEIN1', 'CLKIN1', 'RSTIN1'
        want = pipe_reg_attrvals(mode_01, True, ce, clk, reset)
        other = pipe_reg_attrvals(1 - mode_01, True, ce, clk, reset)
        # the BSIGN12 register belongs to the multiplier in use (the BSIGN pipe
        # of multiplier 1 in modes 0/1, the DSIGN pipe in mode 2), never to the
        # other multiplier
        other -= {p for p in other if 'BSIGN12' in p[0]}

        logic = db.db.logicinfo['DSP']

        def fuses_of(pairs):
            """The bits the DSP0 tables program for these (attr, val) pairs,
            qualified by tile: the same local coordinates recur in the DSP0
            tables of different tiles."""
            bits = set()
            for attr, val in pairs:
                tok = logic[(attrids.dsp_attrids[attr], attrids.dsp_attrvals[val])]
                for off in range(9):
                    ttyp = grid[y][x + off]
                    if 'DSP0' not in db.db.shortval[ttyp]:
                        continue
                    for key, fuses in db.db.shortval[ttyp]['DSP0'].items():
                        if tok in key and all(v in (0, tok) for v in key):
                            bits |= {(x + off, f) for f in fuses}
            return bits

        # the vendor-expected bits are set on the multiplier in use: resolve
        # them through the real lookups and compare against the packed bits
        want_av = set()
        for attr, val in want:
            db.get_dsp_attr_val(gowin_pack.AttrVal(attr, val), want_av)
        want_bits = set()
        for off in range(9):
            want_bits.update((off, f) for f in db.get_dsp_fuses(x + off, y, want_av, '00'))
        self.assertTrue(want_bits, f'{device} mode {mode_str}: no DSP0 fuses for the pipe registers')
        self.assertEqual(want_bits - full, set(),
                         f'{device} mode {mode_str}: vendor bits not set: {sorted(want_bits - full)}')

        # the other multiplier's pipe registers stay clear: the packer does not
        # ask for their muxes, and their rows exist in the DSP0 tables, so the
        # check is not vacuous
        other_tokens = set()
        for attr, val in other:
            key = (attrids.dsp_attrids[attr], attrids.dsp_attrvals[val])
            self.assertIn(key, logic, f'{device}: DSP logicinfo has no {attr}/{val}')
            other_tokens.add(logic[key])
        self.assertTrue(fuses_of(other), f'{device} mode {mode_str}: no DSP0 fuses for the other multiplier')
        self.assertEqual(other_tokens & av, set(),
                         f'{device} mode {mode_str}: pipe registers of the wrong multiplier configured')

    def test_gw1n_9c(self):
        self.require_chipdb('GW1N-9C')
        for mode_str in ('0', '10'):
            with self.subTest(mode=mode_str):
                self.check('GW1N-9C', mode_str)

    def test_gw2a_18c(self):
        self.require_chipdb('GW2A-18C')
        for mode_str in ('0', '10'):
            with self.subTest(mode=mode_str):
                self.check('GW2A-18C', mode_str)


if __name__ == '__main__':
    unittest.main()
