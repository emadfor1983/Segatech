"""Append-only audit log.

Each line includes the hash of the previous line. Editing or deleting a line
breaks verification. This is tamper-evident on disk, not a hardware seal.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

GENESIS = "GENESIS"


def _canonical(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(event: dict) -> str:
    return hashlib.sha256(_canonical(event).encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("", encoding="utf-8")

    def append(self, event: dict) -> dict:
        stored = dict(event)
        stored["ts"] = datetime.now(timezone.utc).isoformat()
        stored["prev_hash"] = self.last_hash()
        stored["hash"] = _digest(stored)
        line = json.dumps(stored, ensure_ascii=False, sort_keys=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return stored

    def records(self) -> list[dict]:
        if not self.path.exists():
            return []
        rows: list[dict] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows

    def last_hash(self) -> str:
        rows = self.records()
        if not rows:
            return GENESIS
        return str(rows[-1]["hash"])

    def verify(self) -> tuple[bool, str]:
        prev = GENESIS
        for index, row in enumerate(self.records()):
            claimed = row.get("hash")
            body = {key: value for key, value in row.items() if key != "hash"}
            if body.get("prev_hash") != prev:
                return False, f"السطر {index + 1}: السلسلة انقطعت"
            if _digest(body) != claimed:
                return False, f"السطر {index + 1}: المحتوى تغيّر"
            prev = str(claimed)
        return True, "سلسلة التدقيق سليمة"
