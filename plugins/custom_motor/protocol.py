"""Wire format from CAN/CANFD Custom Protocol 3 V1.03, sections 2–5."""

from dataclasses import dataclass
from math import isfinite
import struct

from canable_sdk import CANFrame


MANAGEMENT_ID = 0x7FF
GROUP_ID = 0x8080
ALARM_CLASSES = frozenset((1, 2, 3, 4, 6, 7))
ALARM_QUERY = 36
BITRATES = (10, 20, 50, 100, 125, 250, 500, 800, 1000)
RANGE_NAMES = ('kp', 'kd', 'pos', 'spd', 'torque', 'iq')
RANGE_QUERIES = dict(zip(range(23, 29), RANGE_NAMES))

# Each config field specifies its wire type, multiplier and UI unit.
CONFIG = {
    0x01: ('H', (100,), ('rad/s²',)),
    0x04: ('H', (100,), ('N·m/A',)),
    0x05: ('HH', (1, 1), ('', '')),
    0x06: ('HH', (1, 1), ('', '')),
    0x07: ('hh', (100, 100), ('rad', 'rad')),
    0x08: ('hh', (100, 100), ('rad/s', 'rad/s')),
    0x09: ('hh', (10, 10), ('N·m', 'N·m')),
    0x0A: ('hh', (10, 10), ('A', 'A')),
    0x0B: ('H', (1,), ('ms',)),
    0x0C: ('HH', (1, 1), ('Hz', 'µs')),
    0x0D: ('HH', (10, 100), ('Hz', 'ms')),
    0x0E: ('HH', (10, 1), ('1/s', '%')),
    0x0F: ('B', (1,), ('',)),
}
READ_ONLY = {0x0C, 0x0F}
QUERY_CONFIG = {5: 1, **dict(zip(range(22, 29), range(4, 11))),
                **dict(zip(range(31, 36), range(11, 16)))}
QUERY_SCALAR = {
    0: ('B', 1, 0, ''), 1: ('f', 1, 0, '°'), 2: ('f', 1, 0, 'rpm'),
    3: ('f', 1, 0, 'A'), 4: ('f', 1, 0, 'W'), 36: ('H', 1, 0, ''),
    37: ('i', 1, 0, 'V'), 38: ('h', 100, 0, 'A'),
    39: ('b', 1, -25, '°C'), 40: ('b', 1, -25, '°C'),
    41: ('H', 10, 0, 'A'), 42: ('H', 10, 0, 'A'),
    43: ('I', 1000, 0, 'N·m'), 44: ('H', 10, 0, 'rpm'), 45: ('H', 10, 0, 'rpm'),
}
QUERY_CODES = sorted(QUERY_CONFIG.keys() | QUERY_SCALAR.keys() | {29, 30, 46, 47})


def _validate_node(node):
    if not 1 <= node <= 0x7FE:
        raise ValueError('node')


def _frame(can_id, data, fd, *, extended=False):
    return CANFrame(can_id=can_id, data=data, fd=fd, brs=fd, extended=extended)


def management(node, command, fd, value=None):
    if command == 0x05:
        data = bytes.fromhex('7F 7F 00 05 7F 7F')
    elif command == 0x82:
        data = bytes.fromhex('FF FF 00 82')
    else:
        _validate_node(node)
        if command == 4:
            _validate_node(value)
        elif command == 9 and value not in (1, 3):
            raise ValueError('protocol')
        elif command == 10 and value not in BITRATES:
            raise ValueError('bitrate')
        elif command == 11 and value not in (*BITRATES, 80, 5000):
            raise ValueError('bitrate')
        elif command not in (3, 4, 6, 7, 8, 9, 10, 11, 0x81):
            raise ValueError('command')
        data = struct.pack('>HBB', node, 0, command)
        if command in (4, 9, 10, 11):
            data += struct.pack('>H', value)
    return _frame(MANAGEMENT_ID, data, fd)


def management_result(frame, node, command, value):
    """Match the exact reply to the outstanding management request."""
    if frame.can_id != MANAGEMENT_ID or not _is_data_reply(frame):
        return None
    data = frame.data
    if command == 5:
        return (True, None) if data == bytes.fromhex('7F 7F 01 05 7F 7F') else None
    if command == 0x82:
        if data == bytes.fromhex('80 80 01 80'):
            return False, None
        if len(data) == 5 and data[:3] == b'\xff\xff\x01':
            found = int.from_bytes(data[3:], 'big')
            return (True, found) if 1 <= found <= 0x7FE else None
        return None
    if len(data) != 4 or data[2] != 1:
        return None
    source = int.from_bytes(data[:2], 'big')
    if command == 0x81:
        if source == node and data[3] in (1, 2, 0x80):
            return data[3] != 0x80, data[3]
    elif source == node and data[3] == 0:
        return False, None
    elif source == (value if command in (4, 9, 10, 11) else node) and data[3] == command:
        return True, value
    return None


def _pack_bits(*fields):
    result = width = 0
    for value, bits in fields:
        if not 0 <= value < (1 << bits):
            raise ValueError('range')
        result = (result << bits) | value
        width += bits
    return result.to_bytes(width // 8, 'big')


def _scaled(value, scale, low, high):
    if not isfinite(value) or not low / scale <= value <= high / scale:
        raise ValueError('range')
    return round(value * scale)


def _float_bytes(value):
    if not isfinite(value):
        raise ValueError('range')
    try:
        return struct.pack('>f', value)
    except OverflowError:
        raise ValueError('range') from None


def motion_payload(mode, values, ack=1, ranges=None):
    if mode == 'mit':
        fields = [(0, 3)]
        for name, value, bits in zip(RANGE_NAMES, values, (12, 9, 16, 12, 12), strict=False):
            if ranges is None or name not in ranges:
                raise ValueError('read_ranges')
            low, high = ranges[name]
            if not low <= value <= high or low >= high:
                raise ValueError(name)
            fields.append((round((value - low) / (high - low) * ((1 << bits) - 1)), bits))
        if len(fields) != 6 or len(values) != 5:
            raise ValueError('range')
        return _pack_bits(*fields)
    if ack not in (0, 1, 2, 3):
        raise ValueError('ack')
    if mode == 'position':
        position, speed, current = values
        if ack == 3:
            raise ValueError('ack')
        return _pack_bits((1, 3), (int.from_bytes(_float_bytes(position), 'big'), 32),
                          (_scaled(speed, 10, 0, 32767), 15),
                          (_scaled(current, 10, 0, 4095), 12), (ack, 2))
    if mode == 'speed':
        speed, current = values
        return bytes((0x40 | ack,)) + _float_bytes(speed) + struct.pack('>H', _scaled(current, 10, 0, 65535))
    if mode in ('current', 'torque'):
        header = (0x64 if mode == 'torque' else 0x60) | ack
        return struct.pack('>Bh', header, _scaled(values[0], 100, -32768, 32767))
    raise ValueError('mode')


def motion(node, payload, fd):
    _validate_node(node)
    return _frame(node, payload, fd)


def group_motion(payloads, fans=None):
    """Payloads are ordered by installed node ID, starting at 1."""
    if not 1 <= len(payloads) <= 7 or any(len(item) not in (3, 7, 8) for item in payloads):
        raise ValueError('group')
    data = b''.join(payload.ljust(8, b'\0') for payload in payloads)
    if fans is not None:
        if len(fans) != len(payloads):
            raise ValueError('group')
        data = data.ljust(56, b'\0') + bytes(fans).ljust(8, b'\0')
    elif len(payloads) == 7:
        data += bytes(8)
    frame = _frame(GROUP_ID, data, True, extended=True)
    frame.data = frame.tx_payload()
    return frame


def configure(node, code, values, fd):
    _validate_node(node)
    if code not in CONFIG or code in READ_ONLY:
        raise ValueError('config')
    fmt, scales, _ = CONFIG[code]
    limits = {'H': (0, 65535), 'h': (-32768, 32767), 'B': (0, 255)}
    wire = tuple(_scaled(value, scale, *limits[kind])
                 for value, scale, kind in zip(values, scales, fmt, strict=True))
    if code == 1 and wire[0] > 2000:
        raise ValueError('range')
    if 5 <= code <= 10 and wire[0] >= wire[1]:
        raise ValueError('minmax')
    return _frame(node, bytes((0xC1 if code == 1 else 0xC0, code)) + struct.pack('>' + fmt, *wire), fd)


def pn_command(node, number, fd, value=None):
    _validate_node(node)
    if not 0 <= number <= 0xFFFF:
        raise ValueError('pn')
    if value is None:
        data = struct.pack('>BBH', 0xC0, 0x11, number)
    elif -0x80000000 <= value <= 0xFFFFFFFF:
        data = struct.pack('>BBHI', 0xC0, 0x10, number, value & 0xFFFFFFFF)
    else:
        raise ValueError('pn')
    return _frame(node, data, fd)


def query(node, code, fd):
    _validate_node(node)
    if code not in QUERY_CODES or (code == 47 and not fd):
        raise ValueError('query')
    return _frame(node, bytes((0xE0, code)), fd)


@dataclass(frozen=True)
class Reply:
    kind: int
    error: int = 0
    code: int = 0
    values: tuple = ()


def _is_data_reply(frame):
    return not (frame.is_tx or frame.is_error or frame.extended or frame.rtr)


def _decode_fields(data, fmt, scales):
    if len(data) != struct.calcsize('>' + fmt):
        return ()
    return tuple(raw / scale if scale != 1 else raw
                 for raw, scale in zip(struct.unpack('>' + fmt, data), scales))


def _query_values(code, data):
    if code in QUERY_CONFIG:
        fmt, scales, _ = CONFIG[QUERY_CONFIG[code]]
        return _decode_fields(data, fmt, scales)
    if code in QUERY_SCALAR:
        fmt, scale, offset, _ = QUERY_SCALAR[code]
        values = _decode_fields(data, fmt, (scale,))
        return (values[0] + offset,) if values and isfinite(values[0]) else ()
    if code == 29 and len(data) == 5 and 1 <= data[0] <= 3:
        return data[0], data[1:]
    if code == 30 and len(data) in (6, 10):
        return data[:3], data[3:6], data[6:]
    if code == 46 and len(data) == 2:
        return tuple(data)
    if code == 47 and len(data) in (12, 14):
        return (data[:12].split(b'\0', 1)[0].decode('utf-8', errors='replace'),)
    return ()


def _physical(raw, bounds, maximum):
    if bounds is None:
        return None
    low, high = bounds
    return low + raw / maximum * (high - low)


def parse_reply(frame, ranges):
    if not _is_data_reply(frame) or not 1 <= frame.can_id < MANAGEMENT_ID or not frame.data:
        return None
    data = frame.data
    if data.startswith(b'\xff\xfe') and len(data) >= 3:
        code = data[2]
        if code in (0x10, 0x11):
            values = _decode_fields(data[3:], 'I', (1,))
        elif code in CONFIG and code != 1:
            fmt, scales, _ = CONFIG[code]
            values = _decode_fields(data[3:], fmt, scales)
        else:
            return None
        return Reply(4, code=code, values=values) if values else None
    kind, error = data[0] >> 5, data[0] & 31
    if kind == 1 and (len(data) == 8 or (len(data) == 12 and frame.fd)):
        pos = int.from_bytes(data[1:3], 'big')
        mixed = int.from_bytes(data[3:6], 'big')
        values = (_physical(pos, ranges.get('pos'), 65535),
                  _physical(mixed >> 12, ranges.get('spd'), 4095),
                  _physical(mixed & 4095, ranges.get('iq'), 4095), data[6] - 25, data[7] - 25)
        if len(data) == 12:
            voltage, dc_current = struct.unpack('>HH', data[8:])
            values += (_physical(voltage, (0, 100), 65535), _physical(dc_current, (-100, 100), 65535))
        return Reply(kind, error, values=values)
    if kind in (2, 3) and len(data) == 8:
        primary, current, temp = struct.unpack('>fhB', data[1:])
        if isfinite(primary):
            return Reply(kind, error, values=(primary, current / 100, temp - 25))
    if kind == 4 and len(data) == 3 and data[2] in (0, 1):
        return Reply(kind, error, data[1], (bool(data[2]),))
    if kind == 5 and len(data) >= 3:
        values = _query_values(data[1], data[2:])
        if values:
            return Reply(kind, error, data[1], values)
    return None
