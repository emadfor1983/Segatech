"""One JSON file per VIN. This is the vehicle history, separate from the audit log."""

from __future__ import annotations

import json
import os
from pathlib import Path


def append_scan(data_dir: Path, vin: str, payload: dict) -> None:
    safe = "".join(char for char in vin if char.isalnum()) or "unknown"
    path = data_dir / "vehicles" / f"{safe}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = _read_rows(path)
    rows.append(payload)
    _write_rows(path, rows)


def _read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        broken = path.with_suffix(".bad")
        path.replace(broken)
        return []
    if not isinstance(loaded, list):
        path.replace(path.with_suffix(".bad"))
        return []
    return loaded


def _write_rows(path: Path, rows: list[dict]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)
