# Seven-Axis Audit Criteria Reference

- **AX-01 (Hypotheses & Variables)**: Confirm falsifiable hypotheses link directly to measurable endpoints using non-heading body lines.
- **AX-02 (Controls & Statistics)**: Check blank/negative and positive/reference controls, randomization, blinding, power/attrition elements, and SAMPL exact p-value rules (bare `NS` or `p<0.05` flagged; `p<0.001` permitted).
- **AX-03 (Equipment & Materials)**: Normalize resource rows into `available`, `outsourceable`, `procurement_required`, or `unavailable`; flag missing rows honestly.
- **AX-04 (Schedule & Budget)**: Compute exact `Decimal` totals for four-stage wall-clock hours (`setup + active + teardown + qc_turnaround`), booking windows (`ceil(samples / samples_per_window)`), itemized/rate-card costs, and declared-total reconciliation.
- **AX-05 (Parameter Domains)**: Check finite bounds (`min`/`max`, `min_val`/`max_val`), step grids, safety/material ceilings, unit compatibility, and `mutual_exclusions`.
- **AX-06 (Risks & Fallbacks)**: Require operational risks to carry quantitative fallback thresholds and human escalation nodes.
- **AX-07 (Ethics & Safety)**: Filter negated clauses before matching IRB/IACUC/EHS triggers; list required documents, expected lead time, and approval status.
