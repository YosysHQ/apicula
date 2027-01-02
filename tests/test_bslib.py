import os
import tempfile
import unittest

from apycula.bslib import read_bitstream, write_bitstream


class FsMetadataCommentTests(unittest.TestCase):
    # Gowin programmer tools refuse to process an FS file that carries no
    # "//UserCode" comment (https://github.com/YosysHQ/apicula/issues/566)
    def _make_stream(self):
        hdr = [
            bytearray(b'\xff' * 20),
            bytearray(b'\xff' * 2),
            bytearray(b'\xa5\xc3'),
            bytearray(b'\x06\x00\x00\x00\x00\x01\x28\x1b'),  # GW5A-25A
            bytearray(b'\x10\x00\x00\x00\x00\xae\x00\x00'),
            bytearray(b'\x3b\x80\x00\x00\x00\x00\x00\x00'),  # frame count line
        ]
        ftr = [
            bytearray(b'\x68\x00\x00\x00\x00\x00\x00\x00'),
            bytearray(b'\x0a\x00\x00\x00\x00\x00\x6e\x38'),
            bytearray(b'\x08\x00\x00\x00'),
            bytearray(b'\xff' * 8),
            bytearray(b'\xff' * 2),
        ]
        bs = [[0] * 8, [1] * 8]
        return hdr, bs, ftr

    def test_write_emits_usercode_comment(self):
        hdr, bs, ftr = self._make_stream()
        with tempfile.TemporaryDirectory() as tmp:
            fs = os.path.join(tmp, 'test.fs')
            write_bitstream(fs, bs, hdr, ftr, compress=False, extra_slots=None)
            with open(fs) as f:
                lines = f.read().splitlines()

        # the vendor default sets UserCode equal to the footer checksum
        self.assertEqual(lines[0], '//CheckSum: 0x6E38')
        self.assertEqual(lines[1], '//UserCode: 0x00006E38')

    def test_read_skips_metadata_comments(self):
        hdr, bs, ftr = self._make_stream()
        with tempfile.TemporaryDirectory() as tmp:
            fs = os.path.join(tmp, 'test.fs')
            write_bitstream(fs, bs, hdr, ftr, compress=False, extra_slots=None)
            bitmap, hdr_out, ftr_out, _ = read_bitstream(fs)

        self.assertIn(bytearray(b'\x10\x00\x00\x00\x00\xae\x00\x00'), hdr_out)
        self.assertIn(bytearray(b'\x0a\x00\x00\x00\x00\x00\x6e\x38'), ftr_out)


class FrameCrcTests(unittest.TestCase):
    def _read_stream(self, commands):
        with tempfile.TemporaryDirectory() as tmp:
            fs = os.path.join(tmp, 'test.fs')
            with open(fs, 'w') as f:
                for command in commands:
                    f.write(''.join(f'{byte:08b}' for byte in bytes.fromhex(command)) + '\n')
            return read_bitstream(fs)

    def test_vendor_no_crc_frame_layout(self):
        # Synthetic payload in the Gowin 1.9.10.03 GW1N-9C layout
        # measured in #727: 355 payload bytes and six FF trailer bytes.
        commands = [
            'ff' * 20, 'ffff', 'a5c3',
            '860000001100481b',
            '9000000000000000',
            'bb000002',
            'a6' * 355 + 'ff' * 6,
            '59' * 355 + 'ff' * 6,
            '8a00000000000000',
            '88000000',
        ]
        bitmap, hdr, ftr, slots = self._read_stream(commands)

        # Four leading pad bits are discarded and each row is reversed.
        self.assertEqual([list(row) for row in bitmap], [
            [0, 1, 1, 0, 0, 1, 0, 1] * 354 + [0, 1, 1, 0],
            [1, 0, 0, 1, 1, 0, 1, 0] * 354 + [1, 0, 0, 1],
        ])
        self.assertEqual(hdr[-1], bytes.fromhex('bb000002'))
        self.assertEqual(ftr[0], bytes.fromhex('8a00000000000000'))
        self.assertEqual(slots, {})

    def test_write_rejects_no_crc_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            fs = os.path.join(tmp, 'unsupported.fs')
            hdr = [bytearray.fromhex('bb000001')]
            ftr = [bytearray.fromhex('88000000')]
            with self.assertRaisesRegex(ValueError, 'frame CRCs disabled'):
                write_bitstream(fs, [[0] * 8], hdr, ftr, compress=False, extra_slots=None)
            self.assertFalse(os.path.exists(fs))

    def test_flagged_footer_commands_remain_footer(self):
        bitmap, _, ftr, _ = self._read_stream([
            'ff' * 20, 'ffff', 'a5c3',
            '860000001100481b',
            'bb000001',
            'a6' * 355 + 'ff' * 6,
            'bb000001',
            '8600000001020304',
            '88000000',
        ])
        self.assertEqual(len(bitmap), 1)
        self.assertEqual([row[0] for row in ftr], [0xbb, 0x86, 0x88])

    def test_compressed_no_crc_frame(self):
        # Commands 0x90 and 0xd1 still select compression and its run keys.
        bitmap, _, _, _ = self._read_stream([
            'ff' * 20, 'ffff', 'a5c3',
            '860000001100481b',
            '9000000000002000',
            'd100000000a50000',
            'bb000001',
            'ff' * 6 + 'a596' + 'ff' * 6,
            '88000000',
        ])
        self.assertEqual(list(bitmap[0]), [0, 1, 1, 0, 1, 0, 0, 1] + [0] * 64 + [1] * 4)


if __name__ == '__main__':
    unittest.main()
