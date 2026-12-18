"""Pitch-safe instrument replacement, orchestration range checks, and transposition."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal

from ..instruments import InstrumentProfile
from ..models import (
    ClefSpec,
    HarmonySpec,
    KeySignatureSpec,
    PartSpec,
    PitchSpec,
    ScoreSpec,
    StaffPlaced,
    TransposeSpec,
    parse_fraction,
)
from .ranges import (
    SEVERITY_RANK,
    TIER_ORDER,
    TIER_SEVERITY,
    OctaveSuggestion,
    RangeBounds,
    RangePolicy,
    RangeTier,
    RangeViolation,
    _violation_for,
    bounds_for_instrument_change,
    octave_shift_into,
    part_bounds,
)

STEP_ORDER = ("C", "D", "E", "F", "G", "A", "B")
STEP_TO_INDEX = {step: index for index, step in enumerate(STEP_ORDER)}
NATURAL_SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
InstrumentChangesPolicy = Literal["preserve", "replace_all"]


@dataclass(frozen=True, slots=True)
class ReplacementInterval:
    """Written-pitch interval applied while replacing an instrument."""

    diatonic: int
    chromatic: int

    @property
    def semitones(self) -> int:
        return self.chromatic

    def as_dict(self) -> dict[str, int]:
        return {"diatonic": self.diatonic, "chromatic": self.chromatic}


def pitch_to_midi(pitch: PitchSpec) -> int:
    """Convert a spelled pitch to a MIDI note number."""
    return 12 * (pitch.octave + 1) + NATURAL_SEMITONES[pitch.step] + pitch.alter


def sounding_midi(pitch: PitchSpec, transpose: TransposeSpec | None) -> int:
    """Return sounding MIDI pitch using MusicXML written-to-sounding semantics."""
    return pitch_to_midi(pitch) + (transpose.total_chromatic() if transpose else 0)


def active_instrument_state(
    part: PartSpec,
    measure_number: int,
    staff: int,
    offset: str | Fraction = "0/1",
) -> tuple[TransposeSpec | None, Any | None]:
    """Return the persistent instrument transpose/change active at an address.

    Instrument changes remain active across measure boundaries until another
    change on the same staff supersedes them. The returned change is ``None``
    while the base part instrument is active.
    """
    current = part.transpose
    active_change = None
    target_offset = offset if isinstance(offset, Fraction) else parse_fraction(offset)
    for measure in part.measures:
        if measure.number > measure_number:
            break
        for change in sorted(
            measure.instrument_changes, key=lambda item: parse_fraction(item.offset)
        ):
            if change.staff != staff:
                continue
            if measure.number == measure_number and parse_fraction(change.offset) > target_offset:
                break
            active_change = change
            if change.transpose is not None:
                current = change.transpose
    return current, active_change


def _diatonic_number(pitch: PitchSpec) -> int:
    return pitch.octave * 7 + STEP_TO_INDEX[pitch.step]


def _pitch_from_diatonic_and_midi(
    diatonic_number: int,
    midi: int,
    *,
    accidental_policy: Literal["auto", "sharps", "flats"] = "auto",
) -> PitchSpec:
    candidates: list[tuple[int, int, int, str, int]] = []
    for adjustment in range(-3, 4):
        candidate_number = diatonic_number + adjustment
        octave, step_index = divmod(candidate_number, 7)
        step = STEP_ORDER[step_index]
        natural_midi = 12 * (octave + 1) + NATURAL_SEMITONES[step]
        alter = midi - natural_midi
        if -3 <= alter <= 3:
            preference_penalty = 0
            if (accidental_policy == "sharps" and alter < 0) or (accidental_policy == "flats" and alter > 0):
                preference_penalty = abs(alter)
            candidates.append((abs(adjustment), preference_penalty, abs(alter), step, octave))
    if not candidates:
        raise ValueError(f"Cannot spell MIDI pitch {midi} within the supported accidental range")
    _, _, _, step, octave = min(candidates)
    alter = midi - (12 * (octave + 1) + NATURAL_SEMITONES[step])
    # step comes from NATURAL_SEMITONES, whose keys are exactly the seven
    # note names PitchSpec accepts.
    return PitchSpec(step=step, alter=alter, octave=octave)  # type: ignore[arg-type]


def transpose_pitch(
    pitch: PitchSpec,
    *,
    diatonic: int,
    chromatic: int,
    accidental_policy: Literal["auto", "sharps", "flats"] = "auto",
) -> PitchSpec:
    """Transpose a spelled pitch by a diatonic/chromatic interval.

    What belongs to the note rather than to its pitch - the tie it alone
    carries in a chord, the finger printed over it - goes with it.
    """
    moved = _pitch_from_diatonic_and_midi(
        _diatonic_number(pitch) + diatonic,
        pitch_to_midi(pitch) + chromatic,
        accidental_policy=accidental_policy,
    )
    return moved.model_copy(update={"ties": list(pitch.ties), "fingering": pitch.fingering})


def concert_pitch_for(
    pitch: PitchSpec,
    transpose: TransposeSpec | None,
    *,
    accidental_policy: Literal["auto", "sharps", "flats"] = "auto",
) -> PitchSpec:
    """Return the concert-pitch spelling of a written pitch.

    This is the spelling MuseScore stores in ``Note.tpc1``. The written
    spelling stays in ``Note.tpc2``; keeping them separate is what allows the
    Concert Pitch toggle to work without respelling anything.
    """
    if transpose is None:
        return pitch
    return transpose_pitch(
        pitch,
        diatonic=transpose.total_diatonic(),
        chromatic=transpose.total_chromatic(),
        accidental_policy=accidental_policy,
    )


def transpose_harmony(
    harmony: HarmonySpec,
    interval: ReplacementInterval,
    *,
    accidental_policy: Literal["auto", "sharps", "flats"] = "auto",
) -> HarmonySpec:
    """Transpose a chord symbol root and optional bass while preserving kind text."""
    root = transpose_pitch(
        PitchSpec(step=harmony.root_step, alter=harmony.root_alter, octave=4),
        diatonic=interval.diatonic,
        chromatic=interval.chromatic,
        accidental_policy=accidental_policy,
    )
    update: dict[str, Any] = {"root_step": root.step, "root_alter": root.alter}
    if harmony.bass_step is not None:
        bass = transpose_pitch(
            PitchSpec(step=harmony.bass_step, alter=harmony.bass_alter, octave=4),
            diatonic=interval.diatonic,
            chromatic=interval.chromatic,
            accidental_policy=accidental_policy,
        )
        update.update({"bass_step": bass.step, "bass_alter": bass.alter})
    return harmony.model_copy(update=update)


def replacement_interval(
    old_transpose: TransposeSpec | None,
    new_transpose: TransposeSpec | None,
    *,
    preserve: Literal["sounding_pitch", "written_pitch"],
) -> ReplacementInterval:
    if preserve == "written_pitch":
        return ReplacementInterval(diatonic=0, chromatic=0)
    old_diatonic = old_transpose.total_diatonic() if old_transpose else 0
    old_chromatic = old_transpose.total_chromatic() if old_transpose else 0
    new_diatonic = new_transpose.total_diatonic() if new_transpose else 0
    new_chromatic = new_transpose.total_chromatic() if new_transpose else 0
    return ReplacementInterval(old_diatonic - new_diatonic, old_chromatic - new_chromatic)


def _normalized_fifths(
    fifths: int,
    *,
    accidental_policy: Literal["auto", "sharps", "flats"] = "auto",
) -> int:
    equivalents = [fifths + 12 * offset for offset in range(-3, 4)]
    equivalents = [item for item in equivalents if -7 <= item <= 7]
    if not equivalents:
        while fifths > 7:
            fifths -= 12
        while fifths < -7:
            fifths += 12
        return max(-7, min(7, fifths))
    if accidental_policy == "sharps":
        choices = [item for item in equivalents if item >= 0]
        if choices:
            return min(choices, key=abs)
    if accidental_policy == "flats":
        choices = [item for item in equivalents if item <= 0]
        if choices:
            return min(choices, key=abs)
    return min(equivalents, key=abs)


def transpose_key_signature(
    key: KeySignatureSpec,
    interval: ReplacementInterval,
    *,
    accidental_policy: Literal["auto", "sharps", "flats"] = "auto",
) -> KeySignatureSpec:
    fifth_delta = 7 * interval.chromatic - 12 * interval.diatonic
    cancel = key.cancel
    if cancel is not None:
        cancel = _normalized_fifths(cancel + fifth_delta, accidental_policy=accidental_policy)
    return key.model_copy(
        update={
            "fifths": _normalized_fifths(
                key.fifths + fifth_delta, accidental_policy=accidental_policy
            ),
            "cancel": cancel,
        }
    )


def _copy_range(value: Any) -> Any:
    return value.model_copy(deep=True) if value else None


def _replace_metadata(
    part: PartSpec,
    profile: InstrumentProfile,
    *,
    update_clefs: bool,
    update_staves: bool,
) -> list[str]:
    """Replace instrument metadata on ``part``.

    ``update_clefs=False`` preserves the existing clef configuration exactly.
    That matters for a part that has been deliberately re-clefed (a bassoon
    passage notated in tenor clef, a viola part written in treble) and for any
    multi-staff part whose staves carry non-default clefs.

    ``update_staves=False`` keeps the current staff count, which is required
    when existing notation references a staff the target instrument does not
    have by default.
    """
    notes: list[str] = []
    part.name = profile.name
    part.abbreviation = profile.abbreviation
    part.instrument_name = profile.name
    part.instrument_sound = profile.instrument_sound
    part.musescore_instrument_id = profile.musescore_instrument_id
    part.musicxml_instrument_id = profile.musicxml_instrument_id
    part.midi_program = profile.midi_program
    part.midi_channel = profile.midi_channel
    part.midi_unpitched = profile.midi_unpitched
    part.midi_volume = profile.playback.midi_volume
    part.midi_pan = profile.playback.midi_pan
    part.transpose = profile.transpose.model_copy(deep=True)
    part.preferred_accidentals = profile.preferred_accidentals
    part.written_pitch_range = _copy_range(profile.written_pitch_range)
    part.sounding_pitch_range = _copy_range(profile.sounding_pitch_range)
    part.absolute_written_pitch_range = _copy_range(profile.absolute_written_pitch_range)
    part.absolute_sounding_pitch_range = _copy_range(profile.absolute_sounding_pitch_range)
    part.comfortable_written_pitch_range = _copy_range(profile.comfortable_written_pitch_range)
    part.comfortable_sounding_pitch_range = _copy_range(profile.comfortable_sounding_pitch_range)
    part.instrument_variant = profile.variant
    part.percussion = profile.percussion

    if update_staves and part.staves != profile.staves:
        highest_used = 1
        for measure in part.measures:
            placed: list[StaffPlaced] = [
                *measure.events,
                *measure.directions,
                *measure.harmonies,
                *measure.figured_bass,
                *measure.instrument_changes,
            ]
            for element in placed:
                highest_used = max(highest_used, element.staff)
        if profile.staves >= highest_used:
            part.staves = profile.staves
            part.staff_details = [
                item for item in part.staff_details if item.number <= profile.staves
            ]
        else:
            notes.append(
                f"staff count kept at {part.staves}: existing notation uses staff "
                f"{highest_used}, but {profile.name} defaults to {profile.staves} staves"
            )

    if update_clefs:
        clefs = [item.model_copy(deep=True) for item in profile.clefs]
        part.default_clefs = [item for item in clefs if item.staff <= part.staves]
        if part.measures and part.measures[0].clefs:
            part.measures[0].clefs = [
                item.model_copy(deep=True) for item in part.default_clefs
            ]
    return notes


# --------------------------------------------------------------------- ranges
def _bounds_timeline(part: PartSpec) -> RangeBounds:
    return part_bounds(part)


def evaluate_part_ranges(
    score: ScoreSpec,
    part_id: str,
    *,
    range_tier: RangeTier = "standard",
    include_suggestions: bool = True,
) -> dict[str, Any]:
    """Evaluate every notated pitch of a part against all range tiers.

    ``range_tier`` selects the tier used for the ``valid`` verdict and for
    octave suggestions; violations of the other tiers are still reported with
    their own severity so a caller sees the whole picture in one response.
    """
    try:
        part = next(item for item in score.parts if item.id == part_id)
    except StopIteration as exc:
        raise KeyError(f"Unknown part id: {part_id}") from exc

    base = _bounds_timeline(part)
    violations: list[RangeViolation] = []
    tier_counts: dict[str, dict[str, int]] = {
        tier: {"written": 0, "sounding": 0} for tier in TIER_ORDER
    }
    instrument_change_addresses: list[dict[str, Any]] = []
    checked = 0
    grid = score.measure_grid()
    index_by_number: dict[tuple[Any, ...], int] = {}
    for index, measure in enumerate(grid, start=1):
        index_by_number.setdefault(measure.identity_key(), index)

    for measure in part.measures:
        physical_index = index_by_number.get(measure.identity_key(), 0)
        for change in measure.instrument_changes:
            instrument_change_addresses.append(
                {
                    "measure": measure.number,
                    "measure_label": measure.label,
                    "measure_index": physical_index,
                    "staff": change.staff,
                    "offset": change.offset,
                    "instrument_id": change.instrument_id,
                    "instrument_name": change.instrument_name,
                    "revalidated": True,
                }
            )
        for event in sorted(measure.events, key=lambda item: parse_fraction(item.offset)):
            if event.kind != "note":
                continue
            transpose, active_change = active_instrument_state(
                part, measure.number, event.staff, event.offset
            )
            bounds = (
                bounds_for_instrument_change(active_change, base)
                if active_change is not None
                else base
            )
            if active_change is None and transpose is not None:
                bounds = RangeBounds(
                    instrument_id=bounds.instrument_id,
                    instrument_name=bounds.instrument_name,
                    transpose=transpose,
                    written=bounds.written,
                    sounding=bounds.sounding,
                )
            for pitch in event.pitches:
                checked += 1
                written_midi = pitch_to_midi(pitch)
                sounded_midi = written_midi + (
                    bounds.transpose.total_chromatic() if bounds.transpose else 0
                )
                for tier in TIER_ORDER:
                    for representation in ("written", "sounding"):
                        limit = bounds.limit(tier, representation)
                        if limit is None:
                            continue
                        midi = written_midi if representation == "written" else sounded_midi
                        outcome = _violation_for(midi=midi, limit=limit, tier=tier)
                        if outcome is None:
                            continue
                        direction, distance = outcome
                        tier_counts[tier][representation] += 1
                        suggestion = None
                        if include_suggestions:
                            suggestion = octave_shift_into(midi, limit)
                        violations.append(
                            RangeViolation(
                                part_id=part.id,
                                part_name=part.name,
                                staff=event.staff,
                                voice=event.voice,
                                measure_number=measure.number,
                                measure_label=measure.label,
                                physical_index=physical_index,
                                offset=event.offset,
                                event_id=event.id,
                                written_pitch=pitch.model_dump(mode="json"),
                                written_midi=written_midi,
                                sounding_midi=sounded_midi,
                                representation=representation,
                                tier=tier,
                                severity=TIER_SEVERITY[tier],
                                violated_range=limit.model_dump(mode="json"),
                                direction=direction,
                                distance_semitones=distance,
                                instrument_id=bounds.instrument_id,
                                instrument_name=bounds.instrument_name,
                                suggested_octave_semitones=suggestion,
                            )
                        )

    selected = [item for item in violations if item.tier == range_tier]
    highest = "none"
    if violations:
        highest = max(violations, key=lambda item: SEVERITY_RANK[item.severity]).severity
    return {
        "part_id": part_id,
        "part_name": part.name,
        "range_tier": range_tier,
        "checked_pitches": checked,
        "bounds": base.as_dict(),
        "violations": [item.as_dict() for item in violations],
        "violations_at_selected_tier": [item.as_dict() for item in selected],
        "tier_counts": tier_counts,
        "highest_severity": highest,
        "errors": sum(1 for item in violations if item.severity == "error"),
        "warnings": sum(1 for item in violations if item.severity == "warning"),
        "instrument_changes": instrument_change_addresses,
        "valid": not selected,
    }


def check_part_playable_range(
    score: ScoreSpec,
    part_id: str,
    *,
    range_tier: RangeTier = "standard",
    include_suggestions: bool = True,
) -> dict[str, Any]:
    """A single-tier view of :func:`evaluate_part_ranges`."""
    report = evaluate_part_ranges(
        score, part_id, range_tier=range_tier, include_suggestions=include_suggestions
    )
    selected = report["violations_at_selected_tier"]
    written = [item for item in selected if item["representation"] == "written"]
    sounding = [item for item in selected if item["representation"] == "sounding"]
    bounds = report["bounds"]
    return {
        **report,
        "written_pitch_range": bounds["written"].get(range_tier),
        "sounding_pitch_range": bounds["sounding"].get(range_tier),
        "out_of_written_range": written,
        "out_of_sounding_range": sounding,
    }


def suggest_octave_passages(
    score: ScoreSpec,
    part_id: str,
    *,
    range_tier: RangeTier = "standard",
) -> list[OctaveSuggestion]:
    """Group required octave shifts into contiguous passages.

    Shifting individual notes destroys melodic contour. The suggestions here
    keep a passage intact: consecutive events in one staff and voice that all
    need the same octave move are proposed as a single shift, and the passage is
    only reported as resolving when the shift fixes every note in it.
    """
    try:
        part = next(item for item in score.parts if item.id == part_id)
    except StopIteration as exc:
        raise KeyError(f"Unknown part id: {part_id}") from exc

    base = part_bounds(part)
    grid = score.measure_grid()
    index_by_key = {
        measure.identity_key(): index for index, measure in enumerate(grid, start=1)
    }

    streams: dict[tuple[int, int], list[tuple[int, int, Any, Any]]] = {}
    for measure in part.measures:
        physical = index_by_key.get(measure.identity_key(), 0)
        for event in sorted(measure.events, key=lambda item: parse_fraction(item.offset)):
            if event.kind != "note":
                continue
            streams.setdefault((event.staff, event.voice), []).append(
                (physical, measure.number, measure, event)
            )

    suggestions: list[OctaveSuggestion] = []
    for (staff, voice), stream in sorted(streams.items()):
        current: OctaveSuggestion | None = None
        for physical, number, measure, event in stream:
            transpose, active_change = active_instrument_state(
                part, measure.number, event.staff, event.offset
            )
            bounds = (
                bounds_for_instrument_change(active_change, base)
                if active_change is not None
                else base
            )
            effective = transpose if active_change is None else bounds.transpose
            written_limit = bounds.limit(range_tier, "written")
            sounding_limit = bounds.limit(range_tier, "sounding")
            required: int | None = 0
            resolves = True
            for pitch in event.pitches:
                written_midi = pitch_to_midi(pitch)
                sounded_midi = written_midi + (
                    effective.total_chromatic() if effective else 0
                )
                shifts = [
                    octave_shift_into(written_midi, written_limit),
                    octave_shift_into(sounded_midi, sounding_limit),
                ]
                for shift in shifts:
                    if shift is None:
                        resolves = False
                        continue
                    if shift and (required == 0 or required is None):
                        required = shift
                    elif shift and required and shift != required:
                        resolves = False
            if not required:
                current = None
                continue
            if (
                current is not None
                and current.semitones == required
                and current.end_index + 1 >= physical
            ):
                current.end_measure = number
                current.end_index = physical
                current.event_ids.append(event.id)
                current.resolves = current.resolves and resolves
                continue
            current = OctaveSuggestion(
                part_id=part_id,
                staff=staff,
                voice=voice,
                start_measure=number,
                end_measure=number,
                start_index=physical,
                end_index=physical,
                event_ids=[event.id],
                semitones=required,
                resolves=resolves,
            )
            suggestions.append(current)
    return suggestions


def apply_octave_suggestions(
    part: PartSpec,
    suggestions: list[OctaveSuggestion],
) -> list[dict[str, Any]]:
    """Apply passage-level octave shifts in place and report every change."""
    wanted = {
        event_id: suggestion.semitones
        for suggestion in suggestions
        for event_id in suggestion.event_ids
    }
    applied: list[dict[str, Any]] = []
    for measure in part.measures:
        for event in measure.events:
            shift = wanted.get(event.id)
            if not shift or event.kind != "note":
                continue
            new_pitches = []
            for pitch in event.pitches:
                moved = pitch.model_copy(update={"octave": pitch.octave + (shift // 12)})
                applied.append(
                    {
                        "measure": measure.number,
                        "measure_label": measure.label,
                        "event_id": event.id,
                        "from": pitch.model_dump(mode="json"),
                        "to": moved.model_dump(mode="json"),
                        "semitones": shift,
                    }
                )
                new_pitches.append(moved)
            event.pitches = new_pitches
    return applied


# ------------------------------------------------------- instrument replacement
def replace_part_instrument(
    score: ScoreSpec,
    *,
    part_id: str,
    target: InstrumentProfile,
    preserve: Literal["sounding_pitch", "written_pitch"] = "sounding_pitch",
    update_key_signatures: bool = True,
    update_clefs: bool = True,
    update_staves: bool = True,
    transpose_harmonies: bool = True,
    instrument_changes_policy: InstrumentChangesPolicy = "preserve",
    range_policy: RangePolicy = "report",
    range_tier: RangeTier = "standard",
) -> tuple[ScoreSpec, dict[str, Any]]:
    """Replace a part while preserving sounding pitch unless requested otherwise.

    Existing mid-score instrument changes are preserved by default. Notes before
    each preserved change are rewritten for the new base instrument; once a
    preserved instrument change takes effect, its existing transposition remains
    authoritative. ``replace_all`` removes those changes and treats the target
    instrument as active for the complete part.

    ``range_policy`` never rewrites register unless ``auto_octave`` is asked for
    explicitly, and ``auto_octave`` moves whole passages rather than individual
    notes so melodic contour survives.
    """
    candidate = score.model_copy(deep=True)
    try:
        part = next(item for item in candidate.parts if item.id == part_id)
    except StopIteration as exc:
        raise KeyError(f"Unknown part id: {part_id}") from exc

    source = {
        "name": part.name,
        "musescore_instrument_id": part.musescore_instrument_id,
        "musicxml_instrument_id": part.musicxml_instrument_id,
        "staves": part.staves,
        "clefs": [item.model_dump(mode="json") for item in part.default_clefs],
        "transpose": part.transpose.model_dump(mode="json") if part.transpose else None,
    }
    preserved_clefs: list[ClefSpec] = [item.model_copy(deep=True) for item in part.default_clefs]
    old_base = part.transpose.model_copy(deep=True) if part.transpose else TransposeSpec()
    base_interval = replacement_interval(old_base, target.transpose, preserve=preserve)
    policy = target.preferred_accidentals
    pitch_count = 0
    sounding_mismatches = 0

    if preserve == "sounding_pitch":
        original_part = next(item for item in score.parts if item.id == part_id)
        for measure in part.measures:
            original_measure = next(
                item
                for item in original_part.measures
                if item.identity_key() == measure.identity_key()
            )
            for event in measure.events:
                original_event = next(
                    (item for item in original_measure.events if item.id == event.id), None
                )
                source_offset = original_event.offset if original_event is not None else event.offset
                effective_old, active_change = active_instrument_state(
                    original_part, measure.number, event.staff, source_offset
                )
                effective_new = (
                    effective_old
                    if instrument_changes_policy == "preserve" and active_change is not None
                    else target.transpose
                )
                interval = replacement_interval(effective_old, effective_new, preserve=preserve)
                if event.kind == "note":
                    new_pitches: list[PitchSpec] = []
                    for pitch in event.pitches:
                        before_sounding = sounding_midi(pitch, effective_old)
                        new_pitch = transpose_pitch(
                            pitch,
                            diatonic=interval.diatonic,
                            chromatic=interval.chromatic,
                            accidental_policy=policy,
                        )
                        after_sounding = sounding_midi(new_pitch, effective_new)
                        sounding_mismatches += int(after_sounding != before_sounding)
                        new_pitches.append(new_pitch)
                        pitch_count += 1
                    event.pitches = new_pitches

            if transpose_harmonies:
                transposed: list[HarmonySpec] = []
                for harmony in measure.harmonies:
                    effective_old, active_change = active_instrument_state(
                        original_part, measure.number, harmony.staff, harmony.offset
                    )
                    effective_new = (
                        effective_old
                        if instrument_changes_policy == "preserve" and active_change is not None
                        else target.transpose
                    )
                    interval = replacement_interval(
                        effective_old, effective_new, preserve=preserve
                    )
                    transposed.append(transpose_harmony(harmony, interval, accidental_policy=policy))
                measure.harmonies = transposed

            if update_key_signatures and measure.key is not None:
                source_at_start, active_at_start = active_instrument_state(
                    original_part, measure.number, 1, "0/1"
                )
                if not (instrument_changes_policy == "preserve" and active_at_start is not None):
                    key_interval = replacement_interval(
                        source_at_start, target.transpose, preserve=preserve
                    )
                    measure.key = transpose_key_signature(
                        measure.key, key_interval, accidental_policy=policy
                    )

        if update_key_signatures:
            effective_default_key = part.default_key or candidate.default_key
            part.default_key = transpose_key_signature(
                effective_default_key, base_interval, accidental_policy=policy
            )

    if instrument_changes_policy == "replace_all":
        for measure in part.measures:
            measure.instrument_changes = []

    metadata_notes = _replace_metadata(
        part, target, update_clefs=update_clefs, update_staves=update_staves
    )
    if not update_clefs:
        # ``_replace_metadata`` leaves clefs untouched, but restore the captured
        # configuration defensively so the invariant is explicit and testable.
        part.default_clefs = preserved_clefs

    octave_adjustments: list[dict[str, Any]] = []
    octave_suggestions: list[dict[str, Any]] = []
    if range_policy in {"suggest_octaves", "auto_octave"}:
        proposals = suggest_octave_passages(candidate, part_id, range_tier=range_tier)
        octave_suggestions = [item.as_dict() for item in proposals]
        if range_policy == "auto_octave":
            octave_adjustments = apply_octave_suggestions(part, proposals)

    candidate.revision = score.revision + 1
    range_report = evaluate_part_ranges(
        candidate, part_id, range_tier=range_tier, include_suggestions=True
    )
    if range_policy == "fail" and not range_report["valid"]:
        raise ValueError(
            f"Instrument replacement creates notes outside the target {range_tier} "
            f"range ({len(range_report['violations_at_selected_tier'])} pitches)"
        )

    report = {
        "part_id": part_id,
        "preserve": preserve,
        "source": source,
        "target": target.as_dict(),
        "written_interval": base_interval.as_dict(),
        "transposed_pitches": pitch_count,
        "sounding_pitch_mismatches": sounding_mismatches,
        "instrument_changes_policy": instrument_changes_policy,
        "clefs_updated": update_clefs,
        "staves_updated": update_staves and part.staves == target.staves,
        "metadata_notes": metadata_notes,
        "range_policy": range_policy,
        "range_tier": range_tier,
        "range": range_report,
        "out_of_written_range": [
            item
            for item in range_report["violations_at_selected_tier"]
            if item["representation"] == "written"
        ],
        "out_of_sounding_range": [
            item
            for item in range_report["violations_at_selected_tier"]
            if item["representation"] == "sounding"
        ],
        "octave_suggestions": octave_suggestions,
        "octave_adjustments": octave_adjustments,
    }
    return candidate, report


__all__ = [
    "InstrumentChangesPolicy",
    "RangePolicy",
    "RangeTier",
    "ReplacementInterval",
    "active_instrument_state",
    "apply_octave_suggestions",
    "check_part_playable_range",
    "concert_pitch_for",
    "evaluate_part_ranges",
    "pitch_to_midi",
    "replace_part_instrument",
    "replacement_interval",
    "sounding_midi",
    "suggest_octave_passages",
    "transpose_harmony",
    "transpose_key_signature",
    "transpose_pitch",
]
