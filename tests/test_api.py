from fastapi.testclient import TestClient

from automind.api.app import create_app
from automind.guard.policy import CLEAR_PHRASE


def _client(tmp_path):
    client = TestClient(create_app(tmp_path))
    assert client.get("/").status_code == 200
    return client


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


def test_clear_is_bound_to_the_local_page(tmp_path):
    stranger = TestClient(create_app(tmp_path))
    denied = stranger.post("/api/session", json={"scenario": "healthy"})
    assert denied.status_code == 403
    owner = _client(tmp_path)
    assert owner.post("/api/session", json={"scenario": "healthy"}).status_code == 200
    wrong_host = owner.post("/api/session", headers={"host": "evil.example"}, json={"scenario": "healthy"})
    assert wrong_host.status_code == 403
    remote = TestClient(create_app(tmp_path), client=("192.168.1.20", 50000))
    page = remote.get("/", headers={"host": "127.0.0.1"})
    assert page.status_code == 200
    assert "automind_session" not in page.cookies
    spoofed = remote.post("/api/session", headers={"host": "127.0.0.1"}, json={"scenario": "healthy"})
    assert spoofed.status_code == 403
