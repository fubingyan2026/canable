"""Protocol 3 wire vectors and motion state transitions without a connected drive."""

from dataclasses import replace
import json
import os
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from canable_sdk import CANFrame
from cangui.i18n import _TR
from cangui.worker import CANWorker
from plugins.custom_motor import protocol as P
from plugins.custom_motor.plugin import create_plugin
from plugins.custom_motor.widget import SETTINGS_KEY


class ProtocolTests(unittest.TestCase):
    def test_motion_vectors(self):
        ranges = dict(zip(P.RANGE_NAMES, ((0, 500), (0, 50), (-12.5, 12.5),
                                         (-45, 45), (-90, 90), (-90, 90))))
        vectors = (
            ('mit', (15, 0, 1, 45, -90), 1, '00 F6 00 8A 3D FF F0 00'),
            ('position', (-2.5, 10, 2), 2, '38 04 00 00 00 19 00 52'),
            ('speed', (-12.5, 12.3), 3, '43 C1 48 00 00 00 7B'),
            ('current', (1.23,), 1, '61 00 7B'),
            ('torque', (-1.25,), 2, '66 FF 83'),
        )
        for mode, values, ack, data in vectors:
            with self.subTest(mode=mode):
                self.assertEqual(P.motion_payload(mode, values, ack, ranges), bytes.fromhex(data))
        with self.assertRaises(ValueError):
            P.motion_payload('mit', (15, 0, 1, 45, -90))
        with self.assertRaises(ValueError):
            P.motion_payload('position', (0, 0, 0), 3)
        with self.assertRaises(ValueError):
            P.motion_payload('speed', (0, 6553.6))

    def test_management_reply_address_and_length(self):
        expected = P.management(0x123, 4, False, 0x456)
        self.assertEqual((expected.can_id, expected.data), (0x7FF, bytes.fromhex('01 23 00 04 04 56')))
        ack = CANFrame(0x7FF, bytes.fromhex('04 56 01 04'))
        self.assertEqual(P.management_result(ack, 0x123, 4, 0x456), (True, 0x456))
        self.assertIsNone(P.management_result(ack, 0x123, 4, 0x457))
        self.assertIsNone(P.management_result(replace(ack, is_tx=True), 0x123, 4, 0x456))
        self.assertEqual(P.management_result(CANFrame(0x7FF, bytes.fromhex('FF FF 01 07 FE')), 0, 0x82, None),
                         (True, 0x7FE))

    def test_group_slot_order_dlc_and_fans(self):
        packets = [P.motion_payload('current', (index,)) for index in range(1, 8)]
        for axes, size in enumerate((8, 16, 24, 32, 48, 48, 64), 1):
            frame = P.group_motion(packets[:axes])
            self.assertEqual((frame.can_id, frame.fd, frame.extended, frame.brs), (0x8080, True, True, True))
            self.assertEqual(len(frame.data), size)
            self.assertEqual(frame.data[:axes * 8], b''.join(packet.ljust(8, b'\0') for packet in packets[:axes]))
        frame = P.group_motion(packets[:2], (127, 255))
        self.assertEqual(frame.data[56:], bytes((127, 255, 0, 0, 0, 0, 0, 0)))

    def test_feedback_lengths_and_config_scaling(self):
        fd_reply = CANFrame(1, bytes.fromhex('21 FF FF FF F0 00 32 3C FF FF 00 00'), fd=True)
        reply = P.parse_reply(fd_reply, {'pos': (-1, 1), 'spd': (-45, 45), 'iq': (-90, 90)})
        self.assertEqual((reply.kind, reply.error, reply.values), (1, 1, (1, 45, -90, 25, 35, 100, -100)))
        self.assertIsNone(P.parse_reply(replace(fd_reply, fd=False), {}))
        self.assertEqual(P.configure(1, 7, (-12.5, 12.5), False).data, bytes.fromhex('C0 07 FB 1E 04 E2'))
        self.assertEqual(P.pn_command(1, 0x880, True, -2).data, bytes.fromhex('C0 10 08 80 FF FF FF FE'))
        self.assertEqual(P.parse_reply(CANFrame(1, bytes.fromhex('FF FE 11 FF FF FF FE')), {}).values, (0xFFFFFFFE,))
        name = CANFrame(1, b'\xA0\x2FMotor 123\x00\x00\x00\x00\x00', fd=True)
        self.assertEqual(P.parse_reply(name, {}).values, ('Motor 123',))


class MemoryBus:
    def __init__(self):
        self.frames = []

    def send(self, frame, *, timeout=1000):
        self.frames.append(frame)


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.fd = False
        self.settings = {}
        self.worker = CANWorker()
        self.worker._running = self.worker._connected = True
        self.bus = MemoryBus()
        self.worker._bus = self.bus
        self.plugin = create_plugin()
        self.plugin.init(self)
        self.panel = self.plugin.build_widget(self)

    def tearDown(self):
        self.plugin.on_deactivating()
        self.plugin.teardown_widget(self.panel)

    def register_i18n(self, key, zh, en):
        _TR[key] = {'zh': zh, 'en': en}

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value

    def is_connected(self):
        return self.worker._connected

    def get_bitrate(self):
        return 1_000_000

    def get_data_bitrate(self):
        return 5_000_000 if self.fd else None

    def send_frame(self, frame):
        self.worker.send(frame)

    def send_latest_frame(self, frame, max_queue_age, *, interval_ms=None):
        self.worker.send_latest(frame, max_queue_age, interval_ms=interval_ms)

    def cancel_latest_frame(self, frame):
        self.worker.cancel_latest(frame)

    def reopen_panel(self):
        self.plugin.on_deactivating()
        self.plugin.teardown_widget(self.panel)
        self.settings = json.loads(json.dumps(self.settings))
        self.panel = self.plugin.build_widget(self)
        return self.panel

    def test_motion_and_device_drafts_restore_without_sending(self):
        panel = self.panel
        panel.node.setValue(0x12)
        panel.single_interval.setValue(123)
        panel.group_interval.setValue(95)
        panel.single_editor.fields['speed'][0].setValue(95.75)
        panel.single_editor.ack.setCurrentIndex(panel.single_editor.ack.findData(2))
        panel.single_editor.mode.setCurrentIndex(panel.single_editor.mode.findData('position'))
        panel.single_editor.fields['position'][0].setValue(-100.25)
        panel.single_editor.ack.setCurrentIndex(panel.single_editor.ack.findData(1))
        panel.count.setValue(4)
        panel.axis.setValue(3)
        panel.fans_enabled.setChecked(True)
        panel.fan_outputs[2].setValue(173)
        panel.group_editors[0].fields['speed'][0].setValue(66.5)
        group_editor = panel.group_editors[2]
        group_editor.mode.setCurrentIndex(group_editor.mode.findData('torque'))
        group_editor.fields['torque'][0].setValue(-2.25)
        panel.new_node.setValue(0x34)
        panel.management.setCurrentIndex(panel.management.findData(10))
        panel.nominal_choice.setCurrentIndex(panel.nominal_choice.findData(250))
        panel.config_choice.setCurrentIndex(panel.config_choice.findData(7))
        panel.config_fields[7][0].setValue(-1.25)
        panel.config_fields[7][1].setValue(1.25)
        panel.pn_number.setText('880')
        panel.pn_value.setText('0x12')
        panel.query_choice.setCurrentIndex(panel.query_choice.findData(36))
        panel.tabs.setCurrentWidget(panel._pages['params'])

        panel = self.reopen_panel()
        self.assertEqual((panel.node.value(), panel.count.value(), panel.axis.value()), (0x12, 4, 3))
        self.assertEqual((panel.single_interval.value(), panel.group_interval.value()), (123, 95))
        self.assertEqual(panel.single_editor.mode.currentData(), 'position')
        self.assertEqual(panel.single_editor.ack.currentData(), 1)
        self.assertEqual(panel.single_editor.fields['position'][0].value(), -100.25)
        panel.single_editor.mode.setCurrentIndex(panel.single_editor.mode.findData('speed'))
        self.assertEqual(panel.single_editor.ack.currentData(), 2)
        self.assertEqual(panel.single_editor.fields['speed'][0].value(), 95.75)
        self.assertTrue(panel.fans_enabled.isChecked())
        self.assertEqual(panel.fan_outputs[2].value(), 173)
        self.assertEqual(panel.group_editors[0].fields['speed'][0].value(), 66.5)
        self.assertEqual(panel.group_editors[2].mode.currentData(), 'torque')
        self.assertEqual(panel.group_editors[2].fields['torque'][0].value(), -2.25)
        self.assertEqual((panel.management.currentData(), panel.new_node.value(), panel.nominal_choice.currentData()),
                         (10, 0x34, 250))
        self.assertEqual(panel.tabs.currentWidget(), panel._pages['params'])
        self.assertEqual(panel.query_choice.currentData(), 36)
        self.assertEqual(panel.config_choice.currentData(), 7)
        self.assertEqual([field.value() for field in panel.config_fields[7]], [-1.25, 1.25])
        self.assertEqual((panel.pn_number.text(), panel.pn_value.text()), ('880', '0x12'))
        self.assertFalse(panel.send_timer.isActive())
        self.assertFalse(panel.enable_states)
        self.worker._process_send_queue()
        self.assertEqual(self.bus.frames, [])

    def test_device_readbacks_and_other_nodes_do_not_overwrite_drafts(self):
        panel = self.panel
        field = panel.config_fields[1][0]
        panel._save_readback(1, 5, (2.5,))
        panel.pn_number.setText('880')
        panel.pn_results[1, 0x880] = 1
        panel._show_pn_result(for_number=0x880)
        self.assertEqual(field.value(), 2.5)
        self.assertEqual(panel.pn_value.text(), '0x00000001')
        self.assertEqual(self.settings[SETTINGS_KEY]['config_drafts'], {})
        self.assertEqual(self.settings[SETTINGS_KEY]['pn_drafts'], {})
        field.setValue(3.25)
        panel.pn_value.setText('0x11')
        panel._save_readback(1, 5, (4.5,))
        panel.pn_results[1, 0x880] = 2
        panel._show_pn_result(for_number=0x880)
        self.assertEqual(field.value(), 3.25)
        self.assertIn('4.5', panel.config_result.text())
        self.assertEqual((panel.pn_value.text(), panel.pn_result.text()), ('0x11', '0x00000002'))
        panel.node.setValue(2)
        self.assertEqual((field.value(), panel.pn_value.text()), (0, ''))
        field.setValue(5.5)
        panel.pn_value.setText('0x22')
        panel.node.setValue(1)
        self.assertEqual((field.value(), panel.pn_value.text()), (3.25, '0x11'))
        panel = self.reopen_panel()
        self.assertEqual((panel.config_result.text(), panel.pn_result.text()), ('—', '—'))
        panel.node.setValue(2)
        self.assertEqual((panel.config_fields[1][0].value(), panel.pn_value.text()), (5.5, '0x22'))

    def test_invalid_saved_values_fall_back_to_defaults(self):
        self.settings[SETTINGS_KEY] = {
            'node': 0x7FF, 'axis_count': 0, 'axis': 7, 'single_interval': True,
            'management': 99, 'page': ['group'], 'fans_enabled': 'true', 'fan_outputs': [-1],
            'single': {'mode': 'removed', 'acks': {'speed': 99}, 'values': {'speed': {'target_speed': '47'}}},
            'config_drafts': {'1': {'1': [100]}}, 'pn_drafts': {'1': {'2176': 123}}, 'pn_number': '880',
        }
        panel = self.reopen_panel()
        self.assertEqual((panel.node.value(), panel.count.value(), panel.axis.value()), (1, 2, 1))
        self.assertEqual((panel.single_interval.value(), panel.management.currentData()), (50, 4))
        self.assertEqual((panel.single_editor.mode.currentData(), panel.single_editor.ack.currentData()), ('speed', 3))
        self.assertEqual((panel.single_editor.fields['speed'][0].value(), panel.config_fields[1][0].value()), (0, 0))
        self.assertEqual((panel.fans_enabled.isChecked(), panel.fan_outputs[0].value(), panel.pn_value.text()),
                         (False, 255, ''))

    def test_one_ms_period_is_restored_and_used_for_single_and_group(self):
        self.fd = True
        self.panel.single_interval.setValue(1)
        self.panel.group_interval.setValue(1)
        panel = self.reopen_panel()
        self.assertEqual((panel.single_interval.value(), panel.group_interval.value()), (1, 1))
        self.assertFalse(panel.send_timer.isActive())
        self.worker._process_send_queue()
        self.assertEqual(self.bus.frames, [])
        panel.enable_states.update({1: 'enabled', 2: 'enabled'})
        for group in (False, True):
            with self.subTest(group=group), patch.object(panel, '_confirm', return_value=True):
                panel._send_motion(group, True)
                self.assertTrue(panel.send_timer.isActive())
                self.assertEqual(panel.send_timer.interval(), 1)
                self.worker._process_send_queue()
                self.assertEqual(self.bus.frames[-1].extended, group)
                panel._end_repeat()

    def test_motion_needs_ack_and_stop_cancels_unsent_repeats(self):
        self.panel._send_motion(False, False)
        self.worker._process_send_queue()
        self.assertEqual(self.bus.frames, [])
        self.panel._manage(6)
        self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 01 01 06'))])
        self.panel._send_motion(False, True)
        self.panel.single_editor.fields['speed'][0].setValue(100)
        self.panel._send_motion(False, True)
        self.panel._send_tick()
        self.worker._process_send_queue()
        self.assertEqual([frame.can_id for frame in self.bus.frames], [0x7FF, 1])
        self.assertEqual(self.bus.frames[-1].data, bytes.fromhex('43 42 C8 00 00 00 00'))
        self.assertFalse(self.panel.repeat.is_tx)
        self.panel._send_tick()
        self.panel._stop_selected()
        self.worker._process_send_queue()
        self.assertIsNone(self.panel.repeat)
        self.assertEqual(self.bus.frames[-1].data, bytes.fromhex('00 01 00 07'))
        self.assertEqual(len(self.bus.frames), 3)

    def test_feedback_timeout_cancels_cyclic_motion(self):
        self.panel._manage(6)
        self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 01 01 06'))])
        self.panel._send_motion(False, True)
        self.panel.last_feedback[1] = time.monotonic() - 2
        self.panel._send_tick()
        self.worker._process_send_queue()
        self.assertIsNone(self.panel.repeat)
        self.assertEqual([frame.data[3] for frame in self.bus.frames], [6, 7])
        self.assertEqual(self.panel._status[0], 'no_first_feedback')

    def test_cycle_matches_selected_feedback_and_ignores_older_or_unrelated_faults(self):
        self.panel._manage(6)
        self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 01 01 06'))])
        self.panel._cyclic_buttons[False].click()
        self.assertEqual(self.panel._status[0], 'cyclic_waiting')
        self.panel.on_frames([
            CANFrame(1, bytes.fromhex('62 00 00 00 00 00 00 32'), timestamp=time.time() - 5),
            CANFrame(1, bytes.fromhex('22 80 00 80 08 00 32 3C')),
            CANFrame(1, bytes.fromhex('A2 24 00 00')),
        ])
        self.assertIsNotNone(self.panel.repeat)
        self.assertEqual(self.panel._status[0], 'cyclic_waiting')
        self.panel.on_frames([CANFrame(1, bytes.fromhex('60 42 C8 00 00 00 00 32'))])
        self.assertEqual(self.panel._status[0], 'cyclic')
        self.panel.last_feedback[1] = time.monotonic() - 2
        self.panel._send_tick()
        self.assertEqual(self.panel._status[0], 'stopped_feedback')
        self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 01 01 07'))])
        self.assertEqual(self.panel._status[0], 'stopped_feedback')
        self.assertEqual(self.panel.enable_states[1], 'disabled')

    def test_clicking_start_with_invalid_period_or_no_reply_does_not_disable(self):
        self.panel._manage(6)
        self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 01 01 06'))])
        self.panel.single_editor.ack.setCurrentIndex(self.panel.single_editor.ack.findData(0))
        self.panel._cyclic_buttons[False].click()
        self.assertEqual(self.panel._status[0], 'cyclic_ack_required')
        self.panel.single_editor.ack.setCurrentIndex(self.panel.single_editor.ack.findData(3))
        self.panel.readbacks[1, 31] = (25,)
        self.panel._cyclic_buttons[False].click()
        self.assertEqual(self.panel._status[0], 'cyclic_watchdog')
        self.worker._process_send_queue()
        self.assertEqual([frame.data[3] for frame in self.bus.frames], [6])

    def test_single_motion_protection_requires_a_matching_request(self):
        self.panel._manage(6)
        self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 01 01 06'))])
        fault = CANFrame(1, bytes.fromhex('62 00 00 00 00 00 00 32'))
        self.panel.on_frames([fault])
        self.assertEqual(self.panel.enable_states[1], 'enabled')
        self.panel._send_motion(False, False)
        self.panel.on_frames([fault])
        self.worker._process_send_queue()
        self.assertEqual(self.bus.frames[-1].data, bytes.fromhex('00 01 00 07'))
        self.assertEqual(self.panel._status[0], 'stopped_alarm')

    def test_status_16_pauses_cycle_then_resumes_when_alarm_code_is_zero(self):
        self.fd = True
        self.panel.single_editor.ack.setCurrentIndex(self.panel.single_editor.ack.findData(1))
        self.panel._manage(6)
        self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 01 01 06'), fd=True)])
        self.panel._send_motion(False, True)
        feedback = CANFrame(1, bytes.fromhex('30 80 00 80 08 00 32 3C 80 00 80 00'), fd=True)
        self.panel.on_frames([feedback, feedback])
        self.panel._send_tick()
        self.worker._process_send_queue()
        self.assertEqual([frame.data.hex() for frame in self.bus.frames], ['00010006', 'e024'])
        self.assertEqual(self.panel._status, ('checking_alarm', {'node': '0x001', 'raw': 16}))

        self.panel.on_frames([CANFrame(1, bytes.fromhex('B0 24 00 00'), fd=True)])
        self.panel._send_tick()
        self.worker._process_send_queue()
        self.assertEqual(self.panel._status[0], 'cyclic')
        self.assertEqual(self.bus.frames[-1].data[0], 0x41)
        self.assertEqual(self.panel.enable_states[1], 'enabled')

        self.panel.alarm_checks[1].next_query = 0
        self.panel.on_frames([feedback])
        self.panel.on_frames([CANFrame(1, bytes.fromhex('B0 24 01 00'), fd=True)])
        self.worker._process_send_queue()
        self.assertIsNone(self.panel.repeat)
        self.assertEqual(self.bus.frames[-1].data, bytes.fromhex('00 01 00 07'))
        self.assertEqual(self.panel._status, ('stopped_alarm_code', {'node': '0x001', 'alarm': 0x100, 'raw': 16}))

    def test_status_16_with_no_alarm_code_reply_disables_on_query_timeout(self):
        self.panel._manage(6)
        self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 01 01 06'))])
        self.panel._send_motion(False, True)
        self.panel.on_frames([CANFrame(1, bytes.fromhex('70 00 00 00 00 00 00 32'))])
        self.panel.pending[1, 'query', P.ALARM_QUERY].deadline = 0
        self.panel._expire()
        self.worker._process_send_queue()
        self.assertIsNone(self.panel.repeat)
        self.assertEqual(self.bus.frames[-1].data, bytes.fromhex('00 01 00 07'))
        self.assertEqual(self.panel._status[0], 'alarm_check_timeout')

    def test_status_16_after_one_shot_reads_alarm_without_requesting_disable(self):
        self.panel._manage(6)
        self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 01 01 06'))])
        self.panel._send_motion(False, False)
        self.panel.on_frames([CANFrame(1, bytes.fromhex('70 00 00 00 00 00 00 32'))])
        self.panel.on_frames([CANFrame(1, bytes.fromhex('B0 24 00 00'))])
        self.worker._process_send_queue()
        self.assertEqual([frame.data.hex() for frame in self.bus.frames], ['00010006', '43000000000000', 'e024'])
        self.assertEqual(self.panel._status[0], 'alarm_check_clear')

    def test_group_requires_every_enable_reply_and_stops_all_axes_on_fault(self):
        self.fd = True
        with patch.object(self.panel, '_confirm', return_value=True):
            self.panel._enable_group()
            self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 01 01 06'))])
            self.panel._send_motion(True, True)
            self.assertIsNone(self.panel.repeat)
            self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 02 01 06'))])
            self.panel._send_motion(True, True)
        self.assertEqual(self.panel.repeat.can_id, 0x8080)
        self.panel.on_frames([CANFrame(2, bytes.fromhex('62 00 00 00 00 00 00 32'), fd=True)])
        self.assertIsNone(self.panel.repeat)
        self.worker._process_send_queue()
        self.assertEqual([frame.data.hex() for frame in self.bus.frames],
                         ['00010006', '00020006', '00010007', '00020007'])
        self.panel.on_frames([CANFrame(0x7FF, bytes.fromhex('00 02 01 07'))])
        self.assertEqual(self.panel._status, ('stopped_alarm', {'node': '0x002', 'alarm': 2}))
