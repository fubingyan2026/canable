"""Motor model presets from ENCOS Debug Technical Manual V1.21EAP, Table 9-1."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple


@dataclass(frozen=True)
class MitRanges:
    """Physical ranges mapped into the 8-byte MIT (force-position) frame."""
    kp_min: float = 0.0
    kp_max: float = 500.0
    kd_min: float = 0.0
    kd_max: float = 5.0
    pos_min: float = -12.5
    pos_max: float = 12.5
    spd_min: float = -18.0
    spd_max: float = 18.0
    tor_min: float = -30.0
    tor_max: float = 30.0
    cur_min: float = -30.0
    cur_max: float = 30.0

    def as_dict(self) -> Dict[str, Tuple[float, float]]:
        return {
            "kp": (self.kp_min, self.kp_max),
            "kd": (self.kd_min, self.kd_max),
            "pos": (self.pos_min, self.pos_max),
            "spd": (self.spd_min, self.spd_max),
            "tor": (self.tor_min, self.tor_max),
            "cur": (self.cur_min, self.cur_max),
        }

    def to_json(self) -> Dict[str, float]:
        return {
            "kp_min": self.kp_min,
            "kp_max": self.kp_max,
            "kd_min": self.kd_min,
            "kd_max": self.kd_max,
            "pos_min": self.pos_min,
            "pos_max": self.pos_max,
            "spd_min": self.spd_min,
            "spd_max": self.spd_max,
            "tor_min": self.tor_min,
            "tor_max": self.tor_max,
            "cur_min": self.cur_min,
            "cur_max": self.cur_max,
        }

    @classmethod
    def from_json(cls, data: object, fallback: MitRanges | None = None) -> MitRanges:
        base = fallback or cls()
        if not isinstance(data, dict):
            return base
        def _num(key: str, default: float) -> float:
            v = data.get(key, default)
            try:
                f = float(v)
            except (TypeError, ValueError):
                return default
            return f if abs(f) < 1e6 else default

        def _pair(lo_key: str, hi_key: str, d_lo: float, d_hi: float) -> Tuple[float, float]:
            lo = _num(lo_key, d_lo)
            hi = _num(hi_key, d_hi)
            return (lo, hi) if lo < hi else (d_lo, d_hi)

        kp_min, kp_max = _pair("kp_min", "kp_max", base.kp_min, base.kp_max)
        kd_min, kd_max = _pair("kd_min", "kd_max", base.kd_min, base.kd_max)
        pos_min, pos_max = _pair("pos_min", "pos_max", base.pos_min, base.pos_max)
        spd_min, spd_max = _pair("spd_min", "spd_max", base.spd_min, base.spd_max)
        tor_min, tor_max = _pair("tor_min", "tor_max", base.tor_min, base.tor_max)
        cur_min, cur_max = _pair("cur_min", "cur_max", base.cur_min, base.cur_max)
        return cls(
            kp_min=kp_min, kp_max=kp_max,
            kd_min=kd_min, kd_max=kd_max,
            pos_min=pos_min, pos_max=pos_max,
            spd_min=spd_min, spd_max=spd_max,
            tor_min=tor_min, tor_max=tor_max,
            cur_min=cur_min, cur_max=cur_max,
        )


@dataclass(frozen=True)
class MotorModel:
    """Table 9-1 entry for an ENCOS EC-series actuator."""
    name: str
    series_key: str
    ranges: MitRanges
    kt: float
    inertia_kg_mm2: float
    kd50_note: bool = False  # Updated to KD 0~50 from 2025-01-15 onwards
    kt_note: str = ""


def _m(
    name: str,
    series_key: str,
    kd_max: float,
    spd: float,
    tor: float,
    cur: float,
    kt: float,
    inertia: float,
    *,
    kd50_note: bool = False,
    kt_note: str = "",
) -> MotorModel:
    return MotorModel(
        name=name,
        series_key=series_key,
        ranges=MitRanges(
            kp_min=0.0, kp_max=500.0,
            kd_min=0.0, kd_max=kd_max,
            pos_min=-12.5, pos_max=12.5,
            spd_min=-spd, spd_max=spd,
            tor_min=-tor, tor_max=tor,
            cur_min=-cur, cur_max=cur,
        ),
        kt=kt,
        inertia_kg_mm2=inertia,
        kd50_note=kd50_note,
        kt_note=kt_note,
    )


DEFAULT_MODEL_NAME = "EC-A4310-P2-36"
CUSTOM_MODEL_NAME = "Custom"

# Complete Table 9-1 (ENCOS V1.21EAP, page 26 / PDF page 31).
# Note: 72V planetary variants use SPD range -30~30 rad/s.
MOTOR_MODELS: Tuple[MotorModel, ...] = (
    # 行星系列 (Planetary)
    _m("EC-A2806-P2-36",       "Series.Planetary",  5.0, 18.0,  12.0,  10.0, 1.35,   4.26),
    _m("EC-A4310-P2-36",       "Series.Planetary",  5.0, 18.0,  30.0,  30.0, 1.40,  19.0),
    _m("EC-A4315-P2-36",       "Series.Planetary",  5.0, 18.0,  70.0,  30.0, 2.80,  25.0),
    _m("EC-A6408-P2-25",       "Series.Planetary",  5.0, 18.0,  60.0,  60.0, 2.35,  62.0),
    _m("EC-A6416-P2-25",       "Series.Planetary",  5.0, 18.0, 120.0,  60.0, 2.74, 104.0),
    _m("EC-A8112-P1-18",       "Series.Planetary",  5.0, 18.0,  90.0,  60.0, 2.10, 149.0),
    _m("EC-A8116-P1-18",       "Series.Planetary",  5.0, 18.0, 150.0,  70.0, 2.35, 189.0),
    _m("EC-A10020-P1-12/6",    "Series.Planetary", 50.0, 18.0, 150.0,  70.0, 2.50, 485.0,
       kd50_note=True, kt_note="2.5 (12:1) / 1.7 (6:1)"),
    _m("EC-A13720-P1-11.4",    "Series.Planetary", 50.0, 18.0, 400.0, 220.0, 2.50, 1514.0,
       kd50_note=True),
    _m("EC-A13715-P1-12.67",   "Series.Planetary", 50.0, 18.0, 320.0, 220.0, 2.50, 1237.0,
       kd50_note=True),
    # 行星中空系列 (Hollow Planetary)
    _m("EC-A4310-P2-36H",      "Series.Hollow",     5.0, 18.0,  30.0,  30.0, 1.40,  18.0),
    _m("EC-A6408-P2-16H",      "Series.Hollow",     5.0, 18.0,  45.0,  30.0, 2.15,  62.581),
    _m("EC-A6408-P2-30.25H",   "Series.Hollow",     5.0, 18.0,  60.0,  60.0, 2.45,  63.0),
    _m("EC-A6408-P2-30.25HB",  "Series.Hollow",     5.0, 18.0,  60.0,  60.0, 2.20,  74.0),
    _m("EC-A6416-P2-30.25H",   "Series.Hollow",     5.0, 18.0, 120.0,  60.0, 2.65, 102.678),
    _m("EC-A8112-P1-18H",      "Series.Hollow",     5.0, 18.0,  90.0,  60.0, 2.10,  98.0),
    _m("EC-A8116-P1-18H",      "Series.Hollow",     5.0, 18.0, 130.0,  70.0, 2.35, 197.0),
    _m("EC-A10010-P2-16H",     "Series.Hollow",    50.0, 18.0, 120.0,  90.0, 1.80, 313.699,
       kd50_note=True),
    _m("EC-A10015-P2-16H",     "Series.Hollow",    50.0, 18.0, 150.0,  90.0, 1.85, 407.08,
       kd50_note=True),
    _m("EC-A10020-P2-16H",     "Series.Hollow",    50.0, 18.0, 180.0,  90.0, 2.00, 499.81,
       kd50_note=True),
    _m("EC-A10010-P2-24H",     "Series.Hollow",    50.0, 18.0, 150.0, 100.0, 2.00, 291.925,
       kd50_note=True),
    _m("EC-A10015-P2-24H",     "Series.Hollow",    50.0, 18.0, 220.0, 120.0, 2.00, 384.532,
       kd50_note=True),
    _m("EC-A10020-P2-24H",     "Series.Hollow",    50.0, 18.0, 300.0, 140.0, 2.60, 477.0,
       kd50_note=True),
    # 谐波系列 (Harmonic)
    _m("EC-A3814-H14-107",     "Series.Harmonic",   5.0, 18.0,  60.0,  10.0, 4.20,   3.0),
    _m("EC-A5013-H17-100",     "Series.Harmonic",   5.0, 18.0,  90.0,  30.0, 5.90,  10.0),
    _m("EC-A6013-H20-100",     "Series.Harmonic",   5.0, 18.0, 130.0,  35.0, 5.60,  24.0),
    _m("EC-A6416-H25-100B",    "Series.Harmonic",   5.0, 18.0, 300.0,  25.0, 10.30, 107.0),
    _m("EC-A8116-H32-100B",    "Series.Harmonic",   5.0, 18.0, 500.0,  70.0, 8.85, 225.0),
    # 二代关节系列 (Gen-2 Joint)
    _m("EC-A5016-P2-17H",      "Series.Gen2",      50.0, 30.0,  36.0,  40.0, 1.40,   5.2),
    _m("EC-A5020-P2-17H",      "Series.Gen2",      50.0, 30.0,  42.0,  40.0, 1.40,   7.0),
    _m("EC-A5025-P2-17H",      "Series.Gen2",      50.0, 30.0,  50.0,  40.0, 1.40,   8.4),
    _m("EC-A7216-P2-22H",      "Series.Gen2",      50.0, 30.0, 140.0, 100.0, 1.90,  32.4),
    _m("EC-A7220-P2-22H",      "Series.Gen2",      50.0, 30.0, 160.0, 100.0, 1.90,  39.3),
    _m("EC-A7225-P2-22H",      "Series.Gen2",      50.0, 30.0, 200.0, 100.0, 2.00,  49.2),
    _m("EC-A9016-P2-23.625H",  "Series.Gen2",      50.0, 30.0, 240.0, 160.0, 1.95, 118.1),
    _m("EC-A9020-P2-23.625H",  "Series.Gen2",      50.0, 30.0, 280.0, 160.0, 1.90, 150.90),
    _m("EC-A9025-P2-23.625H",  "Series.Gen2",      50.0, 30.0, 320.0, 160.0, 2.10, 182.5),
    _m("EC-A10820-P2-24H",     "Series.Gen2",      50.0, 30.0, 400.0, 220.0, 2.00, 326.4),
    _m("EC-A10825-P2-24H",     "Series.Gen2",      50.0, 30.0, 450.0, 220.0, 2.00, 401.9),
)

MODEL_MAP: Dict[str, MotorModel] = {m.name: m for m in MOTOR_MODELS}
