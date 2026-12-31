"""SDK regression tests using the repository firmware's control semantics.

Run with: python -B -m unittest discover -s tests -v
"""

import queue
import random
import runpy
import struct
import threading
import unittest
from unittest.mock import patch

import usb.core

from canable_sdk import CANFrame, CANableCommandError, ZDTCanable
from canable_sdk.bitrate import TimingLimits
from canable_sdk.constants import (
    APP_UsbInOverflow, CAN_ID_Error, ERID_Controller_problem, ER1_Rx_Buffer_Overflow,
    ECHO_RxData, ELM_DevFlagProtocolElmue,
    ELM_ReqGetLastError, ELM_ReqSetBusLoadReport, ELM_ReqSetFilter,
    ERID_Bus_is_off, FIL_AcceptMask11bit, FIL_ClearAll, FRM_FDF,
    GS_DevFlagCAN_FD, GS_DevFlagBitTimingFD, GS_DevFlagListenOnly,
    GS_DevFlagLoopback, GS_DevFlagOneShot, GS_DevFlagTimestamp, GS_ReqGetCapabilities,
    GS_ReqGetCapabilitiesFD, GS_ReqGetDeviceVersion, GS_ReqSetBitTiming,
    GS_ReqSetBitTimingFD, GS_ReqSetDeviceMode, MSG_Busload, MSG_Error,
    MSG_RxFrame, MSG_TxEcho,
)
from canable_sdk.protocol import _ElmueProtocol


def rx_message(can_id=0x123, data=b'12345678', fd=False, timestamp=None):
    body = struct.pack('<BI', FRM_FDF if fd else 0, can_id)
    if timestamp is not None:
        body += struct.pack('<I', timestamp)
    body += data
    return bytes([len(body) + 2, MSG_RxFrame]) + body


def error_message(err_id=0, byte1=0, *, app_flags=0, timestamp=None):
    body = struct.pack('<I8B', err_id, 0, byte1, 0, 0, 0, app_flags, 129, 129)
    if timestamp is not None:
        body += struct.pack('<I', timestamp)
    return bytes([len(body) + 2, MSG_Error]) + body


class FakeIn:
    def __init__(self):
        self.messages = queue.Queue()
        self.timeouts = []
        self.reading = threading.Event()

    def read(self, size, timeout):
        self.timeouts.append(timeout)
        self.reading.set()
        try:
            message = self.messages.get(timeout=timeout / 1000)
        except queue.Empty:
            raise usb.core.USBTimeoutError('timeout', errno=110)
        if isinstance(message, Exception):
            raise message
        return message


class FakeOut:
    def __init__(self):
        self.writes = []
        self.failure = None
        self.short = False
        self.cleared = 0

    def write(self, raw, timeout):
        self.writes.append(bytes(raw))
        if self.failure is not None:
            failure, self.failure = self.failure, None
            raise failure
        return 3 if self.short else len(raw)

    def clear_halt(self):
        self.cleared += 1


class FakeDevice:
    """Reset clears timings/filters, as can_close -> can_reset does."""

    def __init__(self, legacy=False):
        self.legacy = legacy
        self.timestamp_supported = True
        self.running = False
        self.nominal = None
        self.data = None
        self.flags = 0
        self.filters = []
        self.interval = 0
        self.feedback = 2
        self.reject = {}
        self.requests = []
        self.short_feedback = False
        self.ep_in = FakeIn()
        self.ep_out = FakeOut()

    def ctrl_transfer(self, bm, request, value, index, data, timeout):
        self.requests.append((bm, request, data))
        if bm & 128:
            if request == ELM_ReqGetLastError:
                if self.legacy:
                    raise usb.core.USBError('pipe', errno=32)
                return b'' if self.short_feedback else bytes([self.feedback])
            feature = GS_DevFlagCAN_FD | GS_DevFlagBitTimingFD
            if self.timestamp_supported:
                feature |= GS_DevFlagTimestamp
            if not self.legacy:
                feature |= ELM_DevFlagProtocolElmue
            nominal = (1, 256, 1, 128, 128, 1, 512, 1)
            if request == GS_ReqGetCapabilities:
                return struct.pack('<10I', feature, 160_000_000, *nominal)
            if request == GS_ReqGetCapabilitiesFD:
                return struct.pack('<18I', feature, 160_000_000, *nominal,
                                   1, 32, 1, 16, 16, 1, 32, 1)
            if request == GS_ReqGetDeviceVersion:
                return struct.pack('<IIII', 0, 0x251023, 0x200, 0)
            return b''
        self.feedback = self.reject.get(request, 2)
        if self.feedback != 2:
            return len(data)
        if request in (GS_ReqSetBitTiming, GS_ReqSetBitTimingFD):
            if self.running:
                self.feedback = 52
            elif request == GS_ReqSetBitTiming:
                self.nominal = bytes(data)
            else:
                self.data = bytes(data)
        elif request == GS_ReqSetDeviceMode:
            mode, flags = struct.unpack('<II', data)
            if mode:
                if self.running:
                    self.feedback = 52
                elif self.nominal is None or (flags & GS_DevFlagCAN_FD and self.data is None):
                    self.feedback = 58
                else:
                    self.running = True
                    self.flags = flags
            else:
                if self.running:
                    self.nominal = self.data = None
                    self.filters.clear()
                    self.interval = 0
                self.running = False
                self.flags = flags
        elif request == ELM_ReqSetFilter:
            operation, can_id, mask, _, _ = struct.unpack('<BIIII', data)
            if operation == FIL_ClearAll:
                self.filters.clear()
            else:
                self.filters.append((operation, can_id, mask))
        elif request == ELM_ReqSetBusLoadReport:
            self.interval = data[0]
        return len(data)


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.pause = patch('canable_sdk.driver.time.sleep')
        self.pause.start()
        self.dispose = patch('canable_sdk.driver.usb.util.dispose_resources')
        self.dispose.start()
        self.bus = ZDTCanable()
        self.device = FakeDevice()
        self.bus.dev = self.device
        self.bus.ep_in = self.device.ep_in
        self.bus.ep_out = self.device.ep_out
        self.bus._init_device()

    def tearDown(self):
        self.bus.close()
        self.dispose.stop()
        self.pause.stop()

    def start(self, fd=False, **options):
        self.bus.fd_mode = fd
        self.bus.set_bitrate(500_000)
        if fd:
            self.bus.set_data_bitrate(2_000_000)
        self.bus.start(**options)

    def test_firmware_rejection_does_not_commit_configuration(self):
        self.device.reject[GS_ReqSetBitTiming] = 50
        with self.assertRaises(CANableCommandError) as caught:
            self.bus.set_bitrate(500_000)
        self.assertEqual(caught.exception.feedback, 50)
        self.assertIsNone(self.bus._bitrate)
        self.assertFalse(self.bus.running)

    def test_rejected_start_does_not_claim_running(self):
        self.bus.set_bitrate(500_000)
        self.device.reject[GS_ReqSetDeviceMode] = 53
        with self.assertRaises(CANableCommandError):
            self.bus.start()
        self.assertFalse(self.bus.running)
        self.assertFalse(self.device.running)

    def test_empty_feedback_is_an_error(self):
        self.device.short_feedback = True
        with self.assertRaisesRegex(RuntimeError, 'feedback'):
            self.bus.set_bitrate(500_000)
        self.assertIsNone(self.bus._bitrate)

    def test_close_resets_a_start_that_succeeded_without_feedback(self):
        self.bus.set_bitrate(500_000)
        self.device.short_feedback = True
        with self.assertRaisesRegex(RuntimeError, 'feedback'):
            self.bus.start()
        self.assertFalse(self.bus.running)
        self.assertTrue(self.device.running)
        self.bus.close()
        self.assertFalse(self.device.running)
        self.assertIsNone(self.bus.dev)

    def test_legacy_does_not_query_elmue_feedback(self):
        self.device.legacy = True
        self.bus._init_device()
        self.device.requests.clear()
        self.bus.set_bitrate(500_000)
        self.bus.start()
        self.assertTrue(self.bus.running)
        self.assertNotIn(ELM_ReqGetLastError, [r[1] for r in self.device.requests])

    def test_running_configuration_changes_are_rejected(self):
        self.start()
        for action in (lambda: self.bus.set_bitrate(250_000),
                       lambda: self.bus.set_data_bitrate(1_000_000),
                       lambda: setattr(self.bus, 'fd_mode', True)):
            with self.assertRaises(RuntimeError):
                action()
        self.assertEqual(self.bus._bitrate, 500_000)

    def test_restart_restores_fd_modes_filters_and_report(self):
        self.bus.fd_mode = True
        self.bus.set_bitrate(500_000, 0.875)
        self.bus.set_data_bitrate(2_000_000, 0.75)
        self.bus.set_filter(FIL_AcceptMask11bit, 0x100, 0x700)
        self.bus.set_bus_load_report(7)
        self.bus.start(loopback=True, one_shot=True, disable_echo=True)
        expected = (self.device.nominal, self.device.data, self.device.flags,
                    list(self.device.filters), self.device.interval)
        self.bus.recover()
        self.assertEqual((self.device.nominal, self.device.data, self.device.flags,
                          self.device.filters, self.device.interval), expected)
        self.bus.set_silent(True)
        self.assertTrue(self.device.running)
        self.assertEqual(self.device.flags, expected[2] | GS_DevFlagListenOnly)
        self.assertEqual(self.device.nominal, expected[0])
        self.assertEqual(self.device.data, expected[1])

    def test_report_rejection_leaves_can_stopped_and_allows_start_retry(self):
        self.bus.set_bus_load_report(7)
        self.start()
        self.bus.stop()
        self.device.reject[ELM_ReqSetBusLoadReport] = 50
        with self.assertRaises(CANableCommandError):
            self.bus.start()
        self.assertFalse(self.device.running)
        self.assertFalse(self.bus.running)
        self.device.reject.clear()
        self.bus.start()
        self.assertTrue(self.bus.running)
        self.assertEqual(self.device.interval, 7)

    def test_stop_start_discards_old_host_and_usb_frames(self):
        self.start()
        self.bus._parser.feed(rx_message(data=b'1')[:4])
        self.bus._parser.push_pending([CANFrame(1)])
        self.device.ep_in.messages.put(rx_message(2))
        self.bus.stop()
        self.assertIsNone(self.device.nominal)
        self.bus.start()
        self.device.ep_in.messages.put(rx_message(3))
        self.assertEqual(self.bus.receive(0.1).can_id, 3)

    def test_switch_to_classic_after_stopping_fd(self):
        self.start(fd=True)
        self.bus.stop()
        self.bus.fd_mode = False
        self.bus.start()
        self.assertIsNone(self.device.data)
        self.assertFalse(self.device.flags & GS_DevFlagCAN_FD)

    def test_fd_requires_mode_and_data_timing(self):
        self.bus.set_bitrate(500_000)
        self.bus.fd_mode = True
        with self.assertRaisesRegex(RuntimeError, 'data bitrate'):
            self.bus.start()
        self.bus.fd_mode = False
        self.bus.set_data_bitrate(2_000_000)
        with self.assertRaisesRegex(RuntimeError, 'enable FD'):
            self.bus.start()

    def test_stall_is_cleared_before_recovery_without_resending(self):
        self.start(loopback=True, one_shot=True)
        self.device.ep_out.failure = usb.core.USBError('endpoint halted', error_code=-9)
        with self.assertLogs('canable_sdk', level='WARNING'), self.assertRaises(usb.core.USBError):
            self.bus.send(CANFrame(1, b'1'))
        self.assertEqual(self.device.ep_out.cleared, 1)
        self.assertEqual(len(self.device.ep_out.writes), 1)
        self.assertTrue(self.device.running)
        self.assertTrue(self.device.flags & GS_DevFlagLoopback)
        self.assertTrue(self.device.flags & GS_DevFlagOneShot)
        with self.assertRaisesRegex(RuntimeError, 'recovering'):
            self.bus.send(CANFrame(1))

    def test_short_write_is_reported_and_recovers_without_retry(self):
        self.start()
        self.device.ep_out.short = True
        with self.assertLogs('canable_sdk', level='WARNING'), \
             self.assertRaisesRegex(usb.core.USBError, 'short USB write'):
            self.bus.send(CANFrame(1, b'1234'))
        self.assertEqual(len(self.device.ep_out.writes), 1)
        self.assertTrue(self.device.running)

    def test_failed_recovery_leaves_controller_unavailable(self):
        self.start()
        self.device.ep_out.failure = usb.core.USBError('pipe', errno=32)
        self.device.reject[GS_ReqSetDeviceMode] = 53
        with self.assertLogs('canable_sdk', level='WARNING'), self.assertRaises(CANableCommandError):
            self.bus.send(CANFrame(1))
        self.assertFalse(self.bus.running)

    def test_disabled_echo_does_not_consume_markers(self):
        self.start(disable_echo=True)
        for _ in range(300):
            self.bus.send(CANFrame(1, b'1'))
        self.assertFalse(self.bus._parser._tx_frames)
        self.assertTrue(all(raw[7] == 0 for raw in self.device.ep_out.writes))

    def test_receive_waits_through_non_frame_messages(self):
        self.bus.set_bus_load_report(1)
        self.start()
        self.assertIsNone(self.bus.get_bus_load())
        self.device.ep_in.messages.put(bytes([3, MSG_Busload, 42]))
        self.device.ep_in.messages.put(rx_message(17))
        self.assertEqual(self.bus.receive(0.1).can_id, 17)
        self.assertEqual(self.bus.get_bus_load(), 42)
        self.bus.set_bus_load_report(0)
        self.assertIsNone(self.bus.get_bus_load())
        self.bus.set_bus_load_report(1)
        self.assertIsNone(self.bus.get_bus_load())

    def test_overflow_preserves_next_frame_and_tx_reservation(self):
        self.start()
        self.bus.send(CANFrame(1))
        self.bus._parser.feed(rx_message()[:5])
        called = []
        self.bus.on_overflow(lambda: called.append(True))
        self.device.ep_in.messages.put(usb.core.USBError('transfer failed', error_code=-8))
        self.device.ep_in.messages.put(rx_message(99))
        self.assertEqual(self.bus.receive(0.1).can_id, 99)
        self.assertEqual(called, [True])
        self.assertEqual(len(self.bus._parser._tx_frames), 1)

    def test_firmware_overflow_still_delivers_error_frame_and_pending_data(self):
        self.start()
        status = []
        self.bus.on_overflow(lambda: status.append(self.bus.read_error_register()))
        self.device.ep_in.messages.put(error_message(app_flags=APP_UsbInOverflow) + rx_message(99))
        self.assertIn('USB-OVERFLOW', self.bus.receive(0.1)._error_info)
        self.assertEqual(len(status), 1)
        self.assertIn('USB-OVERFLOW', status[0])
        self.assertEqual(self.bus.receive(0).can_id, 99)

    def test_libusb_distinguishes_timeout_and_disconnect(self):
        self.start()
        self.device.ep_in.messages.put(usb.core.USBError('read failed', error_code=-7))
        self.assertIsNone(self.bus.receive(0))
        failure = usb.core.USBError('timeout after device loss', error_code=-4, errno=110)
        self.device.ep_in.messages.put(failure)
        with self.assertRaises(usb.core.USBError) as raised:
            self.bus.receive(0)
        self.assertIs(raised.exception, failure)

    def test_hardware_timestamps_for_elmue_data_echo_and_error(self):
        self.start(fd=True, hardware_timestamp=True)
        self.assertTrue(self.device.flags & GS_DevFlagTimestamp)
        self.bus.send(CANFrame(1, bytes(12), fd=True))
        marker = self.device.ep_out.writes[-1][7]
        echo = struct.pack('<BBBI', 7, MSG_TxEcho, marker, 456)
        self.device.ep_in.messages.put(rx_message(fd=True, timestamp=123) + echo
                                       + error_message(timestamp=789))
        self.assertAlmostEqual(self.bus.receive(0.1).timestamp, 0.000123)
        tx = self.bus.receive(0.1)
        self.assertTrue(tx.is_tx)
        self.assertAlmostEqual(tx.timestamp, 0.000456)
        error = self.bus.receive(0.1)
        self.assertTrue(error.is_error)
        self.assertAlmostEqual(error.timestamp, 0.000789)
        self.bus.recover()
        self.assertTrue(self.device.flags & GS_DevFlagTimestamp)
        self.bus.stop()
        self.bus.start(hardware_timestamp=False)
        self.assertFalse(self.device.flags & GS_DevFlagTimestamp)
        self.device.ep_in.messages.put(rx_message(99))
        self.assertEqual(self.bus.receive(0.1).can_id, 99)

    def test_legacy_timestamped_error_in_fd_mode_uses_classic_offset(self):
        self.device.legacy = True
        self.bus._init_device()
        self.start(fd=True, hardware_timestamp=True)
        report = bytearray(80)
        struct.pack_into('<IIBBBB', report, 0, ECHO_RxData, CAN_ID_Error | ERID_Controller_problem,
                         8, 0, 0, 0)
        report[13] = ER1_Rx_Buffer_Overflow
        struct.pack_into('<I', report, 20, 123)
        called = []
        self.bus.on_overflow(lambda: called.append(True))
        self.device.ep_in.messages.put(report)
        error = self.bus.receive(0.1)
        self.assertIn('RX-OVERFLOW', error._error_info)
        self.assertAlmostEqual(error.timestamp, 0.000123)
        self.assertEqual(called, [True])

    def test_hardware_timestamp_request_requires_advertised_capability(self):
        self.device.timestamp_supported = False
        self.bus._init_device()
        self.bus.set_bitrate(500_000)
        with self.assertRaisesRegex(RuntimeError, 'hardware timestamps'):
            self.bus.start(hardware_timestamp=True)
        self.assertFalse(self.device.running)
        self.bus.start()
        self.assertFalse(self.device.flags & GS_DevFlagTimestamp)

    def test_error_register_and_version(self):
        self.start()
        self.device.ep_in.messages.put(error_message(ERID_Bus_is_off))
        self.assertTrue(self.bus.receive(0.1).is_error)
        self.assertIn('BUS-OFF', self.bus.read_error_register())
        self.assertTrue(self.bus.get_version().startswith('25.10.23 '))

    def test_zero_timeout_does_not_become_infinite_usb_timeout(self):
        self.start()
        self.assertIsNone(self.bus.receive(0))
        self.assertEqual(self.device.ep_in.timeouts[-1], 1)

    def test_listener_is_singleton_and_owns_receive(self):
        self.start()
        received = threading.Event()
        self.bus.on_receive(lambda frame: received.set())
        self.bus.start_listening()
        thread = self.bus._recv_thr
        self.bus.start_listening()
        self.assertIs(thread, self.bus._recv_thr)
        with self.assertRaisesRegex(RuntimeError, 'listener'):
            self.bus.receive(0)
        self.device.ep_in.messages.put(rx_message())
        self.assertTrue(received.wait(1))
        self.bus.stop()
        self.assertFalse(thread.is_alive())

    def test_listener_requires_started_controller(self):
        with self.assertRaises(RuntimeError):
            self.bus.start_listening()
        self.assertFalse(self.bus.running)

    def test_listener_logs_consecutive_usb_failure_once_per_episode(self):
        self.start()
        received = threading.Event()
        self.bus.on_receive(lambda frame: received.set())
        with self.assertLogs('canable_sdk', level='WARNING') as logs:
            self.bus.start_listening()
            for _ in range(2):
                received.clear()
                for _ in range(3):
                    self.device.ep_in.messages.put(usb.core.USBError('I/O error', errno=5))
                self.device.ep_in.messages.put(rx_message())
                self.assertTrue(received.wait(1))
            self.bus.stop_listening()
        self.assertEqual(sum('receive error:' in line for line in logs.output), 2)

    def test_listener_can_be_stopped_and_restarted_without_stopping_can(self):
        self.start()
        self.bus.start_listening()
        first = self.bus._recv_thr
        self.bus.stop_listening()
        self.assertFalse(first.is_alive())
        self.assertTrue(self.bus.running)
        self.bus.start_listening()
        self.assertIsNot(self.bus._recv_thr, first)
        self.assertTrue(self.bus._recv_thr.is_alive())

    def test_recover_resumes_external_listener(self):
        self.start()
        received = threading.Event()
        self.bus.on_receive(lambda frame: received.set())
        self.bus.start_listening()
        first = self.bus._recv_thr
        self.bus.recover()
        self.assertFalse(first.is_alive())
        self.assertTrue(self.bus._recv_thr.is_alive())
        self.device.ep_in.messages.put(rx_message())
        self.assertTrue(received.wait(1))

    def test_callback_recovery_does_not_deadlock_concurrent_stop(self):
        self.start()
        entered = threading.Event()
        proceed = threading.Event()
        callback_errors = []
        stop_errors = []
        def callback(frame):
            entered.set()
            if proceed.wait(1):
                try:
                    self.bus.recover()
                except RuntimeError as error:
                    callback_errors.append(str(error))
        def stop():
            try:
                self.bus.stop()
            except Exception as error:
                stop_errors.append(error)
        self.bus.on_receive(callback)
        self.bus.start_listening()
        self.device.ep_in.messages.put(rx_message())
        self.assertTrue(entered.wait(1))
        stopper = threading.Thread(target=stop)
        stopper.start()
        self.assertTrue(self.bus._listen_stop.wait(1))
        proceed.set()
        stopper.join(1)
        self.assertFalse(stopper.is_alive())
        self.assertFalse(self.bus._recv_thr.is_alive())
        self.assertEqual(stop_errors, [])
        self.assertEqual(callback_errors, ['receive listener is stopping'])

    def test_listener_recovers_and_can_close_from_callback(self):
        self.start()
        done = threading.Event()
        failures = []
        def callback(frame):
            try:
                self.bus.recover()
                self.bus.close()
            except Exception as error:
                failures.append(error)
            finally:
                done.set()
        self.bus.on_receive(callback)
        self.bus.start_listening()
        thread = self.bus._recv_thr
        self.device.ep_in.messages.put(rx_message())
        self.assertTrue(done.wait(1))
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(failures, [])
        self.assertIsNone(self.bus.dev)

    def test_stop_interrupts_long_direct_receive(self):
        self.start()
        self.device.ep_in.reading.clear()
        received = []
        thread = threading.Thread(target=lambda: received.append(self.bus.receive(30)))
        thread.start()
        self.assertTrue(self.device.ep_in.reading.wait(1))
        self.bus.stop()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(received, [None])

    def test_custom_clock_and_limits_drive_timing(self):
        self.bus._can_clock = 80_000_000
        self.bus.set_bitrate(500_000)
        _, seg1, seg2, sjw, brp = struct.unpack('<5I', self.device.nominal)
        self.assertEqual(80_000_000 / (brp * (1 + seg1 + seg2)), 500_000)
        self.assertLessEqual(sjw, min(seg1, seg2))
        self.bus.check_fd_support()
        self.assertEqual(self.bus._data_limits.seg1_max, 32)
        self.assertEqual(self.bus._data_limits.seg2_max, 16)

    def test_reported_sample_points_use_firmware_clock_and_segment_limits(self):
        self.assertIsNone(self.bus.get_bit_timing())
        self.bus.set_bitrate(1_000_000, sample_point=0.80)
        self.assertEqual(self.bus.get_bit_timing().sample_point, 0.80)
        for target, actual in ((0.75, 0.75), (0.78125, 0.78125),
                               (0.80, 0.8125), (0.84375, 0.84375)):
            with self.subTest(target=target):
                self.bus.set_data_bitrate(5_000_000, sample_point=target)
                timing = self.bus.get_bit_timing(data_phase=True)
                self.assertEqual(timing.bitrate, 5_000_000)
                self.assertEqual(timing.sample_point, actual)
                self.assertEqual(struct.unpack('<5I', self.device.data),
                                 (0, timing.seg1, timing.seg2, timing.sjw, timing.brp))
        self.bus.set_data_bitrate(8_000_000, sample_point=0.80)
        self.assertEqual(self.bus.get_bit_timing(data_phase=True).sample_point, 0.50)
        self.bus.fd_mode = True
        self.bus.start()
        self.bus.stop()
        self.assertIsNone(self.bus.get_bit_timing())
        self.assertIsNone(self.bus.get_bit_timing(data_phase=True))

    def test_open_failure_disposes_device_and_forwards_selector(self):
        self.bus.close()
        self.device.requests.clear()
        backend = object()
        bus = ZDTCanable(serial='abc', port=(2, 3), backend=backend)
        with patch('canable_sdk.driver.usb.core.find', return_value=[self.device]) as find, \
             patch('canable_sdk.driver.usb.util.get_string', return_value='abc'), \
             patch.object(bus, '_setup_usb', side_effect=RuntimeError('setup failed')), \
             patch('canable_sdk.driver.usb.util.dispose_resources') as dispose:
            with self.assertRaisesRegex(RuntimeError, 'setup failed'):
                bus.open()
            find.assert_called_once_with(find_all=True, idVendor=bus.vid, idProduct=bus.pid,
                                         bus=2, address=3, backend=backend)
            dispose.assert_called_once_with(self.device)
            self.assertIsNone(bus.dev)
            self.assertEqual(self.device.requests, [])

    def test_feedback_is_not_cleared_by_another_threads_query(self):
        entered = threading.Event()
        proceed = threading.Event()
        attempted_query = threading.Event()
        errors = []
        original = self.device.ctrl_transfer
        self.device.reject[GS_ReqSetBitTiming] = 50
        def transfer(bm, request, value, index, data, timeout):
            result = original(bm, request, value, index, data, timeout)
            if not bm & 128 and request == GS_ReqSetBitTiming:
                entered.set()
                proceed.wait(1)
            elif bm & 128 and request != ELM_ReqGetLastError:
                self.device.feedback = 2
            return result
        def configure():
            try:
                self.bus.set_bitrate(500_000)
            except CANableCommandError as error:
                errors.append(error.feedback)
        def query():
            attempted_query.set()
            self.bus.get_version()
        with patch.object(self.device, 'ctrl_transfer', side_effect=transfer):
            config_thread = threading.Thread(target=configure)
            config_thread.start()
            self.assertTrue(entered.wait(1))
            query_thread = threading.Thread(target=query)
            query_thread.start()
            self.assertTrue(attempted_query.wait(1))
            proceed.set()
            config_thread.join(1)
            query_thread.join(1)
        self.assertFalse(config_thread.is_alive())
        self.assertFalse(query_thread.is_alive())
        self.assertEqual(errors, [50])


class FrameAndProtocolTests(unittest.TestCase):
    def test_fd_payload_is_zero_padded_for_every_length(self):
        for length in range(65):
            frame = CANFrame(0x123, b'\xAA' * length, fd=True)
            raw = frame.to_elmue_bytes(1)
            expected = CANFrame.dlc_to_len(frame.dlc)
            with self.subTest(length=length):
                self.assertEqual(len(raw), 8 + expected)
                self.assertEqual(raw[8:], b'\xAA' * length + bytes(expected - length))
                self.assertEqual(frame.to_legacy_bytes()[12:12 + expected], raw[8:])

    def test_invalid_transmissions_are_rejected(self):
        for frame in (CANFrame(1, bytes(9)), CANFrame(1, bytes(65), fd=True),
                      CANFrame(0x800), CANFrame(-1), CANFrame(0x20000000, extended=True),
                      CANFrame(1, brs=True), CANFrame(1, fd=True, rtr=True)):
            for serialize in (frame.to_elmue_bytes, frame.to_legacy_bytes):
                with self.subTest(frame=repr(frame), serialize=serialize.__name__):
                    with self.assertRaises(ValueError):
                        serialize()

    def test_passive_flags_are_never_bus_off(self):
        for byte1 in (0x10, 0x20, 0x30):
            frame = _ElmueProtocol().feed(error_message(byte1=byte1))[0]
            self.assertIn('ERROR-PASSIVE', frame._error_info)
            self.assertNotIn('BUS-OFF', frame._error_info)
        self.assertIn('BUS-OFF', _ElmueProtocol().feed(error_message(ERID_Bus_is_off))[0]._error_info)

    def test_short_messages_do_not_destroy_following_frames(self):
        for stamp in (False, True):
            parser = _ElmueProtocol()
            parser.set_timestamp_mode(stamp)
            valid = rx_message(timestamp=7 if stamp else None)
            broken = bytes([2, MSG_RxFrame, 2, MSG_TxEcho, 6, MSG_Error, 0, 0, 0, 0])
            frames = parser.feed(broken + valid)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0].can_id, 0x123)

    def test_normal_stream_with_random_fragmentation(self):
        rng = random.Random(42)
        for stamp in (False, True):
            expected = [bytes([n]) * rng.choice((0, 1, 8, 12, 16, 32, 48, 64)) for n in range(100)]
            stream = b''.join(rx_message(n, data, True, n if stamp else None)
                              for n, data in enumerate(expected))
            for _ in range(20):
                parser = _ElmueProtocol()
                parser.set_timestamp_mode(stamp)
                actual = []
                offset = 0
                while offset < len(stream):
                    count = rng.randint(1, 256)
                    actual.extend(parser.feed(stream[offset:offset + count]))
                    offset += count
                self.assertEqual([(f.can_id, f.data) for f in actual], list(enumerate(expected)))

    def test_large_valid_input_is_parsed_instead_of_discarded(self):
        self.assertEqual(len(_ElmueProtocol().feed(rx_message() * 500)), 500)

    def test_random_invalid_stream_does_not_raise_or_grow_unbounded(self):
        rng = random.Random(7)
        parser = _ElmueProtocol()
        for _ in range(1000):
            parser.feed(bytes(rng.randrange(256) for _ in range(rng.randrange(257))))
            self.assertLess(len(parser._buffer), 128)

    def test_package_cli_entrypoint(self):
        with patch('canable_sdk.cli._cli') as cli:
            runpy.run_module('canable_sdk', run_name='__main__')
        cli.assert_called_once_with()

    def test_markers_are_not_reused_until_echo_and_snapshot_is_immutable(self):
        parser = _ElmueProtocol()
        frame = CANFrame(0, b'123456789', fd=True)
        marker = parser.reserve_tx_frame(frame)
        frame.can_id = 99
        frame.data = b'changed'
        for n in range(1, 255):
            parser.reserve_tx_frame(CANFrame(n))
        with self.assertRaises(RuntimeError):
            parser.reserve_tx_frame(CANFrame(255))
        echo = parser.feed(bytes([3, MSG_TxEcho, marker]))[0]
        self.assertEqual(echo.can_id, 0)
        self.assertEqual(echo.data, b'123456789\x00\x00\x00')
        self.assertEqual(parser.feed(bytes([3, MSG_TxEcho, marker])), [])
        self.assertEqual(parser.reserve_tx_frame(CANFrame(255)), marker)

    def test_legacy_timestamp_is_negotiated_not_inferred_from_padding(self):
        raw = struct.pack('<IIBBBB', ECHO_RxData, 123, 8, 0, 0, 0)
        raw += b'12345678' + bytes([1, 2, 3, 4]) + bytes(52)
        with patch('canable_sdk.frame.time.time', return_value=123456):
            frame = CANFrame.from_legacy_bytes(raw, has_timestamp=False, fd_mode=True)
        self.assertEqual(frame.timestamp, 123456)
        self.assertIsNone(CANFrame.from_legacy_bytes(raw[:64], has_timestamp=False, fd_mode=True))

    def test_zero_hardware_timestamp_stays_zero(self):
        parser = _ElmueProtocol()
        parser.set_timestamp_mode(True)
        self.assertEqual(parser.feed(rx_message(timestamp=0))[0].timestamp, 0)

    def test_custom_timing_and_invalid_inputs(self):
        bus = ZDTCanable()
        for bitrate in (5000, 333333, 1_000_000):
            brp, seg1, seg2, sjw = bus._calc_bitrate_params(bitrate)
            self.assertLess(abs(160_000_000 / (brp * (1 + seg1 + seg2)) - bitrate) / bitrate, 0.01)
            self.assertGreater(1 + seg1 + seg2, 3)
            self.assertLessEqual(sjw, min(seg1, seg2))
        for bitrate, sample in ((0, None), (-1, None), (500000, 0), (500000, 1),
                                (500000, float('nan')), (500000, float('inf'))):
            with self.assertRaises(ValueError):
                bus._calc_bitrate_params(bitrate, sample_point=sample)
        bus._data_limits = TimingLimits(seg1_max=32, seg2_max=16, sjw_max=16, brp_max=32)
        brp, seg1, seg2, _ = bus._calc_bitrate_params(125000, data_phase=True)
        self.assertEqual(160_000_000 / (brp * (1 + seg1 + seg2)), 125000)


class _FakeInterface:
    bInterfaceNumber = 0

    def __init__(self, ep_in, ep_out):
        self._eps = (ep_in, ep_out)

    def __iter__(self):
        return iter(self._eps)


class _FakeConfig:
    def __init__(self, intf):
        self._intf = intf

    def __getitem__(self, key):
        return self._intf

    def __iter__(self):
        return iter((self._intf,))


class _FakeEndpoint:
    def __init__(self, addr, impl):
        self.bEndpointAddress = addr
        self._impl = impl

    def read(self, size, timeout):
        return self._impl.read(size, timeout)

    def write(self, raw, timeout):
        return self._impl.write(raw, timeout)

    def clear_halt(self):
        self._impl.clear_halt()


class _FakeUsbCtx:
    def __init__(self, backend):
        self.backend = backend


class _FakeUsbDevice(FakeDevice):
    """Fake pyusb Device with descriptors, interface claim, and WinUSB-like handle tracking."""

    def __init__(self, *, bus, address, port_numbers, serial,
                 manufacturer='ElmueSoft', product='CANable 2.5',
                 vid=0x1D50, pid=0x606F, backend=None, winusb_state=None):
        super().__init__()
        self.bus = bus
        self.address = address
        self.port_numbers = port_numbers
        self.idVendor = vid
        self.idProduct = pid
        self.iManufacturer = 1
        self.iProduct = 2
        self.iSerialNumber = 3
        self._strings = {1: manufacturer, 2: product, 3: serial}
        self._ctx = _FakeUsbCtx(backend)
        self._ep_in_desc = _FakeEndpoint(0x81, self.ep_in)
        self._ep_out_desc = _FakeEndpoint(0x02, self.ep_out)
        self._cfg = _FakeConfig(_FakeInterface(self._ep_in_desc, self._ep_out_desc))
        self._winusb_state = winusb_state
        self.string_calls = []
        self.disposed = 0
        self.claimed = False
        self.claim_error = None
        self.set_config_calls = 0

    def is_kernel_driver_active(self, intf):
        return False

    def get_active_configuration(self):
        return self._cfg

    def set_configuration(self):
        self.set_config_calls += 1

    def claim_interface(self, intf):
        if self.claim_error is not None:
            raise self.claim_error
        self.claimed = True

    def get_string(self, index):
        self.string_calls.append(index)
        key = (self.bus, self.address)
        if self._winusb_state is not None:
            lock, active = self._winusb_state
            with lock:
                if key in active:
                    raise usb.core.USBError('Access denied (WinUSB exclusive)', backend_error_code=-3)
                active.add(key)
            try:
                import time as _t
                _t.sleep(0.005)
                return self._strings.get(index, '')
            finally:
                with lock:
                    active.discard(key)
        return self._strings.get(index, '')


class MultiDeviceTests(unittest.TestCase):
    def setUp(self):
        import canable_sdk.driver as drv
        self.drv = drv
        self.pause = patch('canable_sdk.driver.time.sleep')
        self.pause.start()
        self.backend = object()
        self.dev_a = _FakeUsbDevice(
            bus=1, address=4, port_numbers=(2, 1), serial='SN-A', backend=self.backend
        )
        self.dev_b = _FakeUsbDevice(
            bus=1, address=5, port_numbers=(1,), serial='SN-B', backend=self.backend
        )
        self.devices = [self.dev_a, self.dev_b]
        self.drv._OPEN_DEVICES.clear()

    def tearDown(self):
        self.pause.stop()
        try:
            self.assertEqual(self.drv._OPEN_DEVICES, {})
        finally:
            self.drv._OPEN_DEVICES.clear()

    def _find(self, find_all=False, idVendor=None, idProduct=None,
              bus=None, address=None, backend=None, **extra):
        matched = []
        for d in self.devices:
            if idVendor is not None and d.idVendor != idVendor:
                continue
            if idProduct is not None and d.idProduct != idProduct:
                continue
            if bus is not None and d.bus != bus:
                continue
            if address is not None and d.address != address:
                continue
            matched.append(d)
        return matched if find_all else (matched[0] if matched else None)

    def _dispose(self, dev):
        dev.disposed += 1
        dev.claimed = False

    def _get_string(self, dev, index):
        return dev.get_string(index)

    def _claim(self, dev, intf):
        dev.claim_interface(intf)

    def _patch_usb(self):
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch('canable_sdk.driver.usb.core.find', side_effect=self._find))
        stack.enter_context(patch('canable_sdk.driver.usb.util.get_string', side_effect=self._get_string))
        stack.enter_context(patch('canable_sdk.driver.usb.util.dispose_resources', side_effect=self._dispose))
        stack.enter_context(patch('canable_sdk.driver.usb.util.claim_interface', side_effect=self._claim))
        return stack

    def test_constructor_validation(self):
        for bad_serial in ('', '   ', 123):
            with self.assertRaises(ValueError):
                ZDTCanable(serial=bad_serial)
        for bad_ports in ((), (0,), (-1,), (True,), '1.2', 1):
            with self.assertRaises(ValueError):
                ZDTCanable(port_numbers=bad_ports)
        for bad_port in ((1,), (1, -1), (True, 2), (1, 2, 3)):
            with self.assertRaises(ValueError):
                ZDTCanable(port=bad_port)

    def test_list_devices_disposes_handles_forwards_filters_and_exposes_metadata(self):
        other = _FakeUsbDevice(
            bus=2, address=9, port_numbers=(3, 2), serial='SN-OTHER',
            vid=0x1234, pid=0x5678, backend=self.backend
        )
        self.devices.append(other)
        with self._patch_usb() as _:
            devs = ZDTCanable.list_devices(backend=self.backend)
            self.assertEqual([d['serial'] for d in devs], ['SN-A', 'SN-B'])
            self.assertEqual(devs[0]['port_numbers'], (2, 1))
            self.assertEqual(devs[1]['port_numbers'], (1,))
            self.assertEqual([d['in_use'] for d in devs], [False, False])
            self.assertEqual(self.dev_a.disposed, 1)
            self.assertEqual(self.dev_b.disposed, 1)
            self.assertEqual(other.disposed, 0)

            custom = ZDTCanable.list_devices(vid=0x1234, pid=0x5678, backend=self.backend)
            self.assertEqual([d['serial'] for d in custom], ['SN-OTHER'])
            self.assertEqual(other.disposed, 1)

        # Even if get_string raises, dispose_resources still runs.
        with self._patch_usb():
            with patch('canable_sdk.driver.usb.util.get_string', side_effect=usb.core.USBError('boom')):
                devs = ZDTCanable.list_devices(backend=self.backend)
            self.assertEqual(len(devs), 2)
            self.assertFalse(devs[0]['strings_ok'])
            self.assertEqual(self.dev_a.disposed, 2)
            self.assertEqual(self.dev_b.disposed, 2)

    def test_list_devices_uses_cached_metadata_without_probing_open_device(self):
        bus_a = ZDTCanable(serial='SN-A', backend=self.backend)
        with self._patch_usb():
            bus_a.open()
            try:
                self.dev_a.string_calls.clear()
                self.dev_b.string_calls.clear()
                devs = ZDTCanable.list_devices(backend=self.backend)
                by_serial = {d['serial']: d for d in devs}
                self.assertTrue(by_serial['SN-A']['in_use'])
                self.assertTrue(by_serial['SN-A']['strings_ok'])
                self.assertFalse(by_serial['SN-B']['in_use'])
                self.assertEqual(self.dev_a.string_calls, [])
                self.assertTrue(self.dev_b.string_calls)
            finally:
                bus_a.close()

    def test_open_by_serial_skips_open_device_and_disposes_non_matches(self):
        bus_a = ZDTCanable(serial='SN-A', backend=self.backend)
        bus_b = ZDTCanable(serial='SN-B', backend=self.backend)
        with self._patch_usb():
            bus_a.open()
            try:
                self.dev_a.string_calls.clear()
                bus_b.open()
                self.assertEqual(self.dev_a.string_calls, [])
                self.assertEqual(bus_b.device_serial, 'SN-B')
                self.assertEqual((bus_b.bus, bus_b.address, bus_b.port_numbers), (1, 5, (1,)))
                # Reverse order: opening SN-A again rejects as already open without probing
                dup = ZDTCanable(serial='SN-A', backend=self.backend)
                with self.assertRaisesRegex(RuntimeError, 'already open'):
                    dup.open()
            finally:
                bus_b.close()
                bus_a.close()

    def test_open_by_port_numbers_and_default_skips_busy(self):
        bus_a = ZDTCanable(port_numbers=(2, 1), backend=self.backend)
        bus_b = ZDTCanable(backend=self.backend)
        with self._patch_usb():
            bus_a.open()
            try:
                self.assertEqual(bus_a.device_serial, 'SN-A')
                # Default selector skips busy dev_a and opens dev_b
                bus_b.open()
                self.assertEqual(bus_b.device_serial, 'SN-B')
                # When both are open, default selector fails cleanly
                bus_c = ZDTCanable(backend=self.backend)
                with self.assertRaisesRegex(RuntimeError, 'already open'):
                    bus_c.open()
                # Also reject duplicate by port and port_numbers without touching running devices
                reqs_a = len(self.dev_a.requests)
                for sel in (dict(port=(1, 4)), dict(port_numbers=(2, 1)), dict(serial='SN-A')):
                    with self.assertRaisesRegex(RuntimeError, 'already open'):
                        ZDTCanable(backend=self.backend, **sel).open()
                self.assertEqual(len(self.dev_a.requests), reqs_a)
            finally:
                bus_b.close()
                bus_a.close()

    def test_claim_interface_failure_sends_no_control_transfers_and_releases_slot(self):
        self.dev_a.claim_error = usb.core.USBError('Resource busy', errno=16)
        bus_a = ZDTCanable(port=(1, 4), backend=self.backend)
        with self._patch_usb():
            with self.assertRaises(usb.core.USBError):
                bus_a.open()
            self.assertEqual(self.dev_a.requests, [])
            self.assertIsNone(bus_a.dev)
            self.assertEqual(self.dev_a.disposed, 1)
            self.assertEqual(self.drv._OPEN_DEVICES, {})
            # Retry succeeds once external holder releases the interface.
            self.dev_a.claim_error = None
            bus_a.open()
            try:
                self.assertTrue(self.dev_a.claimed)
                self.assertEqual(bus_a.set_config_calls if hasattr(bus_a, 'set_config_calls') else self.dev_a.set_config_calls, 0)
            finally:
                bus_a.close()

    def test_concurrent_open_by_serial_dual_io_listener_and_independent_recover(self):
        winusb_state = (threading.Lock(), set())
        self.dev_a._winusb_state = winusb_state
        self.dev_b._winusb_state = winusb_state

        barrier = threading.Barrier(2)
        buses = {}
        errors = []

        def opener(name, serial):
            bus = ZDTCanable(serial=serial, backend=self.backend)
            try:
                barrier.wait(2.0)
                bus.open()
                buses[name] = bus
            except Exception as exc:
                errors.append((name, exc))

        with self._patch_usb():
            t1 = threading.Thread(target=opener, args=('a', 'SN-A'))
            t2 = threading.Thread(target=opener, args=('b', 'SN-B'))
            t1.start(); t2.start()
            t1.join(3.0); t2.join(3.0)
            self.assertEqual(errors, [])
            bus_a, bus_b = buses['a'], buses['b']
            try:
                # Configure A as Classic 500k and B as CAN FD 500k/2M independently
                bus_a.set_bitrate(500_000)
                bus_a.start()
                bus_b.fd_mode = True
                bus_b.set_bitrate(500_000)
                bus_b.set_data_bitrate(2_000_000)
                bus_b.start()

                rx_a, rx_b = [], []
                bus_a.on_receive(rx_a.append)
                bus_b.on_receive(rx_b.append)
                bus_a.start_listening()
                bus_b.start_listening()

                # Send and feed independent RX frames
                bus_a.send(CANFrame(0x101, b'\x01\x02'))
                bus_b.send(CANFrame(0x201, b'\xAA' * 16, fd=True, brs=True))
                self.dev_a.ep_in.messages.put(rx_message(0x111, b'classic!'))
                self.dev_b.ep_in.messages.put(rx_message(0x222, b'F' * 16, fd=True))

                waiter = threading.Event()
                for _ in range(50):
                    if (any(f.can_id == 0x111 for f in rx_a)
                            and any(f.can_id == 0x222 for f in rx_b)):
                        break
                    waiter.wait(0.02)

                # Recover A while B continues operating
                bus_a.recover()
                bus_b.send(CANFrame(0x202, b'\xBB' * 16, fd=True, brs=True))
                self.dev_a.ep_in.messages.put(rx_message(0x112, b'afterrec'))
                self.dev_b.ep_in.messages.put(rx_message(0x223, b'G' * 16, fd=True))

                for _ in range(50):
                    if (any(f.can_id == 0x112 for f in rx_a)
                            and any(f.can_id == 0x223 for f in rx_b)):
                        break
                    waiter.wait(0.02)

                self.assertIn(0x111, [f.can_id for f in rx_a])
                self.assertIn(0x112, [f.can_id for f in rx_a])
                self.assertIn(0x222, [f.can_id for f in rx_b])
                self.assertIn(0x223, [f.can_id for f in rx_b])
                self.assertFalse(any(f.can_id in (0x222, 0x223) for f in rx_a))
                self.assertFalse(any(f.can_id in (0x111, 0x112) for f in rx_b))
            finally:
                bus_a.close()
                bus_b.close()

    def test_warm_default_backend_is_serialized_on_concurrent_open(self):
        overlap = []
        active = {'count': 0}
        guard = threading.Lock()
        calls = {'count': 0}
        fake_backend = self.backend

        def slow_get_backend():
            with guard:
                calls['count'] += 1
                active['count'] += 1
                if active['count'] > 1:
                    overlap.append(active['count'])
            import time as _t
            _t.sleep(0.02)
            with guard:
                active['count'] -= 1
            return fake_backend

        self.drv._BACKEND_WARMED = False
        barrier = threading.Barrier(2)
        errors = []

        def opener(serial):
            bus = ZDTCanable(serial=serial)
            try:
                barrier.wait(2.0)
                bus.open()
                bus.close()
            except Exception as exc:
                errors.append(exc)

        with self._patch_usb(), patch('usb.backend.libusb1.get_backend', side_effect=slow_get_backend):
            t1 = threading.Thread(target=opener, args=('SN-A',))
            t2 = threading.Thread(target=opener, args=('SN-B',))
            t1.start(); t2.start()
            t1.join(3.0); t2.join(3.0)
        self.assertEqual(errors, [])
        self.assertEqual(overlap, [])
        self.assertEqual(calls['count'], 1)

    def test_cli_list_and_device_selection(self):
        from canable_sdk import cli
        sample = [
            {'manufacturer': 'ElmueSoft', 'product': 'CANable', 'serial': 'SN-A',
             'bus': 1, 'address': 4, 'port_numbers': (2, 1), 'in_use': False},
            {'manufacturer': 'ElmueSoft', 'product': 'CANable', 'serial': 'SN-B',
             'bus': 1, 'address': 5, 'port_numbers': (1,), 'in_use': True},
        ]
        with patch('canable_sdk.cli.ZDTCanable.list_devices', return_value=sample), \
             patch('canable_sdk.cli.ZDTCanable') as cls, \
             patch('builtins.print'):
            cls.list_devices.return_value = sample
            cli._cli(['--list'])
            cls.assert_not_called()

        for argv, expected in (
            (['--serial', 'SN-B'], dict(serial='SN-B')),
            (['--port', '1:5'], dict(port=(1, 5))),
            (['--index', '0'], dict(port=(1, 4), serial='SN-A')),
        ):
            with self.subTest(argv=argv), \
                 patch('canable_sdk.cli.ZDTCanable') as cls, \
                 patch('builtins.print'):
                cls.list_devices.return_value = sample
                inst = cls.return_value.__enter__.return_value
                inst.receive.side_effect = KeyboardInterrupt
                inst._device_tag.return_value = 'tag'
                cli._cli(argv)
                cls.assert_called_once_with(**expected)


class BusErrorMetadataTests(unittest.TestCase):
    def test_clear_tx_echo_markers_returns_count_and_allows_reuse(self):
        parser = _ElmueProtocol()
        bus = ZDTCanable()
        bus._parser = parser
        self.assertEqual(bus.clear_tx_echo_markers(), 0)
        for n in range(10):
            parser.reserve_tx_frame(CANFrame(n))
        self.assertEqual(bus.clear_tx_echo_markers(), 10)
        self.assertEqual(bus.clear_tx_echo_markers(), 0)
        # All 255 markers are available again.
        self.assertEqual(len([parser.reserve_tx_frame(CANFrame(n)) for n in range(255)]), 255)
        bus._parser = None
        self.assertEqual(bus.clear_tx_echo_markers(), 0)

    def test_elmue_error_populates_detail_and_dedupes_tx_timeout(self):
        from canable_sdk.constants import (
            APP_CanTxOverflow, APP_CanTxTimeout, ER1_Tx_Passive_status_reached,
            ER2_Unable_to_send_recessive_bit, ERID_Tx_Timeout,
        )
        parser = _ElmueProtocol()
        err_data = bytes([0, ER1_Tx_Passive_status_reached, ER2_Unable_to_send_recessive_bit,
                          0, 0, APP_CanTxTimeout | APP_CanTxOverflow, 128, 3])
        msg = struct.pack('<BBI', 14, MSG_Error, ERID_Tx_Timeout) + err_data
        frame = parser.feed(msg)[0]
        self.assertTrue(frame.is_error)
        self.assertEqual(frame._error_info.split().count('TX-TIMEOUT'), 1)
        self.assertIn('TX-OVERFLOW', frame._error_info)
        self.assertIn('TX-PASSIVE', frame._error_info)
        self.assertIn('VIOLATION:NO-RECESSIVE', frame._error_info)
        self.assertEqual(frame._error_detail, {
            'err_id': ERID_Tx_Timeout,
            'bus_flags': ER1_Tx_Passive_status_reached,
            'proto_flags': ER2_Unable_to_send_recessive_bit,
            'location': 0,
            'transceiver': 0,
            'app_flags': APP_CanTxTimeout | APP_CanTxOverflow,
            'tec': 128,
            'rec': 3,
        })

    def test_legacy_elmuesoft_error_decodes_app_flags_and_counters(self):
        from canable_sdk.constants import (
            APP_CanTxFail, APP_CanTxTimeout, CAN_ID_Error,
            ER1_Tx_Passive_status_reached, ER2_Bit_stuffing_error,
            ERID_Controller_problem, ERID_Protocol_violation, ERID_Tx_Timeout,
        )
        can_id = CAN_ID_Error | ERID_Tx_Timeout | ERID_Controller_problem | ERID_Protocol_violation
        data = bytes([0, ER1_Tx_Passive_status_reached, ER2_Bit_stuffing_error,
                      0, 0, APP_CanTxTimeout | APP_CanTxFail, 140, 12])
        raw = struct.pack('<IIBBBB', ECHO_RxData, can_id, 8, 0, 0, 0) + data
        frame = CANFrame.from_legacy_bytes(raw, has_timestamp=False, fd_mode=False)
        self.assertIsNotNone(frame)
        self.assertTrue(frame.is_error)
        self.assertEqual(frame._error_info.split().count('TX-TIMEOUT'), 1)
        self.assertIn('TX-FAIL', frame._error_info)
        self.assertIn('TX-PASSIVE', frame._error_info)
        self.assertIn('VIOLATION:BIT-STUFF', frame._error_info)
        self.assertIn('TEC=140 REC=12', frame._error_info)
        self.assertEqual(frame._error_detail['tec'], 140)
        self.assertEqual(frame._error_detail['rec'], 12)
        self.assertEqual(frame._error_detail['app_flags'], APP_CanTxTimeout | APP_CanTxFail)

    def test_stale_tx_markers_are_reclaimed_automatically(self):
        from canable_sdk.protocol import STALE_TX_MARKER_AGE_S, TxEchoExhaustedError
        now = 100.0
        with patch('canable_sdk.protocol.time.monotonic', side_effect=lambda: now):
            parser = _ElmueProtocol()
            for n in range(255):
                parser.reserve_tx_frame(CANFrame(n))
            with self.assertRaises(TxEchoExhaustedError):
                parser.reserve_tx_frame(CANFrame(999))
            # After STALE_TX_MARKER_AGE_S elapses, reserve_tx_frame reclaims them
            now += STALE_TX_MARKER_AGE_S + 0.1
            reclaimed_marker = parser.reserve_tx_frame(CANFrame(999))
            self.assertTrue(1 <= reclaimed_marker <= 255)
            self.assertEqual(len(parser._tx_frames), 1)

    def test_rx_pipe_stall_clears_halt_and_recovers(self):
        from unittest.mock import Mock
        import usb.core
        bus = ZDTCanable()
        bus._parser = _ElmueProtocol()
        bus._parser._buffer.extend(b'\x01\x02\x03')
        ep = _FakeEndpoint(0x81, Mock())
        ep._impl.read.side_effect = usb.core.USBError('pipe', errno=32)
        bus.ep_in = ep
        self.assertIsNone(bus._read_usb(256, 0.01))
        ep._impl.clear_halt.assert_called_once()
        self.assertEqual(bytes(bus._parser._buffer), b'')

        # If clear_halt itself fails (dead/unplugged device), propagate the error
        ep._impl.clear_halt.side_effect = usb.core.USBError('gone', error_code=-4)
        with self.assertRaises(usb.core.USBError):
            bus._read_usb(256, 0.01)


if __name__ == '__main__':
    unittest.main()
