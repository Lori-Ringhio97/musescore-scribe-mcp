"""Group a measure's notes into the beams an engraver would draw.

Beams are all or nothing in a MusicXML file: MuseScore reads a file with any
``<beam>`` in it as fully beamed and draws every note without one with a flag,
in every part. So a caller who wants to control one figure has to write the
beams for the whole score, and this module is what writes the rest of them.

The grouping below is the ordinary one, and each rule here follows common
engraving practice:

* **In simple time, quavers group by the crotchet - by the half measure in a
  bar of a whole note - and shorter notes by the crotchet.** In 4/4 three
  quavers running from the second half into the fourth beat are drawn under
  one beam; twelve semiquavers filling three beats are drawn as three groups of
  four. In 2/4 the half measure *is* a crotchet, so both rules agree.
* **In compound time every note groups by the beat, the dotted note** - three
  quavers in 6/8, 9/8 and 12/8, the whole bar in 3/8 - and an additive metre
  such as 3+2/8 by its own groups. Only the time signature says this: a bar of
  6/8 lasts as long as one of 3/4, which groups its quavers in pairs.
* **A beam runs over a rest shorter than a quaver but stops at a longer one.**
  Quaver, semiquaver rest, semiquaver is one beam drawn over the rest; a quaver
  rest ends the group and the note before it takes a flag.
* **A tuplet is its own group**, and so is a run of grace notes, which is beamed
  separately from the note it leans on.

What is *not* here is a secondary-beam break inside a group: the extra beams of
a shorter note follow its neighbours, and a note whose neighbours are longer
gets a hook. That is what both the printed page and MuseScore do for the groups
this module makes, and inventing more would be guessing.
"""

from __future__ import annotations

from fractions import Fraction

from ..models import (
    BeamSpec,
    EventSpec,
    MeasureSpec,
    ScoreSpec,
    TimeSignatureSpec,
    event_notated_fraction,
    parse_fraction,
)
from ..models.score import BeamValue

# The shortest note drawn with a plain stem: anything shorter carries beams or
# flags, and is therefore what a beam decision is about.
BEAMABLE = Fraction(1, 8)
# The window shorter notes group in, and the one quavers group in when the
# measure is long enough to have a half of its own.
CROTCHET = Fraction(1, 4)
WHOLE = Fraction(1, 1)

_BEAM_COUNT = {
    Fraction(1, 8): 1,
    Fraction(1, 16): 2,
    Fraction(1, 32): 3,
    Fraction(1, 64): 4,
    Fraction(1, 128): 5,
}


def beam_count(event: EventSpec) -> int:
    """How many beams or flags the event is drawn with; 0 if it has none."""
    return _BEAM_COUNT.get(event_notated_fraction(event), 0)


def _is_beamable(event: EventSpec) -> bool:
    return event.kind in ("note", "unpitched") and beam_count(event) > 0


def _blocks_a_beam(event: EventSpec) -> bool:
    """Whether the event ends the group it falls in.

    A rest shorter than a quaver does not: the page draws the beam over it.
    Everything else that is not a beamable note does.
    """
    if _is_beamable(event):
        return False
    if event.kind == "rest":
        return event_notated_fraction(event) >= BEAMABLE
    return True


def _apply(group: list[EventSpec]) -> int:
    """Write the beams of one group, or clear them if it holds one note."""
    if len(group) < 2:
        for event in group:
            event.beams = []
        return 0
    last = len(group) - 1
    for position, event in enumerate(group):
        value: BeamValue = ("begin" if position == 0 else "end" if position == last
                            else "continue")
        event.beams = [BeamSpec(number=1, value=value)]
        for number in range(2, beam_count(event) + 1):
            before = position > 0 and beam_count(group[position - 1]) >= number
            after = position < last and beam_count(group[position + 1]) >= number
            extra: BeamValue
            if before and after:
                extra = "continue"
            elif before:
                extra = "end"
            elif after:
                extra = "begin"
            else:
                extra = "backward hook" if position > 0 else "forward hook"
            event.beams.append(BeamSpec(number=number, value=extra))
    return len(group)


def _grace_groups(stream: list[EventSpec]) -> list[list[EventSpec]]:
    """Runs of grace notes, each beamed on its own."""
    groups: list[list[EventSpec]] = []
    run: list[EventSpec] = []
    for event in stream:
        if event.grace is not None and _is_beamable(event):
            run.append(event)
            continue
        if run:
            groups.append(run)
            run = []
    if run:
        groups.append(run)
    return groups


def _opens_a_tuplet(event: EventSpec) -> bool:
    return any(mark.type == "start" for mark in event.tuplet_marks)


def _closes_a_tuplet(event: EventSpec) -> bool:
    return any(mark.type == "stop" for mark in event.tuplet_marks)


def _beats(time: TimeSignatureSpec | None) -> list[Fraction] | None:
    """Where the beats of a compound or additive metre start, or None in simple time.

    Compound: a number of beats divisible by three over a quaver or shorter,
    each beat a dotted note (3/8 is one beat). Additive: the groups the
    signature names (3+2/8).
    """
    if time is None or time.beat_type < 8:
        return None
    groups = [int(group) for group in time.beats.split("+")]
    if len(groups) == 1:
        if groups[0] % 3:
            return None
        groups = [3] * (groups[0] // 3)
    starts, at = [], Fraction(0)
    for group in groups:
        starts.append(at)
        at += Fraction(group, time.beat_type)
    return starts


def _sounding_groups(stream: list[EventSpec], measure_duration: Fraction,
                     time: TimeSignatureSpec | None = None) -> list[list[EventSpec]]:
    """The beam groups of the notes that take time, in order."""
    beats = _beats(time)

    def window_of(offset: Fraction) -> int:
        if beats is None:
            return int(offset / CROTCHET)
        return sum(1 for start in beats if start <= offset) - 1

    groups: list[list[EventSpec]] = []
    run: list[EventSpec] = []
    window: int | None = None
    inside_tuplet = False

    def close() -> None:
        nonlocal run, window, inside_tuplet
        if run:
            groups.append(run)
        run, window, inside_tuplet = [], None, False

    for event in stream:
        if event.grace is not None:
            continue
        if _blocks_a_beam(event):
            close()
            continue
        if not _is_beamable(event):
            # A rest short enough to sit under a beam: it neither ends the
            # group nor belongs to it, since only notes carry beams.
            continue
        offset = parse_fraction(event.offset)
        here = window_of(offset)
        opens = _opens_a_tuplet(event)
        # A tuplet is a group of its own. It is not cut by a window boundary it
        # happens to straddle, and it does not join what came before - and the
        # boundary that says so is the *mark*, not the ratio: two triplets in a
        # row carry the same ratio, so a run that watched the ratio beamed six
        # notes as one group where the page draws two of three.
        if opens or (inside_tuplet and event.tuplet is None) or (not inside_tuplet and event.tuplet is None and here != window):
            close()
        run.append(event)
        window = here
        if opens:
            inside_tuplet = True
        if _closes_a_tuplet(event):
            groups.append(run)
            run, window, inside_tuplet = [], None, False
    close()

    if measure_duration == WHOLE and beats is None:
        groups = _merge_halves(groups)
    return groups


def _all_quavers(group: list[EventSpec]) -> bool:
    return all(event.tuplet is None
               and event_notated_fraction(event) == BEAMABLE
               for event in group)


def _merge_halves(groups: list[list[EventSpec]]) -> list[list[EventSpec]]:
    """Join two crotchet groups of quavers that share a half of the measure.

    Only in a measure of a whole note, and only for quavers: this is the rule
    that draws the three quavers running from the middle of a 4/4 bar into its
    last beat under one beam, and it must not touch a run of semiquavers, which
    the page groups by the crotchet however the bar is barred.
    """
    merged: list[list[EventSpec]] = []
    for group in groups:
        if merged and _all_quavers(merged[-1]) and _all_quavers(group):
            before, first = merged[-1][-1], group[0]
            start = parse_fraction(first.offset)
            ends = parse_fraction(before.offset) + parse_fraction(before.duration)
            half = int(start / CROTCHET) // 2
            if (ends == start
                    and int(parse_fraction(before.offset) / CROTCHET) // 2 == half):
                merged[-1] = merged[-1] + group
                continue
        merged.append(group)
    return merged


def beam_groups(measure: MeasureSpec, measure_duration: Fraction,
                time: TimeSignatureSpec | None = None) -> list[list[EventSpec]]:
    """The beam groups of a measure, without writing anything.

    Separated from :func:`beam_measure` so the validator can ask which notes
    belong together without deciding for the caller how they are drawn.
    ``time`` is the time signature in force; without it the bar is grouped as
    simple time.
    """
    streams: dict[tuple[int, int], list[EventSpec]] = {}
    for event in measure.events:
        streams.setdefault((event.staff, event.voice), []).append(event)
    groups: list[list[EventSpec]] = []
    for stream in streams.values():
        groups.extend(_grace_groups(stream))
        groups.extend(_sounding_groups(stream, measure_duration, time))
    return groups


def beam_measure(measure: MeasureSpec, measure_duration: Fraction,
                 time: TimeSignatureSpec | None = None) -> int:
    """Write every beam of one measure. Returns how many notes were beamed."""
    beamed = 0
    for group in beam_groups(measure, measure_duration, time):
        beamed += _apply(group)
    return beamed


def beam_score(score: ScoreSpec) -> int:
    """Write every beam of a score, following the measure's own time signature.

    Beams are all or nothing per file, so this writes them everywhere or the
    validator's ``PARTIAL_BEAMS`` warning applies.
    """
    beamed = 0
    for part in score.parts:
        current = score.default_time
        for measure in part.measures:
            if measure.time:
                current = measure.time
            duration = (parse_fraction(measure.actual_duration)
                        if measure.actual_duration is not None
                        else current.duration())
            beamed += beam_measure(measure, duration, current)
    return beamed
