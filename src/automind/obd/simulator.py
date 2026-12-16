"""A scripted car that speaks the same ELM327 strings as a dongle."""

from __future__ import annotations

from dataclasses import dataclass, field

from automind.obd.codec import (
    encode_dtc_response,
    encode_freeze,
    encode_mode01,
    encode_mode06,
    encode_readiness,
    encode_vin,
)


@dataclass
class Ecu:
    vin: str
    powertrain: str = "ice"
    stored: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    permanent: list[str] = field(default_factory=list)
    rpm: float = 0
    speed_kmh: float = 0
    coolant_c: float = 88
    iat_c: float = 32
    throttle_pct: float = 0
    load_pct: float = 18
    fuel_pct: float = 55
    voltage_v: float = 12.6
    voltage_unstable: bool = False
    crank_min_v: float | None = 10.8
    mode06: list[tuple[int, int, int, int]] = field(default_factory=list)
    gateway: bool = False
    monitors_incomplete: set[str] = field(default_factory=set)
    active_faults: list[str] = field(default_factory=list)
    freeze: dict[str, dict[int, float]] = field(default_factory=dict)
    # repair id -> fault codes that leave pending/active when the repair works.
    # An empty list means the repair was tried and the fault stayed.
    repair_fixes: dict[str, list[str]] = field(default_factory=dict)
    codes_return_after_clear: list[str] = field(default_factory=list)
    voltage_reads: int = 0

    @property
    def mil(self) -> bool:
        return bool(self.stored or self.permanent)

    def voltage(self) -> float:
        self.voltage_reads += 1
        if self.voltage_unstable and self.voltage_reads % 2 == 0:
            return round(self.voltage_v - 0.9, 2)
        return self.voltage_v

    def pending_now(self) -> list[str]:
        seen: list[str] = []
        for code in [*self.pending, *self.active_faults]:
            if code not in seen:
                seen.append(code)
        return seen

    def pid_value(self, pid: int) -> float:
        values = {
            0x04: self.load_pct,
            0x05: self.coolant_c,
            0x0C: self.rpm,
            0x0D: self.speed_kmh,
            0x0F: self.iat_c,
            0x11: self.throttle_pct,
            0x2F: self.fuel_pct,
            0x42: self.voltage(),
        }
        if pid not in values:
            raise KeyError(pid)
        return values[pid]

    def apply_repair(self, repair_id: str) -> None:
        if repair_id not in self.repair_fixes:
            return
        fixed = set(self.repair_fixes[repair_id])
        if not fixed:
            return
        self.active_faults = [code for code in self.active_faults if code not in fixed]
        self.pending = [code for code in self.pending if code not in fixed]
        if repair_id == "battery_terminals":
            self.voltage_v = 12.6 if self.rpm < 400 else 14.1
            self.voltage_unstable = False
            self.crank_min_v = 10.8

    def clear(self) -> None:
        self.stored = list(self.codes_return_after_clear)
        self.pending = []
        self.monitors_incomplete.add("أبخرة الوقود")


class SimTransport:
    """ELM327 front end. Reads stay available on a gateway car; Mode 04 does not."""

    def __init__(self, ecu: Ecu) -> None:
        self.ecu = ecu
        self.fail_stored_after_clear = False
        self._saw_clear = False

    def transact(self, command: str) -> str:
        cmd = command.strip().upper().replace(" ", "")
        if cmd == "ATDP":
            return "ISO 15765-4 (CAN 11/500)"
        if cmd.startswith("AT"):
            return "ELM327 v1.5" if cmd == "ATZ" else "OK"
        if cmd == "0100":
            return "4100FFFFFFFF"
        if cmd == "0101":
            complete = {name: name not in self.ecu.monitors_incomplete for name in (
                "الاختلال",
                "نظام الوقود",
                "المكوّنات",
                "الحفاز",
                "الحفاز المسخّن",
                "أبخرة الوقود",
                "الهواء الثانوي",
                "المكيّف",
                "حساس الأكسجين",
                "سخان الأكسجين",
                "EGR",
            )}
            return encode_readiness(self.ecu.mil, len(self.ecu.stored), complete)
        if cmd.startswith("01") and len(cmd) == 4:
            pid = int(cmd[2:], 16)
            return encode_mode01(pid, self.ecu.pid_value(pid))
        if cmd == "03":
            if self.fail_stored_after_clear and self._saw_clear:
                return "NO DATA"
            return encode_dtc_response(0x03, self.ecu.stored)
        if cmd == "07":
            return encode_dtc_response(0x07, self.ecu.pending_now())
        if cmd == "0A":
            return encode_dtc_response(0x0A, self.ecu.permanent)
        if cmd.startswith("02") and cmd.endswith("00") and len(cmd) == 6:
            pid = int(cmd[2:4], 16)
            return encode_freeze(pid, self._freeze_value(pid))
        if cmd == "06":
            return encode_mode06(self.ecu.mode06)
        if cmd == "0902":
            return encode_vin(self.ecu.vin)
        if cmd == "22F190":
            if self.ecu.gateway:
                return "7F2233"
            return "7F2231"
        if cmd == "04":
            if self.ecu.gateway:
                return "7F0433"
            self.ecu.clear()
            self._saw_clear = True
            return "44"
        return "?"

    def _freeze_value(self, pid: int) -> float:
        for frame in self.ecu.freeze.values():
            if pid in frame:
                return frame[pid]
        if pid == 0x42:
            return self.ecu.voltage_v
        return self.ecu.pid_value(pid)

    def apply_repair(self, repair_id: str) -> None:
        self.ecu.apply_repair(repair_id)


def _base(**overrides: object) -> Ecu:
    ecu = Ecu(vin="WDB12345678901234", rpm=0, speed_kmh=0, voltage_v=12.6, coolant_c=40)
    for key, value in overrides.items():
        setattr(ecu, key, value)
    return ecu


def load_scenario(name: str) -> Ecu:
    builders = {
        "healthy": _healthy,
        "evap_cap": _evap,
        "weak_battery": _weak_battery,
        "battery_unfixed": _battery_unfixed,
        "voltage_unstable": _voltage_unstable,
        "misfire_trend": _misfire_trend,
        "misfire_fixed": _misfire_fixed,
        "gateway_fca": _gateway,
        "airbag": _airbag,
        "fan_fuse": _fan_fuse,
        "fan_fuse_repeat": _fan_fuse_repeat,
        "hybrid": _hybrid,
        "moving": _moving,
        "o2_connector": _o2,
    }
    try:
        return builders[name]()
    except KeyError as exc:
        known = ", ".join(builders)
        raise KeyError(f"سيناريو غير معروف: {name}. المتاح: {known}") from exc


def scenario_names() -> list[str]:
    return [
        "healthy",
        "evap_cap",
        "weak_battery",
        "battery_unfixed",
        "voltage_unstable",
        "misfire_trend",
        "misfire_fixed",
        "gateway_fca",
        "airbag",
        "fan_fuse",
        "fan_fuse_repeat",
        "hybrid",
        "moving",
        "o2_connector",
    ]


def _healthy() -> Ecu:
    return _base(vin="KMHCT41DA1U000001")


def _evap() -> Ecu:
    ecu = _base(vin="LBEYFAAB1SX000155", fuel_pct=62)
    ecu.stored = ["P0455", "P0457"]
    ecu.pending = ["P0455"]
    ecu.active_faults = ["P0455"]
    ecu.monitors_incomplete.add("أبخرة الوقود")
    ecu.freeze = {"P0455": {0x0C: 740, 0x0D: 38, 0x05: 86, 0x04: 28}}
    ecu.repair_fixes = {"evap_cap": ["P0455", "P0457", "P0440", "P0442", "P0456"]}
    return ecu


def _weak_battery() -> Ecu:
    ecu = _base(vin="KNAE3512A1U000562", voltage_v=11.8, crank_min_v=8.4)
    ecu.stored = ["P0562"]
    ecu.pending = ["P0562"]
    ecu.active_faults = ["P0562"]
    ecu.repair_fixes = {"battery_terminals": ["P0562"]}
    return ecu


def _battery_unfixed() -> Ecu:
    ecu = _weak_battery()
    ecu.repair_fixes = {"battery_terminals": []}
    return ecu


def _voltage_unstable() -> Ecu:
    ecu = _evap()
    ecu.voltage_unstable = True
    ecu.voltage_v = 12.6
    return ecu


def _misfire_trend() -> Ecu:
    ecu = _base(vin="LGWEF4A51RF000302", rpm=900, voltage_v=14.1, coolant_c=90)
    ecu.pending = ["P0302"]
    ecu.mode06 = [
        (0xA2, 0x0B, 1, 100),
        (0xA2, 0x0C, 0, 20),
        (0xA3, 0x0B, 40, 100),
        (0xA3, 0x0C, 25, 20),
    ]
    return ecu


def _misfire_fixed() -> Ecu:
    ecu = _base(vin="LGWEF4A51RF000301")
    ecu.stored = ["P0301"]
    ecu.mode06 = [
        (0xA2, 0x0B, 0, 100),
        (0xA2, 0x0C, 0, 20),
    ]
    ecu.freeze = {"P0301": {0x0C: 1800, 0x0D: 70, 0x05: 92, 0x04: 40}}
    return ecu


def _gateway() -> Ecu:
    ecu = _base(vin="1C4RJFBG1FC000033")
    ecu.stored = ["P0420"]
    ecu.gateway = True
    ecu.freeze = {"P0420": {0x0C: 1600, 0x0D: 55, 0x05: 90, 0x04: 34}}
    return ecu


def _airbag() -> Ecu:
    ecu = _base(vin="KMHAB41B1HU000100")
    ecu.stored = ["B1001"]
    return ecu


def _fan_fuse() -> Ecu:
    ecu = _base(vin="L6T7854S1SD000691", coolant_c=92)
    ecu.stored = ["P0691"]
    ecu.pending = ["P0691"]
    ecu.active_faults = ["P0691"]
    ecu.repair_fixes = {"fuse": ["P0691"]}
    return ecu


def _fan_fuse_repeat() -> Ecu:
    ecu = _fan_fuse()
    ecu.vin = "L6T7854S1SD000692"
    ecu.repair_fixes = {"fuse": []}
    return ecu


def _hybrid() -> Ecu:
    return _base(vin="LGXCE4CB1S2000001", powertrain="hybrid")


def _moving() -> Ecu:
    ecu = _evap()
    ecu.vin = "LBEYFAAB1SX000038"
    ecu.speed_kmh = 38
    ecu.rpm = 1800
    ecu.voltage_v = 14.1
    return ecu


def _o2() -> Ecu:
    ecu = _base(vin="KMHCT41DA1U000135")
    ecu.stored = ["P0135"]
    ecu.pending = ["P0135"]
    ecu.active_faults = ["P0135"]
    ecu.repair_fixes = {"connector": ["P0135"]}
    return ecu
