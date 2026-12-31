"""Worker error logging with simulated USB failures and recovery."""

import logging
import unittest
from unittest.mock import Mock, patch

from usb.core import USBError

from canable_sdk import CANFrame, TxEchoExhaustedError
from canable_sdk.constants import (
    APP_CanRxFail, APP_CanTxFail, APP_CanTxOverflow,
    APP_CanTxTimeout, APP_UsbInOverflow,
    ER1_Bus_is_back_active, ER1_Tx_Passive_status_reached,
    ER2_Bit_stuffing_error, ER2_Frame_format_error,
    ER2_Unable_to_send_dominant_bit, ER2_Unable_to_send_recessive_bit,
    ERID_Bus_is_off, ERID_CRC_Error, ERID_No_ACK_received,
)
from cangui.can_errors import diagnose_error_frame
from cangui.i18n import _, get_language, set_language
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

    def test_echo_exhaustion_keeps_connection_and_clears_markers_and_queue(self):
        self.worker._connected = True
        self.worker.send(CANFrame(0x111))
        self.worker.send(CANFrame(0x112))
        self.worker.send_latest(CANFrame(0x113), 0.1)
        states = []
        bus_errors = []
        self.worker.state_changed.connect(lambda *args: states.append(args))
        self.worker.bus_error.connect(lambda *args: bus_errors.append(args))
        bus = self.worker._bus
        bus.clear_tx_echo_markers.return_value = 255
        bus.send.side_effect = TxEchoExhaustedError("all markers are in use")

        def receive(timeout):
            self.assertTrue(self.worker._connected)
            self.assertTrue(self.worker._running)
            self.worker.request_stop()
            return None

        bus.receive.side_effect = receive
        with self.assertLogs('cangui.worker', level='WARNING'):
            self.worker.run()
        bus.send.assert_called_once()
        bus.clear_tx_echo_markers.assert_called_once()
        bus.receive.assert_called_once()
        bus.close.assert_called_once()
        self.assertEqual(states, [(False, _('Status.Disconnected'))])
        self.assertFalse(self.worker._send_queue)
        self.assertFalse(self.worker._latest_frames)
        self.assertEqual(len(bus_errors), 1)
        self.assertEqual(bus_errors[0][0], 'error')
        self.assertIn(_('BusErr.TxEchoReset'), bus_errors[0][1])
        batch = self.worker.take_batch()
        self.assertEqual(len(batch), 1)
        self.assertTrue(batch[0].is_error)
        self.assertIn('255', batch[0]._error_info)

    def test_all_firmware_bus_errors_never_disconnect_and_diagnose(self):
        cases = [
            ('NO-ACK', dict(err_id=ERID_No_ACK_received), 'warning', 'BusErr.NoAck', False),
            ('BUS-OFF', dict(err_id=ERID_Bus_is_off, tec=255), 'error', 'BusErr.BusOff', True),
            ('TX-TIMEOUT', dict(app_flags=APP_CanTxTimeout, tec=128), 'error', 'BusErr.TxTimeout', True),
            ('TX-OVERFLOW', dict(app_flags=APP_CanTxOverflow), 'error', 'BusErr.TxOverflow', True),
            ('USB-OVERFLOW', dict(app_flags=APP_UsbInOverflow), 'error', 'BusErr.UsbInOverflow', True),
            ('TX-FAIL', dict(app_flags=APP_CanTxFail), 'error', 'BusErr.TxFail', True),
            ('RX-FAIL', dict(app_flags=APP_CanRxFail), 'error', 'BusErr.RxFail', False),
            ('VIOLATION:NO-RECESSIVE', dict(proto_flags=ER2_Unable_to_send_recessive_bit), 'warning', 'BusErr.Bit1', False),
            ('VIOLATION:NO-DOMINANT', dict(proto_flags=ER2_Unable_to_send_dominant_bit), 'warning', 'BusErr.Bit0', False),
            ('VIOLATION:BIT-STUFF', dict(proto_flags=ER2_Bit_stuffing_error), 'warning', 'BusErr.BitStuff', False),
            ('VIOLATION:FRAME-FORMAT', dict(proto_flags=ER2_Frame_format_error), 'warning', 'BusErr.Form', False),
            ('CRC-ERR', dict(err_id=ERID_CRC_Error), 'warning', 'BusErr.Crc', False),
            ('ERROR-PASSIVE TX-PASSIVE', dict(bus_flags=ER1_Tx_Passive_status_reached, tec=128), 'warning', 'BusErr.TxPassive', False),
        ]
        prev_lang = get_language()
        try:
            for lang in ('zh', 'en'):
                set_language(lang)
                for raw, detail, expected_sev, key, should_clear in cases:
                    with self.subTest(lang=lang, raw=raw):
                        worker = CANWorker()
                        worker._running = True
                        worker._connected = True
                        bus = Mock()
                        bus._protocol = 'elmue'
                        bus.clear_tx_echo_markers.return_value = 3
                        worker._bus = bus
                        bus_errors = []
                        worker.bus_error.connect(lambda *args: bus_errors.append(args))
                        err_frame = CANFrame(
                            can_id=0,
                            _error_info=raw,
                            _error_detail={
                                'err_id': detail.get('err_id', 0),
                                'bus_flags': detail.get('bus_flags', 0),
                                'proto_flags': detail.get('proto_flags', 0),
                                'location': 0,
                                'transceiver': 0,
                                'app_flags': detail.get('app_flags', 0),
                                'tec': detail.get('tec', 0),
                                'rec': detail.get('rec', 0),
                            },
                        )
                        events = iter([(0.1, err_frame)])

                        def receive(timeout):
                            item = next(events, None)
                            if item is None:
                                self.assertTrue(worker._running)
                                self.assertTrue(worker._connected)
                                worker.request_stop()
                                return None
                            self.now, fr = item
                            return fr

                        bus.receive.side_effect = receive
                        worker.run()
                        self.assertEqual(len(bus_errors), 1)
                        self.assertEqual(bus_errors[0][0], expected_sev)
                        self.assertIn(_(key), bus_errors[0][1])
                        self.assertEqual(bus.clear_tx_echo_markers.called, should_clear)
                        bus.recover.assert_not_called()
                        trace = worker.take_batch()
                        self.assertEqual(len(trace), 1)
                        self.assertTrue(trace[0].is_error)
        finally:
            set_language(prev_lang)

    def test_elmue_repeated_bus_off_does_not_call_recover_and_back_active_clears(self):
        self.worker._connected = True
        bus = self.worker._bus
        bus._protocol = 'elmue'
        bus.clear_tx_echo_markers.return_value = 1
        bus_errors = []
        self.worker.bus_error.connect(lambda *args: bus_errors.append(args))
        events = []
        for i in range(12):
            events.append((
                2.5 + i * 0.05,
                CANFrame(can_id=0, _error_info='BUS-OFF TEC=255 REC=0',
                         _error_detail={'err_id': ERID_Bus_is_off, 'tec': 255}),
            ))
        events.append((
            3.3,
            CANFrame(can_id=0, _error_info='BACK-ACTIVE',
                     _error_detail={'bus_flags': ER1_Bus_is_back_active}),
        ))
        self._run_rx(events)
        bus.recover.assert_not_called()
        self.assertEqual(bus_errors[-1][0], 'ok')
        self.assertIn(_('BusErr.BackActive'), bus_errors[-1][1])
        self.assertFalse(self.worker._bus_error_active)

    def test_healthy_traffic_clears_active_bus_error_after_grace(self):
        self.worker._connected = True
        self.worker._bus._protocol = 'elmue'
        bus_errors = []
        self.worker.bus_error.connect(lambda *args: bus_errors.append(args))
        err_frame = CANFrame(can_id=0, _error_info='NO-ACK TEC=128 REC=0',
                             _error_detail={'err_id': ERID_No_ACK_received, 'tec': 128})
        ok_early = CANFrame(can_id=0x123, data=b'\x01')
        ok_late = CANFrame(can_id=0x123, data=b'\x02')
        self._run_rx([(2.5, err_frame), (3.5, ok_early), (4.1, ok_late)])
        self.assertEqual(len(bus_errors), 2)
        self.assertEqual(bus_errors[-1], ('ok', '', ''))
        self.assertFalse(self.worker._bus_error_active)

    def test_trace_key_for_error_frames_and_tooltip(self):
        from cangui.trace import TraceModel
        model = TraceModel()
        diag = diagnose_error_frame(CANFrame(can_id=0, _error_info='NO-ACK TEC=8 REC=0'))
        fr = CANFrame(can_id=0, _error_info=diag.detail)
        model.add_frame(fr)
        self.assertEqual(model._frame_key(fr), (-1, False))
        self.assertEqual(model.data(model.index(0, 6), 3), diag.detail)

    def test_error_stats_aggregate_tx_rx_bus_and_reset(self):
        self.worker._connected = True
        self.worker._bus._protocol = 'elmue'
        self.worker._bus.clear_tx_echo_markers.return_value = 5
        snapshots = []
        self.worker.error_stats.connect(snapshots.append)

        # Queue full drops count every rejected frame into tx_fail
        for can_id in range(MAX_TX_PENDING + 3):
            self.worker.send(CANFrame(can_id))
        self.assertEqual(self.worker._err_stats['tx_fail'], 3)

        # Direct TX failure & RX failure
        self.worker._handle_io_failure('TX', USBError('TX pipe', errno=5), can_id=1)
        self.worker._handle_io_failure('TX', TxEchoExhaustedError('exhausted'), can_id=2)
        self.worker._handle_io_failure('RX', USBError('RX glitch', errno=5))
        self.assertEqual(self.worker._err_stats['tx_fail'], 5)
        self.assertEqual(self.worker._err_stats['rx_fail'], 1)

        # Firmware error frames in run loop (tx timeout -> tx_fail, usb overflow -> rx_fail,
        # NO-ACK -> bus_err, counter-only -> ignored)
        events = [
            (2.5, CANFrame(0, _error_info='TX-TIMEOUT TEC=128 REC=0',
                           _error_detail={'app_flags': APP_CanTxTimeout, 'tec': 128})),
            (2.6, CANFrame(0, _error_info='USB-OVERFLOW',
                           _error_detail={'app_flags': APP_UsbInOverflow})),
            (2.7, CANFrame(0, _error_info='NO-ACK TEC=8 REC=0',
                           _error_detail={'err_id': ERID_No_ACK_received, 'tec': 8})),
            (2.8, CANFrame(0, _error_info='TEC=4 REC=0',
                           _error_detail={'tec': 4})),
        ]
        self._run_rx(events)
        final = snapshots[-1]
        self.assertEqual(final['tx_fail'], 6)
        self.assertEqual(final['rx_fail'], 2)
        self.assertEqual(final['bus_err'], 1)
        self.assertEqual(final['total'], 9)

        # Reset zeroes everything and emits zeroed snapshot
        self.worker.reset_error_stats()
        self.assertEqual(snapshots[-1]['total'], 0)
        self.assertEqual(snapshots[-1]['by_reason'], {})

    def test_main_window_error_stat_label_updates_and_resets_on_double_click(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication
        from cangui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        with patch.object(MainWindow, '_scan_devices'), patch.object(MainWindow, '_restore_settings'):
            win = MainWindow()
        try:
            self.assertEqual(win.error_stat_label.property('level'), 'none')
            self.assertIn('0', win.error_stat_label.text())

            win._on_error_stats({
                'total': 5, 'tx_fail': 2, 'rx_fail': 1, 'bus_err': 2,
                'by_reason': {'NO-ACK': 2, 'TX timeout': 2, 'RX read failed': 1},
                'last_error': 'TX timeout',
            })
            self.assertEqual(win.error_stat_label.property('level'), 'error')
            self.assertIn('5', win.error_stat_label.text())
            self.assertIn('NO-ACK: 2', win.error_stat_label.toolTip())

            # Double-click resets statistics
            ev = QMouseEvent(
                QEvent.Type.MouseButtonDblClick,
                QPointF(2, 2), QPointF(2, 2),
                Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(win.error_stat_label, ev)
            app.processEvents()
            self.assertEqual(win.error_stat_label.property('level'), 'none')
            self.assertIn('0', win.error_stat_label.text())
        finally:
            win._batch_timer.stop()
            win.close()
            win.deleteLater()

    def test_send_latest_coalesces_by_slot_key(self):
        self.worker._connected = True
        bus = self.worker._bus
        timeouts = []

        def receive(timeout):
            timeouts.append(timeout)
            self.worker._running = False
            return None

        bus.receive.side_effect = receive
        self.worker.send_latest(CANFrame(0x111, b'\x01'), 0.1, interval_ms=5, slot_key=('juxie_mit', 1))
        self.worker.send_latest(CANFrame(0x111, b'\x02'), 0.1, interval_ms=5, slot_key=('juxie_mit', 1))
        self.worker.run()
        self.assertEqual(timeouts, [0.001])
        bus.send.assert_called_once()
        self.assertEqual(bus.send.call_args.args[0].data, b'\x02')

    def test_trace_collapsed_fast_path_preserves_counts_and_view(self):
        from cangui.trace import TraceModel
        model = TraceModel(max_rows=4)
        model.set_collapse_mode(True)
        resets = []
        changes = []
        model.modelReset.connect(lambda: resets.append(1))
        model.dataChanged.connect(lambda tl, br, *_: changes.append((tl.row(), br.row())))

        # Initial fill triggers reset (new IDs)
        model.add_frames([CANFrame(1, b'\x01', timestamp=1.0), CANFrame(2, b'\x02', timestamp=1.0)])
        self.assertEqual(len(resets), 1)

        # Steady-state updates over max_rows use fast path (no reset, counts keep rising!)
        for step in range(5):
            model.add_frames([
                CANFrame(1, bytes([step]), timestamp=2.0 + step),
                CANFrame(2, bytes([step]), timestamp=2.0 + step),
            ])
        self.assertEqual(len(resets), 1)
        self.assertEqual(len(changes), 5)
        self.assertEqual(model._counts[(1, False)], 6)
        self.assertEqual(model._counts[(2, False)], 6)
        self.assertEqual(model.rowCount(), 2)

        # New unseen ID triggers slow path reset cleanly
        model.add_frames([CANFrame(3, b'\x09', timestamp=10.0)])
        self.assertEqual(len(resets), 2)
        self.assertEqual(model.rowCount(), 3)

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
