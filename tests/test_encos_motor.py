"""Unit tests for ENCOS protocol validation and TX/RX mixing protection."""
from __future__ import annotations

import os
import struct
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from canable_sdk import CANFrame
from plugins.encos_motor import protocol as proto
from plugins.encos_motor.models import MODEL_MAP, MitRanges
from plugins.encos_motor.plugin import EncosMotorPlugin
from plugins.encos_motor.strings import tr
from plugins.encos_motor.widget import EncosPanel


class _FakeCtx:
    def __init__(self, connected: bool = True, fd_mode: bool = False):
        self._connected = connected
        self._fd_mode = fd_mode
        self._settings: dict = {}
        self.sent: list[CANFrame] = []

    def get_setting(self, key: str, default=None):
        return self._settings.get(key, default)

    def set_setting(self, key: str, value) -> None:
        self._settings[key] = value

    def is_connected(self) -> bool:
        return self._connected

    def is_fd_mode(self) -> bool:
        return self._fd_mode

    def send_frame(self, frame: CANFrame) -> None:
        self.sent.append(frame)

    def register_i18n(self, key: str, zh: str, en: str) -> str:
        from cangui.i18n import _TR, _
        _TR[key] = {"zh": zh, "en": en}
        return _(key)


class EncosProtocolValidationTests(unittest.TestCase):
    def setUp(self):
        self.ranges = MODEL_MAP["EC-A6416-P2-25"].ranges

    def test_rejects_servo_pos_control_frames_across_angles(self):
        for angle in (-36000.0, -90.0, -0.001, 0.0, 2.0, 35.0, 90.0, 160.0):
            for ack in (0, 1, 2, 3):
                with self.subTest(angle=angle, ack=ack):
                    cmd = proto.frame_servo_position(1, angle, 10.0, 2.0, ack, False)
                    self.assertIsNone(proto.parse_feedback(cmd, self.ranges))

    def test_rejects_captured_live_bus_control_frames(self):
        for raw_hex in (
            "28 41 80 00 00 07 81 92",
            "28 41 80 00 00 07 81 91",
        ):
            frame = CANFrame(can_id=1, data=bytes.fromhex(raw_hex))
            self.assertIsNone(proto.parse_feedback(frame, self.ranges))

    def test_rejects_other_control_modes_and_tx_frames(self):
        frames = [
            proto.frame_mit_control(1, 15.0, 0.5, 0.0, 0.0, 0.0, self.ranges, False),
            proto.frame_servo_speed(1, 50.0, 10.0, 1, False),
            proto.frame_current_torque_brake(1, proto.SUB_CURRENT, 5.0, 1, False),
            proto.frame_current_torque_brake(1, proto.SUB_TORQUE, 5.0, 2, False),
            proto.frame_current_torque_brake(1, proto.SUB_EM_BRAKE, 1.0, 1, False),
            proto.frame_config_param(1, proto.CFG_ACCEL, (20.0,), False),
            proto.frame_config_param(1, proto.CFG_COMM_MODE, (0,), False),
            proto.frame_query_param(1, proto.QRY_POS, False),
        ]
        for frame in frames:
            with self.subTest(data=proto.format_hex(frame.data)):
                self.assertIsNone(proto.parse_feedback(frame, self.ranges))

        tx_echo = CANFrame(can_id=1, data=bytes.fromhex("20 86 40 80 08 3B 6E 71"), is_tx=True)
        self.assertIsNone(proto.parse_feedback(tx_echo, self.ranges))

    def test_rejects_invalid_error_codes_and_statuses_but_accepts_valid_feedback(self):
        # Invalid err > 7 on types 1, 2, 3, 4, 6
        self.assertIsNone(proto.parse_feedback(CANFrame(1, bytes([0x28]) + b"\x00" * 7), self.ranges))
        self.assertIsNone(proto.parse_feedback(CANFrame(1, bytes([0x48]) + b"\x00" * 7), self.ranges))
        self.assertIsNone(proto.parse_feedback(CANFrame(1, bytes([0x68]) + b"\x00" * 7), self.ranges))
        self.assertIsNone(proto.parse_feedback(CANFrame(1, bytes([0x88, 0x01, 0x01])), self.ranges))
        self.assertIsNone(proto.parse_feedback(CANFrame(1, bytes([0xC8, 0x01])), self.ranges))
        # Invalid status/brake bytes on types 4 and 6
        self.assertIsNone(proto.parse_feedback(CANFrame(1, bytes([0x80, 0x01, 0x02])), self.ranges))
        self.assertIsNone(proto.parse_feedback(CANFrame(1, bytes([0xC0, 0x02])), self.ranges))

        # Genuine feedback types 1..6 including real faults err=1..7
        for err in range(8):
            t1 = proto.parse_feedback(CANFrame(1, bytes([0x20 | err, 0x86, 0x40, 0x80, 0x08, 0x3B, 0x6E, 0x71])), self.ranges)
            self.assertIsNotNone(t1)
            self.assertEqual((t1.kind, t1.error), (1, err))

            t2 = proto.parse_feedback(CANFrame(1, bytes([0x40 | err]) + struct.pack(">fhB", 35.0, -112, 110)), self.ranges)
            self.assertIsNotNone(t2)
            self.assertEqual((t2.kind, t2.error), (2, err))

            t3 = proto.parse_feedback(CANFrame(1, bytes([0x60 | err]) + struct.pack(">fhB", 50.0, 200, 110)), self.ranges)
            self.assertIsNotNone(t3)
            self.assertEqual((t3.kind, t3.error), (3, err))

            t4 = proto.parse_feedback(CANFrame(1, bytes([0x80 | err, 0x01, 0x01])), self.ranges)
            self.assertIsNotNone(t4)
            self.assertEqual((t4.kind, t4.error, t4.values), (4, err, (True,)))

            t6 = proto.parse_feedback(CANFrame(1, bytes([0xC0 | err, 0x01])), self.ranges)
            self.assertIsNotNone(t6)
            self.assertEqual((t6.kind, t6.error, t6.values), (6, err, (True,)))

        # Type 5 accepts err 0..31 per manual §10.5 header
        t5 = proto.parse_feedback(CANFrame(1, bytes([0xA8, proto.QRY_POS]) + struct.pack(">f", 12.5)), self.ranges)
        self.assertIsNotNone(t5)
        self.assertEqual((t5.kind, t5.error, t5.code), (5, 8, proto.QRY_POS))

        # 0xFF 0xFE config echo and 0xEE Kt segment reply
        fe = proto.parse_feedback(CANFrame(1, bytes([0xFF, 0xFE, proto.CFG_ACCEL]) + struct.pack(">H", 1500)), self.ranges)
        self.assertIsNotNone(fe)
        self.assertEqual((fe.kind, fe.code, fe.values), (0xFE, proto.CFG_ACCEL, (15.0,)))

        ee = proto.parse_feedback(CANFrame(1, bytes([0xEE, 0x21, 0x0F, 0xA0, 0xFA, 0x0F, 0xA0, 0xFA])), self.ranges)
        self.assertIsNotNone(ee)
        self.assertEqual((ee.kind, ee.code, ee.values[0]), (0xEE, 1, 1))

    def test_is_paired_control_response_rules(self):
        req_ack2 = proto.frame_servo_position(1, 1.0, 10.0, 2.0, 2, False)
        req_ack2.timestamp = 1.000
        rep_t2 = CANFrame(1, bytes.fromhex("40 42 0B FF 90 00 AA 6E"), timestamp=1.002)
        rep_t1 = CANFrame(1, bytes.fromhex("20 86 40 80 08 3B 6E 71"), timestamp=1.002)
        rep_late = CANFrame(1, bytes.fromhex("40 42 0B FF 90 00 AA 6E"), timestamp=1.020)
        rep_fault = CANFrame(1, bytes.fromhex("41 42 0B FF 90 00 AA 6E"), timestamp=1.002)

        self.assertTrue(proto.is_paired_control_response(req_ack2, rep_t2))
        self.assertFalse(proto.is_paired_control_response(req_ack2, rep_t1))
        self.assertFalse(proto.is_paired_control_response(req_ack2, rep_late))
        self.assertFalse(proto.is_paired_control_response(req_ack2, rep_fault))


class EncosPanelMixingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])
        EncosMotorPlugin().init(_FakeCtx())

    def setUp(self):
        self.ctx = _FakeCtx(connected=True, fd_mode=False)
        self.ctx.set_setting("encos_motor.model", "EC-A6416-P2-25")
        self.ctx.set_setting("encos_motor.motor_id", 1)
        self.panel = EncosPanel(self.ctx)

    def tearDown(self):
        self.panel.shutdown()
        self.panel.deleteLater()

    def test_interleaved_external_master_servo_pos_frames_keep_telemetry_steady(self):
        cmd_ack2 = CANFrame(1, bytes.fromhex("28 41 80 00 00 07 81 92"), timestamp=1.000)
        rep_t2 = CANFrame(1, bytes.fromhex("40 42 0B FF 90 00 AA 6E"), timestamp=1.002)
        cmd_ack1 = CANFrame(1, bytes.fromhex("28 41 80 00 00 07 81 91"), timestamp=1.010)
        rep_t1 = CANFrame(1, bytes.fromhex("20 86 40 80 08 3B 6E 71"), timestamp=1.012)

        # Feed mixed batch including a control frame at the very end of the batch
        self.panel.on_frames([cmd_ack2, rep_t2, cmd_ack1, rep_t1, cmd_ack2])

        self.assertIn("+35.", self.panel.tele_pos.text())
        self.assertEqual(self.panel.tele_err.text(), tr("Err.0"))
        self.assertIn("30.0 °C", self.panel.tele_mtemp.text())
        self.assertIn("31.5 °C", self.panel.tele_mostemp.text())
        self.assertEqual(self.panel._last_error, 0)
        self.assertIn("20 86 40 80 08 3B 6E 71", self.panel.tele_rx_hex.text())

    def test_ambiguous_0x27_control_frame_filtered_in_batch_and_across_boundary(self):
        # Establish clean baseline from Type 1
        baseline = CANFrame(1, bytes.fromhex("20 86 40 80 08 3B 6E 71"), timestamp=0.900)
        self.panel.on_frames([baseline])
        pos_before = self.panel.tele_pos.text()

        # pos=1.0° produces Byte0 == 0x27 (ambiguous with Type 1 Err.7)
        cmd_t2 = proto.frame_servo_position(1, 1.0, 10.0, 2.0, 2, False)
        cmd_t2.timestamp = 1.000
        rep_t2 = CANFrame(1, bytes.fromhex("40 42 0B FF 90 00 AA 6E"), timestamp=1.002)

        # Within a single batch
        self.panel.on_frames([cmd_t2, rep_t2])
        self.assertEqual(self.panel._last_error, 0)
        self.assertEqual(self.panel.tele_err.text(), tr("Err.0"))
        self.assertIn("+35.", self.panel.tele_pos.text())

        # Across a batch boundary (ack=1 -> Type 1)
        cmd_t1 = proto.frame_servo_position(1, 1.0, 10.0, 2.0, 1, False)
        cmd_t1.timestamp = 2.000
        rep_t1 = CANFrame(1, bytes.fromhex("20 86 40 80 08 3B 6E 71"), timestamp=2.002)
        self.panel.on_frames([cmd_t1])
        self.assertIsNotNone(self.panel._pending_ambiguous)
        self.panel.on_frames([rep_t1])
        self.assertIsNone(self.panel._pending_ambiguous)
        self.assertEqual(self.panel._last_error, 0)
        self.assertEqual(self.panel.tele_err.text(), tr("Err.0"))
        self.assertEqual(self.panel.tele_pos.text(), pos_before)

    def test_genuine_drv_fault_0x27_displayed_and_stops_periodic_tx(self):
        drv_fault = CANFrame(1, bytes.fromhex("27 86 40 80 08 3B 6E 71"), timestamp=1.000)

        # Case A: repeated genuine DRV fault in one batch
        self.panel.stop_on_fault_chk.setChecked(True)
        self.panel._toggle_periodic()
        self.assertTrue(self.panel._periodic_active)
        self.panel.on_frames([drv_fault, CANFrame(1, bytes.fromhex("27 86 40 80 08 3B 6E 71"), timestamp=1.010)])
        self.assertEqual(self.panel._last_error, 7)
        self.assertEqual(self.panel.tele_err.text(), tr("Err.7"))
        self.assertFalse(self.panel._periodic_active)

        # Case B: isolated genuine DRV fault flushed by timeout
        self.panel._last_error = 0
        self.panel._toggle_periodic()
        self.assertTrue(self.panel._periodic_active)
        self.panel.on_frames([drv_fault])
        self.assertIsNotNone(self.panel._pending_ambiguous)
        self.panel._flush_pending_ambiguous()
        self.assertIsNone(self.panel._pending_ambiguous)
        self.assertEqual(self.panel._last_error, 7)
        self.assertEqual(self.panel.tele_err.text(), tr("Err.7"))
        self.assertFalse(self.panel._periodic_active)


if __name__ == "__main__":
    unittest.main()
