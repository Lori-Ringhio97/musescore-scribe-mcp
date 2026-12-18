"""Whole measures entered as compact notation, made into one revision-checked patch.

``parse_measure_notation`` reads one voice of one bar and hands back its events;
entering a part that way means copying every event into a patch by hand - a page
of JSON for each bar, and the copying is where a transcription goes wrong.
:func:`notation_patch` takes the bars as the notation itself, keyed by measure
number, reads each with the part's written key at that bar, checks that every
voice fills its bar, and returns the ``replace_measure`` operations as one
patch, so a page of a part goes in with one call.

Only the notes and chord symbols of the staves a bar names are replaced - the
chord symbols because they are written in the notation itself, so a bar entered
without them has none. The bar's dynamics, words, bar lines, key and time stay
as they are, because they are entered as tables after the notes and a second
pass over the notes must not erase them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from ..models import ScorePatch, ScoreSpec
from ..models.patch import PatchOperation, ReplaceMeasureOperation
from .notation import NotationError, measure_content

MAX_MEASURES = 1000
MAX_NOTATION_LENGTH = 4000
MAX_VOICE = 4

_BARS = re.compile(r"^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$")
_VOICE = re.compile(r"^\s*(?:(\d+)\.)?(\d+)\s*$")


class EntryError(ValueError):
    """The bars cannot be entered; ``problems`` lists each bar and what is wrong."""

    def __init__(self, message: str, problems: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.problems = problems


def _fraction(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


def _bar_numbers(key: str) -> list[int]:
    """``"12"`` is bar 12, ``"17-20"`` the four bars 17 to 20."""
    match = _BARS.match(str(key))
    if not match:
        raise ValueError(f"{key!r} is not a measure number or a range such as '17-20'")
    first = int(match.group(1))
    last = int(match.group(2) or first)
    if last < first:
        raise ValueError(f"the range {key!r} runs backwards")
    return list(range(first, last + 1))


def _voices(value: str | Mapping[str, str]) -> dict[tuple[int, int], str]:
    """A bar's notation by ``(staff, voice)``.

    A string is voice 1 of the first staff. A mapping is keyed the way
    ``get_score_notation`` writes a bar back: ``"2"`` is voice 2 of a one-staff
    part, ``"2.1"`` voice 1 of the second staff.
    """
    if isinstance(value, str):
        return {(1, 1): value}
    voices: dict[tuple[int, int], str] = {}
    for key, text in value.items():
        match = _VOICE.match(str(key))
        if not match:
            raise ValueError(f"{key!r} is not a voice ('1', '2') or a staff and voice ('2.1')")
        voices[(int(match.group(1) or 1), int(match.group(2)))] = text
    return voices


def written_keys(score: ScoreSpec, part_id: str) -> dict[int, tuple[int, Fraction]]:
    """Each measure's written key in fifths and its length, by physical index.

    The key is the one the part prints at that bar, which is what a letter
    with no accidental is read against; the length is the bar's own
    ``actual_duration`` (a pickup) or the time signature then in force.
    """
    part = next(item for item in score.parts if item.id == part_id)
    key = part.default_key or score.default_key
    fifths = key.fifths if key is not None else 0
    time = score.default_time
    found: dict[int, tuple[int, Fraction]] = {}
    for index, measure in enumerate(part.measures, start=1):
        if measure.key is not None:
            fifths = measure.key.fifths
        if measure.time is not None:
            time = measure.time
        length = (Fraction(measure.actual_duration) if measure.actual_duration is not None
                  else time.duration())
        found[index] = (fifths, length)
    return found


def notation_patch(score: ScoreSpec, part_id: str,
                   measures: Mapping[str, str | Mapping[str, str]], *,
                   expected_revision: int | None, dry_run: bool = False) -> ScorePatch:
    """The patch that enters ``measures`` into part ``part_id`` of ``score``.

    Raises :class:`EntryError` listing every bar that cannot be read, names a
    staff or voice the part does not have, is entered twice, or has a voice
    that does not fill it - all of them, so one call shows every slip.
    """
    part = next((item for item in score.parts if item.id == part_id), None)
    if part is None:
        raise ValueError(f"no part {part_id!r}; the parts are "
                         f"{', '.join(item.id for item in score.parts)}")
    if not measures:
        raise ValueError("measures is empty")

    entries: dict[int, dict[tuple[int, int], str]] = {}
    problems: list[dict[str, Any]] = []
    for key, value in measures.items():
        voices = _voices(value)
        for number in _bar_numbers(key):
            if number in entries:
                problems.append({"measure": number, "problem": "entered twice"})
                continue
            entries[number] = voices
    if len(entries) > MAX_MEASURES:
        raise ValueError(f"{len(entries)} measures in one call; the limit is {MAX_MEASURES}")

    keys = written_keys(score, part_id)
    operations: list[PatchOperation] = []
    for number in sorted(entries):
        try:
            index = score.resolve_measure_index(number=number)
        except (KeyError, ValueError) as exc:
            problems.append({"measure": number, "problem": str(exc).strip("'\"")})
            continue
        fifths, length = keys[index]
        events = []
        harmonies = []
        failed = False
        for (staff, voice), text in sorted(entries[number].items()):
            where = {"measure": number, "voice": f"{staff}.{voice}" if staff > 1 else str(voice)}
            if not 1 <= staff <= part.staves or not 1 <= voice <= MAX_VOICE:
                problems.append({**where, "problem": f"the part has {part.staves} staff(s) and "
                                                    f"voices 1-{MAX_VOICE}"})
                failed = True
                continue
            if not text.strip() or len(text) > MAX_NOTATION_LENGTH:
                problems.append({**where, "problem": "empty" if not text.strip() else
                                 f"longer than {MAX_NOTATION_LENGTH} characters"})
                failed = True
                continue
            try:
                found, chords = measure_content(text, f"m{number}s{staff}v{voice}-", staff=staff,
                                                voice=voice, key_fifths=fifths)
            except NotationError as exc:
                problems.append({**where, "problem": f"cannot read notation: {exc}"})
                failed = True
                continue
            total = sum((Fraction(event.duration) for event in found if event.grace is None),
                        Fraction(0))
            if total != length:
                problems.append({**where, "problem": "does not fill the measure",
                                 "total": _fraction(total), "expected": _fraction(length),
                                 ("short_by" if total < length else "over_by"):
                                     _fraction(abs(length - total))})
                failed = True
                continue
            events.extend(found)
            harmonies.extend(chords)
        if failed:
            continue
        staves = {staff for staff, _voice in entries[number]}
        measure = part.measures[index - 1].model_copy(deep=True)
        measure.events = sorted(
            [event for event in measure.events if event.staff not in staves] + events,
            key=lambda event: (event.staff, event.voice))
        measure.harmonies = [harmony for harmony in measure.harmonies
                             if harmony.staff not in staves] + harmonies
        operations.append(ReplaceMeasureOperation(op="replace_measure", part_id=part_id,
                                                  measure_index=index, measure=measure))
    if problems:
        bars = sorted({problem["measure"] for problem in problems})
        raise EntryError(f"nothing was entered: {len(bars)} bar(s) need correcting", problems)
    return ScorePatch(expected_revision=expected_revision, dry_run=dry_run,
                      operations=operations)
