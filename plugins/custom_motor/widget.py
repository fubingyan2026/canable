"""Native Qt panel and request/reply tracking for custom protocol 3."""

from dataclasses import dataclass
import logging
from time import monotonic, time

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHeaderView, QHBoxLayout, QLabel,
                                QLineEdit, QMessageBox, QPushButton, QSpinBox,
                                QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from cangui.i18n import _
from cangui.plugin_ui import SectionPage, SectionTabs

from . import protocol as proto
from .motion_ui import CurrentPageStack, MotionEditor, fill_combo, number_field, restore_combo, restore_number
from .strings import STRINGS, tr


logger = logging.getLogger('cangui.custom_motor')
REPLY_TIMEOUT = 1.5
ALARM_RECHECK_INTERVAL = 0.75
SETTINGS_KEY = 'custom_motor.preferences'
COMMANDS = {3: 'zero', 4: 'change_id', 5: 'reset_id', 6: 'enable', 7: 'disable', 8: 'clear',
            9: 'protocol', 10: 'nominal', 11: 'data', 0x81: 'mode_query', 0x82: 'find'}
READBACK = {config: query for query, config in proto.QUERY_CONFIG.items()}
MOTION_FIELDS = {
    1: (('pos', 'rad'), ('spd', 'rad/s'), ('iq', 'A'), ('motor_temp', '°C'), ('mos_temp', '°C'),
        ('bus_v', 'V'), ('bus_a', 'A')),
    2: (('pos', '°'), ('iq', 'A'), ('motor_temp', '°C')),
    3: (('spd', 'rpm'), ('phase_current', 'A'), ('motor_temp', '°C')),
}


@dataclass
class Pending:
    deadline: float
    value: int | None = None
    quiet: bool = False


@dataclass
class AlarmCheck:
    raw: int
    next_query: float = 0.0
    cleared: bool = False


def spin(low, high, value, suffix=''):
    field = QSpinBox()
    field.setRange(low, high)
    field.setValue(value)
    field.setSuffix(suffix)
    field.setKeyboardTracking(False)
    return field


def motor_id(node):
    return f'0x{node:03X}'


def physical(value, unit=''):
    if value is None:
        return '—'
    number = f'{value:.7g}' if isinstance(value, float) else str(value)
    return f'{number} {unit}' if unit else number


def query_name(code):
    if code in proto.QUERY_CONFIG:
        return tr(f'config.{proto.QUERY_CONFIG[code]}')
    return tr(f'query.{code}')


def alarm_class(code):
    key = f'error.{code}'
    return tr(key) if key in STRINGS else tr('error_other', code=code)


class MotorPanel(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.pending = {}
        self.ranges = {}
        self.readbacks = {}
        self.pn_results = {}
        self.uuid = {}
        self.motion_replies = {}
        self.single_requests = {}
        self.alarm_checks = {}
        self.enable_states = {}
        self.armed = set()
        self.repeat = None
        self.repeat_nodes = ()
        self.repeat_acks = {}
        self.repeat_started_at = 0.0
        self.feedback_confirmed = set()
        self.last_feedback = {}
        self._status = None
        self._connected = None
        self._labels = []
        self._cyclic_buttons = {}
        self._pages = {}
        self._config_drafts = {}
        self._pn_drafts = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        top = QHBoxLayout()
        self.node = spin(1, 0x7FE, 1)
        self.node.setDisplayIntegerBase(16)
        self.node.setPrefix('0x')
        top.addWidget(self._label('node'))
        top.addWidget(self.node)
        top.addWidget(self._button('enable', lambda: self._manage(6)))
        top.addWidget(self._button('disable', self._stop_selected))
        self.node_state = QLabel()
        top.addWidget(self.node_state)
        top.addStretch()
        layout.addLayout(top)
        self.bus = QLabel()
        self.bus.setWordWrap(True)
        layout.addWidget(self.bus)

        self.tabs = SectionTabs()
        layout.addWidget(self.tabs, 1)
        self._single_page()
        self._group_page()
        self._config_page()
        self._diagnostics_page()
        self.message = QLabel('—')
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.message)

        self.send_timer = QTimer(self)
        self.send_timer.setTimerType(Qt.PreciseTimer)
        self.send_timer.timeout.connect(self._send_tick)
        self.status_timer = QTimer(self, interval=200)
        self.status_timer.timeout.connect(self._expire)
        self.status_timer.start()
        self.node.valueChanged.connect(self._refresh_node)
        self.refresh_language()
        self._init_preferences()
        self.connection_changed()

    def _init_preferences(self):
        self._spin_preferences = {
            'node': self.node, 'axis_count': self.count, 'axis': self.axis,
            'single_interval': self.single_interval, 'group_interval': self.group_interval,
            'new_node': self.new_node,
        }
        self._combo_preferences = {
            'management': self.management, 'protocol': self.protocol_choice,
            'nominal': self.nominal_choice, 'data': self.data_choice,
            'config': self.config_choice, 'query': self.query_choice,
        }
        saved = self.ctx.get_setting(SETTINGS_KEY, {})
        if isinstance(saved, dict):
            self._restore_preferences(saved)

        for field in (*self._spin_preferences.values(), *self.fan_outputs):
            field.valueChanged.connect(self._save_preferences)
        for combo in self._combo_preferences.values():
            combo.currentIndexChanged.connect(self._save_preferences)
        for editor in (self.single_editor, *self.group_editors):
            editor.mode.currentIndexChanged.connect(self._save_preferences)
            editor.ack.currentIndexChanged.connect(self._save_preferences)
            for fields in editor.fields.values():
                for field in fields:
                    field.valueChanged.connect(self._save_preferences)
        for code, fields in self.config_fields.items():
            if code not in proto.READ_ONLY:
                for field in fields:
                    field.valueChanged.connect(lambda _value, parameter=code: self._save_config_draft(parameter))
        self.fans_enabled.toggled.connect(self._save_preferences)
        self.tabs.currentChanged.connect(self._save_preferences)
        self.pn_number.textChanged.connect(self._save_preferences)
        self.pn_value.textChanged.connect(self._save_pn_draft)

    def _restore_preferences(self, saved):
        for key, drafts in (('config_drafts', self._config_drafts), ('pn_drafts', self._pn_drafts)):
            entries = saved.get(key)
            if isinstance(entries, dict):
                drafts.update({node: values.copy() for node, values in entries.items() if isinstance(values, dict)})
        for key, field in self._spin_preferences.items():
            restore_number(field, saved.get(key))
        for key, combo in self._combo_preferences.items():
            restore_combo(combo, saved.get(key))
        fans_enabled = saved.get('fans_enabled')
        if type(fans_enabled) is bool:
            self.fans_enabled.setChecked(fans_enabled)
        fan_outputs = saved.get('fan_outputs')
        if isinstance(fan_outputs, list):
            for field, value in zip(self.fan_outputs, fan_outputs):
                restore_number(field, value)
        self.single_editor.restore_settings(saved.get('single'))
        group_editors = saved.get('group')
        if isinstance(group_editors, list):
            for editor, values in zip(self.group_editors, group_editors):
                editor.restore_settings(values)
        address = saved.get('pn_number')
        if isinstance(address, str):
            self.pn_number.setText(address)
        page = saved.get('page')
        if isinstance(page, str) and page in self._pages:
            self.tabs.setCurrentWidget(self._pages[page])

    def _save_preferences(self):
        saved = {key: field.value() for key, field in self._spin_preferences.items()}
        saved.update({key: combo.currentData() for key, combo in self._combo_preferences.items()})
        saved.update(
            page=next(key for key, page in self._pages.items() if page is self.tabs.currentWidget()),
            fans_enabled=self.fans_enabled.isChecked(),
            fan_outputs=[field.value() for field in self.fan_outputs],
            single=self.single_editor.settings(),
            group=[editor.settings() for editor in self.group_editors],
            pn_number=self.pn_number.text(),
            config_drafts={node: drafts.copy() for node, drafts in self._config_drafts.items()},
            pn_drafts={node: drafts.copy() for node, drafts in self._pn_drafts.items()},
        )
        self.ctx.set_setting(SETTINGS_KEY, saved)

    def _save_config_draft(self, parameter):
        drafts = self._config_drafts.setdefault(str(self.node.value()), {})
        drafts[str(parameter)] = [field.value() for field in self.config_fields[parameter]]
        self._save_preferences()

    def _save_pn_draft(self, text):
        address = self._pn_address()
        if address is not None:
            drafts = self._pn_drafts.setdefault(str(self.node.value()), {})
            drafts[str(address)] = text
            self._save_preferences()

    def _label(self, key):
        label = QLabel(tr(key))
        self._labels.append((label, key))
        return label

    def _button(self, key, action):
        button = QPushButton(tr(key))
        self._labels.append((button, key))
        button.clicked.connect(action)
        return button

    def _page(self, key):
        page = SectionPage(tr(key))
        self._pages[key] = page
        self._labels.append((page, key))
        self.tabs.add_section(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(5, 4, 5, 4)
        return page, layout

    def _motion_buttons(self, layout, group):
        row = QHBoxLayout()
        row.addWidget(self._button('fast', lambda: self._send_motion(group, False)))
        self._cyclic_buttons[group] = self._button('start', lambda: self._send_motion(group, True))
        row.addWidget(self._cyclic_buttons[group])
        row.addWidget(self._label('interval'))
        interval = spin(1, 1000, 50, ' ms')
        row.addWidget(interval)
        row.addStretch()
        layout.addLayout(row)
        return interval

    def _single_page(self):
        _, layout = self._page('single')
        self.single_editor = MotionEditor()
        layout.addWidget(self.single_editor)
        self.single_ranges = self._button('ranges', lambda: self._load_ranges(self.node.value()))
        row = QHBoxLayout()
        row.addWidget(self.single_ranges)
        row.addStretch()
        layout.addLayout(row)
        self.single_interval = self._motion_buttons(layout, False)
        hint = self._label('cyclic_hint')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch()

    def _group_page(self):
        _, layout = self._page('group')
        hint = self._label('group_hint')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        self.count = spin(1, 7, 2)
        self.axis = spin(1, 2, 1)
        row.addWidget(self._label('count'))
        row.addWidget(self.count)
        row.addWidget(self._label('axis'))
        row.addWidget(self.axis)
        row.addWidget(self._button('group_enable', self._enable_group))
        row.addWidget(self._button('group_stop', self._stop_group))
        row.addStretch()
        layout.addLayout(row)
        self.group_states = QLabel()
        self.group_states.setWordWrap(True)
        layout.addWidget(self.group_states)
        self.group_feedback = QLabel()
        self.group_feedback.setWordWrap(True)
        layout.addWidget(self.group_feedback)
        self.group_editors = [MotionEditor() for _ in range(7)]
        self.axis_pages = CurrentPageStack()
        for editor in self.group_editors:
            self.axis_pages.addWidget(editor)
        layout.addWidget(self.axis_pages)
        row = QHBoxLayout()
        self.group_ranges = self._button('ranges', lambda: self._load_ranges(self.axis.value()))
        row.addWidget(self.group_ranges)
        self.fans_enabled = QCheckBox(tr('fan'))
        self._labels.append((self.fans_enabled, 'fan'))
        row.addWidget(self.fans_enabled)
        self.required_fans = self._label('fan')
        row.addWidget(self.required_fans)
        self.fan_outputs = [spin(0, 255, 255) for _ in self.group_editors]
        self.fan_pages = CurrentPageStack()
        self.fan_pages.setMaximumWidth(90)
        for output in self.fan_outputs:
            self.fan_pages.addWidget(output)
        row.addWidget(self.fan_pages)
        row.addStretch()
        layout.addLayout(row)
        self.group_interval = self._motion_buttons(layout, True)
        self.count.valueChanged.connect(self._group_changed)
        self.axis.valueChanged.connect(self._group_changed)
        self.fans_enabled.toggled.connect(self._group_changed)
        layout.addStretch()

    def _config_page(self):
        _, layout = self._page('params')
        row = QHBoxLayout()
        for code in (8, 3, 0x81, 0x82):
            row.addWidget(self._button(COMMANDS[code], lambda checked=False, cmd=code: self._manage(cmd)))
        row.addStretch()
        layout.addLayout(row)

        self.management = QComboBox()
        self.management_input = CurrentPageStack()
        self.new_node = spin(1, 0x7FE, 1)
        self.new_node.setDisplayIntegerBase(16)
        self.new_node.setPrefix('0x')
        self.protocol_choice = QComboBox()
        self.nominal_choice = QComboBox()
        self.data_choice = QComboBox()
        for item in (self.new_node, self.protocol_choice, self.nominal_choice, self.data_choice, QLabel('—')):
            self.management_input.addWidget(item)
        row = QHBoxLayout()
        row.addWidget(self.management)
        row.addWidget(self.management_input)
        row.addWidget(self._button('apply', self._apply_management))
        row.addStretch()
        layout.addLayout(row)
        self.management.currentIndexChanged.connect(self.management_input.setCurrentIndex)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        self.config_choice = QComboBox()
        form.addRow(self._label('config'), self.config_choice)
        self.config_fields = {}
        self.config_pages = CurrentPageStack()
        for code, (fmt, scales, units) in proto.CONFIG.items():
            page = QWidget()
            fields = QFormLayout(page)
            fields.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
            fields.setContentsMargins(0, 0, 0, 0)
            self.config_fields[code] = []
            names = (('min', 'max') if 5 <= code <= 10 else
                     ('loop_kp', 'inertia' if code == 14 else 'ki') if len(fmt) == 2 else ('value',))
            for kind, scale, unit, name in zip(fmt, scales, units, names):
                low, high = (-32768, 32767) if kind == 'h' else (0, 65535)
                if code in (1, 15):
                    high = 2000 if code == 1 else 1
                field = number_field(low / scale, high / scale, len(str(scale)) - 1, unit)
                field.setReadOnly(code in proto.READ_ONLY)
                self.config_fields[code].append(field)
                fields.addRow(self._label(name), field)
            self.config_pages.addWidget(page)
        form.addRow(self.config_pages)
        self.config_result = QLabel('—')
        self.config_result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addRow(self._label('config_result'), self.config_result)
        layout.addLayout(form)
        row = QHBoxLayout()
        row.addWidget(self._button('read', lambda: self._query(READBACK[self.config_choice.currentData()])))
        self.write_config = self._button('write', self._write_config)
        row.addWidget(self.write_config)
        row.addStretch()
        layout.addLayout(row)
        self.config_choice.currentIndexChanged.connect(self._config_changed)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        self.pn_number, self.pn_value = QLineEdit(), QLineEdit()
        self.pn_number.setPlaceholderText('100')
        self.pn_value.setPlaceholderText('0x00000000')
        form.addRow(self._label('pn_address'), self.pn_number)
        form.addRow(self._label('pn_value'), self.pn_value)
        self.pn_number.textChanged.connect(self._show_pn_result)
        self.pn_result = QLabel('—')
        self.pn_result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addRow(self._label('config_result'), self.pn_result)
        layout.addLayout(form)
        row = QHBoxLayout()
        row.addWidget(self._button('read', lambda: self._pn(False)))
        row.addWidget(self._button('write', lambda: self._pn(True)))
        hint = self._label('pn_hint')
        hint.setWordWrap(True)
        row.addWidget(hint, 1)
        layout.addLayout(row)
        layout.addStretch()

    def _diagnostics_page(self):
        _, layout = self._page('diagnostics')
        row = QHBoxLayout()
        self.query_choice = QComboBox()
        row.addWidget(self._label('reply_query'))
        row.addWidget(self.query_choice, 1)
        row.addWidget(self._button('read', lambda: self._query(self.query_choice.currentData())))
        row.addWidget(self._button('snapshot', self._snapshot))
        layout.addLayout(row)
        self.reply_age = QLabel()
        layout.addWidget(self.reply_age)
        self.motion_table = self._table()
        self.query_table = self._table()
        layout.addWidget(self._label('motion_data'))
        layout.addWidget(self.motion_table, 2)
        layout.addWidget(self._label('query_data'))
        layout.addWidget(self.query_table, 2)

    @staticmethod
    def _table():
        table = QTableWidget(0, 2)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.verticalHeader().hide()
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setAlternatingRowColors(True)
        return table

    @staticmethod
    def _set_rows(table, rows):
        table.setRowCount(len(rows))
        for index, (label, value) in enumerate(rows):
            for column, text in enumerate((label, value)):
                item = table.item(index, column)
                if item is None:
                    table.setItem(index, column, QTableWidgetItem(text))
                elif item.text() != text:
                    item.setText(text)

    def refresh_language(self):
        for widget, key in self._labels:
            if isinstance(widget, SectionPage):
                widget.setTitle(tr(key))
            else:
                widget.setText(tr(key))
        fill_combo(self.management, ((code, tr(COMMANDS[code])) for code in (4, 9, 10, 11, 5)))
        fill_combo(self.protocol_choice, ((3, tr('factory')), (1, 'CANopen')))
        fill_combo(self.nominal_choice, ((value, f'{value} kbps') for value in reversed(proto.BITRATES)))
        fill_combo(self.data_choice, [(5000, '5 Mbps'), (80, '80% (V109+)')]
                   + [(value, f'{value} kbps') for value in reversed(proto.BITRATES)])
        fill_combo(self.config_choice, ((code, tr(f'config.{code}')) for code in proto.CONFIG))
        fill_combo(self.query_choice, ((code, f'{code:02d} · {query_name(code)}') for code in proto.QUERY_CODES))
        self.single_editor.refresh_language()
        for editor in self.group_editors:
            editor.refresh_language()
        self.fans_enabled.setToolTip(tr('fan_hint'))
        self.required_fans.setToolTip(tr('fan_hint'))
        self.fan_pages.setToolTip(tr('fan_hint'))
        for table in (self.motion_table, self.query_table):
            table.setHorizontalHeaderLabels([tr('reply_query'), tr('value')])
        self._group_changed()
        self._sync_motion_buttons()
        self._config_changed(update_fields=False)
        self._show_diagnostics()
        self._refresh_connection()
        self._render_status()

    def _group_changed(self):
        self.axis.setMaximum(self.count.value())
        index = self.axis.value() - 1
        self.axis_pages.setCurrentIndex(index)
        self.fan_pages.setCurrentIndex(index)
        full_group = self.count.value() == 7
        self.fans_enabled.setVisible(not full_group)
        self.required_fans.setVisible(full_group)
        self.fan_pages.setEnabled(full_group or self.fans_enabled.isChecked())
        self._refresh_ranges()
        self._refresh_enable()
        self._show_group_feedback()

    def _refresh_enable(self):
        state = self.enable_states.get(self.node.value(), 'unknown')
        self.node_state.setText(tr(state))
        enabled = [str(node) for node in self._group_nodes() if self.enable_states.get(node) == 'enabled']
        self.group_states.setText(f"{tr('enabled')}  {' / '.join(enabled) if enabled else '—'}")

    def _refresh_ranges(self):
        for node, button in ((self.node.value(), self.single_ranges), (self.axis.value(), self.group_ranges)):
            bounds = self.ranges.get(node, {})
            button.setText(tr('ranges_ready' if len(bounds) == 6 else 'ranges'))
            button.setToolTip('\n'.join(f'{tr(name)}  {low:g} … {high:g}'
                                       for name, (low, high) in bounds.items()))

    def _refresh_node(self):
        self._refresh_enable()
        self._refresh_ranges()
        self._config_changed()
        self._show_pn_result()
        self._show_diagnostics()

    def _refresh_connection(self):
        if not self.ctx.is_connected():
            self.bus.setText(tr('setup'))
        elif self._fd_active():
            self.bus.setText(tr('ready', bus='CAN FD · 1000 / 5000 kbps') if self._fd_timing_matches()
                             else tr('fd_timing'))
        else:
            self.bus.setText(tr('ready', bus=f'CAN · {self.ctx.get_bitrate() // 1000} kbps'))

    def _set_status(self, key, **args):
        self._status = key, args
        self._render_status()

    def _render_status(self):
        if self._status is None:
            self.message.setText('—')
            return
        key, args = self._status
        if key == 'offline':
            self.message.setText(_('Error.NotConnected'))
            return
        args = args.copy()
        if 'request' in args:
            node, kind, code = args.pop('request')
            label = (tr(COMMANDS[code]) if kind == 'management' else query_name(code) if kind == 'query'
                     else tr(f'config.{code}') if code in proto.CONFIG
                     else f'Pn · {tr("write" if code == 0x10 else "read")}')
            args['action'] = tr('nodereq', node=motor_id(node), action=label) if node else label
        if key == 'range_field':
            args['field'] = tr(args['field'])
        if key == 'stopped_alarm':
            args['alarm'] = alarm_class(args['alarm'])
        elif key == 'stopped_alarm_code':
            args['alarm'] = self._query_value(proto.ALARM_QUERY, (args['alarm'],))
        self.message.setText(tr(key, **args))

    def _confirm(self, key, **args):
        return QMessageBox.question(self, tr('confirm'), tr(key, **args), QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) == QMessageBox.Yes

    def _can_send(self, *, fd_only=False, allow_repeat=False):
        if not self.ctx.is_connected():
            self._set_status('offline')
            return False
        if fd_only and not self._fd_active():
            self._set_status('fd_only')
            return False
        if self._fd_active() and not self._fd_timing_matches():
            self._set_status('fd_timing')
            return False
        if self.repeat is not None and not allow_repeat:
            self._set_status('cyclic', interval=self.send_timer.interval())
            return False
        return True

    def _fd_timing_matches(self):
        return self.ctx.get_bitrate() == 1_000_000 and self.ctx.get_data_bitrate() == 5_000_000

    def _fd_active(self):
        return self.ctx.get_data_bitrate() is not None

    def _request(self, key, frame, value=None, *, quiet=False):
        if key in self.pending:
            if not quiet:
                self._set_status('busy')
            return False
        self.pending[key] = Pending(monotonic() + REPLY_TIMEOUT, value, quiet)
        self.ctx.send_frame(frame)
        if not quiet:
            self._set_status('waiting', request=key)
        return True

    def _manage(self, code, node=None, value=None, *, quiet=False):
        if not self._can_send(allow_repeat=code == 7):
            return
        node = self.node.value() if node is None else node
        scope = 0 if code in (5, 0x82) else node
        existing = [key for key in self.pending if key[1] == 'management'
                    and (not scope or not key[0] or key[0] == scope)]
        if code != 7 and existing:
            self._set_status('busy')
            return
        if code == 6 and self._has_parameter_write(node):
            self._set_status('busy')
            return
        if code in (3, 4, 5, 9, 10, 11) and self.enable_states.get(node) != 'disabled':
            self._set_status('disable_first', node=motor_id(node))
            return
        warning = {3: 'zero_confirm', 4: 'restart', 5: 'isolated_reset', 9: 'restart',
                   10: 'restart', 11: 'restart', 0x82: 'isolated_find'}.get(code)
        if warning and not self._confirm(warning):
            return
        if not self._can_send(allow_repeat=code == 7):
            return
        if code == 7:
            for key in existing:
                if key[0] == node and key[2] != 7:
                    self.pending.pop(key)
        key = (scope, 'management', code)
        frame = proto.management(node, code, self._fd_active(), value)
        if self._request(key, frame, value, quiet=quiet) and code in (6, 7):
            self.enable_states.pop(node, None)
            if code == 6:
                self.armed.add(node)
            self._refresh_enable()

    def _apply_management(self):
        code = self.management.currentData()
        value = {4: self.new_node.value(), 9: self.protocol_choice.currentData(),
                 10: self.nominal_choice.currentData(), 11: self.data_choice.currentData()}.get(code)
        self._manage(code, value=value)

    def _group_nodes(self):
        return tuple(range(1, self.count.value() + 1))

    def _enable_group(self):
        if self._can_send(fd_only=True) and self._confirm('enable_group_confirm', count=self.count.value()):
            for node in self._group_nodes():
                self._manage(6, node)

    def _stop_selected(self):
        self._stop(self.repeat_nodes or (self.node.value(),))

    def _stop_group(self):
        self._stop(self._group_nodes())

    def _stop(self, nodes, *, quiet=False):
        if set(nodes).intersection(self.repeat_nodes):
            self._end_repeat()
        for node in sorted(nodes):
            self.single_requests.pop(node, None)
            self.alarm_checks.pop(node, None)
            self._manage(7, node, quiet=quiet)

    def _stop_for_feedback(self, node, reason, **details):
        logger.warning('Motion protection stopped node 0x%03X: %s (reply type=%s, details=%s)',
                       node, reason, self.repeat_acks.get(node), details)
        self._stop(self.repeat_nodes if node in self.repeat_acks else (node,), quiet=True)
        self._set_status(reason, node=motor_id(node), **details)

    def _load_ranges(self, node):
        if not self._can_send():
            return
        self.ranges.pop(node, None)
        for code in proto.RANGE_QUERIES:
            self._query(code, node)
        self._refresh_ranges()

    def _send_motion(self, group, repeat):
        updating = repeat and self.repeat is not None and self.repeat.extended == group
        if not self._can_send(fd_only=group, allow_repeat=updating):
            return
        nodes = self._group_nodes() if group else (self.node.value(),)
        editors = self.group_editors[:len(nodes)] if group else (self.single_editor,)
        delay = (self.group_interval if group else self.single_interval).value()
        acks = {}
        payloads = []
        for node, editor in zip(nodes, editors):
            if self.enable_states.get(node) != 'enabled':
                self._set_status('enable_first', node=motor_id(node))
                return
            if not repeat and self._awaiting_alarm_code(node):
                self._set_status('checking_alarm', node=motor_id(node), raw=self.alarm_checks[node].raw)
                return
            ack = editor.ack.currentData()
            if repeat and ack == 0:
                if group:
                    self.axis.setValue(node)
                self._set_status('cyclic_ack_required', node=motor_id(node))
                return
            watchdog = self.readbacks.get((node, 31))
            if repeat and watchdog and 0 < watchdog[0] <= delay:
                self._set_status('cyclic_watchdog', node=motor_id(node), watchdog=watchdog[0])
                return
            acks[node] = ack
            try:
                payloads.append(editor.payload(self.ranges.get(node)))
            except ValueError as error:
                reason = str(error)
                if group:
                    self.axis.setValue(node)
                if reason == 'read_ranges':
                    self._set_status('ranges_missing')
                elif reason in proto.RANGE_NAMES:
                    self._set_status('range_field', field=reason)
                else:
                    self._set_status('range')
                return
        if group:
            if not updating and not self._confirm('group_confirm', count=len(nodes)):
                return
            send_fans = len(nodes) == 7 or self.fans_enabled.isChecked()
            fans = [field.value() for field in self.fan_outputs[:len(nodes)]] if send_fans else None
            frame = proto.group_motion(payloads, fans)
        else:
            frame = proto.motion(nodes[0], payloads[0], self._fd_active())
        if not self._can_send(fd_only=group, allow_repeat=updating):
            return
        for node in nodes:
            if self.enable_states.get(node) != 'enabled':
                self._set_status('enable_first', node=motor_id(node))
                return
        if not repeat:
            sent_at = time()
            for node, ack in acks.items():
                self.alarm_checks.pop(node, None)
                if ack:
                    self.single_requests[node] = (ack, sent_at)
                else:
                    self.single_requests.pop(node, None)
            self.ctx.send_frame(frame)
            self._set_status('sending')
            return
        if updating:
            self.ctx.cancel_latest_frame(self.repeat)
        now = monotonic()
        for node in nodes:
            self.single_requests.pop(node, None)
            if not updating and not self._awaiting_alarm_code(node):
                self.alarm_checks.pop(node, None)
            if self.repeat_acks.get(node) != acks[node]:
                self.last_feedback[node] = now
                self.feedback_confirmed.discard(node)
        self.repeat, self.repeat_nodes = frame, nodes
        self.repeat_acks = acks
        self.repeat_started_at = time()
        if not updating:
            logger.info('Cyclic motion started: interval=%d ms, nodes and reply types=%s', delay, acks)
            self.send_timer.start(delay)
            self._lock_motion(True)
        self._show_cycle_status()
        self._send_tick()

    def _show_cycle_status(self):
        waiting = next((node for node in self.repeat_nodes if self._awaiting_alarm_code(node)), None)
        if waiting is not None:
            self._set_status('checking_alarm', node=motor_id(waiting), raw=self.alarm_checks[waiting].raw)
        elif len(self.feedback_confirmed) == len(self.repeat_acks):
            self._set_status('cyclic', interval=self.send_timer.interval())
        else:
            self._set_status('cyclic_waiting')

    def _lock_motion(self, locked):
        for widget in (self.node, self.count, self.single_interval, self.group_interval):
            widget.setEnabled(not locked)
        self._sync_motion_buttons()

    def _sync_motion_buttons(self):
        for group, button in self._cyclic_buttons.items():
            active = self.repeat is not None and self.repeat.extended == group
            button.setText(tr('update_target' if active else 'start'))

    def _end_repeat(self):
        if self.repeat is not None:
            self.send_timer.stop()
            self.ctx.cancel_latest_frame(self.repeat)
            self.repeat, self.repeat_nodes = None, ()
            self.last_feedback.clear()
            self.repeat_acks.clear()
            self.feedback_confirmed.clear()
            self._lock_motion(False)

    def _send_tick(self):
        if not self.ctx.is_connected():
            self.connection_changed()
            return
        if self.repeat is None:
            return
        if self.repeat.fd != self._fd_active() or (self.repeat.fd and not self._fd_timing_matches()):
            self._stop(self.repeat_nodes, quiet=True)
            self._set_status('fd_timing')
            return
        if any(self._awaiting_alarm_code(node) for node in self.repeat_nodes):
            return
        now = monotonic()
        for node, last in self.last_feedback.items():
            if now - last >= REPLY_TIMEOUT:
                reason = 'stopped_feedback' if node in self.feedback_confirmed else 'no_first_feedback'
                self._stop_for_feedback(node, reason)
                return
        self.ctx.send_latest_frame(self.repeat, max_queue_age=0.1,
                                   interval_ms=self.send_timer.interval())

    def _awaiting_alarm_code(self, node):
        check = self.alarm_checks.get(node)
        return check is not None and not check.cleared

    def _check_motion_alarm(self, node, raw, now):
        if raw in proto.ALARM_CLASSES:
            self._stop_for_feedback(node, 'stopped_alarm', alarm=raw)
            return False
        check = self.alarm_checks.get(node)
        if not raw:
            if check is not None and check.cleared and (node, 'query', proto.ALARM_QUERY) not in self.pending:
                self.alarm_checks.pop(node)
            return not self._awaiting_alarm_code(node)
        if check is None or check.raw != raw:
            check = self.alarm_checks[node] = AlarmCheck(raw)
            if node in self.repeat_acks:
                self.ctx.cancel_latest_frame(self.repeat)
            self._set_status('checking_alarm', node=motor_id(node), raw=raw)
        if now >= check.next_query:
            key = (node, 'query', proto.ALARM_QUERY)
            if key not in self.pending:
                frame = proto.query(node, proto.ALARM_QUERY, self._fd_active())
                self._request(key, frame, quiet=True)
                check.next_query = now + ALARM_RECHECK_INTERVAL
        return check.cleared

    def _complete_alarm_check(self, node, code):
        check = self.alarm_checks[node]
        if code:
            self._stop_for_feedback(node, 'stopped_alarm_code', alarm=code, raw=check.raw)
        elif not check.cleared:
            check.cleared = True
            if node in self.repeat_acks:
                self.feedback_confirmed.add(node)
                ready = not any(self._awaiting_alarm_code(axis) for axis in self.repeat_nodes)
                if ready:
                    # Give the group a fresh reply window after the deliberate pause.
                    self.last_feedback = dict.fromkeys(self.repeat_nodes, monotonic())
                self._show_cycle_status()
                if ready:
                    self._send_tick()
            else:
                self.alarm_checks.pop(node)
                self._set_status('alarm_check_clear', node=motor_id(node), raw=check.raw)

    def _query(self, code, node=None):
        if not self._can_send(fd_only=code == 47, allow_repeat=True):
            return
        node = self.node.value() if node is None else node
        if self._has_parameter_write(node):
            self._set_status('busy')
            return
        key = (node, 'query', code)
        if code == 29 and key not in self.pending:
            self.uuid.pop(node, None)
        self._request(key, proto.query(node, code, self._fd_active()))

    def _snapshot(self):
        for code in (1, 2, 3, 31, 36, 37, 38, 39, 40):
            self._query(code)

    def _config_changed(self, index=None, *, update_fields=True):
        code = self.config_choice.currentData()
        self.config_pages.setCurrentIndex(self.config_choice.currentIndex())
        self.write_config.setEnabled(code not in proto.READ_ONLY)
        values = self.readbacks.get((self.node.value(), READBACK[code]))
        self.config_result.setText(self._query_value(READBACK[code], values) if values else '—')
        if update_fields:
            fields = self.config_fields[code]
            draft = self._config_drafts.get(str(self.node.value()), {}).get(str(code))
            use_draft = code not in proto.READ_ONLY and isinstance(draft, list) and len(draft) == len(fields)
            for i, field in enumerate(fields):
                with QSignalBlocker(field):
                    field.setValue(values[i] if values else 0)
                    if use_draft:
                        restore_number(field, draft[i])

    def _can_write(self, node):
        if not self._can_send():
            return False
        if self.enable_states.get(node) != 'disabled':
            self._set_status('disable_first', node=motor_id(node))
            return False
        if any(key[0] == node for key in self.pending):
            self._set_status('busy')
            return False
        return True

    def _has_parameter_write(self, node):
        return any(scope == node and kind == 'config' and code != 0x11
                   for scope, kind, code in self.pending)

    def _write_config(self):
        node, code = self.node.value(), self.config_choice.currentData()
        if not self._can_write(node):
            return
        values = tuple(field.value() for field in self.config_fields[code])
        try:
            proto.configure(node, code, values, False)
        except ValueError as error:
            self._set_status('minmax' if str(error) == 'minmax' else 'range')
            return
        if code == 11 and values[0] == 0 and not self._confirm('watchdog_off'):
            return
        if not self._confirm('write_confirm', name=tr(f'config.{code}')) or not self._can_write(node):
            return
        frame = proto.configure(node, code, values, self._fd_active())
        if self._request((node, 'config', code), frame, round(values[0] * 100) if code == 1 else None):
            if 5 <= code <= 10:
                self.ranges.get(node, {}).pop(proto.RANGE_NAMES[code - 5], None)
                self._refresh_ranges()

    def _pn(self, write):
        node = self.node.value()
        if not (self._can_write(node) if write else self._can_send()):
            return
        try:
            number = int(self.pn_number.text(), 16)
            entry = self.pn_value.text().strip()
            value = int(entry, 16 if entry.lower().lstrip('+-').startswith('0x') else 10) if write else None
            frame = proto.pn_command(node, number, self._fd_active(), value)
        except ValueError:
            self._set_status('pn')
            return
        if write and (not self._confirm('pn_confirm', value=value & 0xFFFFFFFF, number=number)
                      or not self._can_write(node)):
            return
        if self._request((node, 'config', frame.data[1]), frame, number) and write:
            self.ranges.pop(node, None)
            self._refresh_ranges()

    def _pn_address(self):
        try:
            number = int(self.pn_number.text(), 16)
        except ValueError:
            return None
        return number if 0 <= number <= 0xFFFF else None

    def _show_pn_result(self, text=None, *, for_number=None):
        number = self._pn_address()
        if for_number is not None and number != for_number:
            return
        node = self.node.value()
        result = self.pn_results.get((node, number))
        result_text = f'0x{result:08X}' if result is not None else ''
        self.pn_result.setText(result_text or '—')
        draft = self._pn_drafts.get(str(node), {}).get(str(number))
        with QSignalBlocker(self.pn_value):
            self.pn_value.setText(draft if isinstance(draft, str) else result_text)

    def _complete_management(self, frame):
        for key, pending in tuple(self.pending.items()):
            node, kind, code = key
            if kind != 'management':
                continue
            result = proto.management_result(frame, node, code, pending.value)
            if result is None:
                continue
            self.pending.pop(key)
            ok, value = result
            if not pending.quiet:
                self._set_status('ok' if ok else 'failed', request=key)
            elif not ok:
                logger.warning('Drive 0x%03X rejected protective disable', node)
            if ok and code in (6, 7):
                self.enable_states[node] = 'enabled' if code == 6 else 'disabled'
                if code == 7:
                    self.armed.discard(node)
                self._refresh_enable()
            elif ok and code == 0x82:
                self.node.setValue(value)
                self._set_status('discovered', node=motor_id(value))
            elif ok and code == 0x81:
                self._set_status('auto_mode' if value == 1 else 'qa_mode')
            elif ok and code in (3, 4, 5, 9, 10, 11):
                self._set_status('restart')
            return

    def _save_readback(self, node, code, values):
        self.readbacks[node, code] = values
        if code in proto.RANGE_QUERIES:
            name = proto.RANGE_QUERIES[code]
            bounds = self.ranges.setdefault(node, {})
            if values[0] < values[1]:
                bounds[name] = values
            else:
                bounds.pop(name, None)
            self._refresh_ranges()
        if node == self.node.value() and READBACK[self.config_choice.currentData()] == code:
            self._config_changed()

    def _complete_feedback(self, node, reply):
        kind = 'config' if reply.kind == 4 else 'query'
        key = (node, kind, reply.code)
        pending = self.pending.get(key)
        if pending is None:
            return
        values = reply.values
        if reply.kind == 5 and reply.code == 29:
            part, data = values
            chunks = self.uuid.setdefault(node, {})
            chunks[part] = data
            if len(chunks) != 3:
                return
            values = (b''.join(chunks[i] for i in (1, 2, 3)).hex().upper(),)
        if reply.kind == 4 and isinstance(values[0], bool) and reply.code != 1 and values[0]:
            return
        self.pending.pop(key)
        if reply.kind == 4 and isinstance(values[0], bool) and not values[0]:
            self._set_status('failed', request=key)
            return
        if reply.kind == 5:
            self._save_readback(node, reply.code, values)
            if reply.code == proto.ALARM_QUERY and node in self.alarm_checks:
                self._complete_alarm_check(node, values[0])
                return
        elif reply.code in (0x10, 0x11):
            self.pn_results[node, pending.value] = values[0]
            if node == self.node.value():
                self._show_pn_result(for_number=pending.value)
        elif reply.code in READBACK:
            if reply.code == 1:
                values = (pending.value / 100,)
            self._save_readback(node, READBACK[reply.code], values)
        if not pending.quiet:
            self._set_status('ok', request=key)

    def on_frames(self, frames):
        now = monotonic()
        wall_now = time()
        update = False
        group_axis = self.axis.value()
        group_update = False
        watched = {self.node.value(), group_axis, *self.repeat_nodes, *self.armed}
        watched.update(key[0] for key in self.pending)
        for frame in frames:
            if frame.can_id == proto.MANAGEMENT_ID:
                self._complete_management(frame)
                continue
            node = frame.can_id
            if node not in watched:
                continue
            reply = proto.parse_reply(frame, self.ranges.get(node, {}))
            if reply is None:
                continue
            if reply.kind in MOTION_FIELDS:
                capture = frame.timestamp or wall_now
                received_at = now - max(0, wall_now - capture)
                self.motion_replies[node] = received_at, reply
                group_update |= node == group_axis
                if node in self.repeat_acks:
                    if reply.kind == self.repeat_acks[node] and capture >= self.repeat_started_at:
                        self.last_feedback[node] = received_at
                        if self._check_motion_alarm(node, reply.error, now):
                            if node not in self.feedback_confirmed:
                                self.feedback_confirmed.add(node)
                                self._show_cycle_status()
                elif node in self.single_requests:
                    expected, sent_at = self.single_requests[node]
                    if wall_now - sent_at >= REPLY_TIMEOUT:
                        self.single_requests.pop(node)
                    elif reply.kind == expected and capture >= sent_at:
                        self.single_requests.pop(node)
                        self._check_motion_alarm(node, reply.error, now)
            else:
                self._complete_feedback(node, reply)
            update |= node == self.node.value()
        if update:
            self._show_diagnostics()
        if group_update:
            self._show_group_feedback()

    def _show_group_feedback(self):
        received = self.motion_replies.get(self.axis.value())
        if received is None:
            self.group_feedback.setText('—')
            return
        _, reply = received
        values = [f'{tr(key)} {physical(value, unit)}'
                  for (key, unit), value in zip(MOTION_FIELDS[reply.kind][:3], reply.values)
                  if value is not None]
        if reply.error:
            values.append(alarm_class(reply.error))
        self.group_feedback.setText('  /  '.join(values))

    def _query_value(self, code, values):
        if code in proto.QUERY_CONFIG:
            config = proto.QUERY_CONFIG[code]
            if code == 35 and values[0] in (0, 1):
                return tr('on' if values[0] else 'off')
            return ' / '.join(physical(value, unit) for value, unit in zip(values, proto.CONFIG[config][2]))
        if code == 30:
            sw, hw, protocol = ('.'.join(map(str, part)) for part in values)
            report = tr('report', sw=sw, hw=hw)
            return f'{report} / {tr("version", version=protocol)}' if protocol else report
        if code == 36:
            alarm = values[0]
            if alarm == 0:
                return tr('alarm.0')
            number = f'{alarm:03X}'
            key = f'alarm.{number}'
            return f'A.{number} · {tr(key)}' if key in STRINGS else f'A.{number}'
        if code in proto.QUERY_SCALAR:
            return physical(values[0], proto.QUERY_SCALAR[code][3])
        return ' / '.join(str(value) for value in values)

    def _show_diagnostics(self):
        node = self.node.value()
        received = self.motion_replies.get(node)
        self._show_age()
        rows = []
        if received:
            _, reply = received
            alarm = alarm_class(reply.error) if reply.error else tr('alarm.0')
            rows = [(tr('ack'), tr(f'ack{reply.kind}')), (tr('alarm_class'), alarm)]
            rows += [(tr(key), physical(value, unit))
                     for (key, unit), value in zip(MOTION_FIELDS[reply.kind], reply.values)]
        self._set_rows(self.motion_table, rows)
        self._set_rows(self.query_table, [(query_name(code), self._query_value(code, self.readbacks[node, code]))
                                          for code in proto.QUERY_CODES if (node, code) in self.readbacks])

    def _show_age(self):
        received = self.motion_replies.get(self.node.value())
        age = tr('age', age=monotonic() - received[0]) if received else '—'
        self.reply_age.setText(f"{tr('reply_state')}  {age}")

    def _expire(self):
        if self.ctx.is_connected() != self._connected:
            self.connection_changed()
        elif self._connected:
            self._refresh_connection()
        now = monotonic()
        for key, request in tuple(self.pending.items()):
            if request.deadline <= now:
                self.pending.pop(key)
                node, kind, code = key
                if kind == 'query' and code == proto.ALARM_QUERY and node in self.alarm_checks:
                    self._stop_for_feedback(node, 'alarm_check_timeout', raw=self.alarm_checks[node].raw)
                elif not request.quiet:
                    self._set_status('timeout', request=key)
                elif kind == 'management':
                    logger.warning('Drive 0x%03X did not acknowledge protective disable', key[0])
        self._show_age()

    def connection_changed(self):
        self._end_repeat()
        self._connected = self.ctx.is_connected()
        for cache in (self.pending, self.ranges, self.readbacks, self.pn_results, self.uuid,
                      self.motion_replies, self.single_requests, self.alarm_checks, self.enable_states, self.armed):
            cache.clear()
        self._status = None
        self._render_status()
        self._refresh_connection()
        self._refresh_node()
        self._show_group_feedback()

    def shutdown(self):
        self._end_repeat()
        self.status_timer.stop()
        if self.ctx.is_connected():
            for node in sorted(self.armed):
                self.ctx.send_frame(proto.management(node, 7, self._fd_active()))
