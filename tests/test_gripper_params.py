"""Protocol vectors for the G0-0001 gripper parameter plugin."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import struct
import unittest

from PySide6.QtWidgets import QApplication

from canable_sdk import CANFrame
from plugins.gripper_params import protocol as P


class GripperParamsProtocolTests(unittest.TestCase):
    def test_parameter_schema_size_and_round_trip(self):
        params = P.G0Parameters()
        raw = params.pack()
        self.assertEqual(len(raw), 1303)
        unpacked = P.G0Parameters.unpack(raw)
        self.assertEqual(unpacked.created_at, params.created_at)
        self.assertEqual(unpacked.points[0], (1.0, 0.0, 20.0))
        self.assertEqual(unpacked.closing_direction, (1, -1))

    def test_info_read_and_write_frame_vectors(self):
        info = P.build_info_query()
        self.assertEqual(info.can_id, P.HOST_ID)
        self.assertTrue(info.fd)
        self.assertFalse(info.brs)
        self.assertEqual(info.data, bytes.fromhex('01 01 00 00 00 00 00 00'))

        read = P.build_read_block(56, P.MAX_BLOCK, seq=3)
        self.assertEqual(read.can_id, P.HOST_ID)
        self.assertEqual(read.data[:8], bytes.fromhex('01 02 03 00 38 00 38 00'))

        raw = P.G0Parameters().pack()
        begin = P.build_write_begin(raw, seq=4)
        self.assertEqual(begin.data[:4], bytes.fromhex('01 03 04 00'))
        size, crc = struct.unpack_from('<II', begin.data, 4)
        self.assertEqual(size, len(raw))
        self.assertEqual(crc, P.crc32(raw))

        block = P.build_write_data(56, raw[56:112], seq=5)
        self.assertEqual(block.data[:8], bytes.fromhex('01 04 05 00 38 00 38 00'))
        self.assertEqual(block.data[8:], raw[56:112])

    def test_parse_info_and_block_responses(self):
        info_data = bytearray(20)
        info_data[:4] = bytes.fromhex('01 81 02 00')
        struct.pack_into('<IIII', info_data, 4, 1303, 7, 0x12345678, P.SCHEMA_MAGIC)
        info_frame = CANFrame(can_id=P.NODE_ID, data=bytes(info_data), fd=True)
        parsed = P.parse_response(info_frame)
        self.assertIsNotNone(parsed)
        cmd, status, seq, offset, length, info = parsed
        self.assertEqual((cmd, status, seq, offset, length), (0x81, 0, 2, 0, 0))
        self.assertEqual(info.size, 1303)
        self.assertEqual(info.revision, 7)

        block_data = bytearray(64)
        block_data[:8] = bytes.fromhex('01 82 03 00 38 00 38 00')
        block_data[8:64] = bytes(range(56))
        block_frame = CANFrame(can_id=P.NODE_ID, data=bytes(block_data), fd=True)
        parsed = P.parse_response(block_frame)
        self.assertIsNotNone(parsed)
        cmd, status, seq, offset, length, payload = parsed
        self.assertEqual((cmd, status, seq, offset, length), (0x82, 0, 3, 56, 56))
        self.assertEqual(payload, bytes(range(56)))

    def test_invalid_responses_are_rejected(self):
        valid = CANFrame(can_id=P.NODE_ID, data=bytes.fromhex('01 81 00 00') + bytes(16), fd=True)
        invalid = (
            valid.__class__(can_id=P.HOST_ID, data=valid.data, fd=True),
            valid.__class__(can_id=P.NODE_ID, data=valid.data, fd=True, brs=True),
            valid.__class__(can_id=P.NODE_ID, data=valid.data, fd=True, extended=True),
            valid.__class__(can_id=P.NODE_ID, data=valid.data, fd=False),
            valid.__class__(can_id=P.NODE_ID, data=b'', fd=True),
            valid.__class__(can_id=P.NODE_ID, data=bytes([2]) + valid.data[1:], fd=True),
        )
        for frame in invalid:
            with self.subTest(frame=frame):
                self.assertIsNone(P.parse_response(frame))

    def test_flash_error_carries_ring_storage_detail(self):
        ack = CANFrame(
            can_id=P.NODE_ID,
            data=bytes.fromhex('01 85 04 05') + struct.pack('<I', 9),
            fd=True,
        )
        parsed = P.parse_response(ack)
        self.assertIsNotNone(parsed)
        cmd, status, seq, offset, length, payload = parsed
        self.assertEqual((cmd, status, seq, offset, length), (0x85, 5, 4, 0, 0))
        self.assertEqual(payload, 9)


class FakeContext:
    def __init__(self):
        self.frames = []
        self.connected = True
        self.fd = True
        self.bitrate = 1_000_000
        self.data_bitrate = 1_000_000

    def register_i18n(self, key, zh, en):
        pass
    def get_setting(self, key, default=None):
        return default
    def set_setting(self, key, value):
        pass
    def send_frame(self, frame):
        self.frames.append(frame)
    def is_connected(self):
        return self.connected
    def is_fd_mode(self):
        return self.fd
    def get_bitrate(self):
        return self.bitrate
    def get_data_bitrate(self):
        return self.data_bitrate
    def status_message(self, *args):
        pass


class GripperParamsReadProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_read_status_reports_block_progress(self):
        from plugins.gripper_params.widget import GripperParamsPanel

        ctx = FakeContext()
        panel = GripperParamsPanel(ctx)
        panel.on_activated()
        panel.read_parameters()
        self.assertEqual(ctx.frames[-1], P.build_info_query())
        self.assertEqual(panel._status.text(), '正在读取参数信息...')

        info = bytearray(20)
        info[:4] = bytes.fromhex('01 81 01 00')
        struct.pack_into('<IIII', info, 4, 1303, 1, 0x12345678, P.SCHEMA_MAGIC)
        panel.on_frames([CANFrame(can_id=P.NODE_ID, data=bytes(info), fd=True)])
        self.assertEqual(panel._status.text(), '正在读取参数：0/1303（0%）')

        block = bytearray(64)
        block[:8] = bytes.fromhex('01 82 02 00 00 00 38 00')
        block[8:] = bytes(range(56))
        panel.on_frames([CANFrame(can_id=P.NODE_ID, data=bytes(block), fd=True)])
        self.assertEqual(panel._status.text(), '正在读取参数：56/1303（4%）')


if __name__ == '__main__':
    unittest.main()
