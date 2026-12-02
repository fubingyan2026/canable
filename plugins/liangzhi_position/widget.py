"""Independent CAN Simple position controls for Liangzhi nodes 1 and 2."""
import csv
from datetime import datetime
import math
from pathlib import Path
import struct
import time

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtSerialPort import QSerialPortInfo
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QPushButton, QSizePolicy, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from cangui.i18n import _
from cangui.plugin_ui import FlowLayout
from plugins.liangzhi_motor import protocol as can
from .qj886 import Qj886Link
from .recorder import CsvRecorder


def tr(key):
    return _("LiangzhiPosition." + key)


def _spin(minimum, maximum, value=0, step=0.01):
    return QDoubleSpinBox(decimals=3, minimum=minimum, maximum=maximum,
                          value=value, singleStep=step, keyboardTracking=False)


def _row(*widgets):
    layout = FlowLayout()
    for widget in widgets:
        layout.addWidget(widget)
    return layout


def _readout(example="", *, numeric=True):
    label = QLabel("—", textFormat=Qt.TextFormat.PlainText)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    if numeric:
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setPointSizeF(label.font().pointSizeF())
        label.setFont(font)
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    label.setMinimumWidth(label.fontMetrics().horizontalAdvance(example))
    return label


def _set_readout(label, text):
    if label.text() != text:
        label.setText(text)


def _readout_number(value, decimals):
    text = f"{value:.{decimals}f}"
    return text if len(text) <= 11 else f"{value:.{decimals}e}"


class AxisPanel(QGroupBox):
    DEFAULT_RATIO = 35.0
    SLIDER_STEPS = 1000
    SLIDER_INTERVAL_MS = 50
    FEEDBACK_TIMEOUT = 1.5
    ANGULAR_LIMIT = 60_000_000.0
    SPEED_LIMIT = 10_000_000.0

    def __init__(self, node, ctx, transport):
        super().__init__()
        self.node = node
        self.ctx = ctx
        self._transport = transport
        self._translations = []
        self._heartbeat = None
        self._position = None
        self._current = None
        self._torque = None
        self._last_target = None
        self._status = None
        self._position_received_at = 0
        self._heartbeat_received_at = 0
        self._heartbeat_faults = 0
        self._reciprocal_target = None
        self._reciprocal_sent_at = 0
        self._reciprocal_timer = QTimer(self, interval=100)
        self._reciprocal_timer.timeout.connect(self._reciprocal_tick)
        self._pending_slider = False
        self._clear_position_since = None
        self._clear_position_timer = QTimer(self, singleShot=True, interval=1500)
        self._clear_position_timer.timeout.connect(self._clear_position_timeout)
        self._drag_timer = QTimer(self, singleShot=True, interval=self.SLIDER_INTERVAL_MS)
        self._drag_timer.timeout.connect(self._flush_slider)

        root = QVBoxLayout(self)
        self.readouts = {}
        feedback = QGridLayout(horizontalSpacing=6, verticalSpacing=2)
        rows = (
            (("AxisState", "Closed loop (8)"), ("AxisFault", "0xFFFFFFFF")),
            (("PositionFeedback", "-99999.9999"), ("VelocityFeedback", "-99999.9999")),
            (("CurrentTarget", "-999.999"), ("CurrentActual", "-999.999")),
            (("TorqueTarget", "-999.999"), ("TorqueActual", "-999.999")),
        )
        for row, pair in enumerate(rows):
            for column, (key, example) in enumerate(pair):
                value = self.readouts[key] = _readout(example, numeric=key != "AxisState")
                name = self._label(key)
                if column:
                    name.setIndent(6)
                feedback.addWidget(name, row, column * 2)
                feedback.addWidget(value, row, column * 2 + 1)
        feedback.setColumnStretch(1, 1)
        feedback.setColumnStretch(3, 1)
        root.addLayout(feedback)
        root.addLayout(_row(self._button("ReadFeedback", self._read_feedback)))
        self.gear_ratio = _spin(0.001, 1e6, self.DEFAULT_RATIO)
        root.addLayout(_row(self._label("GearRatio"), self.gear_ratio))

        self.drive_speed_limit = _spin(0, self.SPEED_LIMIT, step=0.1)
        self.current_limit = _spin(0, 1000, step=0.1)
        apply_limits = self._button("ApplyDriveLimits", self._set_drive_limits)
        limits = QGridLayout(horizontalSpacing=4, verticalSpacing=2)
        fields = (("DriveCurrentLimit", self.current_limit), ("DriveSpeedLimit", self.drive_speed_limit))
        for row, (key, editor) in enumerate(fields):
            self._translations.append(lambda editor=editor: editor.setSpecialValueText(tr("LimitUnset")))
            label = self._label(key)
            label.setBuddy(editor)
            limits.addWidget(label, row, 0)
            limits.addWidget(editor, row, 1)
        limits.addWidget(apply_limits, 0, 2, 2, 1, Qt.AlignmentFlag.AlignVCenter)
        limits.setColumnStretch(3, 1)
        self._translations.append(lambda: apply_limits.setToolTip(tr("DriveLimitsHint")))
        root.addLayout(limits)

        self.mode = QComboBox()
        modes = (("Filtered", 3), ("Direct", 1), ("Trapezoidal", 5))
        for key, value in modes:
            self.mode.addItem(f"3 / {value}  {tr(key)}", value)
        self._translations.append(lambda: self._translate_modes(modes))
        root.addLayout(_row(self._label("Mode"), self.mode, self._button("SetMode", self._set_mode)))
        root.addLayout(_row(self._button("ClosedLoop", lambda: self._action(0x07, 8)),
                            self._button("Idle", lambda: self._action(0x07, 1)),
                            self._button("Clear", self._clear_errors),
                            self._button("Estop", lambda: self._action(0x02))))

        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        degrees_per_rotor_turn = 360.0 / self.DEFAULT_RATIO
        self.target = _spin(-self.ANGULAR_LIMIT, self.ANGULAR_LIMIT)
        self.velocity = _spin(-self.SPEED_LIMIT, self.SPEED_LIMIT)
        self.torque = _spin(-32.768, 32.767)
        self.trajectory_speed = _spin(0.001, self.SPEED_LIMIT, 60.0 / self.DEFAULT_RATIO, 0.1)
        self.jog_step = _spin(0.001, self.ANGULAR_LIMIT, 0.05 * degrees_per_rotor_turn)
        form.addRow(self._label("Target"), self.target)
        form.addRow(self._label("Velocity"), self.velocity)
        form.addRow(self._label("Torque"), self.torque)
        form.addRow(self._button("SendTarget", self._send_typed_target))
        form.addRow(self._label("TrajectorySpeed"),
                    _row(self.trajectory_speed, self._button("SetSpeed", self._set_speed)))
        form.addRow(self._label("JogStep"), self.jog_step)
        form.addRow(_row(self._button("JogMinus", lambda: self._jog(-1)),
                         self._button("JogPlus", lambda: self._jog(1))))
        root.addLayout(form)

        self.slider_min = _spin(-self.ANGULAR_LIMIT, self.ANGULAR_LIMIT, -degrees_per_rotor_turn)
        self.slider_max = _spin(-self.ANGULAR_LIMIT, self.ANGULAR_LIMIT, degrees_per_rotor_turn)
        root.addLayout(_row(self._label("SliderRange"), self.slider_min, self.slider_max))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, self.SLIDER_STEPS)
        self.slider.setTracking(True)
        self._translations.append(lambda: self.slider.setAccessibleName(tr("Slider")))
        root.addWidget(self._label("Slider"))
        root.addWidget(self.slider)
        self.reciprocal_speed = _spin(0.001, self.SPEED_LIMIT, 0.1 * 60 / math.tau, 0.1)
        self.reciprocal_enabled = QCheckBox()
        self._translations.append(lambda: self.reciprocal_enabled.setText(tr("Reciprocal")))
        root.addLayout(_row(self._label("ReciprocalSpeed"), self.reciprocal_speed,
                            self.reciprocal_enabled))

        zero = self._button("Zero", self._zero)
        self._translations.append(lambda: zero.setToolTip(tr("ZeroHint")))
        root.addLayout(_row(zero))

        self.status = QLabel(wordWrap=True)
        root.addWidget(self.status)
        root.addStretch()

        self._settings_key = f"liangzhi_position.axis_{node}"
        self._settings_fields = {
            "gear_ratio": self.gear_ratio, "target_deg": self.target, "velocity_rpm": self.velocity,
            "torque_nm": self.torque, "trajectory_rpm": self.trajectory_speed, "jog_deg": self.jog_step,
            "slider_min_deg": self.slider_min, "slider_max_deg": self.slider_max,
            "reciprocal_rpm": self.reciprocal_speed,
            "drive_speed_limit_rpm": self.drive_speed_limit, "drive_current_limit_a": self.current_limit,
        }
        self._restore_settings()
        self.slider.valueChanged.connect(self._slider_changed)
        self.slider.sliderReleased.connect(self._flush_slider)
        self.target.valueChanged.connect(self._target_edited)
        self.gear_ratio.valueChanged.connect(self._ratio_changed)
        self.slider_min.valueChanged.connect(self._range_changed)
        self.slider_max.valueChanged.connect(self._range_changed)
        for editor in self._settings_fields.values():
            editor.valueChanged.connect(self.save_settings)
        self.mode.currentIndexChanged.connect(self.save_settings)
        self.reciprocal_enabled.toggled.connect(self._toggle_reciprocal)
        self.reciprocal_speed.valueChanged.connect(self._reciprocal_speed_changed)
        self.mode.currentIndexChanged.connect(lambda: self._stop_reciprocal(hold=True))
        self._sync_slider()
        self.refresh_language()

    def _label(self, key):
        label = QLabel(tr(key))
        self._translations.append(lambda: label.setText(tr(key)))
        return label

    def _button(self, key, action):
        button = QPushButton(tr(key))
        button.clicked.connect(action)
        self._translations.append(lambda: button.setText(tr(key)))
        return button

    def _translate_modes(self, modes):
        for index, (key, value) in enumerate(modes):
            self.mode.setItemText(index, f"3 / {value}  {tr(key)}")

    def _set_status(self, key, **values):
        self._status = key, values
        self.status.setText(tr(key).format(**values))

    def _send(self, command, *values):
        return self._send_payload(command, can.command_payload(command, tuple(map(str, values))))

    def _send_payload(self, command, payload, *, transport=None):
        if not self.ctx.is_connected():
            self._set_status("Disconnected")
            return False
        if transport is None:
            transport = self._transport()
        if transport and not self.ctx.is_fd_mode():
            self._set_status("NeedFd")
            return False
        can_id = can.simple_id(self.node, command)
        self.ctx.send_frame(can.frame(can_id, payload, transport))
        self._set_status("Queued", can_id=can_id)
        return True

    def _action(self, command, *values):
        self._stop_reciprocal()
        self.cancel_slider()
        if command == 0x07 and values == (8,) and self._clear_position_since is not None:
            self._set_status("ClearPositionWaiting")
            return
        if command == 0x02:
            self._clear_position_since = None
            self._clear_position_timer.stop()
        if self._send(command, *values) and command in (0x02, 0x07, 0x0B):
            self._last_target = None

    def _clear_errors(self):
        self._stop_reciprocal()
        self.cancel_slider()
        if not self._send(0x18):
            return
        self._clear_position_since = time.time()
        self._position = self._last_target = None
        self._clear_position_timer.start()
        self._show_feedback()
        if self._transport() == 0:
            self.ctx.send_frame(can.frame(can.simple_id(self.node, 0x09), bytes(8), rtr=True))
        self._set_status("ClearPositionWaiting")

    def _clear_position_timeout(self):
        if self._clear_position_since is not None:
            self._set_status("ClearPositionTimeout")

    def _sync_position_after_clear(self, rotor_position):
        position = rotor_position / self._rotor_turns_per_deg()
        if not self.target.minimum() <= position <= self.target.maximum():
            self._set_status("InvalidTarget")
            return
        if not self._send(0x0C, rotor_position, 0, 0):
            return
        self._clear_position_since = None
        self._clear_position_timer.stop()
        self.target.setValue(position)
        self.velocity.setValue(0)
        self.torque.setValue(0)
        self._last_target = position
        self._sync_slider()
        self._set_status("ClearPositionSynced", position=position)

    def _set_mode(self):
        self._action(0x0B, 3, self.mode.currentData())

    def _read_feedback(self):
        if not self.ctx.is_connected():
            self._set_status("Disconnected")
            return
        if self._transport() != 0:
            self._set_status("FeedbackNeedsClassic")
            return
        for command in (0x14, 0x1C):
            self.ctx.send_frame(can.frame(can.simple_id(self.node, command), bytes(8), rtr=True))
        self._set_status("FeedbackRequested")

    def _set_speed(self):
        self._action(0x11, self.trajectory_speed.value() * self._rotor_revs_per_rpm())

    def _set_drive_limits(self):
        speed = self.drive_speed_limit.value()
        current = self.current_limit.value()
        if speed <= 0 or current <= 0:
            self._set_status("DriveLimitsMissing")
            return
        if self._send(0x0F, speed * self._rotor_revs_per_rpm(), current):
            self._set_status("DriveLimitsQueued", speed=speed, current=current)

    def _rotor_turns_per_deg(self):
        return self.gear_ratio.value() / 360.0

    def _rotor_revs_per_rpm(self):
        return self.gear_ratio.value() / 60.0

    def _ratio_changed(self):
        self._stop_reciprocal(hold=True)
        self.cancel_slider()
        self._last_target = None
        self._show_feedback()

    def _send_position(self):
        if self._clear_position_since is not None:
            self._set_status("ClearPositionWaiting")
            return
        position = self.target.value()
        factor = self._rotor_turns_per_deg()
        speed_factor = self._rotor_revs_per_rpm()
        velocity_ff = round(self.velocity.value() * speed_factor * 1000)
        if not -32768 <= velocity_ff <= 32767:
            self._set_status("InvalidVelocity", low=-32.768 / speed_factor, high=32.767 / speed_factor)
            return
        if self._send(0x0C, position * factor, velocity_ff, round(self.torque.value() * 1000)):
            self._last_target = position
            self._set_status("PositionQueued", position=position, can_id=can.simple_id(self.node, 0x0C))

    def _send_typed_target(self):
        self._stop_reciprocal()
        self.cancel_slider()
        self._send_position()

    def _jog(self, direction):
        self._stop_reciprocal()
        self.cancel_slider()
        if self._clear_position_since is not None:
            self._set_status("ClearPositionWaiting")
            return
        base = self._last_target
        if base is None:
            if self._position is None:
                self._set_status("JogNeedsPosition")
                return
            base = self._position[0] / self._rotor_turns_per_deg()
        target = base + direction * self.jog_step.value()
        if not self.target.minimum() <= target <= self.target.maximum():
            self._set_status("InvalidTarget")
            return
        self.target.setValue(target)
        self._send_position()

    def _sync_slider(self):
        low, high = self.slider_min.value(), self.slider_max.value()
        self.slider.setEnabled(high > low)
        if high > low:
            fraction = (min(high, max(low, self.target.value())) - low) / (high - low)
            with QSignalBlocker(self.slider):
                self.slider.setValue(round(self.SLIDER_STEPS * fraction))

    def _target_edited(self):
        self._stop_reciprocal(hold=True)
        self.cancel_slider()
        self._sync_slider()

    def _range_changed(self):
        self._stop_reciprocal(hold=True)
        self.cancel_slider()
        self._sync_slider()
        if not self.slider.isEnabled():
            self._set_status("InvalidRange")
        elif self._status and self._status[0] == "InvalidRange":
            self._status = None
            self.status.clear()

    def _slider_changed(self, value):
        self._stop_reciprocal()
        low, high = self.slider_min.value(), self.slider_max.value()
        if high <= low:
            return
        with QSignalBlocker(self.target):
            self.target.setValue(low + (high - low) * value / self.SLIDER_STEPS)
        self.save_settings()
        self._pending_slider = True
        if not self.slider.isSliderDown():
            self._flush_slider()
        elif not self._drag_timer.isActive():
            self._drag_timer.start()

    def _flush_slider(self):
        self._drag_timer.stop()
        if self._pending_slider:
            self._pending_slider = False
            self._send_position()

    def cancel_slider(self):
        self._pending_slider = False
        self._drag_timer.stop()

    def _stop_reciprocal(self, *, hold=False):
        running = self._reciprocal_target is not None
        self._reciprocal_target = None
        self._reciprocal_timer.stop()
        with QSignalBlocker(self.reciprocal_enabled):
            self.reciprocal_enabled.setChecked(False)
        if running and hold and self.ctx.is_connected():
            if self._position is not None and time.time() - self._position_received_at <= self.FEEDBACK_TIMEOUT:
                self._send(0x0C, self._position[0], 0, 0)
                self._last_target = self._position[0] / self._rotor_turns_per_deg()
            else:
                self._send(0x07, 1)
            self._set_status("ReciprocalStopped")

    def _toggle_reciprocal(self, enabled):
        if not enabled:
            self._stop_reciprocal(hold=True)
            self._set_status("ReciprocalStopped")
            return
        self.cancel_slider()
        low, high = self.slider_min.value(), self.slider_max.value()
        now = time.time()
        if low >= high:
            error = "InvalidRange"
        elif self._clear_position_since is not None:
            error = "ClearPositionWaiting"
        elif (self._position is None or self._heartbeat != (0, 8) or self._heartbeat_faults or
              now - self._position_received_at > self.FEEDBACK_TIMEOUT or
              now - self._heartbeat_received_at > self.FEEDBACK_TIMEOUT):
            error = "ReciprocalNeedsFeedback"
        elif not low <= self._position[0] / self._rotor_turns_per_deg() <= high:
            error = "ReciprocalOutsideRange"
        else:
            error = None
        if error is not None:
            self._stop_reciprocal()
            self._set_status(error)
            return
        factor = self._rotor_turns_per_deg()
        if (not self._send(0x0B, 3, 5) or
                not self._send(0x11, self.reciprocal_speed.value() * self._rotor_revs_per_rpm())):
            self._stop_reciprocal()
            return
        with QSignalBlocker(self.mode):
            self.mode.setCurrentIndex(self.mode.findData(5))
        self.trajectory_speed.setValue(self.reciprocal_speed.value())
        self.velocity.setValue(0)
        self.torque.setValue(0)
        current = self._position[0] / factor
        destination = low if current >= high - min(math.degrees(0.001), (high - low) / 10) else high
        if self._send_reciprocal_target(destination):
            self._reciprocal_timer.start()

    def _send_reciprocal_target(self, destination):
        if not self._send(0x0C, destination * self._rotor_turns_per_deg(), 0, 0):
            self._stop_reciprocal()
            return False
        self._reciprocal_target = self._last_target = destination
        self._reciprocal_sent_at = time.time()
        with QSignalBlocker(self.target):
            self.target.setValue(destination)
        self._sync_slider()
        self.save_settings()
        self._set_status("ReciprocalRunning", position=destination)
        return True

    def _reciprocal_speed_changed(self):
        if self._reciprocal_target is not None:
            if self._send(0x11, self.reciprocal_speed.value() * self._rotor_revs_per_rpm()):
                self.trajectory_speed.setValue(self.reciprocal_speed.value())
            else:
                self._stop_reciprocal()

    def _reciprocal_tick(self):
        if self._reciprocal_target is None:
            return
        if not self.ctx.is_connected():
            self._stop_reciprocal()
            self._set_status("Disconnected")
            return
        now = time.time()
        if (self._heartbeat != (0, 8) or self._heartbeat_faults or
                now - self._position_received_at > self.FEEDBACK_TIMEOUT or
                now - self._heartbeat_received_at > self.FEEDBACK_TIMEOUT):
            self._stop_reciprocal()
            self._send(0x07, 1)
            self._set_status("ReciprocalFeedbackLost")
            return
        if self._transport() == 0:
            self.ctx.send_frame(can.frame(can.simple_id(self.node, 0x09), bytes(8), rtr=True))
        low, high = self.slider_min.value(), self.slider_max.value()
        position = self._position[0] / self._rotor_turns_per_deg()
        velocity = self._position[1] / self._rotor_revs_per_rpm()
        tolerance = min(math.degrees(0.001), (high - low) / 10)
        if (self._position_received_at >= self._reciprocal_sent_at and
                abs(position - self._reciprocal_target) <= tolerance and
                abs(velocity) <= max(0.001 * 60 / math.tau, self.reciprocal_speed.value() * 0.05)):
            self._send_reciprocal_target(low if self._reciprocal_target == high else high)

    def _restore_settings(self):
        saved = self.ctx.get_setting(self._settings_key, {})
        if not isinstance(saved, dict):
            return
        for key, editor in self._settings_fields.items():
            value = saved.get(key)
            if key not in saved and key.endswith("_rpm"):
                prefix = key.removesuffix("_rpm")
                legacy_degrees = saved.get(prefix + "_deg_s")
                legacy_radians = saved.get(prefix + "_rad_s")
                if type(legacy_degrees) in (float, int):
                    value = legacy_degrees / 6
                elif type(legacy_radians) in (float, int):
                    value = legacy_radians * 60 / math.tau
            elif key not in saved and key.endswith("_deg"):
                legacy_value = saved.get(key.replace("_deg", "_rad"))
                if type(legacy_value) in (float, int):
                    value = math.degrees(legacy_value)
            if (type(value) in (float, int) and math.isfinite(value) and
                    editor.minimum() <= value <= editor.maximum()):
                editor.setValue(value)
        mode = self.mode.findData(saved.get("mode"))
        if mode >= 0:
            self.mode.setCurrentIndex(mode)
        if any(key.endswith(("_rad", "_rad_s", "_deg_s")) for key in saved):
            self.save_settings()

    def save_settings(self):
        values = {key: editor.value() for key, editor in self._settings_fields.items()}
        values.update(mode=self.mode.currentData())
        self.ctx.set_setting(self._settings_key, values)

    def _zero(self):
        self._stop_reciprocal()
        self.cancel_slider()
        self._clear_position_since = None
        self._clear_position_timer.stop()
        payload = bytes.fromhex("00 96 01 00 00 00 00 00")
        if self._send_payload(0x04, payload, transport=0):
            self._last_target = self._position = None
            self._show_feedback()
            self._set_status("ZeroQueued", can_id=can.simple_id(self.node, 0x04))

    def reset_feedback(self):
        self._stop_reciprocal(hold=True)
        self.cancel_slider()
        self._clear_position_since = None
        self._clear_position_timer.stop()
        self._heartbeat = self._position = self._last_target = self._status = None
        self._current = self._torque = None
        self._position_received_at = self._heartbeat_received_at = 0
        self._heartbeat_faults = 0
        self.status.clear()
        self._show_feedback()

    def receive(self, command, data, timestamp=None):
        if command == 0x01:
            self._heartbeat = struct.unpack_from("<IB", data)
            self._heartbeat_received_at = time.time() if timestamp is None else timestamp
            self._heartbeat_faults = data[5] & 0x0F
            if self._reciprocal_target is not None and (self._heartbeat != (0, 8) or data[5] & 0x0F):
                self._stop_reciprocal()
                self._send(0x07, 1)
                self._set_status("ReciprocalFeedbackLost")
        elif command == 0x09:
            position = struct.unpack("<ff", data)
            if all(map(math.isfinite, position)):
                received_at = time.time() if timestamp is None else timestamp
                if self._clear_position_since is not None:
                    if received_at < self._clear_position_since:
                        return
                    self._sync_position_after_clear(position[0])
                self._position = position
                self._position_received_at = received_at
                return position
        elif command in (0x14, 0x1C):
            values = struct.unpack("<" + can.TELEMETRY[command][1], data)
            if all(map(math.isfinite, values)):
                if command == 0x14:
                    self._current = values
                else:
                    self._torque = values
                return values

    def _show_feedback(self):
        state = tr("Waiting")
        fault = "—"
        if self._heartbeat is not None:
            error, state = self._heartbeat
            label = {1: "StateIdle", 8: "StateClosed"}.get(state)
            state = tr(label) if label else str(state)
            fault = f"0x{error:08X}"
        _set_readout(self.readouts["AxisState"], state)
        _set_readout(self.readouts["AxisFault"], fault)
        position = None
        if self._position is not None:
            position = (self._position[0] / self._rotor_turns_per_deg(),
                        self._position[1] / self._rotor_revs_per_rpm())
        for keys, values, decimals in (
            (("PositionFeedback", "VelocityFeedback"), position, 4),
            (("CurrentTarget", "CurrentActual"), self._current, 3),
            (("TorqueTarget", "TorqueActual"), self._torque, 3),
        ):
            text = ("—", "—") if values is None else (_readout_number(value, decimals) for value in values)
            for key, value in zip(keys, text):
                _set_readout(self.readouts[key], value)

    def refresh_language(self):
        self.setTitle(tr("Motor").format(node=self.node))
        for translate in self._translations:
            translate()
        self._show_feedback()
        if self._status:
            self._set_status(self._status[0], **self._status[1])


class PositionPanel(QWidget):
    TRANSPORTS = ("Classic", "Fd", "Brs")
    TRANSPORT_KEY = "liangzhi_position.transport"
    IMU_PORT_KEY = "liangzhi_position.qj886_port"
    IMU_BAUD_KEY = "liangzhi_position.qj886_baud"
    IMU_ADDRESS_KEY = "liangzhi_position.qj886_address"
    IMU_FREQUENCY_KEY = "liangzhi_position.qj886_hz"
    IMU_BAUD_RATES = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)
    IMU_ANGLES = ("ImuPitch", "ImuRoll", "ImuYaw")

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._polling = False
        self._recorder = None
        self._recording_path = ""
        self._acquisition_status = None
        self._next_poll = 0
        self._sample_timer = QTimer(self, timerType=Qt.TimerType.PreciseTimer)
        self._sample_timer.timeout.connect(self._sample_tick)
        root = QVBoxLayout(self)
        self.transport_label = QLabel()
        self.transport = QComboBox()
        for index, key in enumerate(self.TRANSPORTS):
            self.transport.addItem(tr(key), index)
        saved = ctx.get_setting(self.TRANSPORT_KEY, 0)
        self.transport.setCurrentIndex(saved if type(saved) is int and 0 <= saved < self.transport.count() else 0)
        self.transport.currentIndexChanged.connect(self._transport_changed)
        self.save_button = QPushButton()
        self.save_button.clicked.connect(self._save_settings)
        self.save_status = QLabel()
        root.addLayout(_row(self.transport_label, self.transport, self.save_button, self.save_status))
        self.frequency_label = QLabel()
        self.frequency = QSpinBox(minimum=1, maximum=500, suffix=" Hz")
        saved_frequency = ctx.get_setting("liangzhi_position.sample_hz", 10)
        self.frequency.setValue(saved_frequency if type(saved_frequency) is int and
                                1 <= saved_frequency <= 500 else 10)
        self.frequency.valueChanged.connect(self._frequency_changed)
        self.poll_enabled = QCheckBox()
        self.poll_enabled.setChecked(ctx.get_setting("liangzhi_position.polling_enabled", False) is True)
        self.poll_enabled.toggled.connect(self._polling_changed)
        self.record_button = QPushButton()
        self.record_button.clicked.connect(self._toggle_recording)
        self.acquisition_status = QLabel(wordWrap=True)
        root.addLayout(_row(self.frequency_label, self.frequency, self.poll_enabled, self.record_button))
        root.addWidget(self.acquisition_status)
        root.addWidget(self._build_imu_controls())
        columns = QHBoxLayout()
        self.axes = {node: AxisPanel(node, ctx, self.transport.currentData) for node in (1, 2)}
        for axis in self.axes.values():
            columns.addWidget(axis, 1)
        root.addLayout(columns, 1)
        self.refresh_language()
        self.resume_polling()

    def _transport_changed(self, index):
        self.ctx.set_setting(self.TRANSPORT_KEY, index)
        self.reset_feedback()
        self.resume_polling()

    def _save_settings(self):
        for axis in self.axes.values():
            axis.save_settings()
        self.save_status.setText(tr("SettingsSaved"))

    def reset_feedback(self):
        self.stop_acquisition()
        for axis in self.axes.values():
            axis.reset_feedback()

    def _set_acquisition_status(self, key, **values):
        self._acquisition_status = key, values
        self.acquisition_status.setText(tr(key).format(**values))

    def _frequency_changed(self):
        self.ctx.set_setting("liangzhi_position.sample_hz", self.frequency.value())
        self._next_poll = 0
        self._update_acquisition()

    def _build_imu_controls(self):
        self._imu = Qj886Link(self)
        self._imu.sample.connect(self._on_imu_sample)
        self._imu.status_changed.connect(self._on_imu_status)
        self._imu_display_timer = QTimer(self, interval=40, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
        self._imu_display_timer.timeout.connect(self._show_imu_sample)
        self._imu_status = "ImuDisconnected", ""
        self._imu_sample = None
        self._imu_yaw_zero = None
        self.imu_group = QGroupBox()
        self.imu_port_label = QLabel()
        self.imu_port = QComboBox(sizeAdjustPolicy=QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.imu_scan = QPushButton(clicked=self._scan_imu_ports)
        self.imu_baud_label = QLabel()
        self.imu_baud = QComboBox()
        for baud in self.IMU_BAUD_RATES:
            self.imu_baud.addItem(str(baud), baud)
        saved_baud = self.ctx.get_setting(self.IMU_BAUD_KEY, 115200)
        baud = saved_baud if type(saved_baud) is int and saved_baud in self.IMU_BAUD_RATES else 115200
        self.imu_baud.setCurrentIndex(self.imu_baud.findData(baud))
        self.imu_address_label = QLabel()
        self.imu_address = QSpinBox(minimum=1, maximum=247, keyboardTracking=False)
        saved_address = self.ctx.get_setting(self.IMU_ADDRESS_KEY, 10)
        self.imu_address.setValue(saved_address if type(saved_address) is int and 1 <= saved_address <= 247 else 10)
        self.imu_frequency_label = QLabel()
        self.imu_frequency = QSpinBox(minimum=1, maximum=Qj886Link.MAX_FREQUENCY, suffix=" Hz",
                                      keyboardTracking=False)
        saved_frequency = self.ctx.get_setting(self.IMU_FREQUENCY_KEY, 10)
        if type(saved_frequency) is not int or not 1 <= saved_frequency <= Qj886Link.MAX_FREQUENCY:
            saved_frequency = 10
        self.imu_frequency.setValue(saved_frequency)
        self.imu_button = QPushButton(clicked=self._toggle_imu)
        self.imu_names = [QLabel() for _ in self.IMU_ANGLES]
        self.imu_values = [_readout("-360.000") for _ in self.IMU_ANGLES]
        self.imu_zero_yaw = QPushButton(enabled=False, clicked=self._zero_imu_yaw)
        self.imu_status = _readout(numeric=False)
        layout = QVBoxLayout(self.imu_group)
        layout.setSpacing(2)
        layout.addLayout(_row(self.imu_port_label, self.imu_port, self.imu_scan, self.imu_baud_label,
                              self.imu_baud, self.imu_address_label, self.imu_address,
                              self.imu_frequency_label, self.imu_frequency, self.imu_button))
        readouts = QHBoxLayout()
        readouts.setSpacing(6)
        for name, value in zip(self.imu_names, self.imu_values):
            value.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            value.setFixedWidth(value.minimumWidth())
            readouts.addWidget(name)
            readouts.addWidget(value)
            readouts.addSpacing(6)
        readouts.addWidget(self.imu_zero_yaw)
        readouts.addWidget(self.imu_status, 1)
        layout.addLayout(readouts)
        self._scan_imu_ports()
        self.imu_port.currentIndexChanged.connect(self._imu_port_changed)
        self.imu_baud.currentIndexChanged.connect(
            lambda: self.ctx.set_setting(self.IMU_BAUD_KEY, self.imu_baud.currentData()))
        self.imu_address.valueChanged.connect(lambda value: self.ctx.set_setting(self.IMU_ADDRESS_KEY, value))
        self.imu_frequency.valueChanged.connect(self._imu_frequency_changed)
        return self.imu_group

    def _scan_imu_ports(self):
        saved = self.ctx.get_setting(self.IMU_PORT_KEY, "")
        with QSignalBlocker(self.imu_port):
            self.imu_port.clear()
            self.imu_port.addItem(tr("ImuSelectPort"), "")
            for name in sorted(port.portName() for port in QSerialPortInfo.availablePorts()):
                self.imu_port.addItem(name, name)
            self.imu_port.setCurrentIndex(max(0, self.imu_port.findData(saved) if isinstance(saved, str) else 0))
        self._refresh_imu()

    def _imu_port_changed(self):
        self.ctx.set_setting(self.IMU_PORT_KEY, self.imu_port.currentData())
        self._refresh_imu()

    def _imu_frequency_changed(self, frequency):
        self.ctx.set_setting(self.IMU_FREQUENCY_KEY, frequency)
        self._imu.set_frequency(frequency)

    def _toggle_imu(self):
        if self._imu.is_open():
            self.close_imu()
        elif self.imu_port.currentData():
            self._imu.open(self.imu_port.currentData(), self.imu_baud.currentData(),
                           self.imu_address.value(), self.imu_frequency.value())

    def close_imu(self):
        self._imu.close()

    def _on_imu_status(self, status, detail):
        self._imu_status = status, detail
        if status != "ImuReceiving":
            self.imu_zero_yaw.setEnabled(False)
        if status in ("ImuWaiting", "ImuDisconnected", "ImuSerialError"):
            self._imu_display_timer.stop()
            self._imu_sample = None
            self._imu_yaw_zero = None
            self._show_imu_sample()
        self._refresh_imu()

    def _on_imu_sample(self, timestamp, angles):
        first_sample = self._imu_sample is None
        self._imu_sample = angles
        if self._recorder is not None:
            self._recorder.add_angles(self._adjusted_imu_angles(), timestamp)
        self.imu_zero_yaw.setEnabled(True)
        if first_sample:
            self._show_imu_sample()
        if not self._imu_display_timer.isActive():
            self._imu_display_timer.start()

    def _zero_imu_yaw(self):
        if self.imu_zero_yaw.isEnabled():
            self._imu_yaw_zero = self._imu_sample[2]
            self._show_imu_sample()

    def _adjusted_imu_angles(self):
        pitch, roll, yaw = self._imu_sample
        if self._imu_yaw_zero is not None:
            yaw = (yaw - self._imu_yaw_zero + 180.0) % 360.0 - 180.0
        return pitch, roll, yaw

    def _show_imu_sample(self):
        values = ("—",) * 3
        if self._imu_sample is not None:
            values = (f"{value:.3f}" for value in self._adjusted_imu_angles())
        for label, value in zip(self.imu_values, values):
            _set_readout(label, value)

    def _refresh_imu(self):
        connected = self._imu.is_open()
        for widget in (self.imu_port, self.imu_scan, self.imu_baud, self.imu_address):
            widget.setEnabled(not connected)
        self.imu_button.setEnabled(connected or bool(self.imu_port.currentData()))
        self.imu_button.setText(tr("ImuClose" if connected else "ImuOpen"))
        status, detail = self._imu_status
        message = tr(status).format(detail=detail)
        if self._imu_sample is not None and status in ("ImuTimeout", "ImuModbusError", "ImuInvalidAngles"):
            message = tr("ImuLastSample").format(status=message)
        _set_readout(self.imu_status, message)
        self.imu_status.setToolTip(message)

    def _update_acquisition(self):
        self.poll_enabled.setText(tr("EnablePolling"))
        self.record_button.setText(tr("StopRecording" if self._recorder else "StartRecording"))
        self.frequency.setEnabled(self._recorder is None)
        for axis in self.axes.values():
            axis.gear_ratio.setEnabled(self._recorder is None)
        if self._polling or self._recorder:
            self._sample_timer.start(max(1, math.floor(1000 / self.frequency.value())))
        else:
            self._sample_timer.stop()

    def _polling_changed(self, enabled):
        self.ctx.set_setting("liangzhi_position.polling_enabled", enabled)
        self.resume_polling()

    def resume_polling(self):
        enabled = self.poll_enabled.isChecked()
        self._polling = enabled and self.ctx.is_connected() and self.transport.currentData() == 0
        self._next_poll = 0
        self._update_acquisition()
        if enabled and not self.ctx.is_connected():
            self._set_acquisition_status("Disconnected")
        elif enabled and self.transport.currentData() != 0:
            self._set_acquisition_status("FeedbackNeedsClassic")
        else:
            self._set_acquisition_status("PollingStarted" if self._polling else "PollingStopped")

    def _toggle_recording(self):
        if self._recorder is not None:
            self._finish_recording()
            return
        if not self.ctx.is_connected():
            self._set_acquisition_status("Disconnected")
            return
        directory = self.ctx.get_setting("liangzhi_position.csv_directory", "")
        if not isinstance(directory, str):
            directory = ""
        suggested = Path(directory) / f"liangzhi_{datetime.now():%Y%m%d_%H%M%S}.csv"
        filename, _selected_filter = QFileDialog.getSaveFileName(
            self, tr("StartRecording"), str(suggested), "CSV (*.csv)")
        if not filename:
            return
        if not filename.lower().endswith(".csv"):
            filename += ".csv"
        try:
            self._recorder = CsvRecorder(filename, self.frequency.value())
        except (OSError, csv.Error) as error:
            self._set_acquisition_status("RecordingError", error=str(error))
            return
        self._recording_path = filename
        self.ctx.set_setting("liangzhi_position.csv_directory", str(Path(filename).parent))
        self._next_poll = 0
        self._update_acquisition()
        self._set_acquisition_status("RecordingStarted" if self.transport.currentData() == 0
                                     else "RecordingStartedFd", path=filename)

    def _finish_recording(self, error=None):
        recorder = self._recorder
        self._recorder = None
        try:
            recorder.close(finalize=error is None)
        except (OSError, csv.Error) as close_error:
            error = close_error
        if error is not None:
            self._set_acquisition_status("RecordingError", error=str(error))
        else:
            self._set_acquisition_status("RecordingSaved", path=self._recording_path, rows=recorder.rows)
        self._update_acquisition()

    def stop_acquisition(self):
        self._polling = False
        if self._recorder is not None:
            self._finish_recording()
        self._update_acquisition()

    def _flush_recording(self):
        if self._recorder is None:
            return
        try:
            self._recorder.flush()
        except (OSError, csv.Error) as error:
            self._finish_recording(error)

    def _sample_tick(self):
        if not self.ctx.is_connected():
            self.reset_feedback()
            return
        now = time.monotonic()
        if self._polling and now >= self._next_poll:
            for node in self.axes:
                for command in CsvRecorder.COMMANDS:
                    self.ctx.send_frame(can.frame(can.simple_id(node, command), bytes(8), rtr=True))
            period = 1 / self.frequency.value()
            if self._next_poll == 0:
                self._next_poll = now
            skipped = math.floor((now - self._next_poll) / period)
            self._next_poll += (skipped + 1) * period
        self._flush_recording()

    def on_frames(self, frames):
        updated = set()
        for frame in frames:
            if frame.is_tx or frame.is_error or frame.rtr or frame.extended or len(frame.data) != 8:
                continue
            node, command = divmod(frame.can_id, 0x20)
            if node in self.axes and command in (0x01, 0x09, 0x14, 0x1C):
                axis = self.axes[node]
                timestamp = frame.timestamp or time.time()
                values = axis.receive(command, frame.data, timestamp)
                if self._recorder is not None and values is not None:
                    self._recorder.add(node, command, values, axis.gear_ratio.value(), timestamp)
                updated.add(node)
        for node in updated:
            self.axes[node]._show_feedback()
        self._flush_recording()

    def refresh_language(self):
        self.transport_label.setText(tr("Transport"))
        self.save_button.setText(tr("SaveSettings"))
        if self.save_status.text():
            self.save_status.setText(tr("SettingsSaved"))
        for index, key in enumerate(self.TRANSPORTS):
            self.transport.setItemText(index, tr(key))
        for axis in self.axes.values():
            axis.refresh_language()
        self.frequency_label.setText(tr("SamplingFrequency"))
        self.imu_group.setTitle(tr("ImuTitle"))
        self.imu_port_label.setText(tr("ImuPort"))
        self.imu_port.setItemText(0, tr("ImuSelectPort"))
        self.imu_scan.setText(tr("ImuScan"))
        self.imu_baud_label.setText(tr("ImuBaud"))
        self.imu_address_label.setText(tr("ImuAddress"))
        self.imu_frequency_label.setText(tr("ImuFrequency"))
        self.imu_frequency.setToolTip(tr("ImuFrequencyHint"))
        self.imu_zero_yaw.setText(tr("ImuZeroYaw"))
        self.imu_zero_yaw.setToolTip(tr("ImuZeroYawHint"))
        for label, key in zip(self.imu_names, self.IMU_ANGLES):
            label.setText(tr(key))
        self._refresh_imu()
        self._update_acquisition()
        if self._acquisition_status:
            key, values = self._acquisition_status
            self._set_acquisition_status(key, **values)
