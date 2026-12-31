"""ENCOS V1.21EAP CAN / CAN FD wire protocol encoder & decoder (no Qt dependency).

Implements sections 7-10 of ENCOS调试技术手册 V1.21EAP:
- 7.2 Zero-point setting (0x7FF, cmd 0x03, optional int16 offset * 100)
- 7.3 Motor CAN ID setting (0x7FF, cmd 0x04)
- 7.4 Motor CAN ID reset to 1 (0x7FF, cmd 0x05)
- 8.1 Query Motor CAN ID (0x7FF, cmd 0x82)
- 9.1.1 Force-position hybrid / MIT mode (mode 0x00, 8 bytes)
- 9.1.2 Servo position mode (mode 0x01, 8 bytes)
- 9.1.3 Servo speed mode (mode 0x02, 7 bytes)
- 9.1.4 Current / torque / brake / EM brake mode (mode 0x03, 3 bytes)
- 9.2 Parameter configuration (mode 0x06, codes 0x01, 0x02, 0x04..0x11)
- 9.3 Parameter query (mode 0x07, codes 1..5, 22..39)
- 10.1-10.6 Feedback types 1..6, plus 0xFF 0xFE and 0xEE config/Kt replies
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
import struct
from typing import Dict, Optional, Sequence, Tuple

from canable_sdk import CANFrame

from .models import MitRanges


MANAGEMENT_ID = 0x7FF
MIN_MOTOR_ID = 1
MAX_MOTOR_ID = 0x7FE

# Mode 0x03 sub-modes (section 9.1.4)
SUB_CURRENT = 0
SUB_TORQUE = 1
SUB_DAMPING_BRAKE = 2
SUB_ENERGY_BRAKE = 3
SUB_REGEN_BRAKE = 4
SUB_EM_BRAKE = 5

# Communication modes (section 9.2.2)
COMM_CLASSIC_CAN = 0x00
COMM_CAN_FD = 0x01
COMM_CANOPEN = 0x02  # reserved

# Kt calibration enable modes (section 9.2.14)
KT_CAL_OFF = 0
KT_CAL_SINGLE = 1
KT_CAL_DUAL = 2

# Error codes (section 10)
ERROR_CODES = (0, 1, 2, 3, 4, 5, 6, 7)

# Temperature thresholds from manual §2 / §3.2
COIL_TEMP_WARN = 85.0
COIL_TEMP_DERATE = 105.0
COIL_TEMP_FAULT = 120.0
MOS_TEMP_WARN = 95.0
MOS_TEMP_FAULT = 105.0

# Parameter config codes (section 9.2)
CFG_ACCEL = 0x01
CFG_COMM_MODE = 0x02
CFG_KT = 0x04
CFG_MIT_KP = 0x05
CFG_MIT_KD = 0x06
CFG_MIT_POS = 0x07
CFG_MIT_SPD = 0x08
CFG_MIT_TOR = 0x09
CFG_MIT_CUR = 0x0A
CFG_CAN_TIMEOUT = 0x0B
CFG_CURRENT_PI = 0x0C
CFG_SPEED_PI = 0x0D
CFG_POSITION_PD = 0x0E
CFG_KT_CAL_ENABLE = 0x0F
CFG_KT_SEGMENT = 0x10
CFG_ZERO_OFFSET = 0x11

# Parameter config wire specs: (struct_fmt, scales, units)
# All fields are big-endian.
CONFIG_SPECS: Dict[int, Tuple[str, Tuple[float, ...], Tuple[str, ...]]] = {
    CFG_ACCEL:         ("H",  (100.0,),            ("rad/s²",)),
    CFG_COMM_MODE:     ("B",  (1.0,),              ("",)),
    CFG_KT:            ("H",  (100.0,),            ("Nm/A",)),
    CFG_MIT_KP:        ("HH", (1.0, 1.0),          ("", "")),
    CFG_MIT_KD:        ("HH", (1.0, 1.0),          ("", "")),
    CFG_MIT_POS:       ("hh", (100.0, 100.0),      ("rad", "rad")),
    CFG_MIT_SPD:       ("hh", (100.0, 100.0),      ("rad/s", "rad/s")),
    CFG_MIT_TOR:       ("hh", (10.0, 10.0),        ("Nm", "Nm")),
    CFG_MIT_CUR:       ("hh", (10.0, 10.0),        ("A", "A")),
    CFG_CAN_TIMEOUT:   ("H",  (1.0,),              ("ms",)),
    CFG_CURRENT_PI:    ("HH", (10000.0, 10.0),     ("", "")),
    CFG_SPEED_PI:      ("HH", (100000.0, 100000.0), ("", "")),
    CFG_POSITION_PD:   ("HH", (100000.0, 100000.0), ("", "")),
    CFG_KT_CAL_ENABLE: ("B",  (1.0,),              ("",)),
    CFG_ZERO_OFFSET:   ("h",  (100.0,),            ("°",)),
}

# Query codes (section 9.3 / 10.5)
QRY_POS = 1
QRY_SPD = 2
QRY_CUR = 3
QRY_POWER = 4
QRY_ACCEL = 5
QRY_KT = 22
QRY_MIT_KP = 23
QRY_MIT_KD = 24
QRY_MIT_POS = 25
QRY_MIT_SPD = 26
QRY_MIT_TOR = 27
QRY_MIT_CUR = 28
QRY_UUID = 29
QRY_VERSION = 30
QRY_CAN_TIMEOUT = 31
QRY_CURRENT_PI = 32
QRY_SPEED_PI = 33
QRY_POSITION_PD = 34
QRY_KT_CAL_ENABLE = 35
QRY_KT_SEGMENT = 36
QRY_BRAKE_STATE = 37
QRY_ZERO_OFFSET = 38
QRY_ENCODER_ANGLE = 39

QUERY_CODES: Tuple[int, ...] = (
    QRY_POS, QRY_SPD, QRY_CUR, QRY_POWER, QRY_ACCEL,
    QRY_KT, QRY_MIT_KP, QRY_MIT_KD, QRY_MIT_POS, QRY_MIT_SPD, QRY_MIT_TOR, QRY_MIT_CUR,
    QRY_UUID, QRY_VERSION, QRY_CAN_TIMEOUT,
    QRY_CURRENT_PI, QRY_SPEED_PI, QRY_POSITION_PD,
    QRY_KT_CAL_ENABLE, QRY_KT_SEGMENT, QRY_BRAKE_STATE,
    QRY_ZERO_OFFSET, QRY_ENCODER_ANGLE,
)

# Maps query code -> corresponding config code (for shared parsing)
QUERY_TO_CONFIG: Dict[int, int] = {
    QRY_ACCEL: CFG_ACCEL,
    QRY_KT: CFG_KT,
    QRY_MIT_KP: CFG_MIT_KP,
    QRY_MIT_KD: CFG_MIT_KD,
    QRY_MIT_POS: CFG_MIT_POS,
    QRY_MIT_SPD: CFG_MIT_SPD,
    QRY_MIT_TOR: CFG_MIT_TOR,
    QRY_MIT_CUR: CFG_MIT_CUR,
    QRY_CAN_TIMEOUT: CFG_CAN_TIMEOUT,
    QRY_CURRENT_PI: CFG_CURRENT_PI,
    QRY_SPEED_PI: CFG_SPEED_PI,
    QRY_POSITION_PD: CFG_POSITION_PD,
    QRY_KT_CAL_ENABLE: CFG_KT_CAL_ENABLE,
    QRY_ZERO_OFFSET: CFG_ZERO_OFFSET,
}

# Scalar float/simple query specs: code -> (struct_fmt, scale, unit)
QUERY_SCALAR: Dict[int, Tuple[str, float, str]] = {
    QRY_POS:         ("f", 1.0, "°"),
    QRY_SPD:         ("f", 1.0, "rpm"),
    QRY_CUR:         ("f", 1.0, "A"),
    QRY_POWER:       ("f", 1.0, "W"),
    QRY_BRAKE_STATE: ("B", 1.0, ""),
}

# Query code -> MitRanges field pair name
RANGE_QUERY_FIELDS: Dict[int, str] = {
    QRY_MIT_KP: "kp",
    QRY_MIT_KD: "kd",
    QRY_MIT_POS: "pos",
    QRY_MIT_SPD: "spd",
    QRY_MIT_TOR: "tor",
    QRY_MIT_CUR: "cur",
}

CONFIG_TO_RANGE_FIELD: Dict[int, str] = {
    CFG_MIT_KP: "kp",
    CFG_MIT_KD: "kd",
    CFG_MIT_POS: "pos",
    CFG_MIT_SPD: "spd",
    CFG_MIT_TOR: "tor",
    CFG_MIT_CUR: "cur",
}


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
def validate_motor_id(motor_id: int) -> int:
    mid = int(motor_id)
    if not MIN_MOTOR_ID <= mid <= MAX_MOTOR_ID:
        raise ValueError(f"motor_id must be {MIN_MOTOR_ID}..{MAX_MOTOR_ID}")
    return mid


def format_hex(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


def _make_frame(can_id: int, data: bytes, fd: bool) -> CANFrame:
    return CANFrame(can_id=can_id, data=data, extended=False, fd=fd, brs=fd)


def _pack_bits(*fields: Tuple[int, int]) -> bytes:
    value = 0
    width = 0
    for val, bits in fields:
        if not 0 <= val < (1 << bits):
            raise ValueError(f"value {val} out of {bits}-bit unsigned range")
        value = (value << bits) | val
        width += bits
    if width % 8 != 0:
        raise ValueError(f"total bit width {width} is not byte-aligned")
    return value.to_bytes(width // 8, "big")


def _unpack_bits(data: bytes, widths: Sequence[int]) -> Tuple[int, ...]:
    val = int.from_bytes(data, "big")
    remaining = len(data) * 8
    out = []
    for w in widths:
        remaining -= w
        out.append((val >> remaining) & ((1 << w) - 1))
    return tuple(out)


def _float_to_u32(x: float) -> int:
    if not isfinite(x):
        raise ValueError("value must be finite")
    try:
        raw = struct.pack(">f", float(x))
    except OverflowError as exc:
        raise ValueError("float overflow") from exc
    return int.from_bytes(raw, "big")


def _float_to_uint(x: float, lo: float, hi: float, bits: int) -> int:
    if not isfinite(x) or lo >= hi:
        raise ValueError("invalid range or non-finite value")
    clamped = min(max(float(x), lo), hi)
    span = hi - lo
    max_raw = (1 << bits) - 1
    return round((clamped - lo) / span * max_raw)


def _uint_to_float(raw: int, lo: float, hi: float, bits: int) -> float:
    return lo + raw * (hi - lo) / ((1 << bits) - 1)


def _scaled_int(value: float, scale: float, lo: int, hi: int) -> int:
    if not isfinite(value):
        raise ValueError("value must be finite")
    raw = round(float(value) * scale)
    if not lo <= raw <= hi:
        raise ValueError(f"scaled value {raw} out of [{lo}, {hi}]")
    return raw


def _decode_temp(raw: int) -> float:
    """Manual §10.1-10.3: raw = actual_temp * 2 + 50."""
    return (raw - 50) / 2.0


def _is_standard_rx_data(frame: CANFrame) -> bool:
    return not (frame.is_tx or frame.is_error or frame.extended or frame.rtr)


def _unpack_kt4(payload6: bytes) -> Tuple[float, float, float, float]:
    raws = _unpack_bits(payload6, (12, 12, 12, 12))
    return tuple(r / 100.0 for r in raws)  # type: ignore[return-value]


def _decode_kt_header(b1: int) -> Tuple[int, int]:
    """Decode byte 1 of 0xEE Kt segment reply.

    Manual §9.2.15 table specifies Byte1[7:5]=mode, Byte1[4:0]=index (1..10).
    Prose below table mentions 4-bit/4-bit split; if 5-bit index exceeds 10
    while 4-bit index is valid (1..10), fall back to the 4-bit/4-bit split.
    """
    index5 = b1 & 0x1F
    mode3 = (b1 >> 5) & 0x07
    if 1 <= index5 <= 10:
        return mode3, index5
    index4 = b1 & 0x0F
    mode4 = (b1 >> 4) & 0x0F
    if 1 <= index4 <= 10:
        return mode4, index4
    return mode3, index5


# --------------------------------------------------------------------------- #
#  Management frames (CAN ID 0x7FF)
# --------------------------------------------------------------------------- #
def frame_zero_point(motor_id: int, fd: bool, offset_deg: Optional[float] = None) -> CANFrame:
    """Section 7.2: Set current position as zero point (optional offset in degrees)."""
    mid = validate_motor_id(motor_id)
    if offset_deg is None:
        data = struct.pack(">HBB", mid, 0x00, 0x03)
    else:
        raw = _scaled_int(offset_deg, 100.0, -32768, 32767)
        data = struct.pack(">HBBh", mid, 0x00, 0x03, raw)
    return _make_frame(MANAGEMENT_ID, data, fd)


def frame_set_id(old_id: int, new_id: int, fd: bool) -> CANFrame:
    """Section 7.3: Change motor CAN ID."""
    oid = validate_motor_id(old_id)
    nid = validate_motor_id(new_id)
    data = struct.pack(">HBBH", oid, 0x00, 0x04, nid)
    return _make_frame(MANAGEMENT_ID, data, fd)


def frame_reset_id(fd: bool) -> CANFrame:
    """Section 7.4: Reset motor CAN ID to 1."""
    return _make_frame(MANAGEMENT_ID, bytes.fromhex("7F 7F 00 05 7F 7F"), fd)


def frame_query_id(fd: bool) -> CANFrame:
    """Section 8.1: Query motor CAN ID."""
    return _make_frame(MANAGEMENT_ID, bytes.fromhex("FF FF 00 82"), fd)


@dataclass(frozen=True)
class ManagementReply:
    """Decoded response on CAN ID 0x7FF."""
    cmd: int          # 0x03, 0x04, 0x05, 0x82
    ok: bool
    motor_id: Optional[int] = None


def parse_management_reply(frame: CANFrame) -> Optional[ManagementReply]:
    """Parse any management response frame on CAN ID 0x7FF."""
    if not _is_standard_rx_data(frame) or frame.can_id != MANAGEMENT_ID:
        return None
    d = frame.data
    if len(d) == 6 and d == bytes.fromhex("7F 7F 01 05 7F 7F"):
        return ManagementReply(cmd=0x05, ok=True, motor_id=1)
    if len(d) == 5 and d[:3] == b"\xff\xff\x01":
        found = int.from_bytes(d[3:5], "big")
        if MIN_MOTOR_ID <= found <= MAX_MOTOR_ID:
            return ManagementReply(cmd=0x82, ok=True, motor_id=found)
        return ManagementReply(cmd=0x82, ok=False)
    if len(d) == 4 and d == bytes.fromhex("80 80 01 80"):
        return ManagementReply(cmd=0x82, ok=False)
    if len(d) == 4 and d[2] == 0x01:
        mid = int.from_bytes(d[0:2], "big")
        code = d[3]
        if code in (0x03, 0x04):
            return ManagementReply(cmd=code, ok=True, motor_id=mid)
        if code == 0x00:
            return ManagementReply(cmd=0x00, ok=False, motor_id=mid)
    return None


# --------------------------------------------------------------------------- #
#  Motion control frames (CAN ID = Motor ID)
# --------------------------------------------------------------------------- #
def frame_mit_control(
    motor_id: int,
    kp: float,
    kd: float,
    pos_rad: float,
    spd_rad_s: float,
    torque_nm: float,
    ranges: MitRanges,
    fd: bool,
) -> CANFrame:
    """Section 9.1.1: Force-position hybrid (MIT) control, mode 0x00, 8 bytes.

    Layout: mode(3) | kp(12) | kd(9) | pos(16) | spd(12) | tor(12).
    Note: Motor always replies with feedback type 1.
    """
    mid = validate_motor_id(motor_id)
    kp_raw = _float_to_uint(kp, ranges.kp_min, ranges.kp_max, 12)
    kd_raw = _float_to_uint(kd, ranges.kd_min, ranges.kd_max, 9)
    pos_raw = _float_to_uint(pos_rad, ranges.pos_min, ranges.pos_max, 16)
    spd_raw = _float_to_uint(spd_rad_s, ranges.spd_min, ranges.spd_max, 12)
    tor_raw = _float_to_uint(torque_nm, ranges.tor_min, ranges.tor_max, 12)
    data = _pack_bits(
        (0x00, 3),
        (kp_raw, 12),
        (kd_raw, 9),
        (pos_raw, 16),
        (spd_raw, 12),
        (tor_raw, 12),
    )
    return _make_frame(mid, data, fd)


def frame_servo_position(
    motor_id: int,
    pos_deg: float,
    spd_rpm: float,
    cur_limit_a: float,
    ack: int,
    fd: bool,
) -> CANFrame:
    """Section 9.1.2: Servo position control, mode 0x01, 8 bytes.

    Layout: mode(3) | pos_f32(32) | spd_u15(15, x10) | cur_u12(12, x10) | ack(2).
    """
    mid = validate_motor_id(motor_id)
    if ack not in (0, 1, 2, 3):
        raise ValueError("ack must be 0..3")
    spd_raw = _scaled_int(spd_rpm, 10.0, 0, 32767)
    cur_raw = _scaled_int(cur_limit_a, 10.0, 0, 4095)
    data = _pack_bits(
        (0x01, 3),
        (_float_to_u32(pos_deg), 32),
        (spd_raw, 15),
        (cur_raw, 12),
        (ack, 2),
    )
    return _make_frame(mid, data, fd)


def frame_servo_speed(
    motor_id: int,
    spd_rpm: float,
    cur_limit_a: float,
    ack: int,
    fd: bool,
) -> CANFrame:
    """Section 9.1.3: Servo speed control, mode 0x02, 7 bytes.

    Layout: mode(3) | reserved(3=0) | ack(2) | spd_f32(32) | cur_u16(16, x10).
    """
    mid = validate_motor_id(motor_id)
    if ack not in (0, 1, 2, 3):
        raise ValueError("ack must be 0..3")
    cur_raw = _scaled_int(cur_limit_a, 10.0, 0, 65535)
    head = (0x02 << 5) | ack
    data = struct.pack(">BfH", head, float(spd_rpm), cur_raw)
    return _make_frame(mid, data, fd)


def frame_current_torque_brake(
    motor_id: int,
    sub_mode: int,
    value: float,
    ack: int,
    fd: bool,
) -> CANFrame:
    """Section 9.1.4: Current, torque, brake, and EM brake control, mode 0x03, 3 bytes.

    sub_mode:
      0: Current control (A, x100)
      1: Torque control (Nm, x100)
      2: Variable damping brake (value ignored -> 0)
      3: Energy/dynamic brake (brake current limit A, x100)
      4: Regenerative brake (brake current limit A, x100)
      5: Electromagnetic brake (0=close/lock, 1=open/release)
    """
    mid = validate_motor_id(motor_id)
    if sub_mode not in range(6):
        raise ValueError("sub_mode must be 0..5")
    if ack not in (0, 1, 2, 3):
        raise ValueError("ack must be 0..3")
    if sub_mode == SUB_DAMPING_BRAKE:
        raw = 0
    elif sub_mode == SUB_EM_BRAKE:
        raw = 1 if value else 0
        if ack == 0:
            # Manual example uses 0x75 (ack=1) though motor ignores ack and returns type 6
            ack = 1
    else:
        raw = _scaled_int(value, 100.0, -32768, 32767)
    head = (0x03 << 5) | (sub_mode << 2) | ack
    data = struct.pack(">Bh", head, raw)
    return _make_frame(mid, data, fd)


# --------------------------------------------------------------------------- #
#  Configuration frames (mode 0x06) & Query frames (mode 0x07)
# --------------------------------------------------------------------------- #
def frame_config_param(
    motor_id: int,
    code: int,
    values: Sequence[float],
    fd: bool,
    *,
    ack: Optional[int] = None,
) -> CANFrame:
    """Section 9.2: Parameter configuration frame (mode 0x06)."""
    mid = validate_motor_id(motor_id)
    if code not in CONFIG_SPECS:
        raise ValueError(f"unsupported config code 0x{code:02X}")
    fmt, scales, _ = CONFIG_SPECS[code]
    if len(values) != len(fmt):
        raise ValueError(f"config 0x{code:02X} expects {len(fmt)} value(s)")
    limits = {"H": (0, 65535), "h": (-32768, 32767), "B": (0, 255)}
    wire = [_scaled_int(v, s, *limits[f]) for v, s, f in zip(values, scales, fmt)]
    if code == CFG_ACCEL and wire[0] > 2000:
        raise ValueError("acceleration must be 0..20.00 rad/s²")
    if code == CFG_COMM_MODE and wire[0] not in (0, 1, 2):
        raise ValueError("comm mode must be 0, 1, or 2")
    if code == CFG_KT_CAL_ENABLE and wire[0] not in (0, 1, 2):
        raise ValueError("kt cal mode must be 0, 1, or 2")
    if CFG_MIT_KP <= code <= CFG_MIT_CUR and wire[0] >= wire[1]:
        raise ValueError("min must be less than max")
    if ack is None:
        # Manual example for 0x02 uses 0xC1 (ack=1); all other config examples use 0xC0.
        ack_bits = 1 if code == CFG_COMM_MODE else 0
    else:
        ack_bits = ack & 0x1F
    head = (0x06 << 5) | ack_bits
    data = struct.pack(">BB" + fmt, head, code, *wire)
    return _make_frame(mid, data, fd)


def frame_config_kt_segment(
    motor_id: int,
    group_index: int,
    kt_values: Sequence[float],
    fd: bool,
) -> CANFrame:
    """Section 9.2.15: Configure 4 segmented Kt values (group 1..10, 8 bytes)."""
    mid = validate_motor_id(motor_id)
    if not 1 <= group_index <= 10:
        raise ValueError("group_index must be 1..10")
    if len(kt_values) != 4:
        raise ValueError("kt_values must contain 4 numbers")
    raws = [_scaled_int(v, 100.0, 0, 4095) for v in kt_values]
    head = (0x06 << 5) | (group_index & 0x1F)
    payload = _pack_bits(*((r, 12) for r in raws))
    return _make_frame(mid, bytes((head, CFG_KT_SEGMENT)) + payload, fd)


def frame_query_param(
    motor_id: int,
    code: int,
    fd: bool,
    *,
    group_index: int = 0,
) -> CANFrame:
    """Section 9.3: Query motor parameter / runtime state (mode 0x07, 2 bytes)."""
    mid = validate_motor_id(motor_id)
    if code not in QUERY_CODES:
        raise ValueError(f"unsupported query code {code}")
    if code == QRY_KT_SEGMENT:
        if not 1 <= group_index <= 10:
            raise ValueError("group_index must be 1..10")
        head = (0x07 << 5) | (group_index & 0x1F)
    else:
        # Manual example uses 0xE1 for general queries (group_index=1 works if 0 is passed)
        head = (0x07 << 5) | (group_index & 0x1F)
    return _make_frame(mid, bytes((head, code)), fd)


# --------------------------------------------------------------------------- #
#  Feedback parser (section 10 + 0xFF 0xFE / 0xEE config replies)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Feedback:
    """Unified decoded feedback packet from a motor node.

    kind:
      1: Type 1 (pos_rad, spd_rad_s, cur_a, motor_temp_c, mos_temp_c)
      2: Type 2 (pos_deg, cur_a, motor_temp_c)
      3: Type 3 (spd_rpm, cur_a, motor_temp_c)
      4: Type 4 config status (code, ok bool)
      5: Type 5 query reply (code, values tuple)
      6: Type 6 brake status (brake_open bool)
      0xFE: Config ack/echo `FF FE <code> <values>` (code, values tuple)
      0xEE: Kt segment reply `EE <mode|idx> <4x u12>` (code=mode, values=(index, kt1, kt2, kt3, kt4))
    """
    motor_id: int
    kind: int
    error: int = 0
    code: int = 0
    values: tuple = ()
    raw: bytes = b""


def is_servo_pos_zero_cmd(data: bytes) -> bool:
    """Return True when an 8-byte payload matches Mode 0x01 Servo Position at 0.0°."""
    return (
        len(data) == 8
        and data[0] == 0x20
        and data[1:4] == b"\x00\x00\x00"
        and (data[4] & 0xE0) == 0
    )


def is_ambiguous_servo_pos_cmd(frame: CANFrame) -> bool:
    """Return True for frames with Byte0 == 0x27 (Mode 0x01 0<pos<2° or Type 1 Err.7)."""
    return _is_standard_rx_data(frame) and len(frame.data) == 8 and frame.data[0] == 0x27


def is_paired_control_response(
    req_frame: CANFrame,
    reply_frame: CANFrame,
    *,
    max_dt_s: float = 0.015,
) -> bool:
    """Return True when reply_frame is a healthy response matching an ambiguous 0x27 request."""
    if (
        not is_ambiguous_servo_pos_cmd(req_frame)
        or not _is_standard_rx_data(reply_frame)
        or req_frame.can_id != reply_frame.can_id
    ):
        return False
    ack = req_frame.data[7] & 0x03
    if ack not in (1, 2, 3):
        return False
    if req_frame.timestamp > 0 and reply_frame.timestamp > 0:
        dt = reply_frame.timestamp - req_frame.timestamp
        if dt < 0.0 or dt > max_dt_s:
            return False
    rd = reply_frame.data
    return len(rd) == 8 and ((rd[0] >> 5) & 0x07) == ack and (rd[0] & 0x1F) == 0


def parse_feedback(frame: CANFrame, ranges: MitRanges) -> Optional[Feedback]:
    """Parse any motor feedback frame (CAN ID 1..0x7FE)."""
    if not _is_standard_rx_data(frame):
        return None
    mid = frame.can_id
    if not MIN_MOTOR_ID <= mid <= MAX_MOTOR_ID:
        return None
    d = frame.data
    if not d:
        return None

    # Config echo reply: FF FE <code> <data> (section 9.2.1-9.2.14, 9.2.16)
    if len(d) >= 3 and d[0] == 0xFF and d[1] == 0xFE:
        cfg_code = d[2]
        spec = CONFIG_SPECS.get(cfg_code)
        if spec is None:
            return None
        fmt, scales, _ = spec
        body = d[3:]
        if len(body) != struct.calcsize(">" + fmt):
            return None
        vals = tuple(
            raw / scale if scale != 1.0 else raw
            for raw, scale in zip(struct.unpack(">" + fmt, body), scales)
        )
        return Feedback(motor_id=mid, kind=0xFE, error=0, code=cfg_code, values=vals, raw=d)

    # Kt segment reply: EE <mode|index> <6 bytes: 4x uint12> (section 9.2.15 / query 36)
    if len(d) == 8 and d[0] == 0xEE:
        kt_mode, group_idx = _decode_kt_header(d[1])
        kts = _unpack_kt4(d[2:8])
        return Feedback(
            motor_id=mid, kind=0xEE, error=0, code=kt_mode,
            values=(group_idx, *kts), raw=d,
        )

    kind = (d[0] >> 5) & 0x07
    err = d[0] & 0x1F

    # Type 1: MIT feedback (8 bytes)
    if kind == 1 and len(d) == 8:
        if err > 7 or is_servo_pos_zero_cmd(d):
            return None
        _, _, pos_raw, spd_raw, cur_raw, m_temp, mos_temp = _unpack_bits(
            d, (3, 5, 16, 12, 12, 8, 8)
        )
        pos_rad = _uint_to_float(pos_raw, ranges.pos_min, ranges.pos_max, 16)
        spd_rad_s = _uint_to_float(spd_raw, ranges.spd_min, ranges.spd_max, 12)
        cur_a = _uint_to_float(cur_raw, ranges.cur_min, ranges.cur_max, 12)
        return Feedback(
            motor_id=mid, kind=1, error=err,
            values=(pos_rad, spd_rad_s, cur_a, _decode_temp(m_temp), _decode_temp(mos_temp)),
            raw=d,
        )

    # Type 2: Position feedback (8 bytes)
    if kind == 2 and len(d) == 8:
        if err > 7:
            return None
        pos_deg, cur_raw, m_temp = struct.unpack(">fhB", d[1:8])
        if not isfinite(pos_deg):
            return None
        return Feedback(
            motor_id=mid, kind=2, error=err,
            values=(pos_deg, cur_raw / 100.0, _decode_temp(m_temp)),
            raw=d,
        )

    # Type 3: Speed feedback (8 bytes)
    if kind == 3 and len(d) == 8:
        if err > 7:
            return None
        spd_rpm, cur_raw, m_temp = struct.unpack(">fhB", d[1:8])
        if not isfinite(spd_rpm):
            return None
        return Feedback(
            motor_id=mid, kind=3, error=err,
            values=(spd_rpm, cur_raw / 100.0, _decode_temp(m_temp)),
            raw=d,
        )

    # Type 4: Config status (3 bytes)
    if kind == 4 and len(d) == 3:
        if err > 7 or d[2] not in (0, 1):
            return None
        return Feedback(
            motor_id=mid, kind=4, error=err,
            code=d[1], values=(bool(d[2]),), raw=d,
        )

    # Type 5: Query reply (3..8 bytes)
    if kind == 5 and len(d) >= 3:
        qcode = d[1]
        body = d[2:]
        vals = _parse_query_body(qcode, body)
        if vals is not None:
            return Feedback(
                motor_id=mid, kind=5, error=err,
                code=qcode, values=vals, raw=d,
            )
        return None

    # Type 6: EM brake status (2 bytes)
    if kind == 6 and len(d) == 2:
        if err > 7 or d[1] not in (0, 1):
            return None
        return Feedback(
            motor_id=mid, kind=6, error=err,
            values=(bool(d[1]),), raw=d,
        )

    return None


def _parse_query_body(qcode: int, body: bytes) -> Optional[tuple]:
    if qcode in QUERY_TO_CONFIG:
        fmt, scales, _ = CONFIG_SPECS[QUERY_TO_CONFIG[qcode]]
        if len(body) != struct.calcsize(">" + fmt):
            return None
        return tuple(
            raw / scale if scale != 1.0 else raw
            for raw, scale in zip(struct.unpack(">" + fmt, body), scales)
        )
    if qcode in QUERY_SCALAR:
        fmt, scale, _ = QUERY_SCALAR[qcode]
        if len(body) != struct.calcsize(">" + fmt):
            return None
        val = struct.unpack(">" + fmt, body)[0]
        if isinstance(val, float) and not isfinite(val):
            return None
        return (val / scale if scale != 1.0 else val,)
    if qcode == QRY_UUID and len(body) == 5 and 1 <= body[0] <= 3:
        return (body[0], body[1:5])
    if qcode == QRY_VERSION and len(body) == 6:
        hw = f"{body[0]}.{body[1]}.{body[2]}"
        sw = f"{body[3]}.{body[4]}.{body[5]}"
        return (hw, sw)
    if qcode == QRY_ENCODER_ANGLE and len(body) == 5:
        cal_state, raw_ang, cal_ang = struct.unpack(">Bhh", body)
        return (cal_state, raw_ang / 100.0, cal_ang / 100.0)
    return None
