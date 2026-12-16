"""Look up a DTC without inventing a meaning when the row is missing."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Literal

from automind.models import CodeView, LicenseTier, LiveRule, Severity

DEFAULT_CSV = Path(__file__).with_name("data") / "dtcs.csv"
LicenseMode = Literal["internal", "commercial"]

_WITHHELD = "الشرح من مصدر غير مرخّص للبيع، ومخفي بهالنسخة."


class DtcDb:
    def __init__(self, path: Path | None = None, mode: LicenseMode = "internal") -> None:
        self.path = path or DEFAULT_CSV
        self.mode: LicenseMode = mode
        self._rows: dict[str, CodeView] = {}
        self._load()

    def _load(self) -> None:
        with self.path.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                code = row["code"].strip().upper()
                causes = [part.strip() for part in row["causes_ar"].split("|") if part.strip()]
                repair = row["repair_id"].strip() or None
                view = CodeView(
                    code=code,
                    title_ar=row["title_ar"].strip(),
                    explanation_ar=row["explanation_ar"].strip(),
                    severity=_severity(row["severity"]),
                    drive_advice_ar=row["drive_advice_ar"].strip(),
                    system=row["system"].strip(),
                    causes_ar=causes,
                    repair_id=repair,
                    source=row["source"].strip(),
                    license=_license(row["license"]),
                    withheld=False,
                    blocks_clear=row["blocks_clear"].strip() == "1",
                    live_rule=_rule(row["live_rule"]),
                )
                self._rows[code] = view

    def lookup(self, code: str) -> CodeView:
        found = self._rows.get(code.upper())
        if found is None:
            return CodeView(
                code=code.upper(),
                title_ar="ما في شرح موثّق",
                explanation_ar="هاد الكود مو بقاعدتنا. ما رح خمّن معناه. سجّله بالتقرير وخدّيه لفني معه الدليل.",
                severity="caution",
                drive_advice_ar="ما في نصيحة سواقة من مصدر موثّق لهاد الكود.",
                system="unknown",
                causes_ar=[],
                repair_id=None,
                source="unknown",
                license="green",
                withheld=False,
                blocks_clear=False,
                live_rule="none",
            )
        if self.mode == "commercial" and found.license == "red":
            return found.model_copy(
                update={
                    "title_ar": "كود من مصدر غير مرخّص",
                    "explanation_ar": _WITHHELD,
                    "drive_advice_ar": _WITHHELD,
                    "causes_ar": [],
                    "withheld": True,
                }
            )
        return found


def _severity(value: str) -> Severity:
    if value in ("drive", "caution", "stop"):
        return value
    raise ValueError(f"bad severity {value}")


def _license(value: str) -> LicenseTier:
    if value in ("green", "yellow", "red"):
        return value
    raise ValueError(f"bad license {value}")


def _rule(value: str) -> LiveRule:
    if value in ("none", "voltage", "charging", "misfire", "circuit", "owner"):
        return value
    raise ValueError(f"bad live rule {value}")
