"""Worker error logging with simulated USB failures and recovery."""

import logging
import unittest
from unittest.mock import Mock, patch

from usb.core import USBError

from canable_sdk import CANFrame, TxEchoExhaustedError
from cangui.i18n import _
from cangui.worker import CANWorker, MAX_TX_PENDING, TX_BATCH_SIZE


class WorkerLoggingTests(unittest.TestCase):
    def setUp(self):
        self.worker = CANWorker()
        self.worker._running = True
        self.worker._bus = Mock()
        self.errors = []
        self.worker.error.connect(self.errors.append)
        self.clock = self.enterContext(patch('cangui.worker.time'))
        self.now = 0.0
        self.clock.monotonic.side_effect = lambda: self.now
        self.clock.time.side_effect = lambda: self.now

    def _run_rx(self, results):
        events = iter(results)

        def receive(timeout):
            event = next(events, None)
            if event is None:
                self.worker._running = False
                return None
            self.now, outcome = event
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        bus = self.worker._bus
        bus.receive.side_effect = receive
        with self.assertLogs('cangui.worker', level='INFO') as logs:
            self.worker.run()
        bus.close.assert_called_once()
        return logs.records

    def test_connection_reads_and_emits_selected_adapter_details(self):
        for device, selector in (({"bus": 1, "address": 3, "serial": "B"}, {"port": (1, 3)}),
                                 ({"serial": "B"}, {"serial": "B"})):
            with self.subTest(selector=selector), patch('cangui.worker.ZDTCanable') as driver:
                worker = CANWorker(device=device)
                updates = []
                worker.device_details.connect(lambda version, board: updates.append((version, board)))
                bus = driver.return_value
                bus.get_version.return_value = '25.10.23 (fw=0x00251023, hw=0x00000200)'
                bus.get_board_info.return_value = None
                bus.read_error_register.return_value = None
                worker.connect()
                driver.assert_called_once_with(**selector)
                bus.start.assert_called_once()
                self.assertEqual(updates, [(bus.get_version.return_value, None)])

    def test_short_cyclic_period_keeps_reads_short_until_activity_expires(self):
        self.worker._connected = True
        bus = self.worker._bus
        timeouts = []

        def receive(timeout):
            timeouts.append(timeout)
            self.now += 0.06
            if len(timeouts) == 3:
                self.worker._running = False
            return None

        bus.receive.side_effect = receive
        frame = CANFrame(1, b'\x01')
        self.worker.send_latest(frame, 0.1, interval_ms=1)
        self.worker.send_latest(frame, 0.1, interval_ms=1)
        self.worker.run()
        self.assertEqual(timeouts, [0.001, 0.001, 0.01])
        bus.send.assert_called_once()

    def test_continuous_rx_failures_disconnect_and_stop_polling(self):
        states = []
        self.worker.state_changed.connect(lambda *args: states.append(args))
        bus = self.worker._bus
        logs = self._run_rx((i / 10, USBError('Input/Output Error', errno=5)) for i in range(100))
        warnings = [item.getMessage() for item in logs if item.levelno == logging.WARNING]
        self.assertEqual(warnings, ['RX 失败: [Errno 5] Input/Output Error'])
        self.assertEqual(len(self.errors), 1)
        self.assertEqual(bus.receive.call_count, 21)
        self.assertEqual(states, [(False, _('Error.USBReceiveUnavailable'))])

    def test_device_removed_disconnects_on_first_read_error(self):
        states = []
        self.worker.state_changed.connect(lambda *args: states.append(args))
        bus = self.worker._bus
        self._run_rx([(0, USBError('device disconnected', error_code=-4))])
        bus.receive.assert_called_once()
        self.assertEqual(states, [(False, _('Error.USBDeviceLost'))])

    def test_echo_exhaustion_ends_connection_and_discards_pending_tx(self):
        self.worker._connected = True
        self.worker.send(CANFrame(0x111))
        self.worker.send(CANFrame(0x112))
        self.worker.send_latest(CANFrame(0x113), 0.1)
        states = []
        self.worker.state_changed.connect(lambda *args: states.append(args))
        bus = self.worker._bus
        bus.send.side_effect = TxEchoExhaustedError("all markers are in use")
        with self.assertLogs('cangui.worker', level='WARNING'):
            self.worker.run()
        bus.send.assert_called_once()
        bus.receive.assert_not_called()
        bus.close.assert_called_once()
        self.assertEqual(states, [(False, _('Error.TxEchoExhausted'))])
        self.assertFalse(self.worker._send_queue)
        self.assertFalse(self.worker._latest_frames)

    def test_tx_burst_is_bounded_and_yields_to_rx(self):
        self.worker._connected = True
        with self.assertLogs('cangui.worker', level='WARNING') as logs:
            for can_id in range(MAX_TX_PENDING + 2):
                self.worker.send(CANFrame(can_id))
        self.assertEqual(len(logs.records), 1)
        bus = self.worker._bus

        def receive(timeout):
            self.assertEqual(bus.send.call_count, TX_BATCH_SIZE)
            self.worker.request_stop()
            return None

        bus.receive.side_effect = receive
        self.worker.run()
        bus.receive.assert_called_once()
        self.assertEqual([call.args[0].can_id for call in bus.send.call_args_list],
                         list(range(TX_BATCH_SIZE)))

    def test_transient_success_does_not_log_but_recovery_rearms_warning(self):
        def failure():
            return USBError('Input/Output Error', errno=5)

        logs = self._run_rx([(0, failure()), (0.1, failure()), (0.2, None),
                             (0.25, failure()), (1.3, None), (1.4, failure())])
        self.assertEqual([item.levelname for item in logs], ['WARNING', 'INFO', 'WARNING'])
        self.assertEqual(logs[1].getMessage(), 'RX 恢复（已省略 2 条后续错误）')
        self.assertEqual(len(self.errors), 2)

    def test_tx_errors_are_coalesced_across_can_ids_and_rate_limited(self):
        with self.assertLogs('cangui.worker', level='INFO') as logs:
            for now, can_id, error in (
                (0, 1, USBError('Input/Output Error', errno=5)),
                (0.1, 2, USBError('Input/Output Error', errno=5)),
                (0.2, 2, RuntimeError('CAN not started')),
                (2.1, 2, RuntimeError('CAN not started')),
                (2.2, 3, RuntimeError('CAN not started')),
                (3.5, 4, None),
            ):
                self.now = now
                self.worker._bus.send.side_effect = error
                self.worker._transmit(CANFrame(can_id))

        self.assertEqual([item.getMessage() for item in logs.records], [
            'TX ID 0x1 失败: [Errno 5] Input/Output Error',
            'TX ID 0x2 失败: CAN not started（已省略 2 条后续错误）',
            'TX 恢复（已省略 1 条后续错误）',
        ])
        self.assertEqual(len(self.errors), 2)
        self.assertEqual([frame.can_id for frame in self.worker.take_batch()], [4])
