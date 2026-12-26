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


def pack_tile_fuses(cells, coord=(54, 19)):
    """Pack a minimal GW2A-18C netlist with gowin_pack and return (proc, ones_at_coord)."""
    netlist = {
        'modules': {
            'top': {
                'settings': {'packer.chipdb': 'GW2A-18C'},
                'netnames': {
                    '$PACKER_GND': {'bits': [2], 'attributes': {'ROUTING': ''}},
                    '$PACKER_VCC': {'bits': [3], 'attributes': {'ROUTING': ''}},
                    'fclk': {'bits': [4], 'attributes': {'ROUTING': ''}},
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


def _iob_cell(typ='OBUF'):
    net_parms = {
        'OBUF': {'NET_O': 'NET'},
        'IBUF': {'NET_I': 'NET'},
        'IOBUF': {'NET_I': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET'},
    }[typ]
    return {
        'type': typ,
        'parameters': {**net_parms, 'IOLOGIC_IOB': '00000000000000000000000000000001'},
        'attributes': {
            'NEXTPNR_BEL': 'X19Y54/IOBA',
            '&IO_TYPE=SSTL15': '1',
            '&PULL_MODE=NONE': '1',
            '&BANK_VCCIO=1.5': '1',
        },
        'connections': {},
    }


def _oser8_cells(typ, iob_type='OBUF', **extra_parms):
    parms = {'OUTMODE': 'ODDRX4', 'GSREN': 'false', 'LSREN': 'true', **extra_parms}
    return {
        'u_iob': _iob_cell(iob_type),
        'u_os': {
            'type': typ,
            'parameters': parms,
            'attributes': {'NEXTPNR_BEL': 'X19Y54/IOLOGICAO', 'IOLOGIC_FCLK': 'HCLK_OUT0'},
            'connections': {'FCLK': [4], 'PCLK': [5], 'RESET': [6]},
        },
        'u_os_aux': {
            'type': 'IOLOGIC_DUMMY',
            'parameters': {'OUTMODE': 'DDRENABLE'},
            'attributes': {
                'NEXTPNR_BEL': 'X19Y54/IOLOGICBO',
                'IOLOGIC_TYPE': 'DUMMY',
                'MAIN_CELL': 'u_os',
                'IOLOGIC_FCLK': 'HCLK_OUT0',
            },
            'connections': {'PCLK': [5], 'RESET': [6]},
        },
    }


def _ides8_cells(typ, iob_type='IBUF'):
    return {
        'u_iob': _iob_cell(iob_type),
        'u_id': {
            'type': typ,
            'parameters': {
                'INMODE': 'MIDDRX4' if typ == 'IDES8_MEM' else 'IDDRX4',
                'GSREN': 'false',
                'LSREN': 'true',
            },
            'attributes': {'NEXTPNR_BEL': 'X19Y54/IOLOGICAI', 'IOLOGIC_FCLK': 'HCLK_OUT0'},
            'connections': {'FCLK': [4], 'PCLK': [5], 'RESET': [6]},
        },
        'u_id_aux': {
            'type': 'IOLOGIC_DUMMY',
            'parameters': {'INMODE': 'DDRENABLE'},
            'attributes': {
                'NEXTPNR_BEL': 'X19Y54/IOLOGICBI',
                'IOLOGIC_TYPE': 'DUMMY',
                'MAIN_CELL': 'u_id',
                'IOLOGIC_FCLK': 'HCLK_OUT0',
            },
            'connections': {'PCLK': [5], 'RESET': [6]},
        },
    }


class GW2AMemIologicTests(unittest.TestCase):
    """Verify GW2A OSER8_MEM and IDES8_MEM IOLOGIC fuse emission."""

    def setUp(self):
        if not CHIPDB.exists():
            self.skipTest(f'{CHIPDB.name} not built')

    def test_oser8_mem_tclk_sources_pol_and_hwl(self):
        p_os8, f_os8 = pack_tile_fuses(_oser8_cells('OSER8'))
        self.assertEqual(p_os8.returncode, 0, p_os8.stderr)

        p_def, f_def = pack_tile_fuses(_oser8_cells('OSER8_MEM', TCLK_SOURCE='DEFAULT'))
        self.assertEqual(p_def.returncode, 0, p_def.stderr)
        p_dqsw, f_dqsw = pack_tile_fuses(_oser8_cells('OSER8_MEM', TCLK_SOURCE='DQSW'))
        self.assertEqual(p_dqsw.returncode, 0, p_dqsw.stderr)
        self.assertEqual(f_def, f_dqsw)
        # Switching CLKODDRMUX_WRCLK from ECLK0/NEXTCLK to DQSW on both sites
        self.assertEqual(f_def - f_os8, {(25, 45), (27, 13)})
        self.assertEqual(f_os8 - f_def, {(25, 14), (27, 43)})

        p_270, f_270 = pack_tile_fuses(_oser8_cells('OSER8_MEM', TCLK_SOURCE='DQSW270'))
        self.assertEqual(p_270.returncode, 0, p_270.stderr)
        self.assertEqual(f_270 - f_def, {(25, 14), (27, 43)})
        self.assertEqual(f_def - f_270, set())

        p_pol, f_pol = pack_tile_fuses(_oser8_cells('OSER8_MEM', TCLK_SOURCE='DEFAULT', TXCLK_POL='1'))
        self.assertEqual(p_pol.returncode, 0, p_pol.stderr)
        self.assertEqual(f_pol - f_def, {(26, 4)})

        p_hwl, f_hwl = pack_tile_fuses(_oser8_cells('OSER8_MEM', TCLK_SOURCE='DEFAULT', HWL='true'))
        self.assertEqual(p_hwl.returncode, 0, p_hwl.stderr)
        self.assertEqual(f_hwl - f_def, {(25, 13)})

    def test_ides8_mem_middrx4_and_fifo(self):
        p_id8, f_id8 = pack_tile_fuses(_ides8_cells('IDES8'))
        self.assertEqual(p_id8.returncode, 0, p_id8.stderr)

        p_mem, f_mem = pack_tile_fuses(_ides8_cells('IDES8_MEM'))
        self.assertEqual(p_mem.returncode, 0, p_mem.stderr)
        # INMODE=MIDDRX4 -> (26, 5), FIFO=ENABLE -> (25, 15) on IOLOGICA only
        self.assertEqual(f_mem - f_id8, {(25, 15), (26, 5)})
        self.assertEqual(f_id8 - f_mem, set())

    def test_bidirectional_oser8_mem_and_ides8_mem_union(self):
        os_cells = _oser8_cells('OSER8_MEM', iob_type='IOBUF', TCLK_SOURCE='DQSW270')
        p_os, f_os = pack_tile_fuses(os_cells)
        self.assertEqual(p_os.returncode, 0, p_os.stderr)

        id_cells = _ides8_cells('IDES8_MEM', iob_type='IOBUF')
        del id_cells['u_iob']
        p_bi, f_bi = pack_tile_fuses({**os_cells, **id_cells})
        self.assertEqual(p_bi.returncode, 0, p_bi.stderr)
        # Exact 7 fuses added by IDES8_MEM over OSER8_MEM + IOBUF
        self.assertEqual(f_bi - f_os, {(25, 2), (25, 15), (25, 24), (25, 25), (25, 32), (26, 5), (26, 34)})
        self.assertEqual(f_os - f_bi, set())

    def test_iobuf_tri_mux_tmddr_only_when_oen_from_output_iologic(self):
        # IOBUF with OEN driven by OSER8_MEM (disconnected OEN + NET_OEN=NET) sets TRI_MUX=TMDDR (27, 24)
        p_os, f_os = pack_tile_fuses(_oser8_cells('OSER8_MEM', iob_type='IOBUF', TCLK_SOURCE='DQSW270'))
        self.assertEqual(p_os.returncode, 0, p_os.stderr)
        self.assertIn((27, 24), f_os)

        # IOBUF with IDES8_MEM only (fabric OEN net) must NOT set TRI_MUX=TMDDR
        id_fabric = _ides8_cells('IDES8_MEM', iob_type='IOBUF')
        id_fabric['u_iob']['connections'] = {'OEN': [6]}
        p_id, f_id = pack_tile_fuses(id_fabric)
        self.assertEqual(p_id.returncode, 0, p_id.stderr)
        self.assertNotIn((27, 24), f_id)

        # ELVDS_IOBUF with OSER8_MEM sets TRI_MUX=TMDDR ((27,24) on IOBA, (24,33) on IOBB)
        elvds_cells = _oser8_cells('OSER8_MEM', iob_type='IOBUF', TCLK_SOURCE='DQSW270')
        elvds_cells['u_iob']['parameters']['DIFF_TYPE'] = 'ELVDS_IOBUF'
        elvds_cells['u_iob']['parameters']['DIFF'] = 'P'
        elvds_cells['u_iob']['attributes'] = {
            'NEXTPNR_BEL': 'X20Y54/IOBA',
            '&IO_TYPE=LVDS25E': '1',
            '&DRIVE=8': '1',
        }
        elvds_cells['u_iob_n'] = {
            'type': 'IOBUF',
            'parameters': {'DIFF_TYPE': 'ELVDS_IOBUF', 'DIFF': 'N', 'NET_I': 'NET', 'NET_IO': 'NET', 'NET_O': 'NET', 'NET_OEN': 'NET'},
            'attributes': {
                'NEXTPNR_BEL': 'X20Y54/IOBB',
                '&IO_TYPE=LVDS25E': '1',
                '&DRIVE=8': '1',
            },
            'connections': {},
        }
        elvds_cells['u_os']['attributes']['NEXTPNR_BEL'] = 'X20Y54/IOLOGICAO'
        elvds_cells['u_os_aux']['attributes']['NEXTPNR_BEL'] = 'X20Y54/IOLOGICBO'
        p_el, f_el = pack_tile_fuses(elvds_cells, coord=(54, 20))
        self.assertEqual(p_el.returncode, 0, p_el.stderr)
        self.assertTrue({(27, 24), (24, 33)} <= f_el)


if __name__ == '__main__':
    unittest.main()
