"""SAE J1979 encode and decode for the ELM327 profile this app speaks.

Responses are headers-off and space-insensitive. Mode 01 PIDs use the
standard formulas. Mode 06 is the compact record this prototype round-trips:
`46 MID TID value_hi value_lo limit_hi limit_lo`.
"""

from __future__ import annotations

import re

from automind.models import MonitorTest, PidReading, ReadinessItem

_SYSTEM = "PCBU"

PID_NAMES: dict[int, tuple[str, str]] = {
    0x04: ("حمل المحرك", "%"),
    0x05: ("حرارة المبرد", "°C"),
    0x0C: ("دورات المحرك", "rpm"),
    0x0D: ("السرعة", "km/h"),
    0x0F: ("حرارة الهواء", "°C"),
    0x11: ("فتحة الخانق", "%"),
    0x2F: ("مستوى الوقود", "%"),
    0x42: ("جهد وحدة التحكم", "V"),
}

CORE_PIDS = (0x0C, 0x0D, 0x05, 0x42, 0x04, 0x11, 0x0F, 0x2F)

MONITOR_BITS = (
    "الحفاز",
    "الحفاز المسخّن",
    "أبخرة الوقود",
    "الهواء الثانوي",
    "المكيّف",
    "حساس الأكسجين",
    "سخان الأكسجين",
    "EGR",
)

MISFIRE_MIDS = {0xA2 + offset: offset + 1 for offset in range(8)}
MISFIRE_TIDS = {0x0B: "متوسط اختلال آخر 10 دورات", 0x0C: "اختلال الدورة الحالية"}


def is_no_data(response: str) -> bool:
    text = response.upper().replace("SEARCHING...", "")
    text = text.replace(">", " ").replace("\r", " ").replace("\n", " ")
    compact = " ".join(text.split())
    return compact in {"", "NO DATA", "?"}


def clean_elm(response: str) -> str:
    text = response.upper()
    text = text.replace("SEARCHING...", "")
    text = text.replace(">", "")
    text = text.replace("NO DATA", "")
    return re.sub(r"[^0-9A-F]", "", text)


def parse_hex(response: str) -> bytes:
    text = clean_elm(response)
    if len(text) % 2:
        raise ValueError(f"odd hex length: {response!r}")
    if not text:
        raise ValueError("empty OBD response")
    return bytes.fromhex(text)


def elm_payload(response: str) -> bytes:
    """Bytes of an ELM reply, without a CAN length line or `0:` segment indexes.

    Those digits are not ECU data. Leaving them in shifts DTC and Mode 06 bytes.
    """
    if is_no_data(response):
        raise ValueError("empty OBD response")
    kept: list[str] = []
    for raw_line in response.replace("\r", "\n").split("\n"):
        line = raw_line.strip().upper()
        if not line or line == ">" or "SEARCHING" in line:
            continue
        if ":" in line:
            line = line.split(":", 1)[1]
        hexpart = re.sub(r"[^0-9A-F]", "", line)
        # ELM prints the ISO-TP length as its own 3-digit line. A real reply is 2 or 4+ digits.
        if len(hexpart) == 3:
            continue
        if hexpart:
            kept.append(hexpart)
    text = "".join(kept)
    if len(text) % 2 or not text:
        raise ValueError(f"unreadable OBD response: {response!r}")
    return bytes.fromhex(text)


def negative_response(payload: bytes) -> tuple[int, int] | None:
    """Return (service, nrc) when the ECU sent a 7F negative response."""
    for index in range(len(payload) - 2):
        if payload[index] == 0x7F:
            return payload[index + 1], payload[index + 2]
    return None


def encode_dtc(code: str) -> bytes:
    if len(code) != 5 or code[0] not in _SYSTEM:
        raise ValueError(f"not a DTC: {code}")
    system = _SYSTEM.index(code[0])
    second = int(code[1])
    if second > 3:
        raise ValueError(f"second DTC digit out of range: {code}")
    first = (system << 6) | (second << 4) | int(code[2], 16)
    second_byte = (int(code[3], 16) << 4) | int(code[4], 16)
    return bytes((first, second_byte))


def decode_dtc(pair: bytes) -> str | None:
    if len(pair) != 2 or pair == b"\x00\x00":
        return None
    first, second = pair
    system = _SYSTEM[first >> 6]
    digit2 = (first >> 4) & 0x03
    digit3 = first & 0x0F
    digit4 = (second >> 4) & 0x0F
    digit5 = second & 0x0F
    return f"{system}{digit2}{digit3:X}{digit4:X}{digit5:X}"


def encode_dtc_response(mode: int, codes: list[str], *, can: bool = True) -> str:
    """CAN replies put a DTC count after the service byte. Older protocols use 6-byte groups."""
    body = bytearray((0x40 + mode,))
    if can:
        body.append(len(codes))
        for code in codes:
            body += encode_dtc(code)
    else:
        for code in codes:
            body += encode_dtc(code)
        data_len = len(body) - 1
        body += b"\x00" * ((-data_len) % 6)
    return body.hex().upper()


def decode_dtc_response(payload: bytes, mode: int, *, can: bool = True) -> list[str]:
    """Split a reply into one frame per module, then decode that frame.

    On CAN the byte after 0x43/0x47/0x4A is the DTC count, not the first code.
    A second module starts a new frame instead of being read as more code bytes.
    """
    service = 0x40 + mode
    codes: list[str] = []
    index = 0
    found = False
    while index < len(payload):
        if payload[index] != service:
            index += 1
            continue
        found = True
        index += 1
        if can:
            if index >= len(payload):
                break
            count = payload[index]
            index += 1
            for _ in range(count):
                if index + 2 > len(payload):
                    break
                code = decode_dtc(payload[index : index + 2])
                index += 2
                if code:
                    codes.append(code)
        else:
            data = payload[index : index + 6]
            index += len(data)
            for pair_at in range(0, len(data) - 1, 2):
                code = decode_dtc(data[pair_at : pair_at + 2])
                if code:
                    codes.append(code)
    if not found:
        raise ValueError(f"mode {mode:02X} response missing")
    return codes


def encode_pid_value(pid: int, value: float) -> bytes:
    if pid in (0x04, 0x11, 0x2F):
        raw = round(max(0.0, min(100.0, value)) * 255 / 100)
        return bytes((raw,))
    if pid in (0x05, 0x0F):
        return bytes((round(value + 40),))
    if pid == 0x0C:
        raw = round(value * 4)
        return bytes(((raw >> 8) & 0xFF, raw & 0xFF))
    if pid == 0x0D:
        return bytes((round(value),))
    if pid == 0x42:
        raw = round(value * 1000)
        return bytes(((raw >> 8) & 0xFF, raw & 0xFF))
    raise ValueError(f"unsupported pid {pid:02X}")


def decode_pid_bytes(pid: int, data: bytes) -> float:
    if pid in (0x04, 0x11, 0x2F):
        return round(data[0] * 100 / 255, 1)
    if pid in (0x05, 0x0F):
        return float(data[0] - 40)
    if pid == 0x0C:
        return ((data[0] << 8) + data[1]) / 4
    if pid == 0x0D:
        return float(data[0])
    if pid == 0x42:
        return ((data[0] << 8) + data[1]) / 1000
    raise ValueError(f"unsupported pid {pid:02X}")


def encode_mode01(pid: int, value: float) -> str:
    data = encode_pid_value(pid, value)
    return bytes((0x41, pid, *data)).hex().upper()


def decode_mode01(pid: int, response: str) -> PidReading:
    payload = parse_hex(response)
    denied = negative_response(payload)
    if denied:
        service, nrc = denied
        raise NegativeResponse(service, nrc)
    marker = bytes((0x41, pid))
    start = payload.find(marker)
    if start < 0:
        raise ValueError(f"PID {pid:02X} missing in {response!r}")
    data = payload[start + 2 :]
    name, unit = PID_NAMES[pid]
    value = decode_pid_bytes(pid, data)
    return PidReading(pid=pid, name_ar=name, value=value, unit=unit, raw_hex=data.hex().upper())


def encode_readiness(
    mil: bool,
    dtc_count: int,
    complete: dict[str, bool],
) -> str:
    """Spark-ignition PID 01. `complete` uses the Arabic monitor names."""
    spark_supported = 0b0000_0111
    spark_incomplete = 0
    if not complete.get("الاختلال", True):
        spark_incomplete |= 0b0001_0000
    if not complete.get("نظام الوقود", True):
        spark_incomplete |= 0b0010_0000
    if not complete.get("المكوّنات", True):
        spark_incomplete |= 0b0100_0000
    byte_b = spark_supported | 0b0000_1000 | spark_incomplete

    supported = 0
    incomplete = 0
    for bit, name in enumerate(MONITOR_BITS):
        supported |= 1 << bit
        if not complete.get(name, True):
            incomplete |= 1 << bit
    byte_a = ((1 if mil else 0) << 7) | (dtc_count & 0x7F)
    return bytes((0x41, 0x01, byte_a, byte_b, supported, incomplete)).hex().upper()


def decode_readiness(response: str) -> tuple[bool, int, list[ReadinessItem]]:
    payload = parse_hex(response)
    marker = payload.find(bytes((0x41, 0x01)))
    if marker < 0:
        raise ValueError("readiness PID missing")
    data = payload[marker + 2 :]
    mil = bool(data[0] & 0x80)
    count = data[0] & 0x7F
    items = [
        ReadinessItem(name_ar="الاختلال", supported=bool(data[1] & 0x01), complete=not bool(data[1] & 0x10)),
        ReadinessItem(name_ar="نظام الوقود", supported=bool(data[1] & 0x02), complete=not bool(data[1] & 0x20)),
        ReadinessItem(name_ar="المكوّنات", supported=bool(data[1] & 0x04), complete=not bool(data[1] & 0x40)),
    ]
    for bit, name in enumerate(MONITOR_BITS):
        items.append(
            ReadinessItem(
                name_ar=name,
                supported=bool(data[2] & (1 << bit)),
                complete=not bool(data[3] & (1 << bit)),
            )
        )
    return mil, count, items


def encode_mode06(tests: list[tuple[int, int, int, int]]) -> str:
    """ISO 15765 Mode 06: one 0x46, then 9-byte tests.

    MID, TID, unit/scaling, test value, minimum, maximum. The limit we keep
    is the maximum. UASID 0x01 is raw unsigned.
    """
    body = bytearray((0x46,))
    for mid, tid, value, limit in tests:
        body += bytes(
            (
                mid,
                tid,
                0x01,
                (value >> 8) & 0xFF,
                value & 0xFF,
                0x00,
                0x00,
                (limit >> 8) & 0xFF,
                limit & 0xFF,
            )
        )
    return body.hex().upper()


def _monitor_test(mid: int, tid: int, value: int, limit: int) -> MonitorTest:
    cylinder = MISFIRE_MIDS.get(mid)
    tid_name = MISFIRE_TIDS.get(tid, f"TID {tid:02X}")
    if cylinder:
        name = f"الأسطوانة {cylinder}: {tid_name}"
    else:
        name = f"MID {mid:02X} {tid_name}"
    return MonitorTest(mid=mid, tid=tid, value=value, limit=limit, cylinder=cylinder, name_ar=name)


def decode_mode06(response: str) -> list[MonitorTest]:
    payload = parse_hex(response)
    denied = negative_response(payload)
    if denied:
        service, nrc = denied
        raise NegativeResponse(service, nrc)
    if not payload or payload[0] != 0x46:
        return []
    data = payload[1:]
    if not data or len(data) % 9 != 0:
        return []
    tests: list[MonitorTest] = []
    for index in range(0, len(data), 9):
        mid = data[index]
        tid = data[index + 1]
        value = (data[index + 3] << 8) | data[index + 4]
        limit = (data[index + 7] << 8) | data[index + 8]
        tests.append(_monitor_test(mid, tid, value, limit))
    return tests


def encode_vin(vin: str) -> str:
    if len(vin) != 17:
        raise ValueError("VIN must be 17 characters")
    return bytes((0x49, 0x02, 0x01, *vin.encode("ascii"))).hex().upper()


def decode_vin(response: str) -> str:
    """Accept a reassembled VIN, repeated `49 02` frames, and ELM CAN `0:` lines.

    The line index in `0:` / `1:` is not a data byte. Stripping it as hex shifts the VIN.
    """
    lines = []
    for raw_line in response.replace("\r", "\n").split("\n"):
        line = raw_line.strip().upper()
        if not line or line == ">" or "SEARCHING" in line or line == "NO DATA":
            continue
        lines.append(line)
    if not lines:
        raise ValueError("VIN response missing")
    if any(re.match(r"^[0-9A-F]:", line) for line in lines):
        parts: list[bytes] = []
        for line in lines:
            if ":" not in line:
                continue
            hexpart = re.sub(r"[^0-9A-F]", "", line.split(":", 1)[1])
            if not hexpart or len(hexpart) % 2:
                continue
            parts.append(bytes.fromhex(hexpart))
        return _vin_from_pieces(parts)
    return _vin_from_pieces([parse_hex("\n".join(lines))])


def _vin_from_pieces(pieces: list[bytes]) -> str:
    blob = b"".join(pieces)
    vin_bytes = bytearray()
    index = 0
    while index + 2 < len(blob):
        if blob[index] == 0x49 and blob[index + 1] == 0x02:
            index += 3
            next_header = index
            while next_header + 1 < len(blob):
                if blob[next_header] == 0x49 and blob[next_header + 1] == 0x02:
                    break
                next_header += 1
            else:
                next_header = len(blob)
            vin_bytes += blob[index:next_header]
            index = next_header
            continue
        index += 1
    if len(vin_bytes) < 17 and pieces:
        # CAN continuation lines after the first frame have no 49 02 header.
        first = pieces[0]
        marker = first.find(bytes((0x49, 0x02)))
        if marker >= 0:
            vin_bytes = bytearray(first[marker + 3 :])
            for extra in pieces[1:]:
                vin_bytes += extra
    vin = bytes(vin_bytes[:17]).decode("ascii", errors="strict").strip("\x00")
    if len(vin) != 17:
        raise ValueError(f"short VIN: {vin!r}")
    return vin


def encode_freeze(pid: int, value: float) -> str:
    data = encode_pid_value(pid, value)
    return bytes((0x42, pid, 0x00, *data)).hex().upper()


def decode_freeze_pid(pid: int, response: str) -> float:
    payload = parse_hex(response)
    marker = bytes((0x42, pid))
    start = payload.find(marker)
    if start < 0:
        raise ValueError(f"freeze PID {pid:02X} missing")
    # frame number sits between the PID and the value
    return decode_pid_bytes(pid, payload[start + 3 :])


class NegativeResponse(Exception):
    def __init__(self, service: int, nrc: int) -> None:
        self.service = service
        self.nrc = nrc
        super().__init__(f"7F {service:02X} {nrc:02X}")

    @property
    def security_denied(self) -> bool:
        return self.nrc == 0x33
