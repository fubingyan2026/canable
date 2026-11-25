"""Compact native Qt editors for the five supported motion modes."""

from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFormLayout, QSizePolicy, QStackedWidget,
                                QVBoxLayout, QWidget)

from .protocol import motion_payload
from .strings import tr


FIELDS = {
    'speed': (('target_speed', 'rpm', -1e9, 1e9, 3), ('current_limit', 'A', 0, 6553.5, 1)),
    'position': (('target_pos', '°', -1e9, 1e9, 3), ('speed_limit', 'rpm', 0, 3276.7, 1),
                 ('current_limit', 'A', 0, 409.5, 1)),
    'mit': (('kp', 'N·m/rad', 0, 65535, 3), ('kd', 'N·m/(rad/s)', 0, 65535, 3),
            ('target_pos', 'rad', -327.68, 327.67, 4), ('target_speed', 'rad/s', -327.68, 327.67, 4),
            ('feedforward', 'N·m', -3276.8, 3276.7, 3)),
    'current': (('target_current', 'A', -327.68, 327.67, 2),),
    'torque': (('target_torque', 'N·m', -327.68, 327.67, 2),),
}


def fill_combo(combo, choices):
    """Set user-facing labels while retaining the selected data value."""
    choices = list(choices)
    selected = combo.currentData()
    blocked = combo.blockSignals(True)
    combo.clear()
    for value, label in choices:
        combo.addItem(label, value)
    combo.setCurrentIndex(max(0, combo.findData(selected)))
    metrics = combo.fontMetrics()
    # The host's compact style still reserves room for the arrow and text padding.
    combo.setMinimumWidth(max(metrics.horizontalAdvance(label) for _, label in choices) + 64)
    combo.blockSignals(blocked)


def number_field(low, high, decimals, unit=''):
    field = QDoubleSpinBox()
    field.setDecimals(decimals)
    field.setRange(low, high)
    field.setSuffix(f' {unit}' if unit else '')
    field.setSingleStep(10 ** -min(decimals, 1))
    field.setKeyboardTracking(False)
    return field


def restore_combo(combo, value):
    if type(value) in (int, str):
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)


def restore_number(field, value):
    if (type(value) is int or (isinstance(field, QDoubleSpinBox) and type(value) is float)):
        if field.minimum() <= value <= field.maximum():
            field.setValue(value)


class CurrentPageStack(QStackedWidget):
    """Keep short forms compact when another page has more fields."""

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.currentChanged.connect(self.updateGeometry)

    def sizeHint(self):
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()

    def minimumSizeHint(self):
        page = self.currentWidget()
        if page is not None:
            return page.minimumSizeHint().expandedTo(page.minimumSize())
        return super().minimumSizeHint()


class MotionEditor(QWidget):
    def __init__(self):
        super().__init__()
        self.fields = {}
        self.labels = []
        self._acks = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        self.mode = QComboBox()
        self.ack = QComboBox()
        for combo, label in ((self.mode, 'control_mode'), (self.ack, 'ack')):
            form.addRow(' ', combo)
            self.labels.append((form.labelForField(combo), label))
        layout.addLayout(form)
        self.pages = CurrentPageStack()
        layout.addWidget(self.pages)
        for mode, specs in FIELDS.items():
            page = QWidget()
            page_form = QFormLayout(page)
            page_form.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
            page_form.setContentsMargins(0, 0, 0, 0)
            self.fields[mode] = []
            for key, unit, low, high, decimals in specs:
                field = number_field(low, high, decimals, unit)
                page_form.addRow(' ', field)
                self.labels.append((page_form.labelForField(field), key))
                self.fields[mode].append(field)
            self.pages.addWidget(page)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.ack.currentIndexChanged.connect(self._remember_ack)
        self.refresh_language()

    def refresh_language(self):
        for label, key in self.labels:
            label.setText(tr(key))
        fill_combo(self.mode, ((mode, tr(mode)) for mode in FIELDS))
        self._mode_changed()

    def _mode_changed(self):
        mode = self.mode.currentData()
        acks = self._ack_choices(mode)
        fill_combo(self.ack, ((ack, tr(f'ack{ack}')) for ack in acks))
        default_ack = {'speed': 3, 'position': 2}.get(mode, 1)
        restore_combo(self.ack, self._acks.get(mode, default_ack))
        self.ack.setEnabled(mode != 'mit')
        self.pages.setCurrentIndex(self.mode.currentIndex())

    @staticmethod
    def _ack_choices(mode):
        return (1,) if mode == 'mit' else range(3 if mode == 'position' else 4)

    def _remember_ack(self):
        self._acks[self.mode.currentData()] = self.ack.currentData()

    def settings(self):
        return {
            'mode': self.mode.currentData(),
            'acks': self._acks.copy(),
            'values': {mode: {spec[0]: field.value() for spec, field in zip(FIELDS[mode], fields)}
                       for mode, fields in self.fields.items()},
        }

    def restore_settings(self, saved):
        if not isinstance(saved, dict):
            return
        acks = saved.get('acks')
        if isinstance(acks, dict):
            self._acks.update({mode: ack for mode, ack in acks.items()
                               if mode in FIELDS and type(ack) is int and ack in self._ack_choices(mode)})
        values = saved.get('values')
        if isinstance(values, dict):
            for mode, fields in self.fields.items():
                targets = values.get(mode)
                if isinstance(targets, dict):
                    for spec, field in zip(FIELDS[mode], fields):
                        restore_number(field, targets.get(spec[0]))
        restore_combo(self.mode, saved.get('mode'))
        self._mode_changed()

    def payload(self, ranges):
        mode = self.mode.currentData()
        values = tuple(field.value() for field in self.fields[mode])
        return motion_payload(mode, values, self.ack.currentData(), ranges)
