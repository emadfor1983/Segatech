"""Local API for the laptop session. One car at a time."""

from __future__ import annotations

import os
import secrets
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from automind.agent.diagnostician import Diagnostician
from automind.guard.audit import AuditLog
from automind.guard.policy import Guard
from automind.knowledge.dtc_db import DtcDb, LicenseMode
from automind.knowledge.repairs import get_guide
from automind.models import ClearResult, Decision, Powertrain, VerificationView
from automind.obd.simulator import scenario_names

STATIC = Path(__file__).parent / "static"

SCENARIOS: dict[str, str] = {
    "healthy": "سيارة بلا أعطال",
    "evap_cap": "تسرّب كبير: غطا البنزين",
    "weak_battery": "جهد ضعيف، والأقطاب بتحلّه",
    "battery_unfixed": "جهد ضعيف، والتنظيف ما بيحلّه",
    "voltage_unstable": "جهد متذبذب مع كود أبخرة",
    "misfire_trend": "اختلال بالأسطوانة ٢ قبل ما ينخزّن",
    "misfire_fixed": "كود اختلال مخزّن والعداد هادي",
    "gateway_fca": "بوابة أمان بترد 0x33",
    "airbag": "كود وسائد",
    "fan_fuse": "فيوز المروحة",
    "fan_fuse_repeat": "فيوز بينحرق مرة ثانية",
    "hybrid": "هايبرد بلا أعطال",
    "moving": "السيارة عم تمشي",
    "o2_connector": "فيشة حساس الأكسجين",
}


class ConnectIn(BaseModel):
    scenario: str | None = None
    port: str | None = None
    baud: int = 38400


class SymptomIn(BaseModel):
    text: str = ""


class PowertrainIn(BaseModel):
    value: Powertrain


class VerifyIn(BaseModel):
    attested: bool = False


class ClearIn(BaseModel):
    token: str
    phrase: str = ""
    accepted: bool = False


_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
# Peer addresses, not the Host header. "testclient" is Starlette's TestClient
# socket name; a real TCP peer is an IP and cannot claim that string.
_LOCAL_PEERS = {"127.0.0.1", "::1", "localhost", "testclient"}


def _peer_is_local(request: Request) -> bool:
    if request.client is None:
        return False
    return request.client.host in _LOCAL_PEERS


class SessionBox:
    def __init__(self, data_dir: Path, license_mode: LicenseMode) -> None:
        self.data_dir = data_dir
        self.lock = threading.Lock()
        self.operator_secret = secrets.token_urlsafe(32)
        self.audit = AuditLog(data_dir / "audit.jsonl")
        self.agent = Diagnostician(DtcDb(mode=license_mode), Guard(self.audit), data_dir)


def create_app(data_dir: Path, license_mode: LicenseMode = "internal") -> FastAPI:
    app = FastAPI(title="SEGATECH AutoMind")
    data_dir.mkdir(parents=True, exist_ok=True)
    app.state.box = SessionBox(data_dir, license_mode)

    @app.middleware("http")
    async def operator_gate(request: Request, call_next):
        local = _peer_is_local(request)
        if request.url.path.startswith("/api"):
            host = request.headers.get("host", "").rsplit(":", 1)[0].strip("[]")
            if not local or host not in _LOCAL_HOSTS:
                return JSONResponse({"detail": "الخدمة للابتوب المحلي فقط"}, status_code=403)
            if request.cookies.get("automind_session") != app.state.box.operator_secret:
                return JSONResponse({"detail": "الجلسة مو مربوطة بهالصفحة"}, status_code=403)
        response = await call_next(request)
        if local and (request.url.path == "/" or request.url.path.startswith("/static")):
            response.set_cookie(
                "automind_session",
                app.state.box.operator_secret,
                httponly=True,
                samesite="strict",
                path="/",
            )
        return response

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/scenarios")
    def scenarios() -> list[dict[str, str]]:
        with app.state.box.lock:
            return [{"id": name, "title_ar": SCENARIOS[name]} for name in scenario_names()]

    @app.post("/api/session")
    def connect(body: ConnectIn) -> dict[str, object]:
        with app.state.box.lock:
            return _connect(body)

    def _connect(body: ConnectIn) -> dict[str, object]:
        agent = _agent(app)
        try:
            if body.port:
                agent.connect_serial(body.port, body.baud)
            elif body.scenario:
                agent.connect_scenario(body.scenario)
            else:
                raise HTTPException(status_code=400, detail="اختَر سيناريو أو منفذ الدونغل")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (RuntimeError, TimeoutError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"connected": True, "scenario": agent.scenario}

    @app.post("/api/session/symptom")
    def set_symptom(body: SymptomIn) -> dict[str, str]:
        with app.state.box.lock:
            _agent(app).symptom = body.text
            return {"symptom": body.text}

    @app.post("/api/session/powertrain")
    def set_powertrain(body: PowertrainIn) -> dict[str, str]:
        with app.state.box.lock:
            _agent(app).powertrain_override = body.value
            return {"powertrain": body.value}

    @app.post("/api/session/scan")
    def scan():
        with app.state.box.lock:
            try:
                return _agent(app).scan()
            except RuntimeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/session")
    def session() -> dict[str, object]:
        with app.state.box.lock:
            agent = _agent(app)
            return {
            "connected": agent.link is not None,
            "scenario": agent.scenario,
            "symptom": agent.symptom,
            "powertrain_override": agent.powertrain_override,
            "scan": agent.last_scan,
            "verifications": agent.verifications,
            }

    @app.get("/api/repairs/{repair_id}")
    def repair(repair_id: str):
        found = get_guide(repair_id)
        if found is None:
            raise HTTPException(status_code=404, detail="إجراء غير معروف")
        return found

    @app.post("/api/session/repairs/{repair_id}/verify", response_model=VerificationView)
    def verify(repair_id: str, body: VerifyIn) -> VerificationView:
        with app.state.box.lock:
            try:
                return _agent(app).verify(repair_id, body.attested)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="إجراء غير معروف") from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/session/clear/challenge")
    def challenge():
        with app.state.box.lock:
            return _challenge()

    def _challenge():
        try:
            result = _agent(app).challenge_clear()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if isinstance(result, Decision):
            raise HTTPException(status_code=409, detail={"reasons_ar": result.reasons_ar})
        return result

    @app.post("/api/session/clear", response_model=ClearResult)
    def clear(body: ClearIn) -> ClearResult:
        with app.state.box.lock:
            try:
                return _agent(app).perform_clear(body.token, body.phrase, body.accepted)
            except RuntimeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/session/report")
    def report():
        with app.state.box.lock:
            try:
                return _agent(app).report()
            except RuntimeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/audit")
    def audit() -> dict[str, object]:
        with app.state.box.lock:
            log = app.state.box.audit
            ok, detail = log.verify()
            return {"ok": ok, "detail_ar": detail, "records": log.records()}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _agent(app: FastAPI) -> Diagnostician:
    return app.state.box.agent


def _license_mode() -> LicenseMode:
    mode = os.environ.get("AUTOMIND_LICENSE_MODE", "internal")
    if mode not in ("internal", "commercial"):
        return "internal"
    return mode


app = create_app(Path(os.environ.get("AUTOMIND_DATA", "data")), _license_mode())
