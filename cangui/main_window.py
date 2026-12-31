"""CANable 2.5 主窗口。"""
from __future__ import annotations

import os
import csv
import json
import logging
import time
from typing import Optional

from PySide6.QtCore import QEvent, Qt, QTimer, QThread, Slot, QSignalBlocker, QSize
from PySide6.QtGui import QAction, QActionGroup, QKeySequence, QShortcut, QIcon
from PySide6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QMenu, QApplication,
                                QLabel, QComboBox, QPushButton, QSplitter, QFrame,
                                QListWidget, QListWidgetItem, QTabWidget, QTabBar,
                                QDockWidget, QStatusBar, QFileDialog,
                                QMessageBox, QGroupBox, QFormLayout,
                                QCheckBox, QToolButton, QSizePolicy)

from canable_sdk import ZDTCanable, CANFrame
from . import style
from .i18n import _, get_language, set_language
from .worker import CANWorker
from .trace import TracePanel
from .send import SendPanel
from .filters import FilterPanel
from .plugin_host import PluginHost
from . import icons as icon_lib

logger = logging.getLogger("cangui.main_window")


class _WorkspaceTabs(QTabWidget):
    """Inactive plugin pages must not impose their height on the trace view."""

    def __init__(self):
        super().__init__()
        self.currentChanged.connect(lambda _index: self.updateGeometry())

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        page = self.currentWidget()
        if page is None:
            return hint
        page_height = max(page.minimumHeight(), page.minimumSizeHint().height())
        return QSize(hint.width(), page_height + self.tabBar().sizeHint().height() + 6)


# --------------------------------------------------------------------------- #
#  主窗口
# --------------------------------------------------------------------------- #
class MainWindow(QMainWindow):
    APP_NAME = "CANable2.5"
    ORG_NAME = "canable"
    WINDOW_TITLE = "CANable 2.5"

    BITRATES = [10_000, 20_000, 50_000, 100_000, 125_000, 250_000,
                333_000, 500_000, 800_000, 1_000_000]
    # Saved settings use indices. Append to these lists to preserve them.
    NOMINAL_SAMPLE_POINTS = (("Left.Sample87", 0.875), ("Left.Sample75", 0.75),
                             ("Left.Sample67", 0.667), ("Left.Sample50", 0.50),
                             ("Left.Sample80", 0.80), ("Left.Sample625", 0.625),
                             ("Left.Sample70", 0.70), ("Left.Sample85", 0.85),
                             ("Left.Sample90", 0.90))
    DATA_SAMPLE_POINTS = (("Left.Sample75", 0.75), ("Left.Sample875", 0.875),
                          ("Left.Sample67", 0.667), ("Left.Sample50", 0.50),
                          ("Left.Sample625", 0.625), ("Left.Sample78125", 0.78125),
                          ("Left.Sample80", 0.80), ("Left.Sample8125", 0.8125),
                          ("Left.Sample84375", 0.84375))

    def __init__(self):
        super().__init__()
        style.apply_style(QApplication.instance())
        self.setWindowTitle("CANable 2.5")
        self.resize(1400, 850)
        self.setDockOptions(self.dockOptions() & ~QMainWindow.AnimatedDocks)

        self._settings_dirty = False
        self._settings_timer = QTimer(self)
        self._settings_timer.setSingleShot(True)
        self._settings_timer.timeout.connect(self._flush_settings)

        # 状态
        self._connected = False
        self._disconnecting = False  # 异步断开进行中，阻止重连
        self._close_pending = False
        self._worker: Optional[CANWorker] = None
        self._worker_thread: Optional[QThread] = None
        self._frame_count = 0
        self._drop_log_ts = 0.0      # 批量截断日志节流
        self._last_load = 0.0
        self._last_fps = 0
        self._error_stats = {
            "total": 0, "tx_fail": 0, "rx_fail": 0, "bus_err": 0,
            "by_reason": {}, "last_error": "",
        }
        self._noack_warning = False
        self._noack_timer = QTimer(self)
        self._noack_timer.setSingleShot(True)
        self._noack_timer.timeout.connect(self._clear_noack)
        self._bus_error_clear_timer = QTimer(self)
        self._bus_error_clear_timer.setSingleShot(True)
        self._bus_error_clear_timer.timeout.connect(self._clear_bus_error_label)
        self._connected_msg = ""
        self._settings = {}
        self._active_device: Optional[dict] = None
        self._device_details: Optional[tuple[str, Optional[dict]]] = None
        self._data_sample_preference = 0.75
        self._nominal_timing = None
        self._data_timing = None

        # 批量帧刷新定时器（主线程）
        # 25ms 间隔（40Hz）：降低电机闭环控制与 Trace 刷新延迟
        self._batch_timer = QTimer(self)
        self._batch_timer.timeout.connect(self._on_batch_frames)
        self._batch_timer.start(25)

        self.__init_ui()
        # 插件宿主：在 UI 构建完成后加载所有插件
        self.plugins = PluginHost(self)
        # Block signals during programmatic plugin tab activation to avoid
        # overwriting saved active_tab before _restore_active_tab reads it
        self._center_tabs.blockSignals(True)
        try:
            self.plugins.load_all()
        finally:
            self._center_tabs.blockSignals(False)
        # 恢复上次选中的中心 Tab（在插件加载完成后调用，确保插件 tab 已就绪）
        self._restore_active_tab()

    def _settings_path(self):
        return os.path.join(os.path.dirname(self.send_panel.csv_path()), "settings.json")

    def _set(self, key, value):
        self._settings[key] = value
        if not self._settings_dirty:
            self._settings_dirty = True
            self._settings_timer.start(2000)

    def _flush_settings(self):
        if not self._settings_dirty:
            return
        self._settings_dirty = False
        self._settings_timer.stop()
        path = self._settings_path()
        tmp_path = f"{path}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self._settings, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, path)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass

    def _get(self, key, default=None):
        return self._settings.get(key, default)

    def __init_ui(self):
        self._build_ui()
        self._build_menubar()
        self._build_statusbar()
        self._wire_signals()
        self._restore_settings()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        # 中心：Tab
        self.trace_panel  = TracePanel(self)
        # 暂停/继续状态即时持久化（2s 防抖），并在关闭时一并写入
        self.trace_panel.pause_btn.toggled.connect(
            lambda checked: self._set("paused", checked))
        center_tabs = _WorkspaceTabs()
        center_tabs.setObjectName("centerTabs")
        center_tabs.setDocumentMode(True)
        center_tabs.setUsesScrollButtons(True)
        center_tabs.setTabsClosable(True)
        center_tabs.tabCloseRequested.connect(self._on_tab_close_requested)
        center_tabs.addTab(self.trace_panel, _("Trace.TabLabel"))
        # Trace 是内置 Tab，不允许关闭：移除其右侧关闭按钮
        center_tabs.tabBar().setTabButton(0, QTabBar.RightSide, None)
        # 为 Trace tab 设置稳定 key，用于记忆上次选中的 tab
        center_tabs.tabBar().setTabData(0, "trace")
        # 用户切换 tab 时保存当前 tab 的 key 到 settings
        center_tabs.currentChanged.connect(self._on_center_tab_changed)
        self._center_tabs = center_tabs

        # 左侧配置栏；沿用 Qt 标准窗口和布局，无额外绘制/投影开销。
        left_inner = self._build_left_panel()
        left_card = QFrame()
        left_card.setObjectName("sidebarCard")
        left_card_lay = QVBoxLayout(left_card)
        left_card_lay.setContentsMargins(0, 0, 0, 0)
        left_card_lay.setSpacing(0)
        left_card_lay.addWidget(left_inner)
        self._left_inner = left_inner

        # 主分割
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.addWidget(left_card)
        self.splitter.addWidget(center_tabs)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([264, 1120])
        self.splitter.setHandleWidth(8)
        self.splitter.setChildrenCollapsible(False)
        left_card.setMinimumWidth(230)
        left_card.setMaximumWidth(320)
        workspace = QWidget()
        workspace.setObjectName("workspace")
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(10, 8, 2, 4)
        workspace_layout.addWidget(self.splitter)
        self.setCentralWidget(workspace)
        self._left_card = left_card

        # 底部 Send Dock
        self.send_panel = SendPanel(self)
        self.send_dock = QDockWidget(_("Window.SendMessages"), self)
        self.send_dock.setObjectName("SendDock")
        self.send_dock.setWidget(self.send_panel)
        self.send_dock.setFeatures(
            QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetClosable)
        self.send_dock.setAllowedAreas(Qt.BottomDockWidgetArea | Qt.RightDockWidgetArea)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.send_dock)

        # 右侧 Filter Dock
        self.filter_panel = FilterPanel(self)
        self.filter_dock = QDockWidget(_("Window.Filters"), self)
        self.filter_dock.setObjectName("FilterDock")
        self.filter_dock.setWidget(self.filter_panel)
        self.filter_dock.setFeatures(
            QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetClosable)
        self.filter_dock.setAllowedAreas(Qt.RightDockWidgetArea | Qt.BottomDockWidgetArea)
        self.addDockWidget(Qt.RightDockWidgetArea, self.filter_dock)
        self.resizeDocks([self.filter_dock], [300], Qt.Horizontal)
        self.resizeDocks([self.send_dock], [230], Qt.Vertical)

    def _toggle_maximize(self):
        """切换最大化/还原。"""
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _build_left_panel(self) -> QFrame:
        w = QFrame()
        w.setObjectName("sidebar")
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(10)

        brand = QHBoxLayout()
        brand.setContentsMargins(8, 4, 4, 4)
        brand.setSpacing(10)
        logo = QLabel()
        logo_icon = QIcon(os.path.join(os.path.dirname(__file__), "logo.svg"))
        logo.setPixmap(logo_icon.pixmap(QSize(34, 34), self.devicePixelRatioF()))
        brand.addWidget(logo)
        brand_text = QVBoxLayout()
        brand_text.setSpacing(2)
        self._app_title = QLabel(_("App.Title"))
        self._app_title.setObjectName("appTitle")
        self._app_subtitle = QLabel(_("App.Transport"))
        self._app_subtitle.setObjectName("appSubtitle")
        brand_text.addWidget(self._app_title)
        brand_text.addWidget(self._app_subtitle)
        brand.addLayout(brand_text, 1)
        layout.addLayout(brand)

        # 总线配置
        self._bus_box = QGroupBox(_("Left.Bus"))
        bf = QFormLayout(self._bus_box)
        bf.setContentsMargins(11, 12, 11, 12)
        bf.setHorizontalSpacing(8)
        bf.setVerticalSpacing(8)
        bf.setRowWrapPolicy(QFormLayout.DontWrapRows)
        bf.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.bitrate_combo = QComboBox()
        bps = _("Left.BPS")
        for b in self.BITRATES:
            self.bitrate_combo.addItem(f"{b:,} {bps}", b)
        self.bitrate_combo.setCurrentText(f"500,000 {bps}")
        self._lbl_bitrate = QLabel(_("Left.Bitrate"))
        bf.addRow(self._lbl_bitrate, self.bitrate_combo)

        # CAN FD 选项
        self._lbl_canmode = QLabel(_("Left.CANMode"))
        self.fd_chk = QCheckBox(_("Left.CANFD"))
        self.fd_chk.toggled.connect(self._on_fd_toggle)
        bf.addRow(self._lbl_canmode, self.fd_chk)

        self.data_bitrate_combo = QComboBox()
        bps = _("Left.BPS")
        self.data_bitrate_combo.addItem(f"1,000,000 {bps}", 1_000_000)
        self.data_bitrate_combo.addItem(f"2,000,000 {bps}", 2_000_000)
        self.data_bitrate_combo.addItem(f"4,000,000 {bps}", 4_000_000)
        self.data_bitrate_combo.addItem(f"5,000,000 {bps}", 5_000_000)
        self.data_bitrate_combo.addItem(f"8,000,000 {bps}", 8_000_000)
        self.data_bitrate_combo.setEnabled(False)
        self._lbl_data_bitrate = QLabel(_("Left.DataBitrate"))
        self._lbl_data_bitrate.setEnabled(False)
        bf.addRow(self._lbl_data_bitrate, self.data_bitrate_combo)

        self.data_sample_combo = QComboBox()
        for key, sample_point in self.DATA_SAMPLE_POINTS:
            self.data_sample_combo.addItem(_(key), sample_point)
        self.data_sample_combo.setEnabled(False)
        self._lbl_data_sample = QLabel(_("Left.DataSamplePoint"))
        self._lbl_data_sample.setEnabled(False)
        bf.addRow(self._lbl_data_sample, self.data_sample_combo)

        self.sample_combo = QComboBox()
        for key, sample_point in self.NOMINAL_SAMPLE_POINTS:
            self.sample_combo.addItem(_(key), sample_point)
        self._lbl_sample = QLabel(_("Left.SamplePoint"))
        bf.addRow(self._lbl_sample, self.sample_combo)
        for label in (self._lbl_bitrate, self._lbl_canmode, self._lbl_data_bitrate,
                      self._lbl_data_sample, self._lbl_sample):
            label.setWordWrap(True)
            label.setFixedWidth(86)
        layout.addWidget(self._bus_box)

        # 设备
        self._dev_box = QGroupBox(_("Left.Devices"))
        dv = QVBoxLayout(self._dev_box)
        dv.setContentsMargins(12, 12, 12, 12)
        dv.setSpacing(8)
        self.device_list = QListWidget()
        self.device_list.setObjectName("deviceList")
        self.device_list.setTextElideMode(Qt.ElideRight)
        self.device_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.device_list.setSpacing(0)
        dv.addWidget(self.device_list)
        self._device_detail_label = QLabel()
        self._device_detail_label.setTextFormat(Qt.PlainText)
        self._device_detail_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._device_detail_label.setWordWrap(True)
        self._device_detail_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._device_detail_label.hide()
        dv.addWidget(self._device_detail_label)
        device_actions = QHBoxLayout()
        device_actions.setSpacing(8)
        self.scan_btn = QPushButton(_("Left.Scan"))
        self.scan_btn.setIcon(icon_lib.make_icon("scan"))
        self.scan_btn.clicked.connect(self._scan_devices)
        self.device_list.currentItemChanged.connect(self._on_device_selection_changed)
        device_actions.addWidget(self.scan_btn)
        self.connect_btn = QPushButton(_("Left.ConnectDevice"))
        self.connect_btn.setObjectName("connectBtn")
        self.connect_btn.setIcon(icon_lib.make_icon("power"))
        self.connect_btn.setCheckable(True)
        self.connect_btn.setEnabled(False)
        self.connect_btn.clicked.connect(self._on_connect_toggle)
        device_actions.addWidget(self.connect_btn, 1)
        dv.addLayout(device_actions)
        self._dev_box.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        layout.addWidget(self._dev_box)
        layout.addStretch(1)
        self._fit_device_list()

        return w

    def _build_menubar(self):
        mb = self.menuBar()

        self._menu_actions = []
        # File
        self._menu_file = file_menu = mb.addMenu(_("Menu.File"))
        act_open = QAction(_("File.OpenTrace"), self)
        act_open.setShortcut(QKeySequence.Open)
        act_open.triggered.connect(self._on_load_trace)
        file_menu.addAction(act_open)
        act_save = QAction(_("File.SaveTrace"), self)
        act_save.setShortcut(QKeySequence.Save)
        act_save.triggered.connect(self._on_save_trace)
        file_menu.addAction(act_save)
        file_menu.addSeparator()
        act_quit = QAction(_("File.Exit"), self)
        act_quit.setShortcut(QKeySequence.Quit)
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_quit)

        # View
        view_menu = mb.addMenu(_("Menu.Windows"))
        self.act_toggle_send = self.send_dock.toggleViewAction()
        self.act_toggle_send.setText(_("Window.SendMessages"))
        self.act_toggle_filter = self.filter_dock.toggleViewAction()
        self.act_toggle_filter.setText(_("Window.Filters"))
        view_menu.addAction(self.act_toggle_send)
        view_menu.addAction(self.act_toggle_filter)

        # Tools
        tools_menu = mb.addMenu(_("Menu.Tools"))

        lang_menu = tools_menu.addMenu(_("Menu.Language"))
        self.act_lang_zh = QAction("中文", self, checkable=True)
        self.act_lang_en = QAction("English", self, checkable=True)
        self.act_lang_zh.setChecked(get_language() == "zh")
        self.act_lang_en.setChecked(get_language() != "zh")
        lang_group = QActionGroup(self)
        lang_group.setExclusive(True)
        lang_group.addAction(self.act_lang_zh)
        lang_group.addAction(self.act_lang_en)
        lang_menu.addAction(self.act_lang_zh)
        lang_menu.addAction(self.act_lang_en)
        lang_group.triggered.connect(self._on_language_changed)

        theme_menu = tools_menu.addMenu(_("Menu.Theme"))
        self.act_theme_light = QAction(_("Theme.Light"), self, checkable=True)
        self.act_theme_dark = QAction(_("Theme.Dark"), self, checkable=True)
        theme_group = QActionGroup(self)
        theme_group.setExclusive(True)
        for action, name in ((self.act_theme_light, "light"), (self.act_theme_dark, "dark")):
            action.setData(name)
            action.setChecked(style.current_theme() == name)
            theme_group.addAction(action)
            theme_menu.addAction(action)
        theme_group.triggered.connect(self._on_theme_changed)

        # Help
        help_menu = mb.addMenu(_("Menu.Help"))
        act_about = QAction(_("Help.About"), self)
        act_about.triggered.connect(self._on_about)
        help_menu.addAction(act_about)

        # 插件菜单（占位，运行时由 PluginHost 填充）
        self._plugins_menu = mb.addMenu(_("Menu.Plugins"))



        # register actions for language refresh
        self._menu_actions = [
            (lang_menu, "Menu.Language"),
            (theme_menu, "Menu.Theme"),
            (self.act_theme_light, "Theme.Light"),
            (self.act_theme_dark, "Theme.Dark"),
            (self._menu_file, "Menu.File"),
            (view_menu, "Menu.Windows"),
            (tools_menu, "Menu.Tools"),
            (help_menu, "Menu.Help"),
            (self._plugins_menu, "Menu.Plugins"),
            (act_open, "File.OpenTrace"),
            (act_save, "File.SaveTrace"),
            (act_quit, "File.Exit"),
            (act_about, "Help.About"),
        ]
        QShortcut(QKeySequence("Ctrl+L"), self, self.trace_panel.clear_all)


    def _build_statusbar(self):
        sb: QStatusBar = self.statusBar()
        self.status_label = QLabel(_("Status.Disconnected"))
        self.status_label.setObjectName("statusLabel")
        self.status_label.setProperty("connected", False)
        sb.addWidget(self.status_label)

        self.bus_error_label = QLabel("")
        self.bus_error_label.setObjectName("busErrorLabel")
        self.bus_error_label.setProperty("severity", "ok")
        self.bus_error_label.hide()
        sb.addWidget(self.bus_error_label, 1)

        sb.addPermanentWidget(QLabel("  "))
        self.bitrate_label = QLabel("— bps")
        sb.addPermanentWidget(self.bitrate_label)

        sb.addPermanentWidget(QLabel("  |  "))
        self.fps_label = QLabel(f"0 {_("Status.FPS")}")
        sb.addPermanentWidget(self.fps_label)

        sb.addPermanentWidget(QLabel("  |  "))
        self.load_label = QLabel(f"{_("Status.Load")} 0%")
        self.load_label.setObjectName("busLoad")
        sb.addPermanentWidget(self.load_label)

        sb.addPermanentWidget(QLabel("  |  "))
        self.count_label = QLabel(f"{_("Status.TotalFrames")}: 0")
        sb.addPermanentWidget(self.count_label)

        sb.addPermanentWidget(QLabel("  |  "))
        self.error_stat_label = QLabel("")
        self.error_stat_label.setObjectName("errorStatLabel")
        self.error_stat_label.setProperty("level", "none")
        self.error_stat_label.setCursor(Qt.PointingHandCursor)
        self.error_stat_label.installEventFilter(self)
        sb.addPermanentWidget(self.error_stat_label)
        self._refresh_error_stat_label()

    # ------------------------------------------------------------ 信号
    def _wire_signals(self):
        # Send → Worker
        self.send_panel.request_send.connect(self._on_send_frame)
        # Filter → Worker
        self.filter_panel.filters_changed.connect(self._on_filters_changed)
        self.data_sample_combo.currentIndexChanged.connect(self._on_data_sample_combo_changed)
        self.data_bitrate_combo.currentIndexChanged.connect(self._update_data_sample_state)

    # ------------------------------------------------------ 插件宿主辅助
    # 这些方法由 PluginContext / PluginHost 调用，避免插件直接操作内部控件
    def _add_plugin_tab(self, title: str, widget: QWidget, plugin_name: str = "") -> int:
        idx = self._center_tabs.addTab(widget, title)
        # 设置稳定 key，用于记忆上次选中的 tab
        key = f"plugin.{plugin_name}" if plugin_name else f"widget.{idx}"
        self._center_tabs.tabBar().setTabData(idx, key)
        self._center_tabs.setCurrentIndex(idx)
        return idx

    def _remove_plugin_tab(self, widget: QWidget) -> None:
        idx = self._center_tabs.indexOf(widget)
        if idx >= 0:
            self._center_tabs.removeTab(idx)

    def _add_plugin_menu_action(self, action: QAction) -> None:
        self._plugins_menu.addAction(action)

    def status_bar_set_text(self, msg: str) -> None:
        """插件用：在状态栏左侧显示文本（非临时消息）。"""
        self.status_label.setText(msg)

    @Slot(int)
    def _on_center_tab_changed(self, index: int) -> None:
        """用户切换中心 Tab 时保存当前 tab 的稳定 key 到 settings。"""
        if index < 0:
            return
        key = self._center_tabs.tabBar().tabData(index)
        if key is None:
            return
        self._set("active_tab", key)

    def _restore_active_tab(self) -> None:
        """从 settings 读取上次选中的 tab key 并切换过去。"""
        key = self._get("active_tab")
        if not key:
            return
        tb = self._center_tabs.tabBar()
        for i in range(tb.count()):
            if tb.tabData(i) == key:
                self._center_tabs.setCurrentIndex(i)
                return
        # key 找不到（对应插件未激活/已被删除），切回 Trace 并更新保存
        self._center_tabs.setCurrentIndex(0)
        self._set("active_tab", "trace")

    @Slot(int)
    def _on_tab_close_requested(self, index: int) -> None:
        widget = self._center_tabs.widget(index)
        # 委托给 PluginHost：若该 Tab 属于某插件，则 deactivate 它
        if hasattr(self, "plugins") and not self.plugins.on_tab_close(widget):
            # 非插件 Tab（理论不应发生，Trace 已禁用关闭按钮）
            pass

    # ----------------------------------------------------------- 设备扫描
    @Slot()
    def _scan_devices(self, _retry: bool = False):
        current_item = self.device_list.currentItem()
        selected_dev = current_item.data(Qt.UserRole) if current_item is not None else None
        self.device_list.clear()
        self._fit_device_list()
        scan_error = None
        try:
            devs = ZDTCanable.list_devices()
        except Exception as e:
            # 已连接时设备由本进程占用，枚举偶尔会报错：不弹窗，改用已打开句柄兜底
            devs = []
            scan_error = e
            logger.warning("扫描设备失败: %s", e)

        # 当前连接中的设备：即使枚举读不到（被占用/正在重枚举）也要能显示
        connected_dev = self._active_device
        if connected_dev is not None and not any(self._is_connected_dev(d, connected_dev) for d in devs):
            devs = [*devs, connected_dev]

        if not devs and not _retry and scan_error is None and not self._connected:
            # 刚断开/刚上电时设备可能还在重枚举，250 ms 后自动重试一次
            logger.info("未发现设备，250 ms 后重试一次")
            QTimer.singleShot(250, lambda: self._scan_devices(True))
            return

        if not devs:
            if scan_error is not None and not self._connected:
                QMessageBox.critical(self, _("Left.Scan"),
                                     f"{_('Scan.Failed')}: {scan_error}")
            item = QListWidgetItem(_("Left.NoDevice"))
            item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
            self.device_list.addItem(item)
            self._fit_device_list()
            self._sync_connect_button()
            return

        selected_row = 0
        preferred_dev = connected_dev if connected_dev is not None else selected_dev
        for row, d in enumerate(devs):
            if self._is_connected_dev(d, preferred_dev):
                selected_row = row
            li = QListWidgetItem()
            li.setData(Qt.UserRole, d)
            self._render_device_item(li, d)
            self.device_list.addItem(li)
        self._fit_device_list()
        self.device_list.setCurrentRow(selected_row)
        self._sync_connect_button()

    def _render_device_item(self, item: QListWidgetItem, device: dict):
        name = f"{device.get('manufacturer', '')} {device.get('product', '')}".strip()
        if not name:
            name = _("Scan.GenericDevice")
        if self._is_connected_dev(device, self._active_device):
            name = f"{name} {_('Scan.Connected')}"
        extras = []
        if device.get("serial"):
            extras.append(f"S/N: {device['serial']}")
        bus, address = device.get("bus"), device.get("address")
        if bus is not None or address is not None:
            loc = f"{'?' if bus is None else bus}:{'?' if address is None else address}"
            extras.append(_("Scan.BusAddr").format(loc=loc))
        item.setText("\n".join((name, "  ".join(extras))) if extras else name)
        item.setToolTip("\n".join((name, *extras)))

    def _refresh_device_items(self):
        for row in range(self.device_list.count()):
            item = self.device_list.item(row)
            device = item.data(Qt.UserRole)
            if device is not None:
                self._render_device_item(item, device)
            elif not (item.flags() & Qt.ItemIsEnabled):
                item.setText(_("Left.NoDevice"))

    def _fit_device_list(self):
        """Show up to two devices without letting the list consume the sidebar."""
        rows = max(1, min(2, self.device_list.count()))
        row_height = self.device_list.fontMetrics().lineSpacing() * 2 + 20
        self.device_list.setFixedHeight(rows * row_height + 4)

    def _sync_connect_button(self):
        """按连接状态同步连接/断开按钮。

        已连接时按钮是“断开”，必须保持可用可点（扫描不能把它禁用）；
        未连接时是“连接”，按当前是否有可选设备决定是否可用。
        """
        if self._connected:
            self.connect_btn.setEnabled(True)
            self.connect_btn.setChecked(True)
            self.connect_btn.setText(_("Left.Disconnect"))
            self.connect_btn.setIcon(icon_lib.make_icon("power_off", style.FG_ERROR))
            return
        item = self.device_list.currentItem()
        selectable = item is not None and bool(item.flags() & Qt.ItemIsEnabled)
        self.connect_btn.setChecked(False)
        self.connect_btn.setText(_("Left.ConnectDevice"))
        self.connect_btn.setIcon(icon_lib.make_icon("power", "#FFFFFF" if selectable else style.FG_DIM))
        self.connect_btn.setEnabled(selectable)

    @staticmethod
    def _is_connected_dev(dev: dict, connected: Optional[dict]) -> bool:
        if connected is None:
            return False
        if dev.get("vid") != connected.get("vid"):
            return False
        if dev.get("pid") != connected.get("pid"):
            return False
        port = (dev.get("bus"), dev.get("address"))
        connected_port = (connected.get("bus"), connected.get("address"))
        if None not in port and None not in connected_port:
            return port == connected_port
        serial = connected.get("serial")
        if serial and dev.get("serial"):
            return str(serial) == str(dev["serial"])
        return dev == connected

    @Slot(str, object)
    def _on_device_details(self, version: str, board: Optional[dict]):
        if self._connected and self.sender() is self._worker:
            self._device_details = (version, board)
            self._refresh_device_details()

    def _refresh_device_details(self):
        item = self.device_list.currentItem()
        selected_device = item.data(Qt.UserRole) if item is not None else None
        if (self._device_details is None or selected_device is None
                or not self._is_connected_dev(selected_device, self._active_device)):
            self._device_detail_label.clear()
            self._device_detail_label.hide()
            return
        version, board = self._device_details
        lines = [_("Scan.Firmware").format(version=version) if version else _("Scan.FirmwareUnavailable")]
        if board:
            if board.get("board_name"):
                lines.append(_("Scan.Board").format(name=board["board_name"]))
            if board.get("mcu_name"):
                name = board["mcu_name"]
                if board.get("mcu_device_id"):
                    name = f"{name} ({board['mcu_device_id']})"
                lines.append(_("Scan.MCU").format(name=name))
        self._device_detail_label.setText("\n".join(lines))
        self._device_detail_label.show()

    @Slot()
    def _on_device_selection_changed(self):
        self._refresh_device_details()
        if self._connected:
            return
        self._sync_connect_button()
    # ----------------------------------------------------------- CAN FD
    @Slot(bool)
    def _on_fd_toggle(self, enabled: bool):
        self._update_data_sample_state()
        # 通知 send 面板更新 DLC 范围
        self.send_panel.set_fd_mode(enabled)

    def _update_data_sample_state(self):
        is_8m = self.data_bitrate_combo.currentData() == 8_000_000
        fd_on = self.fd_chk.isChecked()
        self.data_bitrate_combo.setEnabled(fd_on and not self._connected)
        self._lbl_data_bitrate.setEnabled(fd_on)
        self.data_sample_combo.setEnabled(fd_on and not self._connected and not is_8m)
        self._lbl_data_sample.setEnabled(fd_on)
        target = 0.50 if is_8m else self._data_sample_preference
        with QSignalBlocker(self.data_sample_combo):
            self.data_sample_combo.setCurrentIndex(self.data_sample_combo.findData(target))
        self._refresh_sample_tooltips()

    def _refresh_sample_tooltips(self):
        nominal = _("Left.SampleTarget")
        data = (_("Left.SampleAt8M") if self.data_bitrate_combo.currentData() == 8_000_000
                else nominal)
        for combo, label, timing, hint in (
            (self.sample_combo, self._lbl_sample, self._nominal_timing, nominal),
            (self.data_sample_combo, self._lbl_data_sample, self._data_timing, data),
        ):
            if timing is not None:
                hint = _("Left.SampleActual").format(sample=timing.sample_point * 100,
                                                     bitrate=timing.bitrate)
            combo.setToolTip(hint)
            label.setToolTip(hint)

    # ----------------------------------------------------------- 连接
    @Slot()
    def _on_connect_toggle(self):
        if self._connected:
            self._disconnect()
        else:
            if self.device_list.currentItem() is None or not (self.device_list.currentItem().flags() & Qt.ItemIsEnabled):
                self.statusBar().showMessage(_("Left.NoDeviceSelected"), 3000)
                self.connect_btn.setChecked(False)
                return
            self._connect()

    def _connect(self):
        if self._worker_thread is not None:
            self.connect_btn.setChecked(False)
            self.statusBar().showMessage(_("Status.Disconnecting"), 2000)
            return
        # 注意：worker 不能有 parent，否则 moveToThread 会被拒绝
        item = self.device_list.currentItem()
        self._active_device = item.data(Qt.UserRole) if item is not None else None
        self._worker = CANWorker(device=self._active_device)
        self._worker.bitrate = self.bitrate_combo.currentData()
        self._worker.sample_point = self.sample_combo.currentData()
        self._worker.data_sample_point = self.data_sample_combo.currentData()
        self._worker.fd_mode = self.fd_chk.isChecked()
        if self.fd_chk.isChecked():
            self._worker.data_bitrate = self.data_bitrate_combo.currentData()
        logger.info("连接请求: bitrate=%d fd=%s data_bitrate=%s",
                    self._worker.bitrate, self._worker.fd_mode,
                    getattr(self._worker, 'data_bitrate', None))
        # 使用 _batch_timer 100ms 批量刷新，不连接逐帧 frame_received 信号
        self._worker.state_changed.connect(self._on_state_changed)
        self._worker.timing_configured.connect(self._on_timing_configured)
        self._worker.device_details.connect(self._on_device_details)
        self._worker.error.connect(self._on_error)
        self._worker.bus_error.connect(self._on_bus_error)
        self._worker.bus_stats.connect(self._on_bus_stats)
        self._worker.error_stats.connect(self._on_error_stats)
        self._worker.noack_warning.connect(self._on_noack_warning)
        self._error_stats = {
            "total": 0, "tx_fail": 0, "rx_fail": 0, "bus_err": 0,
            "by_reason": {}, "last_error": "",
        }
        self._refresh_error_stat_label()
        # 同步过滤器
        self._worker.set_filters(self.filter_panel.filters)
        # 在独立线程跑 worker 的 connect() + run() 循环
        self._worker_thread = QThread()
        self._worker.moveToThread(self._worker_thread)
        # connect() 先执行（阻塞打开设备），成功后 run() 执行（阻塞循环）
        # 若 connect() 失败，_bus 为 None，run() 的 while 条件直接不满足
        self._worker_thread.started.connect(self._worker.connect)
        self._worker_thread.started.connect(self._worker.run)
        # run() 返回后必须 quit() 让 QThread::exec() 退出，否则 finished 永远不会发出
        self._worker_thread.started.connect(self._worker_thread.quit)
        # 线程结束时清理
        self._worker_thread.finished.connect(self._worker.deleteLater)
        self._worker_thread.finished.connect(self._on_worker_thread_finished)
        self._update_connect_ui(True, _("Status.Connecting"))
        self._worker_thread.start()

    def _disconnect(self):
        if self._worker is None or self._disconnecting:
            return
        logger.info("断开请求: frame_count=%d", self._frame_count)
        self._disconnecting = True
        worker = self._worker
        worker.request_stop()
        # 断开所有信号，防止后台清理时的回调干扰 UI
        try:
            worker.state_changed.disconnect()
            worker.timing_configured.disconnect()
            worker.device_details.disconnect()
            worker.error.disconnect()
            worker.bus_error.disconnect()
            worker.bus_stats.disconnect()
            worker.error_stats.disconnect()
            worker.noack_warning.disconnect()
        except Exception:
            pass
        self._apply_connection_state(False, _("Status.Disconnected"))

    @Slot()
    def _on_worker_thread_finished(self):
        """后台清理完成回调：释放 worker/thread 引用，允许重连。"""
        thread = self._worker_thread
        if thread is not None and not thread.wait(0):
            # finished 发出时线程可能还在处理 deleteLater 和线程局部对象。
            QTimer.singleShot(0, self._on_worker_thread_finished)
            return
        self._disconnecting = False
        self._worker = None
        self._worker_thread = None
        if thread is not None:
            thread.deleteLater()
        if self._close_pending:
            self._close_pending = False
            self.close()

    def _update_connect_ui(self, connected: bool, msg: str):
        self._connected = connected
        if connected:
            self._connected_msg = msg
        else:
            self._nominal_timing = self._data_timing = None
            self._active_device = None
            self._device_details = None
            self._refresh_device_details()
        self._refresh_device_items()
        self.status_label.setText(msg)
        self.status_label.setProperty("connected", connected)
        # 重新应用属性样式
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)
        self.connect_btn.setChecked(connected)
        self.connect_btn.setText(_("Left.Disconnect") if connected else _("Left.ConnectDevice"))
        # 连接状态切换图标：连接后用 power_off（提示断开），未连接用 power
        self.connect_btn.setIcon(icon_lib.make_icon("power_off" if connected else "power"))
        if not connected:
            item = self.device_list.currentItem()
            self.connect_btn.setEnabled(item is not None and bool(item.flags() & Qt.ItemIsEnabled))
        self.bitrate_combo.setEnabled(not connected)
        self.sample_combo.setEnabled(not connected)
        self.fd_chk.setEnabled(not connected)
        self._update_data_sample_state()
        self.bitrate_label.setText(f"{self.bitrate_combo.currentData():,} {_('Left.BPS')}" if connected else f"— {_('Left.BPS')}")
        # 同步连接状态到发送面板：未连接时禁止启动周期发送。
        # 主动断开和后台断开都需要同步发送面板。
        self.send_panel.set_connected(connected)

    @Slot(bool, str)
    def _on_state_changed(self, connected: bool, msg: str):
        if not self._disconnecting:
            self._apply_connection_state(connected, msg)

    def _apply_connection_state(self, connected: bool, msg: str):
        logger.info("状态变更: connected=%s msg=%s", connected, msg)
        self._update_connect_ui(connected, msg)
        if not connected:
            self._noack_timer.stop()
            self._noack_warning = False
            self._bus_error_clear_timer.stop()
            self._clear_bus_error_label()
            self.send_panel.pause_all_timers()
        # 通知所有 active 插件连接状态变化
        if hasattr(self, "plugins"):
            self.plugins.dispatch_state(connected, msg)

    @Slot(str, str, str)
    def _on_bus_error(self, severity: str, summary: str, detail: str):
        if self._disconnecting:
            return
        if not summary:
            self._bus_error_clear_timer.stop()
            self._clear_bus_error_label()
            return
        prefix = "✓ " if severity == "ok" else "⚠ "
        text = summary if len(summary) <= 80 else f"{summary[:77]}…"
        self.bus_error_label.setText(f"{prefix}{text}")
        self.bus_error_label.setToolTip(detail or summary)
        self.bus_error_label.setProperty("severity", severity)
        self.bus_error_label.style().unpolish(self.bus_error_label)
        self.bus_error_label.style().polish(self.bus_error_label)
        self.bus_error_label.show()
        if severity == "ok":
            self._bus_error_clear_timer.start(3000)
        else:
            self._bus_error_clear_timer.stop()

    def _clear_bus_error_label(self):
        if hasattr(self, "bus_error_label"):
            self.bus_error_label.hide()
            self.bus_error_label.clear()
            self.bus_error_label.setToolTip("")

    @Slot(str)
    def _on_error(self, err: str):
        if self._disconnecting:
            return
        if self._connected and hasattr(self, "bus_error_label"):
            self._on_bus_error("error", err, err)
            return
        self.status_label.setText(err)
        self.status_label.setProperty("connected", False)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    @Slot(str)
    def _on_noack_warning(self, msg: str):
        if self._disconnecting:
            return
        self._noack_warning = True
        if hasattr(self, "bus_error_label"):
            if not self.bus_error_label.isVisible() or self.bus_error_label.property("severity") != "error":
                text = msg if msg else _("Status.NoAck")
                self._on_bus_error("warning", text, _("BusErr.NoAckDetail"))
        self._noack_timer.start(1000)

    def _clear_noack(self):
        self._noack_warning = False
        self._update_connect_ui(self._connected, self._connected_msg)

    def _on_batch_frames(self):
        if self._worker is None or self._disconnecting:
            return
        # throttle: 每批最多取 1000 帧（worker 内部只物化尾部，避免构造大列表）
        MAX_BATCH = 1000
        batch = self._worker.take_batch(MAX_BATCH)
        if not batch:
            return
        dropped = getattr(self._worker, "_last_dropped", 0)
        if dropped:
            # 每秒最多提示一次，避免日志刷屏
            now = time.monotonic()
            if now - self._drop_log_ts >= 1.0:
                logger.warning("批量帧超限截断: 丢弃 %d 帧（保留最后 %d）",
                               dropped, len(batch))
                self._drop_log_ts = now
        self._frame_count += len(batch)
        # 整批一次性写入模型（批量 begin/endInsertRows）
        self.trace_panel.append_frames(batch)
        # 派发给所有 active 插件（回调式订阅）
        if hasattr(self, "plugins"):
            self.plugins.dispatch_frames(batch)

    @Slot(float, int)
    def _on_bus_stats(self, load: float, fps: int):
        self._last_load = load
        self._last_fps = fps
        self.fps_label.setText(f"{fps} {_('Status.FPS')}")
        self.load_label.setText(f"{_('Status.Load')} {load:.1f}%")
        if load < 40:
            self.load_label.setProperty("level", "low")
        elif load < 75:
            self.load_label.setProperty("level", "mid")
        else:
            self.load_label.setProperty("level", "high")
        self.load_label.style().unpolish(self.load_label)
        self.load_label.style().polish(self.load_label)
        self.count_label.setText(f"{_("Status.TotalFrames")}: {self._frame_count}")

    def eventFilter(self, obj, event):
        if (
            obj is getattr(self, "error_stat_label", None)
            and event.type() == QEvent.Type.MouseButtonDblClick
        ):
            self._reset_error_stats()
            return True
        return super().eventFilter(obj, event)

    @Slot(object)
    def _on_error_stats(self, stats):
        if self._disconnecting or not isinstance(stats, dict):
            return
        self._error_stats = stats
        self._refresh_error_stat_label()

    def _reset_error_stats(self):
        if self._worker is not None:
            self._worker.reset_error_stats()
        self._error_stats = {
            "total": 0, "tx_fail": 0, "rx_fail": 0, "bus_err": 0,
            "by_reason": {}, "last_error": "",
        }
        self._refresh_error_stat_label()

    def _refresh_error_stat_label(self):
        if not hasattr(self, "error_stat_label"):
            return
        s = self._error_stats
        total = int(s.get("total", 0))
        tx_fail = int(s.get("tx_fail", 0))
        rx_fail = int(s.get("rx_fail", 0))
        bus_err = int(s.get("bus_err", 0))
        by_reason = s.get("by_reason") or {}
        last_error = s.get("last_error") or ""

        if total <= 0:
            self.error_stat_label.setText(f"{_('Status.Errors')}: 0")
            level = "none"
        else:
            parts = []
            if tx_fail:
                parts.append(f"{_('Status.ErrTx')} {tx_fail}")
            if rx_fail:
                parts.append(f"{_('Status.ErrRx')} {rx_fail}")
            if bus_err:
                parts.append(f"{_('Status.ErrBus')} {bus_err}")
            suffix = f" ({' · '.join(parts)})" if parts else ""
            self.error_stat_label.setText(f"{_('Status.Errors')}: {total}{suffix}")
            level = "error" if (tx_fail > 0 or rx_fail > 0) else "warn"

        if self.error_stat_label.property("level") != level:
            self.error_stat_label.setProperty("level", level)
            self.error_stat_label.style().unpolish(self.error_stat_label)
            self.error_stat_label.style().polish(self.error_stat_label)

        lines = [
            _("Status.ErrTipHeader"),
            f"{_('Status.ErrTipTx')}: {tx_fail}",
            f"{_('Status.ErrTipRx')}: {rx_fail}",
            f"{_('Status.ErrTipBus')}: {bus_err}",
        ]
        if by_reason:
            lines.append("")
            lines.append(f"{_('Status.ErrTipBreakdown')}:")
            top = sorted(by_reason.items(), key=lambda kv: -kv[1])[:8]
            for reason, count in top:
                lines.append(f"  {reason}: {count}")
        if last_error:
            lines.append("")
            lines.append(f"{_('Status.ErrTipLast')}: {last_error}")
        lines.append("")
        lines.append(_("Status.ErrTipReset"))
        self.error_stat_label.setToolTip("\n".join(lines))



    @Slot(object, object)
    def _on_timing_configured(self, nominal, data):
        if self._connected and self.sender() is self._worker:
            self._nominal_timing, self._data_timing = nominal, data
            self._refresh_sample_tooltips()

    @Slot(int)
    def _on_data_sample_combo_changed(self, idx: int):
        if idx >= 0 and self.data_bitrate_combo.currentData() != 8_000_000:
            self._data_sample_preference = self.data_sample_combo.itemData(idx)

    @Slot(list)
    def _on_filters_changed(self, filters):
        if self._worker is not None:
            self._worker.set_filters(filters)

    @Slot(object)
    def _on_send_frame(self, frame: CANFrame):
        if self._worker is None or not self._connected:
            self.status_label.setText(_("Error.NotConnected"))
            return
        # send() 将帧放入线程安全队列，由 worker 子线程在 run() 中实际发送
        self._worker.send(frame)

    # ------------------------------------------------------------- 文件
    def _on_save_trace(self):
        path, _selected_filter = QFileDialog.getSaveFileName(
            self, _("File.SaveTraceTitle"), "trace.csv",
            "CSV (*.csv);;JSON Lines (*.jsonl)")
        if not path:
            return
        if path.endswith(".csv"):
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["time", "ch", "can_id", "ext", "rtr", "dlc", "data_hex"])
                for fr in self.trace_panel.view._model._rows:
                    ch = "ERR" if fr.is_error else ("TX" if fr.is_tx else "CAN1")
                    w.writerow([f"{fr.timestamp:.6f}", ch,
                                f"{fr.can_id:X}", int(fr.extended),
                                int(fr.rtr), fr.dlc, fr.data.hex(' ').upper()])
        elif path.endswith(".jsonl"):
            with open(path, "w", encoding="utf-8") as f:
                for fr in self.trace_panel.view._model._rows:
                    f.write(json.dumps({
                        "time": fr.timestamp,
                        "ch": "ERR" if fr.is_error else ("TX" if fr.is_tx else "CAN1"),
                        "can_id": fr.can_id,
                        "extended": fr.extended, "rtr": fr.rtr,
                        "dlc": fr.dlc, "data": fr.data.hex(),
                        "is_tx": fr.is_tx, "is_error": fr.is_error,
                        "error_info": fr._error_info,
                    }) + "\n")
        self.status_label.setText(f"{_('File.TraceSaved')} {path}")

    def _on_load_trace(self):
        path, _selected_filter = QFileDialog.getOpenFileName(
            self, _("File.OpenTraceTitle"), "", "CSV (*.csv);;JSON Lines (*.jsonl)")
        if not path:
            return
        try:
            if path.endswith(".csv"):
                with open(path, "r", encoding="utf-8") as f:
                    r = csv.DictReader(f)
                    for row in r:
                        ch = row.get("ch", "CAN1")
                        fr = CANFrame(
                            can_id=int(row["can_id"], 16),
                            data=bytes.fromhex(row["data_hex"].replace(" ", "")),
                            extended=bool(int(row["ext"])),
                            rtr=bool(int(row["rtr"])),
                            timestamp=float(row["time"]),
                            is_tx=(ch == "TX"),
                            _error_info="ERR" if ch == "ERR" else "",
                        )
                        self.trace_panel.append_frame(fr)
            elif path.endswith(".jsonl"):
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        d = json.loads(line)
                        ch = d.get("ch", "CAN1" if not d.get("is_tx") else "TX")
                        is_tx = d.get("is_tx", ch == "TX")
                        is_err = d.get("is_error", ch == "ERR")
                        fr = CANFrame(
                            can_id=d["can_id"],
                            data=bytes.fromhex(d["data"]),
                            extended=d.get("extended", False),
                            rtr=d.get("rtr", False),
                            timestamp=d["time"],
                            is_tx=is_tx,
                            _error_info=(d.get("error_info") or "ERR") if is_err else "",
                        )
                        self.trace_panel.append_frame(fr)
        except Exception as e:
            QMessageBox.critical(self, _("File.OpenTraceTitle"), f"{_('Load.Failed')}: {e}")

    # ------------------------------------------------------------ 关闭
    def _on_about(self):
        QMessageBox.information(self, _("Help.About"),
            "<b>CANable 2.5</b><br>" + _("About.Desc") + "<br><br>" + _("About.Tech"))

    def _restore_settings(self):
        try:
            with open(self._settings_path(), encoding="utf-8") as f:
                self._settings = json.load(f)
        except Exception:
            self._settings = {}
        s = self._settings
        self._apply_theme(s.get("theme", "light"), persist=False)
        bitrate = s.get("bitrate", 500_000)
        if bitrate in self.BITRATES:
            self.bitrate_combo.setCurrentIndex(self.bitrate_combo.findData(bitrate))
        self.fd_chk.setChecked(s.get("fd_mode", False))
        data_br = s.get("data_bitrate", 1_000_000)
        idx = self.data_bitrate_combo.findData(data_br)
        if idx >= 0:
            self.data_bitrate_combo.setCurrentIndex(idx)
        if (type(index := s.get("sample_point")) is int and 0 <= index < self.sample_combo.count()):
            self.sample_combo.setCurrentIndex(index)
        if (type(index := s.get("data_sample_point")) is int and 0 <= index < self.data_sample_combo.count()):
            self._data_sample_preference = self.data_sample_combo.itemData(index)
        self._update_data_sample_state()
        self.trace_panel.autoscroll_chk.setChecked(s.get("autoscroll", True))
        if s.get("collapse", False):
            self.trace_panel.collapse_chk.setChecked(True)
        if s.get("paused", False):
            self.trace_panel.pause_btn.setChecked(True)
        lang = s.get("language", "zh")
        set_language(lang)
        if hasattr(self, "act_lang_zh"):
            self.act_lang_zh.setChecked(lang == "zh")
            self.act_lang_en.setChecked(lang != "zh")
        try:
            self.filter_panel.from_dict_list(s.get("filters", []), emit=False)
        except Exception:
            pass
        splitter_hex = s.get("splitter")
        if splitter_hex:
            self.splitter.restoreState(bytes.fromhex(splitter_hex))
        compact_layout = s.get("ui.layout_version", 0) < 1
        if compact_layout:
            # One-time migration from the oversized sidebar/trace columns.
            self.splitter.setSizes([264, 1120])
            self._set("splitter", bytes(self.splitter.saveState().toHex()).decode())
            self._set("trace_hdr", bytes(self.trace_panel.view.horizontalHeader().saveState().toHex()).decode())
            self._set("ui.layout_version", 1)
        trace_hdr = s.get("trace_hdr")
        if trace_hdr and not compact_layout:
            self.trace_panel.view.horizontalHeader().restoreState(bytes.fromhex(trace_hdr))
        send_hdr = s.get("send_hdr")
        if send_hdr:
            self.send_panel.table.horizontalHeader().restoreState(bytes.fromhex(send_hdr))
        filter_hdr = s.get("filter_hdr")
        if filter_hdr:
            self.filter_panel.table.horizontalHeader().restoreState(bytes.fromhex(filter_hdr))
        geometry = s.get("geometry")
        if geometry:
            self.restoreGeometry(bytes.fromhex(geometry))
        state = s.get("state")
        if state:
            self.restoreState(bytes.fromhex(state))
        else:
            # Resolve the initial dock proportions after Qt knows the actual
            # central-widget geometry, rather than the pre-show size hints.
            QTimer.singleShot(0, lambda: self.resizeDocks([self.send_dock], [260], Qt.Vertical))
        # 恢复浮动 dock 的几何信息
        for name, dock in [("send_dock", self.send_dock), ("filter_dock", self.filter_dock)]:
            if s.get(f"{name}_floating"):
                geo = s.get(f"{name}_geo")
                if geo:
                    dock.setFloating(True)
                    dock.restoreGeometry(bytes.fromhex(geo))
        # 自动扫描一次
        QTimer.singleShot(100, self._scan_devices)
        if self.send_panel.exists():
            try:
                self.send_panel.from_csv(self.send_panel.csv_path())
            except Exception:
                pass
        self._refresh_language()


    def _on_language_changed(self, action):
        self._set("language", "zh" if action == self.act_lang_zh else "en")
        set_language("zh" if action == self.act_lang_zh else "en")
        self._refresh_language()

    def _on_theme_changed(self, action):
        self._apply_theme(action.data())

    def _apply_theme(self, name, persist=True):
        previous = style.current_theme()
        style.apply_style(QApplication.instance(), name)
        theme = style.current_theme()
        self.act_theme_light.setChecked(theme == "light")
        self.act_theme_dark.setChecked(theme == "dark")
        icon_lib.clear_cache()
        self.trace_panel.refresh_theme()
        self.send_panel.refresh_icons()
        self.filter_panel.refresh_icons()
        self.scan_btn.setIcon(icon_lib.make_icon("scan"))
        self._sync_connect_button()
        if hasattr(self, "plugins"):
            self.plugins.refresh_theme()
        if persist:
            self._set("theme", theme)
        if previous != theme:
            logger.info("界面主题: %s", theme)

    def _refresh_language(self):
        self.setWindowTitle("CANable 2.5")
        self._app_title.setText(_("App.Title"))
        self._app_subtitle.setText(_("App.Transport"))
        # menu actions
        if hasattr(self, "_menu_actions"):
            for item, key in self._menu_actions:
                if type(item).__name__ == "QMenu":
                    item.setTitle(_(key))
                else:
                    item.setText(_(key))
        # group boxes
        self._bus_box.setTitle(_("Left.Bus"))
        self._dev_box.setTitle(_("Left.Devices"))
        self._refresh_device_details()
        self.scan_btn.setText(_("Left.Scan"))
        self.connect_btn.setText(_("Left.Disconnect") if self._connected else _("Left.ConnectDevice"))
        # form labels
        self._lbl_bitrate.setText(_("Left.Bitrate"))
        self._lbl_data_bitrate.setText(_("Left.DataBitrate"))
        self._lbl_sample.setText(_("Left.SamplePoint"))
        self._lbl_canmode.setText(_("Left.CANMode"))
        self._lbl_data_sample.setText(_("Left.DataSamplePoint"))
        self.fd_chk.setText(_("Left.CANFD"))
        # status bar
        if hasattr(self, "fps_label"):
            self.fps_label.setText(f"{self._last_fps} {_('Status.FPS')}")
            self.load_label.setText(f"{_('Status.Load')} {self._last_load:.0f}%")
            self.count_label.setText(f"{_('Status.TotalFrames')}: {self._frame_count}")
            self.status_label.setText(_("Status.Connected") if self._connected else _("Status.Disconnected"))
            self._refresh_error_stat_label()
        # docks
        self.send_dock.setWindowTitle(_("Window.SendMessages"))
        self.filter_dock.setWindowTitle(_("Window.Filters"))
        # center tab
        if hasattr(self, "_center_tabs"):
            self._center_tabs.setTabText(0, _("Trace.TabLabel"))
        if hasattr(self, "act_toggle_send"):
            self.act_toggle_send.setText(_("Window.SendMessages"))
            self.act_toggle_filter.setText(_("Window.Filters"))
        # sub-panels
        if hasattr(self, "trace_panel") and hasattr(self.trace_panel, "refresh_language"):
            self.trace_panel.refresh_language()
        if hasattr(self, "send_panel") and hasattr(self.send_panel, "refresh_language"):
            self.send_panel.refresh_language()
        if hasattr(self, "filter_panel") and hasattr(self.filter_panel, "refresh_language"):
            self.filter_panel.refresh_language()
        # refresh device list text
        if hasattr(self, "device_list"):
            if self.device_list.count() == 0:
                item = QListWidgetItem(_("Left.NoDevice"))
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
                self.device_list.addItem(item)
            else:
                self._refresh_device_items()
        # refresh combo items — blockSignals 避免触发 currentIndexChanged 改波特率
        if hasattr(self, "bitrate_combo"):
            bps = _("Left.BPS")
            current_data = self.bitrate_combo.currentData()
            self.bitrate_combo.blockSignals(True)
            self.bitrate_combo.clear()
            for b in self.BITRATES:
                self.bitrate_combo.addItem(f"{b:,} {bps}", b)
            if current_data:
                self.bitrate_combo.setCurrentIndex(self.bitrate_combo.findData(current_data))
            self.bitrate_combo.blockSignals(False)
        if hasattr(self, "data_bitrate_combo"):
            bps = _("Left.BPS")
            current_data = self.data_bitrate_combo.currentData()
            self.data_bitrate_combo.blockSignals(True)
            self.data_bitrate_combo.clear()
            for b in [1_000_000, 2_000_000, 4_000_000, 5_000_000, 8_000_000]:
                self.data_bitrate_combo.addItem(f"{b:,} {bps}", b)
            if current_data:
                self.data_bitrate_combo.setCurrentIndex(self.data_bitrate_combo.findData(current_data))
            self.data_bitrate_combo.blockSignals(False)
        for combo, points in ((self.sample_combo, self.NOMINAL_SAMPLE_POINTS),
                              (self.data_sample_combo, self.DATA_SAMPLE_POINTS)):
            for index, (key, _sample_point) in enumerate(points):
                combo.setItemText(index, _(key))
        self._update_data_sample_state()
        self._fit_device_list()
        # 通知插件刷新语言
        if hasattr(self, "plugins"):
            self.plugins.refresh_language()

    def closeEvent(self, e):
        if not hasattr(self, 'bitrate_combo'):
            e.accept()
            return
        if self._worker_thread is not None:
            self._close_pending = True
            self._disconnect()
            self.statusBar().showMessage(_("Status.Disconnecting"))
            e.ignore()
            return
        logger.info("窗口关闭: frame_count=%d connected=%s", self._frame_count, self._connected)
        self._set("bitrate", self.bitrate_combo.currentData())
        self._set("fd_mode", self.fd_chk.isChecked())
        self._set("data_bitrate", self.data_bitrate_combo.currentData())
        self._set("sample_point", self.sample_combo.currentIndex())
        self._set("data_sample_point", self.data_sample_combo.findData(self._data_sample_preference))
        self._set("autoscroll", self.trace_panel.autoscroll_chk.isChecked())
        self._set("collapse", self.trace_panel.collapse_chk.isChecked())
        self._set("paused", self.trace_panel.pause_btn.isChecked())
        self._set("language", get_language())
        self._set("theme", style.current_theme())
        self._set("filters", self.filter_panel.to_dict_list())
        self._set("splitter", bytes(self.splitter.saveState().toHex()).decode())
        self._set("trace_hdr", bytes(self.trace_panel.view.horizontalHeader().saveState().toHex()).decode())
        self._set("send_hdr", bytes(self.send_panel.table.horizontalHeader().saveState().toHex()).decode())
        self._set("filter_hdr", bytes(self.filter_panel.table.horizontalHeader().saveState().toHex()).decode())
        self._set("geometry", bytes(self.saveGeometry().toHex()).decode())
        self._set("state", bytes(self.saveState().toHex()).decode())
        # 保存浮动 dock 的几何信息（位置+尺寸）
        for name, dock in [("send_dock", self.send_dock), ("filter_dock", self.filter_dock)]:
            if dock.isFloating():
                self._set(f"{name}_floating", True)
                self._set(f"{name}_geo", bytes(dock.saveGeometry().toHex()).decode())
            else:
                self._set(f"{name}_floating", False)
        self._flush_settings()
        try:
            self.send_panel.to_csv(self.send_panel.csv_path())
        except Exception:
            pass
        # 关闭插件并保存 active_list。
        if hasattr(self, "plugins"):
            # Block signals during plugin shutdown: removing active plugin tab
            # triggers automatic tab switch to Trace, which would overwrite
            # the saved active_tab before final flush
            self._center_tabs.blockSignals(True)
            try:
                self.plugins.shutdown()
            finally:
                self._center_tabs.blockSignals(False)
            # 插件 shutdown 中可能写入新配置（如 active_list），需再次落盘
            self._flush_settings()
        e.accept()
