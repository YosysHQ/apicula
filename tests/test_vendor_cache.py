"""The vendor-result cache of tools/tiled_fuzzer.py: what its key covers, and
that cached runs carry no workdir path."""
import gzip
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import tiled_fuzzer  # noqa: E402
from apycula import codegen  # noqa: E402


def design(lut_init='16\'h8000', loc='R2C2[0][A]'):
    mod, cst = codegen.Module(), codegen.Constraints()
    lut = codegen.Primitive('LUT4', 'inst0')
    lut.portmap = {'F': 'f', 'I0': 'a', 'I1': 'a', 'I2': 'a', 'I3': 'a'}
    lut.params = {'INIT': lut_init}
    mod.primitives['inst0'] = lut
    mod.inputs.add('a')
    mod.outputs.add('f')
    cst.cells['inst0'] = loc
    return mod, cst


def key(*, mod_args={}, iob_regs=(), part='GW1NR-LV9QN88PC6/I5', ide='ide-a'):
    mod, cst = design(**mod_args)
    return tiled_fuzzer.vendor_key(tiled_fuzzer.vendor_pnr(mod, cst, 'GW1N-9C', part, iob_regs), ide)


class TestVendorKey(unittest.TestCase):
    def test_inputs_change_the_key(self):
        keys = [key(), key(mod_args={'lut_init': '16\'h0001'}), key(mod_args={'loc': 'R2C3[0][A]'}),
                key(iob_regs=['ireg']), key(part='GW1NR-LV9QN88C6/I5'), key(ide='ide-b')]
        self.assertEqual(len(set(keys)), len(keys))
        self.assertEqual(key(), key())

    def test_paths_do_not_leak(self):
        # the same run, stored from one workdir and restored into another
        with tempfile.TemporaryDirectory() as tmp:
            a, b, cache = (os.path.join(tmp, d) for d in ('a/vendor', 'b/vendor', 'cache'))
            os.makedirs(os.path.join(a, 'impl/pnr'))
            with open(os.path.join(a, 'impl/pnr/top.log'), 'w') as f:
                f.write(f'Reading netlist file: "{a}/top.v"\n')
            tiled_fuzzer.store_vendor(cache, 'k', a)
            with open(os.path.join(cache, 'k.tar.gz'), 'rb') as f:
                self.assertNotIn(a.encode(), gzip.decompress(f.read()))
            os.makedirs(b)
            self.assertTrue(tiled_fuzzer.restore_vendor(cache, 'k', b))
            with open(os.path.join(b, 'impl/pnr/top.log')) as f:
                self.assertEqual(f.read(), f'Reading netlist file: "{b}/top.v"\n')
            self.assertFalse(tiled_fuzzer.restore_vendor(cache, 'missing', b))


if __name__ == '__main__':
    unittest.main()
