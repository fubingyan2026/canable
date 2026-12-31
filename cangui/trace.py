"""Trace panel: CAN message stream table (cangaroo style)."""
from __future__ import annotations

import logging
from typing import Dict, Tuple, Optional, List

from PySide6.QtCore import (Qt, QAbstractTableModel, QModelIndex, Signal,
                            QTimer)
from PySide6.QtGui import QColor, QBrush, QFont
from PySide6.QtWidgets import (QTableView, QHeaderView, QAbstractItemView,
                                QVBoxLayout, QHBoxLayout, QWidget, QPushButton,
                                QCheckBox, QSpinBox, QLabel)

from canable_sdk import CANFrame
from .i18n import _, language_changed
from .style import id_color
from . import style
from . import icons as icon_lib

logger = logging.getLogger("cangui.trace")


DEFAULT_MAX_ROWS = 10_000


class TraceModel(QAbstractTableModel):
    HEADERS = ["No.", "Time (s)", "Ch", "ID", "Type", "DLC", "Data (hex)",
               "dt (ms)", "Period (ms)", "Count"]

    COL_INDEX, COL_TIME, COL_CH, COL_ID, COL_TYPE, COL_DLC, COL_DATA, \
        COL_DELTA, COL_PERIOD, COL_COUNT = range(10)

    def __init__(self, max_rows: int = DEFAULT_MAX_ROWS, parent=None):
        super().__init__(parent)
        self._header_labels = self._make_headers()
        # 完整数据存储：永远不折叠，按时间顺序保留所有帧
        # 用 list（而非 deque）：data() 每个单元格都要按下标取行，
        # deque 随机访问是 O(n)，10k 行时单次重绘可达十几毫秒。
        self._max_rows = max_rows
        self._rows: List[CANFrame] = []
        self._text: List[list] = []
        self._counts: Dict[Tuple[int, bool], int] = {}
        self._last_ts: Dict[Tuple[int, bool], float] = {}
        self._period:  Dict[Tuple[int, bool], float] = {}
        # 每个 cid 当前仍存活于 _rows 的帧数：淘汰时 O(1) 维护统计字典
        self._live: Dict[Tuple[int, bool], int] = {}
        self._collapse = False
        # 折叠视图层：仅影响显示，不影响 _rows 存储
        # _view_rows[vis_pos] = _rows 真实索引；每个 cid 只占一个 vis_pos
        self._view_rows: List[int] = []
        self._cid_to_vis: Dict[Tuple[int, bool], int] = {}
        # 画刷缓存（避免 data() 每次新建 QBrush/QColor）
        self._fg_cache: Dict[Tuple[int, bool], QBrush] = {}
        self.refresh_theme()

    def refresh_theme(self):
        self._brush_tx = QBrush(QColor(style.BG_TX))
        self._brush_err = QBrush(QColor(style.BG_ERROR))
        self._brush_fg_tx = QBrush(QColor(style.FG_ACCENT))
        self._brush_fg_err = QBrush(QColor(style.FG_ERROR))
        self._brush_fg_dim = QBrush(QColor(style.FG_DIM))
        self._fg_cache.clear()
        if self.rowCount():
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, self.columnCount() - 1),
                                  [Qt.ForegroundRole, Qt.BackgroundRole])

    def _fg_brush(self, can_id: int, extended: bool) -> QBrush:
        key = (can_id, extended)
        brush = self._fg_cache.get(key)
        if brush is None:
            if len(self._fg_cache) > 4096:
                self._fg_cache.clear()
            brush = QBrush(QColor(id_color(can_id, extended)))
            self._fg_cache[key] = brush
        return brush

    # ---------- Qt model interface ---------- #
    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        # 折叠模式下显示行数 = 唯一 cid 数
        return len(self._view_rows) if self._collapse else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self._header_labels)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return self._header_labels[section] if section < len(self._header_labels) else None
        return None

    @staticmethod
    def _format_row(frame: CANFrame, dt: float, period: float, count: int) -> list:
        t = frame.timestamp % 1000.0
        ch = "ERR" if frame.is_error else ("TX" if frame.is_tx else "CAN1")
        if frame.is_error:
            cid = "ERROR"
            typ = "ERR"
            dlc = ""
            data = frame._error_info
        else:
            cid = f"{frame.can_id:08X}" if frame.extended else f"{frame.can_id:03X}"
            if frame.rtr:
                typ = "RTR"
            elif frame.fd and frame.brs:
                typ = "FD+BRS"
            elif frame.fd:
                typ = "FD"
            elif frame.extended:
                typ = "Ext"
            else:
                typ = "Std"
            dlc_code = frame.dlc
            data_len = CANFrame.dlc_to_len(dlc_code)
            if dlc_code == data_len:
                dlc = str(dlc_code)
            else:
                dlc = f"{dlc_code} ({data_len})"
            data = frame.data.hex(' ').upper()
        return [
            "",                         # COL_INDEX — set on insert
            f"{t:12.6f}",
            ch,
            cid,
            typ,
            dlc,
            data,
            f"{dt:.1f}" if dt else "",
            f"{period:.1f}" if period else "",
            str(count),
        ]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        # 折叠模式：把显示行号映射到 _rows 真实索引
        real_row = self._view_rows[row] if self._collapse else row
        if real_row >= len(self._rows):
            return None
        f = self._rows[real_row]
        col = index.column()

        if role == Qt.DisplayRole and col < len(self._text[real_row]):
            if col == self.COL_INDEX:
                # 折叠模式下也显示真实行号，便于定位
                return f"{real_row + 1}"
            return self._text[real_row][col]

        if role == Qt.BackgroundRole:
            if f.is_error:
                return self._brush_err
            if f.is_tx:
                return self._brush_tx

        if role == Qt.ForegroundRole:
            if f.is_error:
                return self._brush_fg_err
            if f.is_tx and col in (self.COL_CH, self.COL_TYPE):
                return self._brush_fg_tx
            if f.rtr:
                return self._brush_fg_dim
            if col == self.COL_ID:
                return self._fg_brush(f.can_id, f.extended)
            if col in (self.COL_INDEX, self.COL_TIME, self.COL_DELTA, self.COL_PERIOD, self.COL_COUNT):
                return self._brush_fg_dim

        if role == Qt.TextAlignmentRole:
            if col in (self.COL_DLC, self.COL_COUNT):
                return Qt.AlignCenter

        if role == Qt.ToolTipRole:
            if f.is_error:
                return f._error_info
            return f"ID: 0x{f.can_id:X}  DLC: {f.dlc}\nData: {f.data.hex(' ').upper()}"

        return None

    # ---------- public methods ---------- #
    @staticmethod
    def _frame_key(frame: CANFrame) -> Tuple[int, bool]:
        if frame.is_error:
            return (-1, False)
        return (frame.can_id, frame.extended)

    def _prepare(self, frame: CANFrame) -> list:
        """更新统计并格式化一行（不触碰模型结构）。"""
        cid = self._frame_key(frame)
        now = frame.timestamp
        count = self._counts.get(cid, 0) + 1
        self._counts[cid] = count
        dt = 0.0
        last = self._last_ts.get(cid)
        if last is not None:
            dt = (now - last) * 1000.0
            old = self._period.get(cid, dt)
            self._period[cid] = old * 0.7 + dt * 0.3
        self._last_ts[cid] = now
        period = self._period.get(cid, 0.0)
        return self._format_row(frame, dt, period, count)

    def _release(self, cid: Tuple[int, bool]) -> None:
        """淘汰一帧后维护计数；该 cid 全部淘汰时清理统计字典（O(1)）。"""
        live = self._live.get(cid, 1) - 1
        if live > 0:
            self._live[cid] = live
            return
        self._live.pop(cid, None)
        self._counts.pop(cid, None)
        self._last_ts.pop(cid, None)
        self._period.pop(cid, None)

    def add_frame(self, frame: CANFrame):
        self.add_frames((frame,))

    def add_frames(self, frames):
        """批量写入：整批只做一次插入（及一次淘汰）模型变更。

        相比逐帧 begin/endInsertRows，可把每批 1000 帧的模型通知从 2000 次
        降到 2 次，是高频收帧不卡的关键。
        """
        if not isinstance(frames, (list, tuple)):
            frames = list(frames)
        n = len(frames)
        if n == 0:
            return

        if self._collapse:
            self._add_frames_collapsed(frames)
            return

        cap = self._max_rows
        overflow = len(self._rows) + n - cap if cap else 0
        # 先淘汰，再统计，避免同一 cid 的计数被清掉
        if overflow > 0:
            self.beginRemoveRows(QModelIndex(), 0, overflow - 1)
            dropped = self._rows[:overflow]
            del self._rows[:overflow]
            del self._text[:overflow]
            for old in dropped:
                self._release(self._frame_key(old))
            self.endRemoveRows()

        texts = [self._prepare(f) for f in frames]
        pos = len(self._rows)
        self.beginInsertRows(QModelIndex(), pos, pos + n - 1)
        for frame, txt in zip(frames, texts):
            self._rows.append(frame)
            self._text.append(txt)
            cid = self._frame_key(frame)
            self._live[cid] = self._live.get(cid, 0) + 1
        self.endInsertRows()

    def _add_frames_collapsed(self, frames):
        """折叠模式：稳态下原地更新（O(batch) + dataChanged），避免反复全表 reset。"""
        n = len(frames)
        cap = self._max_rows
        overflow = max(0, len(self._rows) + n - cap) if cap else 0
        new_cids = [self._frame_key(f) for f in frames]
        cid_to_vis = self._cid_to_vis
        all_known = bool(self._view_rows) and all(cid in cid_to_vis for cid in new_cids)
        evicts_unseen = False
        if all_known and overflow > 0:
            new_cid_set = set(new_cids)
            for cid, vis_pos in cid_to_vis.items():
                if self._view_rows[vis_pos] < overflow and cid not in new_cid_set:
                    evicts_unseen = True
                    break

        if all_known and not evicts_unseen:
            min_vis = len(self._view_rows)
            max_vis = -1
            for frame, cid in zip(frames, new_cids):
                txt = self._prepare(frame)
                self._rows.append(frame)
                self._text.append(txt)
                self._live[cid] = self._live.get(cid, 0) + 1
                vis_pos = cid_to_vis[cid]
                self._view_rows[vis_pos] = len(self._rows) - 1
                if vis_pos < min_vis:
                    min_vis = vis_pos
                if vis_pos > max_vis:
                    max_vis = vis_pos
            if overflow > 0:
                dropped = self._rows[:overflow]
                del self._rows[:overflow]
                del self._text[:overflow]
                for old in dropped:
                    self._release(self._frame_key(old))
                view_rows = self._view_rows
                for i in range(len(view_rows)):
                    view_rows[i] -= overflow
            if max_vis >= min_vis:
                self.dataChanged.emit(
                    self.index(min_vis, 0),
                    self.index(max_vis, self.columnCount() - 1),
                )
            return

        texts = [self._prepare(f) for f in frames]
        self.beginResetModel()
        if overflow > 0:
            dropped = self._rows[:overflow]
            del self._rows[:overflow]
            del self._text[:overflow]
            for old in dropped:
                self._release(self._frame_key(old))
        for frame, txt, cid in zip(frames, texts, new_cids):
            self._rows.append(frame)
            self._text.append(txt)
            self._live[cid] = self._live.get(cid, 0) + 1
        self._rebuild_view()
        self.endResetModel()

    def _rebuild_view(self):
        """从 _rows 重建折叠视图索引。
        - 每个 cid 仅保留最新一次出现的 _rows 索引
        - cid 第一次出现的位置决定其在视图中的顺序（稳定）
        """
        self._view_rows.clear()
        self._cid_to_vis.clear()
        for i, f in enumerate(self._rows):
            cid = self._frame_key(f)
            vis_pos = self._cid_to_vis.get(cid)
            if vis_pos is not None:
                # 已存在：更新指向为更晚的索引
                self._view_rows[vis_pos] = i
            else:
                # 新 cid：追加到视图末尾
                self._cid_to_vis[cid] = len(self._view_rows)
                self._view_rows.append(i)

    def set_collapse_mode(self, on: bool):
        if self._collapse == on:
            return
        self._collapse = on
        self.beginResetModel()
        if on:
            # 进入折叠模式：重建视图索引，但不动 _rows
            self._rebuild_view()
        else:
            # 退出折叠模式：清空视图层，rowCount 直接返回 len(_rows)
            self._view_rows.clear()
            self._cid_to_vis.clear()
        self.endResetModel()

    @staticmethod
    def _make_headers():
        return [_("Trace.No"), _("Trace.Time"), _("Trace.Ch"), _("Trace.ID"), _("Trace.Type"), _("Trace.DLC"), _("Trace.Data"),
                _("Trace.Delta"), _("Trace.Period"), _("Trace.Count")]

    def update_headers(self):
        self._header_labels = self._make_headers()
        self.headerDataChanged.emit(Qt.Horizontal, 0, len(self._header_labels) - 1)

    def clear(self):
        self.beginResetModel()
        self._rows.clear()
        self._text.clear()
        self._counts.clear()
        self._last_ts.clear()
        self._period.clear()
        self._live.clear()
        self._view_rows.clear()
        self._cid_to_vis.clear()
        self.endResetModel()

    def unique_count(self) -> int:
        """当前保留帧涉及的唯一 ID 数（不构造列表，供状态栏使用）。"""
        return len(self._counts)

    def id_summary(self):
        result = []
        for cid, count in self._counts.items():
            result.append((cid[0], cid[1], count, self._period.get(cid, 0.0)))
        result.sort(key=lambda x: x[0])
        return result


class TraceView(QTableView):
    def __init__(self, parent=None, max_rows: int = DEFAULT_MAX_ROWS):
        super().__init__(parent)
        self._model = TraceModel(max_rows=max_rows, parent=self)
        self.setModel(self._model)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setShowGrid(False)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(28)
        self.setAlternatingRowColors(True)
        self.setSortingEnabled(False)

        font = QFont("Consolas")
        font.setPointSizeF(9.5)
        font.setFamilies(["Consolas", "Noto Sans Mono CJK SC", "Liberation Mono", "Courier New", "monospace"])
        font.setStyleHint(QFont.Monospace)
        self.setFont(font)

        self._auto_scroll = True

        h = self.horizontalHeader()
        header_font = QFont()
        header_font.setPointSizeF(9)
        h.setFont(header_font)
        h.setHighlightSections(False)
        widths = {
            TraceModel.COL_INDEX:  42,
            TraceModel.COL_TIME:  100,
            TraceModel.COL_CH:    48,
            TraceModel.COL_ID:    78,
            TraceModel.COL_TYPE:  64,
            TraceModel.COL_DLC:   40,
            TraceModel.COL_DATA:  250,
            TraceModel.COL_DELTA: 68,
            TraceModel.COL_PERIOD:76,
            TraceModel.COL_COUNT: 56,
        }
        for col, w in widths.items():
            h.resizeSection(col, w)
        for c in range(len(TraceModel._make_headers())):
            h.setSectionResizeMode(c, QHeaderView.Interactive)
        h.setSectionResizeMode(TraceModel.COL_DATA, QHeaderView.Stretch)
        h.setSectionResizeMode(TraceModel.COL_COUNT, QHeaderView.Fixed)
        h.setStretchLastSection(False)
        # per-column minimum widths based on header text
        self._col_mins = {}
        self.update_column_minimums()
        self.horizontalHeader().sectionResized.connect(self._clamp_width)


        self.verticalScrollBar().valueChanged.connect(self._on_scroll)

    def update_column_minimums(self):
        header = self.horizontalHeader()
        metrics = header.fontMetrics()
        for column, text in enumerate(TraceModel._make_headers()):
            minimum = max(metrics.horizontalAdvance(text) + 14, 30)
            self._col_mins[column] = minimum
            if self.columnWidth(column) < minimum:
                header.resizeSection(column, minimum)

    def _on_scroll(self, _):
        sb = self.verticalScrollBar()
        self._auto_scroll = (sb.value() >= sb.maximum() - 4)

    def _clamp_width(self, logicalIndex, oldSize, newSize):
        mn = self._col_mins.get(logicalIndex, 30)
        if newSize < mn:
            self.horizontalHeader().resizeSection(logicalIndex, mn)

    def add_frames(self, frames):
        # 整批插入期间暂停重绘，结束后只刷新一次（视觉结果不变）
        self.setUpdatesEnabled(False)
        try:
            self._model.add_frames(frames)
            if self._auto_scroll:
                # 每批只滚动一次（原先每次 rangeChanged 都 setValue，等于每帧滚动一次）
                self.scrollToBottom()
        finally:
            self.setUpdatesEnabled(True)
            self.viewport().update()

    def add_frame(self, frame: CANFrame):
        self.add_frames((frame,))

    def clear(self):
        self._model.clear()

    def set_collapse_mode(self, on: bool):
        self._model.set_collapse_mode(on)

    def id_summary(self):
        return self._model.id_summary()

    def unique_count(self):
        return self._model.unique_count()

    def selected_frames(self):
        rows = sorted({i.row() for i in self.selectionModel().selectedIndexes()})
        return [self._model._rows[r] for r in rows if r < len(self._model._rows)]


class TracePanel(QWidget):
    cleared = Signal()
    request_send = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("tracePanel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(6)

        self.clear_btn = QPushButton(_("Trace.Clear"))
        self.clear_btn.setIcon(icon_lib.make_icon("trash"))
        self.clear_btn.clicked.connect(self._on_clear)
        bar.addWidget(self.clear_btn)

        self.pause_btn = QPushButton(_("Trace.Pause"))
        self.pause_btn.setIcon(icon_lib.make_icon("pause"))
        self.pause_btn.setCheckable(True)
        self.pause_btn.toggled.connect(self._on_pause)
        bar.addWidget(self.pause_btn)

        self.autoscroll_chk = QCheckBox(_("Trace.AutoScroll"))
        self.autoscroll_chk.setChecked(True)
        self.autoscroll_chk.toggled.connect(self._on_autoscroll)
        bar.addWidget(self.autoscroll_chk)

        self.collapse_chk = QCheckBox(_("Trace.Collapse"))
        self.collapse_chk.setToolTip(_("Trace.CollapseTooltip"))
        
        self.collapse_chk.toggled.connect(self._on_collapse)
        bar.addWidget(self.collapse_chk)


        bar.addStretch()
        layout.addLayout(bar)

        self.view = TraceView(self)
        layout.addWidget(self.view, 1)

        self.summary_label = QLabel(f"{_("Trace.Received")} 0 {_("Trace.Frames")}")
        self.summary_label.setObjectName("panelSummary")
        layout.addWidget(self.summary_label)

        self._paused = False
        self._frame_count = 0
        self._summary_timer = QTimer(self)
        self._summary_timer.timeout.connect(self._update_summary)
        self._summary_timer.start(500)

    def _on_clear(self):
        logger.info("清空 trace: count=%d", self._frame_count)
        self.view.clear()
        self._frame_count = 0
        self.summary_label.setText(f"{_('Trace.Received')} 0 {_('Trace.Frames')}")
        self.cleared.emit()

    def _on_pause(self, checked):
        self._paused = checked
        logger.info("Trace %s", "暂停" if checked else "继续")
        self.pause_btn.setText(_("Trace.Resume") if checked else _("Trace.Pause"))
        self.pause_btn.setIcon(icon_lib.make_icon("play" if checked else "pause"))

    def _on_autoscroll(self, checked):
        self.view._auto_scroll = checked
        if checked:
            sb = self.view.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _on_collapse(self, checked):
        self.view.set_collapse_mode(checked)
        self._update_summary()

    def _update_summary(self):
        n = self._frame_count
        uniq = self.view.unique_count()
        mode = _("Trace.ModeCollapsed") if self.collapse_chk.isChecked() else _("Trace.ModeAll")
        self.summary_label.setText(
            f"{_("Trace.Received")} {n} {_("Trace.Frames")}   {_("Trace.UniqueIDs")} {uniq}   [{mode}]"
        )

    def append_frames(self, frames):
        if self._paused or not frames:
            return
        self.view.add_frames(frames)
        self._frame_count += len(frames)

    def append_frame(self, frame: CANFrame):
        self.append_frames((frame,))

    def refresh_language(self):
        self.clear_btn.setText(_("Trace.Clear"))
        self.pause_btn.setText(_("Trace.Resume") if self._paused else _("Trace.Pause"))
        self.autoscroll_chk.setText(_("Trace.AutoScroll"))
        self.collapse_chk.setText(_("Trace.Collapse"))
        self._update_summary()
        self.view._model.update_headers()
        self.view.update_column_minimums()
        hdr = self.view.horizontalHeader()
        hdr.update()
        self.view.update()
        if hasattr(hdr, "headerDataChanged"):
            hdr.headerDataChanged(Qt.Horizontal, 0, self.view._model.columnCount()-1)

    def refresh_icons(self):
        """主题切换时重新生成图标（颜色随主题变化）。"""
        self.clear_btn.setIcon(icon_lib.make_icon("trash"))
        self.pause_btn.setIcon(icon_lib.make_icon("play" if self._paused else "pause"))

    def refresh_theme(self):
        self.view._model.refresh_theme()
        self.refresh_icons()
        self.view.viewport().update()

    def clear_all(self):
        self._on_clear()
