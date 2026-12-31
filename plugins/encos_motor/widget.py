"""PySide6 UI panel for ENCOS joint motor control, query, config, and management."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import math
import time
from typing import Callable, Deque, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cangui import style
from cangui.plugin_ui import DisclosureSection, FlowLayout, SectionPage, SectionTabs

from . import models
from . import protocol as proto
from .models import CUSTOM_MODEL_NAME, DEFAULT_MODEL_NAME, MitRanges
from .strings import tr


PLUGIN_NAME = "encos_motor"
_SLIDER_STEPS = 1000
_MGMT_COOLDOWN_S = 0.55  # Manual §3.5: >500 ms after zero / ID / comm-mode commands


def _make_dspin(lo: float, hi: float, dec: int, step: float, val: float = 0.0) -> QDoubleSpinBox:
    sb = QDoubleSpinBox()
    sb.setDecimals(dec)
    sb.setRange(lo, hi)
    sb.setSingleStep(step)
    sb.setValue(val)
    return sb


def _make_spin(lo: int, hi: int, val: int = 0) -> QSpinBox:
    sb = QSpinBox()
    sb.setRange(lo, hi)
    sb.setValue(val)
    return sb


def _wrap_pair(label: QWidget, field: QWidget) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    lay.addWidget(label)
    lay.addWidget(field)
    return w


def _wrap_scroll(inner: QWidget) -> QScrollArea:
    sc = QScrollArea()
    sc.setWidgetResizable(True)
    sc.setFrameShape(QScrollArea.Shape.NoFrame)
    sc.setWidget(inner)
    return sc


@dataclass
class _QueuedStep:
    frame_factory: Callable[[], object]
    delay_ms: int = 40
    on_sent: Optional[Callable[[object], None]] = None
    label: str = ""
    expect_kind: str = ""  # "mgmt", "query", "config", "kt_seg"
    expect_code: int = 0


class _ConfigStore:
    """Thin persistent-settings wrapper namespaced under plugin.encos_motor.*."""

    def __init__(self, ctx):
        self._ctx = ctx

    def get(self, key: str, default=None):
        return self._ctx.get_setting(f"{PLUGIN_NAME}.{key}", default)

    def get_int(self, key: str, default: int, lo: int, hi: int) -> int:
        v = self.get(key, default)
        try:
            n = int(v)
        except (TypeError, ValueError):
            return default
        return max(lo, min(hi, n))

    def get_float(self, key: str, default: float, lo: float, hi: float) -> float:
        v = self.get(key, default)
        try:
            f = float(v)
        except (TypeError, ValueError):
            return default
        if not math.isfinite(f):
            return default
        return max(lo, min(hi, f))

    def set(self, key: str, value) -> None:
        self._ctx.set_setting(f"{PLUGIN_NAME}.{key}", value)


class EncosPanel(QWidget):
    """Main plugin panel for ENCOS actuators."""

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self._ctx = ctx
        self._store = _ConfigStore(ctx)
        self._restoring = True

        # Session state
        self._active_ranges = MitRanges()
        self._active_kt = 1.4
        self._periodic_active = False
        self._last_mgmt_sent_at = 0.0
        self._last_rx_at: Optional[float] = None
        self._last_error = 0
        self._last_coil_temp: Optional[float] = None
        self._last_mos_temp: Optional[float] = None
        self._last_brake_open: Optional[bool] = None
        self._uuid_parts: Dict[int, bytes] = {}
        self._pending_query_results: Dict[int, Tuple[str, str]] = {}
        self._apply_queried_ranges = False
        self._collected_ranges: Dict[str, Tuple[float, float]] = {}
        self._collected_kt: Optional[float] = None
        self._pending_id_change: Optional[Tuple[int, int]] = None
        self._pending_zero_id: Optional[int] = None
        self._pending_mgmt_cmd: Optional[int] = None
        self._status_key = "StatusReady"
        self._status_kwargs: dict = {}
        self._status_role = style.FG_DIM

        # Sequential queue for multi-step query / config writes
        self._seq_queue: Deque[_QueuedStep] = deque()
        self._seq_done_msg: Optional[Tuple[str, dict]] = None
        self._seq_timer = QTimer(self)
        self._seq_timer.setSingleShot(True)
        self._seq_timer.timeout.connect(self._run_next_step)

        # Periodic motion TX timer
        self._tx_timer = QTimer(self)
        self._tx_timer.timeout.connect(self._on_periodic_tick)

        # RX age refresh timer
        self._age_timer = QTimer(self)
        self._age_timer.setInterval(500)
        self._age_timer.timeout.connect(self._update_rx_age)

        # Ambiguous 0x27 frame buffer (Mode 0x01 0<pos<2° vs Type 1 DRV fault Err.7)
        self._pending_ambiguous: Optional[object] = None
        self._ambiguous_timer = QTimer(self)
        self._ambiguous_timer.setSingleShot(True)
        self._ambiguous_timer.setInterval(150)
        self._ambiguous_timer.timeout.connect(self._flush_pending_ambiguous)

        # Widgets tracked for i18n refresh
        self._i18n_labels: List[Tuple[QLabel, str]] = []
        self._i18n_buttons: List[Tuple[QPushButton, str]] = []
        self._i18n_groups: List[Tuple[QGroupBox, str]] = []
        self._i18n_checks: List[Tuple[QCheckBox, str]] = []
        self._i18n_disclosures: List[Tuple[DisclosureSection, str]] = []
        self._i18n_pages: List[Tuple[SectionPage, str]] = []
        self._mit_sliders: List[Tuple[QDoubleSpinBox, QSlider, Callable[[], Tuple[float, float]]]] = []

        self._build_ui()
        self._restore_settings()
        self._restoring = False
        self._update_model_info()
        self._update_tx_preview()
        self._update_connection_ui()
        self._age_timer.start()

    # ------------------------------------------------------------------ #
    #  Small UI builders
    # ------------------------------------------------------------------ #
    def _lbl(self, key: str, role: Optional[str] = None, extra: str = "") -> QLabel:
        lb = QLabel(tr(key))
        self._i18n_labels.append((lb, key))
        if role is not None:
            style.set_text_color(lb, role, extra)
        elif extra:
            lb.setStyleSheet(extra)
        return lb

    def _btn(self, key: str, slot, obj_name: str = "") -> QPushButton:
        b = QPushButton(tr(key))
        if obj_name:
            b.setObjectName(obj_name)
        b.clicked.connect(slot)
        self._i18n_buttons.append((b, key))
        return b

    def _grp(self, key: str) -> QGroupBox:
        g = QGroupBox(tr(key))
        self._i18n_groups.append((g, key))
        return g

    def _chk(self, key: str, checked: bool = False) -> QCheckBox:
        c = QCheckBox(tr(key))
        c.setChecked(checked)
        self._i18n_checks.append((c, key))
        return c

    def _disc(self, key: str, expanded: bool = False) -> DisclosureSection:
        d = DisclosureSection(tr(key), expanded=expanded)
        self._i18n_disclosures.append((d, key))
        return d

    def _page(self, key: str) -> SectionPage:
        p = SectionPage(tr(key))
        self._i18n_pages.append((p, key))
        return p

    # ------------------------------------------------------------------ #
    #  Build UI
    # ------------------------------------------------------------------ #
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Top toolbar (wraps cleanly on narrow windows)
        top_w = QWidget()
        top_lay = FlowLayout(top_w)
        top_lay.setSpacing(6)

        self.id_spin = _make_spin(proto.MIN_MOTOR_ID, proto.MAX_MOTOR_ID, 1)
        self.id_spin.setMinimumWidth(64)
        self.id_spin.valueChanged.connect(self._on_motor_id_changed)
        top_lay.addWidget(_wrap_pair(self._lbl("MotorId"), self.id_spin))

        self.model_combo = QComboBox()
        self.model_combo.setMinimumWidth(190)
        self._populate_model_combo()
        self.model_combo.currentIndexChanged.connect(self._on_model_changed)
        top_lay.addWidget(_wrap_pair(self._lbl("Model"), self.model_combo))

        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem(tr("ClassicCan"), False)
        self.fmt_combo.addItem(tr("CanFdBrs"), True)
        self.fmt_combo.currentIndexChanged.connect(self._on_format_changed)
        top_lay.addWidget(_wrap_pair(self._lbl("Transport"), self.fmt_combo))

        top_lay.addWidget(self._btn("DampingStop", self._quick_damping_stop))
        top_lay.addWidget(self._btn("BrakeOpen", lambda: self._quick_em_brake(True)))
        top_lay.addWidget(self._btn("BrakeClose", lambda: self._quick_em_brake(False)))
        root.addWidget(top_w)

        # Telemetry bar
        root.addWidget(self._build_telemetry_box())

        # Main section tabs
        self.main_tabs = SectionTabs()
        self.main_tabs.add_section(self._build_control_page())
        self.main_tabs.add_section(self._build_query_page())
        self.main_tabs.add_section(self._build_config_page())
        self.main_tabs.add_section(self._build_manage_page())
        root.addWidget(self.main_tabs, 1)

        # Status line at bottom
        self.status_lbl = QLabel(tr(self._status_key))
        style.set_text_color(self.status_lbl, self._status_role)
        root.addWidget(self.status_lbl)

    def _populate_model_combo(self) -> None:
        current = self.model_combo.currentData() if self.model_combo.count() else None
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        for m in models.MOTOR_MODELS:
            self.model_combo.addItem(f"[{tr(m.series_key)}] {m.name}", m.name)
        self.model_combo.addItem(tr("CustomModel"), CUSTOM_MODEL_NAME)
        if current is not None:
            idx = self.model_combo.findData(current)
            if idx >= 0:
                self.model_combo.setCurrentIndex(idx)
        self.model_combo.blockSignals(False)

    def _build_telemetry_box(self) -> QGroupBox:
        box = self._grp("Tele.Title")
        grid = QGridLayout(box)
        grid.setContentsMargins(8, 6, 8, 6)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)

        mono = QFont("Monospace")
        mono.setStyleHint(QFont.StyleHint.TypeWriter)

        def _val(text: str = "—") -> QLabel:
            lb = QLabel(text)
            lb.setFont(mono)
            lb.setMinimumWidth(84)
            return lb

        self.tele_pos = _val()
        self.tele_spd = _val()
        self.tele_cur = _val()
        self.tele_tor = _val()
        self.tele_mtemp = _val()
        self.tele_mostemp = _val()
        self.tele_brake = _val()
        self.tele_err = _val(tr("Err.0"))
        style.set_text_color(self.tele_err, style.LOAD_LOW)
        self.tele_fbtype = _val()
        self.tele_rx_age = _val("—")
        self.tele_tx_hex = QLabel("—")
        self.tele_tx_hex.setFont(mono)
        self.tele_rx_hex = QLabel("—")
        self.tele_rx_hex.setFont(mono)

        items = [
            (0, 0, "Tele.Pos", self.tele_pos),
            (0, 2, "Tele.Spd", self.tele_spd),
            (0, 4, "Tele.Cur", self.tele_cur),
            (0, 6, "Tele.EstTor", self.tele_tor),
            (0, 8, "Tele.FbType", self.tele_fbtype),
            (1, 0, "Tele.MotorTemp", self.tele_mtemp),
            (1, 2, "Tele.MosTemp", self.tele_mostemp),
            (1, 4, "Tele.Brake", self.tele_brake),
            (1, 6, "Tele.Error", self.tele_err),
            (1, 8, "Tele.RxAge", self.tele_rx_age),
        ]
        for r, c, key, widget in items:
            grid.addWidget(self._lbl(key, role=style.FG_DIM), r, c)
            grid.addWidget(widget, r, c + 1)

        grid.addWidget(self._lbl("Tele.TxHex", role=style.FG_DIM), 2, 0)
        grid.addWidget(self.tele_tx_hex, 2, 1, 1, 4)
        grid.addWidget(self._lbl("Tele.RxHex", role=style.FG_DIM), 2, 5)
        grid.addWidget(self.tele_rx_hex, 2, 6, 1, 4)

        for c in (1, 3, 5, 7):
            grid.setColumnStretch(c, 1)
        return box

    # ----- Page 1: Motion Control -----
    def _build_control_page(self) -> SectionPage:
        page = self._page("Tab.Control")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(6)

        self.mode_tabs = SectionTabs()
        self.mode_tabs.add_section(self._build_mit_subpage())
        self.mode_tabs.add_section(self._build_pos_subpage())
        self.mode_tabs.add_section(self._build_spd_subpage())
        self.mode_tabs.add_section(self._build_cur_subpage())
        self.mode_tabs.currentChanged.connect(self._on_mode_tab_changed)
        outer.addWidget(self.mode_tabs)

        # Common TX / Periodic bar
        bar_w = QWidget()
        bar = FlowLayout(bar_w)
        bar.setSpacing(6)

        self.ack_combo = QComboBox()
        for k, v in (("Ack.0", 0), ("Ack.1", 1), ("Ack.2", 2), ("Ack.3", 3)):
            self.ack_combo.addItem(tr(k), v)
        self.ack_combo.setCurrentIndex(1)
        self.ack_combo.currentIndexChanged.connect(self._on_ctrl_param_changed)
        self._ack_wrap = _wrap_pair(self._lbl("Ack"), self.ack_combo)
        bar.addWidget(self._ack_wrap)

        self.send_once_btn = self._btn("SendOnce", self._on_send_once, obj_name="primaryBtn")
        bar.addWidget(self.send_once_btn)

        self.period_spin = _make_spin(5, 2000, 20)
        self.period_spin.setSuffix(" ms")
        self.period_spin.valueChanged.connect(self._on_period_changed)
        bar.addWidget(_wrap_pair(self._lbl("PeriodMs"), self.period_spin))

        self.periodic_btn = self._btn("StartPeriodic", self._toggle_periodic, obj_name="toggleBtn")
        self.periodic_btn.setProperty("running", "false")
        bar.addWidget(self.periodic_btn)

        self.stop_on_fault_chk = self._chk("StopOnFault", checked=True)
        self.stop_on_fault_chk.toggled.connect(lambda v: self._store_if_ready("stop_on_fault", v))
        bar.addWidget(self.stop_on_fault_chk)

        bar.addWidget(self._lbl("HeartbeatHint", role=style.FG_DIM))
        outer.addWidget(bar_w)

        # Collapsible active MIT ranges editor
        self.mit_range_disc = self._disc("Mit.RangeBox", expanded=False)
        rg_lay = QGridLayout(self.mit_range_disc.body)
        rg_lay.setContentsMargins(8, 6, 8, 6)
        rg_lay.setHorizontalSpacing(8)
        rg_lay.setVerticalSpacing(4)

        self.active_range_spins: Dict[str, Tuple[QDoubleSpinBox, QDoubleSpinBox]] = {}
        range_rows = [
            ("kp", "KP", 0.0, 2000.0, 1, 1.0),
            ("kd", "KD", 0.0, 500.0, 2, 0.1),
            ("pos", "POS (rad)", -1000.0, 1000.0, 2, 0.5),
            ("spd", "SPD (rad/s)", -1000.0, 1000.0, 2, 1.0),
            ("tor", "TOR (Nm)", -2000.0, 2000.0, 1, 1.0),
            ("cur", "CUR (A)", -2000.0, 2000.0, 1, 1.0),
        ]
        for row_i, (rkey, title, lo, hi, dec, step) in enumerate(range_rows):
            r = row_i // 2
            c = (row_i % 2) * 4
            s_lo = _make_dspin(lo, hi, dec, step)
            s_hi = _make_dspin(lo, hi, dec, step)
            s_lo.valueChanged.connect(self._on_active_range_edited)
            s_hi.valueChanged.connect(self._on_active_range_edited)
            self.active_range_spins[rkey] = (s_lo, s_hi)
            rg_lay.addWidget(QLabel(title), r, c)
            rg_lay.addWidget(s_lo, r, c + 1)
            rg_lay.addWidget(QLabel("~"), r, c + 2)
            rg_lay.addWidget(s_hi, r, c + 3)

        self.active_kt_spin = _make_dspin(0.01, 50.0, 3, 0.05, 1.4)
        self.active_kt_spin.valueChanged.connect(self._on_active_kt_edited)
        rg_lay.addWidget(self._lbl("Mit.KtLabel"), 3, 0)
        rg_lay.addWidget(self.active_kt_spin, 3, 1)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self._btn("Mit.ReadFromMotor", self._read_and_apply_ranges))
        btn_row.addWidget(self._btn("Mit.ResetModel", self._reset_ranges_to_model))
        btn_row.addStretch()
        rg_lay.addLayout(btn_row, 3, 2, 1, 6)
        outer.addWidget(self.mit_range_disc)
        outer.addStretch(1)
        return page

    def _add_mit_slider_row(
        self,
        grid: QGridLayout,
        row: int,
        label_key: str,
        spin: QDoubleSpinBox,
        bounds_fn: Callable[[], Tuple[float, float]],
    ) -> QSlider:
        sl = QSlider(Qt.Orientation.Horizontal)
        sl.setRange(0, _SLIDER_STEPS)
        lo_lb = QLabel()
        hi_lb = QLabel()
        style.set_text_color(lo_lb, style.FG_DIM)
        style.set_text_color(hi_lb, style.FG_DIM)

        def _spin_to_slider(val: float) -> None:
            lo, hi = bounds_fn()
            if hi <= lo:
                return
            pos = round((val - lo) / (hi - lo) * _SLIDER_STEPS)
            sl.blockSignals(True)
            sl.setValue(max(0, min(_SLIDER_STEPS, pos)))
            sl.blockSignals(False)
            self._on_ctrl_param_changed()

        def _slider_to_spin(pos: int) -> None:
            lo, hi = bounds_fn()
            if hi <= lo:
                return
            val = lo + (hi - lo) * pos / _SLIDER_STEPS
            spin.blockSignals(True)
            spin.setValue(val)
            spin.blockSignals(False)
            self._on_ctrl_param_changed()

        spin.valueChanged.connect(_spin_to_slider)
        sl.valueChanged.connect(_slider_to_spin)

        grid.addWidget(self._lbl(label_key), row, 0)
        grid.addWidget(spin, row, 1)
        grid.addWidget(lo_lb, row, 2)
        grid.addWidget(sl, row, 3)
        grid.addWidget(hi_lb, row, 4)

        sl.setProperty("_lo_lb", lo_lb)
        sl.setProperty("_hi_lb", hi_lb)
        self._mit_sliders.append((spin, sl, bounds_fn))
        return sl

    def _build_mit_subpage(self) -> SectionPage:
        p = self._page("Mode.Mit")
        lay = QVBoxLayout(p)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)

        self.mit_kp = _make_dspin(0.0, 500.0, 2, 1.0, 15.0)
        self.mit_kd = _make_dspin(0.0, 5.0, 3, 0.1, 0.5)
        self.mit_pos = _make_dspin(-12.5, 12.5, 3, 0.1, 0.0)
        self.mit_spd = _make_dspin(-18.0, 18.0, 3, 0.5, 0.0)
        self.mit_tor = _make_dspin(-30.0, 30.0, 3, 0.5, 0.0)

        self._add_mit_slider_row(grid, 0, "Mit.Kp", self.mit_kp, lambda: (self._active_ranges.kp_min, self._active_ranges.kp_max))
        self._add_mit_slider_row(grid, 1, "Mit.Kd", self.mit_kd, lambda: (self._active_ranges.kd_min, self._active_ranges.kd_max))
        self._add_mit_slider_row(grid, 2, "Mit.Pos", self.mit_pos, lambda: (self._active_ranges.pos_min, self._active_ranges.pos_max))
        self._add_mit_slider_row(grid, 3, "Mit.Spd", self.mit_spd, lambda: (self._active_ranges.spd_min, self._active_ranges.spd_max))
        self._add_mit_slider_row(grid, 4, "Mit.Tor", self.mit_tor, lambda: (self._active_ranges.tor_min, self._active_ranges.tor_max))
        grid.setColumnStretch(3, 1)
        lay.addLayout(grid)

        presets = QHBoxLayout()
        presets.addWidget(self._btn("Mit.NoLoadPreset", self._apply_mit_noload_preset))
        presets.addWidget(self._btn("Mit.ZeroTarget", self._zero_mit_targets))
        presets.addStretch()
        lay.addLayout(presets)

        self.mit_info_lbl = QLabel()
        self.mit_info_lbl.setWordWrap(True)
        style.set_text_color(self.mit_info_lbl, style.FG_DIM)
        lay.addWidget(self.mit_info_lbl)
        lay.addStretch(1)
        return p

    def _build_pos_subpage(self) -> SectionPage:
        p = self._page("Mode.Pos")
        lay = QVBoxLayout(p)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        self.pos_target = _make_dspin(-36000.0, 36000.0, 2, 10.0, 0.0)
        self.pos_spd = _make_dspin(0.0, 3276.7, 1, 10.0, 50.0)
        self.pos_cur = _make_dspin(0.0, 409.5, 1, 1.0, 10.0)
        for sb in (self.pos_target, self.pos_spd, self.pos_cur):
            sb.valueChanged.connect(self._on_ctrl_param_changed)

        grid.addWidget(self._lbl("Pos.Target"), 0, 0)
        grid.addWidget(self.pos_target, 0, 1)
        grid.addWidget(self._lbl("Pos.Spd"), 1, 0)
        grid.addWidget(self.pos_spd, 1, 1)
        grid.addWidget(self._lbl("Pos.Cur"), 2, 0)
        grid.addWidget(self.pos_cur, 2, 1)
        grid.setColumnStretch(2, 1)
        lay.addLayout(grid)

        hint = self._lbl("Pos.Hint", role=style.FG_DIM)
        hint.setWordWrap(True)
        lay.addWidget(hint)
        lay.addStretch(1)
        return p

    def _build_spd_subpage(self) -> SectionPage:
        p = self._page("Mode.Spd")
        lay = QVBoxLayout(p)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        self.spd_target = _make_dspin(-100000.0, 100000.0, 2, 10.0, 0.0)
        self.spd_cur = _make_dspin(0.0, 6553.5, 1, 1.0, 10.0)
        for sb in (self.spd_target, self.spd_cur):
            sb.valueChanged.connect(self._on_ctrl_param_changed)

        grid.addWidget(self._lbl("Spd.Target"), 0, 0)
        grid.addWidget(self.spd_target, 0, 1)
        grid.addWidget(self._lbl("Spd.Cur"), 1, 0)
        grid.addWidget(self.spd_cur, 1, 1)
        grid.setColumnStretch(2, 1)
        lay.addLayout(grid)

        hint = self._lbl("Spd.Hint", role=style.FG_DIM)
        hint.setWordWrap(True)
        lay.addWidget(hint)
        lay.addStretch(1)
        return p

    def _build_cur_subpage(self) -> SectionPage:
        p = self._page("Mode.Cur")
        lay = QVBoxLayout(p)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        self.cur_sub_combo = QComboBox()
        for i in range(6):
            self.cur_sub_combo.addItem(tr(f"Cur.Sub{i}"), i)
        self.cur_sub_combo.currentIndexChanged.connect(self._on_cur_sub_changed)

        self.cur_value = _make_dspin(-327.68, 327.67, 2, 0.5, 0.0)
        self.cur_value.valueChanged.connect(self._on_ctrl_param_changed)

        self.cur_em_combo = QComboBox()
        self.cur_em_combo.addItem(tr("Cur.EmClose"), 0)
        self.cur_em_combo.addItem(tr("Cur.EmOpen"), 1)
        self.cur_em_combo.currentIndexChanged.connect(self._on_ctrl_param_changed)

        grid.addWidget(self._lbl("Cur.SubMode"), 0, 0)
        grid.addWidget(self.cur_sub_combo, 0, 1)
        self._cur_val_lbl = self._lbl("Cur.Value")
        grid.addWidget(self._cur_val_lbl, 1, 0)
        grid.addWidget(self.cur_value, 1, 1)
        self._cur_em_lbl = self._lbl("Cur.EmState")
        grid.addWidget(self._cur_em_lbl, 2, 0)
        grid.addWidget(self.cur_em_combo, 2, 1)
        grid.setColumnStretch(2, 1)
        lay.addLayout(grid)

        warn = self._lbl("Cur.Warning", role=style.LOAD_MID)
        warn.setWordWrap(True)
        lay.addWidget(warn)
        lay.addStretch(1)
        self._sync_cur_sub_widgets()
        return p

    # ----- Page 2: Parameter Query -----
    def _build_query_page(self) -> SectionPage:
        page = self._page("Tab.Query")
        lay = QVBoxLayout(page)
        lay.setSpacing(6)

        bar_w = QWidget()
        bar = FlowLayout(bar_w)
        bar.setSpacing(6)
        bar.addWidget(self._btn("Qry.All", self._query_all, obj_name="primaryBtn"))
        bar.addWidget(self._btn("Qry.Runtime", lambda: self._query_batch((1, 2, 3, 4, 39))))
        bar.addWidget(self._btn("Qry.Params", lambda: self._query_batch((5, 22, 23, 24, 25, 26, 27, 28, 31, 32, 33, 34, 35, 38))))
        bar.addWidget(self._btn("Qry.Info", lambda: self._query_batch((29, 30, 37))))

        self.qry_kt_group = _make_spin(1, 10, 1)
        self.qry_kt_group.valueChanged.connect(lambda v: self._store_if_ready("qry_kt_group", v))
        bar.addWidget(_wrap_pair(self._lbl("Qry.KtGroup"), self.qry_kt_group))
        bar.addWidget(self._btn("Qry.KtRead", lambda: self._query_kt_segment(self.qry_kt_group.value())))
        bar.addWidget(self._btn("Qry.Clear", self._clear_query_table))
        lay.addWidget(bar_w)

        # Individual quick-query buttons grid
        btn_grid_w = QWidget()
        btn_grid = FlowLayout(btn_grid_w)
        btn_grid.setSpacing(4)
        for qcode in proto.QUERY_CODES:
            if qcode == proto.QRY_KT_SEGMENT:
                continue
            b = self._btn(f"Qry.{qcode}", lambda _=False, c=qcode: self._send_query(c))
            btn_grid.addWidget(b)
        lay.addWidget(btn_grid_w)

        # Results table
        self.qry_table = QTableWidget(0, 4)
        self.qry_table.setHorizontalHeaderLabels([
            tr("Qry.ColCode"), tr("Qry.ColName"), tr("Qry.ColValue"), tr("Qry.ColTime"),
        ])
        self.qry_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.qry_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.qry_table.setAlternatingRowColors(True)
        self.qry_table.verticalHeader().setVisible(False)
        hdr = self.qry_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        lay.addWidget(self.qry_table, 1)
        return page

    # ----- Page 3: Parameter Config -----
    def _build_config_page(self) -> SectionPage:
        page = self._page("Tab.Config")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)

        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setSpacing(6)

        warn = self._lbl("Cfg.Warning", role=style.LOAD_MID)
        warn.setWordWrap(True)
        lay.addWidget(warn)

        # Basic parameters
        basic = self._grp("Cfg.Basic")
        bg = QGridLayout(basic)
        bg.setHorizontalSpacing(8)
        bg.setVerticalSpacing(4)

        self.cfg_accel = _make_dspin(0.0, 20.0, 2, 0.5, 20.0)
        self.cfg_comm = QComboBox()
        self.cfg_comm.addItem(tr("Cfg.Comm0"), proto.COMM_CLASSIC_CAN)
        self.cfg_comm.addItem(tr("Cfg.Comm1"), proto.COMM_CAN_FD)
        self.cfg_comm.addItem(tr("Cfg.Comm2"), proto.COMM_CANOPEN)
        self.cfg_kt = _make_dspin(0.0, 655.35, 2, 0.05, 1.40)
        self.cfg_timeout = _make_spin(0, 65535, 500)
        self.cfg_timeout.setSuffix(" ms")
        self.cfg_zero_off = _make_dspin(-327.68, 327.67, 2, 1.0, 0.0)
        self.cfg_zero_off.setSuffix(" °")

        basic_rows = [
            (0, "Cfg.Accel", self.cfg_accel, proto.QRY_ACCEL,
             lambda: self._write_config(proto.CFG_ACCEL, (self.cfg_accel.value(),))),
            (1, "Cfg.CommMode", self.cfg_comm, None, self._write_comm_mode),
            (2, "Cfg.Kt", self.cfg_kt, proto.QRY_KT,
             lambda: self._write_config(proto.CFG_KT, (self.cfg_kt.value(),))),
            (3, "Cfg.Timeout", self.cfg_timeout, proto.QRY_CAN_TIMEOUT, self._write_timeout),
            (4, "Cfg.ZeroOffset", self.cfg_zero_off, proto.QRY_ZERO_OFFSET,
             lambda: self._write_config(proto.CFG_ZERO_OFFSET, (self.cfg_zero_off.value(),))),
        ]
        for r, key, widget, qcode, write_fn in basic_rows:
            bg.addWidget(self._lbl(key), r, 0)
            bg.addWidget(widget, r, 1)
            if qcode is not None:
                bg.addWidget(self._btn("Cfg.Read", lambda _=False, q=qcode: self._send_query(q)), r, 2)
            bg.addWidget(self._btn("Cfg.Write", write_fn), r, 3)
        bg.setColumnStretch(1, 1)
        lay.addWidget(basic)

        # MIT range config (0x05~0x0A)
        mit_box = self._grp("Cfg.MitBox")
        mg = QGridLayout(mit_box)
        mg.setHorizontalSpacing(8)
        mg.setVerticalSpacing(4)
        self.cfg_mit_spins: Dict[int, Tuple[QDoubleSpinBox, QDoubleSpinBox]] = {}
        mit_rows = [
            (proto.CFG_MIT_KP, proto.QRY_MIT_KP, "KP", 0, 65535, 0, 1.0, 0.0, 500.0),
            (proto.CFG_MIT_KD, proto.QRY_MIT_KD, "KD", 0, 65535, 0, 1.0, 0.0, 5.0),
            (proto.CFG_MIT_POS, proto.QRY_MIT_POS, "POS (rad)", -327.68, 327.67, 2, 0.5, -12.5, 12.5),
            (proto.CFG_MIT_SPD, proto.QRY_MIT_SPD, "SPD (rad/s)", -327.68, 327.67, 2, 1.0, -18.0, 18.0),
            (proto.CFG_MIT_TOR, proto.QRY_MIT_TOR, "TOR (Nm)", -3276.8, 3276.7, 1, 1.0, -30.0, 30.0),
            (proto.CFG_MIT_CUR, proto.QRY_MIT_CUR, "CUR (A)", -3276.8, 3276.7, 1, 1.0, -30.0, 30.0),
        ]
        mg.addWidget(self._lbl("Cfg.Min", role=style.FG_DIM), 0, 1)
        mg.addWidget(self._lbl("Cfg.Max", role=style.FG_DIM), 0, 2)
        for i, (ccode, qcode, title, lo, hi, dec, step, d_lo, d_hi) in enumerate(mit_rows, start=1):
            s_lo = _make_dspin(lo, hi, dec, step, d_lo)
            s_hi = _make_dspin(lo, hi, dec, step, d_hi)
            self.cfg_mit_spins[ccode] = (s_lo, s_hi)
            mg.addWidget(QLabel(f"{title} (0x{ccode:02X})"), i, 0)
            mg.addWidget(s_lo, i, 1)
            mg.addWidget(s_hi, i, 2)
            mg.addWidget(self._btn("Cfg.Read", lambda _=False, q=qcode: self._send_query(q)), i, 3)
            mg.addWidget(
                self._btn("Cfg.Write", lambda _=False, c=ccode, a=s_lo, b=s_hi: self._write_mit_range(c, a.value(), b.value())),
                i, 4,
            )
        act_row = QHBoxLayout()
        act_row.addWidget(self._btn("Cfg.ReadAllMit", self._read_and_apply_ranges))
        act_row.addWidget(self._btn("Cfg.WriteAllMit", self._write_all_mit_ranges))
        act_row.addWidget(self._btn("Cfg.ApplyUi", self._apply_cfg_mit_to_active))
        act_row.addStretch()
        mg.addLayout(act_row, len(mit_rows) + 1, 0, 1, 5)
        lay.addWidget(mit_box)

        # PID config (0x0C~0x0E)
        pid_box = self._grp("Cfg.PidBox")
        pg = QGridLayout(pid_box)
        pg.setHorizontalSpacing(8)
        pg.setVerticalSpacing(4)
        self.cfg_cur_kp = _make_dspin(0.0, 6.5535, 4, 0.001, 0.01)
        self.cfg_cur_ki = _make_dspin(0.0, 6553.5, 1, 1.0, 50.0)
        self.cfg_spd_kp = _make_dspin(0.0, 0.65535, 5, 0.0005, 0.006)
        self.cfg_spd_ki = _make_dspin(0.0, 0.65535, 5, 0.001, 0.1)
        self.cfg_pos_kp = _make_dspin(0.0, 0.65535, 5, 0.0005, 0.006)
        self.cfg_pos_kd = _make_dspin(0.0, 0.65535, 5, 0.00001, 0.00004)
        pid_rows = [
            (0, "Cfg.CurPi", "KP", self.cfg_cur_kp, "KI", self.cfg_cur_ki, proto.CFG_CURRENT_PI, proto.QRY_CURRENT_PI),
            (1, "Cfg.SpdPi", "KP", self.cfg_spd_kp, "KI", self.cfg_spd_ki, proto.CFG_SPEED_PI, proto.QRY_SPEED_PI),
            (2, "Cfg.PosPd", "KP", self.cfg_pos_kp, "KD", self.cfg_pos_kd, proto.CFG_POSITION_PD, proto.QRY_POSITION_PD),
        ]
        for r, key, l1, w1, l2, w2, ccode, qcode in pid_rows:
            pg.addWidget(self._lbl(key), r, 0)
            pg.addWidget(QLabel(l1), r, 1)
            pg.addWidget(w1, r, 2)
            pg.addWidget(QLabel(l2), r, 3)
            pg.addWidget(w2, r, 4)
            pg.addWidget(self._btn("Cfg.Read", lambda _=False, q=qcode: self._send_query(q)), r, 5)
            pg.addWidget(
                self._btn("Cfg.Write", lambda _=False, c=ccode, a=w1, b=w2: self._write_config(c, (a.value(), b.value()))),
                r, 6,
            )
        lay.addWidget(pid_box)

        # Segmented Kt calibration (0x0F / 0x10)
        kt_box = self._grp("Cfg.KtSegBox")
        kg = QGridLayout(kt_box)
        kg.setHorizontalSpacing(8)
        kg.setVerticalSpacing(4)
        self.cfg_kt_cal_mode = QComboBox()
        self.cfg_kt_cal_mode.addItem(tr("Cfg.KtMode0"), proto.KT_CAL_OFF)
        self.cfg_kt_cal_mode.addItem(tr("Cfg.KtMode1"), proto.KT_CAL_SINGLE)
        self.cfg_kt_cal_mode.addItem(tr("Cfg.KtMode2"), proto.KT_CAL_DUAL)
        kg.addWidget(self._lbl("Cfg.KtCalMode"), 0, 0)
        kg.addWidget(self.cfg_kt_cal_mode, 0, 1, 1, 2)
        kg.addWidget(self._btn("Cfg.Read", lambda: self._send_query(proto.QRY_KT_CAL_ENABLE)), 0, 3)
        kg.addWidget(
            self._btn("Cfg.Write", lambda: self._write_config(proto.CFG_KT_CAL_ENABLE, (self.cfg_kt_cal_mode.currentData(),))),
            0, 4,
        )

        self.cfg_kt_group = _make_spin(1, 10, 1)
        self.cfg_kt_vals = [_make_dspin(0.0, 40.95, 2, 0.05, 2.50) for _ in range(4)]
        kg.addWidget(self._lbl("Cfg.KtGroup"), 1, 0)
        kg.addWidget(self.cfg_kt_group, 1, 1)
        kg.addWidget(self._btn("Cfg.Read", lambda: self._query_kt_segment(self.cfg_kt_group.value())), 1, 3)
        kg.addWidget(self._btn("Cfg.Write", self._write_kt_segment), 1, 4)
        for i, sb in enumerate(self.cfg_kt_vals):
            kg.addWidget(QLabel(f"Kt{i + 1}"), 2, i)
            kg.addWidget(sb, 3, i)
        kt_note = self._lbl("Cfg.KtNote", role=style.FG_DIM)
        kt_note.setWordWrap(True)
        kg.addWidget(kt_note, 4, 0, 1, 5)
        lay.addWidget(kt_box)
        lay.addStretch(1)

        outer.addWidget(_wrap_scroll(inner))
        return page

    # ----- Page 4: ID & Zero Management (0x7FF) -----
    def _build_manage_page(self) -> SectionPage:
        page = self._page("Tab.Manage")
        lay = QVBoxLayout(page)
        lay.setSpacing(6)

        hint = self._lbl("Mgmt.Hint", role=style.FG_DIM)
        hint.setWordWrap(True)
        lay.addWidget(hint)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        # Query ID
        qbox = self._grp("Mgmt.IdQueryBox")
        ql = QHBoxLayout(qbox)
        ql.addWidget(self._btn("Mgmt.QueryIdBtn", self._mgmt_query_id, obj_name="primaryBtn"))
        self.mgmt_auto_use_id = self._chk("Mgmt.UseFoundId", checked=True)
        self.mgmt_auto_use_id.toggled.connect(lambda v: self._store_if_ready("mgmt_auto_use_id", v))
        ql.addWidget(self.mgmt_auto_use_id)
        ql.addStretch()
        grid.addWidget(qbox, 0, 0)

        # Zero point
        zbox = self._grp("Mgmt.ZeroBox")
        zl = FlowLayout(zbox)
        zl.setSpacing(6)
        zl.addWidget(self._btn("Mgmt.ZeroNoOffset", lambda: self._mgmt_set_zero(with_offset=False)))
        self.mgmt_zero_off = _make_dspin(-327.68, 327.67, 2, 1.0, 0.0)
        self.mgmt_zero_off.setSuffix(" °")
        zl.addWidget(_wrap_pair(self._lbl("Mgmt.ZeroOffsetVal"), self.mgmt_zero_off))
        zl.addWidget(self._btn("Mgmt.ZeroWithOffset", lambda: self._mgmt_set_zero(with_offset=True)))
        grid.addWidget(zbox, 0, 1)

        # Set ID
        sbox = self._grp("Mgmt.SetIdBox")
        sl = FlowLayout(sbox)
        sl.setSpacing(6)
        self.mgmt_old_id = _make_spin(proto.MIN_MOTOR_ID, proto.MAX_MOTOR_ID, 1)
        self.mgmt_new_id = _make_spin(proto.MIN_MOTOR_ID, proto.MAX_MOTOR_ID, 2)
        sl.addWidget(_wrap_pair(self._lbl("Mgmt.OldId"), self.mgmt_old_id))
        sl.addWidget(self._btn("Mgmt.SyncOldId", lambda: self.mgmt_old_id.setValue(self.id_spin.value())))
        sl.addWidget(_wrap_pair(self._lbl("Mgmt.NewId"), self.mgmt_new_id))
        sl.addWidget(self._btn("Mgmt.SetIdBtn", self._mgmt_set_id))
        grid.addWidget(sbox, 1, 0)

        # Reset ID
        rbox = self._grp("Mgmt.ResetBox")
        rl = QVBoxLayout(rbox)
        rw = self._lbl("Mgmt.ResetWarn", role=style.LOAD_MID)
        rw.setWordWrap(True)
        rl.addWidget(rw)
        rl.addWidget(self._btn("Mgmt.ResetBtn", self._mgmt_reset_id))
        grid.addWidget(rbox, 1, 1)

        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)

        # Event log
        lbox = self._grp("Mgmt.LogBox")
        ll = QVBoxLayout(lbox)
        top_log = QHBoxLayout()
        top_log.addStretch()
        top_log.addWidget(self._btn("Mgmt.ClearLog", lambda: self.log_view.clear()))
        ll.addLayout(top_log)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(400)
        mono = QFont("Monospace")
        mono.setStyleHint(QFont.StyleHint.TypeWriter)
        self.log_view.setFont(mono)
        ll.addWidget(self.log_view, 1)
        lay.addWidget(lbox, 1)
        return page

    # ------------------------------------------------------------------ #
    #  Settings persistence (UI-only restore, never sends CAN frames)
    # ------------------------------------------------------------------ #
    def _store_if_ready(self, key: str, value) -> None:
        if not self._restoring:
            self._store.set(key, value)

    def _restore_settings(self) -> None:
        mid = self._store.get_int("motor_id", 1, proto.MIN_MOTOR_ID, proto.MAX_MOTOR_ID)
        self.id_spin.setValue(mid)
        self.mgmt_old_id.setValue(mid)

        model_name = self._store.get("model", DEFAULT_MODEL_NAME)
        if not isinstance(model_name, str):
            model_name = DEFAULT_MODEL_NAME
        idx = self.model_combo.findData(model_name)
        if idx < 0:
            idx = self.model_combo.findData(DEFAULT_MODEL_NAME)
        if idx >= 0:
            self.model_combo.setCurrentIndex(idx)

        use_fd = bool(self._store.get("use_fd", False))
        fidx = self.fmt_combo.findData(use_fd)
        if fidx >= 0:
            self.fmt_combo.setCurrentIndex(fidx)

        # Ranges & Kt
        model = models.MODEL_MAP.get(self.model_combo.currentData())
        fallback_ranges = model.ranges if model else MitRanges()
        if self.model_combo.currentData() == CUSTOM_MODEL_NAME:
            self._active_ranges = MitRanges.from_json(self._store.get("custom_ranges"), fallback_ranges)
            self._active_kt = self._store.get_float("custom_kt", fallback_ranges.tor_max / max(1.0, fallback_ranges.cur_max), 0.01, 50.0)
        else:
            self._active_ranges = fallback_ranges
            self._active_kt = model.kt if model else 1.4
        self._push_active_ranges_to_ui()

        # Mode tab & control values
        self.mode_tabs.setCurrentIndex(self._store.get_int("mode_tab", 0, 0, 3))
        self.ack_combo.setCurrentIndex(self._store.get_int("ack", 1, 0, 3))
        self.period_spin.setValue(self._store.get_int("period_ms", 20, 5, 2000))
        self.stop_on_fault_chk.setChecked(bool(self._store.get("stop_on_fault", True)))
        self.mgmt_auto_use_id.setChecked(bool(self._store.get("mgmt_auto_use_id", True)))
        self.qry_kt_group.setValue(self._store.get_int("qry_kt_group", 1, 1, 10))

        self.mit_kp.setValue(self._store.get_float("mit_kp", 15.0, self._active_ranges.kp_min, self._active_ranges.kp_max))
        self.mit_kd.setValue(self._store.get_float("mit_kd", 0.5, self._active_ranges.kd_min, self._active_ranges.kd_max))
        self.mit_pos.setValue(self._store.get_float("mit_pos", 0.0, self._active_ranges.pos_min, self._active_ranges.pos_max))
        self.mit_spd.setValue(self._store.get_float("mit_spd", 0.0, self._active_ranges.spd_min, self._active_ranges.spd_max))
        self.mit_tor.setValue(self._store.get_float("mit_tor", 0.0, self._active_ranges.tor_min, self._active_ranges.tor_max))

        self.pos_target.setValue(self._store.get_float("pos_target", 0.0, -36000.0, 36000.0))
        self.pos_spd.setValue(self._store.get_float("pos_spd", 50.0, 0.0, 3276.7))
        self.pos_cur.setValue(self._store.get_float("pos_cur", 10.0, 0.0, 409.5))

        self.spd_target.setValue(self._store.get_float("spd_target", 0.0, -100000.0, 100000.0))
        self.spd_cur.setValue(self._store.get_float("spd_cur", 10.0, 0.0, 6553.5))

        self.cur_sub_combo.setCurrentIndex(self._store.get_int("cur_sub", 0, 0, 5))
        self.cur_value.setValue(self._store.get_float("cur_value", 0.0, -327.68, 327.67))
        self.cur_em_combo.setCurrentIndex(self._store.get_int("cur_em", 0, 0, 1))
        self._sync_cur_sub_widgets()
        self._sync_ack_visibility()

    def _save_control_settings(self) -> None:
        if self._restoring:
            return
        self._store.set("mode_tab", self.mode_tabs.currentIndex())
        self._store.set("ack", self.ack_combo.currentIndex())
        self._store.set("mit_kp", self.mit_kp.value())
        self._store.set("mit_kd", self.mit_kd.value())
        self._store.set("mit_pos", self.mit_pos.value())
        self._store.set("mit_spd", self.mit_spd.value())
        self._store.set("mit_tor", self.mit_tor.value())
        self._store.set("pos_target", self.pos_target.value())
        self._store.set("pos_spd", self.pos_spd.value())
        self._store.set("pos_cur", self.pos_cur.value())
        self._store.set("spd_target", self.spd_target.value())
        self._store.set("spd_cur", self.spd_cur.value())
        self._store.set("cur_sub", self.cur_sub_combo.currentIndex())
        self._store.set("cur_value", self.cur_value.value())
        self._store.set("cur_em", self.cur_em_combo.currentIndex())

    # ------------------------------------------------------------------ #
    #  Range / Model helpers
    # ------------------------------------------------------------------ #
    def _push_active_ranges_to_ui(self) -> None:
        r = self._active_ranges
        pairs = {
            "kp": (r.kp_min, r.kp_max),
            "kd": (r.kd_min, r.kd_max),
            "pos": (r.pos_min, r.pos_max),
            "spd": (r.spd_min, r.spd_max),
            "tor": (r.tor_min, r.tor_max),
            "cur": (r.cur_min, r.cur_max),
        }
        for key, (lo, hi) in pairs.items():
            s_lo, s_hi = self.active_range_spins[key]
            s_lo.blockSignals(True)
            s_hi.blockSignals(True)
            s_lo.setValue(lo)
            s_hi.setValue(hi)
            s_lo.blockSignals(False)
            s_hi.blockSignals(False)

        self.active_kt_spin.blockSignals(True)
        self.active_kt_spin.setValue(self._active_kt)
        self.active_kt_spin.blockSignals(False)

        for spin, sl, bounds_fn in self._mit_sliders:
            lo, hi = bounds_fn()
            spin.blockSignals(True)
            spin.setRange(lo, hi)
            spin.setValue(min(max(spin.value(), lo), hi))
            spin.blockSignals(False)
            lo_lb = sl.property("_lo_lb")
            hi_lb = sl.property("_hi_lb")
            if lo_lb is not None:
                lo_lb.setText(f"{lo:g}")
            if hi_lb is not None:
                hi_lb.setText(f"{hi:g}")
            if hi > lo:
                pos = round((spin.value() - lo) / (hi - lo) * _SLIDER_STEPS)
                sl.blockSignals(True)
                sl.setValue(max(0, min(_SLIDER_STEPS, pos)))
                sl.blockSignals(False)

    def _update_model_info(self) -> None:
        name = self.model_combo.currentData()
        model = models.MODEL_MAP.get(name)
        if model is None:
            self.mit_info_lbl.setText(tr("Mit.Note", kt=f"{self._active_kt:g}", inertia="—"))
            return
        kt_text = model.kt_note if model.kt_note else f"{model.kt:g}"
        text = tr("Mit.Note", kt=kt_text, inertia=f"{model.inertia_kg_mm2:g}")
        if model.kd50_note:
            text += " " + tr("Mit.Kd50Note")
        self.mit_info_lbl.setText(text)

    def _on_model_changed(self) -> None:
        if self._restoring:
            return
        name = self.model_combo.currentData()
        self._store.set("model", name)
        model = models.MODEL_MAP.get(name)
        if model is not None:
            self._active_ranges = model.ranges
            self._active_kt = model.kt
            self._push_active_ranges_to_ui()
            # Also reflect model defaults into config MIT range spinboxes
            self._push_ranges_to_cfg_spins(model.ranges)
            self.cfg_kt.setValue(model.kt)
        self._update_model_info()
        self._update_tx_preview()

    def _reset_ranges_to_model(self) -> None:
        name = self.model_combo.currentData()
        model = models.MODEL_MAP.get(name)
        if model is None:
            return
        self._active_ranges = model.ranges
        self._active_kt = model.kt
        self._push_active_ranges_to_ui()
        self._update_model_info()
        self._update_tx_preview()
        self._set_status("StatusRangesApplied", role=style.LOAD_LOW)

    def _push_ranges_to_cfg_spins(self, r: MitRanges) -> None:
        mapping = {
            proto.CFG_MIT_KP: (r.kp_min, r.kp_max),
            proto.CFG_MIT_KD: (r.kd_min, r.kd_max),
            proto.CFG_MIT_POS: (r.pos_min, r.pos_max),
            proto.CFG_MIT_SPD: (r.spd_min, r.spd_max),
            proto.CFG_MIT_TOR: (r.tor_min, r.tor_max),
            proto.CFG_MIT_CUR: (r.cur_min, r.cur_max),
        }
        for ccode, (lo, hi) in mapping.items():
            s_lo, s_hi = self.cfg_mit_spins[ccode]
            s_lo.setValue(lo)
            s_hi.setValue(hi)

    def _on_active_range_edited(self) -> None:
        if self._restoring:
            return
        vals: Dict[str, float] = {}
        for key, (s_lo, s_hi) in self.active_range_spins.items():
            if s_lo.value() >= s_hi.value():
                return
            vals[f"{key}_min"] = s_lo.value()
            vals[f"{key}_max"] = s_hi.value()
        self._active_ranges = MitRanges(**vals)
        self._mark_custom_model()
        self._push_active_ranges_to_ui()
        self._update_tx_preview()

    def _on_active_kt_edited(self, value: float) -> None:
        if self._restoring:
            return
        self._active_kt = value
        self._mark_custom_model()
        self._update_model_info()

    def _mark_custom_model(self) -> None:
        idx = self.model_combo.findData(CUSTOM_MODEL_NAME)
        if idx >= 0 and self.model_combo.currentIndex() != idx:
            self.model_combo.blockSignals(True)
            self.model_combo.setCurrentIndex(idx)
            self.model_combo.blockSignals(False)
            self._store.set("model", CUSTOM_MODEL_NAME)
        self._store.set("custom_ranges", self._active_ranges.to_json())
        self._store.set("custom_kt", self._active_kt)

    def _apply_cfg_mit_to_active(self) -> None:
        vals: Dict[str, float] = {}
        code_map = {
            proto.CFG_MIT_KP: "kp",
            proto.CFG_MIT_KD: "kd",
            proto.CFG_MIT_POS: "pos",
            proto.CFG_MIT_SPD: "spd",
            proto.CFG_MIT_TOR: "tor",
            proto.CFG_MIT_CUR: "cur",
        }
        for ccode, name in code_map.items():
            s_lo, s_hi = self.cfg_mit_spins[ccode]
            if s_lo.value() >= s_hi.value():
                self._set_status("StatusInvalid", role=style.FG_ERROR, detail=f"0x{ccode:02X} min >= max")
                return
            vals[f"{name}_min"] = s_lo.value()
            vals[f"{name}_max"] = s_hi.value()
        self._active_ranges = MitRanges(**vals)
        self._mark_custom_model()
        self._push_active_ranges_to_ui()
        self._update_tx_preview()
        self._set_status("StatusRangesApplied", role=style.LOAD_LOW)

    # ------------------------------------------------------------------ #
    #  Control event handlers
    # ------------------------------------------------------------------ #
    def _on_motor_id_changed(self, value: int) -> None:
        self._clear_pending_ambiguous()
        if not self._restoring:
            self._store.set("motor_id", value)
        self._update_tx_preview()

    def _on_format_changed(self) -> None:
        if not self._restoring:
            self._store.set("use_fd", bool(self.fmt_combo.currentData()))
        self._update_tx_preview()

    def _on_mode_tab_changed(self) -> None:
        self._sync_ack_visibility()
        self._save_control_settings()
        self._update_tx_preview()

    def _on_cur_sub_changed(self) -> None:
        self._sync_cur_sub_widgets()
        self._save_control_settings()
        self._update_tx_preview()

    def _sync_cur_sub_widgets(self) -> None:
        sub = self.cur_sub_combo.currentData()
        is_em = sub == proto.SUB_EM_BRAKE
        is_damp = sub == proto.SUB_DAMPING_BRAKE
        self.cur_value.setEnabled(not is_em and not is_damp)
        self._cur_val_lbl.setEnabled(not is_em and not is_damp)
        self.cur_em_combo.setVisible(is_em)
        self._cur_em_lbl.setVisible(is_em)
        if sub == proto.SUB_TORQUE:
            self.cur_value.setSuffix(" Nm")
        else:
            self.cur_value.setSuffix(" A")
        self._sync_ack_visibility()

    def _sync_ack_visibility(self) -> None:
        if not hasattr(self, "_ack_wrap"):
            return
        is_mit = self.mode_tabs.currentIndex() == 0
        is_em = self.mode_tabs.currentIndex() == 3 and self.cur_sub_combo.currentData() == proto.SUB_EM_BRAKE
        self._ack_wrap.setEnabled(not is_mit and not is_em)

    def _on_ctrl_param_changed(self) -> None:
        self._save_control_settings()
        self._update_tx_preview()

    def _on_period_changed(self, value: int) -> None:
        self._store_if_ready("period_ms", value)
        if self._periodic_active:
            self._tx_timer.setInterval(value)

    def _apply_mit_noload_preset(self) -> None:
        self.mit_kp.setValue(15.0)
        self.mit_kd.setValue(0.5)
        self.mit_spd.setValue(0.0)
        self.mit_tor.setValue(0.0)

    def _zero_mit_targets(self) -> None:
        self.mit_pos.setValue(0.0)
        self.mit_spd.setValue(0.0)
        self.mit_tor.setValue(0.0)

    # ------------------------------------------------------------------ #
    #  CAN frame building & safety checks
    # ------------------------------------------------------------------ #
    def _use_fd(self) -> bool:
        return bool(self.fmt_combo.currentData())

    def _check_can_ready(self) -> bool:
        if not self._ctx.is_connected():
            self._set_status("StatusDisconnected", role=style.FG_ERROR)
            return False
        if self._use_fd() and not self._ctx.is_fd_mode():
            self._set_status("StatusNeedFd", role=style.FG_ERROR)
            return False
        return True

    def _build_active_control_frame(self):
        mid = self.id_spin.value()
        fd = self._use_fd()
        ack = int(self.ack_combo.currentData())
        tab = self.mode_tabs.currentIndex()
        if tab == 0:
            return proto.frame_mit_control(
                mid,
                self.mit_kp.value(),
                self.mit_kd.value(),
                self.mit_pos.value(),
                self.mit_spd.value(),
                self.mit_tor.value(),
                self._active_ranges,
                fd,
            )
        if tab == 1:
            return proto.frame_servo_position(
                mid, self.pos_target.value(), self.pos_spd.value(), self.pos_cur.value(), ack, fd
            )
        if tab == 2:
            return proto.frame_servo_speed(
                mid, self.spd_target.value(), self.spd_cur.value(), ack, fd
            )
        sub = int(self.cur_sub_combo.currentData())
        val = float(self.cur_em_combo.currentData()) if sub == proto.SUB_EM_BRAKE else self.cur_value.value()
        return proto.frame_current_torque_brake(mid, sub, val, ack, fd)

    def _update_tx_preview(self) -> None:
        try:
            frame = self._build_active_control_frame()
        except ValueError as exc:
            self.tele_tx_hex.setText(str(exc))
            return
        self.tele_tx_hex.setText(f"0x{frame.can_id:03X}: {proto.format_hex(frame.data)}")

    def _send_and_show(self, frame, *, quiet: bool = False) -> None:
        self._ctx.send_frame(frame)
        self.tele_tx_hex.setText(f"0x{frame.can_id:03X}: {proto.format_hex(frame.data)}")
        if not quiet:
            self._set_status(
                "StatusSent", role=style.FG_ACCENT,
                can_id=frame.can_id, hex=proto.format_hex(frame.data),
            )

    def _on_send_once(self) -> None:
        if not self._check_can_ready():
            return
        try:
            frame = self._build_active_control_frame()
        except ValueError as exc:
            self._set_status("StatusInvalid", role=style.FG_ERROR, detail=str(exc))
            return
        self._send_and_show(frame)

    def _toggle_periodic(self) -> None:
        if self._periodic_active:
            self._stop_periodic()
            return
        if not self._check_can_ready():
            return
        try:
            frame = self._build_active_control_frame()
        except ValueError as exc:
            self._set_status("StatusInvalid", role=style.FG_ERROR, detail=str(exc))
            return
        period = self.period_spin.value()
        self._periodic_active = True
        self._tx_timer.start(period)
        self._sync_periodic_button()
        self._ctx.send_frame(frame)
        self._set_status("StatusPeriodicOn", role=style.LOAD_LOW, period=period, can_id=frame.can_id)
        self._log(f"Periodic TX started ({period} ms, ID 0x{frame.can_id:03X})")

    def _stop_periodic(self, reason_key: Optional[str] = None, **kwargs) -> None:
        if not self._periodic_active:
            return
        self._tx_timer.stop()
        self._periodic_active = False
        self._sync_periodic_button()
        if reason_key:
            self._set_status(reason_key, role=style.FG_ERROR, **kwargs)
        else:
            self._set_status("StatusPeriodicOff", role=style.FG_DIM)
        self._log("Periodic TX stopped")

    def _sync_periodic_button(self) -> None:
        self.periodic_btn.setText(tr("StopPeriodic") if self._periodic_active else tr("StartPeriodic"))
        self.periodic_btn.setProperty("running", "true" if self._periodic_active else "false")
        self.periodic_btn.style().unpolish(self.periodic_btn)
        self.periodic_btn.style().polish(self.periodic_btn)

    def _on_periodic_tick(self) -> None:
        if not self._ctx.is_connected():
            self._stop_periodic("StatusDisconnected")
            return
        if self._use_fd() and not self._ctx.is_fd_mode():
            self._stop_periodic("StatusNeedFd")
            return
        try:
            frame = self._build_active_control_frame()
        except ValueError as exc:
            self._stop_periodic("StatusInvalid", detail=str(exc))
            return
        # Update preview and transmit without flooding logs/status bar
        self.tele_tx_hex.setText(f"0x{frame.can_id:03X}: {proto.format_hex(frame.data)}")
        self._ctx.send_frame(frame)

    def _quick_damping_stop(self) -> None:
        self._stop_periodic()
        if not self._check_can_ready():
            return
        frame = proto.frame_current_torque_brake(
            self.id_spin.value(), proto.SUB_DAMPING_BRAKE, 0.0, 1, self._use_fd()
        )
        self._send_and_show(frame)
        self._log(f"TX Damping Brake -> ID {self.id_spin.value()} [{proto.format_hex(frame.data)}]")

    def _quick_em_brake(self, release: bool) -> None:
        if not self._check_can_ready():
            return
        frame = proto.frame_current_torque_brake(
            self.id_spin.value(), proto.SUB_EM_BRAKE, 1.0 if release else 0.0, 1, self._use_fd()
        )
        self._send_and_show(frame)
        state = "RELEASE" if release else "LOCK"
        self._log(f"TX EM Brake {state} -> ID {self.id_spin.value()} [{proto.format_hex(frame.data)}]")

    # ------------------------------------------------------------------ #
    #  Sequential multi-frame queue
    # ------------------------------------------------------------------ #
    def _enqueue_steps(self, steps: List[_QueuedStep], done_msg: Optional[Tuple[str, dict]] = None) -> None:
        if not self._check_can_ready():
            return
        if self._seq_queue or self._seq_timer.isActive():
            self._set_status("StatusBusy", role=style.LOAD_MID)
            return
        self._seq_queue.extend(steps)
        self._seq_done_msg = done_msg
        self._run_next_step()

    def _run_next_step(self) -> None:
        if not self._seq_queue:
            if self._seq_done_msg:
                key, kw = self._seq_done_msg
                self._seq_done_msg = None
                self._set_status(key, role=style.LOAD_LOW, **kw)
            return
        if not self._ctx.is_connected():
            self._seq_queue.clear()
            self._seq_done_msg = None
            self._set_status("StatusDisconnected", role=style.FG_ERROR)
            return
        step = self._seq_queue.popleft()
        try:
            frame = step.frame_factory()
        except ValueError as exc:
            self._seq_queue.clear()
            self._seq_done_msg = None
            self._set_status("StatusInvalid", role=style.FG_ERROR, detail=str(exc))
            return
        self._send_and_show(frame, quiet=True)
        if step.on_sent:
            step.on_sent(frame)
        self._seq_timer.start(step.delay_ms)

    # ------------------------------------------------------------------ #
    #  Query handlers
    # ------------------------------------------------------------------ #
    def _send_query(self, qcode: int) -> None:
        if not self._check_can_ready():
            return
        if qcode == proto.QRY_UUID:
            self._uuid_parts.clear()
        try:
            frame = proto.frame_query_param(self.id_spin.value(), qcode, self._use_fd())
        except ValueError as exc:
            self._set_status("StatusInvalid", role=style.FG_ERROR, detail=str(exc))
            return
        self._send_and_show(frame)

    def _query_kt_segment(self, group: int) -> None:
        if not self._check_can_ready():
            return
        try:
            frame = proto.frame_query_param(
                self.id_spin.value(), proto.QRY_KT_SEGMENT, self._use_fd(), group_index=group
            )
        except ValueError as exc:
            self._set_status("StatusInvalid", role=style.FG_ERROR, detail=str(exc))
            return
        self._send_and_show(frame)

    def _query_batch(self, codes: Tuple[int, ...], *, apply_ranges: bool = False, done_key: str = "StatusQueryDone") -> None:
        self._apply_queried_ranges = apply_ranges
        if apply_ranges:
            self._pending_query_results.clear()
        steps = []
        for code in codes:
            if code == proto.QRY_UUID:
                self._uuid_parts.clear()
            steps.append(
                _QueuedStep(
                    frame_factory=lambda c=code: proto.frame_query_param(
                        self.id_spin.value(), c, self._use_fd()
                    ),
                    delay_ms=50,
                    label=f"QRY {code}",
                )
            )
        self._enqueue_steps(steps, done_msg=(done_key, {}))

    def _query_all(self) -> None:
        codes = tuple(c for c in proto.QUERY_CODES if c != proto.QRY_KT_SEGMENT)
        self._query_batch(codes)

    def _read_and_apply_ranges(self) -> None:
        codes = (
            proto.QRY_KT,
            proto.QRY_MIT_KP, proto.QRY_MIT_KD,
            proto.QRY_MIT_POS, proto.QRY_MIT_SPD,
            proto.QRY_MIT_TOR, proto.QRY_MIT_CUR,
        )
        self._collected_ranges: Dict[str, Tuple[float, float]] = {}
        self._collected_kt: Optional[float] = None
        self._query_batch(codes, apply_ranges=True, done_key="StatusRangesLoaded")

    def _clear_query_table(self) -> None:
        self.qry_table.setRowCount(0)

    def _upsert_query_row(self, code_key: str, name_text: str, value_text: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        for r in range(self.qry_table.rowCount()):
            item = self.qry_table.item(r, 0)
            if item is not None and item.text() == code_key:
                self.qry_table.item(r, 1).setText(name_text)
                self.qry_table.item(r, 2).setText(value_text)
                self.qry_table.item(r, 3).setText(ts)
                return
        r = self.qry_table.rowCount()
        self.qry_table.insertRow(r)
        self.qry_table.setItem(r, 0, QTableWidgetItem(code_key))
        self.qry_table.setItem(r, 1, QTableWidgetItem(name_text))
        self.qry_table.setItem(r, 2, QTableWidgetItem(value_text))
        self.qry_table.setItem(r, 3, QTableWidgetItem(ts))

    # ------------------------------------------------------------------ #
    #  Config handlers
    # ------------------------------------------------------------------ #
    def _confirm(self, key: str, **kwargs) -> bool:
        return (
            QMessageBox.question(self, tr("Confirm.Title"), tr(key, **kwargs))
            == QMessageBox.StandardButton.Yes
        )

    def _write_config(self, code: int, values: Tuple[float, ...], *, confirm_key: Optional[str] = None, **confirm_kw) -> None:
        if not self._check_can_ready():
            return
        if confirm_key and not self._confirm(confirm_key, **confirm_kw):
            return
        if code == proto.CFG_COMM_MODE:
            if not self._check_mgmt_cooldown():
                return
        try:
            frame = proto.frame_config_param(self.id_spin.value(), code, values, self._use_fd())
        except ValueError as exc:
            self._set_status("StatusInvalid", role=style.FG_ERROR, detail=str(exc))
            return
        if code == proto.CFG_COMM_MODE:
            self._last_mgmt_sent_at = time.monotonic()
        self._send_and_show(frame)
        self._log(f"TX Config 0x{code:02X} -> ID {self.id_spin.value()} [{proto.format_hex(frame.data)}]")

    def _write_comm_mode(self) -> None:
        mode = int(self.cfg_comm.currentData())
        mode_text = self.cfg_comm.currentText()
        self._write_config(
            proto.CFG_COMM_MODE,
            (mode,),
            confirm_key="Confirm.CommMode",
            mid=self.id_spin.value(),
            mode=mode_text,
        )

    def _write_timeout(self) -> None:
        ms = self.cfg_timeout.value()
        if ms == 0 and not self._confirm("Confirm.DisableTimeout"):
            return
        self._write_config(proto.CFG_CAN_TIMEOUT, (ms,))

    def _write_mit_range(self, code: int, lo: float, hi: float) -> None:
        self._write_config(
            code, (lo, hi),
            confirm_key="Confirm.WriteRange",
            mid=self.id_spin.value(), code=code,
        )

    def _write_all_mit_ranges(self) -> None:
        if not self._check_can_ready():
            return
        if not self._confirm("Confirm.WriteAllMit", mid=self.id_spin.value()):
            return
        steps = []
        for ccode, (s_lo, s_hi) in self.cfg_mit_spins.items():
            lo, hi = s_lo.value(), s_hi.value()
            if lo >= hi:
                self._set_status("StatusInvalid", role=style.FG_ERROR, detail=f"0x{ccode:02X} min >= max")
                return
            steps.append(
                _QueuedStep(
                    frame_factory=lambda c=ccode, a=lo, b=hi: proto.frame_config_param(
                        self.id_spin.value(), c, (a, b), self._use_fd()
                    ),
                    delay_ms=60,
                )
            )
        self._enqueue_steps(steps, done_msg=("StatusConfigBatchDone", {}))

    def _write_kt_segment(self) -> None:
        if not self._check_can_ready():
            return
        grp = self.cfg_kt_group.value()
        vals = [sb.value() for sb in self.cfg_kt_vals]
        try:
            frame = proto.frame_config_kt_segment(self.id_spin.value(), grp, vals, self._use_fd())
        except ValueError as exc:
            self._set_status("StatusInvalid", role=style.FG_ERROR, detail=str(exc))
            return
        self._send_and_show(frame)
        self._log(f"TX Kt Seg G{grp} {vals} -> ID {self.id_spin.value()} [{proto.format_hex(frame.data)}]")

    # ------------------------------------------------------------------ #
    #  Management (0x7FF) handlers
    # ------------------------------------------------------------------ #
    def _check_mgmt_cooldown(self) -> bool:
        elapsed = time.monotonic() - self._last_mgmt_sent_at
        if elapsed < _MGMT_COOLDOWN_S:
            self._set_status("StatusMgmtCooldown", role=style.LOAD_MID)
            return False
        return True

    def _mgmt_query_id(self) -> None:
        if not self._check_can_ready():
            return
        frame = proto.frame_query_id(self._use_fd())
        self._pending_mgmt_cmd = 0x82
        self._send_and_show(frame)
        self._log(f"TX Query ID [0x7FF: {proto.format_hex(frame.data)}]")

    def _mgmt_set_zero(self, *, with_offset: bool) -> None:
        if not self._check_can_ready() or not self._check_mgmt_cooldown():
            return
        mid = self.id_spin.value()
        off = self.mgmt_zero_off.value() if with_offset else None
        ok = (
            self._confirm("Confirm.ZeroOff", mid=mid, off=off)
            if with_offset
            else self._confirm("Confirm.Zero", mid=mid)
        )
        if not ok:
            return
        try:
            frame = proto.frame_zero_point(mid, self._use_fd(), offset_deg=off)
        except ValueError as exc:
            self._set_status("StatusInvalid", role=style.FG_ERROR, detail=str(exc))
            return
        self._pending_mgmt_cmd = 0x03
        self._pending_zero_id = mid
        self._last_mgmt_sent_at = time.monotonic()
        self._send_and_show(frame)
        self._log(f"TX Zero Point ID {mid} (offset={off}) [0x7FF: {proto.format_hex(frame.data)}]")

    def _mgmt_set_id(self) -> None:
        if not self._check_can_ready() or not self._check_mgmt_cooldown():
            return
        old_id = self.mgmt_old_id.value()
        new_id = self.mgmt_new_id.value()
        if not self._confirm("Confirm.SetId", old=old_id, new=new_id):
            return
        try:
            frame = proto.frame_set_id(old_id, new_id, self._use_fd())
        except ValueError as exc:
            self._set_status("StatusInvalid", role=style.FG_ERROR, detail=str(exc))
            return
        self._pending_mgmt_cmd = 0x04
        self._pending_id_change = (old_id, new_id)
        self._last_mgmt_sent_at = time.monotonic()
        self._send_and_show(frame)
        self._log(f"TX Set ID {old_id} -> {new_id} [0x7FF: {proto.format_hex(frame.data)}]")

    def _mgmt_reset_id(self) -> None:
        if not self._check_can_ready() or not self._check_mgmt_cooldown():
            return
        if not self._confirm("Confirm.ResetId"):
            return
        frame = proto.frame_reset_id(self._use_fd())
        self._pending_mgmt_cmd = 0x05
        self._last_mgmt_sent_at = time.monotonic()
        self._send_and_show(frame)
        self._log(f"TX Reset ID -> 1 [0x7FF: {proto.format_hex(frame.data)}]")

    # ------------------------------------------------------------------ #
    #  Incoming CAN frames
    # ------------------------------------------------------------------ #
    def _clear_pending_ambiguous(self) -> None:
        self._ambiguous_timer.stop()
        self._pending_ambiguous = None

    def _flush_pending_ambiguous(self) -> None:
        pending = self._pending_ambiguous
        self._pending_ambiguous = None
        if pending is None or pending.can_id != self.id_spin.value():
            return
        fb = proto.parse_feedback(pending, self._active_ranges)
        if fb is not None:
            self._handle_feedback(fb)

    def on_frames(self, frames) -> None:
        active_id = self.id_spin.value()
        motor_frames = []
        for frame in frames:
            if getattr(frame, "is_tx", False) or getattr(frame, "is_error", False):
                continue
            if frame.extended or frame.rtr:
                continue

            if frame.can_id == proto.MANAGEMENT_ID:
                reply = proto.parse_management_reply(frame)
                if reply is not None:
                    self._handle_management_reply(reply, frame.data)
                continue

            if frame.can_id != active_id:
                continue

            motor_frames.append(frame)

        if not motor_frames:
            return

        if self._pending_ambiguous is not None:
            self._ambiguous_timer.stop()
            pending = self._pending_ambiguous
            self._pending_ambiguous = None
            if not proto.is_paired_control_response(pending, motor_frames[0]):
                fb = proto.parse_feedback(pending, self._active_ranges)
                if fb is not None:
                    self._handle_feedback(fb)

        for i, frame in enumerate(motor_frames):
            if proto.is_ambiguous_servo_pos_cmd(frame):
                if i + 1 < len(motor_frames):
                    if proto.is_paired_control_response(frame, motor_frames[i + 1]):
                        continue
                else:
                    self._pending_ambiguous = frame
                    self._ambiguous_timer.start(150)
                    continue
            fb = proto.parse_feedback(frame, self._active_ranges)
            if fb is not None:
                self._handle_feedback(fb)

    def _handle_management_reply(self, reply: proto.ManagementReply, raw: bytes) -> None:
        self.tele_rx_hex.setText(f"0x7FF: {proto.format_hex(raw)}")
        self._last_rx_at = time.monotonic()
        if reply.cmd == 0x82:
            if reply.ok and reply.motor_id is not None:
                self._set_status("StatusIdFound", role=style.LOAD_LOW, motor_id=reply.motor_id)
                self._log(f"RX Query ID -> {reply.motor_id} [{proto.format_hex(raw)}]")
                if self.mgmt_auto_use_id.isChecked():
                    self.id_spin.setValue(reply.motor_id)
                    self.mgmt_old_id.setValue(reply.motor_id)
            else:
                self._set_status("StatusIdNotFound", role=style.FG_ERROR)
                self._log(f"RX Query ID failed [{proto.format_hex(raw)}]")
            self._pending_mgmt_cmd = None
            return

        if reply.cmd == 0x05 and reply.ok:
            self._set_status("StatusIdReset", role=style.LOAD_LOW)
            self._log(f"RX Reset ID OK -> 1 [{proto.format_hex(raw)}]")
            self.id_spin.setValue(1)
            self.mgmt_old_id.setValue(1)
            self._pending_mgmt_cmd = None
            return

        if reply.cmd == 0x03 and reply.ok:
            self._set_status("StatusZeroOk", role=style.LOAD_LOW, motor_id=reply.motor_id)
            self._log(f"RX Zero OK for ID {reply.motor_id} [{proto.format_hex(raw)}]")
            self._pending_mgmt_cmd = None
            self._pending_zero_id = None
            return

        if reply.cmd == 0x04 and reply.ok:
            self._set_status("StatusIdChanged", role=style.LOAD_LOW, new_id=reply.motor_id)
            self._log(f"RX Set ID OK -> {reply.motor_id} [{proto.format_hex(raw)}]")
            if reply.motor_id is not None:
                self.id_spin.setValue(reply.motor_id)
                self.mgmt_old_id.setValue(reply.motor_id)
            self._pending_mgmt_cmd = None
            self._pending_id_change = None
            return

        if reply.cmd == 0x00 and not reply.ok:
            if self._pending_mgmt_cmd == 0x03:
                self._set_status("StatusZeroFail", role=style.FG_ERROR, motor_id=reply.motor_id)
            else:
                self._set_status("StatusConfigFail", role=style.FG_ERROR, code=self._pending_mgmt_cmd or 0)
            self._log(f"RX Mgmt FAIL for ID {reply.motor_id} [{proto.format_hex(raw)}]")
            self._pending_mgmt_cmd = None

    def _handle_feedback(self, fb: proto.Feedback) -> None:
        self._last_rx_at = time.monotonic()
        self.tele_rx_hex.setText(f"0x{fb.motor_id:03X}: {proto.format_hex(fb.raw)}")
        self.tele_fbtype.setText(
            f"0x{fb.kind:02X}" if fb.kind in (0xEE, 0xFE) else f"T{fb.kind}"
        )

        # Update fault display on types 1..6
        if fb.kind in (1, 2, 3, 4, 5, 6):
            self._last_error = fb.error
            self._render_error_label()
            if fb.error != 0 and self._periodic_active and self.stop_on_fault_chk.isChecked():
                self._stop_periodic("StatusErrorStop", err=self._error_text(fb.error))
                self._log(f"Auto-stopped periodic TX due to fault {fb.error}: {self._error_text(fb.error)}")

        if fb.kind == 1:
            pos_rad, spd_rad_s, cur_a, m_temp, mos_temp = fb.values
            self.tele_pos.setText(f"{pos_rad:+.3f} rad ({math.degrees(pos_rad):+.1f}°)")
            self.tele_spd.setText(f"{spd_rad_s:+.2f} rad/s ({spd_rad_s * 60 / (2 * math.pi):+.1f} rpm)")
            self.tele_cur.setText(f"{cur_a:+.2f} A")
            self.tele_tor.setText(f"{cur_a * self._active_kt:+.2f} Nm")
            self._set_coil_temp(m_temp)
            self._set_mos_temp(mos_temp)
        elif fb.kind == 2:
            pos_deg, cur_a, m_temp = fb.values
            self.tele_pos.setText(f"{pos_deg:+.2f}° ({math.radians(pos_deg):+.3f} rad)")
            self.tele_cur.setText(f"{cur_a:+.2f} A")
            self.tele_tor.setText(f"{cur_a * self._active_kt:+.2f} Nm")
            self._set_coil_temp(m_temp)
        elif fb.kind == 3:
            spd_rpm, cur_a, m_temp = fb.values
            self.tele_spd.setText(f"{spd_rpm:+.1f} rpm ({spd_rpm * 2 * math.pi / 60:+.2f} rad/s)")
            self.tele_cur.setText(f"{cur_a:+.2f} A")
            self.tele_tor.setText(f"{cur_a * self._active_kt:+.2f} Nm")
            self._set_coil_temp(m_temp)
        elif fb.kind == 4:
            ok = bool(fb.values[0])
            if ok:
                self._set_status("StatusConfigOk", role=style.LOAD_LOW, code=fb.code)
            else:
                self._set_status("StatusConfigFail", role=style.FG_ERROR, code=fb.code)
            self._log(f"RX Config T4 code=0x{fb.code:02X} ok={ok} [{proto.format_hex(fb.raw)}]")
        elif fb.kind == 5:
            self._handle_query_reply(fb.code, fb.values)
        elif fb.kind == 6:
            self._last_brake_open = bool(fb.values[0])
            self._render_brake_label()
            self._log(f"RX Brake state: {'OPEN' if self._last_brake_open else 'CLOSED'}")
        elif fb.kind == 0xFE:
            self._handle_config_echo(fb.code, fb.values)
            self._set_status("StatusConfigOk", role=style.LOAD_LOW, code=fb.code)
            self._log(f"RX Config Echo 0x{fb.code:02X} -> {fb.values}")
        elif fb.kind == 0xEE:
            kt_mode = fb.code
            group_idx, kt1, kt2, kt3, kt4 = fb.values
            if 0 <= kt_mode <= 2:
                idx = self.cfg_kt_cal_mode.findData(kt_mode)
                if idx >= 0:
                    self.cfg_kt_cal_mode.setCurrentIndex(idx)
            if 1 <= group_idx <= 10:
                self.cfg_kt_group.setValue(group_idx)
            for sb, val in zip(self.cfg_kt_vals, (kt1, kt2, kt3, kt4)):
                sb.setValue(val)
            txt = f"Mode={kt_mode}, G{group_idx}: {kt1:.2f}, {kt2:.2f}, {kt3:.2f}, {kt4:.2f}"
            self._upsert_query_row(f"36/G{group_idx}", tr("Qry.36"), txt)
            self._log(f"RX Kt Seg {txt}")

    def _handle_config_echo(self, cfg_code: int, values: tuple) -> None:
        if cfg_code == proto.CFG_ACCEL:
            self.cfg_accel.setValue(values[0])
        elif cfg_code == proto.CFG_COMM_MODE:
            idx = self.cfg_comm.findData(int(values[0]))
            if idx >= 0:
                self.cfg_comm.setCurrentIndex(idx)
        elif cfg_code == proto.CFG_KT:
            self.cfg_kt.setValue(values[0])
        elif cfg_code in self.cfg_mit_spins:
            s_lo, s_hi = self.cfg_mit_spins[cfg_code]
            s_lo.setValue(values[0])
            s_hi.setValue(values[1])
        elif cfg_code == proto.CFG_CAN_TIMEOUT:
            self.cfg_timeout.setValue(int(values[0]))
        elif cfg_code == proto.CFG_CURRENT_PI:
            self.cfg_cur_kp.setValue(values[0])
            self.cfg_cur_ki.setValue(values[1])
        elif cfg_code == proto.CFG_SPEED_PI:
            self.cfg_spd_kp.setValue(values[0])
            self.cfg_spd_ki.setValue(values[1])
        elif cfg_code == proto.CFG_POSITION_PD:
            self.cfg_pos_kp.setValue(values[0])
            self.cfg_pos_kd.setValue(values[1])
        elif cfg_code == proto.CFG_KT_CAL_ENABLE:
            idx = self.cfg_kt_cal_mode.findData(int(values[0]))
            if idx >= 0:
                self.cfg_kt_cal_mode.setCurrentIndex(idx)
        elif cfg_code == proto.CFG_ZERO_OFFSET:
            self.cfg_zero_off.setValue(values[0])

    def _handle_query_reply(self, qcode: int, values: tuple) -> None:
        # Sync matching config fields
        if qcode in proto.QUERY_TO_CONFIG:
            self._handle_config_echo(proto.QUERY_TO_CONFIG[qcode], values)

        # Format value text for the query table
        if qcode == proto.QRY_POS:
            txt = f"{values[0]:.3f} °"
        elif qcode == proto.QRY_SPD:
            txt = f"{values[0]:.3f} rpm"
        elif qcode == proto.QRY_CUR:
            txt = f"{values[0]:.3f} A"
        elif qcode == proto.QRY_POWER:
            txt = f"{values[0]:.3f} W"
        elif qcode == proto.QRY_ACCEL:
            txt = f"{values[0]:.2f} rad/s²"
        elif qcode == proto.QRY_KT:
            txt = f"{values[0]:.2f} Nm/A"
            if self._apply_queried_ranges:
                self._collected_kt = values[0]
        elif qcode in proto.RANGE_QUERY_FIELDS:
            lo, hi = values
            txt = f"{lo:g} ~ {hi:g}"
            if self._apply_queried_ranges:
                self._collected_ranges[proto.RANGE_QUERY_FIELDS[qcode]] = (lo, hi)
                self._maybe_finish_range_apply()
        elif qcode == proto.QRY_UUID:
            part_idx, chunk = values
            self._uuid_parts[part_idx] = chunk
            ordered = [self._uuid_parts[i].hex().upper() for i in (1, 2, 3) if i in self._uuid_parts]
            txt = " ".join(ordered)
        elif qcode == proto.QRY_VERSION:
            hw, sw = values
            txt = f"HW {hw} / SW {sw}"
        elif qcode == proto.QRY_CAN_TIMEOUT:
            txt = f"{int(values[0])} ms"
        elif qcode in (proto.QRY_CURRENT_PI, proto.QRY_SPEED_PI):
            txt = f"KP={values[0]:g}, KI={values[1]:g}"
        elif qcode == proto.QRY_POSITION_PD:
            txt = f"KP={values[0]:g}, KD={values[1]:g}"
        elif qcode == proto.QRY_KT_CAL_ENABLE:
            txt = f"raw={int(values[0])}"
        elif qcode == proto.QRY_BRAKE_STATE:
            self._last_brake_open = bool(values[0])
            self._render_brake_label()
            txt = tr("Tele.BrakeOpen") if values[0] else tr("Tele.BrakeClosed")
        elif qcode == proto.QRY_ZERO_OFFSET:
            txt = f"{values[0]:.2f} °"
        elif qcode == proto.QRY_ENCODER_ANGLE:
            cal, raw_a, cal_a = values
            st = tr("Qry.CalOn") if cal else tr("Qry.CalOff")
            txt = f"cal={st}, raw={raw_a:.2f}°, calibrated={cal_a:.2f}°"
        else:
            txt = str(values)

        self._upsert_query_row(str(qcode), tr(f"Qry.{qcode}"), txt)

    def _maybe_finish_range_apply(self) -> None:
        needed = {"kp", "kd", "pos", "spd", "tor", "cur"}
        if not needed.issubset(self._collected_ranges.keys()):
            return
        r = MitRanges(
            kp_min=self._collected_ranges["kp"][0],
            kp_max=self._collected_ranges["kp"][1],
            kd_min=self._collected_ranges["kd"][0],
            kd_max=self._collected_ranges["kd"][1],
            pos_min=self._collected_ranges["pos"][0],
            pos_max=self._collected_ranges["pos"][1],
            spd_min=self._collected_ranges["spd"][0],
            spd_max=self._collected_ranges["spd"][1],
            tor_min=self._collected_ranges["tor"][0],
            tor_max=self._collected_ranges["tor"][1],
            cur_min=self._collected_ranges["cur"][0],
            cur_max=self._collected_ranges["cur"][1],
        )
        self._active_ranges = r
        if self._collected_kt is not None and self._collected_kt > 0:
            self._active_kt = self._collected_kt
        self._apply_queried_ranges = False
        self._collected_ranges.clear()
        self._collected_kt = None
        self._mark_custom_model()
        self._push_active_ranges_to_ui()
        self._update_model_info()
        self._update_tx_preview()

    # ------------------------------------------------------------------ #
    #  Telemetry styling & helpers
    # ------------------------------------------------------------------ #
    def _error_text(self, code: int) -> str:
        if code in proto.ERROR_CODES:
            return tr(f"Err.{code}")
        return f"0x{code:02X}"

    def _render_error_label(self) -> None:
        self.tele_err.setText(self._error_text(self._last_error))
        color = style.LOAD_LOW if self._last_error == 0 else style.FG_ERROR
        style.set_text_color(self.tele_err, color)

    def _set_coil_temp(self, temp: float) -> None:
        self._last_coil_temp = temp
        self.tele_mtemp.setText(f"{temp:.1f} °C")
        if temp >= proto.COIL_TEMP_DERATE:
            style.set_text_color(self.tele_mtemp, style.FG_ERROR)
        elif temp >= proto.COIL_TEMP_WARN:
            style.set_text_color(self.tele_mtemp, style.LOAD_MID)
        else:
            style.set_text_color(self.tele_mtemp, style.FG_TEXT)

    def _set_mos_temp(self, temp: float) -> None:
        self._last_mos_temp = temp
        self.tele_mostemp.setText(f"{temp:.1f} °C")
        if temp >= proto.MOS_TEMP_FAULT:
            style.set_text_color(self.tele_mostemp, style.FG_ERROR)
        elif temp >= proto.MOS_TEMP_WARN:
            style.set_text_color(self.tele_mostemp, style.LOAD_MID)
        else:
            style.set_text_color(self.tele_mostemp, style.FG_TEXT)

    def _render_brake_label(self) -> None:
        if self._last_brake_open is None:
            self.tele_brake.setText("—")
        else:
            self.tele_brake.setText(tr("Tele.BrakeOpen") if self._last_brake_open else tr("Tele.BrakeClosed"))

    def _update_rx_age(self) -> None:
        if self._last_rx_at is None:
            self.tele_rx_age.setText("—")
            return
        age = time.monotonic() - self._last_rx_at
        if age < 1.0:
            self.tele_rx_age.setText(f"{int(age * 1000)} ms")
        else:
            self.tele_rx_age.setText(f"{age:.1f} s")

    def _set_status(self, key: str, role: Optional[str] = None, **kwargs) -> None:
        self._status_key = key
        self._status_kwargs = kwargs
        if role is not None:
            self._status_role = role
        self.status_lbl.setText(tr(key, **kwargs))
        style.set_text_color(self.status_lbl, self._status_role)

    def _log(self, line: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.log_view.appendPlainText(f"[{ts}] {line}")

    def _update_connection_ui(self) -> None:
        connected = self._ctx.is_connected()
        if not connected:
            self._stop_periodic("StatusDisconnected")
            self._seq_queue.clear()
            self._seq_timer.stop()
            self._set_status("StatusDisconnected", role=style.FG_DIM)
        else:
            self._set_status("StatusConnected", role=style.LOAD_LOW)

    # ------------------------------------------------------------------ #
    #  Plugin lifecycle hooks
    # ------------------------------------------------------------------ #
    def on_connect(self) -> None:
        self._update_connection_ui()

    def on_disconnect(self) -> None:
        self._clear_pending_ambiguous()
        self._update_connection_ui()

    def shutdown(self) -> None:
        self._clear_pending_ambiguous()
        self._stop_periodic()
        self._seq_queue.clear()
        self._seq_timer.stop()
        self._age_timer.stop()

    def refresh_language(self) -> None:
        for lb, key in self._i18n_labels:
            lb.setText(tr(key))
        for b, key in self._i18n_buttons:
            b.setText(tr(key))
        for g, key in self._i18n_groups:
            g.setTitle(tr(key))
        for c, key in self._i18n_checks:
            c.setText(tr(key))
        for d, key in self._i18n_disclosures:
            d.setTitle(tr(key))
        for p, key in self._i18n_pages:
            p.setTitle(tr(key))

        self._populate_model_combo()
        self._sync_combo_texts(self.fmt_combo, ("ClassicCan", "CanFdBrs"))
        self._sync_combo_texts(self.ack_combo, ("Ack.0", "Ack.1", "Ack.2", "Ack.3"))
        self._sync_combo_texts(self.cur_sub_combo, tuple(f"Cur.Sub{i}" for i in range(6)))
        self._sync_combo_texts(self.cur_em_combo, ("Cur.EmClose", "Cur.EmOpen"))
        self._sync_combo_texts(self.cfg_comm, ("Cfg.Comm0", "Cfg.Comm1", "Cfg.Comm2"))
        self._sync_combo_texts(self.cfg_kt_cal_mode, ("Cfg.KtMode0", "Cfg.KtMode1", "Cfg.KtMode2"))

        self.qry_table.setHorizontalHeaderLabels([
            tr("Qry.ColCode"), tr("Qry.ColName"), tr("Qry.ColValue"), tr("Qry.ColTime"),
        ])
        for r in range(self.qry_table.rowCount()):
            code_item = self.qry_table.item(r, 0)
            if code_item is None:
                continue
            code_txt = code_item.text()
            if code_txt.startswith("36/"):
                self.qry_table.item(r, 1).setText(tr("Qry.36"))
            elif code_txt.isdigit():
                self.qry_table.item(r, 1).setText(tr(f"Qry.{code_txt}"))

        self._sync_periodic_button()
        self._update_model_info()
        self._render_error_label()
        self._render_brake_label()
        self.status_lbl.setText(tr(self._status_key, **self._status_kwargs))

    @staticmethod
    def _sync_combo_texts(combo: QComboBox, keys: Tuple[str, ...]) -> None:
        for i, key in enumerate(keys):
            if i < combo.count():
                combo.setItemText(i, tr(key))

    def refresh_theme(self) -> None:
        self._render_error_label()
        if self._last_coil_temp is not None:
            self._set_coil_temp(self._last_coil_temp)
        if self._last_mos_temp is not None:
            self._set_mos_temp(self._last_mos_temp)
        style.set_text_color(self.status_lbl, self._status_role)
