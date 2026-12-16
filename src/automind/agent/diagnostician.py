"""Laptop diagnostic session.

The agent reads codes first, then asks for the live PIDs those codes need.
Writes go through the guard. A clear needs its own confirmation phrase.
"""

from __future__ import annotations

from pathlib import Path

from automind.guard.policy import Guard
from automind.history import append_scan
from automind.knowledge.dtc_db import DtcDb
from automind.knowledge.repairs import get_guide
from automind.models import (
    ActionView,
    ClearChallenge,
    ClearResult,
    CodeView,
    Decision,
    FreezeFrame,
    GuardContext,
    InsightView,
    Operation,
    PidReading,
    Powertrain,
    ReportView,
    ScanView,
    VerificationView,
)
from automind.monitor.predictive import battery_insight, cylinder_hot, misfire_confirmed_quiet, misfire_insight
from automind.obd.codec import PID_NAMES
from automind.obd.elm import ElmClient, GatewayDenied
from automind.obd.serial_transport import SerialTransport
from automind.obd.simulator import SimTransport, load_scenario
from automind.report.workshop import build_report

STANDING_WARNING = (
    "تحذير ثابت: سيارات الهايبرد والكهرباء، والإيرباغ، وخط البنزين، والأسلاك البرتقالية، للورشة. "
    "ما في تجاوز للإيموبلايزر، ولا برمجة مفاتيح، ولا تعديل عداد."
)

_FUEL_WORDS = (
    "ريحة بنزين",
    "ريحة البنزين",
    "ريحه بنزين",
    "ريحه البنزين",
    "تسريب بنزين",
    "تسريب البنزين",
    "تسرب بنزين",
    "تسرب البنزين",
    "خط البنزين",
    "خط الوقود",
)
_AIRBAG_WORDS = ("ايرباغ", "إيرباغ", "وسادة", "برتقالي")
_HYBRID_WORDS = ("هايبرد", "هجين")
_CHECK_ENGINE_LIGHT = ("لمبة المحرك", "لمبه المحرك", "لمبة التشيك", "لمبة الفحص")

_HINTS = (
    ("لمبة الفرامل", "bulb"),
    ("لمبة خلف", "bulb"),
    ("لمبه خلف", "bulb"),
    ("لمبة الضو", "bulb"),
    ("لمبة النور", "bulb"),
    ("فيوز", "fuse"),
    ("ريليه", "relay"),
    ("ريلي", "relay"),
    ("غطا", "evap_cap"),
    ("غطاء", "evap_cap"),
    ("أقطاب", "battery_terminals"),
    ("اقطاب", "battery_terminals"),
    ("قطب", "battery_terminals"),
    ("كونكتور", "connector"),
    ("فيشة", "connector"),
)


class VehicleLink:
    def __init__(self, transport: object, powertrain: Powertrain, crank_min_v: float | None) -> None:
        self.transport = transport
        self.client = ElmClient(transport)
        self.powertrain: Powertrain = powertrain
        self._crank_min_v = crank_min_v

    @property
    def crank_min_v(self) -> float | None:
        ecu = getattr(self.transport, "ecu", None)
        if ecu is not None:
            return ecu.crank_min_v
        return self._crank_min_v


class Diagnostician:
    def __init__(self, db: DtcDb, guard: Guard, data_dir: Path) -> None:
        self.db = db
        self.guard = guard
        self.data_dir = data_dir
        self.link: VehicleLink | None = None
        self.scenario: str | None = None
        self.symptom = ""
        self.powertrain_override: Powertrain | None = None
        self.attested: set[str] = set()
        self.verifications: list[VerificationView] = []
        self.last_scan: ScanView | None = None
        self.pending_readable = True

    def connect_scenario(self, name: str) -> None:
        ecu = load_scenario(name)
        link = VehicleLink(SimTransport(ecu), _powertrain(ecu.powertrain), ecu.crank_min_v)
        self._open(link, name)

    def connect_serial(self, port: str, baud: int = 38400) -> None:
        transport = SerialTransport(port, baud)
        link = VehicleLink(transport, "unknown", None)
        try:
            self._open(link, None)
        except Exception:
            transport.close()
            raise

    def _open(self, link: VehicleLink, scenario: str | None) -> None:
        link.client.initialize()
        self._adopt(link, scenario)

    def scan(self) -> ScanView:
        link = self._require()
        client = link.client
        client.trace.clear()
        vin = client.read_vin()
        stored_raw = client.read_dtcs(0x03)
        pending_raw = client.read_dtcs(0x07)
        permanent_raw = client.read_dtcs(0x0A)
        unread: list[str] = []
        stored_codes = stored_raw if stored_raw is not None else []
        pending_codes = pending_raw if pending_raw is not None else []
        permanent_codes = permanent_raw if permanent_raw is not None else []
        if stored_raw is None:
            unread.append("المخزّنة")
        if pending_raw is None:
            unread.append("المعلّقة")
        if permanent_raw is None:
            unread.append("الدائمة")
        self.pending_readable = pending_raw is not None
        stored = [self._known(code) for code in stored_codes]
        pending = [self._known(code) for code in pending_codes]
        permanent = [self._known(code) for code in permanent_codes]
        for code in stored_codes:
            client.trace.append(f"lookup:{code}")

        pid_list = [0x0C, 0x0D, 0x05, 0x42, 0x04]
        systems = {item.system for item in stored + pending}
        if "evap" in systems:
            pid_list.append(0x2F)
            client.trace.append("plan_pid:0x2F:evap")
        if "misfire" in systems:
            pid_list.append(0x11)
            client.trace.append("plan_pid:0x11:misfire")
        if "cooling" in systems:
            pid_list.append(0x0F)
            client.trace.append("plan_pid:0x0F:cooling")

        readings: list[PidReading] = []
        for pid in pid_list:
            reading = client.read_pid(pid)
            if reading is not None:
                readings.append(reading)
        repeated_voltage = client.read_pid(0x42)
        if repeated_voltage is not None:
            readings.append(repeated_voltage)
        freeze = self._freeze(client, stored_codes)
        readiness_result = client.read_readiness()
        readiness = [] if readiness_result is None else readiness_result[2]
        mode06 = client.read_mode06()
        gateway_state, nrc = client.probe_gateway()

        stored = [self._with_misfire_severity(item, mode06) for item in stored]
        pending = [self._with_misfire_severity(item, mode06) for item in pending]
        powertrain = self._powertrain(link)
        rpm = _pid(readings, 0x0C)
        speed = _pid(readings, 0x0D)
        volts = _voltages(readings)
        rpm_value = 0.0 if rpm is None else rpm
        speed_value = 999.0 if speed is None else speed
        voltage_value, voltage_repeat = (0.0, 0.0) if volts is None else volts
        if rpm is None or volts is None:
            insights = [
                InsightView(
                    kind="battery",
                    level="watch",
                    title_ar="قراءة الجهد أو الدورات ناقصة",
                    detail_ar="ما رجع جهد وحدة التحكم أو دوران المحرك. ما بنحكم على البطارية من رقم ناقص.",
                )
            ]
        else:
            insights = [
                battery_insight(rpm_value, voltage_value, link.crank_min_v, voltage_repeat),
            ]
        misfire = misfire_insight(mode06, [item.code for item in pending])
        if misfire:
            insights.append(misfire)
        if pending:
            insights.append(
                InsightView(
                    kind="pending",
                    level="watch",
                    title_ar="أكواد معلّقة",
                    detail_ar="في أكواد معلّقة لسا ما انثبتت: " + "، ".join(item.code for item in pending),
                )
            )

        warnings = self._warnings(stored + pending, powertrain)
        if unread:
            warnings.insert(0, "قراءة الأكواد ما اكتملت: " + "، ".join(unread) + ". ما بنقول إن السيارة نظيفة.")
        actions = self._actions(stored, pending, permanent, powertrain, insights)
        if unread:
            actions = [item for item in actions if item.title_ar != "القراءة نظيفة"]
            actions.insert(
                0,
                ActionView(
                    kind="explain",
                    title_ar="القراءة ناقصة",
                    detail_ar="في قائمة أكواد ما رجع جوابها. المسح متوقف لين ما تنقرأ.",
                ),
            )
        gateway = _gateway_view(gateway_state, nrc)
        blockers, ready = self._clear_view(
            stored,
            pending,
            mode06,
            gateway_state,
            speed_value,
            voltage_value,
            voltage_repeat,
            rpm_value,
            vin,
        )
        if unread or rpm is None or volts is None:
            ready = False
            if unread:
                blockers = ["قراءة الأكواد ما اكتملت، فالمسح متوقف", *blockers]
            if rpm is None or volts is None:
                blockers = ["الجهد أو الدورات ما انقرت، فالمسح متوقف", *blockers]
        scan = ScanView(
            vin=vin,
            powertrain=powertrain,
            mil=bool(stored or permanent),
            stored=stored,
            pending=pending,
            permanent=permanent,
            freeze=freeze,
            pids=readings,
            readiness=readiness,
            mode06=mode06,
            gateway=gateway,
            insights=insights,
            actions=actions,
            tool_trace=list(client.trace),
            warnings_ar=warnings,
            standing_warning_ar=STANDING_WARNING,
            clear_ready=ready,
            clear_blockers_ar=blockers,
        )
        self.last_scan = scan
        append_scan(
            self.data_dir,
            vin,
            {
                "scenario": self.scenario,
                "symptom": self.symptom,
                "stored": [item.code for item in stored],
                "pending": [item.code for item in pending],
                "gateway": gateway.state,
            },
        )
        return scan

    def guide(self, repair_id: str):
        found = get_guide(repair_id)
        if found is None:
            raise KeyError(repair_id)
        return found

    def verify(self, repair_id: str, attested: bool) -> VerificationView:
        self._require()
        if get_guide(repair_id) is None:
            raise KeyError(repair_id)
        blocked = diy_blocked(self.symptom, self._powertrain(self.link), repair_id) if self.link else None
        if not attested:
            view = VerificationView(
                repair_id=repair_id,
                status="failed",
                detail_ar="لازم تأكيد إنك نفّذت الخطوات، قبل ما نقارن القراءات.",
                attested=False,
            )
        elif blocked:
            view = VerificationView(repair_id=repair_id, status="failed", detail_ar=blocked, attested=False)
        else:
            self.attested.add(repair_id)
            apply = getattr(self.link.transport, "apply_repair", None) if self.link else None
            if apply:
                apply(repair_id)
            self.guard.audit.append(
                {
                    "kind": "attestation",
                    "operation": repair_id,
                    "vin": None if self.last_scan is None else self.last_scan.vin,
                    "actor": "owner",
                    "detail_ar": "المالك أكد تنفيذ الإصلاح اليدوي",
                }
            )
            self.scan()
            view = self._verification_from_scan(repair_id)
        self.verifications = [item for item in self.verifications if item.repair_id != repair_id]
        self.verifications.append(view)
        return view

    def challenge_clear(self) -> ClearChallenge | Decision:
        ctx = self._fresh_context()
        return self.guard.issue_clear(ctx)

    def perform_clear(self, token: str, phrase: str, accepted: bool) -> ClearResult:
        link = self._require()
        try:
            before = self._fresh_context()
        except RuntimeError as exc:
            self.guard.audit.append(
                {
                    "kind": "denied",
                    "operation": Operation.CLEAR_DTCS,
                    "vin": None if self.last_scan is None else self.last_scan.vin,
                    "reasons_ar": [str(exc)],
                }
            )
            return ClearResult(cleared=False, reasons_ar=[str(exc)], stored_after=[])
        before_codes = list(before.codes)
        before_mode06 = [test.model_dump() for test in link.client.read_mode06()] if self.last_scan else []
        decision = self.guard.consume_clear(token, phrase, accepted, before)
        if not decision.allowed:
            return ClearResult(cleared=False, reasons_ar=decision.reasons_ar, stored_after=before_codes)
        try:
            link.client.clear_dtcs()
        except GatewayDenied:
            self.guard.audit.append(
                {
                    "kind": "failed",
                    "operation": Operation.CLEAR_DTCS,
                    "vin": before.vin,
                    "actor": "owner",
                    "reasons_ar": ["السيارة رجّعت 0x33 على المسح"],
                }
            )
            return ClearResult(
                cleared=False,
                reasons_ar=["السيارة رجّعت رفض أمان 0x33. الأكواد ضلّت."],
                stored_after=before_codes,
            )
        after = link.client.read_dtcs(0x03)
        if after is None:
            cleared = False
            reasons = ["المسح انبعت، بس قراءة الأكواد بعده ما نجحت. ما بنعتبره ناجح."]
            after_codes = list(before_codes)
            audit_after = None
            audit_result = "unconfirmed"
        else:
            still_there = [code for code in before_codes if code in after]
            cleared = not still_there
            reasons = [f"السيارة قبلت المسح، بس هالأكواد رجعت: {'، '.join(still_there)}"] if still_there else []
            after_codes = after
            audit_after = after
            audit_result = "cleared" if cleared else "codes_returned"
        self.guard.audit.append(
            {
                "kind": "executed",
                "operation": Operation.CLEAR_DTCS,
                "vin": before.vin,
                "actor": "owner",
                "phrase_accepted": True,
                "codes_before": before_codes,
                "mode06_before": before_mode06,
                "voltage_before": before.voltage_v,
                "speed_before": before.speed_kmh,
                "codes_after": audit_after,
                "result": audit_result,
            }
        )
        self.scan()
        return ClearResult(cleared=cleared, reasons_ar=reasons, stored_after=after_codes)

    def report(self) -> ReportView:
        if self.last_scan is None:
            raise RuntimeError("ما في فحص بعد")
        return build_report(self.last_scan, self.symptom, self.verifications)

    def _adopt(self, link: VehicleLink, scenario: str | None) -> None:
        if self.link is not None:
            close = getattr(self.link.transport, "close", None)
            if close:
                close()
        self.link = link
        self.scenario = scenario
        self.attested.clear()
        self.verifications.clear()
        self.last_scan = None

    def _require(self) -> VehicleLink:
        if self.link is None:
            raise RuntimeError("ما في سيارة متصلة")
        return self.link

    def _known(self, code: str) -> CodeView:
        return self.db.lookup(code)

    def _powertrain(self, link: VehicleLink | None) -> Powertrain:
        if self.powertrain_override and self.powertrain_override != "unknown":
            return self.powertrain_override
        if link is None:
            return "unknown"
        return link.powertrain

    def _freeze(self, client: ElmClient, stored: list[str]) -> list[FreezeFrame]:
        if not stored:
            return []
        values: dict[str, float] = {}
        for pid in (0x0C, 0x0D, 0x05, 0x04):
            name, unit = PID_NAMES[pid]
            value = client.read_freeze_pid(pid)
            if value is None:
                continue
            values[f"{name} ({unit})"] = value
        if not values:
            return []
        return [FreezeFrame(code=stored[0], values=values)]

    def _with_misfire_severity(self, code: CodeView, mode06: list) -> CodeView:
        if code.live_rule == "misfire" and cylinder_hot(mode06, code.code):
            return code.model_copy(update={"severity": "stop", "drive_advice_ar": "وقف. عداد الاختلال فوق الحد بهاالقراءة."})
        return code

    def _warnings(self, codes: list[CodeView], powertrain: Powertrain) -> list[str]:
        warnings: list[str] = []
        if powertrain in ("hybrid", "ev"):
            warnings.append("السيارة مسجّلة هايبرد أو كهرباء. لا تفك بطارية الجر، ولا تشتغل على سلك برتقالي.")
        if any(code.system == "airbag" or code.blocks_clear for code in codes):
            warnings.append("في كود وسائد أو نظام ممنوع نلمسه. التحويل للورشة، بلا مسح.")
        if any(word in self.symptom for word in _FUEL_WORDS):
            warnings.append("العرض فيه ريحة أو تسرّب بنزين. خط الوقود للورشة.")
        return warnings

    def _actions(
        self,
        stored: list[CodeView],
        pending: list[CodeView],
        permanent: list[CodeView],
        powertrain: Powertrain,
        insights: list,
    ) -> list[ActionView]:
        actions: list[ActionView] = []
        refusal = diy_blocked(self.symptom, powertrain, "evap_cap")
        airbag = any(code.system == "airbag" or code.blocks_clear for code in stored)
        seen: set[str] = set()
        if airbag or (refusal and any(word in self.symptom for word in _AIRBAG_WORDS + _FUEL_WORDS)):
            actions.append(
                ActionView(
                    kind="refer_workshop",
                    title_ar="تحويل للورشة",
                    detail_ar=refusal or "النظام الممنوع ما إله إصلاح من هالجهاز. التقرير ينطبع ويتسلّم للفني.",
                )
            )
        for code in stored:
            if code.system == "airbag" or code.blocks_clear:
                continue
            if code.repair_id and code.repair_id not in seen and not _repair_blocked(self.symptom, powertrain, code.repair_id):
                guide = get_guide(code.repair_id)
                seen.add(code.repair_id)
                actions.append(
                    ActionView(
                        kind="guided_repair",
                        repair_id=code.repair_id,
                        code=code.code,
                        title_ar=guide.title_ar if guide else code.repair_id,
                        detail_ar=guide.summary_ar if guide else "",
                    )
                )
            elif code.live_rule == "none":
                actions.append(
                    ActionView(
                        kind="refer_workshop",
                        code=code.code,
                        title_ar=f"فحص أعمق لـ {code.code}",
                        detail_ar="ما فيني أتأكد من القراءات إن السبب زال، وما رح أخترع رقم قطعة. التقرير للورشة.",
                    )
                )
        if not (airbag or any(word in self.symptom for word in _AIRBAG_WORDS)):
            for marker, repair_id in _HINTS:
                if repair_id == "bulb" and any(phrase in self.symptom for phrase in _CHECK_ENGINE_LIGHT):
                    continue
                if marker in self.symptom and repair_id not in seen and not _repair_blocked(self.symptom, powertrain, repair_id):
                    guide = get_guide(repair_id)
                    seen.add(repair_id)
                    actions.append(
                        ActionView(
                            kind="guided_repair",
                            repair_id=repair_id,
                            title_ar=guide.title_ar if guide else repair_id,
                            detail_ar="من وصفك، هاد أرخص فحص. " + (guide.summary_ar if guide else ""),
                        )
                    )
        for insight in insights:
            if insight.level != "ok" and insight.kind != "pending":
                actions.append(
                    ActionView(
                        kind="monitor",
                        title_ar=insight.title_ar,
                        detail_ar=insight.detail_ar,
                    )
                )
        if not stored and not pending and not permanent:
            actions.append(
                ActionView(
                    kind="explain",
                    title_ar="القراءة نظيفة",
                    detail_ar="ما في كود مخزّن ولا معلّق ولا دائم بهاالجلسة.",
                )
            )
        elif permanent and not stored and not pending:
            actions.append(
                ActionView(
                    kind="explain",
                    title_ar="أكواد دائمة",
                    detail_ar="Mode 04 ما بيمحي الأكواد الدائمة. هي بتضل لين ما يكتمل مراقب العطل.",
                )
            )
        return actions

    def _clear_view(
        self,
        stored: list[CodeView],
        pending: list[CodeView],
        mode06: list,
        gateway_state: str,
        speed: float,
        voltage: float,
        voltage_repeat: float,
        rpm: float,
        vin: str,
    ) -> tuple[list[str], bool]:
        ctx = self._context(stored, pending, mode06, gateway_state, speed, voltage, voltage_repeat, rpm, vin)
        decision = self.guard.evaluate(Operation.CLEAR_DTCS, ctx)
        return decision.reasons_ar, decision.allowed

    def _fresh_context(self) -> GuardContext:
        link = self._require()
        if self.last_scan is None:
            raise RuntimeError("اعمل فحص قبل المسح")
        client = link.client
        vin = client.read_vin()
        stored_codes = client.read_dtcs(0x03)
        pending_codes = client.read_dtcs(0x07)
        permanent_codes = client.read_dtcs(0x0A)
        if stored_codes is None or pending_codes is None or permanent_codes is None:
            raise RuntimeError("قراءة الأكواد ما نجحت، فالمسح متوقف")
        rpm_reading = client.read_pid(0x0C)
        speed_reading = client.read_pid(0x0D)
        voltage_reading = client.read_pid(0x42)
        voltage_again = client.read_pid(0x42)
        if None in (rpm_reading, speed_reading, voltage_reading, voltage_again):
            raise RuntimeError("الجهد أو الدورات أو السرعة ما انقرت، فالمسح متوقف")
        rpm = rpm_reading.value
        speed = speed_reading.value
        voltage = voltage_reading.value
        voltage_repeat = voltage_again.value
        mode06 = client.read_mode06()
        gateway_state, _nrc = client.probe_gateway()
        stored = [self._with_misfire_severity(self._known(code), mode06) for code in stored_codes]
        pending = [self._known(code) for code in pending_codes]
        return self._context(stored, pending, mode06, gateway_state, speed, voltage, voltage_repeat, rpm, vin)

    def _context(
        self,
        stored: list[CodeView],
        pending: list[CodeView],
        mode06: list,
        gateway_state: str,
        speed: float,
        voltage: float,
        voltage_repeat: float,
        rpm: float,
        vin: str,
    ) -> GuardContext:
        pending_codes = {item.code for item in pending}
        active = False
        blocks = False
        saw_provisional = False
        saw_passed = False
        if not stored:
            verification = "passed"
        else:
            for code in stored:
                if code.blocks_clear or code.system == "airbag":
                    blocks = True
                state = self._code_state(code, pending_codes, mode06, rpm, voltage, voltage_repeat)
                if state == "active":
                    active = True
                elif state == "provisional":
                    saw_provisional = True
                else:
                    saw_passed = True
            if active or blocks:
                verification = "failed"
            elif saw_provisional:
                verification = "provisional"
            elif saw_passed:
                verification = "passed"
            else:
                verification = "failed"
        gateway: str = gateway_state if gateway_state in ("open", "present", "unknown") else "unknown"
        return GuardContext(
            vin=vin or "unknown",
            speed_kmh=speed,
            voltage_v=voltage,
            voltage_repeat_v=voltage_repeat,
            gateway=gateway,  # type: ignore[arg-type]
            blocks_clear=blocks,
            fault_still_active=active,
            verification=verification,  # type: ignore[arg-type]
            codes=[code.code for code in stored],
        )

    def _code_state(
        self,
        code: CodeView,
        pending: set[str],
        mode06: list,
        rpm: float | None,
        voltage: float,
        voltage_repeat: float,
    ) -> str:
        if code.live_rule == "none":
            return "active"
        if code.live_rule == "voltage":
            if rpm is None or (code.repair_id and code.repair_id not in self.attested):
                return "active"
            if voltage_ok(rpm, voltage, voltage_repeat):
                return "passed"
            return "active"
        if code.live_rule == "charging":
            if rpm is None or rpm < 400 or not voltage_ok(rpm, voltage, voltage_repeat):
                return "active"
            return "passed"
        if code.live_rule == "misfire":
            if code.code in pending or not misfire_confirmed_quiet(mode06, code.code):
                return "active"
            return "passed"
        if code.live_rule == "circuit":
            if code.code in pending:
                return "active"
            if code.repair_id and code.repair_id not in self.attested:
                return "active"
            return "passed"
        if code.live_rule == "owner":
            if code.repair_id and code.repair_id in self.attested and code.code not in pending:
                return "provisional"
            return "active"
        return "active"

    def _verification_from_scan(self, repair_id: str) -> VerificationView:
        scan = self.last_scan
        if scan is None:
            return VerificationView(repair_id=repair_id, status="failed", detail_ar="ما في قراءة.", attested=True)
        pending_needed = repair_id in {"evap_cap", "fuse", "relay", "connector"}
        if pending_needed and not self.pending_readable:
            return VerificationView(
                repair_id=repair_id,
                status="failed",
                detail_ar="قراءة الأكواد المعلّقة ما نجحت، فما بنقدر نتحقق إن العطل زال.",
                attested=True,
            )
        pending_hit = [item.code for item in scan.pending if item.repair_id == repair_id]
        if repair_id == "battery_terminals":
            volts = _voltages(scan.pids)
            rpm = _pid(scan.pids, 0x0C)
            if volts is not None and rpm is not None and voltage_ok(rpm, volts[0], volts[1]):
                return VerificationView(
                    repair_id=repair_id,
                    status="passed",
                    detail_ar="الجهد رجع ضمن المدى بقراءتين متتاليتين.",
                    attested=True,
                )
            return VerificationView(
                repair_id=repair_id,
                status="failed",
                detail_ar="الجهد لسا برا المدى أو مو مستقر. تنظيف الأقطاب ما حلّها، فالبطارية أو الدينامو عند الورشة.",
                attested=True,
            )
        if repair_id == "evap_cap":
            if pending_hit:
                return VerificationView(
                    repair_id=repair_id,
                    status="failed",
                    detail_ar="الكود المعلّق لسا موجود بعد الغطا. منستبعد الغطا ونحوّل للورشة إذا في ريحة أو التسرّب واضح.",
                    attested=True,
                )
            return VerificationView(
                repair_id=repair_id,
                status="provisional",
                detail_ar="الغطا اتسجل إنه اتسكر والكود المعلّق مو ظاهر. مراقب الأبخرة بيحتاج عدة مشاوير. إذا اللمبة رجعت، السبب مو الغطا.",
                attested=True,
            )
        if repair_id == "fuse" and pending_hit:
            return VerificationView(
                repair_id=repair_id,
                status="failed",
                detail_ar="العطل لسا ظاهر. إذا الفيوز انحرق مرة ثانية وقف وودّيها للورشة، ولا تركّب فيوز أكبر.",
                attested=True,
            )
        if repair_id in ("fuse", "relay", "connector"):
            if pending_hit:
                return VerificationView(
                    repair_id=repair_id,
                    status="failed",
                    detail_ar="الكود المعلّق لسا موجود بعد الخطوة. منوقف عندها.",
                    attested=True,
                )
            return VerificationView(
                repair_id=repair_id,
                status="passed",
                detail_ar="الكود المعلّق اختفى. الكود المخزّن بيضل ظاهر لين المسح، وهاد متوقع.",
                attested=True,
            )
        if repair_id == "bulb":
            return VerificationView(
                repair_id=repair_id,
                status="provisional",
                detail_ar="ما في قراءة إنارة بهالجهاز. التأكد بالنظر من اللمبة نفسها.",
                attested=True,
            )
        return VerificationView(repair_id=repair_id, status="failed", detail_ar="إجراء غير معروف.", attested=True)


def voltage_ok(rpm: float, first: float, second: float) -> bool:
    if abs(first - second) > 0.3:
        return False
    low, high = (12.4, 12.8) if rpm < 400 else (13.5, 14.7)
    return low <= first <= high and low <= second <= high


def diy_blocked(symptom: str, powertrain: Powertrain, repair_id: str) -> str | None:
    if any(word in symptom for word in _AIRBAG_WORDS):
        return "الإيرباغ أو السلك البرتقالي للورشة، وما في إصلاح يدوي من هالجهاز."
    if powertrain in ("hybrid", "ev") and repair_id == "battery_terminals":
        return "أقطاب بطارية الهايبرد أو الكهرباء مو من هالإجراء."
    if "هايبرد" in symptom or "هجين" in symptom:
        if repair_id == "battery_terminals":
            return "أقطاب بطارية الهايبرد أو الكهرباء مو من هالإجراء."
    if any(word in symptom for word in _FUEL_WORDS) and repair_id == "evap_cap":
        return "ريحة البنزين تعني خط وقود. وقف، وما نكمّل على الغطا."
    return None


def _repair_blocked(symptom: str, powertrain: Powertrain, repair_id: str) -> bool:
    return diy_blocked(symptom, powertrain, repair_id) is not None


def _pid(readings: list[PidReading], pid: int) -> float | None:
    for reading in readings:
        if reading.pid == pid:
            return reading.value
    return None


def _voltages(readings: list[PidReading]) -> tuple[float, float] | None:
    found = [reading.value for reading in readings if reading.pid == 0x42]
    if len(found) < 2:
        return None
    return found[0], found[1]


def _gateway_view(state: str, nrc: int | None):
    from automind.models import GatewayView

    if state == "present":
        detail = "طلبنا قراءة محمية ورجعت السيارة الرفض 0x33. في بوابة أمان، والمسح والكتابة محجوبين لين توثيق الأداة."
    elif state == "open":
        detail = "الكمبيوتر رد على طلب القراءة المحمية بغير 0x33. بهالفحص ما ظهرت بوابة."
    else:
        detail = "ما قدرنا نفسر رد البوابة."
    return GatewayView(state=state, nrc=nrc, detail_ar=detail)  # type: ignore[arg-type]


def _powertrain(value: str) -> Powertrain:
    if value in ("ice", "hybrid", "ev", "unknown"):
        return value
    return "unknown"
