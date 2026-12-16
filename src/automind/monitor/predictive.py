"""Battery voltage and misfire counters. Reading only, never a command."""

from __future__ import annotations

from automind.models import InsightView, MonitorTest


def battery_insight(
    rpm: float,
    voltage: float,
    crank_min_v: float | None,
    voltage_repeat: float | None = None,
) -> InsightView:
    notes: list[str] = []
    if voltage_repeat is not None and abs(voltage - voltage_repeat) > 0.3:
        return InsightView(
            kind="battery",
            level="bad",
            title_ar="الجهد مو مستقر",
            detail_ar=(
                f"قراءتان لوحدة التحكم: {voltage:.2f} ثم {voltage_repeat:.2f} فولت. "
                "الفرق أكبر من 0.3، فما منكتب على السيارة وهالجهد لسا ما بينحسم."
            ),
        )
    if rpm < 400:
        if voltage < 12.2:
            level = "bad"
            title = "جهد الراحة ضعيف"
            notes.append(f"جهد وحدة التحكم {voltage:.2f} فولت والسيارة واقفة. تحت حوالي 12.2 يعني تفريغ أو ضعف.")
        elif 12.4 <= voltage <= 12.7:
            level = "ok"
            title = "جهد الراحة طبيعي"
            notes.append(f"{voltage:.2f} فولت، ضمن حوالي 12.4 إلى 12.7.")
        elif voltage < 12.4:
            level = "watch"
            title = "جهد الراحة على الحد"
            notes.append(f"{voltage:.2f} فولت. أقل من 12.4 وما نزل تحت 12.2. راقب الاتجاه.")
        else:
            level = "watch"
            title = "جهد الراحة مرتفع"
            notes.append(f"{voltage:.2f} فولت والسيارة واقفة، أعلى من المعتاد.")
    elif 13.5 <= voltage <= 14.7:
        level = "ok"
        title = "الشحن طبيعي"
        notes.append(f"المحرك شغال والجهد {voltage:.2f} فولت، ضمن حوالي 13.5 إلى 14.7.")
    elif voltage < 13.5:
        level = "bad"
        title = "الشحن ضعيف"
        notes.append(f"المحرك شغال والجهد {voltage:.2f} فولت، تحت 13.5.")
    else:
        level = "bad"
        title = "الشحن مرتفع"
        notes.append(f"المحرك شغال والجهد {voltage:.2f} فولت، فوق 14.7.")
    if crank_min_v is not None and crank_min_v < 9.6:
        notes.append(
            f"أقل جهد مسجّل عند التشغيل {crank_min_v:.1f} فولت. هبوط عميق يعني بطارية ضعيفة أو سلك أو سلف يسحب زيادة. عيّنة وحدة التحكم ممكن تفوّت القاع."
        )
        if level == "ok":
            level = "watch"
    notes.append("هاد اتجاه، مو اختبار حِمل للبطارية.")
    return InsightView(kind="battery", level=level, title_ar=title, detail_ar=" ".join(notes))


def misfire_insight(tests: list[MonitorTest], pending: list[str]) -> InsightView | None:
    current = [test for test in tests if test.tid == 0x0C and test.cylinder]
    hot = [test for test in current if test.value > test.limit]
    if hot:
        names = "، ".join(f"الأسطوانة {test.cylinder} ({test.value} والحد {test.limit})" for test in hot)
        return InsightView(
            kind="misfire",
            level="bad",
            title_ar="عداد الاختلال فوق الحد",
            detail_ar=f"الدورة الحالية فوق الحد: {names}. إذا اللمبة لسا ما انثبتت، هاد ارتفاع قبل الكود.",
        )
    climbing = [test for test in tests if test.tid == 0x0B and test.cylinder and test.value >= 20]
    pending_misfire = [code for code in pending if code.startswith("P030")]
    if climbing or pending_misfire:
        detail = "في اختلال معلّق أو متوسط آخر الدورات مرتفع، قبل ما ينخزّن كود مثبت."
        if climbing:
            detail += " " + "، ".join(f"الأسطوانة {test.cylinder}: متوسط {test.value}" for test in climbing)
        return InsightView(kind="misfire", level="watch", title_ar="اختلال تحت المراقبة", detail_ar=detail)
    if current:
        return InsightView(
            kind="misfire",
            level="ok",
            title_ar="عدادات الاختلال هادية",
            detail_ar="الدورة الحالية تحت الحد بالأسطوانات اللي رجعها الجهاز.",
        )
    return None


def _current_cycle(tests: list[MonitorTest], code: str) -> list[MonitorTest]:
    if code == "P0300":
        return [test for test in tests if test.tid == 0x0C]
    if len(code) == 5 and code.startswith("P030") and code[4].isdigit() and code[4] != "0":
        cylinder = int(code[4])
        return [test for test in tests if test.tid == 0x0C and test.cylinder == cylinder]
    return []


def cylinder_hot(tests: list[MonitorTest], code: str) -> bool:
    return any(test.value > test.limit for test in _current_cycle(tests, code))


def misfire_confirmed_quiet(tests: list[MonitorTest], code: str) -> bool:
    """True only when this code has a current-cycle monitor and it is inside the limit.

    An empty Mode 06 list, or a negative response turned into no rows, is not
    evidence that the misfire stopped.
    """
    current = _current_cycle(tests, code)
    return bool(current) and all(test.value <= test.limit for test in current)
