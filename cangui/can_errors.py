"""Firmware-grounded CAN bus TX/RX error diagnostics.

Maps ElmueSoft STM32G431 Candlelight error frames (``Source/error.c`` and
``Source/Candlelight/buffer.c``) to structured, localized explanations so
the GUI can surface exact causes without tearing down the USB session.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from canable_sdk import CANFrame
from canable_sdk.constants import (
    APP_CanRxFail,
    APP_CanTxFail,
    APP_CanTxOverflow,
    APP_CanTxTimeout,
    APP_UsbInOverflow,
    ER1_Bus_is_back_active,
    ER1_Rx_Buffer_Overflow,
    ER1_Rx_Errors_at_warning_level,
    ER1_Rx_Passive_status_reached,
    ER1_Tx_Buffer_Overflow,
    ER1_Tx_Errors_at_warning_level,
    ER1_Tx_Passive_status_reached,
    ER2_Active_error_announcement,
    ER2_Bit_stuffing_error,
    ER2_Bus_overload,
    ER2_Frame_format_error,
    ER2_Single_bit_error,
    ER2_Unable_to_send_dominant_bit,
    ER2_Unable_to_send_recessive_bit,
    ERID_Arbitration_lost,
    ERID_Bus_is_off,
    ERID_CRC_Error,
    ERID_Controller_problem,
    ERID_No_ACK_received,
    ERID_Tx_Timeout,
)

from .i18n import _


@dataclass(frozen=True)
class CANBusDiagnostic:
    severity: str               # "error" | "warning" | "ok"
    direction: str              # "TX" | "RX" | "USB" | "BUS"
    summary: str                # Short status-bar label
    detail: str                 # Detailed explanation for Trace / tooltip
    clears_tx_echo: bool = False
    is_bus_off: bool = False
    is_back_active: bool = False
    tec: int = 0
    rec: int = 0
    raw_info: str = ""


def _parse_counters(raw_info: str) -> tuple[int, int]:
    tec = 0
    rec = 0
    for token in raw_info.split():
        if token.startswith("TEC="):
            try:
                tec = int(token[4:])
            except ValueError:
                pass
        elif token.startswith("REC="):
            try:
                rec = int(token[4:])
            except ValueError:
                pass
    return tec, rec


def _extract_flags(frame: CANFrame) -> tuple[int, int, int, int, int, int, bool]:
    """Return (err_id, bus_flags, proto_flags, app_flags, tec, rec, has_detail)."""
    detail = getattr(frame, "_error_detail", None)
    if isinstance(detail, dict):
        return (
            int(detail.get("err_id", 0)),
            int(detail.get("bus_flags", 0)),
            int(detail.get("proto_flags", 0)),
            int(detail.get("app_flags", 0)),
            int(detail.get("tec", 0)),
            int(detail.get("rec", 0)),
            True,
        )

    raw = frame._error_info or ""
    tokens = set(raw.split())
    err_id = 0
    bus_flags = 0
    proto_flags = 0
    app_flags = 0
    if "BUS-OFF" in tokens:
        err_id |= ERID_Bus_is_off
    if "NO-ACK" in tokens:
        err_id |= ERID_No_ACK_received
    if "CRC-ERR" in tokens:
        err_id |= ERID_CRC_Error
    if "ARB-LOST" in tokens:
        err_id |= ERID_Arbitration_lost
    if "TX-TIMEOUT" in tokens:
        err_id |= ERID_Tx_Timeout
        app_flags |= APP_CanTxTimeout
    if "TX-OVERFLOW" in tokens:
        app_flags |= APP_CanTxOverflow
    if "TX-FAIL" in tokens:
        app_flags |= APP_CanTxFail
    if "RX-FAIL" in tokens:
        app_flags |= APP_CanRxFail
    if "USB-OVERFLOW" in tokens or "RX-OVERFLOW" in tokens:
        app_flags |= APP_UsbInOverflow
    if "TX-PASSIVE" in tokens:
        bus_flags |= ER1_Tx_Passive_status_reached
    if "RX-PASSIVE" in tokens:
        bus_flags |= ER1_Rx_Passive_status_reached
    if "TX-WARNING" in tokens:
        bus_flags |= ER1_Tx_Errors_at_warning_level
    if "RX-WARNING" in tokens:
        bus_flags |= ER1_Rx_Errors_at_warning_level
    if "ERROR-PASSIVE" in tokens and not (
        bus_flags & (ER1_Tx_Passive_status_reached | ER1_Rx_Passive_status_reached)
    ):
        bus_flags |= ER1_Tx_Passive_status_reached | ER1_Rx_Passive_status_reached
    if "ERROR-WARNING" in tokens and not (
        bus_flags & (ER1_Tx_Errors_at_warning_level | ER1_Rx_Errors_at_warning_level)
    ):
        bus_flags |= ER1_Tx_Errors_at_warning_level | ER1_Rx_Errors_at_warning_level
    if "BACK-ACTIVE" in tokens:
        bus_flags |= ER1_Bus_is_back_active

    for token in tokens:
        if token.startswith("VIOLATION:"):
            parts = set(token[10:].split("+"))
            if "SINGLE-BIT" in parts:
                proto_flags |= ER2_Single_bit_error
            if "FRAME-FORMAT" in parts:
                proto_flags |= ER2_Frame_format_error
            if "BIT-STUFF" in parts:
                proto_flags |= ER2_Bit_stuffing_error
            if "NO-DOMINANT" in parts:
                proto_flags |= ER2_Unable_to_send_dominant_bit
            if "NO-RECESSIVE" in parts:
                proto_flags |= ER2_Unable_to_send_recessive_bit
            if "BUS-OVERLOAD" in parts:
                proto_flags |= ER2_Bus_overload
            if "ACTIVE-ERR" in parts:
                proto_flags |= ER2_Active_error_announcement

    tec, rec = _parse_counters(raw)
    return err_id, bus_flags, proto_flags, app_flags, tec, rec, False


def diagnose_error_frame(frame: CANFrame) -> CANBusDiagnostic:
    """Convert a CANFrame error report into a localized firmware diagnostic."""
    raw_info = frame._error_info or ""
    err_id, bus_flags, proto_flags, app_flags, tec, rec, _has_detail = _extract_flags(frame)

    is_bus_off = bool(err_id & ERID_Bus_is_off)
    is_tx_timeout = bool((err_id & ERID_Tx_Timeout) or (app_flags & APP_CanTxTimeout))
    is_tx_overflow = bool(
        (app_flags & APP_CanTxOverflow)
        or ((err_id & ERID_Controller_problem) and (bus_flags & ER1_Tx_Buffer_Overflow))
    )
    is_tx_fail = bool(app_flags & APP_CanTxFail)
    is_rx_fail = bool(app_flags & APP_CanRxFail)
    is_usb_overflow = bool(
        (app_flags & APP_UsbInOverflow)
        or ((err_id & ERID_Controller_problem) and (bus_flags & ER1_Rx_Buffer_Overflow))
        or getattr(frame, "_rx_overflow", False)
    )
    is_no_ack = bool(err_id & ERID_No_ACK_received)
    is_crc = bool(err_id & ERID_CRC_Error)
    is_arb_lost = bool(err_id & ERID_Arbitration_lost)
    is_back_active = bool(bus_flags & ER1_Bus_is_back_active)

    has_active_fault = any((
        is_bus_off,
        is_tx_timeout,
        is_tx_overflow,
        is_tx_fail,
        is_rx_fail,
        is_usb_overflow,
        is_no_ack,
        is_crc,
        is_arb_lost,
        bool(proto_flags & (
            ER2_Bit_stuffing_error
            | ER2_Frame_format_error
            | ER2_Unable_to_send_recessive_bit
            | ER2_Unable_to_send_dominant_bit
            | ER2_Single_bit_error
            | ER2_Bus_overload
        )),
        bool(bus_flags & (
            ER1_Tx_Passive_status_reached
            | ER1_Rx_Passive_status_reached
            | ER1_Tx_Errors_at_warning_level
            | ER1_Rx_Errors_at_warning_level
        )),
    ))

    if is_back_active and not has_active_fault:
        summary = _("BusErr.BackActive")
        detail = summary
        if tec or rec:
            detail = f"{detail} [TEC={tec} REC={rec}]"
        return CANBusDiagnostic(
            severity="ok",
            direction="BUS",
            summary=summary,
            detail=detail,
            clears_tx_echo=False,
            is_bus_off=False,
            is_back_active=True,
            tec=tec,
            rec=rec,
            raw_info=raw_info,
        )

    summaries: list[str] = []
    details: list[str] = []
    severity = "warning"
    direction = "BUS"
    clears_tx_echo = False

    def add(summary_key: str, detail_key: Optional[str] = None):
        summaries.append(_(summary_key))
        details.append(_(detail_key) if detail_key else _(summary_key))

    if is_bus_off:
        add("BusErr.BusOff", "BusErr.BusOffDetail")
        severity = "error"
        direction = "BUS"
        clears_tx_echo = True
    if is_tx_overflow:
        add("BusErr.TxOverflow", "BusErr.TxOverflowDetail")
        severity = "error"
        direction = "TX"
        clears_tx_echo = True
    if is_tx_timeout:
        add("BusErr.TxTimeout", "BusErr.TxTimeoutDetail")
        severity = "error"
        direction = "TX"
        clears_tx_echo = True
    if is_tx_fail:
        add("BusErr.TxFail", "BusErr.TxFailDetail")
        severity = "error"
        direction = "TX"
        clears_tx_echo = True
    if is_usb_overflow:
        add("BusErr.UsbInOverflow", "BusErr.UsbInOverflowDetail")
        severity = "error"
        if direction == "BUS":
            direction = "USB"
        clears_tx_echo = True
    if is_rx_fail:
        add("BusErr.RxFail", "BusErr.RxFailDetail")
        severity = "error"
        if direction == "BUS":
            direction = "RX"

    if is_no_ack:
        add("BusErr.NoAck", "BusErr.NoAckDetail")
        if direction == "BUS":
            direction = "TX"
    if is_crc:
        add("BusErr.Crc", "BusErr.CrcDetail")
        if direction == "BUS":
            direction = "RX"
    if proto_flags & ER2_Bit_stuffing_error:
        add("BusErr.BitStuff", "BusErr.BitStuffDetail")
    if proto_flags & ER2_Frame_format_error:
        add("BusErr.Form", "BusErr.FormDetail")
    if proto_flags & ER2_Unable_to_send_recessive_bit:
        add("BusErr.Bit1", "BusErr.Bit1Detail")
        if direction == "BUS":
            direction = "TX"
    if proto_flags & ER2_Unable_to_send_dominant_bit:
        add("BusErr.Bit0", "BusErr.Bit0Detail")
        if direction == "BUS":
            direction = "TX"
    if proto_flags & ER2_Single_bit_error:
        add("BusErr.SingleBit")
    if proto_flags & ER2_Bus_overload:
        add("BusErr.BusOverload")
    if is_arb_lost:
        add("BusErr.ArbLost")

    if bus_flags & ER1_Tx_Passive_status_reached:
        add("BusErr.TxPassive")
        if direction == "BUS":
            direction = "TX"
    elif bus_flags & ER1_Tx_Errors_at_warning_level:
        add("BusErr.TxWarning")
        if direction == "BUS":
            direction = "TX"

    if bus_flags & ER1_Rx_Passive_status_reached:
        add("BusErr.RxPassive")
        if direction == "BUS":
            direction = "RX"
    elif bus_flags & ER1_Rx_Errors_at_warning_level:
        add("BusErr.RxWarning")
        if direction == "BUS":
            direction = "RX"

    if not summaries:
        if (tec or rec) and all(
            tok.startswith(("TEC=", "REC=")) for tok in raw_info.split()
        ):
            summary = _("BusErr.CounterUpdate")
            detail = _("BusErr.CounterUpdateDetail")
        else:
            summary = f"{_('BusErr.Unknown')}: {raw_info}" if raw_info else _("BusErr.Unknown")
            detail = summary
    else:
        primary = summaries[0]
        if len(summaries) > 1:
            summary = f"{primary} · {summaries[1]}"
        else:
            summary = primary
        detail = "；".join(dict.fromkeys(details)) if _is_zh(summary) else "; ".join(dict.fromkeys(details))

    counters = f" [TEC={tec} REC={rec}]" if (tec or rec) else ""
    if counters and counters.strip() not in summary:
        summary = f"{summary}{counters}"
    if counters and counters.strip() not in detail:
        detail = f"{detail}{counters}"

    return CANBusDiagnostic(
        severity=severity,
        direction=direction,
        summary=summary,
        detail=detail,
        clears_tx_echo=clears_tx_echo,
        is_bus_off=is_bus_off,
        is_back_active=is_back_active,
        tec=tec,
        rec=rec,
        raw_info=raw_info,
    )


def _is_zh(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def format_tx_echo_exhausted_diag(
    last_diag: Optional[CANBusDiagnostic],
    cleared: int,
) -> CANBusDiagnostic:
    """Build diagnostic when all 255 TX echo markers were exhausted."""
    summary = _("BusErr.TxEchoReset")
    detail = _("BusErr.TxEchoResetDetail").format(cleared=cleared)
    if last_diag is not None and last_diag.summary:
        summary = f"{summary} ({last_diag.summary})"
        sep = "；" if _is_zh(detail) else "; "
        detail = f"{detail}{sep}{_('BusErr.TxEchoLastCause').format(cause=last_diag.detail)}"
    return CANBusDiagnostic(
        severity="error",
        direction="TX",
        summary=summary,
        detail=detail,
        clears_tx_echo=True,
        raw_info="TX-ECHO-RESET",
    )
