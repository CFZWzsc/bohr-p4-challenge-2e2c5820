# SUBMISSION — Wave-3 R0033 Canary (`challenge-2e2c5820`)

- **Package**: `challenges/experiment/challenge-2e2c5820/variants/xneon_ppg_top10`
- **Track**: `experiment` (`challenge-2e2c5820`, `account=ppg`)
- **Skill Name**: `protocol-feasibility-gate-v3`
- **Engine Version**: `3.0.0` (clean-room rebuild, Python stdlib core)

## Key Improvements in This Clean-Room Build
1. **Compact Modular Footprint**: Replaced the oversized Wave-2 package with four crisp modules (`run_skill.py`, `feasibility_core/corpus.py`, `feasibility_core/solver.py`, `feasibility_core/packager.py`).
2. **Harbor-Strict Four-Turn Flow**:
   - Turn 1 writes complete minified `/app/output/result.json` (`<= 18,500 B`, positive terminal status `completed`), Chinese report, three CSV matrices, and `/app/work/brief.md` (`<= 4,500 B`).
   - Turn 2 inspects `/app/work/brief.md`.
   - Turn 3 optionally records a compact `/app/work/agent_overlay.json` (`<= 2,500 B`).
   - Turn 4 merges overlay non-destructively via `finalize --autofix` and re-verifies invariants and byte cap.
3. **Full Schema Compatibility Superset**: Preserves all `output_contract` keys declared by the case plus both rollback anchor (`f2d0680`) and `ng_ggb_r9` compatibility root keys without exceeding `18,500 B` (spilling full overflow details to `audit_overflow.json` when needed).
4. **Exact Domain Arithmetic & Verification**: Uses `Decimal` for four-stage SOP wall-clock totals, booking windows, itemized/rate-card costs, declared-vs-computed reconciliation, parameter domain/step grids, coupled mutual exclusions, negation-aware ethics/safety triggers, and verbatim quote read-back checks.

## Verification Entry
```bash
python3 -B scripts/run_skill.py --selftest
python3 -B scripts/run_skill.py oneshot --input examples/ceramic_tff_demo --work /tmp/w --output /tmp/o
python3 -B scripts/run_skill.py finalize --work /tmp/w --output /tmp/o --autofix
```

All bundled example files under `examples/ceramic_tff_demo/` are synthetic demonstration fixtures and not formal benchmark answers.
