"""The marks a grace note carries, applied where the notation left them out.

A grace note is slurred into the note it leans on. That arc is not decoration:
it is part of what makes the small note an *acciaccatura* rather than a note of
its own, and an engraved part draws it on every one. Nothing in the model or in
the compact notation adds it, so a transcription that enters grace notes by hand
loses it - quietly, on every grace note in the score, because no check a score
makes on itself has an opinion about slurs.

``slur_grace_runs`` puts it back: for each run of grace notes it opens a slur on
the first of them and closes it on the note they lean on. It touches nothing
that already carries a slur on that note, so it can be run over a score that
was entered by hand in places and generated in others.

The slur number is chosen per run, and it is the lowest number free on both
ends, so a grace slur cannot be mistaken for the end of a phrase slur that
happens to pass through.

``slur_trill_terminations`` is the same idea for the run that leans *backwards*.
A trill is finished by two or three small notes printed against the bar line,
and they belong to the trilled note rather than to the note across the line -
so they have no note after them inside the bar, which is exactly the case
``slur_grace_runs`` leaves alone. The page draws that arc too, from the trilled
note into the small notes, and it is the mark that says the run is a
termination and not an acciaccatura on whatever comes next.
"""

from __future__ import annotations

from ..models import EventSpec, MeasureSpec, ScoreSpec, SpannerMark

MAX_SLUR_NUMBER = 16


def _free_number(events: list[EventSpec]) -> int | None:
    """The lowest slur number none of these events already uses."""
    taken = {mark["number"] if isinstance(mark, dict) else mark.number
             for event in events for mark in event.slurs}
    for number in range(1, MAX_SLUR_NUMBER + 1):
        if number not in taken:
            return number
    return None


def _opens_a_slur(event: EventSpec) -> bool:
    return any((mark["type"] if isinstance(mark, dict) else mark.type) == "start"
               for mark in event.slurs)


def slur_grace_runs(measure: MeasureSpec) -> int:
    """Slur each run of grace notes into the note it leans on.

    Returns how many runs were given a slur. A run that already opens one is
    left alone, and so is a run with no note after it - a grace note at the end
    of a measure leans on the next measure's note, which this cannot reach and
    will not guess at.
    """
    added = 0
    streams: dict[tuple[int, int], list[EventSpec]] = {}
    for event in measure.events:
        streams.setdefault((event.staff, event.voice), []).append(event)
    for stream in streams.values():
        run: list[EventSpec] = []
        for event in stream:
            if event.grace is not None:
                run.append(event)
                continue
            if run and event.kind != "rest":
                number = _free_number([*run, event])
                if number is not None and not _opens_a_slur(run[0]):
                    run[0].slurs.append(
                        SpannerMark(type="start", number=number))
                    event.slurs.append(
                        SpannerMark(type="stop", number=number))
                    added += 1
            run = []
    return added


def slur_grace_notes(score: ScoreSpec) -> int:
    """Run :func:`slur_grace_runs` over every measure of every part."""
    return sum(slur_grace_runs(measure)
               for part in score.parts for measure in part.measures)


def _is_trilled(event: EventSpec) -> bool:
    if any(name.startswith("trill") or name == "shake"
           for name in event.ornaments):
        return True
    return bool(event.wavy_lines)


def slur_trill_terminations(measure: MeasureSpec) -> int:
    """Slur a trill back into the small notes that finish it.

    Only a run of grace notes at the *end* of the measure qualifies, and only
    when the note before it is trilled: that pair is a termination, and there
    is nothing else it could be. A run in the middle of a bar leans forward and
    :func:`slur_grace_runs` has already dealt with it.
    """
    added = 0
    streams: dict[tuple[int, int], list[EventSpec]] = {}
    for event in measure.events:
        streams.setdefault((event.staff, event.voice), []).append(event)
    for stream in streams.values():
        run: list[EventSpec] = []
        for event in reversed(stream):
            if event.grace is None:
                break
            run.insert(0, event)
        if not run or len(run) == len(stream):
            continue
        trilled = stream[len(stream) - len(run) - 1]
        if not _is_trilled(trilled) or _opens_a_slur(trilled):
            continue
        number = _free_number([trilled, *run])
        if number is None:
            continue
        trilled.slurs.append(SpannerMark(type="start", number=number))
        run[0].slurs.append(SpannerMark(type="stop", number=number))
        added += 1
    return added


def slur_trill_terminations_in(score: ScoreSpec) -> int:
    """Run :func:`slur_trill_terminations` over every measure of every part."""
    return sum(slur_trill_terminations(measure)
               for part in score.parts for measure in part.measures)
