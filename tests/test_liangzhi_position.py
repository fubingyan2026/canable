"""Offline checks for per-axis motion commands and slider cancellation."""
import csv
from datetime import datetime
import math
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton

from canable_sdk import CANFrame
from cangui.plugin_host import PluginContext
from plugins.liangzhi_position.plugin import create_plugin
from plugins.liangzhi_position.widget import tr


class PositionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.ctx = PluginContext(None)
        self.plugin = create_plugin()
        self.plugin.init(self.ctx)
        self.send = self.enterContext(patch.object(self.ctx, "send_frame"))
        self.connected = self.enterContext(patch.object(self.ctx, "is_connected", return_value=True))
        self.fd_mode = self.enterContext(patch.object(self.ctx, "is_fd_mode", return_value=True))
        self.settings = {}
        self.enterContext(patch.object(self.ctx, "get_setting", side_effect=self.settings.get))
        self.enterContext(patch.object(self.ctx, "set_setting", side_effect=self.settings.__setitem__))
        self.panel = self.plugin.build_widget(self.ctx)
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.reset_feedback)

    @staticmethod
    def click(axis, key):
        next(button for button in axis.findChildren(QPushButton) if button.text() == tr(key)).click()

    def sent(self):
        return [call.args[0] for call in self.send.call_args_list]

    def test_position_mode_axis_states_and_feedforward_use_each_node(self):
        first, second = self.panel.axes.values()
        self.send.assert_not_called()
        self.click(first, "SetMode")
        self.click(second, "ClosedLoop")
        self.click(first, "Idle")
        self.click(second, "Clear")
        second.trajectory_speed.setValue(3.5)
        self.click(second, "SetSpeed")
        self.panel.transport.setCurrentIndex(2)
        second.target.setValue(1.25)
        second.velocity.setValue(-0.5)
        second.torque.setValue(0.125)
        self.click(second, "SendTarget")
        frames = self.sent()
        self.assertEqual([f.can_id for f in frames], [0x02B, 0x047, 0x027, 0x058, 0x049, 0x051, 0x04C])
        self.assertEqual(frames[0].data, struct.pack("<II", 3, 3))
        self.assertEqual(frames[1].data, struct.pack("<II", 8, 0))
        self.assertEqual(frames[2].data, struct.pack("<II", 1, 0))
        self.assertEqual(frames[3].data, bytes(8))
        factor = 35 / 360.0
        self.assertTrue(frames[4].rtr)
        self.assertEqual(frames[5].data, struct.pack("<fI", 3.5 * 35 / 60, 0))
        self.assertEqual(frames[6].data, struct.pack("<fhh", 1.25 * factor, round(-500 * 35 / 60), 125))
        self.assertTrue(frames[6].fd and frames[6].brs)

    def test_clear_faults_synchronizes_fresh_actual_position_before_closed_loop(self):
        axis = self.panel.axes[1]
        axis.target.setValue(10)
        axis.velocity.setValue(0.5)
        axis.torque.setValue(1)
        self.panel.on_frames([CANFrame(0x029, struct.pack("<ff", 100, 0), timestamp=90)])
        axis.slider.setSliderDown(True)
        axis.slider.setValue(800)
        with patch("plugins.liangzhi_position.widget.time.time", return_value=100):
            self.click(axis, "Clear")
        axis.slider.setSliderDown(False)
        self.assertEqual([frame.can_id for frame in self.sent()], [0x038, 0x029])
        self.assertTrue(self.sent()[-1].rtr)
        self.assertIsNone(axis._last_target)
        self.click(axis, "ClosedLoop")
        self.click(axis, "SendTarget")
        self.click(axis, "JogPlus")
        self.panel.on_frames([
            CANFrame(0x029, struct.pack("<ff", 100, 0), timestamp=99),
            CANFrame(0x029, struct.pack("<ff", float("nan"), 0), timestamp=101),
            CANFrame(0x049, struct.pack("<ff", 200, 0), timestamp=101),
        ])
        self.assertEqual(self.send.call_count, 2)
        self.panel.on_frames([CANFrame(0x029, struct.pack("<ff", 0.1234567, 0), timestamp=101)])
        target = self.sent()[-1]
        self.assertEqual(target.can_id, 0x02C)
        self.assertEqual(target.data, struct.pack("<fhh", 0.1234567, 0, 0))
        actual = struct.unpack("<f", struct.pack("<f", 0.1234567))[0] * 360.0 / 35
        self.assertAlmostEqual(axis._last_target, actual)
        self.assertAlmostEqual(axis.target.value(), actual, places=3)
        self.assertEqual(axis.velocity.value(), 0)
        self.assertEqual(axis.torque.value(), 0)
        self.assertEqual(self.settings["liangzhi_position.axis_1"]["target_deg"], axis.target.value())
        self.assertIsNone(axis._clear_position_since)
        self.assertFalse(axis._clear_position_timer.isActive())
        self.click(axis, "ClosedLoop")
        self.assertEqual(self.sent()[-1].can_id, 0x027)

    def test_clear_faults_in_fd_waits_for_position_and_disconnect_cancels_sync(self):
        self.panel.transport.setCurrentIndex(2)
        axis = self.panel.axes[2]
        with patch("plugins.liangzhi_position.widget.time.time", return_value=100):
            self.click(axis, "Clear")
        self.assertEqual([frame.can_id for frame in self.sent()], [0x058])
        axis._clear_position_timeout()
        self.assertEqual(axis._status[0], "ClearPositionTimeout")
        self.click(axis, "ClosedLoop")
        self.assertEqual(self.send.call_count, 1)
        self.panel.on_frames([CANFrame(0x049, struct.pack("<ff", -0.75, 0), fd=True, timestamp=101)])
        self.assertEqual(self.sent()[-1].can_id, 0x04C)
        self.assertTrue(self.sent()[-1].fd and self.sent()[-1].brs)
        self.assertEqual(self.sent()[-1].data, struct.pack("<fhh", -0.75, 0, 0))
        self.click(axis, "Clear")
        self.panel.reset_feedback()
        count = self.send.call_count
        self.panel.on_frames([CANFrame(0x049, struct.pack("<ff", 1, 0), fd=True)])
        self.assertEqual(self.send.call_count, count)
        self.assertFalse(axis._clear_position_timer.isActive())

    def test_jog_uses_its_own_feedback_and_slider_flushes_latest_target(self):
        first, second = self.panel.axes.values()
        self.click(first, "JogPlus")
        self.send.assert_not_called()
        self.panel.on_frames([CANFrame(0x029, struct.pack("<ff", 0.25, 0)),
                              CANFrame(0x049, struct.pack("<ff", 0.75, 0)),
                              CANFrame(0x029, struct.pack("<ff", 100, 0), is_tx=True)])
        first.jog_step.setValue(0.125)
        self.click(first, "JogPlus")
        factor = 35 / 360.0
        target = round(0.25 / factor + 0.125, 3)
        self.assertEqual(self.sent()[-1].data, struct.pack("<fhh", target * factor, 0, 0))
        self.assertIn(f"{0.25 / factor:.4f} °", first.feedback.text())
        second.slider_min.setValue(-1)
        second.slider_max.setValue(1)
        second.slider.setSliderDown(True)
        second.slider.setValue(600)
        second.slider.setValue(750)
        self.assertEqual(self.send.call_count, 1)
        second.slider.setSliderDown(False)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.sent()[-1].can_id, 0x04C)
        self.assertEqual(self.sent()[-1].data, struct.pack("<fhh", 0.5 * factor, 0, 0))

        second.slider.setSliderDown(True)
        second.slider.setValue(800)
        self.click(second, "Idle")
        second.slider.setSliderDown(False)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.sent()[-1].can_id, 0x047)

    def test_disconnect_and_fd_configuration_prevent_motion(self):
        axis = self.panel.axes[1]
        axis.slider.setSliderDown(True)
        axis.slider.setValue(650)
        self.connected.return_value = False
        self.panel.reset_feedback()
        axis.slider.setSliderDown(False)
        self.click(axis, "SendTarget")
        self.connected.return_value = True
        self.panel.transport.setCurrentIndex(2)
        self.fd_mode.return_value = False
        self.click(axis, "SendTarget")
        self.send.assert_not_called()

    def test_settings_reload_independent_axes_without_sending(self):
        first, second = self.panel.axes.values()
        self.assertEqual([axis.gear_ratio.value() for axis in (first, second)], [35, 35])
        first.gear_ratio.setValue(40)
        first.target.setValue(0.125)
        first.velocity.setValue(0.2)
        first.torque.setValue(0.3)
        first.trajectory_speed.setValue(0.4)
        first.jog_step.setValue(0.015)
        second.target.setValue(-0.5)
        second.mode.setCurrentIndex(second.mode.findData(5))
        second.slider_min.setValue(-2)
        second.slider_max.setValue(3)
        self.panel.transport.setCurrentIndex(2)
        self.panel.frequency.setValue(50)
        self.settings["liangzhi_position.axis_2"]["firmware"] = "legacy.json"
        saved_settings = dict(self.settings)
        restored = self.plugin.build_widget(self.ctx)
        self.addCleanup(restored.deleteLater)
        self.assertEqual(restored.transport.currentData(), 2)
        self.assertEqual(restored.axes[1].gear_ratio.value(), 40)
        self.assertEqual(restored.axes[2].gear_ratio.value(), 35)
        self.assertEqual(restored.axes[1].target.value(), 0.125)
        self.assertEqual(restored.axes[1].velocity.value(), 0.2)
        self.assertEqual(restored.axes[1].torque.value(), 0.3)
        self.assertEqual(restored.axes[1].trajectory_speed.value(), 0.4)
        self.assertEqual(restored.axes[1].jog_step.value(), 0.015)
        self.assertEqual(restored.axes[2].target.value(), -0.5)
        self.assertEqual(restored.axes[2].mode.currentData(), 5)
        self.assertEqual(restored.axes[2].slider_min.value(), -2)
        self.assertEqual(restored.axes[2].slider_max.value(), 3)
        self.assertEqual(restored.frequency.value(), 50)
        self.assertEqual(self.settings, saved_settings)
        restored.axes[2].target.setValue(-0.25)
        self.assertNotIn("firmware", self.settings["liangzhi_position.axis_2"])
        self.send.assert_not_called()

    def test_slider_target_is_remembered_after_signal_blocked_update(self):
        axis = self.panel.axes[1]
        axis.slider_min.setValue(-1)
        axis.slider_max.setValue(1)
        axis.slider.setValue(750)
        self.assertEqual(self.settings["liangzhi_position.axis_1"]["target_deg"], 0.5)
        self.assertEqual(self.settings["liangzhi_position.axis_1"]["slider_min_deg"], -1)

    def test_legacy_radian_settings_migrate_to_degrees_once(self):
        self.settings["liangzhi_position.axis_1"] = {
            "gear_ratio": 35, "target_rad": math.pi / 2, "velocity_rad_s": math.pi,
            "torque_nm": 1.25, "trajectory_rad_s": math.pi / 4, "jog_rad": math.pi / 180,
            "slider_min_rad": -math.pi, "slider_max_rad": math.pi,
            "reciprocal_rad_s": 0.1, "mode": 5,
        }
        restored = self.plugin.build_widget(self.ctx)
        self.addCleanup(restored.deleteLater)
        self.addCleanup(restored.reset_feedback)
        axis = restored.axes[1]
        self.assertEqual(axis.target.value(), 90)
        self.assertEqual(axis.velocity.value(), 30)
        self.assertEqual(axis.trajectory_speed.value(), 7.5)
        self.assertEqual(axis.jog_step.value(), 1)
        self.assertEqual(axis.slider_min.value(), -180)
        self.assertEqual(axis.slider_max.value(), 180)
        self.assertEqual(axis.reciprocal_speed.value(), round(0.1 * 60 / math.tau, 3))
        self.assertEqual(axis.torque.value(), 1.25)
        saved = dict(self.settings["liangzhi_position.axis_1"])
        self.assertEqual(saved["target_deg"], 90)
        self.assertEqual(saved["velocity_rpm"], 30)
        self.assertEqual(saved["trajectory_rpm"], 7.5)
        self.assertFalse(any("_rad" in key for key in saved))
        again = self.plugin.build_widget(self.ctx)
        self.addCleanup(again.deleteLater)
        self.addCleanup(again.reset_feedback)
        self.assertEqual(again.axes[1].target.value(), 90)
        self.assertEqual(self.settings["liangzhi_position.axis_1"], saved)
        self.send.assert_not_called()

    def test_degree_settings_override_legacy_values_and_preserve_large_ranges(self):
        self.settings["liangzhi_position.axis_2"] = {
            "target_deg": 45, "target_rad": math.pi,
            "slider_min_rad": -1e6, "slider_max_rad": 1e6,
            "velocity_rpm": 4, "velocity_deg_s": 180, "velocity_rad_s": math.pi,
            "trajectory_deg_s": 45, "reciprocal_deg_s": 6,
        }
        restored = self.plugin.build_widget(self.ctx)
        self.addCleanup(restored.deleteLater)
        self.addCleanup(restored.reset_feedback)
        axis = restored.axes[2]
        self.assertEqual(axis.target.value(), 45)
        self.assertEqual(axis.slider_min.value(), round(math.degrees(-1e6), 3))
        self.assertEqual(axis.slider_max.value(), round(math.degrees(1e6), 3))
        self.assertEqual(axis.velocity.value(), 4)
        self.assertEqual(axis.trajectory_speed.value(), 7.5)
        self.assertEqual(axis.reciprocal_speed.value(), 1)
        saved = self.settings["liangzhi_position.axis_2"]
        self.assertFalse(any(key.endswith(("_deg_s", "_rad_s")) for key in saved))
        self.send.assert_not_called()

    def test_degree_inputs_and_feedback_use_rotor_turns_on_wire(self):
        axis = self.panel.axes[1]
        axis.target.setValue(90)
        axis.velocity.setValue(30)
        axis.torque.setValue(0.125)
        self.click(axis, "SendTarget")
        self.assertEqual(self.sent()[-1].data, struct.pack("<fhh", 8.75, 17500, 125))
        self.panel.on_frames([CANFrame(0x029, struct.pack("<ff", 8.75, 17.5))])
        self.assertIn("90.0000 °", axis.feedback.text())
        self.assertIn("30.0000 RPM", axis.feedback.text())

    def _start_reciprocal(self, node=1):
        axis = self.panel.axes[node]
        axis.slider_min.setValue(-0.1)
        axis.slider_max.setValue(0.2)
        axis.reciprocal_speed.setValue(0.15)
        with patch("plugins.liangzhi_position.widget.time.time", return_value=100):
            self.panel.on_frames([
                CANFrame((node << 5) | 1, struct.pack("<IBBBB", 0, 8, 0, 0, 0), timestamp=100),
                CANFrame((node << 5) | 9, struct.pack("<ff", 0, 0), timestamp=100),
            ])
            axis.reciprocal_enabled.setChecked(True)
        return axis

    def test_reciprocal_motion_sets_speed_and_reverses_at_settled_endpoints(self):
        axis = self._start_reciprocal(2)
        factor = 35 / 360.0
        self.assertTrue(axis.reciprocal_enabled.isChecked())
        self.assertTrue(axis._reciprocal_timer.isActive())
        self.assertEqual([frame.can_id for frame in self.sent()], [0x04B, 0x051, 0x04C])
        self.assertEqual(self.sent()[0].data, struct.pack("<II", 3, 5))
        self.assertEqual(self.sent()[1].data, struct.pack("<fI", 0.15 * 35 / 60, 0))
        self.assertEqual(self.sent()[2].data, struct.pack("<fhh", 0.2 * factor, 0, 0))
        self.assertIsNone(self.panel.axes[1]._reciprocal_target)
        for timestamp, position, velocity, expected in (
                (100.1, 0.2, 0.1, 0.2), (100.2, 0.2, 0, -0.1), (100.3, -0.1, 0, 0.2)):
            with patch("plugins.liangzhi_position.widget.time.time", return_value=timestamp):
                self.panel.on_frames([CANFrame(0x049, struct.pack("<ff", position * factor,
                                                                velocity * 35 / 60), timestamp=timestamp)])
                axis._reciprocal_tick()
            self.assertEqual(axis._reciprocal_target, expected)
        self.assertEqual(self.sent()[-1].data, struct.pack("<fhh", 0.2 * factor, 0, 0))
        with patch("plugins.liangzhi_position.widget.time.time", return_value=100.4):
            axis.reciprocal_enabled.setChecked(False)
        self.assertIsNone(axis._reciprocal_target)
        self.assertFalse(axis._reciprocal_timer.isActive())
        self.assertEqual(self.sent()[-1].data, struct.pack("<fhh", -0.1 * factor, 0, 0))

    def test_reciprocal_speed_updates_and_is_restored_without_motion(self):
        axis = self._start_reciprocal()
        axis.reciprocal_speed.setValue(0.3)
        self.assertEqual(self.sent()[-1].can_id, 0x031)
        self.assertEqual(self.sent()[-1].data, struct.pack("<fI", 0.3 * 35 / 60, 0))
        self.assertEqual(axis.trajectory_speed.value(), 0.3)
        count = self.send.call_count
        restored = self.plugin.build_widget(self.ctx)
        self.addCleanup(restored.deleteLater)
        self.addCleanup(restored.reset_feedback)
        self.assertEqual(restored.axes[1].reciprocal_speed.value(), 0.3)
        self.assertFalse(restored.axes[1].reciprocal_enabled.isChecked())
        self.assertEqual(self.send.call_count, count)

    def test_reciprocal_motion_requires_feedback_and_position_within_range(self):
        axis = self.panel.axes[1]
        axis.reciprocal_enabled.setChecked(True)
        self.assertFalse(axis.reciprocal_enabled.isChecked())
        self.send.assert_not_called()
        axis = self._start_reciprocal()
        self.click(axis, "Idle")
        self.assertFalse(axis._reciprocal_timer.isActive())
        self.assertFalse(axis.reciprocal_enabled.isChecked())
        self.send.reset_mock()
        axis.slider_min.setValue(0.1)
        axis.slider_max.setValue(0.2)
        with patch("plugins.liangzhi_position.widget.time.time", return_value=100.1):
            axis.reciprocal_enabled.setChecked(True)
        self.assertEqual(axis._status[0], "ReciprocalOutsideRange")
        self.send.assert_not_called()

    def test_reciprocal_motion_stops_on_fault_feedback_timeout_and_disconnect(self):
        axis = self._start_reciprocal()
        self.panel.on_frames([CANFrame(0x021, struct.pack("<IBBBB", 0x40, 8, 0, 0, 0), timestamp=100.1)])
        self.assertFalse(axis._reciprocal_timer.isActive())
        self.assertEqual(self.sent()[-1].can_id, 0x027)
        self.assertEqual(self.sent()[-1].data, struct.pack("<II", 1, 0))
        axis = self._start_reciprocal()
        with patch("plugins.liangzhi_position.widget.time.time", return_value=102):
            axis._reciprocal_tick()
        self.assertFalse(axis.reciprocal_enabled.isChecked())
        self.assertEqual(axis._status[0], "ReciprocalFeedbackLost")
        axis = self._start_reciprocal()
        count = self.send.call_count
        self.connected.return_value = False
        axis._reciprocal_tick()
        self.assertFalse(axis._reciprocal_timer.isActive())
        self.assertEqual(count, self.send.call_count)

    def test_reciprocal_motion_stops_when_slider_range_changes(self):
        axis = self._start_reciprocal()
        with patch("plugins.liangzhi_position.widget.time.time", return_value=100.1):
            axis.slider_max.setValue(0.3)
        self.assertFalse(axis.reciprocal_enabled.isChecked())
        self.assertFalse(axis._reciprocal_timer.isActive())
        self.assertEqual(self.sent()[-1].data, struct.pack("<fhh", 0, 0, 0))

    def test_zero_addresses_each_axis_with_fixed_classic_frame(self):
        first, second = self.panel.axes.values()
        self.panel.transport.setCurrentIndex(2)
        self.fd_mode.return_value = False
        self.click(first, "Zero")
        self.click(second, "Zero")
        self.assertEqual([f.can_id for f in self.sent()], [0x024, 0x044])
        for frame in self.sent():
            self.assertEqual(frame.data, bytes.fromhex("00 96 01 00 00 00 00 00"))
            self.assertEqual(frame.dlc, 8)
            self.assertFalse(frame.extended or frame.rtr or frame.fd or frame.brs or frame.esi)
        self.connected.return_value = False
        self.click(first, "Zero")
        self.assertEqual(self.send.call_count, 2)

    def test_out_of_range_angular_feedforward_does_not_send(self):
        axis = self.panel.axes[1]
        axis.velocity.setValue(400)
        self.click(axis, "SendTarget")
        self.send.assert_not_called()
        self.assertEqual(axis._status[0], "InvalidVelocity")

    def test_current_and_torque_feedback_stay_with_each_axis_and_reset(self):
        first, second = self.panel.axes.values()
        self.assertIn("—", first.current_feedback.text())
        self.panel.on_frames([
            CANFrame(0x034, struct.pack("<ff", 1.5, -1.25)),
            CANFrame(0x03C, struct.pack("<ff", 0.5, -0.25)),
            CANFrame(0x054, struct.pack("<ff", 2.5, 2.25), fd=True, brs=True),
            CANFrame(0x05C, struct.pack("<ff", 0.75, 0.625), fd=True),
        ])
        self.assertIn("-1.250 A", first.current_feedback.text())
        self.assertIn("-0.250 N·m", first.torque_feedback.text())
        self.assertIn("2.250 A", second.current_feedback.text())
        self.assertIn("0.625 N·m", second.torque_feedback.text())
        original = first.current_feedback.text(), first.torque_feedback.text()
        self.panel.on_frames([
            CANFrame(0x034, struct.pack("<ff", 100, 100), is_tx=True),
            CANFrame(0x03C, struct.pack("<ff", 100, 100), rtr=True),
            CANFrame(0x034, struct.pack("<ff", 100, 100), extended=True),
            CANFrame(0x03C, struct.pack("<ff", 100, 100), _error_info="bus error"),
            CANFrame(0x034, struct.pack("<f", 100)),
            CANFrame(0x03C, struct.pack("<ff", float("nan"), 100)),
            CANFrame(0x034, struct.pack("<ff", 100, float("inf"))),
            CANFrame(0x074, struct.pack("<ff", 100, 100)),
        ])
        first.gear_ratio.setValue(70)
        self.panel.refresh_language()
        self.assertEqual(original, (first.current_feedback.text(), first.torque_feedback.text()))
        self.send.assert_not_called()
        self.panel.reset_feedback()
        for axis in (first, second):
            self.assertIn("—", axis.current_feedback.text())
            self.assertIn("—", axis.torque_feedback.text())

    def test_feedback_queries_use_classic_remote_frames_and_correct_node(self):
        for axis in self.panel.axes.values():
            self.click(axis, "ReadFeedback")
        frames = self.sent()
        self.assertEqual([frame.can_id for frame in frames], [0x034, 0x03C, 0x054, 0x05C])
        self.assertTrue(all(frame.rtr and not frame.fd and not frame.brs and frame.dlc == 8
                            for frame in frames))
        self.send.reset_mock()
        for transport in (1, 2):
            self.panel.transport.setCurrentIndex(transport)
            self.click(self.panel.axes[1], "ReadFeedback")
            self.assertEqual(self.panel.axes[1]._status[0], "FeedbackNeedsClassic")
        self.panel.transport.setCurrentIndex(0)
        self.connected.return_value = False
        self.click(self.panel.axes[2], "ReadFeedback")
        self.assertEqual(self.panel.axes[2]._status[0], "Disconnected")
        self.send.assert_not_called()

    def test_periodic_reads_follow_frequency_and_stop_on_disconnect(self):
        self.panel.frequency.setValue(20)
        self.panel.poll_enabled.setChecked(True)
        with patch("plugins.liangzhi_position.widget.time.monotonic", return_value=100):
            self.panel._sample_tick()
        self.assertEqual([frame.can_id for frame in self.sent()],
                         [0x029, 0x034, 0x03C, 0x049, 0x054, 0x05C])
        with patch("plugins.liangzhi_position.widget.time.monotonic", return_value=100.025):
            self.panel._sample_tick()
        self.assertEqual(self.send.call_count, 6)
        with patch("plugins.liangzhi_position.widget.time.monotonic", return_value=101):
            self.panel._sample_tick()
        self.assertEqual(self.send.call_count, 12)
        self.assertAlmostEqual(self.panel._next_poll, 101.05)
        self.assertEqual(self.settings["liangzhi_position.sample_hz"], 20)
        self.connected.return_value = False
        self.panel._sample_tick()
        self.assertFalse(self.panel._sample_timer.isActive())
        self.assertFalse(self.panel._polling)

    def test_csv_uses_receive_windows_and_leaves_missing_samples_blank(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = str(Path(directory) / "feedback.csv")
            with patch("plugins.liangzhi_position.widget.QFileDialog.getSaveFileName",
                       return_value=(filename, "CSV (*.csv)")):
                self.panel.record_button.click()
            recorder = self.panel._recorder
            self.assertEqual(self.settings["liangzhi_position.csv_directory"], directory)
            self.assertFalse(self.panel._polling)
            self.assertFalse(self.panel.frequency.isEnabled())
            self.assertFalse(self.panel.axes[1].gear_ratio.isEnabled())
            start = recorder.started_at
            self.panel.on_frames([
                CANFrame(0x029, struct.pack("<ff", 35, -17.5), timestamp=start + 0.01),
                CANFrame(0x034, struct.pack("<ff", 4, -2), timestamp=start + 0.02),
                CANFrame(0x03C, struct.pack("<ff", 1, -0.5), timestamp=start + 0.03),
                CANFrame(0x049, struct.pack("<ff", -35, 7), timestamp=start + 0.04),
                CANFrame(0x054, struct.pack("<ff", 5, 2), timestamp=start + 0.07),
                CANFrame(0x054, struct.pack("<ff", 5, 1), timestamp=start + 0.05),
                CANFrame(0x05C, struct.pack("<ff", 3, 2.5), timestamp=start + 0.08),
                CANFrame(0x029, struct.pack("<ff", 100, 100), timestamp=start - 1),
                CANFrame(0x034, struct.pack("<ff", float("nan"), 100), timestamp=start + 0.2),
                CANFrame(0x03C, struct.pack("<ff", 9, 9), is_tx=True, timestamp=start + 0.2),
            ])
            with patch("plugins.liangzhi_position.recorder.time.monotonic",
                       return_value=recorder._started_monotonic + 0.35):
                self.panel.record_button.click()
            self.assertTrue(recorder._file.closed)
            self.assertTrue(self.panel.frequency.isEnabled())
            with open(filename, encoding="utf-8-sig", newline="") as source:
                rows = list(csv.DictReader(source))
            self.assertEqual(len(rows), 3)
            first = rows[0]
            self.assertAlmostEqual(float(first["电机1位置（°）"]), 360.0)
            self.assertAlmostEqual(float(first["电机1速度（RPM）"]), -30.0)
            self.assertEqual(float(first["电机1实测电流（A）"]), -2)
            self.assertEqual(float(first["电机1实际扭矩（N·m）"]), -0.5)
            self.assertAlmostEqual(float(first["电机2位置（°）"]), -360.0)
            self.assertEqual(float(first["电机2实测电流（A）"]), 2)
            self.assertEqual(float(first["电机2实际扭矩（N·m）"]), 2.5)
            self.assertAlmostEqual(datetime.fromisoformat(first["电机2电流接收时间"]).timestamp(),
                                   start + 0.07, places=5)
            for index, row in enumerate(rows):
                self.assertAlmostEqual(datetime.fromisoformat(row["采样绝对时间"]).timestamp(),
                                       start + index * 0.1, places=5)
                self.assertNotIn("time_s", row)
                self.assertFalse(any(name.endswith("_rx_s") for name in row))
            self.assertEqual(rows[1]["电机1位置接收时间"], "")
            self.assertEqual(rows[1]["电机1位置（°）"], "")
            self.assertEqual(rows[2]["电机1实测电流（A）"], "")

    def test_fd_records_cyclic_feedback_and_transport_change_closes_file(self):
        self.panel.transport.setCurrentIndex(2)
        self.panel.poll_enabled.setChecked(True)
        self.assertFalse(self.panel._polling)
        self.assertTrue(self.panel.poll_enabled.isChecked())
        self.panel.poll_enabled.setChecked(False)
        with tempfile.TemporaryDirectory() as directory:
            filename = str(Path(directory) / "fd.csv")
            with patch("plugins.liangzhi_position.widget.QFileDialog.getSaveFileName",
                       return_value=(filename, "CSV (*.csv)")):
                self.panel.record_button.click()
            recorder = self.panel._recorder
            self.panel.on_frames([CANFrame(0x034, struct.pack("<ff", 1, 2), fd=True,
                                          timestamp=recorder.started_at + 0.01)])
            self.panel._sample_tick()
            self.send.assert_not_called()
            self.panel.transport.setCurrentIndex(0)
            self.assertTrue(recorder._file.closed)
            self.assertIsNone(self.panel._recorder)
            self.assertFalse(self.panel._sample_timer.isActive())
            with open(filename, encoding="utf-8-sig", newline="") as source:
                rows = list(csv.DictReader(source))
            self.assertEqual(float(rows[0]["电机1实测电流（A）"]), 2)

    def test_polling_option_is_remembered_and_resumes_after_reconnect(self):
        self.panel.frequency.setValue(25)
        self.panel.poll_enabled.setChecked(True)
        self.assertTrue(self.settings["liangzhi_position.polling_enabled"])
        restored = self.plugin.build_widget(self.ctx)
        self.addCleanup(restored.deleteLater)
        self.addCleanup(restored.reset_feedback)
        self.assertTrue(restored.poll_enabled.isChecked())
        self.assertTrue(restored._polling)
        self.assertTrue(restored._sample_timer.isActive())
        self.assertEqual(restored.frequency.value(), 25)
        self.send.assert_not_called()

        self.plugin._widget = restored
        self.addCleanup(setattr, self.plugin, "_widget", None)
        self.connected.return_value = False
        self.plugin.on_disconnect()
        self.assertTrue(restored.poll_enabled.isChecked())
        self.assertTrue(self.settings["liangzhi_position.polling_enabled"])
        self.assertFalse(restored._sample_timer.isActive())
        self.connected.return_value = True
        self.plugin.on_connect()
        self.assertTrue(restored._polling)
        restored.transport.setCurrentIndex(2)
        self.assertTrue(restored.poll_enabled.isChecked())
        self.assertFalse(restored._polling)
        restored.transport.setCurrentIndex(0)
        self.assertTrue(restored._polling)
        restored.poll_enabled.setChecked(False)
        self.assertFalse(restored._sample_timer.isActive())
        self.assertFalse(self.settings["liangzhi_position.polling_enabled"])

    def test_recording_respects_polling_option_without_overwriting_it(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = str(Path(directory) / "option.csv")
            with patch("plugins.liangzhi_position.widget.QFileDialog.getSaveFileName",
                       return_value=(filename, "CSV (*.csv)")):
                self.panel.record_button.click()
            self.panel._sample_tick()
            self.assertFalse(self.panel.poll_enabled.isChecked())
            self.send.assert_not_called()
            self.panel.poll_enabled.setChecked(True)
            self.panel._sample_tick()
            self.assertEqual(self.send.call_count, 6)
            self.panel.poll_enabled.setChecked(False)
            self.panel._sample_tick()
            self.assertEqual(self.send.call_count, 6)
            self.assertIsNotNone(self.panel._recorder)
            self.panel.record_button.click()
            self.assertFalse(self.panel.poll_enabled.isChecked())
            self.assertFalse(self.panel._sample_timer.isActive())

    def test_recording_cancel_open_and_write_failures_leave_resources_closed(self):
        with patch("plugins.liangzhi_position.widget.QFileDialog.getSaveFileName",
                   return_value=("", "")):
            self.panel.record_button.click()
        self.assertFalse(self.panel._sample_timer.isActive())
        with tempfile.TemporaryDirectory() as directory:
            filename = str(Path(directory) / "test.csv")
            with patch("plugins.liangzhi_position.widget.QFileDialog.getSaveFileName",
                       return_value=(filename, "CSV (*.csv)")):
                with patch("plugins.liangzhi_position.widget.CsvRecorder", side_effect=OSError("denied")):
                    self.panel.record_button.click()
                self.assertIsNone(self.panel._recorder)
                self.assertEqual(self.panel._acquisition_status[0], "RecordingError")
                self.panel.record_button.click()
            recorder = self.panel._recorder
            with patch.object(recorder, "_writer") as writer:
                writer.writerow.side_effect = OSError("disk full")
                with patch("plugins.liangzhi_position.recorder.time.monotonic",
                           return_value=recorder._started_monotonic + 1):
                    self.panel._flush_recording()
            self.assertIsNone(self.panel._recorder)
            self.assertTrue(recorder._file.closed)
            self.assertEqual(self.panel._acquisition_status[0], "RecordingError")
