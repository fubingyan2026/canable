"""G0-0001 parameter storage protocol for the claw controller."""
from __future__ import annotations

from dataclasses import dataclass
import struct
import zlib

from canable_sdk import CANFrame

HOST_ID = 0x224
NODE_ID = 0x225
BITRATE = 1_000_000
PROTOCOL_VERSION = 1
POINT_COUNT = 75
PLAN_COUNT = 8
SCHEMA_MAGIC = 0x47302D31
SCHEMA_VERSION = 1
MAX_BLOCK = 56

GET_INFO = 0x01
READ_BLOCK = 0x02
WRITE_BEGIN = 0x03
WRITE_DATA = 0x04
WRITE_COMMIT = 0x05
RESTORE = 0x06
WIPE = 0x07

STATUS_NAMES = {
    0: 'OK',
    1: 'INVALID_FRAME',
    2: 'INVALID_SIZE',
    3: 'CRC',
    4: 'SESSION',
    5: 'FLASH',
    6: 'SCHEMA',
}

RING_ERROR_NAMES = {
    0: 'OK',
    1: 'NULL_PTR',
    2: 'INVALID_PARAM',
    3: 'UNINITIALIZED',
    4: 'BUFFER_TOO_SMALL',
    5: 'KV_TABLE_FULL',
    6: 'KV_DUPLICATE',
    7: 'KEY_TOO_LONG',
    8: 'FLASH_READ',
    9: 'FLASH_WRITE',
    10: 'FLASH_ERASE',
    11: 'NO_VALID_FRAME',
    12: 'CRC',
    13: 'CORRUPT',
    14: 'GC_FAILED',
}


@dataclass(frozen=True)
class ParameterInfo:
    size: int
    revision: int
    crc32: int
    magic: int


@dataclass
class G0Parameters:
    created_at: str = '2026-12-08T11:10:32+08:00'
    updated_at: str = '2026-12-08T11:21:33+08:00'
    completed: bool = True
    closing_direction: tuple[int, int] = (1, -1)
    lever_arm_m: float = 0.1
    calibration_id: str = 'force_cali_20261208_111031'
    kgf_to_n: float = 9.80665
    points: list[tuple[float, float, float]] = None
    temp_plan: list[tuple[str, float]] = None
    notes: str = ''

    def __post_init__(self):
        if self.points is None:
            self.points = [(float(i), 0.0, 20.0) for i in range(1, POINT_COUNT + 1)]
        if self.temp_plan is None:
            self.temp_plan = [('single', 0.0)] + [('', 0.0)] * (PLAN_COUNT - 1)

    @property
    def size(self):
        raw = self.pack()
        return len(raw)

    def pack(self) -> bytes:
        raw = bytearray(1303)
        struct.pack_into('<IHH', raw, 0, SCHEMA_MAGIC, SCHEMA_VERSION, len(raw))
        raw[8:40] = _fixed_text(self.created_at, 32)
        raw[40:72] = _fixed_text(self.updated_at, 32)
        raw[72] = 1 if self.completed else 0
        raw[73] = max(-128, min(127, int(self.closing_direction[0]))) & 0xFF
        raw[74] = max(-128, min(127, int(self.closing_direction[1]))) & 0xFF
        struct.pack_into('<f', raw, 75, float(self.lever_arm_m))
        raw[79:111] = _fixed_text(self.calibration_id, 32)
        struct.pack_into('<f', raw, 111, float(self.kgf_to_n))
        for i in range(POINT_COUNT):
            target, external, temp = self.points[i]
            struct.pack_into('<fff', raw, 115 + i * 12,
                             float(target), float(external), float(temp))
        for i in range(PLAN_COUNT):
            kind, value = self.temp_plan[i]
            base = 1015 + i * 20
            raw[base:base + 16] = _fixed_text(kind, 16)
            struct.pack_into('<f', raw, base + 16, float(value))
        raw[1175:1303] = _fixed_text(self.notes, 128)
        return bytes(raw)

    @classmethod
    def unpack(cls, raw: bytes):
        if len(raw) != 1303:
            raise ValueError('invalid G0 parameter size')
        magic, version, size = struct.unpack_from('<IHH', raw, 0)
        if magic != SCHEMA_MAGIC or version != SCHEMA_VERSION or size != len(raw):
            raise ValueError('invalid G0 parameter schema')
        closing = (
            int(struct.unpack_from('<b', raw, 73)[0]),
            int(struct.unpack_from('<b', raw, 74)[0]),
        )
        points = []
        for i in range(POINT_COUNT):
            points.append(tuple(struct.unpack_from('<fff', raw, 115 + i * 12)))
        plan = []
        for i in range(PLAN_COUNT):
            base = 1015 + i * 20
            kind = _read_text(raw[base:base + 16])
            value = struct.unpack_from('<f', raw, base + 16)[0]
            plan.append((kind, value))
        return cls(
            created_at=_read_text(raw[8:40]),
            updated_at=_read_text(raw[40:72]),
            completed=raw[72] != 0,
            closing_direction=closing,
            lever_arm_m=struct.unpack_from('<f', raw, 75)[0],
            calibration_id=_read_text(raw[79:111]),
            kgf_to_n=struct.unpack_from('<f', raw, 111)[0],
            points=points,
            temp_plan=plan,
            notes=_read_text(raw[1175:1303]),
        )


def _fixed_text(value: str, size: int) -> bytes:
    encoded = (value or '').encode('utf-8')[:size]
    return encoded + bytes(size - len(encoded))


def _read_text(raw: bytes) -> str:
    end = raw.find(b'\x00')
    if end >= 0:
        raw = raw[:end]
    return raw.decode('utf-8', errors='replace')


def crc32(raw: bytes) -> int:
    return zlib.crc32(raw) & 0xFFFFFFFF


def build_info_query(*, fd: bool = True) -> CANFrame:
    return CANFrame(can_id=HOST_ID, data=bytes([PROTOCOL_VERSION, GET_INFO, 0, 0, 0, 0, 0, 0]),
                    extended=False, fd=fd, brs=False)


def build_read_block(offset: int, length: int = MAX_BLOCK, seq: int = 0,
                     *, fd: bool = True) -> CANFrame:
    if not 0 <= offset <= 0xffff or not 1 <= length <= MAX_BLOCK:
        raise ValueError('invalid parameter block')
    data = bytearray(8)
    data[0:3] = bytes([PROTOCOL_VERSION, READ_BLOCK, seq & 0xff])
    data[4:6] = struct.pack('<H', offset)
    data[6:8] = struct.pack('<H', length)
    return CANFrame(can_id=HOST_ID, data=bytes(data),
                    extended=False, fd=fd, brs=False)


def build_write_begin(raw: bytes, seq: int = 0, *, fd: bool = True) -> CANFrame:
    data = bytearray(12)
    data[0:3] = bytes([PROTOCOL_VERSION, WRITE_BEGIN, seq & 0xff])
    struct.pack_into('<II', data, 4, len(raw), crc32(raw))
    return CANFrame(can_id=HOST_ID, data=bytes(data),
                    extended=False, fd=fd, brs=False)


def build_write_data(offset: int, payload: bytes, seq: int = 0,
                     *, fd: bool = True) -> CANFrame:
    if not 0 <= offset <= 0xffff or not 1 <= len(payload) <= MAX_BLOCK:
        raise ValueError('invalid parameter write block')
    data = bytearray(8 + len(payload))
    data[0:3] = bytes([PROTOCOL_VERSION, WRITE_DATA, seq & 0xff])
    struct.pack_into('<HH', data, 4, offset, len(payload))
    data[8:] = payload
    if len(data) > 64:
        raise ValueError('parameter write block exceeds CAN FD length')
    return CANFrame(can_id=HOST_ID, data=bytes(data),
                    extended=False, fd=fd, brs=False)


def build_write_commit(seq: int = 0, *, fd: bool = True) -> CANFrame:
    data = bytes([PROTOCOL_VERSION, WRITE_COMMIT, seq & 0xff, 0, 0, 0, 0, 0])
    return CANFrame(can_id=HOST_ID, data=data,
                    extended=False, fd=fd, brs=False)


def build_restore(seq: int = 0, *, fd: bool = True) -> CANFrame:
    data = bytes([PROTOCOL_VERSION, RESTORE, seq & 0xff, 0, 0, 0, 0, 0])
    return CANFrame(can_id=HOST_ID, data=data,
                    extended=False, fd=fd, brs=False)


def build_wipe(seq: int = 0, *, fd: bool = True) -> CANFrame:
    data = bytes([PROTOCOL_VERSION, WIPE, seq & 0xff, 0, 0, 0, 0, 0])
    return CANFrame(can_id=HOST_ID, data=data,
                    extended=False, fd=fd, brs=False)


def parse_response(frame: CANFrame):
    if (frame.can_id != NODE_ID or frame.is_tx or frame.is_error or frame.rtr
            or frame.extended or not frame.fd or frame.brs or len(frame.data) < 8):
        return None
    if frame.data[0] != PROTOCOL_VERSION:
        return None
    cmd = frame.data[1]
    if cmd == (GET_INFO | 0x80):
        if len(frame.data) < 20:
            return None
        status = frame.data[3]
        info = ParameterInfo(
            size=struct.unpack_from('<I', frame.data, 4)[0],
            revision=struct.unpack_from('<I', frame.data, 8)[0],
            crc32=struct.unpack_from('<I', frame.data, 12)[0],
            magic=struct.unpack_from('<I', frame.data, 16)[0],
        )
        return cmd, status, frame.data[2], 0, 0, info
    if cmd == (READ_BLOCK | 0x80):
        status = frame.data[3]
        offset = struct.unpack_from('<H', frame.data, 4)[0]
        length = struct.unpack_from('<H', frame.data, 6)[0]
        payload = bytes(frame.data[8:8 + length]) if status == 0 else b''
        return cmd, status, frame.data[2], offset, length, payload
    if cmd in ((WRITE_BEGIN | 0x80), (WRITE_DATA | 0x80),
               (WRITE_COMMIT | 0x80), (RESTORE | 0x80), (WIPE | 0x80)):
        status = frame.data[3]
        detail = struct.unpack_from('<I', frame.data, 4)[0] if status == 5 else 0
        return cmd, status, frame.data[2], 0, 0, detail
    return None
