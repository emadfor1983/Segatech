"""Serial ELM327 / STN transport. pyserial is optional so the simulator runs without it."""

from __future__ import annotations

try:
    import serial
except ImportError:  # optional extra: automind[serial]
    serial = None


class SerialTransport:
    def __init__(self, port: str, baud: int = 38400, timeout: float = 2.0) -> None:
        if serial is None:
            raise RuntimeError("للدونغل الحقيقي ثبّت pyserial: pip install 'automind[serial]'")
        self._ser = serial.Serial(port, baudrate=baud, timeout=timeout)

    def transact(self, command: str) -> str:
        self._ser.reset_input_buffer()
        self._ser.write(f"{command}\r".encode("ascii"))
        chars: list[str] = []
        while True:
            raw = self._ser.read(1)
            if not raw:
                break
            chars.append(raw.decode("ascii", errors="ignore"))
            if raw == b">":
                break
        text = "".join(chars)
        if ">" not in text:
            raise TimeoutError("رد الدونغل انقطع قبل نهاية الرسالة")
        return text

    def close(self) -> None:
        self._ser.close()
