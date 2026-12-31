# SUBMISSION — Wave-4.5 D0007 Release (`challenge-2e2c5820`)

- **Variant Directory**: `challenges/experiment/challenge-2e2c5820/variants/xneon_ppg_top10`
- **Track / Account**: `experiment` (`challenge-2e2c5820`, `account=ppg`)
- **Skill Identifier**: `protocol-feasibility-split-v4`
- **Engine Revision**: `4.0.0` (clean-room OpenClaw-compatible stdlib core)

## Wave-4.5 Upgrades
1. **Standalone Step-1 Completion**: Running `/skills/weekly-skill/scripts/run_skill.py run` (`0` LLM turns) exits `0` and immediately writes complete `100..19,000 B` positive-status (`answered` / `completed`) `result.json`, companion report/CSV matrices, and `<= 6 KB` `/app/work/feas_v4_*.json` chunks.
2. **Non-Destructive Finalize**: `finalize --autofix` preserves Step-1 `result.json` intact if `/app/work/*` is missing or invalid, reconciles optional LLM supplements against exact `Decimal` math, filters ungrounded quoted terms, and emits `{"ok":true,"signal":"DONE_STOP_NOW"}`.
3. **Full Honesty & Rubric Parity**: Decomposed `SAMPL` tuple, six-element `CONSORT` gate, clause-level `negative_clause_filter` (`IRB`/`IACUC`/`EHS`), active-trigger ethics locator, `lead_time="not_reported"` when absent, raw source-line `AX-05` citation, `derivation`-only numeric blockers, mirrored `uncertainty`/`uncertainties`, and clean `audit_overflow.json` spilling without mid-token slicing.
4. **Compact OpenClaw-Agnostic `SKILL.md`**: 3-step workflow targeting `<= 8` turns and `< 180s`, using `/skills/weekly-skill/...` paths throughout with zero shell-tool restrictions.

## Verification Commands
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py --selftest
python3 -B /skills/weekly-skill/scripts/run_skill.py run --input /input --work /app/work --output /app/output
python3 -B /skills/weekly-skill/scripts/run_skill.py finalize --input /input --work /app/work --output /app/output --autofix
```

Bundled fixtures under `examples/ceramic_tff_demo/` are synthetic demonstration inputs rather than formal evaluation outputs.
