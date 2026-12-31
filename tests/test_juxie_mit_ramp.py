"""MIT 位置读取与斜坡的 CAN 帧验证（无需电机或适配器）。"""
import os
import struct
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from canable_sdk import CANFrame
from plugins.juxie_motor import protocol as P
from plugins.juxie_motor.widget import JuxieMotorPanel


class MotorContext:
    def __init__(self):
        self.connected = True
        self.frames = []
        self.cyclic_calls = []
        self.cancelled_slots = []
        self.statuses = []
        self.settings = {"juxie_motor.auto_request": False,
                         "juxie_motor.auto_send": False}

    def get_setting(self, key, default):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value

    def is_connected(self):
        return self.connected

    def is_fd_mode(self):
        return True

    def send_frame(self, frame):
        self.frames.append(frame)

    def send_latest_frame(self, frame, max_queue_age, *, interval_ms=None, slot_key=None):
        self.cyclic_calls.append((frame, max_queue_age, interval_ms, slot_key))
        self.frames.append(frame)

    def cancel_latest_frame(self, frame=None, *, slot_key=None):
        self.cancelled_slots.append(slot_key if slot_key is not None else id(frame))

    def status_message(self, message, duration=0):
        self.statuses.append(message)


def feedback(dev_id, position_raw, *, temperature_raw=300, error_code=0, status=0xC0, **kwargs):
    kwargs.setdefault("timestamp", time.time())
    data = struct.pack(">hhhHhBB", position_raw, 0, 0, error_code, temperature_raw, 0x0A, status)
    return CANFrame(can_id=P.build_feedback_canid(dev_id), data=data, fd=True, **kwargs)


class MitRampTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.ctx = MotorContext()
        self.panel = JuxieMotorPanel(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.on_deactivating)
        self.panel._pos_slider.setValue(100)

    def assert_positions(self, *expected):
        frames = self.ctx.frames[-len(expected):]
        for dev_id, frame, angle in zip((1, 2), frames, expected):
            self.assertEqual(frame.can_id, P.build_mit_single_canid(dev_id))
            raw = int.from_bytes(frame.data[1:3], "big")
            degrees = (raw / 65535.0 * 2.0 - 1.0) * 180.0
            self.assertAlmostEqual(degrees, angle, delta=0.003)

    def test_mirror_waits_for_both_and_ramps_from_independent_positions(self):
        stale_mirror = feedback(2, -1000, timestamp=time.time() - 0.1)
        self.panel._send_btn.click()
        self.panel.on_frames([stale_mirror, feedback(1, -1000),
                              feedback(2, 1000, extended=True)])
        self.assertEqual([f.can_id for f in self.ctx.frames], [P.SYNC_ID])
        self.panel.on_frames([feedback(2, 2000)])
        primary = -1000 * 180 / 32767
        mirror = 2000 * 180 / 32767
        self.assert_positions(primary, mirror)
        self.panel._on_mit_tick()
        self.assert_positions(primary + 1.2, mirror - 1.2)

    def test_manual_send_stops_at_the_submitted_target(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._send_btn.click()
        self.panel.on_frames([feedback(1, 0)])
        self.assert_positions(0.0)
        self.panel._pos_slider.setValue(200)
        for i in range(1, 10):
            self.panel._on_mit_tick()
            # Simulate motor tracking commanded position so lead stays within limit
            pos_deg = min(10.0, i * 1.2)
            self.panel.on_frames([feedback(1, round(pos_deg * 32767 / 180))])
        self.assert_positions(10.0)
        self.assertFalse(self.panel._mit_timer.isActive())

    def test_auto_send_retargets_without_restarting_the_ramp(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._auto_send_chk.setChecked(True)
        self.panel._pos_slider.setValue(200)
        self.panel._pos_slider.setValue(100)
        self.assertEqual([f.can_id for f in self.ctx.frames], [P.SYNC_ID])
        self.panel.on_frames([feedback(1, 0)])
        self.panel._on_mit_tick()
        self.assert_positions(1.2)
        self.panel._pos_slider.setValue(-100)
        self.panel._on_mit_tick()
        self.assert_positions(0.0)

    def test_continuous_uses_fresh_feedback_and_keeps_sending(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel.on_frames([feedback(1, 1000, timestamp=time.time() - 0.1)])
        self.panel._pos_slider.setValue(150)  # stale slider far from actual 0 deg
        self.panel._mit_cont_chk.setChecked(True)
        self.assertEqual([f.can_id for f in self.ctx.frames], [P.SYNC_ID])
        self.panel.on_frames([feedback(1, 0)])
        # Continuous MIT syncs slider to live position on start so torque does not jump
        self.assertEqual(self.panel._pos_slider.value(), 0)
        self.assert_positions(0.0)
        self.panel._pos_slider.setValue(5)
        self.panel._on_mit_tick()
        self.assert_positions(0.5)
        self.assertTrue(self.panel._mit_timer.isActive())
        self.panel._mit_cont_chk.setChecked(False)
        self.assertFalse(self.panel._mit_timer.isActive())

    def test_timeout_and_mode_change_cancel_waiting(self):
        self.panel._send_btn.click()
        self.panel.on_frames([feedback(1, 0)])
        self.panel._on_mit_read_timeout()
        self.panel.on_frames([feedback(2, 0)])
        self.assertEqual([f.can_id for f in self.ctx.frames], [P.SYNC_ID])
        self.assertFalse(self.panel._mit_timer.isActive())
        self.panel._send_btn.click()
        self.panel._single_send.click()
        self.panel.on_frames([feedback(1, 0), feedback(2, 0)])
        self.assertEqual([f.can_id for f in self.ctx.frames],
                         [P.SYNC_ID, P.SYNC_ID, P.SINGLE_CONTROL_BASE | 1])

    def test_unrepresentable_feedback_does_not_start_ramp(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._pos_max_spin.setValue(90.0)
        self.panel._send_btn.click()
        self.panel.on_frames([feedback(1, -32768)])
        self.assertEqual([f.can_id for f in self.ctx.frames], [P.SYNC_ID])
        self.assertFalse(self.panel._mit_timer.isActive())
        self.assertFalse(self.panel._mit_read_timer.isActive())

    def test_angle_limits_restore_separately_for_mirror_and_single(self):
        self.panel._auto_send_chk.setChecked(True)
        self.panel._target_min_spin.setValue(-12.3)
        self.panel._target_max_spin.setValue(8.7)
        self.assertEqual(self.panel._pos_slider.minimum(), -123)
        self.assertEqual(self.panel._pos_slider.maximum(), 87)
        self.assertIn("-8.7~12.3°", self.panel._fb_head[1].text())

        self.panel._mirror_chk.setChecked(False)
        self.assertEqual(self.panel._target_limits(), (-180.0, 180.0))
        self.panel._target_max_spin.setValue(-5)
        self.panel._target_min_spin.setValue(-20)
        reopened = JuxieMotorPanel(self.ctx)
        self.addCleanup(reopened.deleteLater)
        self.assertEqual(reopened._target_limits(), (-20.0, -5.0))
        self.assertEqual(reopened._pos_slider.value(), -50)
        reopened._mirror_chk.setChecked(True)
        self.assertEqual(reopened._target_limits(), (-12.3, 8.7))
        self.assertEqual(self.ctx.frames, [])

    def test_pending_manual_move_uses_updated_limits(self):
        self.panel._send_btn.click()
        self.panel._target_max_spin.setValue(3)
        self.assertEqual([frame.can_id for frame in self.ctx.frames], [P.SYNC_ID])
        self.panel.on_frames([feedback(1, 0), feedback(2, 0)])
        for _ in range(3):
            self.panel._on_mit_tick()
        self.assert_positions(3, -3)
        self.assertFalse(self.panel._mit_timer.isActive())

    def test_wave_uses_saved_signed_endpoints_and_stops_at_lower_angle(self):
        self.panel._target_min_spin.setValue(-20)
        self.panel._wave_min_spin.setValue(-10)
        self.panel._wave_amp_spin.setValue(-2)
        reopened = JuxieMotorPanel(self.ctx)
        self.addCleanup(reopened.deleteLater)
        self.addCleanup(reopened.on_deactivating)
        self.assertEqual(self.ctx.frames, [])
        self.assertEqual(reopened._wave_pos(0), -10)
        self.assertEqual(reopened._wave_pos(1.5), -2)
        self.assertEqual(reopened._wave_pos(8), -10)
        reopened._wave_log_chk.setChecked(False)
        reopened._start_wave(randomize=True)
        # Wave waits for fresh feedback before sending any MIT command
        self.assertEqual(reopened._wave_phase, "reading")
        self.assertEqual([f.can_id for f in self.ctx.frames], [P.SYNC_ID])
        p_raw = round(-10.0 * 32767 / 180.0)
        m_raw = round(10.0 * 32767 / 180.0)
        reopened.on_frames([feedback(1, p_raw), feedback(2, m_raw)])
        self.assertEqual(reopened._wave_phase, "approach")
        reopened._on_wave_tick()
        self.assertEqual(reopened._wave_phase, "running")
        reopened._wave_update_cycle(0)
        self.assertGreaterEqual(reopened._wave_pos(1.5), -8.4)
        self.assertLessEqual(reopened._wave_pos(1.5), -2)
        reopened._stop_wave()
        self.assert_positions(-10, 10)
        self.assertEqual(reopened._wave_phase, "idle")

    def test_disconnect_cancels_waiting_until_user_restarts(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._mit_cont_chk.setChecked(True)
        self.ctx.connected = False
        self.panel.on_disconnect()
        self.assertFalse(self.panel._mit_read_timer.isActive())
        self.ctx.connected = True
        self.panel.on_connect()
        self.assertEqual([f.can_id for f in self.ctx.frames], [P.SYNC_ID])
        self.assertFalse(self.panel._mit_cont_chk.isChecked())
        self.panel._mit_cont_chk.setChecked(True)
        self.panel.on_frames([feedback(1, -32768)])
        self.assertEqual([f.can_id for f in self.ctx.frames[:2]], [P.SYNC_ID, P.SYNC_ID])
        self.assert_positions(-180.0)

    def test_max_follow_error_clamps_command_when_motor_lags(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._follow_err_spin.setValue(5.0)
        self.panel._pos_slider.setValue(300)  # 30.0 deg target
        self.panel._send_btn.click()
        self.panel.on_frames([feedback(1, 0)])
        for _ in range(15):
            # Motor stays stuck at 0 deg with fresh feedback
            self.panel.on_frames([feedback(1, 0)])
            self.panel._on_mit_tick()
        self.assert_positions(5.0)

    def test_stale_feedback_holds_and_lost_feedback_stops(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._pos_slider.setValue(200)
        self.panel._send_btn.click()
        self.panel.on_frames([feedback(1, 0)])
        self.panel._on_mit_tick()
        self.assert_positions(1.2)
        # Age feedback into stale zone (0.7s old): holds position and sends SYNC probe
        self.panel._last_rx[0] = time.time() - 0.7
        self.panel._last_probe_ts = 0.0
        before_count = len(self.ctx.frames)
        self.panel._on_mit_tick()
        self.assert_positions(1.2)
        self.assertTrue(any(f.can_id == P.SYNC_ID for f in self.ctx.frames[before_count:]))
        self.assertTrue(self.panel._mit_timer.isActive())
        # Age feedback into lost zone (2.0s old): stops control safely
        self.panel._last_rx[0] = time.time() - 2.0
        self.panel._on_mit_tick()
        self.assertFalse(self.panel._mit_timer.isActive())

    def test_wave_smoothly_approaches_and_returns_across_large_gap(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._wave_min_spin.setValue(-10.0)
        self.panel._wave_amp_spin.setValue(20.0)
        self.panel._wave_log_chk.setChecked(False)
        self.panel._start_wave(randomize=False)
        self.assertEqual(self.panel._wave_phase, "reading")
        # Motor currently at +30 deg, far from wave lower angle -10 deg
        self.panel.on_frames([feedback(1, round(30.0 * 32767 / 180.0))])
        self.assertEqual(self.panel._wave_phase, "approach")
        self.assert_positions(30.0)
        self.panel._on_wave_tick()
        # Approaches slowly by slew step instead of jumping to -10 deg
        last_raw = int.from_bytes(self.ctx.frames[-1].data[1:3], "big")
        last_deg = (last_raw / 65535.0 * 2.0 - 1.0) * 180.0
        self.assertGreater(last_deg, 25.0)
        # First stop transitions to smooth returning; second click stops immediately
        self.panel._stop_wave(return_to_lower=True)
        self.assertEqual(self.panel._wave_phase, "returning")
        self.assertTrue(self.panel._wave_timer.isActive())
        self.panel._stop_wave(return_to_lower=True)
        self.assertEqual(self.panel._wave_phase, "idle")
        self.assertFalse(self.panel._wave_timer.isActive())

    def test_clear_frame_prefers_live_feedback_else_neutral(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._mit_positions = (45.0,)  # stale cached command must NOT be used
        self.panel._send_clear_frame(clear_err=True)
        frame = self.ctx.frames[-1]
        # kp raw == 0 and kd raw == 0 -> neutral safe clear frame
        kp_raw = ((frame.data[4] & 0x0F) << 8) | frame.data[5]
        kd_raw = (frame.data[6] << 4) | (frame.data[7] >> 4)
        self.assertEqual((kp_raw, kd_raw), (0, 0))
        # With live feedback at 12 deg, clear frame holds 12 deg
        self.panel.on_frames([feedback(1, round(12.0 * 32767 / 180.0))])
        self.panel._send_clear_frame(clear_err=True)
        self.assert_positions(12.0)

    def test_single_control_csp_ramps_and_profile_guard_blocks_jump(self):
        self.panel._single_enable.setChecked(True)
        self.panel._single_brake.setChecked(True)
        # Mode 3 (CSP): reads fresh feedback and ramps from actual position
        csp_idx = self.panel._single_mode.findData(3)
        self.panel._single_mode.setCurrentIndex(csp_idx)
        self.panel._single_target.setValue(30.0)
        self.panel._single_send.click()
        self.assertEqual(self.ctx.frames[-1].can_id, P.SYNC_ID)
        self.panel.on_frames([feedback(1, 0)])
        self.assertEqual(self.ctx.frames[-1].can_id, P.SINGLE_CONTROL_BASE | 1)
        self.assertEqual(int.from_bytes(self.ctx.frames[-1].data[1:3], "big", signed=True), 0)
        self.panel._on_single_csp_tick()
        raw_after = int.from_bytes(self.ctx.frames[-1].data[1:3], "big", signed=True)
        self.assertGreater(raw_after, 0)
        self.assertLess(raw_after * 180.0 / 32768.0, 5.0)
        self.panel._stop_single_csp()

        # Mode 1 (Profile Position) with vel=0/accel=0 blocks large jump
        pp_idx = self.panel._single_mode.findData(1)
        self.panel._single_mode.setCurrentIndex(pp_idx)
        self.panel._single_accel.setValue(0)
        self.panel._single_velocity.setValue(0)
        self.panel._single_target.setValue(40.0)
        self.panel.on_frames([feedback(1, 0)])
        before = len(self.ctx.frames)
        self.panel._single_send.click()
        self.assertEqual(self.ctx.frames[before:][0].can_id, P.SYNC_ID)
        self.assertEqual(len(self.ctx.frames), before + 1)

    def test_sync_target_button_updates_slider_without_sending_mit(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._pos_slider.setValue(250)
        self.panel._sync_pos_btn.click()
        self.assertEqual([f.can_id for f in self.ctx.frames], [P.SYNC_ID])
        self.panel.on_frames([feedback(1, round(-12.5 * 32767 / 180.0))])
        self.assertAlmostEqual(self.panel._target_primary(), -12.5, delta=0.1)
        self.assertEqual([f.can_id for f in self.ctx.frames], [P.SYNC_ID])

    def test_cyclic_tx_coalesces_with_slot_key_and_cancels_on_stop(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._mit_cont_chk.setChecked(True)
        self.panel.on_frames([feedback(1, 0)])
        self.panel._pos_slider.setValue(50)
        self.panel._on_mit_tick()
        self.assertTrue(self.ctx.cyclic_calls)
        self.assertEqual(self.ctx.cyclic_calls[-1][3], ("juxie_mit", 1))
        self.ctx.cancelled_slots.clear()
        self.panel._mit_cont_chk.setChecked(False)
        self.assertIn(("juxie_mit", 1), self.ctx.cancelled_slots)

    def test_monotonic_feedback_age_ignores_ntp_wall_clock_jump(self):
        from unittest.mock import patch
        self.panel._mirror_chk.setChecked(False)
        now_wall = 1000.0
        now_mono = 500.0
        with patch("plugins.juxie_motor.widget.time.time", side_effect=lambda: now_wall), \
             patch("plugins.juxie_motor.widget.time.monotonic", side_effect=lambda: now_mono):
            self.panel.on_frames([feedback(1, 0, timestamp=now_wall)])
            # Simulate NTP stepping wall clock forward by +5 seconds while mono advances 0.05s
            now_wall += 5.0
            now_mono += 0.05
            self.assertAlmostEqual(self.panel._feedback_age(0), 0.05, delta=1e-6)
            self.assertEqual(self.panel._check_feedback_health(1), "ok")
            # Advance monotonic clock past offline threshold
            now_mono += 2.5
            self.panel._refresh_feedback_ages()
            from cangui.i18n import _
            self.assertEqual(self.panel._fb_update[0].text(), _("Juxie.Offline"))

    def test_overtemp_and_motor_fault_safety_stops(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._overtemp_spin.setValue(80.0)
        self.panel._mit_cont_chk.setChecked(True)
        self.panel.on_frames([feedback(1, 0, temperature_raw=300)])
        self.assertTrue(self.panel._mit_timer.isActive())

        # Coil hits 81.0 C >= 80.0 C -> immediate stop
        self.panel.on_frames([feedback(1, 0, temperature_raw=810)])
        self.assertFalse(self.panel._mit_timer.isActive())
        self.assertFalse(self.panel._mit_cont_chk.isChecked())

        # Fault with auto_clear OFF -> immediate stop
        self.panel._auto_clear_chk.setChecked(False)
        self.panel._mit_cont_chk.setChecked(True)
        self.panel.on_frames([feedback(1, 0, temperature_raw=300)])
        self.assertTrue(self.panel._mit_timer.isActive())
        self.panel.on_frames([feedback(1, 0, temperature_raw=300, error_code=0x0002, status=0xE0)])
        self.assertFalse(self.panel._mit_timer.isActive())

        # Fault with auto_clear ON -> tolerates brief fault, stops after FAULT_PERSIST_STOP_S
        from unittest.mock import patch
        from plugins.juxie_motor.widget import FAULT_PERSIST_STOP_S
        mono = 100.0
        with patch("plugins.juxie_motor.widget.time.monotonic", side_effect=lambda: mono):
            self.panel._auto_clear_chk.setChecked(True)
            self.panel._mit_cont_chk.setChecked(True)
            self.panel.on_frames([feedback(1, 0, temperature_raw=300)])
            self.assertTrue(self.panel._mit_timer.isActive())
            self.panel.on_frames([feedback(1, 0, error_code=0x0002, status=0xE0)])
            self.assertTrue(self.panel._mit_timer.isActive())
            mono += FAULT_PERSIST_STOP_S + 0.1
            self.panel.on_frames([feedback(1, 0, error_code=0x0002, status=0xE0)])
            self.assertFalse(self.panel._mit_timer.isActive())

    def test_wave_stale_recovery_reanchors_command_and_tracks_metrics(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._wave_min_spin.setValue(0.0)
        self.panel._wave_amp_spin.setValue(20.0)
        self.panel._wave_log_chk.setChecked(False)
        self.panel._start_wave(randomize=False)
        self.panel.on_frames([feedback(1, 0, temperature_raw=350)])
        self.panel._on_wave_tick()
        self.assertEqual(self.panel._wave_phase, "running")
        self.assertGreaterEqual(self.panel._run_peak_temp, 35.0)

        # Simulate stale feedback episode during running
        self.panel._last_rx[0] = time.time() - 0.7
        self.panel._last_rx_mono[0] = 0.0
        self.panel._on_wave_tick()
        self.assertEqual(self.panel._run_stale_events, 1)
        self.assertIsNotNone(self.panel._wave_stale_since)

        # Motor drifted to +15 deg during outage -> recovery re-anchors command to +15 deg
        self.panel.on_frames([feedback(1, round(15.0 * 32767 / 180.0), temperature_raw=425)])
        self.panel._on_wave_tick()
        self.assertIsNone(self.panel._wave_stale_since)
        self.assertAlmostEqual(self.panel._run_peak_temp, 42.5, delta=0.1)
        last_raw = int.from_bytes(self.ctx.frames[-1].data[1:3], "big")
        last_deg = (last_raw / 65535.0 * 2.0 - 1.0) * 180.0
        self.assertGreater(last_deg, 10.0)
        self.panel._finish_wave_stop()

    def test_wave_pauses_on_motor_disconnect_and_resumes_after_rereading_position(self):
        from cangui.i18n import _
        self.panel._mirror_chk.setChecked(False)
        self.panel._wave_min_spin.setValue(0.0)
        self.panel._wave_amp_spin.setValue(20.0)
        self.panel._wave_log_chk.setChecked(False)
        self.panel._start_wave(randomize=False)
        self.panel.on_frames([feedback(1, 0)])
        self.panel._on_wave_tick()
        self.assertEqual(self.panel._wave_phase, "running")
        self.panel._run_cycles = 3
        started_mono = self.panel._run_started_mono
        self.assertGreater(started_mono, 0.0)

        # Age feedback into lost zone (>1.5s) -> pauses instead of stopping
        self.panel._last_rx[0] = time.time() - 2.0
        self.panel._last_rx_mono[0] = 0.0
        before_pause = len(self.ctx.frames)
        self.panel._on_wave_tick()
        self.assertTrue(self.panel._wave_on)
        self.assertEqual(self.panel._wave_phase, "paused")
        self.assertEqual(self.panel._run_cycles_base, 3)
        self.assertFalse(self.panel._wave_timer.isActive())
        self.assertTrue(self.panel._resume_probe_timer.isActive())
        self.assertEqual(self.panel._wave_info.text(), _("Juxie.WavePaused"))
        self.assertTrue(any(f.can_id == P.SYNC_ID for f in self.ctx.frames[before_pause:]))

        # Reconnect at +25 deg -> re-reads +25 deg and resumes smoothly with 0 deg jump
        self.panel.on_frames([feedback(1, round(25.0 * 32767 / 180.0))])
        self.assertEqual(self.panel._wave_phase, "approach")
        self.assertTrue(self.panel._wave_timer.isActive())
        self.assertFalse(self.panel._resume_probe_timer.isActive())
        self.assertEqual(self.panel._run_started_mono, started_mono)
        self.assert_positions(25.0)
        # Clicking stop while paused finishes cleanly without hanging
        self.panel._last_rx[0] = time.time() - 2.0
        self.panel._last_rx_mono[0] = 0.0
        self.panel._on_wave_tick()
        self.assertEqual(self.panel._wave_phase, "paused")
        self.panel._stop_wave()
        self.assertEqual(self.panel._wave_phase, "idle")
        self.assertFalse(self.panel._wave_on)
        self.assertFalse(self.panel._resume_probe_timer.isActive())

    def test_wave_pauses_on_usb_disconnect_and_resumes_on_reconnect(self):
        from cangui.i18n import _
        self.panel._mirror_chk.setChecked(False)
        self.panel._wave_min_spin.setValue(0.0)
        self.panel._wave_amp_spin.setValue(20.0)
        self.panel._wave_log_chk.setChecked(False)
        self.panel._start_wave(randomize=False)
        self.panel.on_frames([feedback(1, 0)])
        self.panel._on_wave_tick()
        self.assertEqual(self.panel._wave_phase, "running")

        # USB disconnect pauses wave instead of closing it
        self.ctx.connected = False
        self.panel.on_disconnect()
        self.assertTrue(self.panel._wave_on)
        self.assertEqual(self.panel._wave_phase, "paused")
        self.assertFalse(self.panel._wave_timer.isActive())
        self.assertFalse(self.panel._resume_probe_timer.isActive())
        self.assertEqual(self.panel._wave_info.text(), _("Juxie.WavePausedUsb"))

        # USB reconnect probes SYNC_ID and resumes after reading live position
        self.ctx.connected = True
        before_reconnect = len(self.ctx.frames)
        self.panel.on_connect()
        self.assertEqual(self.panel._wave_phase, "paused")
        self.assertTrue(self.panel._resume_probe_timer.isActive())
        self.assertEqual(self.panel._wave_info.text(), _("Juxie.WavePaused"))
        self.assertTrue(any(f.can_id == P.SYNC_ID for f in self.ctx.frames[before_reconnect:]))
        self.panel.on_frames([feedback(1, round(12.0 * 32767 / 180.0))])
        self.assertEqual(self.panel._wave_phase, "approach")
        self.assertTrue(self.panel._wave_timer.isActive())
        self.assertFalse(self.panel._resume_probe_timer.isActive())
        self.assert_positions(12.0)
        self.panel._finish_wave_stop()

    def test_continuous_mit_pauses_on_motor_disconnect_and_resumes_synced(self):
        self.panel._mirror_chk.setChecked(False)
        self.panel._pos_slider.setValue(0)
        self.panel._mit_cont_chk.setChecked(True)
        self.panel.on_frames([feedback(1, 0)])
        self.assertTrue(self.panel._mit_timer.isActive())

        # Motor feedback lost -> continuous MIT pauses while keeping checkbox checked
        self.panel._last_rx[0] = time.time() - 2.0
        self.panel._last_rx_mono[0] = 0.0
        before_pause = len(self.ctx.frames)
        self.panel._on_mit_tick()
        self.assertTrue(self.panel._mit_cont_chk.isChecked())
        self.assertTrue(self.panel._mit_paused)
        self.assertFalse(self.panel._mit_timer.isActive())
        self.assertTrue(self.panel._resume_probe_timer.isActive())
        self.assertTrue(any(f.can_id == P.SYNC_ID for f in self.ctx.frames[before_pause:]))

        # Reconnect at +18 deg -> syncs slider to +18 deg and resumes smoothly
        fb18_raw = round(18.0 * 32767 / 180.0)
        self.panel.on_frames([feedback(1, fb18_raw)])
        self.assertFalse(self.panel._mit_paused)
        self.assertTrue(self.panel._mit_timer.isActive())
        self.assertFalse(self.panel._resume_probe_timer.isActive())
        self.assertAlmostEqual(self.panel._target_primary(), 18.0, delta=0.1)
        self.assert_positions(self.panel._fb[0].position)

        # Manual uncheck clears pause cleanly
        self.panel._last_rx[0] = time.time() - 2.0
        self.panel._last_rx_mono[0] = 0.0
        self.panel._on_mit_tick()
        self.assertTrue(self.panel._mit_paused)
        self.panel._mit_cont_chk.setChecked(False)
        self.assertFalse(self.panel._mit_paused)
        self.assertFalse(self.panel._resume_probe_timer.isActive())

        # Reconnect with overtemp while paused triggers hard safety stop
        self.panel._overtemp_spin.setValue(80.0)
        self.panel._mit_cont_chk.setChecked(True)
        self.panel.on_frames([feedback(1, 0, temperature_raw=300)])
        self.panel._last_rx[0] = time.time() - 2.0
        self.panel._last_rx_mono[0] = 0.0
        self.panel._on_mit_tick()
        self.assertTrue(self.panel._mit_paused)
        self.panel.on_frames([feedback(1, 0, temperature_raw=850)])
        self.assertFalse(self.panel._mit_paused)
        self.assertFalse(self.panel._mit_timer.isActive())
        self.assertFalse(self.panel._mit_cont_chk.isChecked())
