"""A workshop report that names a part number only when one is on file.

This prototype has no parts catalog, so the part number is always unknown.
"""

from __future__ import annotations

from automind.models import ReportView, ScanView, VerificationView

_FOOTER = (
    "ما في تجاوز إيموبلايزر ولا برمجة مفاتيح ولا تعديل عداد ولا تجاوز حماية. "
    "الإيرباغ والجهد العالي وخط البنزين للورشة. "
    "رقم القطعة ما بينحط إلا من كتالوج موثّق."
)


def build_report(
    scan: ScanView,
    symptom: str,
    verifications: list[VerificationView],
) -> ReportView:
    codes = [_code_line(item.title_ar, item.code, item.severity) for item in scan.stored]
    codes += [f"معلّق {item.code}: {item.title_ar}" for item in scan.pending if item.code not in {c.code for c in scan.stored}]
    codes += [f"دائم {item.code}: {item.title_ar}" for item in scan.permanent]
    if not codes:
        codes = ["ما في أكواد مخزّنة ولا معلّقة ولا دائمة بهاالقراءة."]

    freeze = []
    for frame in scan.freeze:
        bits = "، ".join(f"{name} {value:g}" for name, value in frame.values.items())
        freeze.append(f"{frame.code}: {bits}" if bits else f"{frame.code}: ما في لقطة")
    if not freeze:
        freeze = ["ما في لقطة تجمد."]

    measurements = [f"{pid.name_ar}: {pid.value:g} {pid.unit}" for pid in scan.pids]
    mode06 = [f"{test.name_ar}: {test.value} / حد {test.limit}" for test in scan.mode06] or ["ما في فحوصات Mode 06 بهاالقراءة."]

    ruled: list[str] = []
    suspected: list[str] = []
    for item in scan.stored:
        cheapest = item.causes_ar[0] if item.causes_ar else "السبب غير معروف"
        suspected.append(f"{item.code}: أول احتمال {cheapest}. رقم القطعة غير معروف.")
        if len(item.causes_ar) > 1:
            ruled.append(f"{item.code}: لسا ما استبعدنا " + "، ".join(item.causes_ar[1:]))
    for verification in verifications:
        if verification.status == "failed":
            ruled.append(f"{verification.repair_id}: الخطوة الرخيصة ما أصلحت. {verification.detail_ar}")
        elif verification.status == "provisional":
            ruled.append(f"{verification.repair_id}: تحقق أولي بس. {verification.detail_ar}")
        elif verification.status == "passed":
            ruled.append(f"{verification.repair_id}: القراءة بعد الإصلاح اتغيرت بالاتجاه الصح. {verification.detail_ar}")
    if not suspected:
        suspected = ["ما في قطعة مشتبهة من هالقراءة."]
    if not ruled:
        ruled = ["ما في شي انستبعد بعد. القائمة مرتبة بالأرخص أولاً ومو حكم."]

    if any(item.kind == "refer_workshop" for item in scan.actions):
        difficulty = "تحتاج فني"
    elif any(item.kind == "guided_repair" for item in scan.actions):
        difficulty = "خطوة رخيصة أولاً، وبعدها فني إذا رجعت"
    else:
        difficulty = "قراءة فقط"

    notes = list(scan.warnings_ar)
    if scan.gateway.state == "present":
        notes.append(scan.gateway.detail_ar)
    symptom_text = symptom.strip() or "ما انكتب عرض."

    return ReportView(
        title_ar="تقرير تسليم للورشة",
        vin=scan.vin,
        symptom_ar=symptom_text,
        codes_ar=codes,
        freeze_ar=freeze,
        measurements_ar=measurements,
        mode06_ar=mode06,
        ruled_out_ar=ruled,
        suspected_ar=suspected,
        part_number_ar="غير معروف",
        difficulty_ar=difficulty,
        notes_ar=notes,
        footer_ar=_FOOTER,
    )


def _code_line(title: str, code: str, severity: str) -> str:
    label = {"drive": "السواقة ممكنة", "caution": "بحذر", "stop": "وقف"}[severity]
    return f"{code}: {title} ({label})"
