"""Production range checking for orchestral parts.

The engine answers one question precisely: for every notated pitch, is it
playable, and on what evidence. That requires distinguishing

* three tiers - ``absolute`` (physically possible), ``standard`` (normal
  practical writing), ``comfortable`` (safe for exposed or sustained writing);
* two representations - the ``written`` pitch a player reads and the
  ``sounding`` pitch that is heard;
* the instrument actually in force, which changes at a mid-score instrument
  change and therefore re-validates from that point on.

Severity follows the tier that a pitch actually violates: outside the absolute
range is an ``error``, outside the standard range is a ``warning``, outside the
comfortable range is ``info``. That mapping is what lets a caller keep
``report`` as the default policy and still fail a build on real problems.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from ..instruments import InstrumentProfile, get_instrument_profile
from ..models import PartSpec, PitchRangeSpec, TransposeSpec

RangeTier = Literal["absolute", "standard", "comfortable"]
RangePolicy = Literal["report", "fail", "suggest_octaves", "auto_octave"]
Representation = Literal["written", "sounding"]
Severity = Literal["error", "warning", "info"]

TIER_ORDER: tuple[RangeTier, ...] = ("absolute", "standard", "comfortable")
TIER_SEVERITY: dict[RangeTier, Severity] = {
    "absolute": "error",
    "standard": "warning",
    "comfortable": "info",
}
SEVERITY_RANK: dict[Severity, int] = {"info": 0, "warning": 1, "error": 2}


@dataclass(frozen=True, slots=True)
class RangeBounds:
    """Effective ranges for one instrument in force at one address."""

    instrument_id: str | None
    instrument_name: str | None
    transpose: TransposeSpec | None
    written: dict[RangeTier, PitchRangeSpec | None]
    sounding: dict[RangeTier, PitchRangeSpec | None]

    def limit(self, tier: RangeTier, representation: Representation) -> PitchRangeSpec | None:
        return (self.written if representation == "written" else self.sounding).get(tier)

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "instrument_name": self.instrument_name,
            "transpose": self.transpose.model_dump(mode="json") if self.transpose else None,
            "written": {
                tier: (value.model_dump(mode="json") if value else None)
                for tier, value in self.written.items()
            },
            "sounding": {
                tier: (value.model_dump(mode="json") if value else None)
                for tier, value in self.sounding.items()
            },
        }


@dataclass(slots=True)
class RangeViolation:
    """One pitch that leaves a configured range."""

    part_id: str
    part_name: str
    staff: int
    voice: int
    measure_number: int
    measure_label: str
    physical_index: int
    offset: str
    event_id: str
    written_pitch: dict[str, Any]
    written_midi: int
    sounding_midi: int
    representation: Representation
    tier: RangeTier
    severity: Severity
    violated_range: dict[str, int]
    direction: Literal["below", "above"]
    distance_semitones: int
    instrument_id: str | None
    instrument_name: str | None
    suggested_octave_semitones: int | None = None

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "part_id": self.part_id,
            "part_name": self.part_name,
            "staff": self.staff,
            "voice": self.voice,
            "measure": self.measure_number,
            "measure_label": self.measure_label,
            "measure_index": self.physical_index,
            "offset": self.offset,
            "event_id": self.event_id,
            "written_pitch": self.written_pitch,
            "written_midi": self.written_midi,
            "sounding_midi": self.sounding_midi,
            "representation": self.representation,
            "tier": self.tier,
            "severity": self.severity,
            "violated_range": self.violated_range,
            "direction": self.direction,
            "distance_semitones": self.distance_semitones,
            "instrument_id": self.instrument_id,
            "instrument_name": self.instrument_name,
        }
        if self.suggested_octave_semitones is not None:
            payload["suggested_octave_semitones"] = self.suggested_octave_semitones
        return payload


@dataclass(slots=True)
class OctaveSuggestion:
    """A uniform octave shift proposed for a contiguous passage."""

    part_id: str
    staff: int
    voice: int
    start_measure: int
    end_measure: int
    start_index: int
    end_index: int
    event_ids: list[str] = field(default_factory=list)
    semitones: int = 0
    resolves: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "part_id": self.part_id,
            "staff": self.staff,
            "voice": self.voice,
            "start_measure": self.start_measure,
            "end_measure": self.end_measure,
            "start_measure_index": self.start_index,
            "end_measure_index": self.end_index,
            "event_ids": list(self.event_ids),
            "semitones": self.semitones,
            "octaves": self.semitones // 12,
            "resolves": self.resolves,
        }


def _profile_bounds(profile: InstrumentProfile) -> RangeBounds:
    return RangeBounds(
        instrument_id=profile.id,
        instrument_name=profile.name,
        transpose=profile.transpose,
        written={tier: profile.range_for(tier, sounding=False) for tier in TIER_ORDER},
        sounding={tier: profile.range_for(tier, sounding=True) for tier in TIER_ORDER},
    )


def part_bounds(part: PartSpec) -> RangeBounds:
    """Effective ranges declared by the part itself."""
    return RangeBounds(
        instrument_id=part.musescore_instrument_id,
        instrument_name=part.instrument_name or part.name,
        transpose=part.transpose,
        written={
            "absolute": part.absolute_written_pitch_range,
            "standard": part.written_pitch_range,
            "comfortable": part.comfortable_written_pitch_range,
        },
        sounding={
            "absolute": part.absolute_sounding_pitch_range,
            "standard": part.sounding_pitch_range,
            "comfortable": part.comfortable_sounding_pitch_range,
        },
    )


def bounds_for_instrument_change(change: Any, fallback: RangeBounds) -> RangeBounds:
    """Resolve the ranges that apply after a mid-score instrument change.

    The change carries an instrument id; when it matches the built-in catalog
    the catalog's verified ranges are used, otherwise the part's own ranges are
    kept and the change is reported without range data rather than validated
    against the wrong instrument.
    """
    for candidate in (change.instrument_id, change.instrument_sound, change.instrument_name):
        if not candidate:
            continue
        try:
            profile = get_instrument_profile(str(candidate))
        except (KeyError, ValueError):
            continue
        bounds = _profile_bounds(profile)
        if change.transpose is not None:
            return RangeBounds(
                instrument_id=bounds.instrument_id,
                instrument_name=bounds.instrument_name,
                transpose=change.transpose,
                written=bounds.written,
                sounding=bounds.sounding,
            )
        return bounds
    return RangeBounds(
        instrument_id=change.instrument_id,
        instrument_name=change.instrument_name or change.instrument_id,
        transpose=change.transpose or fallback.transpose,
        written={tier: None for tier in TIER_ORDER},
        sounding={tier: None for tier in TIER_ORDER},
    )


def octave_shift_into(midi: int, allowed: PitchRangeSpec | None) -> int | None:
    """Smallest whole-octave shift that brings ``midi`` inside ``allowed``."""
    if allowed is None:
        return 0
    if allowed.minimum <= midi <= allowed.maximum:
        return 0
    candidates = [
        shift
        for shift in (-48, -36, -24, -12, 12, 24, 36, 48)
        if allowed.minimum <= midi + shift <= allowed.maximum
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda value: (abs(value), value))


def _violation_for(
    *,
    midi: int,
    limit: PitchRangeSpec,
    tier: RangeTier,
) -> tuple[Literal["below", "above"], int] | None:
    if midi < limit.minimum:
        return "below", limit.minimum - midi
    if midi > limit.maximum:
        return "above", midi - limit.maximum
    return None


__all__ = [
    "SEVERITY_RANK",
    "TIER_ORDER",
    "TIER_SEVERITY",
    "OctaveSuggestion",
    "RangeBounds",
    "RangePolicy",
    "RangeTier",
    "RangeViolation",
    "Representation",
    "Severity",
    "_profile_bounds",
    "_violation_for",
    "bounds_for_instrument_change",
    "octave_shift_into",
    "part_bounds",
]
