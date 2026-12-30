---
name: protocol-feasibility-gate-v3
description: Pre-kickoff experimental plan feasibility reviewer implementing a four-turn Harbor-strict CLI workflow. Turn 1 parses /input/case.json (or input.json), task.md, SOP markdown, and inventory CSV/TSV/JSON files with exact Decimal wall-clock and budget math, writing a complete minified /app/output/result.json (<=18,500 B), companion Chinese report and CSV matrices, and /app/work/brief.md (<=4,500 B).
---

# Protocol Feasibility Gate (Seven-Axis Clean-Room Reviewer)

## Scope & Design Guarantees
This skill reviews multi-version experimental protocols before bench execution across seven operational axes: hypotheses/variables, controls/statistics, equipment/materials readiness, wall-clock schedule/cost arithmetic, finite parameter domains with mutual exclusions, risk fallbacks, and ethics/safety approval pathways.
- All outputs are **prospective planning assessments** grounded in local input files; the tool runs strictly offline with Python standard library core logic and optional `try/except ImportError` extractors for PDF, DOCX, and XLSX.
- Every finding carries a verifiable locator (`file#L<n>`, `file#row=<n>`, or `case.json#/...`) and verbatim quote read back against the source corpus.
- No network requests, no fabricated approvals, no silent conversion of missing statements into satisfied checks.

## Four-Turn Harbor-Strict Execution Workflow

### Turn 1 — Complete Deterministic Run (`oneshot`)
Run the unified CLI once to generate the complete minified `/app/output/result.json` (`<= 18,500 B`, positive terminal status `completed`), all companion deliverables, and `/app/work/brief.md` (`<= 4,500 B`):
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py oneshot --input /input --work /app/work --output /app/output
```
Alternative invocation flags are supported identically: `--case /input/case.json`, `--case /input/input.json`, `--out /app/output`, or passing an explicit `.json` destination path to `--output`.
Deliverables written immediately in Turn 1:
- `/app/output/result.json` — minified UTF-8 JSON (`<= 18,500 B`), containing exact `case_id`, all case-declared `output_contract` fields, and full multi-version / seven-axis / compatibility superset keys.
- `/app/output/feasibility_report.md` — structured Chinese narrative report (zero raw JSON blobs).
- `/app/output/seven_axis_matrix.csv` — axis-by-axis rubric table with locators and required conditions.
- `/app/output/version_comparison_matrix.csv` — candidate plan hours, booking windows, Decimal cost, and hard blockers.
- `/app/output/constraint_check.csv` — compact checklist mirror for external audits.
- `/app/output/audit_overflow.json` — created automatically only if payload compaction spills full inventory rows or long quotes.
- `/app/work/brief.md` — compact (`<= 4,500 B`) summary designed for Turn-2 inspection.

### Turn 2 — Inspect Compact Brief
Call `read_file` on `/app/work/brief.md` to confirm:
- Terminal status (`completed`), recommended version, and any hard blockers across candidate plans.
- Byte size of `result.json` (`<= 18,500 B`) and quote verification ratio.
- Pending procurement, outsourcing, or EHS/IRB/IACUC confirmation items.

### Turn 3 — Optional Tiny Overlay (Only When Nuance Is Needed)
When domain context warrants an extra note, confirmation item, or uncertainty caveat, write a single small JSON file at `/app/work/agent_overlay.json` (`<= 2,500 B`):
```json
{
  "summary_note": "Optional concise domain caveat.",
  "extra_confirmations": ["Confirm calibration certificate date before run."],
  "extra_uncertainties": ["Ambient humidity tolerance not specified in SOP."]
}
```
Do not rewrite the full `result.json` manually; keep edits restricted to the compact overlay file.

### Turn 4 — Non-Destructive Finalize & Verify
Run the finalizer to merge any overlay non-destructively, verify positive terminal status, and enforce the `18,500 B` cap:
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py finalize --work /app/work --output /app/output --autofix
```
Once stdout reports `"ok":true`, present a concise Chinese executive summary to the user citing exact verdicts, formulas, and pending conditions.

## Seven-Axis Evaluation Rubric
| Axis | Focus Area | Primary Verification Rule | Failure / Gap Outcome |
|---|---|---|---|
| `AX-01` | Hypotheses & Variables | Falsifiable hypothesis paired with measurable endpoints (skip headings) | `not_reported` if absent |
| `AX-02` | Controls & Statistics | Blank + positive/reference controls, randomization, blinding, power; SAMPL rejects bare `NS` or `p<0.05` (allows `p<0.001`) | `violated` or `conditionally_satisfied` |
| `AX-03` | Equipment & Materials | Four-state mapping: `available`, `outsourceable`, `procurement_required`, `unavailable` | `unavailable` blocks kickoff; procurement/outsource add gates |
| `AX-04` | Schedule & Budget | Four-stage wall-clock (`setup+active+teardown+qc_turnaround`) vs shift ceiling & instrument `available_hours`; `ceil(samples/per_window)`; exact `Decimal` cost & declared total check | Exceeding ceiling or mismatch triggers hard blocker |
| `AX-05` | Parameter Domains | Finite bounds (`min`/`max`, `min_val`/`max_val`), step grid, safety/material ceilings, unit checks, and `mutual_exclusions` | Out-of-bounds or exclusion hit triggers hard blocker |
| `AX-06` | Risks & Fallbacks | Operational risks paired with quantitative SOP downgrade thresholds and escalation triggers | `conditionally_satisfied` if fallback missing |
| `AX-07` | Ethics & Safety | Clause-level negation filter (skips “不涉及/无需/waived” clauses); maps real IRB/IACUC/EHS triggers to docs, lead time, and status | `rejected` blocks; `pending` adds confirmation gate |

## Candidate Ranking & Edge-Case Handling
- Any version with a hard blocker (schedule overrun, budget/declared mismatch, unavailable equipment, out-of-range parameter, mutual exclusion, or rejected approval) is marked `infeasible`.
- Among non-blocked candidates, deterministic ranking prefers: fewest `procurement_required` dependencies, fewest conditional gates, and lowest exact `Decimal` total cost.
- Unreadable auxiliary attachments (missing optional PDF/DOCX/XLSX libs or corrupt files) are recorded in `uncertainties` without degrading a validly parsed primary case.
- Missing or genuinely empty primary JSON inputs emit honest `missing_input` or `empty_input` status while preserving exit code `0`.

## Built-In Self-Test
Verify local installation against the bundled synthetic demo (`examples/ceramic_tff_demo/`):
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py --selftest
```
Confirm all five checks (`demo_oneshot_size`, `positive_status`, `seven_axes`, `recommended_version`, `overlay_finalize`) report `true`.
