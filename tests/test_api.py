from fastapi.testclient import TestClient

from automind.api.app import create_app
from automind.guard.policy import CLEAR_PHRASE


def _client(tmp_path):
    return TestClient(create_app(tmp_path))


def test_browser_session_for_a_gas_cap(tmp_path):
    client = _client(tmp_path)
    scenarios = client.get("/api/scenarios").json()
    assert any(row["id"] == "evap_cap" for row in scenarios)
    assert client.post("/api/session", json={"scenario": "evap_cap"}).status_code == 200
    scan = client.post("/api/session/scan").json()
    assert scan["stored"][0]["code"] == "P0455"
    assert scan["clear_ready"] is False

    blocked = client.post("/api/session/clear/challenge")
    assert blocked.status_code == 409

    verified = client.post("/api/session/repairs/evap_cap/verify", json={"attested": True}).json()
    assert verified["status"] == "provisional"
    challenge = client.post("/api/session/clear/challenge")
    assert challenge.status_code == 200
    token = challenge.json()["token"]
    cleared = client.post(
        "/api/session/clear",
        json={"token": token, "phrase": CLEAR_PHRASE, "accepted": True},
    ).json()
    assert cleared["cleared"] is True

    reused = client.post(
        "/api/session/clear",
        json={"token": token, "phrase": CLEAR_PHRASE, "accepted": True},
    ).json()
    assert reused["cleared"] is False

    report = client.get("/api/session/report").json()
    assert report["part_number_ar"] == "غير معروف"
    audit = client.get("/api/audit").json()
    assert audit["ok"] is True
    assert any(row["kind"] == "executed" for row in audit["records"])
    page = client.get("/")
    assert page.status_code == 200
    assert "AutoMind" in page.text
