"""CAN I/O 工作线程。

把 canable_sdk.ZDTCanable 封装进 QThread，
通过 Qt 信号把帧、状态、错误安全地抛到主线程。
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, replace
from itertools import islice
from typing import List, Optional

from PySide6.QtCore import Signal, QMutex, QMutexLocker, QObject, Slot

from .i18n import _

from canable_sdk import ZDTCanable, CANFrame

logger = logging.getLogger("cangui.worker")
IO_ERROR_REPORT_INTERVAL = 2.0
IO_RECOVERY_GRACE = 1.0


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
    bus_stats     = Signal(float, int)     # load%, fps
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
        self._mutex     = QMutex()
        self._filters: List[CANFilter] = []
        self.bitrate = 500_000
        self.fd_mode = False
        self.data_bitrate: Optional[int] = None
        self.sample_point: Optional[float] = None
        self.data_sample_point: Optional[float] = None
        self._last_error_notify = 0.0    # 上次错误帧通知时间
        self._error_count = 0            # 连续错误帧计数
        self._last_error_time = 0.0      # 上次错误帧时间
        self._io_failures: dict[str, _IOFailure] = {}
        self._frame_buffer = deque(maxlen=10000)
        self._buffer_mutex = QMutex()
        self._last_dropped = 0      # 上次 take_batch 因上限丢弃的帧数
        # 发送队列：主线程放入，子线程在 run() 中取出执行
        self._send_queue: deque = deque()
        self._latest_frames: dict[int, tuple[CANFrame, float]] = {}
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
    @Slot()
    def connect(self):
        if self._connected:
            return
        try:
            logger.info("打开设备: bitrate=%d fd=%s", self.bitrate, self.fd_mode)
            self._bus = ZDTCanable(**self._device_selector)
            self._bus.open()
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

            self._bus.start()
            self.timing_configured.emit(self._bus.get_bit_timing(),
                                        self._bus.get_bit_timing(data_phase=True))
            self._connected = True
            self._running   = True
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
            self._connected = False
            self.error.emit(f"{_('Error.ConnectFailed')}: {e}")
            self.state_changed.emit(False, _("Status.Disconnected"))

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
            self._send_queue.append(frame)

    def send_latest(self, frame: CANFrame, max_queue_age: float):
        if self._connected:
            with QMutexLocker(self._send_mutex):
                self._latest_frames[id(frame)] = (frame, time.monotonic() + max_queue_age)

    def cancel_latest(self, frame: CANFrame):
        with QMutexLocker(self._send_mutex):
            self._latest_frames.pop(id(frame), None)

    def _process_send_queue(self):
        """在 run() 循环中调用，从队列取出帧并实际发送（子线程上下文）。"""
        if not self._send_queue and not self._latest_frames:
            return
        # 批量取出，减少锁竞争
        with QMutexLocker(self._send_mutex):
            pending = list(self._send_queue)
            self._send_queue.clear()
        for frame in pending:
            if not self._running or self._bus is None:
                break
            self._transmit(frame)
        with QMutexLocker(self._send_mutex):
            cyclic = tuple(self._latest_frames.values())
            self._latest_frames.clear()
        for frame, deadline in cyclic:
            if not self._running or self._bus is None:
                break
            if time.monotonic() < deadline:
                self._transmit(replace(frame))

    def _transmit(self, frame: CANFrame):
        frame.is_tx = True
        frame.timestamp = time.time()
        try:
            self._bus.send(frame)
        except Exception as error:
            self._report_io_failure("TX", error, can_id=frame.can_id)
            return
        self._note_io_success("TX")
        with QMutexLocker(self._buffer_mutex):
            self._frame_buffer.append(frame)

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
            self._upgrade_task = task

    @Slot()
    def run(self):
        window_s = 1.0
        frame_times: deque = deque(maxlen=2000)
        last_stats_emit = 0.0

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

            try:
                frame = self._bus.receive(timeout=0.01)
            except Exception as error:
                if self._running:
                    self._report_io_failure("RX", error)
                time.sleep(0.1)
                continue
            if self._running:
                self._note_io_success("RX")

            now = time.time()
            if frame is not None:
                if frame.is_error:
                    is_busoff = "BUS-OFF" in frame._error_info
                    is_noack  = "NO-ACK" in frame._error_info

                    if is_busoff:
                        if now - self._last_error_time > 1.0:
                            self._error_count = 1
                        else:
                            self._error_count += 1
                        self._last_error_time = now

                        if now - self._last_error_notify >= 2.0:
                            logger.warning("CAN 严重错误: %s (连续 %d 次)",
                                           frame._error_info, self._error_count)
                            self.error.emit(f"CAN: {frame._error_info}")
                            self._last_error_notify = now

                        if self._error_count >= 10:
                            logger.warning("BUS-OFF 持续, 自动恢复控制器")
                            try:
                                self._bus.recover()
                                self.error.emit(f"{_('Error.BusOffRecover')}")
                            except Exception as e:
                                logger.warning("自动恢复失败: %s", e)
                            self._error_count = 0
                            time.sleep(0.2)
                    elif is_noack:
                        if now - self._last_error_notify >= 5.0:
                            self.noack_warning.emit("NO-ACK")
                            logger.info("CAN NO-ACK (LEC 粘滞, 可能无设备应答)")
                            self._last_error_notify = now
                    else:
                        logger.debug("CAN 状态: %s", frame._error_info)
                    continue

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
                    last_stats_emit = now

        # cleanup: 停止 CAN 控制器并释放 USB 资源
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
        self.state_changed.emit(False, _("Status.Disconnected"))


