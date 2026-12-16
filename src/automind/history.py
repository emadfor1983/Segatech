"""One JSON file per VIN. This is the vehicle history, separate from the audit log."""

from __future__ import annotations

import json
from pathlib import Path


def append_scan(data_dir: Path, vin: str, payload: dict) -> None:
    safe = "".join(char for char in vin if char.isalnum()) or "unknown"
    path = data_dir / "vehicles" / f"{safe}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    if path.exists():
        rows = json.loads(path.read_text(encoding="utf-8"))
    rows.append(payload)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
