"""ShiyanFeasibilityGate — clean-room multi-version experimental feasibility & resource gate package."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

GATE_ENGINE_ID = "shiyan-feasibility-gate"
GATE_VERSION = "2.1.0"
RESULT_BYTE_CEILING = 22528
BRIEF_BYTE_CEILING = 6300
QUOTE_SIMILARITY_FLOOR = 0.88

PROSPECTIVE_BOUNDARY_STATEMENT = (
    "本评估系基于输入文档与组织方前瞻费率/排期约定的开工前可行性论证，"
    "不代表已完成任何实际湿实验或开机实测、不构成供应商实时商业报价，"
    "亦不代表已正式取得伦理或EHS安全批文。"
)

__all__ = [
    "BRIEF_BYTE_CEILING",
    "GATE_ENGINE_ID",
    "GATE_VERSION",
    "PROSPECTIVE_BOUNDARY_STATEMENT",
    "QUOTE_SIMILARITY_FLOOR",
    "RESULT_BYTE_CEILING",
]
