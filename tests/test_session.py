import pytest

from automind.agent.diagnostician import Diagnostician
from automind.guard.audit import AuditLog
from automind.guard.policy import CLEAR_PHRASE, Guard
from automind.knowledge.dtc_db import DEFAULT_CSV, DtcDb
from automind.obd.elm import ElmClient, GatewayDenied
from automind.obd.simulator import SimTransport, load_scenario


def _agent(tmp_path, mode="internal") -> Diagnostician:
    return Diagnostician(DtcDb(mode=mode), Guard(AuditLog(tmp_path / "audit.jsonl")), tmp_path)


def test_evap_session_verifies_then_clears_with_confirmation(tmp_path):
    agent = _agent(tmp_path)
    agent.symptom = "لمبة المحرك ضوّت بعد التعبية"
    agent.connect_scenario("evap_cap")
    scan = agent.scan()
    assert scan.vin == "LBEYFAAB1SX000155"
    assert [code.code for code in scan.stored] == ["P0455", "P0457"]
    assert scan.stored[0].causes_ar[0].startswith("غطا")
    assert "read_pid:0x2F" in scan.tool_trace
    assert "plan_pid:0x2F:evap" in scan.tool_trace
    assert scan.gateway.state == "open"
    assert scan.clear_ready is False
    assert any(action.repair_id == "evap_cap" for action in scan.actions)

    early = agent.challenge_clear()
    assert early.allowed is False

    checked = agent.verify("evap_cap", attested=True)
    assert checked.status == "provisional"
    assert agent.last_scan.clear_ready is True
    report = agent.report()
    assert report.part_number_ar == "غير معروف"

    challenge = agent.challenge_clear()
    result = agent.perform_clear(challenge.token, CLEAR_PHRASE, True)
    assert result.cleared is True
    assert result.stored_after == []
    assert agent.last_scan.stored == []
    evap = next(item for item in agent.last_scan.readiness if item.name_ar == "أبخرة الوقود")
    assert evap.complete is False
    assert agent.guard.audit.verify()[0] is True
    assert any(row["kind"] == "executed" for row in agent.guard.audit.records())


def test_wrong_phrase_does_not_clear(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("misfire_fixed")
    agent.scan()
    assert agent.last_scan.clear_ready is True
    challenge = agent.challenge_clear()
    result = agent.perform_clear(challenge.token, "امسح", True)
    assert result.cleared is False
    assert agent.scan().stored[0].code == "P0301"


def test_gateway_and_airbag_and_repeat_fuse(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("gateway_fca")
    scan = agent.scan()
    assert scan.gateway.state == "present"
    assert scan.gateway.nrc == 0x33
    assert scan.clear_ready is False
    client = ElmClient(SimTransport(load_scenario("gateway_fca")))
    with pytest.raises(GatewayDenied):
        client.clear_dtcs()

    agent.connect_scenario("airbag")
    airbag = agent.scan()
    assert airbag.stored[0].severity == "stop"
    assert airbag.clear_ready is False
    assert any(action.kind == "refer_workshop" for action in airbag.actions)
    assert not any(action.kind == "guided_repair" for action in airbag.actions)

    agent.connect_scenario("fan_fuse_repeat")
    agent.scan()
    failed = agent.verify("fuse", attested=True)
    assert failed.status == "failed"
    assert "ثانية" in failed.detail_ar
    assert agent.last_scan.clear_ready is False


def test_fuse_fix_and_battery_and_fuel_smell_and_hybrid(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("fan_fuse")
    agent.scan()
    assert agent.verify("fuse", attested=True).status == "passed"
    assert agent.last_scan.clear_ready is True

    agent.connect_scenario("weak_battery")
    before = agent.scan()
    assert before.insights[0].level == "bad"
    assert agent.verify("battery_terminals", attested=True).status == "passed"
    assert agent.last_scan.insights[0].level == "ok"

    agent.connect_scenario("evap_cap")
    agent.symptom = "في ريحة بنزين قوية"
    smelled = agent.scan()
    assert not any(action.repair_id == "evap_cap" for action in smelled.actions)
    assert any(action.kind == "refer_workshop" for action in smelled.actions)

    agent.connect_scenario("healthy")
    agent.symptom = ""
    clean = agent.scan()
    assert "read_pid:0x2F" not in clean.tool_trace
    assert clean.clear_ready is False

    agent.connect_scenario("hybrid")
    hybrid = agent.scan()
    assert any("هايبرد" in warning for warning in hybrid.warnings_ar)

    agent.connect_scenario("misfire_trend")
    trend = agent.scan()
    assert any(insight.kind == "misfire" and insight.level == "bad" for insight in trend.insights)


def test_moving_car_cannot_clear_and_unknown_code_is_not_guessed(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("moving")
    agent.scan()
    agent.verify("evap_cap", attested=True)
    refused = agent.challenge_clear()
    assert refused.allowed is False
    assert any("السرعة" in reason for reason in refused.reasons_ar)

    unknown = agent.db.lookup("P0999")
    assert unknown.causes_ar == []
    assert "خمّن" in unknown.explanation_ar


def test_misfire_clear_needs_a_quiet_monitor_and_no_pending_code(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("misfire_fixed")
    assert agent.scan().clear_ready is True

    agent.link.transport.ecu.mode06 = []
    missing = agent.scan()
    assert missing.clear_ready is False
    assert any("العطل" in reason for reason in missing.clear_blockers_ar)

    agent.connect_scenario("misfire_fixed")
    agent.link.transport.ecu.pending = ["P0301"]
    pending = agent.scan()
    assert pending.pending[0].code == "P0301"
    assert pending.clear_ready is False


def test_dtc_table_loads_with_the_package():
    assert DEFAULT_CSV.is_file()
    assert DtcDb().lookup("P0455").causes_ar


def test_commercial_mode_hides_unlicensed_prose():
    internal = DtcDb(mode="internal").lookup("P1A00")
    commercial = DtcDb(mode="commercial").lookup("P1A00")
    assert "عيّنة" in internal.explanation_ar
    assert commercial.withheld is True
    assert "عيّنة" not in commercial.explanation_ar
    assert commercial.code == "P1A00"

