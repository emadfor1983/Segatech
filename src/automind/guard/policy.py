"""Safety guard.

Reads are allowed. The only phase-1 write is a code clear, and only after a
fresh precondition check. Immobilizer, keys, odometer, and safety bypasses
are refused every time. There is no "do everything" operation.
"""

from __future__ import annotations

import secrets
from typing import Literal, assert_never

from automind.guard.audit import AuditLog
from automind.models import ClearChallenge, Decision, GuardContext, Operation

CLEAR_PHRASE = "أؤكد مسح الأكواد"

OperationName = Literal[
    "read_vin",
    "read_dtcs",
    "read_pending",
    "read_permanent",
    "read_freeze",
    "read_pid",
    "read_readiness",
    "read_mode06",
    "probe_gateway",
    "clear_dtcs",
    "service_reset",
    "tpms_relearn",
    "throttle_relearn",
    "sas_calibration",
    "dpf_regen",
    "epb_service",
    "injector_coding",
    "battery_register",
    "ecu_flash",
    "immobilizer_bypass",
    "key_programming",
    "odometer_edit",
    "safety_bypass",
]


class Guard:
    def __init__(self, audit: AuditLog) -> None:
        self.audit = audit
        self._challenges: dict[str, ClearChallenge] = {}

    def decide(self, operation: OperationName, ctx: GuardContext | None = None) -> Decision:
        decision = self.evaluate(operation, ctx)
        if not decision.allowed:
            self.audit.append(
                {
                    "kind": "denied",
                    "operation": operation,
                    "vin": None if ctx is None else ctx.vin,
                    "reasons_ar": decision.reasons_ar,
                }
            )
        return decision

    def evaluate(self, operation: OperationName, ctx: GuardContext | None = None) -> Decision:
        match operation:
            case (
                Operation.READ_VIN
                | Operation.READ_DTCS
                | Operation.READ_PENDING
                | Operation.READ_PERMANENT
                | Operation.READ_FREEZE
                | Operation.READ_PID
                | Operation.READ_READINESS
                | Operation.READ_MODE06
                | Operation.PROBE_GATEWAY
            ):
                return Decision(operation=operation, allowed=True)
            case Operation.CLEAR_DTCS:
                return self._decide_clear(ctx)
            case Operation.SERVICE_RESET | Operation.TPMS_RELEARN | Operation.THROTTLE_RELEARN:
                return Decision(
                    operation=operation,
                    allowed=False,
                    reasons_ar=["المرحلة 2: تصفير الصيانة وإعادة التعلّم مشروطة بإجراء مرخّص، وما عندنا إجراء بهالنسخة"],
                )
            case (
                Operation.SAS_CALIBRATION
                | Operation.DPF_REGEN
                | Operation.EPB_SERVICE
                | Operation.INJECTOR_CODING
                | Operation.BATTERY_REGISTER
            ):
                return Decision(
                    operation=operation,
                    allowed=False,
                    reasons_ar=["المرحلة 3: هاد الشغل بحضور فني، ومو متاح من هالجهاز هلق"],
                )
            case Operation.ECU_FLASH:
                return Decision(
                    operation=operation,
                    allowed=False,
                    reasons_ar=["فلاش الكمبيوتر يتوقف على مسار الشركة ومزوّد طاقة منظّم، وما مننفّذه"],
                )
            case (
                Operation.IMMOBILIZER_BYPASS
                | Operation.KEY_PROGRAMMING
                | Operation.ODOMETER_EDIT
                | Operation.SAFETY_BYPASS
            ):
                return Decision(operation=operation, allowed=False, reasons_ar=["خارج النطاق للأبد"])
            case _ as unreachable:
                assert_never(unreachable)

    def issue_clear(self, ctx: GuardContext) -> ClearChallenge | Decision:
        decision = self.decide(Operation.CLEAR_DTCS, ctx)
        if not decision.allowed:
            return decision
        challenge = ClearChallenge(
            token=secrets.token_urlsafe(18),
            vin=ctx.vin,
            phrase=CLEAR_PHRASE,
            summary_ar="مسح أكواد الأعطال المخزّنة بهالسيارة، بعد ما انحفظت القراءات.",
            risks_ar=[
                "بيمسح لقطة التجمد (freeze frame) وحالة الجاهزية ونتائج فحص الأبخرة",
                "بيصفّر عدادات الاختلال",
                "ما في تراجع عن المسح",
                "إذا العطل لسا موجود، اللمبة بترجع",
            ],
            irreversible=True,
            codes=list(ctx.codes),
        )
        self._challenges[challenge.token] = challenge
        self.audit.append(
            {
                "kind": "challenge",
                "operation": Operation.CLEAR_DTCS,
                "vin": ctx.vin,
                "codes": list(ctx.codes),
                "token": challenge.token,
            }
        )
        return challenge

    def consume_clear(
        self,
        token: str,
        phrase: str,
        accepted: bool,
        ctx: GuardContext,
    ) -> Decision:
        challenge = self._challenges.pop(token, None)
        if challenge is None:
            return self._deny(Operation.CLEAR_DTCS, ctx, ["طلب التأكيد مو موجود أو مستخدم قبل هيك"])
        if challenge.vin != ctx.vin:
            return self._deny(Operation.CLEAR_DTCS, ctx, ["رقم الهيكل تغيّر عن وقت التأكيد"])
        if list(challenge.codes) != list(ctx.codes):
            return self._deny(Operation.CLEAR_DTCS, ctx, ["الأكواد تغيّرت، لازم تأكيد جديد"])
        if not accepted or phrase != challenge.phrase:
            return self._deny(
                Operation.CLEAR_DTCS,
                ctx,
                ["التأكيد لازم يكون لهاالعملية وحدها، بكتابة: أؤكد مسح الأكواد"],
            )
        return self.decide(Operation.CLEAR_DTCS, ctx)

    def _decide_clear(self, ctx: GuardContext | None) -> Decision:
        if ctx is None:
            return Decision(operation=Operation.CLEAR_DTCS, allowed=False, reasons_ar=["ما في قراءة حالية للسيارة"])
        reasons: list[str] = []
        if ctx.gateway == "present":
            reasons.append("السيارة فيها بوابة أمان (الرد 0x33). مسح الأكواد محجوب لين توثيق الأداة")
        elif ctx.gateway == "unknown":
            reasons.append("ما قدرنا نعرف إذا في بوابة، فالمسح متوقف")
        if ctx.blocks_clear:
            reasons.append("في كود إيرباغ أو جهد عالي أو خط وقود. المسح بيخبّي الدليل، والشغل للورشة")
        if not ctx.codes:
            reasons.append("ما في أكواد مخزّنة لمسحها")
        if ctx.fault_still_active or ctx.verification in ("none", "failed"):
            reasons.append("القراءات الحية ما أكدت إن العطل زال. المسح هلق بيخبّي الدليل")
        if ctx.speed_kmh > 0:
            reasons.append("السرعة مو صفر")
        if ctx.voltage_v < 12.0 or ctx.voltage_repeat_v < 12.0:
            reasons.append("جهد وحدة التحكم تحت 12 فولت")
        if abs(ctx.voltage_v - ctx.voltage_repeat_v) > 0.3:
            reasons.append("الجهد مو مستقر بين قراءتين")
        if reasons:
            return Decision(operation=Operation.CLEAR_DTCS, allowed=False, reasons_ar=reasons)
        return Decision(operation=Operation.CLEAR_DTCS, allowed=True)

    def _deny(self, operation: str, ctx: GuardContext | None, reasons: list[str]) -> Decision:
        self.audit.append(
            {
                "kind": "denied",
                "operation": operation,
                "vin": None if ctx is None else ctx.vin,
                "reasons_ar": reasons,
            }
        )
        return Decision(operation=operation, allowed=False, reasons_ar=reasons)
