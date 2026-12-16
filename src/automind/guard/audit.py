"""Append-only audit log.

Each line includes the hash of the previous line. A sidecar anchor stores the
latest hash and the line count, so cutting the tail or deleting the log while
leaving the anchor breaks verification. Editing a middle line breaks it too.
Deleting both the log and the anchor cannot be detected from this disk alone.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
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
        self.anchor_path = path.with_name(path.name + ".anchor")
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("", encoding="utf-8")

    def append(self, event: dict) -> dict:
        with self._lock:
            stored = dict(event)
            stored["ts"] = datetime.now(timezone.utc).isoformat()
            stored["prev_hash"] = self._last_hash_unlocked()
            stored["hash"] = _digest(stored)
            line = json.dumps(stored, ensure_ascii=False, sort_keys=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            rows = self._records_unlocked()
            self._write_anchor(str(stored["hash"]), len(rows))
            return stored

    def records(self) -> list[dict]:
        with self._lock:
            return self._records_unlocked()

    def last_hash(self) -> str:
        with self._lock:
            return self._last_hash_unlocked()

    def verify(self) -> tuple[bool, str]:
        with self._lock:
            if not self.path.exists():
                if self.anchor_path.exists():
                    return False, "ملف السجل ناقص والمرساة لسا موجودة"
                return True, "سلسلة التدقيق سليمة"
            prev = GENESIS
            rows = self._records_unlocked()
            for index, row in enumerate(rows):
                claimed = row.get("hash")
                body = {key: value for key, value in row.items() if key != "hash"}
                if body.get("prev_hash") != prev:
                    return False, f"السطر {index + 1}: السلسلة انقطعت"
                if _digest(body) != claimed:
                    return False, f"السطر {index + 1}: المحتوى تغيّر"
                prev = str(claimed)
            anchor = self._read_anchor()
            if not rows:
                if anchor is not None:
                    return False, "السجل فاضي والمرساة فيها أثر"
                return True, "سلسلة التدقيق سليمة"
            if anchor is None or anchor.get("hash") != prev or anchor.get("count") != len(rows):
                return False, "نهاية السجل ما بتطابق المرساة"
            return True, "سلسلة التدقيق سليمة"

    def _records_unlocked(self) -> list[dict]:
        if not self.path.exists():
            return []
        rows: list[dict] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows

    def _last_hash_unlocked(self) -> str:
        rows = self._records_unlocked()
        if not rows:
            return GENESIS
        return str(rows[-1]["hash"])

    def _write_anchor(self, last_hash: str, count: int) -> None:
        temporary = self.anchor_path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"hash": last_hash, "count": count}), encoding="utf-8")
        os.replace(temporary, self.anchor_path)

    def _read_anchor(self) -> dict | None:
        if not self.anchor_path.exists():
            return None
        try:
            loaded = json.loads(self.anchor_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"hash": "", "count": -1}
        if not isinstance(loaded, dict):
            return {"hash": "", "count": -1}
        return loaded
