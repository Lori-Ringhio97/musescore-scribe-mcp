"""Structural and rhythmic validation for canonical score documents."""

from __future__ import annotations

import re
from collections import defaultdict
from fractions import Fraction
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models import (
    DirectionSpec,
    EventSpec,
    MeasureSpec,
    PartSpec,
    PitchSpec,
    ScoreSpec,
    TimeSignatureSpec,
    parse_fraction,
)
from .beams import beam_groups


class ValidationIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["error", "warning"]
    code: str
    message: str
    part_id: str | None = None
    measure_number: int | None = None
    event_id: str | None = None
    direction_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ValidationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    strict_rhythm: bool
    errors: list[ValidationIssue]
    warnings: list[ValidationIssue]
    checked_parts: int
    checked_measures: int
    checked_events: int

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def duration_to_ticks(value: Fraction, divisions: int) -> int | None:
    ticks = value * divisions * 4
    if ticks.denominator != 1:
        return None
    return ticks.numerator


def _issue(
    severity: Literal["error", "warning"],
    code: str,
    message: str,
    *,
    part_id: str | None = None,
    measure_number: int | None = None,
    event_id: str | None = None,
    direction_id: str | None = None,
    **details: Any,
) -> ValidationIssue:
    return ValidationIssue(
        severity=severity,
        code=code,
        message=message,
        part_id=part_id,
        measure_number=measure_number,
        event_id=event_id,
        direction_id=direction_id,
        details=details,
    )


def _check_event_spanners(
    event: EventSpec,
    counters: dict[tuple[str, int], int],
    issues: list[ValidationIssue],
    *,
    part_id: str,
    measure_number: int,
) -> None:
    for family, marks in (
        ("slur", event.slurs),
        ("glissando", event.glissandi),
        ("tuplet", event.tuplet_marks),
        ("wavy-line", event.wavy_lines),
    ):
        for mark in marks:
            key = (family, mark.number)
            if mark.type == "start":
                counters[key] += 1
            elif mark.type == "stop":
                if counters[key] <= 0:
                    issues.append(
                        _issue(
                            "error",
                            "SPANNER_STOP_WITHOUT_START",
                            f"{family} {mark.number} stops without a matching start",
                            part_id=part_id,
                            measure_number=measure_number,
                            event_id=event.id,
                        )
                    )
                else:
                    counters[key] -= 1


def _check_ties(
    event: EventSpec,
    open_ties: dict[tuple[int, int, tuple[str, int, int] | None], list[int]],
    issues: list[ValidationIssue],
    *,
    part_id: str,
    measure_number: int,
) -> None:
    """Match a tie's two ends, note by note.

    A tie is the one spanner nothing checked: it is written as a mark on the
    note it leaves and another on the note it arrives at, and a start with no
    arrival is silent - the exporter writes it, and the reader draws a tie to
    nowhere. Matching them here needs the pitch as well as the voice, because a
    chord can tie one of its notes and move the others, so "a tie is open in
    this voice" is not enough to say which note it is waiting for. And the
    staff: voices are numbered on each staff, so voice 1 of a piano's right hand
    and voice 1 of its left would otherwise end each other's ties.
    """
    if event.kind == "rest":
        return
    pitches: list[PitchSpec | None] = list(event.pitches) or [None]
    for pitch in pitches:
        key = (event.staff, event.voice,
               None if pitch is None
               else (pitch.step, pitch.alter, pitch.octave))
        ties = list(event.ties)
        if pitch is not None:
            ties.extend(tie for tie in pitch.ties if tie not in ties)
        if "stop" in ties:
            if open_ties.get(key):
                open_ties[key].pop()
            else:
                issues.append(
                    _issue(
                        "error",
                        "TIE_STOP_WITHOUT_START",
                        "Tie stops on a note no tie was left open for.",
                        part_id=part_id,
                        measure_number=measure_number,
                        event_id=event.id,
                    )
                )
        if "start" in ties:
            open_ties.setdefault(key, []).append(measure_number)


def _check_direction_spanners(
    direction: DirectionSpec,
    counters: dict[tuple[str, int], int],
    issues: list[ValidationIssue],
    *,
    part_id: str,
    measure_number: int,
) -> None:
    if direction.kind not in {"wedge", "octave_shift", "dashes", "bracket", "pedal"}:
        return
    value = (direction.value or "").lower()
    key = (direction.kind, direction.number)
    if value in {"crescendo", "diminuendo", "up", "down", "start", "resume", "sostenuto"}:
        counters[key] += 1
    elif value in {"stop", "end", "release"}:
        if counters[key] <= 0:
            issues.append(
                _issue(
                    "error",
                    "DIRECTION_SPANNER_STOP_WITHOUT_START",
                    f"{direction.kind} {direction.number} stops without a matching start",
                    part_id=part_id,
                    measure_number=measure_number,
                    direction_id=direction.id,
                )
            )
        else:
            counters[key] -= 1


def _unbeamed_in_a_group(measure: MeasureSpec, duration: Fraction,
                         time: TimeSignatureSpec | None = None) -> list[EventSpec]:
    """Notes that share a beam group with a neighbour but carry no beam.

    A note alone in its group is *drawn* with a flag and is not a problem; the
    hazard is a note that belongs with its neighbours and has nothing saying so,
    because in a file that beams anything at all MuseScore will flag it.
    """
    return [event
            for group in beam_groups(measure, duration, time) if len(group) > 1
            for event in group if not event.beams]


# A staff shared by two players is named for both of them: "Corno 1.2 (F)",
# "Trombone 1.2", "Fl. 1/2". The pattern is the pair of numbers, not the
# instrument, so it holds for any section and any language.
_TWO_PLAYERS = re.compile(r"(?<!\d)([1-9])\s*[./]\s*([1-9])(?!\d)")

# The ornaments that print a trill; a run of grace notes after one of them
# belongs to it.
_TRILLS = {"trill-mark", "shake", "inverted-mordent", "mordent"}


def _shares_a_staff(part: PartSpec) -> bool:
    """Whether the part's name says two players read from this one staff."""
    return any(text and _TWO_PLAYERS.search(text)
               for text in (part.name, part.abbreviation))


def _voices_used(part: PartSpec) -> set[tuple[int, int]]:
    return {(event.staff, event.voice)
            for measure in part.measures for event in measure.events}


def _tuplet_shaped_slurs(measure: MeasureSpec) -> list[EventSpec]:
    """Slurs whose two ends are exactly a tuplet's two ends.

    A tuplet is printed with a bracket over it and a number in the middle, and
    on a crowded page that bracket looks like the slur it sits where. A slur
    that begins on the note a tuplet begins on and ends on the note it ends on,
    in the same voice, with nothing else under it, is more often that bracket
    read twice than a phrase mark.
    """
    out: list[EventSpec] = []
    by_voice: dict[tuple[int, int], list[EventSpec]] = defaultdict(list)
    for event in measure.events:
        by_voice[(event.staff, event.voice)].append(event)
    for stream in by_voice.values():
        open_at: dict[int, EventSpec] = {}
        for event in stream:
            for mark in event.slurs:
                if mark.type == "start":
                    open_at[mark.number] = event
                elif mark.type == "stop" and mark.number in open_at:
                    start = open_at.pop(mark.number)
                    opens = any(m.type == "start" for m in start.tuplet_marks)
                    closes = any(m.type == "stop" for m in event.tuplet_marks)
                    if opens and closes and start is not event:
                        out.append(start)
    return out


def _grace_run_after_a_trill(previous: MeasureSpec | None,
                             measure: MeasureSpec) -> EventSpec | None:
    """A measure opening with grace notes after a bar that ends on a trill.

    A trill is written out at its end: the two or three small notes that turn it
    into the note below and back. They are printed before the bar line, because
    they belong to the trilled note - and a reader who meets them at the left of
    the next bar takes them for an acciaccatura on its first note instead, which
    both moves them a bar and detaches them from the trill they finish.
    """
    if previous is None:
        return None
    sounding = [event for event in previous.events
                if event.grace is None and event.kind != "rest"]
    if not sounding:
        return None
    last = sounding[-1]
    trilled = (set(last.ornaments) & _TRILLS) or any(
        mark.type == "start" for mark in last.wavy_lines)
    if not trilled:
        return None
    for event in measure.events:
        if event.grace is not None:
            return event
        if event.kind != "rest":
            return None
    return None


def _played(measure: MeasureSpec, staff: int | None = None) -> list[EventSpec]:
    """The notes a player actually plays: no cues, no grace notes."""
    return [event for event in measure.events
            if event.kind != "rest" and not event.cue and event.grace is None
            and (staff is None or event.staff == staff)]


def _dynamics_on_rests(measure: MeasureSpec) -> list[DirectionSpec]:
    """Dynamics standing on a rest in a bar where a note comes later.

    A dynamic is printed under the note it applies to. Entered from a table
    keyed by bar it lands on the downbeat instead, and in a bar that opens with
    a rest that is a beat - or two - before the note it belongs to. Every
    dynamic entered that way in a bar that opens with a rest is misplaced.
    """
    out: list[DirectionSpec] = []
    for direction in measure.directions:
        if direction.kind != "dynamic":
            continue
        at = parse_fraction(direction.offset)
        notes = _played(measure, direction.staff)
        if any(parse_fraction(event.offset) == at for event in notes):
            continue
        if any(parse_fraction(event.offset) > at for event in notes):
            out.append(direction)
    return out


def _pitch_ties(event: EventSpec) -> set[str]:
    marks: set[str] = set(event.ties)
    for pitch in event.pitches:
        marks |= set(pitch.ties)
    return marks


_SHARPS = "FCGDAEB"


def _key_alter(fifths: int, step: str) -> int:
    """What the key signature does to a letter: +1, -1 or 0."""
    if fifths > 0:
        return 1 if step in _SHARPS[:fifths] else 0
    if fifths < 0:
        return -1 if step in _SHARPS[::-1][:-fifths] else 0
    return 0


def _accidental_not_carried(measure: MeasureSpec, fifths: int = 0) -> list[EventSpec]:
    """A note back to the key signature's accidental after another one in its bar.

    On paper an accidental lasts to the end of the bar: a copyist writes the
    natural once and every later note of that letter in the bar is natural too.
    A transcription entered note by note reads each note against the key
    signature alone, so the second note comes back sharp - and MuseScore prints
    a sharp the page never had. Only a change back to the key signature's
    accidental, with nothing entered for it and no tie into it, is looked at:
    any other change needs a sign by any rule and was meant.
    """
    out: list[EventSpec] = []
    current: dict[tuple[int, str, int], int] = {}
    for event in sorted(_played(measure), key=lambda e: parse_fraction(e.offset)):
        for pitch in event.pitches:
            key = (event.staff, pitch.step, pitch.octave)
            before = current.get(key)
            current[key] = pitch.alter
            if before is None or before == pitch.alter:
                continue
            if pitch.alter != _key_alter(fifths, pitch.step):
                continue
            if "stop" in _pitch_ties(event) or event.accidental:
                continue
            out.append(event)
    return out


def _cancelled_without_a_sign(previous: MeasureSpec | None,
                              measure: MeasureSpec,
                              fifths: int = 0) -> list[EventSpec]:
    """A note that undoes the previous bar's accidental with nothing printed.

    The bar line cancels an accidental in the rules, but not on the page: the
    engraver of an older part prints the natural - or the sharp, or the flat -
    on the first note of that letter in the next bar, every time. So where a
    transcription has the letter change across the bar line and no accidental
    entered, one of two things was missed:

    * the sign is on the page, and MuseScore will not print it, because by its
      rules it is not needed. Enter it as the note's ``accidental``;
    * there is no sign on the page because the note did not change: it is the
      same note held over a tie, and the arc read as a slur was the tie. A tied
      note carries its accidental across the bar line without repeating it.

    Only a change *back to what the key signature says* is looked at: that is
    the one MuseScore prints nothing for. A change to any other accidental needs
    a sign by any rule and gets one.

    Both happen in a transcription, and neither is visible in the notes
    alone.
    """
    if previous is None:
        return []
    last: dict[tuple[int, str, int], int] = {}
    for event in sorted(_played(previous), key=lambda e: parse_fraction(e.offset)):
        for pitch in event.pitches:
            last[(event.staff, pitch.step, pitch.octave)] = pitch.alter
    out: list[EventSpec] = []
    seen: set[tuple[int, str, int]] = set()
    for event in sorted(_played(measure), key=lambda e: parse_fraction(e.offset)):
        for pitch in event.pitches:
            key = (event.staff, pitch.step, pitch.octave)
            if key in seen:
                continue
            seen.add(key)
            if key not in last or last[key] == pitch.alter:
                continue
            if pitch.alter != _key_alter(fifths, pitch.step):
                continue
            if "stop" in _pitch_ties(event) or event.accidental:
                continue
            out.append(event)
    return out


def _sign_repeated_in_the_bar(measure: MeasureSpec) -> list[EventSpec]:
    """A sharp or flat printed again on a note that already has it in its bar.

    A copyist writes a sign to change a note. Two notes of one letter in a
    bar, the second carrying the same sharp the first already had, is how a
    chromatic step on one letter reads when its natural is taken for a sharp:
    F♮ F♯ (or F♯ F♮) entered as F♯ F♯. In a hurried hand the two signs are
    easily confused, and a natural read as a sharp often lands in such a
    pair. The check sees the pair only where both signs were entered as seen
    (``%``), which is why a sign that looks like a reminder is entered and not
    dropped. Only a sign on the second note, in the same voice, is looked at.
    A printed edition repeats such a sign very rarely, so the pair is worth a
    look.
    """
    out: list[EventSpec] = []
    last: dict[tuple[int, int, str, int], int] = {}
    for event in sorted(_played(measure), key=lambda e: parse_fraction(e.offset)):
        for pitch in event.pitches:
            key = (event.staff, event.voice, pitch.step, pitch.octave)
            before = last.get(key)
            last[key] = pitch.alter
            if before is None or pitch.alter == 0 or pitch.alter != before:
                continue
            if not event.accidental or "stop" in _pitch_ties(event):
                continue
            if event not in out:
                out.append(event)
    return out


def _hairpins_filling_one_bar(measure: MeasureSpec, duration: Fraction
                              ) -> list[DirectionSpec]:
    """A hairpin that starts on the downbeat and stops on the bar line.

    That is the shape a hairpin takes when it is entered as "the bar it is
    in", and it is almost never the shape printed. A hairpin begins under the
    first note it shapes and ends where its point is, which is often a bar or
    two later. A hairpin entered this way rarely matches the page, and is
    sometimes in the wrong bar altogether.
    """
    starts: dict[int, DirectionSpec] = {}
    out: list[DirectionSpec] = []
    for direction in measure.directions:
        if direction.kind != "wedge":
            continue
        value = (direction.value or "").lower()
        at = parse_fraction(direction.offset)
        if value in {"crescendo", "diminuendo"} and at == 0:
            starts[direction.number] = direction
        elif value == "stop" and at == duration and direction.number in starts:
            out.append(starts.pop(direction.number))
    return out


def _repeat_structure(part: PartSpec) -> list[ValidationIssue]:
    """A repeat that opens and never closes, and an ending that starts and never stops.

    A forward repeat sign asks for a backward one later, usually at the end of
    the passage, often with first- and second-ending brackets over its last
    bars. Both close on the same page as they open, and a transcription that
    enters the sign that opens a repeat and misses the one that closes it plays
    the passage once - which nothing else checks, because every bar still adds
    up. A backward repeat with no forward one is normal: it goes back to the
    start of the piece, or of the section after the last double bar.
    """
    issues: list[ValidationIssue] = []
    open_repeat: int | None = None
    open_ending: tuple[int, str] | None = None
    for measure in part.measures:
        for barline in measure.barlines:
            if barline.repeat is not None:
                if barline.repeat.direction == "forward":
                    open_repeat = measure.number
                elif barline.repeat.direction == "backward":
                    open_repeat = None
            if barline.ending is not None:
                if barline.ending.type == "start":
                    open_ending = (measure.number, barline.ending.number)
                else:
                    open_ending = None
    if open_repeat is not None:
        issues.append(_issue(
            "warning", "REPEAT_NEVER_CLOSED",
            "A repeat opens here and no later bar closes it. Look at the end of "
            "the passage on the page for the closing repeat sign, and for the "
            "first- and second-ending brackets over its last bars.",
            part_id=part.id, measure_number=open_repeat))
    if open_ending is not None:
        issues.append(_issue(
            "warning", "ENDING_NEVER_CLOSED",
            f"Ending {open_ending[1]} starts here and never stops: give its last "
            "bar a stop (or discontinue) so the bracket ends where the page ends it.",
            part_id=part.id, measure_number=open_ending[0]))
    return issues


def validate_score(score: ScoreSpec, *, strict_rhythm: bool = False) -> ValidationReport:
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    checked_measures = 0
    checked_events = 0
    # Beams are looked at for the whole score, not per part: MuseScore decides
    # once per file whether it beams the music itself or takes the beams as
    # written, so a handful of beams in one part changes how every other part
    # is drawn. See the warning raised at the end.
    beamed_notes = 0
    unbeamed_notes = 0
    unbeamed_by_measure: list[tuple[str, int, str]] = []

    global_measure_numbers = [measure.number for measure in score.parts[0].measures]
    # by position, not by number: a number restarts between movements, and
    # each movement's bar 1 has a time signature of its own
    expected_time_by_index: list[TimeSignatureSpec] = []
    current_global_time = score.default_time
    for measure in score.parts[0].measures:
        if measure.time:
            current_global_time = measure.time
        expected_time_by_index.append(current_global_time)

    for part in score.parts:
        if [measure.number for measure in part.measures] != global_measure_numbers:
            errors.append(
                _issue(
                    "error",
                    "MEASURE_ALIGNMENT",
                    "All parts must contain the same ordered measure numbers.",
                    part_id=part.id,
                )
            )
            continue

        if _shares_a_staff(part) and len(_voices_used(part)) < 2:
            warnings.append(
                _issue(
                    "warning",
                    "SHARED_STAFF_ONE_VOICE",
                    (
                        f"{part.name or part.id} is named for two players and "
                        "uses one voice throughout. Where the two of them play "
                        "the same rhythm a chord is right; where they do not - "
                        "one holding while the other moves, one resting - they "
                        "are two voices, and writing that as a chord silently "
                        "makes both players play the same rhythm."
                    ),
                    part_id=part.id,
                )
            )

        current_time = score.default_time
        current_fifths = (part.default_key or score.default_key).fifths
        previous_measure: MeasureSpec | None = None
        event_spanners: dict[tuple[str, int], int] = defaultdict(int)
        direction_spanners: dict[tuple[str, int], int] = defaultdict(int)
        open_ties: dict[tuple[int, int, tuple[str, int, int] | None], list[int]] = {}

        for position, measure in enumerate(part.measures):
            checked_measures += 1
            if measure.time:
                current_time = measure.time
            expected_duration = (
                parse_fraction(measure.actual_duration)
                if measure.actual_duration is not None
                else current_time.duration()
            )
            if expected_duration <= 0:
                errors.append(
                    _issue(
                        "error",
                        "INVALID_MEASURE_DURATION",
                        "Measure duration must be positive.",
                        part_id=part.id,
                        measure_number=measure.number,
                    )
                )
                continue

            if position < len(expected_time_by_index):
                global_time = expected_time_by_index[position]
                if current_time.duration() != global_time.duration():
                    warnings.append(
                        _issue(
                            "warning",
                            "PART_TIME_SIGNATURE_DIFFERENCE",
                            "This part has a different effective time signature from the first part.",
                            part_id=part.id,
                            measure_number=measure.number,
                        )
                    )

            expected_ticks = duration_to_ticks(expected_duration, score.divisions)
            if expected_ticks is None:
                errors.append(
                    _issue(
                        "error",
                        "NON_INTEGRAL_MEASURE_TICKS",
                        "Measure duration cannot be represented with the configured divisions.",
                        part_id=part.id,
                        measure_number=measure.number,
                        duration=str(expected_duration),
                        divisions=score.divisions,
                    )
                )

            streams: dict[tuple[int, int], list[EventSpec]] = defaultdict(list)
            seen_event_ids: set[str] = set()
            for event in measure.events:
                checked_events += 1
                if event.id in seen_event_ids:
                    errors.append(
                        _issue(
                            "error",
                            "DUPLICATE_EVENT_ID",
                            f"Duplicate event id {event.id!r}.",
                            part_id=part.id,
                            measure_number=measure.number,
                            event_id=event.id,
                        )
                    )
                seen_event_ids.add(event.id)
                streams[(event.staff, event.voice)].append(event)

                if event.beams:
                    beamed_notes += 1

                offset = parse_fraction(event.offset)
                duration = parse_fraction(event.duration)
                if duration_to_ticks(offset, score.divisions) is None:
                    errors.append(
                        _issue(
                            "error",
                            "NON_INTEGRAL_OFFSET_TICKS",
                            "Event offset cannot be represented with the configured divisions.",
                            part_id=part.id,
                            measure_number=measure.number,
                            event_id=event.id,
                            offset=event.offset,
                            divisions=score.divisions,
                        )
                    )
                if not event.grace and duration_to_ticks(duration, score.divisions) is None:
                    errors.append(
                        _issue(
                            "error",
                            "NON_INTEGRAL_DURATION_TICKS",
                            "Event duration cannot be represented with the configured divisions.",
                            part_id=part.id,
                            measure_number=measure.number,
                            event_id=event.id,
                            duration=event.duration,
                            divisions=score.divisions,
                        )
                    )
                if offset > expected_duration or (
                    not event.grace and offset + duration > expected_duration
                ):
                    errors.append(
                        _issue(
                            "error",
                            "EVENT_OUTSIDE_MEASURE",
                            "Event extends beyond the measure boundary.",
                            part_id=part.id,
                            measure_number=measure.number,
                            event_id=event.id,
                            offset=event.offset,
                            duration=event.duration,
                            measure_duration=str(expected_duration),
                        )
                    )
                _check_event_spanners(
                    event,
                    event_spanners,
                    errors,
                    part_id=part.id,
                    measure_number=measure.number,
                )
                _check_ties(
                    event,
                    open_ties,
                    errors,
                    part_id=part.id,
                    measure_number=measure.number,
                )

            for direction in measure.directions:
                offset = parse_fraction(direction.offset)
                if direction.kind == "tempo" and direction.bpm is None:
                    errors.append(_issue(
                        "error", "TEMPO_WITHOUT_BPM",
                        f"'{direction.value}' returns to a tempo, and no tempo comes before "
                        "it: give its bpm, or put the tempo it returns to earlier.",
                        part_id=part.id, measure_number=measure.number,
                        direction_id=direction.id))
                if offset > expected_duration:
                    errors.append(
                        _issue(
                            "error",
                            "DIRECTION_OUTSIDE_MEASURE",
                            "Direction is positioned beyond the measure boundary.",
                            part_id=part.id,
                            measure_number=measure.number,
                            direction_id=direction.id,
                            offset=direction.offset,
                            measure_duration=str(expected_duration),
                        )
                    )
                if duration_to_ticks(offset, score.divisions) is None:
                    errors.append(
                        _issue(
                            "error",
                            "NON_INTEGRAL_DIRECTION_OFFSET",
                            "Direction offset cannot be represented with the configured divisions.",
                            part_id=part.id,
                            measure_number=measure.number,
                            direction_id=direction.id,
                            offset=direction.offset,
                        )
                    )
                _check_direction_spanners(
                    direction,
                    direction_spanners,
                    errors,
                    part_id=part.id,
                    measure_number=measure.number,
                )

            for (staff, voice), stream in streams.items():
                stream.sort(key=lambda item: (parse_fraction(item.offset), item.id))
                cursor = Fraction(0)
                sounding_events = [item for item in stream if not item.grace]
                for event in sounding_events:
                    offset = parse_fraction(event.offset)
                    duration = parse_fraction(event.duration)
                    if offset < cursor:
                        errors.append(
                            _issue(
                                "error",
                                "VOICE_OVERLAP",
                                "Events overlap in the same staff and voice.",
                                part_id=part.id,
                                measure_number=measure.number,
                                event_id=event.id,
                                staff=staff,
                                voice=voice,
                                previous_end=str(cursor),
                                offset=event.offset,
                            )
                        )
                    elif strict_rhythm and offset > cursor:
                        errors.append(
                            _issue(
                                "error",
                                "VOICE_GAP",
                                "A strict transcription must represent this gap with an explicit rest.",
                                part_id=part.id,
                                measure_number=measure.number,
                                event_id=event.id,
                                staff=staff,
                                voice=voice,
                                gap_start=str(cursor),
                                gap_end=event.offset,
                            )
                        )
                    cursor = max(cursor, offset + duration)
                if strict_rhythm and sounding_events and cursor < expected_duration:
                    errors.append(
                        _issue(
                            "error",
                            "VOICE_INCOMPLETE",
                            "The voice does not fill the complete measure.",
                            part_id=part.id,
                            measure_number=measure.number,
                            staff=staff,
                            voice=voice,
                            filled=str(cursor),
                            expected=str(expected_duration),
                        )
                    )

            for event in _tuplet_shaped_slurs(measure):
                warnings.append(
                    _issue(
                        "warning",
                        "SLUR_MATCHES_A_TUPLET",
                        (
                            "A slur begins and ends exactly where a tuplet "
                            "does. A tuplet is printed with a bracket over it, "
                            "and a bracket read a second time comes out as a "
                            "slur nobody engraved - check the page for an arc "
                            "under the number."
                        ),
                        part_id=part.id,
                        measure_number=measure.number,
                        event_id=event.id,
                    )
                )

            grace = _grace_run_after_a_trill(previous_measure, measure)
            if grace is not None:
                warnings.append(
                    _issue(
                        "warning",
                        "GRACE_RUN_AFTER_A_TRILL",
                        (
                            "This measure opens with grace notes and the one "
                            "before it ends on a trill. Small notes printed "
                            "against a bar line after a trill are that trill's "
                            "termination and belong to the trilled note, on the "
                            "other side of the line."
                        ),
                        part_id=part.id,
                        measure_number=measure.number,
                        event_id=grace.id,
                    )
                )

            for direction in _dynamics_on_rests(measure):
                warnings.append(
                    _issue(
                        "warning",
                        "DYNAMIC_ON_A_REST",
                        (
                            "This dynamic stands on a rest and a note follows "
                            "in the same bar. A dynamic is printed under the "
                            "note it applies to; one entered as 'the bar it is "
                            "in' lands on the downbeat instead."
                        ),
                        part_id=part.id,
                        measure_number=measure.number,
                        direction_id=direction.id,
                    )
                )

            if measure.key is not None:
                current_fifths = measure.key.fifths
            for event in _accidental_not_carried(measure, current_fifths):
                warnings.append(
                    _issue(
                        "warning",
                        "ACCIDENTAL_NOT_CARRIED",
                        (
                            "This note goes back to the key signature after "
                            "another accidental on the same note earlier in the "
                            "bar, and nothing is entered for it. On the page an "
                            "accidental lasts the bar: if the copyist wrote it "
                            "once, enter it on this note too; if the page "
                            "prints the sign here, enter it as the note's "
                            "accidental."
                        ),
                        part_id=part.id,
                        measure_number=measure.number,
                        event_id=event.id,
                    )
                )
            for event in _cancelled_without_a_sign(previous_measure, measure,
                                                   current_fifths):
                warnings.append(
                    _issue(
                        "warning",
                        "ACCIDENTAL_CANCELLED_WITHOUT_A_SIGN",
                        (
                            "This note changes the accidental its letter had "
                            "in the previous bar, and no accidental is entered "
                            "for it. An older part prints that change: if the "
                            "page shows a sign, enter it as the note's "
                            "accidental, because MuseScore will not print it; "
                            "if the page shows none, the note did not change - "
                            "it is tied from the bar before, and the arc read "
                            "as a slur is the tie."
                        ),
                        part_id=part.id,
                        measure_number=measure.number,
                        event_id=event.id,
                    )
                )

            for event in _sign_repeated_in_the_bar(measure):
                warnings.append(
                    _issue(
                        "warning",
                        "ACCIDENTAL_REPEATED_IN_THE_BAR",
                        (
                            "This note prints the same sharp or flat as the note "
                            "of its letter before it in this bar, with nothing "
                            "between to cancel it. A copyist writes a sign to "
                            "change a note, not to repeat one: on a page written "
                            "by hand one of the two signs is usually a natural "
                            "read as a sharp, and the pair is a chromatic step "
                            "on one letter (F natural, F sharp). Look at both "
                            "signs again; if the page really repeats the sign, "
                            "keep it."
                        ),
                        part_id=part.id,
                        measure_number=measure.number,
                        event_id=event.id,
                    )
                )

            for direction in _hairpins_filling_one_bar(measure, expected_duration):
                warnings.append(
                    _issue(
                        "warning",
                        "HAIRPIN_FILLS_ONE_BAR",
                        (
                            "This hairpin runs from the downbeat to the bar "
                            "line, which is the shape of a hairpin entered by "
                            "bar rather than read off the page. Check both "
                            "ends: it begins under the first note it shapes "
                            "and ends at its point, often in a later bar."
                        ),
                        part_id=part.id,
                        measure_number=measure.number,
                        direction_id=direction.id,
                    )
                )

            for event in _unbeamed_in_a_group(measure, expected_duration, current_time):
                unbeamed_notes += 1
                if len(unbeamed_by_measure) < 8:
                    unbeamed_by_measure.append(
                        (part.id, measure.number, event.id))

            if strict_rhythm and not measure.events and measure.multiple_rest is None:
                warnings.append(
                    _issue(
                        "warning",
                        "EMPTY_MEASURE_AUTO_REST",
                        "The MusicXML exporter will create a full-measure rest for this empty measure.",
                        part_id=part.id,
                        measure_number=measure.number,
                    )
                )

            previous_measure = measure

        for key, bars in open_ties.items():
            for bar in bars:
                staff, voice, pitch = key
                target = errors if strict_rhythm else warnings
                name = ("an unpitched note" if pitch is None
                        else f"{pitch[0]}{'#' * max(0, pitch[1])}"
                              f"{'b' * max(0, -pitch[1])}{pitch[2]}")
                where = (f"voice {voice}" if part.staves == 1
                         else f"voice {voice} of staff {staff}")
                target.append(
                    _issue(
                        "error" if strict_rhythm else "warning",
                        "TIE_START_WITHOUT_STOP" if strict_rhythm
                        else "OPEN_TIE_DRAFT",
                        (
                            f"Tie on {name} in {where} starts here and "
                            "never arrives."
                            if strict_rhythm
                            else f"Tie on {name} in {where} is still "
                                 "open in this draft."
                        ),
                        part_id=part.id,
                        measure_number=bar,
                    )
                )

        for (family, number), count in event_spanners.items():
            if not count:
                continue
            target = errors if strict_rhythm else warnings
            target.append(
                _issue(
                    "error" if strict_rhythm else "warning",
                    "UNCLOSED_SPANNER" if strict_rhythm else "OPEN_SPANNER_DRAFT",
                    (
                        f"{family} {number} has {count} unclosed start marker(s)."
                        if strict_rhythm
                        else (
                            f"{family} {number} is still open in this draft; "
                            "close it before strict validation."
                        )
                    ),
                    part_id=part.id,
                    open_markers=count,
                )
            )
        for (family, number), count in direction_spanners.items():
            if not count:
                continue
            target = errors if strict_rhythm else warnings
            target.append(
                _issue(
                    "error" if strict_rhythm else "warning",
                    (
                        "UNCLOSED_DIRECTION_SPANNER"
                        if strict_rhythm
                        else "OPEN_DIRECTION_SPANNER_DRAFT"
                    ),
                    (
                        f"{family} {number} has {count} unclosed start marker(s)."
                        if strict_rhythm
                        else (
                            f"{family} {number} is still open in this draft; "
                            "close it before strict validation."
                        )
                    ),
                    part_id=part.id,
                    open_markers=count,
                )
            )

    # repeats are the score's, written on every part alike: check them once
    if score.parts:
        warnings.extend(_repeat_structure(score.parts[0]))

    if beamed_notes and unbeamed_notes:
        part_id, measure_number, event_id = unbeamed_by_measure[0]
        warnings.append(
            _issue(
                "warning",
                "PARTIAL_BEAMS",
                (
                    f"{beamed_notes} note(s) carry beams, and {unbeamed_notes} "
                    "note(s) that belong in a beam group with a neighbour "
                    "carry none. MuseScore treats a file with any beam in it as "
                    "fully beamed and draws every note without one with a flag, "
                    "across every part, so beams are all or nothing: use "
                    "src.score.beams.beam_score to write the rest, or remove "
                    "them all and let MuseScore group the music itself."
                ),
                part_id=part_id,
                measure_number=measure_number,
                event_id=event_id,
                beamed=beamed_notes,
                unbeamed=unbeamed_notes,
                first_measures=[
                    {"part_id": item[0], "measure_number": item[1],
                     "event_id": item[2]}
                    for item in unbeamed_by_measure
                ],
            )
        )

    return ValidationReport(
        valid=not errors,
        strict_rhythm=strict_rhythm,
        errors=errors,
        warnings=warnings,
        checked_parts=len(score.parts),
        checked_measures=checked_measures,
        checked_events=checked_events,
    )
