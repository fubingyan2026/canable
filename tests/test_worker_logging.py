"""Worker error logging with simulated USB failures and recovery."""

import logging
import unittest
from unittest.mock import Mock, patch

from usb.core import USBError

from canable_sdk import CANFrame
from cangui.worker import CANWorker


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

    def test_device_loss_reports_one_warning_until_disconnect(self):
        logs = self._run_rx((i / 10, USBError('Input/Output Error', errno=5)) for i in range(100))
        warnings = [item.getMessage() for item in logs if item.levelno == logging.WARNING]
        self.assertEqual(warnings, ['RX 失败: [Errno 5] Input/Output Error'])
        self.assertEqual(len(self.errors), 1)
        self.assertIn('RX 结束（已省略 99 条后续错误）', [item.getMessage() for item in logs])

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
