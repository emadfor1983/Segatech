import pytest

from automind.agent.diagnostician import Diagnostician, VehicleLink
from automind.guard.audit import AuditLog
from automind.guard.policy import CLEAR_PHRASE, Guard
from automind.knowledge.dtc_db import DEFAULT_CSV, DtcDb
from automind.obd.codec import encode_dtc_response, encode_mode01, encode_vin
from automind.obd.elm import ElmClient, GatewayDenied, _can_protocol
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
    assert not any(action.repair_id == "bulb" for action in scan.actions)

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
    agent.symptom = "في ريحة البنزين قوية"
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


def test_overvoltage_clear_needs_the_engine_running(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("healthy")
    ecu = agent.link.transport.ecu
    ecu.stored = ["P0563"]
    ecu.rpm = 0
    ecu.voltage_v = 12.6
    assert agent.scan().clear_ready is False
    ecu.rpm = 900
    ecu.voltage_v = 14.1
    assert agent.scan().clear_ready is True
    ecu.voltage_v = 15.4
    assert agent.scan().clear_ready is False


def test_clear_rereads_the_vin_and_codes_that_return(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("misfire_fixed")
    agent.scan()
    challenge = agent.challenge_clear()
    agent.link.transport.ecu.vin = "KMHCT41DA1U000999"
    swapped = agent.perform_clear(challenge.token, CLEAR_PHRASE, True)
    assert swapped.cleared is False
    assert any("هيكل" in reason for reason in swapped.reasons_ar)

    agent.connect_scenario("misfire_fixed")
    agent.scan()
    challenge = agent.challenge_clear()
    agent.link.transport.ecu.codes_return_after_clear = ["P0301"]
    returned = agent.perform_clear(challenge.token, CLEAR_PHRASE, True)
    assert returned.cleared is False
    assert "P0301" in returned.stored_after


def test_missing_optional_replies_do_not_abort_the_scan(tmp_path):
    class Scripted:
        def transact(self, command: str) -> str:
            key = command.strip().upper().replace(" ", "")
            if key == "ATZ":
                return "ELM327 v1.5"
            if key == "0100":
                return "4100FFFFFFFF"
            if key == "ATDP":
                return "ISO 15765-4 (CAN 11/500)"
            if key.startswith("AT"):
                return "OK"
            if key == "0902":
                return encode_vin("KMHCT41DA1U000001")
            if key == "03":
                return encode_dtc_response(0x03, ["P0420"])
            if key == "010C":
                return encode_mode01(0x0C, 0)
            if key == "010D":
                return encode_mode01(0x0D, 0)
            if key == "0105":
                return encode_mode01(0x05, 80)
            if key == "0142":
                return encode_mode01(0x42, 12.6)
            if key == "0104":
                return encode_mode01(0x04, 20)
            if key == "0101":
                return "410100000000"
            if key == "22F190":
                return "7F2231"
            return "NO DATA"

    agent = _agent(tmp_path)
    link = VehicleLink(Scripted(), "ice", None)
    agent._open(link, None)
    scan = agent.scan()
    assert [code.code for code in scan.stored] == ["P0420"]
    assert scan.pending == []
    assert scan.mode06 == []
    assert scan.freeze == []
    assert any("ما اكتملت" in warning for warning in scan.warnings_ar)
    assert scan.clear_ready is False
    assert not any(action.title_ar == "القراءة نظيفة" for action in scan.actions)


def test_corrupt_history_does_not_block_the_next_scan(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("healthy")
    agent.scan()
    history = next((tmp_path / "vehicles").glob("*.json"))
    history.write_text("{not-json", encoding="utf-8")
    agent.scan()
    assert history.is_file()


def test_reconnect_closes_the_previous_transport(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("healthy")
    closed: list[bool] = []
    agent.link.transport.close = lambda: closed.append(True)
    agent.connect_scenario("evap_cap")
    assert closed == [True]


def test_unreadable_confirmation_is_not_a_successful_clear(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("misfire_fixed")
    agent.scan()
    challenge = agent.challenge_clear()
    agent.link.transport.fail_stored_after_clear = True
    result = agent.perform_clear(challenge.token, CLEAR_PHRASE, True)
    assert result.cleared is False
    assert any("ما نجحت" in reason for reason in result.reasons_ar)
    record = next(row for row in agent.guard.audit.records() if row["kind"] == "executed")
    assert record["result"] == "unconfirmed"
    assert record["codes_after"] is None


def test_missing_rpm_and_permanent_read_block_the_clear(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("weak_battery")
    agent.scan()
    agent.verify("battery_terminals", attested=True)
    original_pid = agent.link.client.read_pid

    def missing_rpm(pid: int):
        if pid == 0x0C:
            return None
        return original_pid(pid)

    agent.link.client.read_pid = missing_rpm
    with pytest.raises(RuntimeError, match="الدورات"):
        agent.challenge_clear()

    agent.link.client.read_pid = original_pid
    original_dtc = agent.link.client.read_dtcs

    def missing_permanent(mode: int):
        if mode == 0x0A:
            return None
        return original_dtc(mode)

    agent.link.client.read_dtcs = missing_permanent
    with pytest.raises(RuntimeError, match="الأكواد"):
        agent.challenge_clear()


def test_clear_reports_a_missing_reading_instead_of_raising(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("weak_battery")
    agent.scan()
    agent.verify("battery_terminals", attested=True)
    challenge = agent.challenge_clear()
    original_pid = agent.link.client.read_pid

    def missing_rpm(pid: int):
        if pid == 0x0C:
            return None
        return original_pid(pid)

    agent.link.client.read_pid = missing_rpm
    result = agent.perform_clear(challenge.token, CLEAR_PHRASE, True)
    assert result.cleared is False
    assert any("الدورات" in reason for reason in result.reasons_ar)
    assert any(row["kind"] == "denied" and row["operation"] == "clear_dtcs" for row in agent.guard.audit.records())


def test_voltage_repair_ignores_an_unreadable_pending_list(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("weak_battery")
    agent.scan()
    original = agent.link.client.read_dtcs

    def drop_pending(mode: int):
        if mode == 0x07:
            return None
        return original(mode)

    agent.link.client.read_dtcs = drop_pending
    checked = agent.verify("battery_terminals", attested=True)
    assert checked.status == "passed"


def test_unread_pending_codes_do_not_count_as_a_finished_repair(tmp_path):
    agent = _agent(tmp_path)
    agent.connect_scenario("evap_cap")
    agent.scan()
    original = agent.link.client.read_dtcs
    seen = {"pending": 0}

    def drop_later_pending(mode: int):
        if mode == 0x07:
            seen["pending"] += 1
            if seen["pending"] > 0:
                return None
        return original(mode)

    agent.link.client.read_dtcs = drop_later_pending
    checked = agent.verify("evap_cap", attested=True)
    assert checked.status == "failed"
    assert "معلّق" in checked.detail_ar


def test_unknown_protocol_reply_keeps_the_can_layout():
    assert _can_protocol("?") is None
    assert _can_protocol("ISO 15765-4 (CAN 11/500)") is True
    assert _can_protocol("ISO 9141-2") is False

    class Scripted:
        def transact(self, command: str) -> str:
            key = command.strip().upper().replace(" ", "")
            if key == "ATZ":
                return "ELM327 v1.5"
            if key == "0100":
                return "4100FFFFFFFF"
            if key == "ATDP":
                return "?"
            if key.startswith("AT"):
                return "OK"
            if key == "03":
                return "43 02 04 55 04 57"
            return "NO DATA"

    client = ElmClient(Scripted())
    client.initialize()
    assert client.can is True
    assert client.read_dtcs(0x03) == ["P0455", "P0457"]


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

