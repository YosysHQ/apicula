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


def pack_cells(cells):
    """Pack a minimal GW2A-18C netlist with gowin_pack and return (proc, tiles)."""
    netlist = {
        'modules': {
            'top': {
                'settings': {'packer.chipdb': 'GW2A-18C'},
                'netnames': {
                    '$PACKER_GND': {'bits': [2], 'attributes': {'ROUTING': ''}},
                    '$PACKER_VCC': {'bits': [3], 'attributes': {'ROUTING': ''}},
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
        tiles = None
        if proc.returncode == 0:
            bm, _, _, _ = bslib.read_bitstream(fs_path)
            tiles = chipdb.tile_bitmap(chipdb.load_chipdb(str(CHIPDB)), bm, empty=True)
        return proc, tiles


def tile_ones(tile):
    return {(r, c) for r in range(len(tile)) for c in range(len(tile[0])) if int(tile[r][c]) == 1}


class GW2ASstlBankTests(unittest.TestCase):
    """Verify GW2A SSTL15 VREF/IO_BANK fuses and SSTL15 + SSTL15D bank coexistence.

    Expected Bank 5 (tile R55C1 = y=54, x=0) fuses come from Gowin IDE 1.9.10.03
    bitstreams on GW2A-LV18PG256C8/I7:
      - PULL_STRENGTH=MEDIUM: (0,5), (2,5)
      - BANK_VCCIO=1.5:       (14,5), (16,5)
      - IO_TYPE=SSTL:         (18,5), (26,5)   [(26,5) enables internal VREF]
      - IO_BANK=I50:          (20,5)
    """

    EXPECTED_BANK5_SSTL = {(0, 5), (2, 5), (14, 5), (16, 5), (18, 5), (20, 5), (26, 5)}

    def setUp(self):
        if not CHIPDB.exists():
            self.skipTest(f'{CHIPDB.name} not built')

    def test_sstl15_ibuf_sets_bank_vccio_vref_and_i50_without_warning(self):
        cells = {
            'dq0_ibuf': {
                'type': 'IBUF',
                'parameters': {'NET_I': 'NET', 'NET_O': 'NET'},
                'attributes': {
                    'NEXTPNR_BEL': 'X19Y54/IOBA',
                    '&IO_TYPE=SSTL15': '1',
                    '&PULL_MODE=NONE': '1',
                    '&BANK_VCCIO=1.5': '1',
                },
                'connections': {},
            }
        }
        proc, tiles = pack_cells(cells)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn('VREF is not supported', proc.stderr)
        self.assertEqual(tile_ones(tiles[(54, 0)]), self.EXPECTED_BANK5_SSTL)

    def test_sstl15_and_sstl15d_obuf_coexist_in_bank(self):
        cells = {
            'dq0_iobuf': {
                'type': 'IOBUF',
                'parameters': {'NET_I': 'NET', 'NET_IO': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET'},
                'attributes': {
                    'NEXTPNR_BEL': 'X19Y54/IOBA',
                    '&IO_TYPE=SSTL15': '1',
                    '&PULL_MODE=NONE': '1',
                    '&DRIVE=8': '1',
                    '&VREF=INTERNAL': '1',
                    '&BANK_VCCIO=1.5': '1',
                },
                'connections': {},
            },
            'dqs_iobuf': {
                'type': 'IOBUF',
                'parameters': {'NET_I': 'NET', 'NET_IO': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET'},
                'attributes': {
                    'NEXTPNR_BEL': 'X20Y54/IOBB',
                    '&IO_TYPE=SSTL15D': '1',
                    '&PULL_MODE=NONE': '1',
                    '&DRIVE=8': '1',
                    '&BANK_VCCIO=1.5': '1',
                },
                'connections': {},
            },
        }
        proc, tiles = pack_cells(cells)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(tile_ones(tiles[(54, 0)]), self.EXPECTED_BANK5_SSTL)
        # X19Y54/IOBA keeps SSTL (24,26), while X20Y54/IOBB keeps SSTL_D (24,34 == 0, 26,41 == 1)
        self.assertEqual(tiles[(54, 19)][24][26], 1)
        self.assertEqual((tiles[(54, 20)][24][34], tiles[(54, 20)][26][41]), (0, 1))

    def test_sstl15_and_elvds_obuf_sstl15d_coexist_in_bank(self):
        cells = {
            'dq0_iobuf': {
                'type': 'IOBUF',
                'parameters': {'NET_I': 'NET', 'NET_IO': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET'},
                'attributes': {
                    'NEXTPNR_BEL': 'X19Y54/IOBA',
                    '&IO_TYPE=SSTL15': '1',
                    '&PULL_MODE=NONE': '1',
                    '&DRIVE=8': '1',
                    '&VREF=INTERNAL': '1',
                    '&BANK_VCCIO=1.5': '1',
                },
                'connections': {},
            },
            'ck_p': {
                'type': 'OBUF',
                'parameters': {'DIFF_TYPE': 'ELVDS_OBUF', 'DIFF': 'P', 'NET_I': 'NET', 'NET_O': 'NET'},
                'attributes': {
                    'NEXTPNR_BEL': 'X26Y54/IOBA',
                    '&IO_TYPE=SSTL15D': '1',
                    '&PULL_MODE=NONE': '1',
                    '&DRIVE=8': '1',
                    '&BANK_VCCIO=1.5': '1',
                },
                'connections': {},
            },
            'ck_n': {
                'type': 'OBUF',
                'parameters': {'DIFF_TYPE': 'ELVDS_OBUF', 'DIFF': 'N', 'NET_I': 'NET', 'NET_O': 'NET'},
                'attributes': {
                    'NEXTPNR_BEL': 'X26Y54/IOBB',
                },
                'connections': {},
            },
        }
        proc, tiles = pack_cells(cells)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(tile_ones(tiles[(54, 0)]), self.EXPECTED_BANK5_SSTL)
        self.assertEqual(tiles[(54, 26)][26][41], 1)

    def test_sstl15_and_elvds_iobuf_sstl15d_coexist_in_bank(self):
        cells = {
            'dq0_iobuf': {
                'type': 'IOBUF',
                'parameters': {'NET_I': 'NET', 'NET_IO': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET'},
                'attributes': {
                    'NEXTPNR_BEL': 'X19Y54/IOBA',
                    '&IO_TYPE=SSTL15': '1',
                    '&PULL_MODE=NONE': '1',
                    '&DRIVE=8': '1',
                    '&VREF=INTERNAL': '1',
                    '&BANK_VCCIO=1.5': '1',
                },
                'connections': {},
            },
            'dqs_p': {
                'type': 'IOBUF',
                'parameters': {
                    'DIFF_TYPE': 'ELVDS_IOBUF', 'DIFF': 'P',
                    'NET_I': 'NET', 'NET_IO': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET',
                },
                'attributes': {
                    'NEXTPNR_BEL': 'X20Y54/IOBA',
                    '&IO_TYPE=SSTL15D': '1',
                    '&PULL_MODE=NONE': '1',
                    '&DRIVE=8': '1',
                    '&BANK_VCCIO=1.5': '1',
                },
                'connections': {},
            },
            'dqs_n': {
                'type': 'IOBUF',
                'parameters': {
                    'DIFF_TYPE': 'ELVDS_IOBUF', 'DIFF': 'N',
                    'NET_I': 'NET', 'NET_IO': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET',
                },
                'attributes': {
                    'NEXTPNR_BEL': 'X20Y54/IOBB',
                    '&IO_TYPE=SSTL15D': '1',
                    '&PULL_MODE=NONE': '1',
                    '&DRIVE=8': '1',
                    '&BANK_VCCIO=1.5': '1',
                },
                'connections': {},
            },
        }
        proc, tiles = pack_cells(cells)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(tile_ones(tiles[(54, 0)]), self.EXPECTED_BANK5_SSTL)
        self.assertEqual(tiles[(54, 20)][26][41], 1)

    def test_elvds_iobuf_pullmode_matches_1_9_10_03(self):
        base = {
            'dqs_p': {
                'type': 'IOBUF',
                'parameters': {
                    'DIFF_TYPE': 'ELVDS_IOBUF', 'DIFF': 'P',
                    'NET_I': 'NET', 'NET_IO': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET',
                },
                'attributes': {
                    'NEXTPNR_BEL': 'X20Y54/IOBA',
                    '&IO_TYPE=SSTL15D': '1',
                    '&DRIVE=8': '1',
                },
                'connections': {},
            },
            'dqs_n': {
                'type': 'IOBUF',
                'parameters': {
                    'DIFF_TYPE': 'ELVDS_IOBUF', 'DIFF': 'N',
                    'NET_I': 'NET', 'NET_IO': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET',
                },
                'attributes': {
                    'NEXTPNR_BEL': 'X20Y54/IOBB',
                },
                'connections': {},
            },
        }
        proc_omit, tiles_omit = pack_cells(base)
        self.assertEqual(proc_omit.returncode, 0, proc_omit.stderr)
        self.assertEqual((tiles_omit[(54, 20)][24][24], tiles_omit[(54, 20)][25][34]), (0, 0))

        with_pull = json.loads(json.dumps(base))
        with_pull['dqs_p']['attributes']['&PULL_MODE=NONE'] = '1'
        proc_pull, tiles_pull = pack_cells(with_pull)
        self.assertEqual(proc_pull.returncode, 0, proc_pull.stderr)
        self.assertEqual((tiles_pull[(54, 20)][24][24], tiles_pull[(54, 20)][25][34]), (1, 1))

    def test_sstl_voltage_mismatch_still_fails(self):
        cells = {
            'dq0_iobuf': {
                'type': 'IOBUF',
                'parameters': {'NET_I': 'NET', 'NET_IO': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET'},
                'attributes': {
                    'NEXTPNR_BEL': 'X19Y54/IOBA',
                    '&IO_TYPE=SSTL15': '1',
                    '&BANK_VCCIO=1.5': '1',
                },
                'connections': {},
            },
            'ck_obuf': {
                'type': 'OBUF',
                'parameters': {'NET_I': 'NET', 'NET_O': 'NET'},
                'attributes': {
                    'NEXTPNR_BEL': 'X26Y54/IOBB',
                    '&IO_TYPE=SSTL18D_I': '1',
                    '&BANK_VCCIO=1.8': '1',
                },
                'connections': {},
            },
        }
        proc, _ = pack_cells(cells)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('IO_TYPE conflict', proc.stderr)


if __name__ == '__main__':
    unittest.main()
