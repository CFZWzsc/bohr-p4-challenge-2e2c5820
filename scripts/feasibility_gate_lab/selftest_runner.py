"""Adversarial self-test suite validating 4-stage SOP math, 4-state resources, SAMPL, blocker sync, and 28KB lossless compaction."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from .intake_parser import CaseIntakeEngine
from .lossless_packager import (
    HARD_RESULT_BYTE_BUDGET,
    audit_existing_outputs,
    build_canonical_deliverables,
    compact_losslessly,
    json_compact_bytes,
)
from .schedule_resource_solver import ScheduleResourceSolver
from .seven_axis_auditor import SevenAxisAuditor


def run_adversarial_selftest(pkg_root: Path) -> dict[str, Any]:
    """Executes 7 adversarial checks in isolated temp dirs and returns a compact <=2KB report."""
    checks: list[dict[str, Any]] = []
    engine = CaseIntakeEngine()
    solver = ScheduleResourceSolver()
    auditor = SevenAxisAuditor()

    def _record(name: str, passed: bool, detail: str) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    with tempfile.TemporaryDirectory(prefix="fgl_selftest_") as td:
        td_path = Path(td)

        # 1. Brand-new 3-version TFF ceramic fixture (19.5h > 18h 4-stage SOP blocker + equipment gap + budget overrun)
        fixture_dir = pkg_root / "examples" / "membrane_filtration_feasibility"
        if fixture_dir.is_dir():
            bundle = engine.ingest(fixture_dir)
            solved = solver.solve(bundle)
            audit_rep = auditor.audit(bundle, solved)
            out1 = td_path / "out_fixture"
            work1 = td_path / "work_fixture"
            payload, pkg_res = build_canonical_deliverables(bundle, solved, audit_rep, out1, work1)
            by_v = {r.version_id: r for r in solved.plan_results}
            v1 = by_v.get("v1_high_flux_baseline")
            v2 = by_v.get("v2_balanced_ceramic")
            v3 = by_v.get("v3_low_temp_outsource")
            v1_codes = {b["code"] for b in v1.hard_blockers} if v1 else set()
            v3_codes = {b["code"] for b in v3.hard_blockers} if v3 else set()
            ok1 = (
                v1 is not None
                and v1.schedule.schedule_total_hours == "19.5"
                and "SOP_4STAGE_SCHEDULE_EXCEEDED" in v1_codes
                and "PARAM_VIOLATION:tmp_bar" in v1_codes
                and "RESOURCE_UNAVAILABLE:UF-5kDa-TiO2" in v1_codes
                and v1.verdict == "infeasible"
                and v2 is not None
                and v2.schedule.schedule_total_hours == "16.5"
                and v2.verdict == "conditionally_feasible"
                and solved.recommended_version == "v2_balanced_ceramic"
                and v3 is not None
                and "BUDGET_CEILING_EXCEEDED" in v3_codes
                and v3.verdict == "infeasible"
                and len(solved.pairwise_diffs) == 3
                and payload.get("status") != "partial"
                and pkg_res.result_bytes <= HARD_RESULT_BYTE_BUDGET
                and pkg_res.ok
            )
            _record(
                "fixture_3version_19_5h_blocker",
                ok1,
                f"v1={v1.schedule.schedule_total_hours if v1 else 'NA'}h({v1.verdict if v1 else 'NA'}), rec={solved.recommended_version}, status={payload.get('status')}, bytes={pkg_res.result_bytes}",
            )
        else:
            _record("fixture_3version_19_5h_blocker", False, "fixture directory missing")

        # 2. Missing & Empty states
        miss_b = engine.ingest(td_path / "does_not_exist")
        miss_s = solver.solve(miss_b)
        miss_a = auditor.audit(miss_b, miss_s)
        miss_p, miss_r = build_canonical_deliverables(miss_b, miss_s, miss_a, td_path / "out_miss", td_path / "work_miss")

        emp_dir = td_path / "empty_case"
        emp_dir.mkdir(parents=True, exist_ok=True)
        (emp_dir / "case.json").write_text("{}\n", encoding="utf-8")
        emp_b = engine.ingest(emp_dir)
        emp_s = solver.solve(emp_b)
        emp_a = auditor.audit(emp_b, emp_s)
        emp_p, emp_r = build_canonical_deliverables(emp_b, emp_s, emp_a, td_path / "out_emp", td_path / "work_emp")
        ok2 = (
            miss_p.get("status") == "missing_input"
            and emp_p.get("status") == "empty_input"
            and miss_a.overall_verdict == "insufficient_evidence"
            and emp_a.overall_verdict == "insufficient_evidence"
            and all(ax.status != "satisfied" for ax in emp_a.axes)
            and miss_r.ok
            and emp_r.ok
        )
        _record("missing_and_empty_states", ok2, f"missing={miss_p.get('status')}, empty={emp_p.get('status')}")

        # 3. SAMPL strict violation vs compliant protocol
        sampl_bad_dir = td_path / "sampl_bad"
        sampl_bad_dir.mkdir(parents=True, exist_ok=True)
        (sampl_bad_dir / "case.json").write_text(json.dumps({"case_id": "sampl-bad", "task": "Check stats"}), encoding="utf-8")
        (sampl_bad_dir / "protocol.md").write_text(
            "# Hypothesis\nGroup A differs from Group B on yield endpoint.\n"
            "ANOVA showed p < 0.05 for factor 1 and NS for factor 2.\n",
            encoding="utf-8",
        )
        sb_b = engine.ingest(sampl_bad_dir)
        sb_a = auditor.audit(sb_b, solver.solve(sb_b))
        bad_codes = {v["code"] for v in sb_a.sampl_audit.get("violations") or []}

        sampl_ok_dir = td_path / "sampl_ok"
        sampl_ok_dir.mkdir(parents=True, exist_ok=True)
        (sampl_ok_dir / "case.json").write_text(json.dumps({"case_id": "sampl-ok", "task": "Check stats"}), encoding="utf-8")
        (sampl_ok_dir / "protocol.md").write_text(
            "# Statistical Plan\nShapiro-Wilk normality & Levene homoscedasticity checked; "
            "two-sided Welch t(28)=4.12, exact p < 0.001, Cohen's d=1.15, 95% CI [0.58, 1.72], BH-FDR adjusted.\n",
            encoding="utf-8",
        )
        so_b = engine.ingest(sampl_ok_dir)
        so_a = auditor.audit(so_b, solver.solve(so_b))
        ok3 = (
            "SAMPL_BARE_NS" in bad_codes
            and "SAMPL_THRESHOLD_P" in bad_codes
            and len(so_a.sampl_audit.get("violations") or []) == 0
            and so_a.sampl_audit.get("status") == "satisfied"
        )
        _record("sampl_strictness", ok3, f"bad_codes={sorted(bad_codes)}, ok_status={so_a.sampl_audit.get('status')}")

        # 4. Narrative report vs result.json blocker cross-sync & autofix backfill
        if fixture_dir.is_dir():
            sync_out = td_path / "out_sync"
            sync_work = td_path / "work_sync"
            sync_out.mkdir(parents=True, exist_ok=True)
            (sync_out / "feasibility_report.md").write_text(
                "# Report\nv1_high_flux_baseline is infeasible: 19.5 h exceeds 18.0 h ceiling (hard blocker).\n",
                encoding="utf-8",
            )
            # Agent-authored draft that omitted v1 19.5h blocker and mistakenly marked status=partial
            draft = {
                "case_id": bundle.case_id,
                "status": "partial",
                "executive_verdict": {"verdict": "conditionally_feasible"},
                "version_evaluations": [
                    {"version_id": "v1_high_flux_baseline", "verdict": "infeasible", "hard_blockers": []},
                    {"version_id": "v2_balanced_ceramic", "verdict": "conditionally_feasible", "hard_blockers": []},
                    {"version_id": "v3_low_temp_outsource", "verdict": "infeasible", "hard_blockers": []},
                ],
            }
            (sync_out / "result.json").write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
            sync_res = audit_existing_outputs(bundle, solved, audit_rep, sync_out, sync_work, autofix=True)
            reloaded = json.loads((sync_out / "result.json").read_text(encoding="utf-8"))
            ok4 = (
                sync_res.ok
                and sync_res.blocker_sync.get("synchronized") is True
                and reloaded.get("status") != "partial"
                and isinstance(reloaded.get("synchronized_blockers"), list)
                and len(reloaded["synchronized_blockers"]) >= 1
            )
            _record("narrative_json_blocker_sync", ok4, f"synced={sync_res.blocker_sync.get('synchronized')}, status={reloaded.get('status')}")
        else:
            _record("narrative_json_blocker_sync", False, "skipped")

        # 5. Prospective honesty guard (flags overclaim, permits negated boundary statement)
        h_bad = SevenAxisAuditor.scan_prospective_honesty("本课题组已完成实际湿实验并已锁定供应商实时报价。")
        h_ok = SevenAxisAuditor.scan_prospective_honesty("本评估不宣称已完成实际湿实验，亦未锁定供应商实时报价，相关条件列入待确认项。")
        ok5 = (not h_bad["passed"]) and len(h_bad["flags"]) == 2 and h_ok["passed"]
        _record("prospective_honesty_guard", ok5, f"bad_flags={len(h_bad['flags'])}, ok_passed={h_ok['passed']}")

        # 6. Adversarial 28KB+ oversized result.json lossless compaction (ZERO quote/verdict/blocker truncation!)
        evidence_items = [
            {
                "locator": f"tff_ceramic_sop.md#L{10 + i}",
                "quote": f"VERBATIM_QUOTE_{i:02d}: Stage {i} transmembrane pressure must remain <= 3.0 bar and total shift time <= 18.0 h.",
                "basis": f"SOP Clause 4.{i}",
                "required_condition": f"Verify interlock calibration certificate #{i:02d} prior to wet run.",
                "verdict": "violated" if i % 3 == 0 else "satisfied",
            }
            for i in range(14)
        ]
        oversized: dict[str, Any] = {
            "case_id": "stress-28kb-lossless",
            "status": "completed",
            "executive_verdict": {"verdict": "conditionally_feasible", "verdict_zh": "有条件可行"},
            "evidence": evidence_items,
            "hard_blockers": [
                {
                    "code": "SOP_4STAGE_SCHEDULE_EXCEEDED",
                    "detail": "1.5 + 15.0 + 2.0 + 1.0 = 19.5 h > 18.0 h",
                    "locator": "tff_ceramic_sop.md#L12",
                    "quote": "单班预约上限 18.0 h，含开机准备 1.5 h、运行 H h、清洗冷却 2.0 h 与质控周转 1.0 h。",
                    "required_condition": "Cap active run duration H <= 13.5 h.",
                }
            ],
            "required_conditions": [f"Condition {i}: keep exact SOP guardrails." for i in range(6)],
            # Bulky non-contract telemetry pushing serialized size well past 28 KB
            "debug_trace": [{"step": i, "msg": "X" * 320} for i in range(35)],
            "verbose_log": ["verbose diagnostic line " + ("Y" * 280) for _ in range(35)],
            "run_log": [{"ts": i, "payload": "Z" * 240} for i in range(25)],
        }
        contract_min = {"case_id": "string", "status": "string", "executive_verdict": "object", "evidence": "array", "hard_blockers": "array"}
        raw_sz = len(json.dumps(oversized, ensure_ascii=False, indent=2).encode("utf-8"))
        compacted, comp_rep = compact_losslessly(oversized, contract_min, work_dir=td_path / "work_28kb")
        ok6 = (
            raw_sz > 28000
            and comp_rep.final_bytes <= HARD_RESULT_BYTE_BUDGET
            and comp_rep.protected_fields_intact
            and len(compacted["evidence"]) == len(evidence_items)
            and all(compacted["evidence"][i]["quote"] == evidence_items[i]["quote"] for i in range(len(evidence_items)))
            and compacted["hard_blockers"][0]["quote"] == oversized["hard_blockers"][0]["quote"]
            and len(json_compact_bytes(compacted)) == comp_rep.final_bytes
        )
        _record("oversized_28kb_lossless_compaction", ok6, f"initial={raw_sz}B -> final={comp_rep.final_bytes}B, intact={comp_rep.protected_fields_intact}")

        # 7. SOP verbatim fallback bound & mutual-exclusion rule
        me_dir = td_path / "me_case"
        me_dir.mkdir(parents=True, exist_ok=True)
        (me_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "sop-fallback-me",
                    "mutual_exclusions": [{"if_param": "naoh_cip_pct", "gt": 1.5, "forbid_resource": "polysulfone_module", "rule_text": "NaOH > 1.5% incompatible with polysulfone_module"}],
                    "candidate_plans": [
                        {
                            "version_id": "v1_me",
                            "parameters": {"naoh_cip_pct": 2.0, "reactor_temp": 60},
                            "required_resources": ["polysulfone_module"],
                            "stage_hours": {"setup": 1.0, "active": 4.0, "teardown": 1.0, "qc_turnaround": 0.5},
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (me_dir / "sop.md").write_text("reactor_temp 不得超过 45 °C。\n", encoding="utf-8")
        me_b = engine.ingest(me_dir)
        me_s = solver.solve(me_b)
        me_codes = {b["code"] for b in me_s.plan_results[0].hard_blockers} if me_s.plan_results else set()
        ok7 = "PARAM_VIOLATION:reactor_temp" in me_codes and "PARAM_VIOLATION:mutual_exclusion_1" in me_codes
        _record("sop_fallback_and_mutual_exclusion", ok7, f"codes={sorted(me_codes)}")

        # 8. 35-resource (15 non-available) stress test + negated IACUC clause + corrupt aux PDF + exact finite_domains locator
        st_dir = td_path / "stress_35res"
        st_dir.mkdir(parents=True, exist_ok=True)
        inv_rows = ["item_id,name,category,status,quantity,unit,available_hours,hourly_rate,unit_price,lead_time_days,spec"]
        eq_map_v1: dict[str, str] = {}
        eq_map_v2: dict[str, str] = {}
        for i in range(1, 36):
            st_tok = "不具备" if i <= 2 else ("需采购" if i <= 10 else ("可外协" if i <= 15 else "已具备"))
            ah = "12" if i == 16 else "24"
            inv_rows.append(f"RES-{i:02d},LabUnit_{i:02d},equipment,{st_tok},4,set,{ah},180,50,{i % 7},Spec_row_{i:02d}_" + ("N" * 80))
            if i <= 20:
                eq_map_v1[f"LabUnit_{i:02d}"] = st_tok
            if i >= 16:
                eq_map_v2[f"LabUnit_{i:02d}"] = "已具备"
        (st_dir / "stock_35.csv").write_text("\n".join(inv_rows) + "\n", encoding="utf-8")
        (st_dir / "corrupt_aux.pdf").write_bytes(b"%PDF-1.4\n%%%CORRUPT_BINARY_AUX\n")
        (st_dir / "sop_stress.md").write_text(
            "# Hypothesis\n1. 研究假设：Coupled flow test with blank control and positive control, FE >= 85%, RSD <= 5%.\n"
            "2. 伦理与安全状态：本实验不涉及人体受试者、临床样本或实验动物，无需 IRB/IACUC 伦理审查；但涉及高压 CO2 气瓶与 EHS 备案审批中。\n",
            encoding="utf-8",
        )
        (st_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "stress-35res-coupled",
                    "prospective_resource_contract": {
                        "currency": "CNY",
                        "budget_limit": 5000,
                        "schedule_limit_hours": 18,
                        "max_booking_windows": 3,
                        "samples_per_window": 4,
                        "instrument_rate_per_hour": 200,
                        "hours_per_sample": 1.25,
                        "reagent_cost_per_sample": 50,
                        "consumable_cost_per_sample": 40,
                        "setup_fee": 300,
                    },
                    "finite_domains": [
                        {"name": "flux_j", "min_val": 10, "max_val": 100, "step_size": 5, "safety_ceiling": 85, "unit": "mA/cm2"},
                        {"name": "temp_t", "min_val": 15, "max_val": 60, "step_size": 5, "material_ceiling": 50, "unit": "°C"},
                    ],
                    "coupled_constraints": [{"id": "CC-THERM-01", "expression": "flux_j + 1.5 * temp_t <= 145"}],
                    "candidate_plans": [
                        {"version_id": "v1_over", "label": "Over", "sample_count": 12, "parameters": {"flux_j": 95, "temp_t": 45}, "equipment_status": eq_map_v1},
                        {"version_id": "v2_ok", "label": "Safe", "sample_count": 6, "parameters": {"flux_j": 60, "temp_t": 35}, "equipment_status": eq_map_v2},
                    ],
                    "ethics": {"status": "审批中", "approval_id": "EHS-STRESS-01"},
                    "output_contract": {
                        "case_id": "string",
                        "status": "string",
                        "overall_verdict": "string",
                        "recommended_version": "string",
                        "candidate_evaluations": "array",
                        "seven_axis_checklist": "array",
                        "resources": "object",
                        "estimates": "object",
                        "uncertainty": "array",
                        "review_report": {"type": "path", "value": "CustomReview.md"},
                        "constraint_table": {"type": "path", "value": "ConstraintMatrix.csv"},
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        st_b = engine.ingest(st_dir)
        st_s = solver.solve(st_b)
        st_a = auditor.audit(st_b, st_s)
        st_out = td_path / "out_stress35"
        st_work = td_path / "work_stress35"
        st_p, st_r = build_canonical_deliverables(st_b, st_s, st_a, st_out, st_work)
        st_aud = audit_existing_outputs(st_b, st_s, st_a, st_out, st_work, autofix=True)
        v1_st = next((r for r in st_s.plan_results if r.version_id == "v1_over"), None)
        v1_st_codes = {b["code"] for b in v1_st.hard_blockers} if v1_st else set()
        trig_codes = {t["trigger_code"] for t in (st_a.ethics_compliance_path.get("triggers") or [])}
        rep_txt = (st_out / "CustomReview.md").read_text(encoding="utf-8") if (st_out / "CustomReview.md").is_file() else ""
        fd_locs = {b["locator"] for b in (v1_st.hard_blockers if v1_st else [])}
        ok8 = (
            st_r.ok
            and st_aud.ok
            and st_p.get("status") == "completed"
            and st_aud.status == "completed"
            and isinstance(st_p.get("overall_verdict"), str)
            and st_p.get("recommended_version") == "v2_ok"
            and "PARAM_VIOLATION:CC-THERM-01" in v1_st_codes
            and "case.json#/finite_domains/0" in fd_locs
            and "animal_iacuc" not in trig_codes
            and "human_irb" not in trig_codes
            and "ehs_chemical_biosafety" in trig_codes
            and bool(st_p.get("uncertainty"))
            and '{"' not in rep_txt
            and any(c.startswith("INSTRUMENT_HOURS_EXCEEDED:") for c in v1_st_codes)
            and (st_out / "CustomReview.md").is_file()
            and (st_out / "ConstraintMatrix.csv").is_file()
            and st_r.result_bytes <= 18000
            and st_aud.result_bytes <= 18000
        )
        _record("stress_35res_corrupt_aux_and_coupled", ok8, f"bytes={st_r.result_bytes}/{st_aud.result_bytes}, triggers={sorted(trig_codes)}, status={st_aud.status}, rec={st_p.get('recommended_version')}")

    all_passed = all(c["passed"] for c in checks)
    return {
        "selftest_ok": all_passed,
        "passed_count": sum(1 for c in checks if c["passed"]),
        "total_count": len(checks),
        "checks": checks,
    }
