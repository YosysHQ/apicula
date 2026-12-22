import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from apycula import bslib, chipdb

ROOT = Path(__file__).resolve().parent.parent
CHIPDB = ROOT / 'apycula' / 'GW1NZ-1.msgpack.xz'


def pack_routing(pips):
    """ Pack a GW1NZ-1 netlist holding one net routed through PIPS and return
    the tiles of the bitstream. """
    routing = ''.join(f"{pip.rsplit('/', 1)[0]};{pip};5;" for pip in pips)
    netlist = {'modules': {'top': {
        'settings': {'packer.chipdb': 'GW1NZ-1'},
        'netnames': {
            '$PACKER_GND': {'bits': [2], 'attributes': {'ROUTING': ''}},
            '$PACKER_VCC': {'bits': [3], 'attributes': {'ROUTING': ''}},
            'lw': {'bits': [4], 'attributes': {'ROUTING': routing}},
        },
        'cells': {},
    }}}
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, 'pnr.json'), 'w') as f:
            json.dump(netlist, f)
        subprocess.run([sys.executable, '-m', 'apycula.gowin_pack', '-d', 'GW1NZ-1', '-o', 'top.fs', 'pnr.json'],
                       cwd=tmp, check=True, capture_output=True, env={**os.environ, 'PYTHONPATH': str(ROOT)})
        bm, _, _, _ = bslib.read_bitstream(os.path.join(tmp, 'top.fs'))
    return chipdb.tile_bitmap(chipdb.load_chipdb(str(CHIPDB)), bm, empty=True)


class GW1NZ1LongWireSpineTests(unittest.TestCase):
    """ The fuse of an LWTn -> LWSPINE clock pip disconnects the spine (#721).

    IDE 1.9.11.03 bitstream for a GW1NZ-1 netlist with one long-wire clock
    enable (CLOCK_LOC "ice" BUFS = CE, loads in both halves) drives LWT0 and
    leaves (23,58) (LWT0 -> LWSPINETL0) and (24,59) (LWT0 -> LWSPINETR0) of
    tile (9,0) clear. """

    def setUp(self):
        if not CHIPDB.exists():
            self.skipTest(f'{CHIPDB.name} not built')

    def test_used_spine_fuses_clear(self):
        tile = pack_routing(['X9Y0/LWSPINETL0/LWT0', 'X9Y0/LWSPINETR0/LWT0'])[(0, 9)]
        self.assertEqual((tile[23][58], tile[24][59]), (0, 0))


if __name__ == '__main__':
    unittest.main()
