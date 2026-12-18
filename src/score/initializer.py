"""Generic score construction helpers for single parts and full scores."""

from __future__ import annotations

import re
import uuid
from fractions import Fraction

from pydantic import ValidationError

from ..instruments import PartTemplate, get_instrument_profile
from ..models import (
    ClefSpec,
    KeySignatureSpec,
    MeasureSpec,
    PartGroupSpec,
    PartSpec,
    ScoreSpec,
    TimeSignatureSpec,
    TransposeSpec,
)
from .transposition import ReplacementInterval, transpose_key_signature


def parse_time_signature(value: str) -> TimeSignatureSpec:
    """Parse ``beats/beat-type`` syntax, including additive meters."""
    try:
        beats, beat_type = value.split("/", 1)
        return TimeSignatureSpec(beats=beats, beat_type=int(beat_type))
    except (ValueError, ValidationError) as exc:
        raise ValueError("time_signature must look like '4/4' or '3+2/8'") from exc


def safe_part_id(value: str, index: int) -> str:
    """Return an XML-safe and canonical part identifier."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip("-.")
    if not cleaned or not (cleaned[0].isalpha() or cleaned[0] == "_"):
        cleaned = f"P{index}-{cleaned}" if cleaned else f"P{index}"
    return cleaned


def midi_channel(index: int, percussion: bool) -> int:
    """Allocate a one-based MIDI channel while reserving channel 10 for drums."""
    if percussion:
        return 10
    channel = ((index - 1) % 15) + 1
    return channel + 1 if channel >= 10 else channel


def part_from_template(
    template: PartTemplate,
    *,
    index: int,
    duplicate_number: int | None,
    measure_numbers: list[int],
    key: KeySignatureSpec,
) -> PartSpec:
    """Expand a compact catalog template into a complete canonical part."""
    profile = get_instrument_profile(template.instrument)
    suffix = f" {duplicate_number}" if duplicate_number is not None else ""
    name = template.name or f"{profile.name}{suffix}"
    abbreviation = template.abbreviation or (
        f"{profile.abbreviation} {duplicate_number}"
        if duplicate_number is not None
        else profile.abbreviation
    )
    part_id = template.id or safe_part_id(f"P{index}-{profile.id}{suffix}", index)
    return PartSpec(
        id=part_id,
        name=name,
        abbreviation=abbreviation,
        instrument_name=profile.name,
        instrument_sound=profile.instrument_sound,
        musescore_instrument_id=profile.musescore_instrument_id,
        musicxml_instrument_id=profile.musicxml_instrument_id,
        midi_channel=midi_channel(index, profile.percussion),
        midi_program=profile.midi_program,
        midi_volume=profile.playback.midi_volume,
        midi_pan=profile.playback.midi_pan,
        midi_unpitched=profile.midi_unpitched,
        staves=profile.staves,
        transpose=profile.transpose.model_copy(deep=True),
        default_key=key.model_copy(deep=True),
        default_clefs=[item.model_copy(deep=True) for item in profile.clefs],
        preferred_accidentals=profile.preferred_accidentals,
        written_pitch_range=(
            profile.written_pitch_range.model_copy(deep=True)
            if profile.written_pitch_range
            else None
        ),
        sounding_pitch_range=(
            profile.sounding_pitch_range.model_copy(deep=True)
            if profile.sounding_pitch_range
            else None
        ),
        absolute_written_pitch_range=(
            profile.absolute_written_pitch_range.model_copy(deep=True)
            if profile.absolute_written_pitch_range else None
        ),
        absolute_sounding_pitch_range=(
            profile.absolute_sounding_pitch_range.model_copy(deep=True)
            if profile.absolute_sounding_pitch_range else None
        ),
        comfortable_written_pitch_range=(
            profile.comfortable_written_pitch_range.model_copy(deep=True)
            if profile.comfortable_written_pitch_range else None
        ),
        comfortable_sounding_pitch_range=(
            profile.comfortable_sounding_pitch_range.model_copy(deep=True)
            if profile.comfortable_sounding_pitch_range else None
        ),
        instrument_variant=profile.variant,
        percussion=profile.percussion,
        soloist=template.soloist,
        visible=template.visible,
        score_order=index - 1,
        measures=[MeasureSpec(number=number) for number in measure_numbers],
    )


def written_key(key: KeySignatureSpec, transpose: TransposeSpec) -> KeySignatureSpec:
    """The key a part with ``transpose`` prints when the music sounds in ``key``."""
    return transpose_key_signature(
        key, ReplacementInterval(diatonic=-transpose.total_diatonic(),
                                 chromatic=-transpose.total_chromatic()))


def build_initialized_score(
    *,
    title: str,
    measures: int,
    parts: list[PartTemplate],
    first_measure_number: int = 1,
    time_signature: str = "4/4",
    key_fifths: int = 0,
    key_mode: str = "major",
    composer: str | None = None,
    document_id: str | None = None,
    divisions: int = 480,
    concert_pitch: bool = False,
    part_groups: list[PartGroupSpec] | None = None,
    pickup: str | None = None,
    key_is_written: bool = False,
) -> ScoreSpec:
    """Build an empty generic score from ordered instrument templates.

    Repeated profiles are numbered automatically. Every part receives the same
    ordered canonical measure numbers, which is required for full-score patches.

    ``key_fifths`` is the key the score sounds in. A transposing part prints
    another one - an E-flat baritone saxophone in a piece in E-flat prints no
    sharps or flats - and each part is given the key it prints, unless
    ``key_is_written`` says the key given is the one every part prints (a
    single part copied from its own page). Giving every part the concert key
    reads each note of a transposing part against the wrong key: its unmarked
    A comes out A flat.

    ``concert_pitch`` says how the score is meant to be shown, not how its
    notes are kept: a pitch is always the note as its part prints it (see
    :class:`PitchSpec`), and the writer, the live sync and the checks add the
    transposition to it. A transposing part of a concert-pitch score is
    therefore given its own written key as well.

    ``pickup`` makes the first measure an upbeat of that length, ``"1/4"``,
    which is numbered 0 when ``first_measure_number`` is 0.
    """
    if not parts:
        raise ValueError("At least one part is required")
    if measures < 1 or measures > 10000:
        raise ValueError("measures must be between 1 and 10000")
    if first_measure_number < 0 or first_measure_number > 100000:
        raise ValueError("first_measure_number must be between 0 and 100000")
    if first_measure_number == 0 and pickup is None:
        raise ValueError("first_measure_number 0 is a pickup bar: give its length in "
                         "pickup, for example '1/4'")
    pickup_length: Fraction | None = None
    final_measure_number = first_measure_number + measures - 1
    if final_measure_number > 100000:
        raise ValueError("the final measure number must not exceed 100000")

    numbers = list(range(first_measure_number, final_measure_number + 1))
    time = parse_time_signature(time_signature)
    key = KeySignatureSpec(fifths=key_fifths, mode=key_mode)
    if pickup is not None:
        try:
            pickup_length = Fraction(pickup)
        except (ValueError, ZeroDivisionError) as exc:
            raise ValueError(f"pickup {pickup!r} is not a length such as '1/4'") from exc
        bar = Fraction(sum(int(part) for part in str(time.beats).split("+")), time.beat_type)
        if not 0 < pickup_length < bar:
            raise ValueError(f"a pickup is shorter than its bar ({bar}): got {pickup}")

    totals: dict[str, int] = {}
    for template in parts:
        profile = get_instrument_profile(template.instrument)
        totals[profile.id] = totals.get(profile.id, 0) + 1

    seen: dict[str, int] = {}
    score_parts: list[PartSpec] = []
    for index, template in enumerate(parts, start=1):
        profile = get_instrument_profile(template.instrument)
        seen[profile.id] = seen.get(profile.id, 0) + 1
        duplicate_number = seen[profile.id] if totals[profile.id] > 1 else None
        printed = key
        if not (key_is_written or profile.percussion):
            printed = written_key(key, profile.transpose)
        part = part_from_template(
            template,
            index=index,
            duplicate_number=duplicate_number,
            measure_numbers=numbers,
            key=printed,
        )
        if pickup_length is not None:
            part.measures[0].actual_duration = str(pickup_length)
            part.measures[0].implicit = True
        score_parts.append(part)

    return ScoreSpec(
        document_id=document_id or f"score-{uuid.uuid4().hex[:12]}",
        title=title,
        composer=composer,
        divisions=divisions,
        default_time=time,
        default_key=key,
        default_clefs=[ClefSpec(sign="G", line=2, staff=1)],
        concert_pitch=concert_pitch,
        parts=score_parts,
        part_groups=part_groups or [],
        metadata={
            "status": "draft",
            "created_by": "musescore-scribe-mcp",
            "source_type": "score-transcription",
            "source_first_measure": numbers[0],
            "source_last_measure": numbers[-1],
        },
    )
