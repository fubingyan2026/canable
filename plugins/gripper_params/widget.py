from __future__ import annotations

import os
import struct
import time
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from cangui.i18n import _
from . import protocol as P


class GripperParamsPanel(QWidget):
    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self._ctx = ctx
        self._active = False
        self._operation: Optional[str] = None
        self._seq = 0
        self._read_buffer = bytearray()
        self._read_size = 0
        self._read_offset = 0
        self._write_raw = b''
        self._read_timer = QTimer(self)
        self._read_timer.setSingleShot(True)
        self._read_timer.setInterval(1500)
        self._read_timer.timeout.connect(self._on_read_timeout)

        root = QVBoxLayout(self)
        hint = QLabel(_('GripperParams.Info'))
        hint.setWordWrap(True)
        root.addWidget(hint)

        controls = QHBoxLayout()
        self._read_btn = QPushButton(_('GripperParams.Read'))
        self._write_btn = QPushButton(_('GripperParams.Write'))
        self._restore_btn = QPushButton(_('GripperParams.Restore'))
        self._wipe_btn = QPushButton(_('GripperParams.Wipe'))
        self._import_btn = QPushButton('导入 YAML / Import YAML')
        self._export_btn = QPushButton('导出 YAML / Export YAML')
        for button in (self._read_btn, self._write_btn, self._restore_btn,
                       self._wipe_btn, self._import_btn, self._export_btn):
            controls.addWidget(button)
        root.addLayout(controls)

        self._status = QLabel()
        root.addWidget(self._status)

        metadata = QGroupBox(_('GripperParams.Metadata'))
        form = QFormLayout(metadata)
        self._created = QLineEdit()
        self._updated = QLineEdit()
        self._completed = QCheckBox()
        self._dir1 = QLineEdit('1')
        self._dir2 = QLineEdit('-1')
        self._lever = QDoubleSpinBox()
        self._lever.setDecimals(6)
        self._lever.setRange(-1000, 1000)
        self._lever.setValue(0.1)
        self._cal_id = QLineEdit()
        self._kgf = QDoubleSpinBox()
        self._kgf.setDecimals(6)
        self._kgf.setRange(0, 100)
        self._kgf.setValue(9.80665)
        self._notes = QLineEdit()
        for label, widget in (
            ('created_at', self._created), ('updated_at', self._updated),
            ('completed', self._completed), ('closing_direction[0]', self._dir1),
            ('closing_direction[1]', self._dir2), ('lever_arm_m', self._lever),
            ('calibration id', self._cal_id), ('kgf_to_n', self._kgf),
            ('notes', self._notes),
        ):
            form.addRow(label, widget)
        root.addWidget(metadata)

        points_group = QGroupBox(_('GripperParams.Points'))
        points_layout = QVBoxLayout(points_group)
        self._points = QTableWidget(P.POINT_COUNT, 3)
        self._points.setHorizontalHeaderLabels(['target_n', 'external_kg', 'temp_avg_c'])
        self._points.setAlternatingRowColors(True)
        for row in range(P.POINT_COUNT):
            self._points.setItem(row, 0, QTableWidgetItem(str(row + 1)))
            self._points.item(row, 0).setFlags(Qt.ItemIsEnabled)
            for column in range(1, 3):
                self._points.setItem(row, column, QTableWidgetItem('0'))
            self._points.setItem(row, 1, QTableWidgetItem('0'))
            self._points.setItem(row, 2, QTableWidgetItem('20'))
        points_layout.addWidget(self._points)
        root.addWidget(points_group)

        self._read_btn.clicked.connect(self.read_parameters)
        self._write_btn.clicked.connect(self.write_parameters)
        self._restore_btn.clicked.connect(self.restore_parameters)
        self._wipe_btn.clicked.connect(self.wipe_parameters)
        self._import_btn.clicked.connect(self.import_yaml)
        self._export_btn.clicked.connect(self.export_yaml)

        self.apply_parameters(P.G0Parameters())

    def _ready(self):
        return (self._ctx.is_connected() and
                self._ctx.get_bitrate() == P.BITRATE and
                self._ctx.is_fd_mode() and
                self._ctx.get_data_bitrate() == P.BITRATE)

    def _set_status(self, text):
        self._status.setText(text)
        self._ctx.status_message(text, 4000)

    def on_activated(self):
        self._active = True
        self._update_buttons()

    def on_deactivating(self):
        self._active = False
        self._operation = None
        self._read_timer.stop()
        self._update_buttons()

    def on_connect(self):
        self._update_buttons()

    def on_disconnect(self):
        self._operation = None
        self._read_timer.stop()
        self._update_buttons()

    def _update_buttons(self):
        enabled = self._active and self._ready()
        for button in (self._read_btn, self._write_btn, self._restore_btn,
                       self._wipe_btn, self._import_btn, self._export_btn):
            button.setEnabled(enabled)

    def read_parameters(self):
        if not self._ready():
            self._set_status('请连接 CAN，使用 1 Mbps 仲裁和 1 Mbps 数据相位。')
            return
        self._operation = 'read_info'
        self._seq = 1
        self._read_buffer = bytearray()
        self._ctx.send_frame(P.build_info_query())
        self._set_status('正在读取参数信息...')
        self._read_timer.start()

    def _on_read_timeout(self):
        if self._operation not in ('read_info', 'read_block'):
            return
        if self._operation == 'read_block':
            received = min(self._read_offset, self._read_size)
            percent = int(received * 100 / self._read_size) if self._read_size else 0
            self._set_status(f'读取参数超时：{received}/{self._read_size}（{percent}%）')
        else:
            self._set_status('读取参数超时：未收到参数信息')
        self._operation = None

    def write_parameters(self):
        if not self._ready():
            self._set_status('请连接 CAN，使用 1 Mbps 仲裁和 1 Mbps 数据相位。')
            return
        try:
            params = self.collect_parameters()
            self._write_raw = params.pack()
        except (TypeError, ValueError) as exc:
            self._set_status(f'参数无效：{exc}')
            return
        self._operation = 'write_begin'
        self._seq = 1
        self._ctx.send_frame(P.build_write_begin(self._write_raw, seq=self._seq))
        self._set_status('正在开始参数写入...')

    def restore_parameters(self):
        if not self._ready():
            return
        self._operation = 'restore'
        self._seq = 1
        self._ctx.send_frame(P.build_restore(seq=self._seq))
        self._set_status('正在恢复出厂参数...')

    def wipe_parameters(self):
        if not self._ready():
            return
        answer = QMessageBox.question(
            self, '确认', '清除参数区后立即恢复出厂参数，是否继续？')
        if answer != QMessageBox.Yes:
            return
        self._operation = 'wipe'
        self._seq = 1
        self._ctx.send_frame(P.build_wipe(seq=self._seq))
        self._set_status('正在清除参数区...')

    def collect_parameters(self):
        try:
            direction = (
                int(self._dir1.text()),
                int(self._dir2.text()),
            )
        except ValueError as exc:
            raise ValueError('closing_direction 必须为整数') from exc
        points = []
        for row in range(P.POINT_COUNT):
            target = float(self._points.item(row, 0).text())
            external = float(self._points.item(row, 1).text())
            temp = float(self._points.item(row, 2).text())
            points.append((target, external, temp))
        plan = [('single', 0.0)] + [('', 0.0)] * (P.PLAN_COUNT - 1)
        return P.G0Parameters(
            created_at=self._created.text(),
            updated_at=self._updated.text(),
            completed=self._completed.isChecked(),
            closing_direction=direction,
            lever_arm_m=self._lever.value(),
            calibration_id=self._cal_id.text(),
            kgf_to_n=self._kgf.value(),
            points=points,
            temp_plan=plan,
            notes=self._notes.text(),
        )

    def apply_parameters(self, params: P.G0Parameters):
        self._created.setText(params.created_at)
        self._updated.setText(params.updated_at)
        self._completed.setChecked(params.completed)
        self._dir1.setText(str(params.closing_direction[0]))
        self._dir2.setText(str(params.closing_direction[1]))
        self._lever.setValue(params.lever_arm_m)
        self._cal_id.setText(params.calibration_id)
        self._kgf.setValue(params.kgf_to_n)
        self._notes.setText(params.notes)
        for row, (target, external, temp) in enumerate(params.points):
            self._points.item(row, 0).setText(str(target))
            self._points.item(row, 1).setText(str(external))
            self._points.item(row, 2).setText(str(temp))

    def on_frames(self, frames):
        if not self._active or not self._ready() or self._operation is None:
            return
        for frame in reversed(frames):
            response = P.parse_response(frame)
            if response is None:
                continue
            cmd, status, seq, offset, length, payload = response
            info_legacy_response = (
                self._operation == 'read_info'
                and cmd == (P.GET_INFO | 0x80)
                and seq == 0
                and self._seq != 0
            )
            if seq != self._seq and not info_legacy_response:
                continue
            if status != 0:
                self._operation = None
                self._read_timer.stop()
                detail_text = ''
                if status == 5 and isinstance(payload, int):
                    detail_text = f' / ring={P.RING_ERROR_NAMES.get(payload, payload)}({payload})'
                self._set_status(f'板端错误：{P.STATUS_NAMES.get(status, status)}{detail_text}')
                return

            if self._operation == 'read_info' and cmd == (P.GET_INFO | 0x80):
                self._read_size = payload.size
                if payload.size != self.collect_parameters().size:
                    self._operation = None
                    self._set_status(f'参数结构大小不匹配：板端 {payload.size}')
                    return
                self._read_buffer = bytearray()
                self._read_offset = 0
                self._operation = 'read_block'
                self._seq += 1
                amount = min(P.MAX_BLOCK, self._read_size)
                self._ctx.send_frame(P.build_read_block(0, amount, seq=self._seq))
                self._set_status(f'正在读取参数：0/{self._read_size}（0%）')
                self._read_timer.start()
                return

            if self._operation == 'read_block' and cmd == (P.READ_BLOCK | 0x80):
                end = offset + length
                if end > len(self._read_buffer):
                    self._read_buffer.extend(bytes(end - len(self._read_buffer)))
                self._read_buffer[offset:end] = payload
                if end >= self._read_size:
                    try:
                        params = P.G0Parameters.unpack(bytes(self._read_buffer))
                    except ValueError as exc:
                        self._operation = None
                        self._set_status(str(exc))
                        return
                    self.apply_parameters(params)
                    self._operation = None
                    self._read_timer.stop()
                    self._set_status(f'参数读取完成：{self._read_size}/{self._read_size}（100%）')
                    return
                self._read_offset = end
                self._seq += 1
                amount = min(P.MAX_BLOCK, self._read_size - end)
                self._ctx.send_frame(P.build_read_block(end, amount, seq=self._seq))
                percent = int(end * 100 / self._read_size) if self._read_size else 100
                self._set_status(f'正在读取参数：{end}/{self._read_size}（{percent}%）')
                self._read_timer.start()
                return

            if self._operation == 'write_begin' and cmd == (P.WRITE_BEGIN | 0x80):
                self._operation = 'write_data'
                self._write_offset = 0
                self._send_next_write_block()
                return

            if self._operation == 'write_data' and cmd == (P.WRITE_DATA | 0x80):
                self._write_offset += P.MAX_BLOCK
                if self._write_offset >= len(self._write_raw):
                    self._operation = 'write_commit'
                    self._seq += 1
                    self._ctx.send_frame(P.build_write_commit(seq=self._seq))
                    self._set_status('正在提交参数...')
                else:
                    self._send_next_write_block()
                return

            if self._operation == 'write_commit' and cmd == (P.WRITE_COMMIT | 0x80):
                self._operation = None
                self._set_status('参数已写入 Flash')
                return

            if self._operation == 'restore' and cmd == (P.RESTORE | 0x80):
                self._operation = None
                self.read_parameters()
                self._set_status('已恢复出厂参数')
                return

            if self._operation == 'wipe' and cmd == (P.WIPE | 0x80):
                self._operation = None
                self.read_parameters()
                self._set_status('参数区已清除并恢复')
                return

    def _send_next_write_block(self):
        offset = getattr(self, '_write_offset', 0)
        length = min(P.MAX_BLOCK, len(self._write_raw) - offset)
        self._seq += 1
        self._ctx.send_frame(P.build_write_data(
            offset, self._write_raw[offset:offset + length], seq=self._seq))
        self._set_status(f'正在写入参数：{offset + length}/{len(self._write_raw)}')

    def export_yaml(self):
        path, _ = QFileDialog.getSaveFileName(
            self, '导出 G0-0001.yaml', 'G0-0001.yaml', 'YAML (*.yaml *.yml)')
        if not path:
            return
        try:
            params = self.collect_parameters()
            text = self.params_to_yaml(params)
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write(text)
            self._set_status(f'已导出 {path}')
        except Exception as exc:
            QMessageBox.critical(self, '导出失败', str(exc))

    def import_yaml(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '导入 G0-0001.yaml', '', 'YAML (*.yaml *.yml)')
        if not path:
            return
        try:
            import yaml
            with open(path, 'r', encoding='utf-8') as stream:
                data = yaml.safe_load(stream)
            params = self.params_from_yaml(data)
            self.apply_parameters(params)
            self._set_status(f'已导入 {path}，未写入板端')
        except Exception as exc:
            QMessageBox.critical(self, '导入失败', str(exc))

    @staticmethod
    def params_to_yaml(params: P.G0Parameters) -> str:
        lines = [
            'metadata:',
            f"  created_at: '{params.created_at}'",
            f"  updated_at: '{params.updated_at}'",
            f"  completed: {'true' if params.completed else 'false'}",
            f"  lever_arm_m: {params.lever_arm_m}",
            f"  closing_direction: [{params.closing_direction[0]}, {params.closing_direction[1]}]",
            "  targets_n: [" + ", ".join(str(int(p[0])) if float(p[0]).is_integer() else str(p[0]) for p in params.points) + "]",
            "  temp_plan:",
            "  - [single, null]",
            f"  notes: '{params.notes}'",
            'calibration:',
            '  gripper_force_lookup:',
            f"    id: {params.calibration_id}",
            f"    kgf_to_n: {params.kgf_to_n}",
            "    point_fields: [target_n, external_kg, temp_avg_c]",
            "    points:",
        ]
        for target, external, temp in params.points:
            lines.append(f"    - [{target}, {external}, {temp}]")
        return '\n'.join(lines) + '\n'

    @staticmethod
    def params_from_yaml(data):
        metadata = data['metadata']
        lookup = data['calibration']['gripper_force_lookup']
        points = [(float(p[0]), float(p[1]), float(p[2])) for p in lookup['points']]
        while len(points) < P.POINT_COUNT:
            points.append((float(len(points) + 1), 0.0, 20.0))
        if len(points) != P.POINT_COUNT:
            raise ValueError(f'标定点必须为 {P.POINT_COUNT} 个')
        return P.G0Parameters(
            created_at=str(metadata.get('created_at', '')),
            updated_at=str(metadata.get('updated_at', '')),
            completed=bool(metadata.get('completed', False)),
            closing_direction=(int(metadata['closing_direction'][0]), int(metadata['closing_direction'][1])),
            lever_arm_m=float(metadata['lever_arm_m']),
            calibration_id=str(lookup['id']),
            kgf_to_n=float(lookup['kgf_to_n']),
            points=points[:P.POINT_COUNT],
            temp_plan=[('single', 0.0)] + [('', 0.0)] * (P.PLAN_COUNT - 1),
            notes=str(metadata.get('notes', '') or ''),
        )

    def refresh_language(self):
        pass
