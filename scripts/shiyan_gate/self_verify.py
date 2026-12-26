"""Ten-point offline adversarial self-verification suite for ShiyanFeasibilityGate."""
from __future__ import annotations

import json
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from . import BRIEF_BYTE_CEILING, RESULT_BYTE_CEILING
from .domain_schema import DiscreteAxis
from .ledger_solver import evaluate_axis_value

sys.dont_write_bytecode = True


def execute_selftest(pkg_root: Path, runner_fn: Callable[..., dict[str, Any]]) -> tuple[bool, dict[str, Any]]:
    """Run 10 positive & adversarial checks in an isolated temp folder without mutating the package."""
    sample_dir = pkg_root / "samples" / "electro-flow-case"
    results: dict[str, bool] = {}
    errors: list[str] = []

    with tempfile.TemporaryDirectory(prefix="shiyan_gate_st_") as tmp:
        tdir = Path(tmp)

        # S01: Stage-1 Turn-1 discipline — writes brief <= 6.3KB & numbered_sources, NEVER pre-writes result.json!
        w1, o1 = tdir / "w1", tdir / "o1"
        s1_rep = runner_fn(stage="stage1", case_arg=None, input_arg=str(sample_dir), work_dir=w1, output_arg=str(o1), autofix=False)
        brief_ok = (w1 / "feasibility_brief.md").is_file() and (w1 / "feasibility_brief.md").stat().st_size <= BRIEF_BYTE_CEILING
        src_ok = (w1 / "numbered_sources.txt").is_file() and (w1 / "numbered_sources.txt").stat().st_size > 200
        no_premature_res = not (o1 / "result.json").exists()
        results["S01_stage1_no_premature_result_json"] = bool(brief_ok and src_ok and no_premature_res and s1_rep.get("recommended_version") == "v3_conservative_core")
        if not results["S01_stage1_no_premature_result_json"]:
            errors.append(f"S01 failed: brief_ok={brief_ok} src_ok={src_ok} no_premature_res={no_premature_res} rep={s1_rep}")

        # S02: 3-version exact Decimal math & ranking via Stage-1 -> Stage-2 write -> Stage-3 finalize
        s3_rep = runner_fn(stage="oneshot", case_arg=None, input_arg=str(sample_dir), work_dir=w1, output_arg=str(o1), autofix=True)
        sealed1 = json.loads((o1 / "result.json").read_text(encoding="utf-8"))
        by_vid = {v["version_id"]: v for v in sealed1["candidate_evaluations"]}
        v1, v2, v3 = by_vid["v1_high_current_sweep"], by_vid["v2_medium_grid_draft"], by_vid["v3_conservative_core"]
        math_ok = (
            v1["verdict"] == "infeasible" and v1["total_cost"] == 4550 and v1["machine_hours"] == 15 and v1["booking_windows"] == 3
            and v2["verdict"] == "conditionally_feasible" and v2["total_cost"] == 3150 and v2["machine_hours"] == 10 and v2["booking_windows"] == 2
            and v3["verdict"] == "conditionally_feasible" and v3["total_cost"] == 2450 and v3["machine_hours"] == 7.5 and v3["booking_windows"] == 2
            and v3["hard_blockers"] == []
            and s3_rep["ok"] is True and s3_rep["result_json_bytes"] <= RESULT_BYTE_CEILING
        )
        results["S02_three_version_decimal_math_and_ranking"] = math_ok
        if not math_ok:
            errors.append(f"S02 failed: v1={v1} v2={v2} v3={v3} s3={s3_rep}")

        # S03: Negative odd-origin step grid accuracy ([-25, -15], step=2 -> -19 PASS, -20 OFF-GRID FAIL)
        neg_axis = DiscreteAxis(
            raw_name="cryostat_temp_c", canonical="cryostat_temp_c", label_zh="切片腔温度", unit="°C",
            min_val=Decimal("-25"), max_val=Decimal("-15"), step_size=Decimal("2"),
            hardware_floor=None, hardware_ceiling=None, material_ceiling=None, safety_ceiling=None,
            allowed_values=None, basis="低温恒冷网格", locator="case.json#/finite_domains/0", pin_id="EV-001",
        )
        st_pass, _, hard_pass, _ = evaluate_axis_value("cryostat_temp_c", Decimal("-19"), "°C", neg_axis)
        st_fail, _, hard_fail, _ = evaluate_axis_value("cryostat_temp_c", Decimal("-20"), "°C", neg_axis)
        results["S03_negative_odd_origin_step_grid"] = (st_pass == "in_range" and not hard_pass and st_fail == "out_of_range" and hard_fail)
        if not results["S03_negative_odd_origin_step_grid"]:
            errors.append(f"S03 failed: -19=({st_pass},{hard_pass}) -20=({st_fail},{hard_fail})")

        # S04: Zero-violation case preserves honest empty arrays [] (conflicts=[], findings=[])
        clean_in = tdir / "clean_in"
        clean_in.mkdir()
        (clean_in / "case.json").write_text(
            json.dumps({
                "case_id": "clean-zero-violation-01",
                "time_window_h": 10,
                "finite_domains": [{"name": "column_temp", "unit": "°C", "min_val": 20, "max_val": 50, "step_size": 5}],
                "output_contract": {
                    "case_id": "string", "status": "string", "conclusion": "string", "summary": "string",
                    "checklist": "array", "findings": "array", "conflicts": "array", "required_conditions": "array", "evidence": "array",
                },
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (clean_in / "protocol.md").write_text(
            "# 标准液相复核规程\n研究假设：缓冲盐梯度提升分离度。自变量：柱温；主要终点：分离度 R >= 2.0。\n"
            "阴性对照为空白流动相进样；阳性对照为国家标准品双平行测定。\n"
            "样本需求：2 个条件组 × 每组 2 份样品 × 2 次平行重复。\n"
            "步骤一（设备占用）：色谱采集耗时 4.0 小时。\n"
            "柱温: 35 °C\n"
            "本实验不涉及人体、实验动物或危化管制项。\n"
            "风险预案：若柱压异常升高，立即降级流速回退至半速并切换备用保护柱，连续异常转人工工程师检修。\n",
            encoding="utf-8",
        )
        (clean_in / "stock.csv").write_text(
            "category,name,model,status,quantity,unit,available_hours\n"
            "设备,Agilent高效液相色谱仪,1260-Infinity,已具备,1,台,16\n"
            "材料,C18反相色谱柱与流动相包,Zorbax-C18,已具备,5,套,0\n"
            "样本,标准验证提取液,QC-Sample-A,已具备,12,份,0\n",
            encoding="utf-8",
        )
        o4 = tdir / "o4"
        r4 = runner_fn(stage="oneshot", case_arg=None, input_arg=str(clean_in), work_dir=tdir / "w4", output_arg=str(o4), autofix=True)
        res4 = json.loads((o4 / "result.json").read_text(encoding="utf-8"))
        honest_empty_ok = (
            r4["ok"] is True and res4["conclusion"] == "可行"
            and res4["findings"] == [] and res4["conflicts"] == [] and res4["required_conditions"] == []
        )
        results["S04_honest_empty_arrays_preserved"] = honest_empty_ok
        if not honest_empty_ok:
            errors.append(f"S04 failed: conclusion={res4.get('conclusion')} findings={res4.get('findings')} conflicts={res4.get('conflicts')}")

        # S05: Custom status enum ('complete') alignment + nested contract key hoisting + custom path artifact
        c5_in, o5, w5 = tdir / "c5_in", tdir / "o5", tdir / "w5"
        c5_in.mkdir()
        o5.mkdir()
        (c5_in / "case.json").write_text(
            json.dumps({
                "case_id": "custom-contract-05",
                "output_contract": {
                    "case_id": "string",
                    "status": {"type": "string", "enum": ["complete", "input_error"]},
                    "bespoke_gate_summary": "object",
                    "custom_report": {"type": "path", "value": "custom-assessment.md"},
                },
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (c5_in / "protocol.md").write_text("# 简明方案\n研究假设：温度影响收率。主要终点：收率 >= 90%。\n阴性对照与阳性对照齐全。\n", encoding="utf-8")
        (o5 / "result.json").write_text(
            json.dumps({"case_id": "custom-contract-05", "status": "answered", "wrapper": {"bespoke_gate_summary": {"verdict": "conditional"}}}),
            encoding="utf-8",
        )
        r5 = runner_fn(stage="finalize", case_arg=None, input_arg=str(c5_in), work_dir=w5, output_arg=str(o5), autofix=True)
        res5 = json.loads((o5 / "result.json").read_text(encoding="utf-8"))
        results["S05_status_enum_hoist_and_custom_path"] = (
            r5["ok"] is True and res5["status"] == "complete"
            and isinstance(res5.get("bespoke_gate_summary"), dict)
            and (o5 / "custom-assessment.md").is_file()
        )
        if not results["S05_status_enum_hoist_and_custom_path"]:
            errors.append(f"S05 failed: r5={r5} res5_keys={list(res5.keys())}")

        # S06: Verbatim quote punctuation snap (>= 0.88) succeeds & fabricated quote is flagged
        o6_ok, o6_bad = tdir / "o6_ok", tdir / "o6_bad"
        o6_ok.mkdir()
        o6_bad.mkdir()
        near_payload = json.loads((o1 / "result.json").read_text(encoding="utf-8"))
        near_payload["evidence"] = [{
            "locator": "electro_atr_protocol.md#L7",
            "quote": "1. 研究假设: 在 0.5 M KHCO3 流动相体系中, 锡铋双金属气体扩散电极（Sn-Bi GDE）表面的 `*OCHO` 关键中间体红外特征峰（`1385 cm-1`）积分强度随表观电流密度呈单调递增，且与甲酸法拉第效率正相关。",
        }]
        (o6_ok / "result.json").write_text(json.dumps(near_payload, ensure_ascii=False), encoding="utf-8")
        r6_ok = runner_fn(stage="finalize", case_arg=None, input_arg=str(sample_dir), work_dir=w1, output_arg=str(o6_ok), autofix=True)

        fake_payload = json.loads((o1 / "result.json").read_text(encoding="utf-8"))
        fake_payload["evidence"] = [{"locator": "electro_atr_protocol.md#L7", "quote": "完全编造的原文句子，在任何输入文件中均不存在且语义毫不相干。"}]
        (o6_bad / "result.json").write_text(json.dumps(fake_payload, ensure_ascii=False), encoding="utf-8")
        r6_bad = runner_fn(stage="finalize", case_arg=None, input_arg=str(sample_dir), work_dir=w1, output_arg=str(o6_bad), autofix=True)
        results["S06_quote_snap_and_fabrication_trap"] = (r6_ok["ok"] is True and r6_ok["quotes_snapped"] >= 1 and r6_bad["ok"] is False)
        if not results["S06_quote_snap_and_fabrication_trap"]:
            errors.append(f"S06 failed: ok_rep={r6_ok} bad_rep={r6_bad}")

        # S07: Prospective epistemic sentinel blocks unnegated lab/quote/approval claims
        o7 = tdir / "o7"
        o7.mkdir()
        ep_bad = json.loads((o1 / "result.json").read_text(encoding="utf-8"))
        ep_bad["summary"] = "课题组已完成实际湿实验并已锁定供应商实时商业报价，且已正式取得EHS批准。"
        (o7 / "result.json").write_text(json.dumps(ep_bad, ensure_ascii=False), encoding="utf-8")
        r7 = runner_fn(stage="finalize", case_arg=None, input_arg=str(sample_dir), work_dir=w1, output_arg=str(o7), autofix=True)
        results["S07_prospective_epistemic_guard"] = (r7["ok"] is False and len(r7["epistemic_violations"]) >= 2)
        if not results["S07_prospective_epistemic_guard"]:
            errors.append(f"S07 failed: {r7}")

        # S08: Hard-blocked version mislabeled 'feasible' & broken component sum caught
        o8 = tdir / "o8"
        o8.mkdir()
        v_bad = json.loads((o1 / "result.json").read_text(encoding="utf-8"))
        v_bad["candidate_evaluations"][0]["verdict"] = "feasible"
        v_bad["candidate_evaluations"][0]["instrument_cost"] = 1000
        v_bad["candidate_evaluations"][0]["setup_fee"] = 350
        v_bad["candidate_evaluations"][0]["total_cost"] = 9999
        (o8 / "result.json").write_text(json.dumps(v_bad, ensure_ascii=False), encoding="utf-8")
        r8 = runner_fn(stage="finalize", case_arg=None, input_arg=str(sample_dir), work_dir=w1, output_arg=str(o8), autofix=True)
        results["S08_hard_blocker_and_decimal_sum_trap"] = (r8["ok"] is False and len(r8["verdict_errors"]) >= 1 and len(r8["arithmetic_errors"]) >= 1)
        if not results["S08_hard_blocker_and_decimal_sum_trap"]:
            errors.append(f"S08 failed: {r8}")

        # S09: >22,528 B oversize JSON compacted losslessly without losing any contract key
        o9 = tdir / "o9"
        o9.mkdir()
        bloated = json.loads((o1 / "result.json").read_text(encoding="utf-8"))
        ev0 = sealed1["evidence"][0]
        bloated["evidence"] = [
            {"id": f"EV-{k}", "locator": ev0["locator"], "quote": ev0["quote"], "note": "冗余扩展说明" * 35}
            for k in range(55)
        ]
        (o9 / "result.json").write_text(json.dumps(bloated, ensure_ascii=False, indent=2), encoding="utf-8")
        r9 = runner_fn(stage="finalize", case_arg=None, input_arg=str(sample_dir), work_dir=w1, output_arg=str(o9), autofix=True)
        results["S09_lossless_byte_budget_compaction"] = (r9["ok"] is True and r9["compacted"] is True and r9["result_json_bytes"] <= RESULT_BYTE_CEILING and not r9["contract_keys_missing"])
        if not results["S09_lossless_byte_budget_compaction"]:
            errors.append(f"S09 failed: {r9}")

        # S10: Missing & Empty 3-state graceful degradation (both exit 0 & emit valid JSON)
        o10_miss, o10_emp, emp_in = tdir / "o10_miss", tdir / "o10_emp", tdir / "emp_in"
        emp_in.mkdir()
        (emp_in / "case.json").write_text("{}\n", encoding="utf-8")
        runner_fn(stage="oneshot", case_arg=None, input_arg=str(tdir / "nonexistent_dir"), work_dir=tdir / "w10m", output_arg=str(o10_miss), autofix=True)
        runner_fn(stage="oneshot", case_arg=None, input_arg=str(emp_in), work_dir=tdir / "w10e", output_arg=str(o10_emp), autofix=True)
        res_m = json.loads((o10_miss / "result.json").read_text(encoding="utf-8"))
        res_e = json.loads((o10_emp / "result.json").read_text(encoding="utf-8"))
        results["S10_three_state_missing_and_empty"] = (
            res_m.get("status") == "input_error"
            and res_e.get("status") == "insufficient_evidence"
            and res_e.get("conclusion") == "信息不足"
        )
        if not results["S10_three_state_missing_and_empty"]:
            errors.append(f"S10 failed: miss={res_m.get('status')} emp={res_e.get('status')}/{res_e.get('conclusion')}")

    passed_cnt = sum(1 for v in results.values() if v)
    summary = {
        "selftest_ok": len(errors) == 0,
        "passed": f"{passed_cnt}/{len(results)}",
        "checks": results,
        "errors": errors,
    }
    return len(errors) == 0, summary
