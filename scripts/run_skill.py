#!/usr/bin/env python3
"""CLI driver for ShiyanFeasibilityGate (`shiyan-feasibility-gate`).

Subcommands / Modes:
  * `stage1`   : Turn-1 deterministic discrete-domain & Decimal resource solver.
                 Writes `/app/work/feasibility_brief.md` (<= 6.3 KB), `/app/work/numbered_sources.txt`,
                 `/app/work/stage1_ledger.json`, and companion CSVs (NEVER pre-writes empty `result.json`).
  * `finalize` : Turn-5 non-blocking (`exit 0`) `--autofix` contract sealer, quote back-reader,
                 Decimal sum verifier, prospective boundary guard, and <= 22,528 B packer.
  * `oneshot`  : Default single-command execution (`--input <dir> --output <dir>`) for CLI & 3-state smoke tests.
  * `--selftest`: Built-in 10-point offline adversarial self-verification suite.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_ROOT = Path(__file__).resolve().parent
if str(_SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_ROOT))

from shiyan_gate import PROSPECTIVE_BOUNDARY_STATEMENT  # noqa: E402
from shiyan_gate.contract_sealer import finalize_deliverables, resolve_status_token  # noqa: E402
from shiyan_gate.intake_parser import decode_json_file, open_workspace  # noqa: E402
from shiyan_gate.self_verify import execute_selftest  # noqa: E402
from shiyan_gate.verdict_synthesizer import (  # noqa: E402
    format_markdown_report,
    format_numbered_sources,
    format_stage1_brief,
    synthesize_stage1_ledger,
    write_companion_csvs,
)

_DEFAULT_INPUT = "/input"
_DEFAULT_WORK = "/app/work"
_DEFAULT_OUTPUT = "/app/output"


def _normalize_result_target(raw_output: str | None) -> Path:
    target = Path(raw_output or _DEFAULT_OUTPUT)
    return target.resolve() if target.suffix.lower() == ".json" else (target / "result.json").resolve()


def _slug_case_filename(raw_id: str, index: int) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw_id or "").strip()).strip("_")
    return f"{cleaned or f'extra_case_{index}'}.json"


def _evaluate_sibling_cases(extra_files: list[str], out_dir: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if not extra_files:
        return records
    sub_folder = out_dir / "cases"
    sub_folder.mkdir(parents=True, exist_ok=True)
    for pos, cfile in enumerate(extra_files, start=1):
        sub_ws = open_workspace(case_hint=cfile, input_hint=None)
        sub_ledger = synthesize_stage1_ledger(sub_ws)
        out_name = _slug_case_filename(sub_ws.case_id, pos)
        finalize_deliverables(workspace=sub_ws, stage1_ledger=sub_ledger, result_path=sub_folder / out_name, autofix=True)
        records.append(
            {
                "case_id": sub_ws.case_id or out_name,
                "status": sub_ledger.get("status"),
                "conclusion": sub_ledger.get("conclusion"),
                "recommended_version": sub_ledger.get("recommended_version"),
                "output_file": f"cases/{out_name}",
            }
        )
    return records


def _emit_last_resort_json(result_path: Path, case_arg: str | None, err_detail: str) -> None:
    case_dict: dict[str, Any] = {}
    if case_arg and Path(case_arg).is_file():
        decoded, _ = decode_json_file(Path(case_arg))
        if isinstance(decoded, dict):
            case_dict = decoded
    contract = case_dict.get("output_contract") if isinstance(case_dict.get("output_contract"), dict) else {}
    st = resolve_status_token("input_error", "malformed", contract)
    fallback_doc: dict[str, Any] = {
        "case_id": str(case_dict.get("case_id") or ""),
        "status": st,
        "status_reason": err_detail,
        "conclusion": "信息不足",
        "conclusion_code": "insufficient_information",
        "recommended_version": None,
        "summary": f"运行触发异常安全兜底（{err_detail}），未虚构任何实验参数或审查结论。",
        "prospective_boundary_note": PROSPECTIVE_BOUNDARY_STATEMENT,
        "checklist": [],
        "findings": [],
        "candidate_evaluations": [],
        "resources": {"counts": {"已具备": 0, "可外协": 0, "需采购": 0, "不具备": 0, "未知": 0}, "items": []},
        "estimates": {},
        "conflicts": [],
        "required_conditions": [],
        "evidence": [],
        "uncertainty": [{"kind": "runtime_fallback", "item": "driver", "detail": err_detail, "resolution": "检查输入目录与 JSON 格式后重跑。"}],
        "verification": [{"check": "graceful_fallback_emitted", "passed": True, "detail": err_detail}],
    }
    for k in contract:
        fallback_doc.setdefault(k, st if k == "status" else ([] if "array" in str(contract[k]).lower() else None))
    result_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = result_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(fallback_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(result_path)


def dispatch_stage(
    *,
    stage: str,
    case_arg: str | None,
    input_arg: str | None,
    work_dir: Path,
    output_arg: str | None,
    autofix: bool,
) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    result_path = _normalize_result_target(output_arg)
    out_dir = result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    ws = open_workspace(case_hint=case_arg, input_hint=input_arg)
    stage1_ledger = synthesize_stage1_ledger(ws)
    if ws.sibling_case_files and stage in {"stage1", "oneshot"}:
        multi = _evaluate_sibling_cases(ws.sibling_case_files, out_dir)
        if multi:
            stage1_ledger["multi_case"] = multi

    match stage:
        case "stage1":
            brief_text = format_stage1_brief(ws, stage1_ledger)
            sources_text = format_numbered_sources(ws)
            brief_file = work_dir / "feasibility_brief.md"
            sources_file = work_dir / "numbered_sources.txt"
            brief_file.write_text(brief_text, encoding="utf-8", newline="\n")
            sources_file.write_text(sources_text, encoding="utf-8", newline="\n")
            return {
                "stage": "stage1_ready",
                "case_id": stage1_ledger.get("case_id"),
                "input_state": ws.health_state,
                "deterministic_conclusion": stage1_ledger.get("conclusion"),
                "recommended_version": stage1_ledger.get("recommended_version"),
                "candidates_count": len(stage1_ledger.get("candidate_evaluations") or []),
                "findings_count": len(stage1_ledger.get("findings") or []),
                "conflicts_count": len(stage1_ledger.get("conflicts") or []),
                "brief_path": "/app/work/feasibility_brief.md",
                "brief_bytes": len(brief_text.encode("utf-8")),
                "numbered_sources_path": "/app/work/numbered_sources.txt",
                "result_json_prewritten": False,
                "next_action": "第2轮仅并行 read_file 读取 /app/work/feasibility_brief.md 与 /app/work/numbered_sources.txt（严禁写临时 .py 脚本）；第3轮直接 write_file 写 /app/output/run-review.md；第4轮直接 write_file 写 /app/output/result.json；第5轮运行 finalize --autofix 并结束。",
            }

        case "finalize":
            return finalize_deliverables(workspace=ws, stage1_ledger=stage1_ledger, result_path=result_path, autofix=autofix)

        case _:
            # Default oneshot CLI / 3-state smoke test execution
            (work_dir / "feasibility_brief.md").write_text(format_stage1_brief(ws, stage1_ledger), encoding="utf-8", newline="\n")
            (work_dir / "numbered_sources.txt").write_text(format_numbered_sources(ws), encoding="utf-8", newline="\n")
            (out_dir / "run-review.md").write_text(format_markdown_report(stage1_ledger), encoding="utf-8", newline="\n")
            result_path.write_text(json.dumps(stage1_ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            return finalize_deliverables(workspace=ws, stage1_ledger=stage1_ledger, result_path=result_path, autofix=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ShiyanFeasibilityGate deterministic 3-stage CLI")
    parser.add_argument("subcommand", nargs="?", choices=("stage1", "finalize", "oneshot"), default=None)
    parser.add_argument("--mode", choices=("stage1", "finalize", "oneshot"), default=None)
    parser.add_argument("--case", default=None, help="Path to case.json or case folder")
    parser.add_argument("--input", default=None, help="Path to input directory")
    parser.add_argument("--work", default=_DEFAULT_WORK, help="Scratch workspace directory")
    parser.add_argument("--output", "--out", dest="output", default=_DEFAULT_OUTPUT, help="Output directory or result.json path")
    parser.add_argument("--autofix", action="store_true", help="Enable non-destructive contract/quote/byte-cap autofix")
    parser.add_argument("--selftest", action="store_true", help="Run 10-point offline adversarial self-test")
    args, _ = parser.parse_known_args(argv)

    if args.selftest:
        ok, report = execute_selftest(_SCRIPTS_ROOT.parent, dispatch_stage)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    active_stage = args.subcommand or args.mode or "oneshot"
    case_arg = args.case
    input_arg = args.input
    if not case_arg and not input_arg:
        input_arg = _DEFAULT_INPUT
        if Path("/input/case.json").is_file():
            case_arg = "/input/case.json"

    result_path = _normalize_result_target(args.output)
    work_dir = Path(args.work or _DEFAULT_WORK).resolve()

    try:
        receipt = dispatch_stage(
            stage=active_stage,
            case_arg=case_arg,
            input_arg=input_arg,
            work_dir=work_dir,
            output_arg=args.output,
            autofix=bool(args.autofix or active_stage == "oneshot"),
        )
        print(json.dumps(receipt, ensure_ascii=False))
        return 0
    except Exception as exc:
        try:
            if active_stage != "stage1" and not result_path.is_file():
                _emit_last_resort_json(result_path, case_arg, f"{type(exc).__name__}:{exc}")
        except Exception:
            pass
        print(json.dumps({"stage": "emergency_fallback", "ok": False, "error": f"{type(exc).__name__}:{exc}"}, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
