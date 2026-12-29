#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Thin CLI entrypoint for the Seven-Axis Experimental Feasibility Auditor."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
PKG_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from feasibility_gate_lab.intake_parser import CaseIntakeEngine, write_numbered_source_dump
from feasibility_gate_lab.lossless_packager import (
    audit_existing_outputs,
    build_canonical_deliverables,
    detect_contract_deliverables,
)
from feasibility_gate_lab.schedule_resource_solver import ScheduleResourceSolver
from feasibility_gate_lab.selftest_runner import run_adversarial_selftest
from feasibility_gate_lab.seven_axis_auditor import SevenAxisAuditor, render_feasibility_brief

STDOUT_BYTE_CAP = 2048


def _emit_compact(payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    encoded = raw.encode("utf-8")
    if len(encoded) > STDOUT_BYTE_CAP - 4:
        slim = {
            "ok": payload.get("ok", payload.get("selftest_ok", False)),
            "mode": payload.get("mode", "cli"),
            "case_id": payload.get("case_id"),
            "status": payload.get("status"),
            "summary": raw[: STDOUT_BYTE_CAP - 180],
        }
        raw = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write(raw + "\n")


def _resolve_paths(args: argparse.Namespace) -> tuple[Path, Path, Path, Path | None]:
    in_raw = args.case or args.input or "/input"
    in_path = Path(in_raw)
    out_raw = args.output or args.out or "/app/output"
    out_path = Path(out_raw)
    if out_path.suffix.lower() == ".json":
        result_override: Path | None = out_path
        out_dir = out_path.parent
    else:
        result_override = None
        out_dir = out_path
    work_dir = Path(args.work) if args.work else (out_dir / ".work_feasibility")
    return in_path, out_dir, work_dir, result_override


def _run_intake(in_path: Path, work_dir: Path) -> dict[str, Any]:
    engine = CaseIntakeEngine()
    bundle = engine.ingest(in_path)
    solver = ScheduleResourceSolver()
    solved = solver.solve(bundle)
    auditor = SevenAxisAuditor()
    audit_rep = auditor.audit(bundle, solved)

    work_dir.mkdir(parents=True, exist_ok=True)
    src_dump = write_numbered_source_dump(bundle, work_dir)
    rep_name, mat_name, path_delivs = detect_contract_deliverables(bundle.output_contract)
    deliv_map = {"report": rep_name, "matrix": mat_name, **path_delivs}
    brief_path = render_feasibility_brief(bundle, solved, audit_rep, work_dir, deliverable_files=deliv_map)
    parsed_json = work_dir / "parsed_bundle.json"
    parsed_json.write_text(
        json.dumps(
            {"bundle": bundle.to_dict(), "solved": solved.to_dict(), "audit": audit_rep.to_dict()},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    return {
        "ok": True,
        "mode": "intake",
        "case_id": bundle.case_id,
        "input_state": bundle.input_state,
        "sources": len(bundle.documents),
        "plans": len(solved.plan_results),
        "recommended": solved.recommended_version,
        "overall_verdict": audit_rep.overall_verdict,
        "brief": str(brief_path),
        "source_lines": str(src_dump),
        "parsed_bundle": str(parsed_json),
    }


def _run_audit(in_path: Path, out_dir: Path, work_dir: Path, autofix: bool) -> dict[str, Any]:
    engine = CaseIntakeEngine()
    bundle = engine.ingest(in_path)
    solver = ScheduleResourceSolver()
    solved = solver.solve(bundle)
    auditor = SevenAxisAuditor()
    audit_rep = auditor.audit(bundle, solved)
    res = audit_existing_outputs(bundle, solved, audit_rep, out_dir, work_dir, autofix=autofix)
    return {
        "ok": res.ok,
        "mode": "audit",
        "case_id": res.case_id,
        "status": res.status,
        "result_bytes": res.result_bytes,
        "missing_contract_keys": res.contract_missing_keys,
        "quotes": f"{res.quotes_verified}/{res.quotes_checked}",
        "blocker_synced": res.blocker_sync.get("synchronized"),
        "honesty_ok": res.prospective_honesty.get("passed"),
        "sampl_violations": res.sampl_violations,
        "issues": res.issues[:8],
    }


def _run_oneshot(in_path: Path, out_dir: Path, work_dir: Path, result_override: Path | None) -> dict[str, Any]:
    engine = CaseIntakeEngine()
    bundle = engine.ingest(in_path)
    solver = ScheduleResourceSolver()
    solved = solver.solve(bundle)
    auditor = SevenAxisAuditor()
    audit_rep = auditor.audit(bundle, solved)

    work_dir.mkdir(parents=True, exist_ok=True)
    write_numbered_source_dump(bundle, work_dir)
    rep_name, mat_name, path_delivs = detect_contract_deliverables(bundle.output_contract)
    deliv_map = {"report": rep_name, "matrix": mat_name, **path_delivs}
    render_feasibility_brief(bundle, solved, audit_rep, work_dir, deliverable_files=deliv_map)
    _, pkg_res = build_canonical_deliverables(bundle, solved, audit_rep, out_dir, work_dir, result_file_override=result_override)
    return {
        "ok": pkg_res.ok,
        "mode": "oneshot",
        "case_id": pkg_res.case_id,
        "status": pkg_res.status,
        "overall_verdict": audit_rep.overall_verdict,
        "recommended": solved.recommended_version,
        "result_bytes": pkg_res.result_bytes,
        "deliverables": deliv_map,
        "quotes": f"{pkg_res.quotes_verified}/{pkg_res.quotes_checked}",
        "issues": pkg_res.issues[:6],
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Seven-Axis Experimental Feasibility Gate CLI")
    ap.add_argument("command", nargs="?", choices=("intake", "audit", "oneshot"), default="oneshot")
    ap.add_argument("--input", default=None, help="Input directory containing case.json and source materials")
    ap.add_argument("--case", default=None, help="Explicit path to case.json or case directory")
    ap.add_argument("--work", default=None, help="Working directory for brief and parsed bundle")
    ap.add_argument("--output", "--out", dest="output", default=None, help="Output directory or result.json file path")
    ap.add_argument("--autofix", action="store_true", help="Backfill missing blockers/contract fields and compact losslessly")
    ap.add_argument("--selftest", action="store_true", help="Run adversarial self-test suite")
    return ap


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.selftest:
        report = run_adversarial_selftest(PKG_ROOT)
        _emit_compact(report)
        return 0 if report.get("selftest_ok") else 1

    in_path, out_dir, work_dir, result_override = _resolve_paths(args)
    if args.command == "intake":
        summary = _run_intake(in_path, work_dir)
        _emit_compact(summary)
        return 0
    if args.command == "audit":
        summary = _run_audit(in_path, out_dir, work_dir, autofix=args.autofix)
        _emit_compact(summary)
        return 0
    summary = _run_oneshot(in_path, out_dir, work_dir, result_override)
    _emit_compact(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
