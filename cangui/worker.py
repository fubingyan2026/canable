"""CAN I/O 工作线程。

把 canable_sdk.ZDTCanable 封装进 QThread，
通过 Qt 信号把帧、状态、错误安全地抛到主线程。
"""
from __future__ import annotations

import errno
import logging
import time
from collections import deque
from dataclasses import dataclass, replace
from itertools import islice
from typing import List, Optional

from PySide6.QtCore import Signal, QMutex, QMutexLocker, QObject, Slot
from usb.core import USBError

from .can_errors import (
    CANBusDiagnostic,
    diagnose_error_frame,
    format_tx_echo_exhausted_diag,
)
from .i18n import _

from canable_sdk import ZDTCanable, CANFrame, TxEchoExhaustedError

logger = logging.getLogger("cangui.worker")
IO_ERROR_REPORT_INTERVAL = 2.0
IO_RECOVERY_GRACE = 1.0
RX_TIMEOUT = 0.010
FAST_RX_TIMEOUT = 0.001
MAX_TX_PENDING = 256
TX_BATCH_SIZE = 16
TX_TIMEOUT_MS = 100
RX_FAILURE_TIMEOUT = 2.0


@dataclass
class _IOFailure:
    signature: tuple[type[Exception], str]
    last_report: float
    last_failure: float
    suppressed: int = 0


# --------------------------------------------------------------------------- #
#  过滤规则
# --------------------------------------------------------------------------- #
class CANFilter:
    """ID 区间过滤。pass_discard=True 表示丢弃区间内，否则仅放行区间内。"""
    def __init__(self,
                 can_id_min: int = 0,
                 can_id_max: int = 0x7FF,
                 extended: bool = False,
                 pass_discard: bool = True):
        self.can_id_min = can_id_min
        self.can_id_max = can_id_max
        self.extended   = extended
        self.pass_discard = pass_discard  # True=丢弃, False=放行

    def matches(self, frame: CANFrame) -> bool:
        if self.extended != frame.extended:
            return False
        return self.can_id_min <= frame.can_id <= self.can_id_max


# --------------------------------------------------------------------------- #
#  Worker
# --------------------------------------------------------------------------- #
class CANWorker(QObject):
    """运行在子线程内的 CAN 控制器。"""

    # ---- 信号 ---- #
    state_changed = Signal(bool, str)      # connected, message
    timing_configured = Signal(object, object)  # nominal and data-phase BitTiming
    device_details = Signal(str, object)   # firmware version and optional board info
    error         = Signal(str)
    bus_error     = Signal(str, str, str)  # severity, summary, detail
    bus_stats     = Signal(float, int)     # load%, fps
    error_stats   = Signal(object)         # {"total", "tx_fail", "rx_fail", "bus_err", "by_reason", "last_error"}
    noack_warning = Signal(str)            # NO-ACK 提示

    def __init__(self, parent: Optional[QObject] = None, *, device: Optional[dict] = None):
        super().__init__(parent)
        self._device_selector = {}
        if device is not None:
            port = (device.get("bus"), device.get("address"))
            if all(isinstance(part, int) and part >= 0 for part in port):
                self._device_selector["port"] = port
            elif device.get("serial"):
                self._device_selector["serial"] = device["serial"]
        self._bus: Optional[ZDTCanable] = None
        self._connected = False
        self._running   = False
        self._stop_requested = False
        self._disconnect_reason = ""
        self._mutex     = QMutex()
        self._filters: List[CANFilter] = []
        self.bitrate = 500_000
        self.fd_mode = False
        self.data_bitrate: Optional[int] = None
        self.sample_point: Optional[float] = None
        self.data_sample_point: Optional[float] = None
        self._last_error_notify = 0.0    # 上次错误帧通知时间
        self._last_noack_notify = 0.0    # 上次 NO-ACK 通知时间
        self._error_count = 0            # 连续 BUS-OFF 计数
        self._last_error_time = 0.0      # 上次 BUS-OFF 时间
        self._last_bus_diag: Optional[CANBusDiagnostic] = None
        self._bus_error_active = False
        self._last_error_frame_ts = 0.0
        self._last_bus_err_sig: Optional[tuple[str, str]] = None
        self._last_bus_err_emit = 0.0
        self._last_trace_err_sig: Optional[str] = None
        self._last_trace_err_ts = 0.0
        self._err_stats_mutex = QMutex()
        self._err_stats = {"total": 0, "tx_fail": 0, "rx_fail": 0, "bus_err": 0}
        self._err_reasons: dict[str, int] = {}
        self._last_err_text = ""
        self._err_stats_dirty = False
        self._last_err_stats_emit = 0.0
        self._io_failures: dict[str, _IOFailure] = {}
        self._frame_buffer = deque(maxlen=10000)
        self._buffer_mutex = QMutex()
        self._last_dropped = 0      # 上次 take_batch 因上限丢弃的帧数
        # 发送队列：主线程放入，子线程在 run() 中取出执行
        self._send_queue: deque = deque()
        self._send_queue_full = False
        self._latest_frames: dict[object, tuple[CANFrame, float]] = {}
        self._fast_rx_until = 0.0
        self._send_mutex = QMutex()
        # 升级任务：插件设置，worker 线程在 run() 循环中取出执行
        self._upgrade_task: Optional[object] = None
        self._upgrade_task_mutex = QMutex()

    # ---------- 过滤 ---------- #
    def set_filters(self, filters: List[CANFilter]):
        with QMutexLocker(self._mutex):
            self._filters = list(filters)

    def _pass(self, frame: CANFrame) -> bool:
        """返回 True 表示接收。错误帧始终放行。

        读取 _filters 引用不加锁：set_filters() 是整体替换列表，引用读取在
        GIL 下原子，省掉每帧一次的互斥锁。
        """
        if frame.is_error:
            return True
        filters = self._filters
        if not filters:
            return True
        for f in filters:
            if f.matches(frame):
                # 命中规则：依据 pass_discard 决定
                return not f.pass_discard
        # 未命中任何规则 -> 默认放行
        return True

    # ---------- 生命周期 ---------- #
    def request_stop(self):
        """Request shutdown without waiting for the current USB operation."""
        with QMutexLocker(self._mutex):
            self._stop_requested = True
            self._running = False
            self._connected = False

    @Slot()
    def connect(self):
        if self._connected or self._stop_requested:
            return
        try:
            logger.info("打开设备: bitrate=%d fd=%s", self.bitrate, self.fd_mode)
            self._bus = ZDTCanable(**self._device_selector)
            self._bus.open()
            if self._stop_requested:
                return
            self._bus.set_bitrate(self.bitrate, sample_point=self.sample_point)

            # 查询固件版本
            ver = self._bus.get_version()
            if ver:
                logger.info("固件版本: %s", ver)
            board = self._bus.get_board_info()

            # FD 模式设置
            if self.fd_mode:
                fd_ok = self._bus.check_fd_support()
                if not fd_ok:
                    logger.warning("固件不支持 CAN FD，降级为 Classic CAN")
                    self.error.emit(
                        f"⚠️ {_('Error.FDNotSupported')}"
                    )
                    # 固件不支持 FD，不启用 FD 模式
                    self.fd_mode = False
                else:
                    if self.data_bitrate:
                        self._bus.set_data_bitrate(
                            self.data_bitrate, sample_point=self.data_sample_point)
                    # 仅在固件支持 FD 时才设置标志
                    self._bus.fd_mode = True
                    logger.info("启用 FD 模式: data_bitrate=%s", self.data_bitrate)

            if self._stop_requested:
                return
            self._bus.start()
            with QMutexLocker(self._mutex):
                if self._stop_requested:
                    return
                self._connected = True
                self._running = True
            self.timing_configured.emit(self._bus.get_bit_timing(),
                                        self._bus.get_bit_timing(data_phase=True))
            logger.info("CAN 控制器已启动")
            # 诊断：读取错误寄存器，帮助用户判断物理层是否正常
            try:
                err = self._bus.read_error_register()
                if err is not None:
                    logger.info("CAN 错误寄存器: %s (0=正常, 非0=物理层问题)", err)
                    if str(err) != "0":
                        self.error.emit(
                            f"⚠️ {_('Error.CANErrorReg')}={err} ({_('Error.CANErrorRegHint')})"
                        )
            except Exception:
                pass
            if self._running:
                self.state_changed.emit(True, f"{_('Status.ConnectedAt')} {self.bitrate:,} bps")
                self.device_details.emit(ver or "", board)
        except Exception as e:
            logger.exception("连接失败: %s", e)
            if self._bus is not None:
                try:
                    self._bus.close()
                except Exception:
                    logger.exception("连接失败后释放 USB 资源失败")
            self._bus = None
            self.request_stop()
            self._disconnect_reason = f"{_('Error.ConnectFailed')}: {e}"

    def take_batch(self, max_frames: Optional[int] = None):
        """取出并清空接收缓冲。

        max_frames 非空时只保留**最后** max_frames 帧：与调用方拿全量后再截断
        的可见结果完全一致，但避免构造超大列表（islice 只物化尾部）。
        """
        dropped = 0
        with QMutexLocker(self._buffer_mutex):
            n = len(self._frame_buffer)
            if max_frames is not None and n > max_frames:
                dropped = n - max_frames
                batch = list(islice(self._frame_buffer, dropped, None))
            else:
                batch = list(self._frame_buffer)
            self._frame_buffer.clear()
        self._last_dropped = dropped
        return batch

    @Slot(int)
    def set_bitrate_slot(self, bitrate: int):
        was_running = self._running
        if self._bus is not None and self._connected:
            try:
                self._bus.set_bitrate(bitrate, sample_point=self.sample_point)
                self.bitrate = bitrate
                if was_running:
                    self.state_changed.emit(True, f"{_('Status.ConnectedAt')} {bitrate:,} bps")
            except Exception as e:
                self.error.emit(f"{_('Error.BitrateFailed')}: {e}")
        else:
            self.bitrate = bitrate

    @Slot(int)
    def set_data_bitrate_slot(self, data_bitrate: int):
        if self._bus is not None and self._connected and self.fd_mode:
            try:
                self._bus.set_data_bitrate(
                    data_bitrate, sample_point=self.data_sample_point)
                self.data_bitrate = data_bitrate
            except Exception as e:
                self.error.emit(f"{_('Error.BitrateFailed')}: {e}")
        else:
            self.data_bitrate = data_bitrate

    def _calc_bus_load(self, now: float, frame: CANFrame, fps: int) -> float:
        if fps == 0 or not self.bitrate:
            return 0.0
        # 按帧实际位长度估算（含 SOF/控制/CRC/ACK/EOF/IFS 的固定开销）
        # Classic CAN: ~47 固定 + 8*N_data + stuff bits (~19%)
        # CAN FD:     ~67 固定 + 8*N_data + stuff bits
        data_len = len(frame.data)
        if frame.fd:
            fixed_bits = 67
            data_bits = data_len * 8
            if frame.brs and self.data_bitrate and self.data_bitrate > 0:
                # 数据相用数据波特率传输
                effective_bits = fixed_bits + data_bits * (self.bitrate / self.data_bitrate)
            else:
                effective_bits = fixed_bits + data_bits
        else:
            # Classic: 固定开销 ~47 bits (SOF+Arbitration+Control+CRC+ACK+EOF+IFS)
            effective_bits = 47 + data_len * 8
        # 粗略加上 stuff bits (约 19% 冗余)
        effective_bits *= 1.19
        return min(100.0, fps * effective_bits * 100.0 / self.bitrate)

    @Slot(object)
    def send(self, frame: CANFrame):
        """主线程调用：将帧放入发送队列，由 run() 循环在子线程实际发送。

        这样避免了跨线程直接访问 _bus（与 receive() 循环竞争）。
        """
        if not self._connected:
            self.error.emit(_("Error.NotConnected"))
            return
        with QMutexLocker(self._send_mutex):
            if not self._connected:
                return
            if len(self._send_queue) < MAX_TX_PENDING:
                self._send_queue.append(frame)
                return
            first_full = not self._send_queue_full
            self._send_queue_full = True
        self._record_error_stat(
            "tx_fail",
            _("Status.ErrReasonQueueFull"),
            _("Error.SendQueueFull"),
        )
        if not first_full:
            return
        logger.warning("CAN 发送队列已满（%d 帧）", MAX_TX_PENDING)
        self.error.emit(_("Error.SendQueueFull"))

    def send_latest(self, frame: CANFrame, max_queue_age: float, *,
                    interval_ms: int | None = None, slot_key: object = None):
        key = id(frame) if slot_key is None else slot_key
        with QMutexLocker(self._send_mutex):
            if not self._connected:
                return
            deadline = time.monotonic() + max_queue_age
            self._latest_frames[key] = (frame, deadline)
            # Keep short reads between timer ticks, even when the queue is empty.
            if interval_ms is not None and interval_ms / 1000 < RX_TIMEOUT:
                self._fast_rx_until = max(self._fast_rx_until, deadline)

    def cancel_latest(self, frame: CANFrame | None = None, *, slot_key: object = None):
        key = id(frame) if slot_key is None else slot_key
        with QMutexLocker(self._send_mutex):
            self._latest_frames.pop(key, None)

    def _process_send_queue(self):
        """在 run() 循环中调用，从队列取出帧并实际发送（子线程上下文）。"""
        if not self._send_queue and not self._latest_frames:
            return
        # 限制单轮发送数量，使接收、回显和断开请求能及时处理。
        with QMutexLocker(self._send_mutex):
            pending = [self._send_queue.popleft()
                       for _ in range(min(TX_BATCH_SIZE, len(self._send_queue)))]
            if not self._send_queue:
                self._send_queue_full = False
        for frame in pending:
            if not self._running or self._bus is None:
                break
            if self._transmit(frame):
                return
        with QMutexLocker(self._send_mutex):
            if self._send_queue:
                return
            cyclic = tuple(self._latest_frames.values())
            self._latest_frames.clear()
        for frame, deadline in cyclic:
            if not self._running or self._bus is None:
                break
            if time.monotonic() < deadline:
                if self._transmit(replace(frame)):
                    return

    def _transmit(self, frame: CANFrame) -> bool:
        frame.is_tx = True
        frame.timestamp = time.time()
        try:
            self._bus.send(frame, timeout=TX_TIMEOUT_MS)
        except Exception as error:
            self._handle_io_failure("TX", error, can_id=frame.can_id)
            return isinstance(error, TxEchoExhaustedError)
        self._note_io_success("TX")
        with QMutexLocker(self._buffer_mutex):
            self._frame_buffer.append(frame)
        return False

    def _clear_tx_echo_markers(self) -> int:
        if self._bus is None:
            return 0
        fn = getattr(self._bus, "clear_tx_echo_markers", None)
        if fn is None:
            return 0
        try:
            count = fn()
            return count if isinstance(count, int) else 0
        except Exception:
            logger.exception("清除 TX 回显标记失败")
            return 0

    @staticmethod
    def _strip_counters(text: str) -> str:
        """Strip trailing TEC/REC tags so counter ticks throttle properly."""
        if " [TEC=" in text:
            text = text.split(" [TEC=", 1)[0]
        parts = [tok for tok in text.split() if not tok.startswith(("TEC=", "REC="))]
        return " ".join(parts)

    def _emit_bus_diag(self, diag: CANBusDiagnostic, now: float, *, force: bool = False):
        sig = (diag.severity, self._strip_counters(diag.summary))
        if not force and sig == self._last_bus_err_sig and now - self._last_bus_err_emit < 1.0:
            return
        self._last_bus_err_sig = sig
        self._last_bus_err_emit = now
        self.bus_error.emit(diag.severity, diag.summary, diag.detail)

    def _append_error_frame(
        self,
        frame: CANFrame,
        diag: CANBusDiagnostic,
        now: float,
        *,
        force: bool = False,
    ):
        sig = self._strip_counters(diag.raw_info or diag.summary)
        if (
            not force
            and not diag.is_back_active
            and sig == self._last_trace_err_sig
            and now - self._last_trace_err_ts < 0.5
        ):
            return
        self._last_trace_err_sig = sig
        self._last_trace_err_ts = now
        frame.timestamp = now
        frame._error_info = diag.detail
        with QMutexLocker(self._buffer_mutex):
            self._frame_buffer.append(frame)

    def _maybe_clear_bus_error(self, now: float):
        if self._bus_error_active and now - self._last_error_frame_ts >= 1.5:
            self._bus_error_active = False
            self._last_bus_diag = None
            self._last_bus_err_sig = None
            self._error_count = 0
            self.bus_error.emit("ok", "", "")

    def _snapshot_error_stats_locked(self) -> dict:
        return {
            **self._err_stats,
            "by_reason": dict(self._err_reasons),
            "last_error": self._last_err_text,
        }

    def _record_error_stat(
        self,
        category: str,
        reason: str,
        detail: str = "",
        *,
        force_emit: bool = False,
    ):
        snap = None
        now = time.monotonic()
        with QMutexLocker(self._err_stats_mutex):
            if category not in self._err_stats:
                category = "bus_err"
            self._err_stats[category] += 1
            self._err_stats["total"] += 1
            key = reason
            if key not in self._err_reasons and len(self._err_reasons) >= 32:
                key = "..."
            self._err_reasons[key] = self._err_reasons.get(key, 0) + 1
            self._last_err_text = detail or reason
            self._err_stats_dirty = True
            if (
                force_emit
                or self._err_stats["total"] == 1
                or now - self._last_err_stats_emit >= 0.2
            ):
                self._err_stats_dirty = False
                self._last_err_stats_emit = now
                snap = self._snapshot_error_stats_locked()
        if snap is not None:
            self.error_stats.emit(snap)

    def _flush_error_stats_if_due(self, *, force: bool = False):
        snap = None
        now = time.monotonic()
        with QMutexLocker(self._err_stats_mutex):
            if self._err_stats_dirty and (force or now - self._last_err_stats_emit >= 0.2):
                self._err_stats_dirty = False
                self._last_err_stats_emit = now
                snap = self._snapshot_error_stats_locked()
        if snap is not None:
            self.error_stats.emit(snap)

    def reset_error_stats(self):
        with QMutexLocker(self._err_stats_mutex):
            self._err_stats = {"total": 0, "tx_fail": 0, "rx_fail": 0, "bus_err": 0}
            self._err_reasons.clear()
            self._last_err_text = ""
            self._err_stats_dirty = False
            self._last_err_stats_emit = time.monotonic()
            snap = self._snapshot_error_stats_locked()
        self.error_stats.emit(snap)

    def _handle_io_failure(self, direction: str, error: Exception, *, can_id: int | None = None):
        if not self._running:
            return
        if isinstance(error, TxEchoExhaustedError):
            cleared = self._clear_tx_echo_markers()
            with QMutexLocker(self._send_mutex):
                self._send_queue.clear()
                self._latest_frames.clear()
                self._send_queue_full = False
            now = time.time()
            diag = format_tx_echo_exhausted_diag(self._last_bus_diag, cleared)
            self._bus_error_active = True
            self._last_error_frame_ts = now
            self._record_error_stat(
                "tx_fail",
                _("Status.ErrReasonEchoReset"),
                diag.summary,
                force_emit=True,
            )
            self._emit_bus_diag(diag, now, force=True)
            self._append_error_frame(
                CANFrame(can_id=0, _error_info=diag.detail),
                diag,
                now,
                force=True,
            )
            self._report_io_failure(direction, error, can_id=can_id)
            return
        if direction == "TX":
            self._record_error_stat("tx_fail", _("Status.ErrReasonTxFail"), str(error))
        else:
            self._record_error_stat("rx_fail", _("Status.ErrReasonRxFail"), str(error))
        self._report_io_failure(direction, error, can_id=can_id)
        if isinstance(error, USBError) and (
            error.backend_error_code == -4 or error.errno == errno.ENODEV
        ):
            self._disconnect_reason = _("Error.USBDeviceLost")
        else:
            return
        self.request_stop()

    def _report_io_failure(self, direction: str, error: Exception, *, can_id: int | None = None):
        now = time.monotonic()
        detail = str(error)
        signature = (type(error), detail)
        previous = self._io_failures.get(direction)
        if previous is not None:
            previous.last_failure = now
            if previous.signature == signature or now - previous.last_report < IO_ERROR_REPORT_INTERVAL:
                previous.suppressed += 1
                return

        target = direction if can_id is None else f"{direction} ID 0x{can_id:X}"
        omitted = f"（已省略 {previous.suppressed} 条后续错误）" if previous and previous.suppressed else ""
        logger.warning("%s 失败: %s%s", target, detail, omitted)
        self._io_failures[direction] = _IOFailure(signature, now, now)
        error_key = "Error.ReceiveError" if direction == "RX" else "Error.SendFailed"
        self.error.emit(f"{_(error_key)}: {detail}")

    def _note_io_success(self, direction: str):
        failure = self._io_failures.get(direction)
        # A single successful poll between failures does not end the error episode.
        if failure is not None and time.monotonic() - failure.last_failure >= IO_RECOVERY_GRACE:
            self._io_failures.pop(direction)
            logger.info("%s 恢复（已省略 %d 条后续错误）", direction, failure.suppressed)

    # ---------- 主循环 ---------- #
    def set_upgrade_task(self, task) -> None:
        """主线程调用：设置升级任务。worker 循环在下次迭代时取出执行。"""
        with QMutexLocker(self._upgrade_task_mutex):
            if self._stop_requested:
                raise RuntimeError(_("Error.NotConnected"))
            self._upgrade_task = task

    @Slot()
    def run(self):
        try:
            self._run_loop()
        except Exception as error:
            logger.exception("CAN 工作线程异常退出")
            self._disconnect_reason = f"{_('Error.ReceiveError')}: {error}"
        finally:
            self._close_bus()

    def _run_loop(self):
        window_s = 1.0
        frame_times: deque = deque(maxlen=2000)
        last_stats_emit = 0.0
        rx_failure_since = None

        while self._running and self._bus is not None:
            # ── 检查是否有升级任务需要执行 ──
            with QMutexLocker(self._upgrade_task_mutex):
                task = self._upgrade_task
                self._upgrade_task = None
            if task is not None:
                try:
                    task.run(self._bus)
                except Exception as e:
                    logger.exception("升级任务异常: %s", e)
                continue

            # 处理主线程投递的发送请求
            self._process_send_queue()
            if not self._running:
                break

            try:
                timeout = FAST_RX_TIMEOUT if time.monotonic() < self._fast_rx_until else RX_TIMEOUT
                frame = self._bus.receive(timeout=timeout)
            except Exception as error:
                if self._running:
                    self._handle_io_failure("RX", error)
                if self._running:
                    now = time.monotonic()
                    if rx_failure_since is None:
                        rx_failure_since = now
                    elif now - rx_failure_since >= RX_FAILURE_TIMEOUT:
                        self._disconnect_reason = _("Error.USBReceiveUnavailable")
                        self.request_stop()
                    if self._running:
                        time.sleep(0.1)
                continue
            rx_failure_since = None
            if self._running:
                self._note_io_success("RX")

            now = time.time()
            if frame is not None:
                if frame.is_error:
                    diag = diagnose_error_frame(frame)
                    if diag.clears_tx_echo:
                        cleared = self._clear_tx_echo_markers()
                        if cleared:
                            logger.info("清除过期 TX 回显标记 %d 个（原因: %s）",
                                        cleared, diag.raw_info)

                    if diag.is_back_active:
                        self._bus_error_active = False
                        self._last_bus_diag = None
                        self._error_count = 0
                        self._append_error_frame(frame, diag, now, force=True)
                        self._emit_bus_diag(diag, now, force=True)
                        logger.info("CAN 总线恢复: %s", diag.detail)
                    else:
                        self._bus_error_active = True
                        self._last_bus_diag = diag
                        self._last_error_frame_ts = now
                        raw_tokens = set((diag.raw_info or "").split())
                        is_counter_only = (
                            diag.summary.startswith(_("BusErr.CounterUpdate"))
                            or (bool(raw_tokens) and all(t.startswith(("TEC=", "REC=")) for t in raw_tokens))
                        )
                        if not is_counter_only:
                            if any(tok in raw_tokens for tok in ("TX-TIMEOUT", "TX-OVERFLOW", "TX-FAIL")):
                                cat = "tx_fail"
                            elif any(tok in raw_tokens for tok in ("RX-FAIL", "USB-OVERFLOW", "RX-OVERFLOW")):
                                cat = "rx_fail"
                            else:
                                cat = "bus_err"
                            self._record_error_stat(cat, self._strip_counters(diag.summary), diag.detail)
                        self._append_error_frame(frame, diag, now)
                        self._emit_bus_diag(diag, now)

                        if diag.is_bus_off:
                            if now - self._last_error_time > 1.0:
                                self._error_count = 1
                            else:
                                self._error_count += 1
                            self._last_error_time = now

                            if now - self._last_error_notify >= 2.0:
                                logger.warning("CAN 严重错误: %s (连续 %d 次)",
                                               diag.detail, self._error_count)
                                self._last_error_notify = now

                            if (
                                self._error_count >= 10
                                and getattr(self._bus, "_protocol", None) == "legacy"
                            ):
                                logger.warning("BUS-OFF 持续, 自动恢复 legacy 控制器")
                                try:
                                    self._bus.recover()
                                    self.error.emit(f"{_('Error.BusOffRecover')}")
                                except Exception as e:
                                    logger.warning("自动恢复失败: %s", e)
                                self._error_count = 0
                                time.sleep(0.2)
                        elif now - self._last_error_notify >= 2.0:
                            if diag.severity == "error":
                                logger.warning("CAN %s 错误: %s", diag.direction, diag.detail)
                            else:
                                logger.info("CAN %s 状态: %s", diag.direction, diag.detail)
                            self._last_error_notify = now

                        if "NO-ACK" in diag.raw_info and now - self._last_noack_notify >= 5.0:
                            self.noack_warning.emit(diag.summary)
                            self._last_noack_notify = now
                    continue

                self._maybe_clear_bus_error(now)

                if frame.is_tx:
                    frame_times.append(now)
                    while frame_times and frame_times[0] < now - window_s:
                        frame_times.popleft()
                    continue

                frame.timestamp = now
                frame_times.append(now)
                while frame_times and frame_times[0] < now - window_s:
                    frame_times.popleft()
                if self._pass(frame):
                    with QMutexLocker(self._buffer_mutex):
                        self._frame_buffer.append(frame)

            fps = len(frame_times)
            load = 0.0
            if frame is not None and fps > 0:
                load = self._calc_bus_load(now, frame, fps)

            # 仅在帧到来或负载非零时 emit，空闲时不打扰 UI
            if frame is not None or load > 0.0 or last_stats_emit == 0.0:
                if now - last_stats_emit >= 0.1:
                    self.bus_stats.emit(load, fps)
                    self._flush_error_stats_if_due()
                    last_stats_emit = now

    def _close_bus(self):
        self.request_stop()
        self._flush_error_stats_if_due(force=True)
        with QMutexLocker(self._send_mutex):
            self._send_queue.clear()
            self._latest_frames.clear()
        with QMutexLocker(self._upgrade_task_mutex):
            self._upgrade_task = None
        # 停止 CAN 控制器并释放 USB 资源
        if self._bus is not None:
            logger.debug("cleaning up USB bus...")
            try:
                self._bus.close()
            except Exception:
                pass
            self._bus = None
            logger.debug("USB bus closed")
        for direction, failure in self._io_failures.items():
            if failure.suppressed:
                logger.info("%s 结束（已省略 %d 条后续错误）", direction, failure.suppressed)
        self._io_failures.clear()
        self.state_changed.emit(False, self._disconnect_reason or _("Status.Disconnected"))


