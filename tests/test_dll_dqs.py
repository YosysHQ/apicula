import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from apycula import bslib, chipdb

ROOT = Path(__file__).resolve().parent.parent
CHIPDB = ROOT / 'apycula' / 'GW2A-18C.msgpack.xz'
_DB = None


def _get_db():
    global _DB
    if _DB is None:
        _DB = chipdb.load_chipdb(str(CHIPDB))
    return _DB


def pack_tile_fuses(cells, coord, fclk_routing=''):
    """Pack a minimal GW2A-18C netlist with gowin_pack and return (proc, ones_at_coord)."""
    netlist = {
        'modules': {
            'top': {
                'settings': {'packer.chipdb': 'GW2A-18C'},
                'netnames': {
                    '$PACKER_GND': {'bits': [2], 'attributes': {'ROUTING': ''}},
                    '$PACKER_VCC': {'bits': [3], 'attributes': {'ROUTING': ''}},
                    'fclk': {'bits': [4], 'attributes': {'ROUTING': fclk_routing}},
                    'pclk': {'bits': [5], 'attributes': {'ROUTING': ''}},
                    'rst': {'bits': [6], 'attributes': {'ROUTING': ''}},
                },
                'cells': cells,
            }
        }
    }
    with tempfile.TemporaryDirectory() as tmp:
        pnr_path = os.path.join(tmp, 'pnr.json')
        fs_path = os.path.join(tmp, 'top.fs')
        with open(pnr_path, 'w') as f:
            json.dump(netlist, f)
        proc = subprocess.run(
            [sys.executable, '-m', 'apycula.gowin_pack', '-d', 'GW2A-18C', '-o', fs_path, pnr_path],
            cwd=tmp,
            capture_output=True,
            text=True,
            env={**os.environ, 'PYTHONPATH': str(ROOT)},
        )
        ones = set()
        if proc.returncode == 0:
            bm, _, _, _ = bslib.read_bitstream(fs_path)
            tiles = chipdb.tile_bitmap(_get_db(), bm, empty=True)
            t = tiles[coord]
            ones = {(r, c) for r in range(len(t)) for c in range(len(t[0])) if int(t[r][c]) == 1}
        return proc, ones


class GW2ADllDqsTests(unittest.TestCase):
    def test_dll_fuses_match_vendor_1_9_10_03(self):
        # Reference fuses at (0, 0) from gw_sh 1.9.10.03 (GW2A-LV18PG256C8/I7)
        dll0_mask_tl = set().union(*_get_db().shortval[50]['DLL0'].values())
        proc_def, ones_def = pack_tile_fuses({
            'u_dll': {
                'type': 'DLL',
                'attributes': {'NEXTPNR_BEL': 'X0Y0/DLL'},
                'parameters': {'SCAL_EN': 'true', 'CODESCAL': '000', 'DIV_SEL': "1'b0", 'DLL_FORCE': '1'},
                'connections': {'CLKIN': [4], 'STOP': [2], 'UPDNCNTL': [2], 'RESET': [6], 'LOCK': [7]},
            }
        }, coord=(0, 0))
        self.assertEqual(proc_def.returncode, 0, proc_def.stderr)
        self.assertEqual(ones_def & dll0_mask_tl, {(13, 0), (14, 0), (15, 0), (17, 0), (24, 0)})

        proc_cust, ones_cust = pack_tile_fuses({
            'u_dll': {
                'type': 'DLL',
                'attributes': {'NEXTPNR_BEL': 'X0Y0/DLL'},
                'parameters': {'SCAL_EN': 'false', 'CODESCAL': '101 ', 'DIV_SEL': "1'b1", 'DLL_FORCE': '1'},
                'connections': {'CLKIN': [4], 'STOP': [2], 'UPDNCNTL': [2], 'RESET': [6], 'LOCK': [7]},
            }
        }, coord=(0, 0))
        self.assertEqual(proc_cust.returncode, 0, proc_cust.stderr)
        self.assertEqual(
            ones_cust & dll0_mask_tl,
            {(13, 0), (14, 0), (15, 0), (17, 0), (22, 0), (25, 0), (27, 0)},
        )

        # Bottom-right corner (54, 55)
        dll0_mask_br = set().union(*_get_db().shortval[49]['DLL0'].values())
        proc_br, ones_br = pack_tile_fuses({
            'u_dll': {
                'type': 'DLL',
                'attributes': {'NEXTPNR_BEL': 'X55Y54/DLL'},
                'parameters': {'SCAL_EN': 'false', 'CODESCAL': '010 ', 'DIV_SEL': '1 '},
                'connections': {'CLKIN': [4], 'STOP': [2], 'UPDNCNTL': [2], 'RESET': [6], 'LOCK': [7]},
            }
        }, coord=(54, 55))
        self.assertEqual(proc_br.returncode, 0, proc_br.stderr)
        self.assertEqual(ones_br & dll0_mask_br, {(1, 67), (5, 67), (10, 67), (12, 67), (13, 67), (14, 67)})

    def test_dqs_modes_and_rd_pntr_match_vendor_1_9_10_03(self):
        # Reference fuses at (0, 9) and (0, 46) from gw_sh 1.9.10.03 (GW2A-LV18PG256C8/I7)
        cases = [
            (
                'X1_near',
                'X9Y0/DQS',
                (0, 9),
                {'DQS_MODE': 'X1', 'HWL': 'false', 'GSREN': 'false', 'FIFO_MODE_SEL': "1'b0", 'RD_PNTR': "3'b000"},
                {(0, 6), (0, 12), (0, 13), (0, 14), (0, 17), (0, 18), (0, 19)},
            ),
            (
                'X1_far',
                'X46Y0/DQS',
                (0, 46),
                {'DQS_MODE': 'X1', 'HWL': 'false', 'GSREN': 'false', 'FIFO_MODE_SEL': "1'b0", 'RD_PNTR': "3'b000"},
                {(0, 6), (0, 8), (0, 12), (0, 13), (0, 14), (0, 17), (0, 18), (0, 19)},
            ),
            (
                'X4_fifo_pntr4',
                'X9Y0/DQS',
                (0, 9),
                {'DQS_MODE': 'X4', 'HWL': 'true', 'GSREN': 'true', 'FIFO_MODE_SEL': "1'b1", 'RD_PNTR': "3'b100"},
                {(0, 4), (0, 5), (0, 6), (0, 10), (0, 11), (0, 12), (0, 13), (0, 14), (0, 17), (0, 18), (0, 19), (0, 20)},
            ),
            (
                'X2_DDR2_pntr1',
                'X9Y0/DQS',
                (0, 9),
                {'DQS_MODE': 'X2_DDR2', 'HWL': 'false', 'GSREN': 'false', 'FIFO_MODE_SEL': "1'b0", 'RD_PNTR': "3'b001"},
                {(0, 6), (0, 11), (0, 12), (0, 13), (0, 14), (0, 17), (0, 18), (0, 19), (0, 22)},
            ),
            (
                'X2_DDR3_pntr2',
                'X9Y0/DQS',
                (0, 9),
                {'DQS_MODE': 'X2_DDR3', 'HWL': 'false', 'GSREN': 'false', 'FIFO_MODE_SEL': "1'b0", 'RD_PNTR': "3'b010"},
                {(0, 6), (0, 10), (0, 12), (0, 13), (0, 14), (0, 17), (0, 18), (0, 19), (0, 21)},
            ),
            (
                'X2_DDR3_EXT',
                'X9Y0/DQS',
                (0, 9),
                {'DQS_MODE': 'X2_DDR3_EXT', 'HWL': 'false', 'GSREN': 'true', 'FIFO_MODE_SEL': "1'b0", 'RD_PNTR': "3'b000"},
                {(0, 6), (0, 9), (0, 10), (0, 12), (0, 13), (0, 14), (0, 17), (0, 18), (0, 19)},
            ),
        ]
        for label, bel, coord, parms, expected in cases:
            with self.subTest(label=label):
                proc, ones = pack_tile_fuses({
                    'u_dqs': {
                        'type': 'DQS',
                        'attributes': {'NEXTPNR_BEL': bel},
                        'parameters': parms,
                        'connections': {'FCLK': [4], 'PCLK': [5], 'RESET': [6]},
                    }
                }, coord=coord)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(ones, expected)

    def test_dqs_bottom_far_and_near_half(self):
        # DQS5 @(54, 10) is far from BR DLL -> (27, 8) set; DQS6 @(54, 45) is near -> not set.
        proc5, ones5 = pack_tile_fuses({
            'u_dqs5': {
                'type': 'DQS',
                'attributes': {'NEXTPNR_BEL': 'X10Y54/DQS'},
                'parameters': {'DQS_MODE': 'X1'},
                'connections': {'FCLK': [4], 'PCLK': [5], 'RESET': [6]},
            }
        }, coord=(54, 10))
        self.assertEqual(proc5.returncode, 0, proc5.stderr)
        self.assertEqual(ones5, {(27, 6), (27, 8), (27, 12), (27, 13), (27, 14), (27, 17), (27, 18), (27, 19)})

        proc6, ones6 = pack_tile_fuses({
            'u_dqs6': {
                'type': 'DQS',
                'attributes': {'NEXTPNR_BEL': 'X45Y54/DQS'},
                'parameters': {'DQS_MODE': 'X1'},
                'connections': {'FCLK': [4], 'PCLK': [5], 'RESET': [6]},
            }
        }, coord=(54, 45))
        self.assertEqual(proc6.returncode, 0, proc6.stderr)
        self.assertEqual(ones6, {(27, 6), (27, 12), (27, 13), (27, 14), (27, 17), (27, 18), (27, 19)})

    def test_dqs_fclk_hclksel_match_vendor(self):
        # DQS FCLK routed from HCLK_OUT0/1 leaves HCLKSEL/HCLK90SEL unset;
        # HCLK_OUT2/3 sets both HCLKSEL=IN1 and HCLK90SEL=IN1.
        base_b = {(27, 6), (27, 12), (27, 13), (27, 14), (27, 17), (27, 18), (27, 19)}
        base_t = {(0, 6), (0, 12), (0, 13), (0, 14), (0, 17), (0, 18), (0, 19)}
        cases = [
            ('DQS5_HCLK_OUT0', 'X10Y54/DQS', (54, 10), 'X10Y54/FCLK;X10Y54/FCLK/HCLK_OUT0;5', base_b | {(27, 8)}),
            ('DQS5_HCLK_OUT2', 'X10Y54/DQS', (54, 10), 'X10Y54/FCLK;X10Y54/FCLK/HCLK_OUT2;5', base_b | {(27, 8), (27, 15), (27, 16)}),
            ('DQS6_HCLK_OUT1', 'X45Y54/DQS', (54, 45), 'X45Y54/FCLK;X45Y54/FCLK/HCLK_OUT1;5', base_b),
            ('DQS6_HCLK_OUT3', 'X45Y54/DQS', (54, 45), 'X45Y54/FCLK;X45Y54/FCLK/HCLK_OUT3;5', base_b | {(27, 15), (27, 16)}),
            ('DQS15_HCLK_OUT2', 'X9Y0/DQS', (0, 9), 'X9Y0/FCLK;X9Y0/FCLK/HCLK_OUT2;5', base_t | {(0, 15), (0, 16)}),
        ]
        for label, bel, coord, routing, expected in cases:
            with self.subTest(label=label):
                proc, ones = pack_tile_fuses({
                    'u_dqs': {
                        'type': 'DQS',
                        'attributes': {'NEXTPNR_BEL': bel},
                        'parameters': {'DQS_MODE': 'X1'},
                        'connections': {'FCLK': [4], 'PCLK': [5], 'RESET': [6]},
                    }
                }, coord=coord, fclk_routing=routing)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(ones, expected)

    def test_chipdb_contains_all_16_dqs_groups_and_hclk_fclk(self):
        db = _get_db()
        dqs_tiles = {
            info['dqs']['dqs_group']: (rc, info['dqs']['is_far'], db.hclk_pips.get(rc, {}).get('FCLK', {}))
            for rc, info in db.extra_func.items()
            if 'dqs' in info
        }
        self.assertEqual(set(dqs_tiles.keys()), set(range(16)))
        self.assertIn('HCLK_OUT0', dqs_tiles[5][2])
        self.assertIn('HCLK_OUT2', dqs_tiles[5][2])
        self.assertIn('HCLK_OUT1', dqs_tiles[6][2])
        self.assertIn('HCLK_OUT3', dqs_tiles[6][2])
        self.assertTrue(dqs_tiles[5][1])
        self.assertFalse(dqs_tiles[6][1])


if __name__ == '__main__':
    unittest.main()
