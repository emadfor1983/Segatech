"""Command line for a simulated session, a real dongle, and the local page."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import uvicorn

from automind.agent.diagnostician import Diagnostician
from automind.guard.audit import AuditLog
from automind.guard.policy import Guard
from automind.knowledge.dtc_db import DtcDb


def main() -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", default=os.environ.get("AUTOMIND_DATA", "data"))
    parser = argparse.ArgumentParser(prog="automind", description="SEGATECH AutoMind", parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", parents=[common], help="افحص سيناريو واطبع الملخص")
    scan.add_argument("--scenario", default="evap_cap")
    scan.add_argument("--symptom", default="")

    serve = sub.add_parser("serve", parents=[common], help="صفحة الورشة على اللابتوب")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)

    sub.add_parser("audit-verify", parents=[common], help="افحص سلسلة سجل التدقيق")
    sub.add_parser("scenarios", parents=[common], help="السيناريوهات")

    args = parser.parse_args()
    if args.command == "serve":
        _serve(args)
        return
    if args.command == "scenarios":
        from automind.obd.simulator import scenario_names

        for name in scenario_names():
            print(name)
        return
    if args.command == "audit-verify":
        ok, detail = AuditLog(Path(args.data) / "audit.jsonl").verify()
        print(detail)
        raise SystemExit(0 if ok else 1)
    if args.command == "scan":
        _scan(args)
        return
    raise SystemExit(f"أمر غير معروف: {args.command}")


def _agent(data: str) -> Diagnostician:
    folder = Path(data)
    folder.mkdir(parents=True, exist_ok=True)
    mode = os.environ.get("AUTOMIND_LICENSE_MODE", "internal")
    if mode not in ("internal", "commercial"):
        mode = "internal"
    return Diagnostician(DtcDb(mode=mode), Guard(AuditLog(folder / "audit.jsonl")), folder)


def _scan(args: argparse.Namespace) -> None:
    agent = _agent(args.data)
    agent.symptom = args.symptom
    agent.connect_scenario(args.scenario)
    scan = agent.scan()
    print(f"VIN {scan.vin}  بوابة {scan.gateway.state}")
    if not scan.stored and not scan.pending:
        print("ما في أكواد")
    for code in scan.stored:
        print(f"مخزّن {code.code}  {code.title_ar}  [{code.severity}]")
        for cause in code.causes_ar:
            print(f"  - {cause}")
    for code in scan.pending:
        print(f"معلّق {code.code}  {code.title_ar}")
    for insight in scan.insights:
        print(f"{insight.level}: {insight.title_ar}")
    for action in scan.actions:
        print(f"خطوة: {action.title_ar}")
    if scan.clear_blockers_ar:
        print("المسح مو جاهز:")
        for reason in scan.clear_blockers_ar:
            print(f"  - {reason}")
    else:
        print("المسح جاهز للتأكيد")


def _serve(args: argparse.Namespace) -> None:
    os.environ["AUTOMIND_DATA"] = args.data
    uvicorn.run("automind.api.app:app", host=args.host, port=args.port, reload=False)
