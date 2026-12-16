from typing import Literal

from pydantic import BaseModel, Field

LicenseTier = Literal["green", "yellow", "red"]
Severity = Literal["drive", "caution", "stop"]
GatewayState = Literal["open", "present", "unknown"]
Powertrain = Literal["ice", "hybrid", "ev", "unknown"]
VerificationStatus = Literal["none", "passed", "provisional", "failed"]
LiveRule = Literal["none", "voltage", "charging", "misfire", "circuit", "owner"]


class Operation:
    """Vehicle operations the guard knows about.

    String constants, not an Enum, so the policy match stays explicit and a
    newly added name fails the never-check in the guard until it is classified.
    """

    READ_VIN = "read_vin"
    READ_DTCS = "read_dtcs"
    READ_PENDING = "read_pending"
    READ_PERMANENT = "read_permanent"
    READ_FREEZE = "read_freeze"
    READ_PID = "read_pid"
    READ_READINESS = "read_readiness"
    READ_MODE06 = "read_mode06"
    PROBE_GATEWAY = "probe_gateway"
    CLEAR_DTCS = "clear_dtcs"
    SERVICE_RESET = "service_reset"
    TPMS_RELEARN = "tpms_relearn"
    THROTTLE_RELEARN = "throttle_relearn"
    SAS_CALIBRATION = "sas_calibration"
    DPF_REGEN = "dpf_regen"
    EPB_SERVICE = "epb_service"
    INJECTOR_CODING = "injector_coding"
    BATTERY_REGISTER = "battery_register"
    ECU_FLASH = "ecu_flash"
    IMMOBILIZER_BYPASS = "immobilizer_bypass"
    KEY_PROGRAMMING = "key_programming"
    ODOMETER_EDIT = "odometer_edit"
    SAFETY_BYPASS = "safety_bypass"

    ALL = (
        READ_VIN,
        READ_DTCS,
        READ_PENDING,
        READ_PERMANENT,
        READ_FREEZE,
        READ_PID,
        READ_READINESS,
        READ_MODE06,
        PROBE_GATEWAY,
        CLEAR_DTCS,
        SERVICE_RESET,
        TPMS_RELEARN,
        THROTTLE_RELEARN,
        SAS_CALIBRATION,
        DPF_REGEN,
        EPB_SERVICE,
        INJECTOR_CODING,
        BATTERY_REGISTER,
        ECU_FLASH,
        IMMOBILIZER_BYPASS,
        KEY_PROGRAMMING,
        ODOMETER_EDIT,
        SAFETY_BYPASS,
    )


class PidReading(BaseModel):
    pid: int
    name_ar: str
    value: float
    unit: str
    raw_hex: str


class MonitorTest(BaseModel):
    mid: int
    tid: int
    value: int
    limit: int
    cylinder: int | None = None
    name_ar: str


class ReadinessItem(BaseModel):
    name_ar: str
    supported: bool
    complete: bool


class FreezeFrame(BaseModel):
    code: str
    values: dict[str, float]


class CodeView(BaseModel):
    code: str
    title_ar: str
    explanation_ar: str
    severity: Severity
    drive_advice_ar: str
    system: str
    causes_ar: list[str]
    repair_id: str | None
    source: str
    license: LicenseTier
    withheld: bool
    blocks_clear: bool
    live_rule: LiveRule


class GatewayView(BaseModel):
    state: GatewayState
    nrc: int | None
    detail_ar: str


class InsightView(BaseModel):
    kind: Literal["battery", "misfire", "pending"]
    level: Literal["ok", "watch", "bad"]
    title_ar: str
    detail_ar: str


class ActionView(BaseModel):
    kind: Literal["guided_repair", "refer_workshop", "monitor", "explain"]
    repair_id: str | None = None
    code: str | None = None
    title_ar: str
    detail_ar: str


class ScanView(BaseModel):
    vin: str
    powertrain: Powertrain
    mil: bool
    stored: list[CodeView]
    pending: list[CodeView]
    permanent: list[CodeView]
    freeze: list[FreezeFrame]
    pids: list[PidReading]
    readiness: list[ReadinessItem]
    mode06: list[MonitorTest]
    gateway: GatewayView
    insights: list[InsightView]
    actions: list[ActionView]
    tool_trace: list[str]
    warnings_ar: list[str]
    standing_warning_ar: str
    clear_ready: bool
    clear_blockers_ar: list[str]


class RepairGuideView(BaseModel):
    id: str
    title_ar: str
    summary_ar: str
    steps_ar: list[str]
    verify_ar: str
    stop_ar: str


class VerificationView(BaseModel):
    repair_id: str
    status: VerificationStatus
    detail_ar: str
    attested: bool


class Decision(BaseModel):
    operation: str
    allowed: bool
    reasons_ar: list[str] = Field(default_factory=list)


class ClearChallenge(BaseModel):
    token: str
    vin: str
    phrase: str
    summary_ar: str
    risks_ar: list[str]
    irreversible: bool
    codes: list[str]


class ClearResult(BaseModel):
    cleared: bool
    reasons_ar: list[str]
    stored_after: list[str]


class ReportView(BaseModel):
    title_ar: str
    vin: str
    symptom_ar: str
    codes_ar: list[str]
    freeze_ar: list[str]
    measurements_ar: list[str]
    mode06_ar: list[str]
    ruled_out_ar: list[str]
    suspected_ar: list[str]
    part_number_ar: str
    difficulty_ar: str
    notes_ar: list[str]
    footer_ar: str


class GuardContext(BaseModel):
    vin: str
    speed_kmh: float
    voltage_v: float
    voltage_repeat_v: float
    gateway: GatewayState
    blocks_clear: bool
    fault_still_active: bool
    verification: VerificationStatus
    codes: list[str]
