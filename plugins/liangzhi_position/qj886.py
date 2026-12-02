"""Read QJ886 angles over RS-485 without blocking the Qt event loop."""
import math
import struct
import time

from PySide6.QtCore import QIODevice, QObject, Qt, QTimer, Signal
from PySide6.QtSerialPort import QSerialPort


ANGLE_BYTES = 12
RESPONSE_SIZE = ANGLE_BYTES + 5


def _crc(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return struct.pack("<H", crc)


def _angle_request(address):
    # Three floats at registers 0, 2 and 4. Each float occupies two registers.
    body = struct.pack(">BBHH", address, 3, 0, 6)
    return body + _crc(body)


def _read_response(buffer, address):
    """Consume noise and return the first complete, CRC-checked response."""
    while len(buffer) >= 2:
        if buffer[0] != address or buffer[1] not in (0x03, 0x83):
            del buffer[0]
            continue
        if len(buffer) < 3:
            return None
        exception = buffer[1] == 0x83
        if not exception and buffer[2] != ANGLE_BYTES:
            del buffer[0]
            continue
        size = 5 if exception else RESPONSE_SIZE
        if len(buffer) < size:
            return None
        frame = buffer[:size]
        if _crc(frame[:-2]) == frame[-2:]:
            del buffer[:size]
            return frame
        del buffer[0]
    return None


def _angles(frame):
    # The manual's examples send the low 16-bit word before the high word.
    x, y, z = (struct.unpack(">f", frame[i + 2:i + 4] + frame[i:i + 2])[0]
               for i in range(3, 3 + ANGLE_BYTES, 4))
    return y, x, z  # Pitch, roll, yaw in degrees.


class Qj886Link(QObject):
    sample = Signal(float, tuple)
    status_changed = Signal(str, str)
    RESPONSE_TIMEOUT = 0.5
    MAX_FREQUENCY = 100

    def __init__(self, parent=None):
        super().__init__(parent)
        self._port = QSerialPort(self)
        self._port.readyRead.connect(self._receive)
        self._port.errorOccurred.connect(self._port_error)
        self._timer = QTimer(self, timerType=Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._poll)
        self._buffer = bytearray()
        self._deadline = None
        self._last_rx = None
        self._status = ("ImuDisconnected", "")

    def is_open(self):
        return self._port.isOpen()

    def open(self, port, baud, address, frequency):
        self._port.setPortName(port)
        self._port.setBaudRate(baud)
        self._port.setDataBits(QSerialPort.DataBits.Data8)
        self._port.setParity(QSerialPort.Parity.NoParity)
        self._port.setStopBits(QSerialPort.StopBits.OneStop)
        self._port.setFlowControl(QSerialPort.FlowControl.NoFlowControl)
        self._address = address
        self._request = _angle_request(address)
        if not self._port.open(QIODevice.OpenModeFlag.ReadWrite):
            self._set_status("ImuSerialError", self._port.errorString())
            return
        self._frame_gap = max(0.00175, 3.5 * 11 / self._port.baudRate())
        self._set_status("ImuWaiting")
        self.set_frequency(frequency)
        self._poll()

    def close(self):
        self._close_port()
        self._set_status("ImuDisconnected")

    def set_frequency(self, frequency):
        if self.is_open():
            # Allow the request, reply and two RTU frame gaps on the wire.
            wire_ms = (len(self._request) + RESPONSE_SIZE) * 11000 / self._port.baudRate()
            wire_ms += 2000 * self._frame_gap
            self._timer.start(math.ceil(max(wire_ms, 1000 / min(frequency, self.MAX_FREQUENCY))))

    def _close_port(self):
        self._timer.stop()
        self._deadline = None
        self._last_rx = None
        self._buffer.clear()
        if self.is_open():
            self._port.close()

    def _set_status(self, status, detail=""):
        if (status, detail) != self._status:
            self._status = status, detail
            self.status_changed.emit(status, detail)

    def _port_error(self, error):
        if error != QSerialPort.SerialPortError.NoError and self.is_open():
            detail = self._port.errorString()
            self._close_port()
            self._set_status("ImuSerialError", detail)

    def _poll(self):
        now = time.monotonic()
        if self._deadline is not None:
            if now >= self._deadline:
                self._deadline = None
                self._buffer.clear()
                self._set_status("ImuTimeout")
            return
        if self._last_rx is not None and now - self._last_rx < self._frame_gap:
            return
        self._deadline = now + self.RESPONSE_TIMEOUT
        if self._port.write(self._request) != len(self._request):
            detail = self._port.errorString()
            self._close_port()
            self._set_status("ImuSerialError", detail)

    def _receive(self):
        timestamp = time.time()
        now = time.monotonic()
        data = self._port.readAll().data()
        self._last_rx = now
        if self._deadline is None or now >= self._deadline:
            return
        self._buffer.extend(data)
        frame = _read_response(self._buffer, self._address)
        if frame is None:
            return
        self._deadline = None
        self._buffer.clear()
        if frame[1] == 0x83:
            self._set_status("ImuModbusError", f"0x{frame[2]:02X}")
            return
        angles = _angles(frame)
        if all(math.isfinite(angle) for angle in angles):
            self._set_status("ImuReceiving")
            self.sample.emit(timestamp, angles)
        else:
            self._set_status("ImuInvalidAngles")
