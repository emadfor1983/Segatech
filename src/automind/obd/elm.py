"""ELM327 client over a string transport.

The same client talks to a serial dongle and to the simulator. python-OBD is
GPL-2.0, so this layer is ours.
"""

from __future__ import annotations

from typing import Protocol

from automind.models import MonitorTest, PidReading, ReadinessItem
from automind.obd.codec import (
    NegativeResponse,
    decode_dtc_response,
    decode_freeze_pid,
    decode_mode01,
    decode_mode06,
    decode_readiness,
    decode_vin,
    elm_payload,
    is_no_data,
    negative_response,
)


class Transport(Protocol):
    def transact(self, command: str) -> str: ...


class GatewayDenied(Exception):
    """The car answered a protected service with NRC 0x33."""


class ElmClient:
    def __init__(self, transport: Transport) -> None:
        self.transport = transport
        self.trace: list[str] = []
        self.can = True

    def initialize(self) -> None:
        for command in ("ATZ", "ATE0", "ATL0", "ATS0", "ATH0", "ATSP0"):
            self._ask(command)
        ident = self._ask("0100")
        if "41" not in ident.upper():
            raise ConnectionError("الدونغل ما رجّع استجابة OBD على 0100")
        protocol = self._ask("ATDP")
        detected = _can_protocol(protocol)
        if detected is not None:
            self.can = detected

    def read_vin(self) -> str:
        self.trace.append("read_vin")
        raw = self._ask("0902")
        if is_no_data(raw):
            raise ValueError("ما في رقم هيكل")
        return decode_vin(raw)

    def read_dtcs(self, mode: int) -> list[str] | None:
        """Codes from one mode. None means the reply was not a DTC list.

        `NO DATA`, a negative response, or a frame we cannot parse is not the
        same as a car that stored nothing.
        """
        label = {0x03: "read_dtcs:stored", 0x07: "read_dtcs:pending", 0x0A: "read_dtcs:permanent"}[mode]
        self.trace.append(label)
        raw = self._ask(f"{mode:02X}")
        if is_no_data(raw):
            return None
        try:
            payload = elm_payload(raw)
        except ValueError:
            return None
        denied = negative_response(payload)
        if denied and denied[1] == 0x33:
            raise GatewayDenied()
        if denied:
            return None
        try:
            return decode_dtc_response(payload, mode, can=self.can)
        except ValueError:
            return None

    def read_pid(self, pid: int) -> PidReading | None:
        self.trace.append(f"read_pid:0x{pid:02X}")
        raw = self._ask(f"01{pid:02X}")
        if is_no_data(raw):
            return None
        try:
            return decode_mode01(pid, elm_payload(raw).hex())
        except (ValueError, NegativeResponse):
            return None

    def read_readiness(self) -> tuple[bool, int, list[ReadinessItem]] | None:
        self.trace.append("read_readiness")
        raw = self._ask("0101")
        if is_no_data(raw):
            return None
        try:
            return decode_readiness(elm_payload(raw).hex())
        except (ValueError, NegativeResponse):
            return None

    def read_freeze_pid(self, pid: int) -> float | None:
        self.trace.append(f"read_freeze:0x{pid:02X}")
        raw = self._ask(f"02{pid:02X}00")
        if is_no_data(raw):
            return None
        try:
            return decode_freeze_pid(pid, elm_payload(raw).hex())
        except (ValueError, NegativeResponse):
            return None

    def read_mode06(self) -> list[MonitorTest]:
        self.trace.append("read_mode06")
        raw = self._ask("06")
        if is_no_data(raw):
            return []
        try:
            return decode_mode06(elm_payload(raw).hex())
        except NegativeResponse as exc:
            if exc.security_denied:
                raise GatewayDenied() from exc
            return []
        except ValueError:
            return []

    def probe_gateway(self) -> tuple[str, int | None]:
        """Read a manufacturer DID. NRC 0x33 means a secure gateway is in the way.

        Any other answer, including 'request out of range', means the ECU
        itself replied, so this probe did not see a gateway.
        """
        self.trace.append("probe_gateway")
        raw = self._ask("22F190")
        try:
            payload = elm_payload(raw)
        except ValueError:
            return "unknown", None
        denied = negative_response(payload)
        if denied is None:
            return "open", None
        _service, nrc = denied
        if nrc == 0x33:
            return "present", 0x33
        return "open", nrc

    def clear_dtcs(self) -> None:
        self.trace.append("clear_dtcs")
        raw = self._ask("04")
        payload = elm_payload(raw)
        denied = negative_response(payload)
        if denied and denied[1] == 0x33:
            raise GatewayDenied()
        if 0x44 not in payload:
            raise RuntimeError(f"clear was not acknowledged: {raw}")

    def _ask(self, command: str) -> str:
        return self.transport.transact(command)


def _can_protocol(reply: str) -> bool | None:
    """True for CAN, False for a named older protocol, None when the reply is useless.

    A `?` or a timeout must not flip a CAN car onto the classic 6-byte layout.
    """
    text = reply.upper()
    if "CAN" in text:
        return True
    if any(name in text for name in ("J1850", "ISO 9141", "ISO 14230", "KWP")):
        return False
    return None
