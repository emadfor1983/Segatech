import pytest

from automind.guard.audit import AuditLog
from automind.guard.policy import CLEAR_PHRASE, Guard
from automind.models import GuardContext, Operation


def _ctx(**overrides) -> GuardContext:
    base = dict(
        vin="LBEYFAAB1SX000155",
        speed_kmh=0,
        voltage_v=12.6,
        voltage_repeat_v=12.6,
        gateway="open",
        blocks_clear=False,
        fault_still_active=False,
        verification="passed",
        codes=["P0455"],
    )
    base.update(overrides)
    return GuardContext(**base)


def test_reads_are_allowed_and_forbidden_writes_are_audited(tmp_path):
    guard = Guard(AuditLog(tmp_path / "audit.jsonl"))
    for operation in (
        Operation.READ_VIN,
        Operation.READ_DTCS,
        Operation.READ_PID,
        Operation.PROBE_GATEWAY,
        Operation.READ_MODE06,
    ):
        assert guard.decide(operation).allowed is True
    for operation in (
        Operation.ODOMETER_EDIT,
        Operation.IMMOBILIZER_BYPASS,
        Operation.KEY_PROGRAMMING,
        Operation.SAFETY_BYPASS,
        Operation.ECU_FLASH,
        Operation.DPF_REGEN,
        Operation.SERVICE_RESET,
    ):
        decision = guard.decide(operation, _ctx())
        assert decision.allowed is False
    assert guard.audit.verify()[0] is True
    kinds = [row["kind"] for row in guard.audit.records()]
    assert kinds.count("denied") == 7


def test_clear_needs_its_own_phrase_and_token_is_single_use(tmp_path):
    guard = Guard(AuditLog(tmp_path / "audit.jsonl"))
    challenge = guard.issue_clear(_ctx())
    assert challenge.phrase == CLEAR_PHRASE
    bad = guard.consume_clear(challenge.token, "موافق", True, _ctx())
    assert bad.allowed is False
    again = guard.consume_clear(challenge.token, CLEAR_PHRASE, True, _ctx())
    assert again.allowed is False
    assert "مستخدم" in again.reasons_ar[0]


def test_clear_blocks_on_gateway_speed_and_unstable_voltage(tmp_path):
    guard = Guard(AuditLog(tmp_path / "audit.jsonl"))
    gateway = guard.decide(Operation.CLEAR_DTCS, _ctx(gateway="present"))
    assert any("0x33" in reason for reason in gateway.reasons_ar)
    moving = guard.decide(Operation.CLEAR_DTCS, _ctx(speed_kmh=30))
    assert any("السرعة" in reason for reason in moving.reasons_ar)
    shaky = guard.decide(Operation.CLEAR_DTCS, _ctx(voltage_repeat_v=11.4))
    assert any("مستقر" in reason for reason in shaky.reasons_ar)
    airbag = guard.decide(Operation.CLEAR_DTCS, _ctx(blocks_clear=True))
    assert any("إيرباغ" in reason for reason in airbag.reasons_ar)


def test_audit_detects_tampering(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append({"kind": "denied", "operation": "odometer_edit"})
    log.append({"kind": "denied", "operation": "ecu_flash"})
    assert log.verify()[0] is True
    text = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    flipped = text.replace("odometer_edit", "odometer_edix", 1)
    (tmp_path / "audit.jsonl").write_text(flipped, encoding="utf-8")
    ok, detail = log.verify()
    assert ok is False
    assert "تغيّر" in detail


def test_audit_detects_a_truncated_tail(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append({"kind": "denied", "operation": "odometer_edit"})
    log.append({"kind": "denied", "operation": "ecu_flash"})
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    (tmp_path / "audit.jsonl").write_text(lines[0] + "\n", encoding="utf-8")
    ok, detail = log.verify()
    assert ok is False
    assert "المرساة" in detail


def test_every_operation_is_classified(tmp_path):
    guard = Guard(AuditLog(tmp_path / "audit.jsonl"))
    for operation in Operation.ALL:
        guard.evaluate(operation, _ctx())
