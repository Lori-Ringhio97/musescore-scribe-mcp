"""Canonical score services."""

from .live import (
    DIRECT_CAPABILITIES,
    LIVE_PROTOCOL_VERSION,
    build_live_chunk,
    capability_report,
    iter_live_chunks,
    live_scaffold,
    musescore_tempo,
    quarter_notes_per_minute,
    score_structure_payload,
)
from .ranges import RangePolicy, RangeTier, RangeViolation
from .validator import ValidationIssue, ValidationReport, validate_score

__all__ = [
    "DIRECT_CAPABILITIES",
    "LIVE_PROTOCOL_VERSION",
    "RangePolicy",
    "RangeTier",
    "RangeViolation",
    "ValidationIssue",
    "ValidationReport",
    "build_live_chunk",
    "capability_report",
    "iter_live_chunks",
    "live_scaffold",
    "musescore_tempo",
    "quarter_notes_per_minute",
    "score_structure_payload",
    "validate_score",
]
