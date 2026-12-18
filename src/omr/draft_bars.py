"""The bars of a recogniser's draft that do not add up, repaired where one reading fits.

A recogniser reads pitch far better than rhythm, and the bars it gets wrong are
mostly wrong in a few typical ways: an augmentation dot missed or invented, a
note one beam or flag off (read at half or twice its value), three notes that
are a triplet read as plain notes (or a triplet that is not there), a rest too
many, a stray note repeating the one before it (a tie read as a note), a gap
where it lost the time. It also merges two bars where it missed a bar line,
and splits one where it took a stem for a bar line.

Two repairs follow, and each is made only where it is the one reading that
fits:

* **Rhythm** (:func:`repair_rhythm`). For every voice of a bar that holds
  more than its time signature, the readings one such change away are
  searched, and the change is made only if it leads to one reading: when two
  different readings fit, nothing is guessed and the bar stays flagged. A
  lone rest with no note type, or a whole rest, is the bar's rest and is made
  to fill it.

  By default a bar that holds *less* is left as it is, and so is a bar that
  needs two changes. Measured on recognisers' drafts against their
  references, a single change that shortens an over-full bar almost never
  took the bar further from the right reading, while lengthening a note to
  fill a short bar, or a pair of changes, did so about as often as it helped:
  a short bar usually lacks a symbol the recogniser missed altogether, and
  where it belongs the rhythm alone cannot tell. Halving a note is searched
  for, so that it makes a bar ambiguous, but not made (:data:`NOT_MADE`): the
  bar is listed with that reading. Measured, it filled the bar while moving
  the notes after it off their beats more often than it set them right. When
  most bars of a system hold one other length, the time signature is in
  doubt, not the notes, and those bars are not changed either.
* **Bars** (:func:`rebar`). A stretch of the draft - a system, or a page -
  that has a different number of bars than the page's bar lines show is
  divided again: a bar holding two whole bars is split, two short bars that
  make one are joined, or the stretch is cut by duration. Only where every cut
  falls between notes and the result agrees with both the time signature and
  the page's count.

Every change is reported as a doubt - the bar, the voice, what was assumed -
so that it is checked against the page like everything else in a draft.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import combinations, pairwise
from typing import Any

from ..models import EventSpec, MeasureSpec, ScoreSpec
from ..models.score import (
    SpannerMark,
    TupletSpec,
    dotted_multiplier,
    event_notated_fraction,
    parse_fraction,
)

#: The note types a repaired note may be written with: breve to 128th.
NOTE_TYPES = frozenset({Fraction(2), *(Fraction(1, 2 ** power) for power in range(8))})
TYPE_NAMES = {Fraction(2): "breve", Fraction(1): "whole", Fraction(1, 2): "half",
              Fraction(1, 4): "quarter", Fraction(1, 8): "eighth", Fraction(1, 16): "16th",
              Fraction(1, 32): "32nd", Fraction(1, 64): "64th", Fraction(1, 128): "128th"}
#: The most changes a repair of one voice may make.
MAX_CHANGES = 1
#: A larger search is not attempted: a voice this long is left flagged.
MAX_SLOTS = 48
#: The fewest bars of a system that can put its time signature in doubt.
METRE_BARS = 3
#: Changes searched for but not made unless asked: when the one reading that
#: fills a bar needs one, the bar is listed with it. Halving a note to shorten
#: an over-full bar was measured to move the notes after it off their beats
#: more often than it set them right; the error is usually elsewhere in the bar.
NOT_MADE = frozenset({"halve"})

WHAT = {
    "dot": "an augmentation dot the draft missed",
    "undot": "an augmentation dot the draft invented",
    "halve": "half the value the draft gave (one beam or flag more)",
    "double": "twice the value the draft gave (one beam or flag less)",
    "triplet": "a triplet the draft read as three plain notes",
    "untriplet": "plain notes the draft read as a triplet",
    "drop_rest": "a rest the draft invented",
    "drop_repeat": "a note repeating the one before it, read from a tie or a stray mark",
    "close_gap": "a gap the draft left in the voice",
}


# -- one voice of one bar ---------------------------------------------------------------------
@dataclass(frozen=True)
class _Slot:
    """One event of a voice, or a gap the draft left between two of them."""

    event: EventSpec | None
    onset: Fraction
    duration: Fraction


@dataclass(frozen=True)
class _Change:
    kind: str
    slots: tuple[int, ...]
    delta: Fraction
    family: str        # "dot" and "type" may share a note; a "group" change may not


@dataclass
class _Reading:
    """How one slot is read after the changes: kept or not, and with what value."""

    keep: bool
    duration: Fraction
    notated: Fraction | None
    dots: int
    tuplet: tuple[int, int] | None
    starts_tuplet: bool = False
    stops_tuplet: bool = False


def _text(value: Fraction) -> str:
    """A value as the model writes it: always a fraction, 1 as 1/1."""
    return f"{value.numerator}/{value.denominator}"


def _name(value: Fraction | None) -> str:
    return TYPE_NAMES.get(value, str(value)) if value is not None else "untyped"


def _pitch_names(event: EventSpec) -> str:
    if event.kind != "note":
        return event.kind
    return "+".join(f"{pitch.step}{'#' * pitch.alter if pitch.alter > 0 else 'b' * -pitch.alter}"
                    f"{pitch.octave}" for pitch in event.pitches)


def describe(event: EventSpec, onset: Fraction) -> str:
    """'the dotted quarter C5 at 1/4': an event as a doubt names it."""
    notated = event_notated_fraction(event)
    value = ("dotted " * event.dots) + _name(notated)
    if event.tuplet:
        value += f" ({event.tuplet.actual_notes}:{event.tuplet.normal_notes})"
    what = "rest" if event.kind == "rest" else _pitch_names(event)
    return f"the {value} {what} at {onset}"


def _has_marks(event: EventSpec) -> bool:
    """Whether dropping the event would leave a slur, tie or tuplet without an end."""
    return bool(event.slurs or event.tuplet_marks or event.glissandi or event.wavy_lines
                or event.ties or any(pitch.ties for pitch in event.pitches))


def _pitch_key(event: EventSpec) -> tuple:
    return tuple(sorted((pitch.step, pitch.alter, pitch.octave) for pitch in event.pitches))


def _slots(stream: Sequence[EventSpec]) -> list[_Slot] | None:
    """The voice as consecutive slots from the start of the bar; ``None`` if notes overlap."""
    slots: list[_Slot] = []
    cursor = Fraction(0)
    for event in stream:
        onset = parse_fraction(event.offset)
        if onset < cursor:
            return None
        if onset > cursor:
            slots.append(_Slot(None, cursor, onset - cursor))
        duration = parse_fraction(event.duration)
        slots.append(_Slot(event, onset, duration))
        cursor = onset + duration
    return slots


def _triplet_run(slots: Sequence[_Slot], index: int) -> bool:
    """Whether slots index..index+2 are one whole 3:2 group and nothing more."""
    group = slots[index:index + 3]
    if len(group) < 3:
        return False
    events = [slot.event for slot in group]
    if any(event is None or event.tuplet is None or event.grace for event in events):
        return False
    tuplets = [event.tuplet for event in events if event is not None]
    if any((t.actual_notes, t.normal_notes) != (3, 2) for t in tuplets if t is not None):
        return False
    before = slots[index - 1].event if index > 0 else None
    after = slots[index + 3].event if index + 3 < len(slots) else None
    if (before is not None and before.tuplet is not None) or (
            after is not None and after.tuplet is not None):
        return False
    marks = [{mark.type for mark in event.tuplet_marks} for event in events if event is not None]
    return marks in ([set(), set(), set()], [{"start"}, set(), {"stop"}])


def _changes(slots: Sequence[_Slot], bar: Fraction,
             kinds: frozenset[str] | None = None) -> list[_Change]:
    """Every single change a recogniser's typical misreadings suggest for this voice."""
    found: list[_Change] = []
    for index, slot in enumerate(slots):
        event = slot.event
        here = (index,)
        if event is None:
            found.append(_Change("close_gap", here, -slot.duration, "group"))
            continue
        notated = event_notated_fraction(event)
        if notated in NOTE_TYPES:
            if event.dots == 0:
                found.append(_Change("dot", here, slot.duration / 2, "dot"))
            if notated / 2 in NOTE_TYPES:
                found.append(_Change("halve", here, -slot.duration / 2, "type"))
            if notated * 2 in NOTE_TYPES and notated * 2 <= max(bar, Fraction(1)):
                found.append(_Change("double", here, slot.duration, "type"))
        if event.dots:
            shorter = (slot.duration * dotted_multiplier(event.dots - 1)
                       / dotted_multiplier(event.dots))
            found.append(_Change("undot", here, shorter - slot.duration, "dot"))
        if not _has_marks(event):
            if event.kind == "rest":
                found.append(_Change("drop_rest", here, -slot.duration, "group"))
            elif event.kind == "note" and index > 0:
                previous = slots[index - 1].event
                if (previous is not None and previous.kind == "note"
                        and _pitch_key(previous) == _pitch_key(event)):
                    found.append(_Change("drop_repeat", here, -slot.duration, "group"))
    for index in range(len(slots) - 2):
        group = slots[index:index + 3]
        events = [slot.event for slot in group]
        if all(event is not None and event.tuplet is None and not event.dots
               and not event.tuplet_marks for event in events):
            values = {event_notated_fraction(event) for event in events if event is not None}
            if len(values) == 1 and values <= NOTE_TYPES:
                total = sum((slot.duration for slot in group), Fraction(0))
                found.append(_Change("triplet", (index, index + 1, index + 2),
                                     -total / 3, "group"))
        if _triplet_run(slots, index):
            total = sum((slot.duration for slot in group), Fraction(0))
            found.append(_Change("untriplet", (index, index + 1, index + 2),
                                 total / 2, "group"))
    return [change for change in found if kinds is None or change.kind in kinds]


def _compatible(changes: Iterable[_Change]) -> bool:
    used: dict[int, set[str]] = {}
    for change in changes:
        for slot in change.slots:
            families = used.setdefault(slot, set())
            if families and (change.family == "group" or "group" in families
                             or change.family in families):
                return False
            families.add(change.family)
    return True


def _read(slots: Sequence[_Slot], changes: Sequence[_Change]) -> list[_Reading]:
    readings = []
    for slot in slots:
        event = slot.event
        if event is None:
            readings.append(_Reading(True, slot.duration, None, 0, None))
            continue
        tuplet = ((event.tuplet.actual_notes, event.tuplet.normal_notes)
                  if event.tuplet else None)
        readings.append(_Reading(True, slot.duration, event_notated_fraction(event),
                                 event.dots, tuplet))
    for change in changes:
        first = readings[change.slots[0]]
        if change.kind in ("drop_rest", "drop_repeat", "close_gap"):
            first.keep = False
        elif change.kind == "dot":
            first.duration = first.duration * dotted_multiplier(first.dots + 1) \
                / dotted_multiplier(first.dots)
            first.dots += 1
        elif change.kind == "undot":
            first.duration = first.duration * dotted_multiplier(first.dots - 1) \
                / dotted_multiplier(first.dots)
            first.dots -= 1
        elif change.kind in ("halve", "double"):
            factor = Fraction(1, 2) if change.kind == "halve" else Fraction(2)
            first.duration *= factor
            first.notated = first.notated * factor if first.notated is not None else None
        elif change.kind in ("triplet", "untriplet"):
            for position, member in enumerate(change.slots):
                reading = readings[member]
                if change.kind == "triplet":
                    reading.duration = reading.duration * Fraction(2, 3)
                    reading.tuplet = (3, 2)
                    reading.starts_tuplet = position == 0
                    reading.stops_tuplet = position == 2
                else:
                    reading.duration = reading.duration * Fraction(3, 2)
                    reading.tuplet = None
    return readings


def _signature(slots: Sequence[_Slot], readings: Sequence[_Reading]) -> tuple:
    return tuple((slot.event.kind if slot.event else "gap",
                  _pitch_key(slot.event) if slot.event else (),
                  reading.duration, reading.notated, reading.dots, reading.tuplet)
                 for slot, reading in zip(slots, readings, strict=True) if reading.keep)


def _triplets_on_their_beat(readings: Sequence[_Reading],
                            changes: Sequence[_Change]) -> bool:
    """Whether every triplet a repair makes starts where a triplet of its value can.

    Three eighths in the time of two begin on a quarter's beat, three
    quarters on a half's: a triplet that would begin anywhere else is not
    the reading a copyist wrote.
    """
    onsets = []
    cursor = Fraction(0)
    for reading in readings:
        onsets.append(cursor)
        if reading.keep:
            cursor += reading.duration
    for change in changes:
        if change.kind != "triplet":
            continue
        first = readings[change.slots[0]]
        span = 2 * (first.notated or Fraction(0))
        if not span or onsets[change.slots[0]] % span:
            return False
    return True


def _solutions(slots: Sequence[_Slot], need: Fraction, bar: Fraction, most: int,
               kinds: frozenset[str] | None = None
               ) -> tuple[int, list[tuple[tuple[_Change, ...], list[_Reading]]]]:
    """The fewest changes that close the gap ``need``, and every distinct reading they give."""
    changes = _changes(slots, bar, kinds)
    by_delta: dict[Fraction, list[int]] = {}
    for index, change in enumerate(changes):
        by_delta.setdefault(change.delta, []).append(index)
    for count in range(1, most + 1):
        found: dict[tuple, tuple[tuple[_Change, ...], list[_Reading]]] = {}
        for head in combinations(range(len(changes)), count - 1):
            rest = need - sum((changes[i].delta for i in head), Fraction(0))
            for last in by_delta.get(rest, ()):
                if head and last <= head[-1]:
                    continue
                chosen = tuple(changes[i] for i in (*head, last))
                if not _compatible(chosen):
                    continue
                readings = _read(slots, chosen)
                if not _triplets_on_their_beat(readings, chosen):
                    continue
                found.setdefault(_signature(slots, readings), (chosen, readings))
        if found:
            return count, list(found.values())
    return 0, []


def _rewrite(slots: Sequence[_Slot], readings: Sequence[_Reading]
             ) -> tuple[list[EventSpec], list[tuple[Fraction, Fraction, Fraction]]]:
    """The voice's events as read, and how each old onset maps to the new one."""
    events: list[EventSpec] = []
    mapping: list[tuple[Fraction, Fraction, Fraction]] = []
    cursor = Fraction(0)
    for slot, reading in zip(slots, readings, strict=True):
        mapping.append((slot.onset, cursor, reading.duration if reading.keep else Fraction(0)))
        if not reading.keep:
            continue
        if slot.event is not None:
            event = slot.event
            update: dict[str, Any] = {"offset": _text(cursor)}
            changed = (reading.duration != slot.duration
                       or reading.dots != event.dots
                       or reading.tuplet != ((event.tuplet.actual_notes,
                                              event.tuplet.normal_notes)
                                             if event.tuplet else None))
            if changed:
                update.update(duration=_text(reading.duration), dots=reading.dots,
                              notated_duration=(_text(reading.notated)
                                                if reading.notated is not None else None))
                if reading.notated is not None and reading.notated >= Fraction(1, 4):
                    update["beams"] = []
                if reading.tuplet is None:
                    update.update(tuplet=None, tuplet_marks=[])
                elif event.tuplet is None:
                    marks = ([SpannerMark(type="start")] if reading.starts_tuplet else []) + (
                        [SpannerMark(type="stop")] if reading.stops_tuplet else [])
                    update.update(tuplet=TupletSpec(actual_notes=3, normal_notes=2),
                                  tuplet_marks=marks)
            events.append(event.model_copy(update=update, deep=True))
        cursor += reading.duration
    return events, mapping


def _regrouped_beams(events: list[EventSpec]) -> list[EventSpec]:
    """The voice's beams written again around the notes a repair took out of them.

    A note that became a quarter or longer has lost its beams; the groups it
    belonged to are closed on either side of it, and a group left with one
    note is no group.
    """
    levels = sorted({beam.number for event in events for beam in event.beams})
    if not levels:
        return events
    kept: list[dict[int, str]] = [{beam.number: beam.value for beam in event.beams}
                                  for event in events]
    for level in levels:
        groups: list[list[int]] = []
        current: list[int] | None = None
        for index, values in enumerate(kept):
            if events[index].kind == "rest" and not values:
                continue        # a beam may pass over a rest
            value = values.get(level)
            if value is None or value in ("forward hook", "backward hook"):
                current = None
                continue
            if value == "begin" or current is None:
                current = []
                groups.append(current)
            current.append(index)
            if value == "end":
                current = None
        for group in groups:
            if len(group) == 1:
                kept[group[0]].pop(level)
                continue
            for position, index in enumerate(group):
                kept[index][level] = ("begin" if position == 0 else
                                      "end" if position == len(group) - 1 else "continue")
    regrouped = []
    for event, values in zip(events, kept, strict=True):
        beams = [beam.model_copy(update={"value": values[beam.number]})
                 for beam in event.beams if beam.number in values]
        regrouped.append(event if beams == event.beams
                         else event.model_copy(update={"beams": beams}))
    return regrouped


def _moved(offset: Fraction, mapping: Sequence[tuple[Fraction, Fraction, Fraction]],
           bar: Fraction) -> Fraction:
    """Where a mark at ``offset`` lands once the voice it was written against is repaired."""
    chosen = None
    for old, new, length in mapping:
        if old <= offset:
            chosen = (old, new, length)
    if chosen is None:
        return min(offset, bar)
    old, new, length = chosen
    return min(bar, new + min(offset - old, length))


def _bar_rest(stream: Sequence[EventSpec]) -> bool:
    """A voice that is one rest written as the bar's rest: no note type, or a whole rest."""
    if len(stream) != 1 or stream[0].kind != "rest" or parse_fraction(stream[0].offset) != 0:
        return False
    rest = stream[0]
    return not rest.dots and rest.tuplet is None and (
        rest.notated_duration is None or parse_fraction(rest.notated_duration) == 1)


def _span(events: Iterable[EventSpec]) -> Fraction:
    return max((parse_fraction(event.offset) + parse_fraction(event.duration)
                for event in events if not event.grace), default=Fraction(0))


def _streams(measure: MeasureSpec) -> dict[tuple[int, int], list[EventSpec]]:
    streams: dict[tuple[int, int], list[EventSpec]] = {}
    for event in measure.events:
        if not event.grace:
            streams.setdefault((event.staff, event.voice), []).append(event)
    for stream in streams.values():
        stream.sort(key=lambda event: parse_fraction(event.offset))
    return streams


def _partial_by_design(measure: MeasureSpec, position: int, count: int) -> bool:
    """A short bar that may be short on purpose: an upbeat, a bar at a repeat or the end."""
    if measure.implicit or position in (0, count - 1):
        return True
    return any(barline.repeat is not None or barline.ending is not None
               or barline.style in ("light-light", "light-heavy", "heavy-light")
               for barline in measure.barlines)


@dataclass
class DraftRepairs:
    """What was changed in a draft, and what is still wrong with it."""

    repaired: list[dict[str, Any]] = field(default_factory=list)
    rebarred: list[dict[str, Any]] = field(default_factory=list)
    still_wrong: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """Bars repaired, stretches re-barred and bars still wrong, with every doubt."""
        def bars(items: list[dict[str, Any]]) -> int:
            return len({(item["part"], item["bar"]) for item in items})

        return {"repaired": bars(self.repaired), "rebarred": len(self.rebarred),
                "still_wrong": bars(self.still_wrong),
                "doubts": [*self.rebarred, *self.repaired],
                "bars_still_wrong": self.still_wrong}


def repair_measure(measure: MeasureSpec, bar: Fraction, *, part: str = "",
                   most: int = MAX_CHANGES, short: bool = False,
                   short_on_purpose: bool = False, kinds: frozenset[str] | None = None,
                   not_made: frozenset[str] = NOT_MADE, metre_doubt: str | None = None
                   ) -> tuple[MeasureSpec, list[dict[str, Any]], list[dict[str, Any]]]:
    """One bar repaired voice by voice: the bar, the repairs made and the voices left wrong.

    ``bar`` is the bar's length from its time signature. A voice that holds
    more than that is searched for the fewest typical misreadings that make
    it fill the bar exactly; so is one that holds less (with ``short``),
    unless the bar is ``short_on_purpose`` (an upbeat, a bar at a repeat). A
    voice is changed only when one reading fits. ``kinds`` limits the changes
    tried to those named in :data:`WHAT`; a reading that needs one of
    ``not_made`` is listed, not made. With ``metre_doubt`` (why the time
    signature is in doubt) no note is changed: only a bar's rest is made to
    fill the bar.
    """
    streams = _streams(measure)
    if not streams:
        return measure, [], []
    longest = max(_span(stream) for stream in streams.values())
    repairs: list[dict[str, Any]] = []
    wrong: list[dict[str, Any]] = []
    replaced: dict[tuple[int, int], list[EventSpec]] = {}
    mappings: dict[tuple[int, int], list[tuple[Fraction, Fraction, Fraction]]] = {}
    for key, stream in sorted(streams.items()):
        span = _span(stream)
        if span == bar:
            continue
        where = {"part": part, "bar": measure.number, "staff": key[0], "voice": key[1]}
        if _bar_rest(stream) and not measure.implicit:
            rest = stream[0]
            replaced[key] = [rest.model_copy(update={"duration": _text(bar)}, deep=True)]
            mappings[key] = [(Fraction(0), Fraction(0), bar)]
            repairs.append({**where, "kind": "bar_rest",
                            "assumed": f"the lone rest is the bar's rest, {bar} long "
                                       f"(the draft gave it {span})"})
            continue
        if span < bar and (longest == bar or short_on_purpose):
            continue
        if span < bar and not short:
            wrong.append({**where, "reason": f"holds {span} where the bar is {bar}"})
            continue
        held = f"holds {span} where the bar is {bar}"
        if metre_doubt:
            wrong.append({**where, "reason": f"{held}; {metre_doubt}"})
            continue
        slots = _slots(stream)
        if slots is None:
            wrong.append({**where, "reason": f"{held}; its notes overlap"})
            continue
        if len(slots) > MAX_SLOTS:
            wrong.append({**where, "reason": f"{held}; too many notes to search"})
            continue
        count, found = _solutions(slots, bar - span, bar, most, kinds)
        if len(found) != 1:
            reason = (f"{held}; no reading within {most} change(s) fills it" if not found
                      else f"{held}; {len(found)} readings fill it with {count} change(s), "
                           "so none is chosen")
            wrong.append({**where, "reason": reason})
            continue
        chosen, readings = found[0]
        assumed = []
        for change in chosen:
            first = slots[change.slots[0]]
            subject = (describe(first.event, first.onset) if first.event is not None
                       else f"the gap of {first.duration} at {first.onset}")
            if len(change.slots) > 1:
                subject = f"the three notes from {first.onset}"
            assumed.append(f"{subject}: {WHAT[change.kind]}")
        if any(change.kind in not_made for change in chosen):
            wrong.append({**where, "reason": f"{held}; the one reading that fills it is "
                                             f"not made unless asked: {'; '.join(assumed)}"})
            continue
        events, mapping = _rewrite(slots, readings)
        replaced[key] = _regrouped_beams(events)
        mappings[key] = mapping
        repairs.append({**where, "kind": "+".join(change.kind for change in chosen),
                        "assumed": "; ".join(assumed)})
    if not replaced:
        return measure, repairs, wrong
    return _with_voices(measure, bar, replaced, mappings), repairs, wrong


def _with_voices(measure: MeasureSpec, bar: Fraction,
                 replaced: dict[tuple[int, int], list[EventSpec]],
                 mappings: dict[tuple[int, int], list[tuple[Fraction, Fraction, Fraction]]]
                 ) -> MeasureSpec:
    """The measure with some voices rewritten, and its marks moved with their notes."""
    def mapping_for(staff: int, voice: int | None = None
                    ) -> list[tuple[Fraction, Fraction, Fraction]] | None:
        if voice is not None and (staff, voice) in mappings:
            return mappings[(staff, voice)]
        for key in sorted(mappings):
            if key[0] == staff:
                return mappings[key]
        return None

    def move(offset: str | None, staff: int, voice: int | None = None) -> str | None:
        if offset is None:
            return None
        mapping = mapping_for(staff, voice)
        if mapping is None:
            return offset
        return _text(_moved(parse_fraction(offset), mapping, bar))

    events: list[EventSpec] = []
    for event in measure.events:
        key = (event.staff, event.voice)
        if key in replaced:
            if event.grace:
                events.append(event.model_copy(update={
                    "offset": move(event.offset, *key)}))
            continue
        events.append(event)
    for stream in replaced.values():
        events.extend(stream)
    events.sort(key=lambda event: (event.staff, event.voice, parse_fraction(event.offset),
                                   not event.grace))
    return measure.model_copy(update={
        "events": events,
        "directions": [item.model_copy(update={"offset": move(item.offset, item.staff,
                                                              item.voice)})
                       for item in measure.directions],
        "harmonies": [item.model_copy(update={"offset": move(item.offset, item.staff)})
                      for item in measure.harmonies],
        "figured_bass": [item.model_copy(update={"offset": move(item.offset, item.staff)})
                         for item in measure.figured_bass],
        "instrument_changes": [item.model_copy(update={"offset": move(item.offset, item.staff)})
                               for item in measure.instrument_changes],
        "clefs": [item.model_copy(update={"offset": move(item.offset, item.staff)})
                  for item in measure.clefs],
    })


def _bar_lengths(score: ScoreSpec, measures: Sequence[MeasureSpec]) -> list[Fraction]:
    lengths = []
    time = score.default_time
    for measure in measures:
        if measure.time is not None:
            time = measure.time
        lengths.append(parse_fraction(measure.actual_duration)
                       if measure.actual_duration is not None else time.duration())
    return lengths


def _enough_divisions(score: ScoreSpec) -> int:
    """Divisions that hold every offset and duration of the score as whole ticks."""
    needed = 1
    for part in score.parts:
        for measure in part.measures:
            values = [value for event in measure.events
                      for value in (event.offset, event.duration)]
            values.extend(item.offset for name in ("directions", "harmonies", "figured_bass",
                                                   "instrument_changes", "clefs")
                          for item in getattr(measure, name) if item.offset is not None)
            for value in values:
                ticks = parse_fraction(value) * 4
                needed = needed * ticks.denominator // math.gcd(needed, ticks.denominator)
    return score.divisions * needed // math.gcd(score.divisions, needed)


def _padding(event: EventSpec) -> bool:
    """An invisible rest: a recogniser's filler, holding time it did not read."""
    return event.kind == "rest" and not event.print_object and not event.grace


def drop_padding(score: ScoreSpec, *, report: DraftRepairs | None = None
                 ) -> tuple[ScoreSpec, DraftRepairs]:
    """The draft without its invisible rests, which hold time and no music.

    A recogniser pads a voice it read short with an invisible rest, sometimes
    of a value no note type expresses and sometimes past the end of the bar.
    It is left out: the time it held stays a gap in the voice, which the
    score fills as it fills any short voice. Where the padding ran past the
    bar's end it is reported, since the bar looked over-full for it.
    """
    report = report or DraftRepairs()
    parts = []
    changed = False
    for part in score.parts:
        lengths = _bar_lengths(score, part.measures)
        measures = []
        for measure, bar in zip(part.measures, lengths, strict=True):
            padding = [event for event in measure.events if _padding(event)]
            if not padding:
                measures.append(measure)
                continue
            changed = True
            kept = [event for event in measure.events if not _padding(event)]
            # a staff that holds nothing else keeps one invisible rest for the bar:
            # an empty bar would be written with a rest the recogniser never saw
            heard = {event.staff for event in kept if not event.grace}
            for staff in sorted({event.staff for event in padding} - heard):
                first = min((event for event in padding if event.staff == staff),
                            key=lambda event: (event.voice, parse_fraction(event.offset)))
                kept.append(first.model_copy(update={
                    "offset": "0/1", "duration": _text(bar), "notated_duration": None,
                    "dots": 0, "tuplet": None, "tuplet_marks": []}))
            if _span(padding) > bar and _span(kept) <= bar:
                for key in sorted({(event.staff, event.voice) for event in padding}):
                    report.repaired.append({
                        "part": part.id, "bar": measure.number, "staff": key[0],
                        "voice": key[1], "kind": "padding",
                        "assumed": "an invisible rest running past the bar's end is the "
                                   "recogniser's filler; left out"})
            measures.append(measure.model_copy(update={"events": kept}))
        parts.append(part.model_copy(update={"measures": measures}))
    return (score.model_copy(update={"parts": parts}) if changed else score), report


def _metre_doubts(measures: Sequence[MeasureSpec], lengths: Sequence[Fraction]
                  ) -> dict[int, str]:
    """The bars whose time signature is in doubt, and why.

    When most bars of a system (or of a page, when the draft does not mark its
    systems) hold one and the same length, and it is not the time
    signature's, the time signature was misread or a change of metre was
    missed: the notes are not what is wrong, and no note of those bars is
    changed to fit the signature.
    """
    groups: list[list[int]] = [[]]
    for index, measure in enumerate(measures):
        if index and (measure.print_new_system or measure.print_new_page
                      or measure.time is not None):
            groups.append([])
        groups[-1].append(index)
    doubts: dict[int, str] = {}
    for group in groups:
        if len(group) < METRE_BARS:
            continue
        held = Counter(_length(measures[index], lengths[index]) for index in group)
        value, agreeing = held.most_common(1)[0]
        if value != lengths[group[0]] and 2 * agreeing >= len(group):
            reason = (f"{agreeing} of the {len(group)} bars from bar "
                      f"{measures[group[0]].number} hold {value}: the time signature, "
                      "not the notes, is in doubt")
            doubts.update(dict.fromkeys(group, reason))
    return doubts


def with_enough_divisions(score: ScoreSpec) -> ScoreSpec:
    """The score with divisions that hold every value it has as whole ticks.

    A recogniser may write each staff with divisions of its own; the score
    keeps one, and a value the others held would not be written at all.
    """
    divisions = _enough_divisions(score)
    if divisions == score.divisions or divisions > 100800:
        return score
    return score.model_copy(update={"divisions": divisions})


def writable(score: ScoreSpec) -> ScoreSpec:
    """The draft as the recogniser read it, in a form MusicXML can hold.

    Its invisible filler rests are left out (:func:`drop_padding`) and its
    divisions made enough for every value; no note is changed.
    """
    return with_enough_divisions(drop_padding(score)[0])


def repair_rhythm(score: ScoreSpec, *, most: int = MAX_CHANGES, short: bool = False,
                  kinds: frozenset[str] | None = None, not_made: frozenset[str] = NOT_MADE,
                  report: DraftRepairs | None = None) -> tuple[ScoreSpec, DraftRepairs]:
    """Every bar of ``score`` that does not add up, repaired where one reading fits.

    ``most`` is the most changes a voice's repair may make (0 makes only the
    bar's rest fill its bar); with ``short`` a voice that holds less than its
    bar is repaired as well as one that holds more. ``kinds`` and ``not_made``
    are as for :func:`repair_measure`.
    """
    report = report or DraftRepairs()
    parts = []
    for part in score.parts:
        lengths = _bar_lengths(score, part.measures)
        doubts = _metre_doubts(part.measures, lengths)
        measures = []
        for position, (measure, bar) in enumerate(zip(part.measures, lengths, strict=True)):
            if measure.multiple_rest or measure.measure_repeat or bar <= 0:
                measures.append(measure)
                continue
            fixed, repairs, wrong = repair_measure(
                measure, bar, part=part.id, most=most, short=short, kinds=kinds,
                not_made=not_made,
                short_on_purpose=_partial_by_design(measure, position, len(part.measures)),
                metre_doubt=doubts.get(position))
            measures.append(fixed)
            report.repaired.extend(repairs)
            report.still_wrong.extend(wrong)
        parts.append(part.model_copy(update={"measures": measures}))
    return with_enough_divisions(score.model_copy(update={"parts": parts})), report


# -- the bars of a stretch, against the page --------------------------------------------------
@dataclass(frozen=True)
class Stretch:
    """Consecutive bars of the draft and how many bars the page shows for them.

    ``first`` is the 0-based index of the stretch's first bar in the part,
    ``count`` how many bars the draft has there, ``on_page`` how many the
    page's bar lines close: a system, or a whole page of a part.
    """

    first: int
    count: int
    on_page: int
    label: str = ""


def _length(measure: MeasureSpec, bar: Fraction) -> Fraction:
    """How long the draft's bar is: what its longest voice holds, a lone rest the bar."""
    streams = _streams(measure)
    if not streams or all(_bar_rest(stream) for stream in streams.values()):
        return bar
    return max((_span(stream) for key, stream in streams.items()
                if not _bar_rest(stream)), default=bar)


def _placed(offset: str | None, start: Fraction) -> Fraction:
    return start + (parse_fraction(offset) if offset is not None else Fraction(0))


def _divide(measures: Sequence[MeasureSpec], lengths: Sequence[Fraction],
            bounds: Sequence[Fraction], bar: Fraction) -> list[MeasureSpec] | None:
    """The stretch divided at ``bounds`` (absolute, from its start), or ``None`` if it cannot be.

    Notes, marks and clefs go to the bar they fall in; a bar line, a time or
    key signature and a system or page break stay with the bar that starts
    (or ends) where the draft's did - and if there is none, nothing is
    divided.
    """
    starts = [Fraction(0)]
    for length in lengths[:-1]:
        starts.append(starts[-1] + length)
    new_starts = list(bounds[:-1])
    spans = [(_placed(event.offset, start), parse_fraction(event.duration))
             for draft, start in zip(measures, starts, strict=True)
             for event in draft.events if not event.grace]
    if any(onset < cut < onset + duration for cut in bounds[1:-1] for onset, duration in spans):
        return None

    def bar_at(position: Fraction) -> int:
        found = 0
        for index, new_start in enumerate(new_starts):
            if position >= new_start:
                found = index
        return found

    built: list[dict[str, Any]] = [{"events": [], "directions": [], "harmonies": [],
                                    "figured_bass": [], "instrument_changes": [], "clefs": [],
                                    "barlines": []} for _ in new_starts]
    for draft, start, length in zip(measures, starts, lengths, strict=True):
        opening = new_starts.index(start) if start in new_starts else None
        closing = bounds.index(start + length) - 1 if start + length in bounds[1:] else None
        if opening is None and (draft.key is not None or draft.print_new_page
                                or (draft.time is not None and draft.time.duration() != bar)):
            return None
        for barline in draft.barlines:
            target = opening if barline.location == "left" else (
                closing if barline.location == "right" else None)
            if target is None:
                return None
            built[target]["barlines"].append(barline)
        entry = built[opening if opening is not None else bar_at(start)]
        if opening is not None:
            if draft.time is not None:
                entry["time"] = draft.time
            if draft.key is not None:
                entry["key"] = draft.key
            entry["print_new_page"] = entry.get("print_new_page") or draft.print_new_page
        # a system break is layout: it goes with the bar the draft's bar begins in
        entry["print_new_system"] = entry.get("print_new_system") or draft.print_new_system
        for event in draft.events:
            position = _placed(event.offset, start)
            index = bar_at(position)
            built[index]["events"].append(event.model_copy(
                update={"offset": _text(position - new_starts[index])}))
        for name in ("directions", "harmonies", "figured_bass", "instrument_changes", "clefs"):
            for item in getattr(draft, name):
                position = _placed(item.offset, start)
                index = bar_at(position)
                moved = position - new_starts[index]
                offset = _text(moved) if (moved or item.offset is not None) else None
                built[index][name].append(item.model_copy(update={"offset": offset}))
    first = measures[0]
    divided = []
    for index, entry in enumerate(built):
        entry["events"].sort(key=lambda event: (event.staff, event.voice,
                                                parse_fraction(event.offset), not event.grace))
        divided.append(MeasureSpec(number=first.number + index, **entry))
    return divided


def _rebar_stretch(measures: Sequence[MeasureSpec], on_page: int, bar: Fraction
                   ) -> tuple[list[MeasureSpec], str] | None:
    """The stretch with ``on_page`` bars, and how it was divided; ``None`` if no division fits."""
    count = len(measures)
    lengths = [_length(measure, bar) for measure in measures]
    starts = [Fraction(0)]
    for length in lengths:
        starts.append(starts[-1] + length)
    if count < on_page:
        offers = []
        for index, length in enumerate(lengths):
            whole = length / bar
            if whole.denominator == 1 and whole >= 2:
                offers.append((index, int(whole)))
        if sum(whole - 1 for _, whole in offers) == on_page - count:
            bounds = sorted({*starts, *(starts[index] + bar * step for index, whole in offers
                                        for step in range(1, whole))})
            divided = _divide(measures, lengths, bounds, bar)
            if divided is not None:
                bars = ", ".join(str(measures[index].number) for index, _ in offers)
                return divided, f"bar(s) {bars} each held whole bars; split where they end"
    if count > on_page:
        pairs = [index for index in range(count - 1)
                 if lengths[index] < bar and lengths[index + 1] < bar
                 and lengths[index] + lengths[index + 1] == bar]
        separate = all(later - earlier >= 2 for earlier, later in pairwise(pairs))
        if pairs and separate and len(pairs) == count - on_page:
            joined = {index + 1 for index in pairs}
            bounds = [start for index, start in enumerate(starts) if index not in joined]
            divided = _divide(measures, lengths, bounds, bar)
            if divided is not None:
                bars = ", ".join(f"{measures[index].number}+{measures[index + 1].number}"
                                 for index in pairs)
                return divided, f"short bars {bars} make one bar each; joined"
    if starts[-1] == bar * on_page:
        bounds = [bar * step for step in range(on_page + 1)]
        divided = _divide(measures, lengths, bounds, bar)
        if divided is not None:
            return divided, (f"the {count} bars hold {on_page} full bars; divided by "
                             "duration")
    return None


def rebar(score: ScoreSpec, stretches: Sequence[Stretch], *,
          report: DraftRepairs | None = None) -> tuple[ScoreSpec, DraftRepairs]:
    """The draft's stretches divided into the bars the page shows, where one division fits.

    Only a draft of one part is divided: the bars of several parts would have
    to be divided alike. A stretch whose bars change time signature, or hold a
    multi-bar rest or a repeat sign for a bar, is left as it is. Bars are
    numbered again from the first.
    """
    report = report or DraftRepairs()
    if len(score.parts) != 1 or not stretches:
        return score, report
    part = score.parts[0]
    measures = list(part.measures)
    lengths = _bar_lengths(score, measures)
    done: list[tuple[Stretch, dict[str, Any]]] = []
    for stretch in sorted(stretches, key=lambda item: item.first, reverse=True):
        if stretch.count == stretch.on_page or stretch.on_page < 1 or stretch.count < 1:
            continue
        chosen = measures[stretch.first:stretch.first + stretch.count]
        bars = set(lengths[stretch.first:stretch.first + stretch.count])
        where = {"part": part.id, "stretch": stretch.label,
                 "draft_bars": [measure.number for measure in chosen],
                 "bars_in_draft": stretch.count, "bars_on_page": stretch.on_page}
        if (len(chosen) != stretch.count or len(bars) != 1
                or any(measure.multiple_rest or measure.measure_repeat or measure.implicit
                       or measure.actual_duration is not None for measure in chosen)
                or any(measure.time is not None
                       and measure.time.duration() != next(iter(bars))
                       for measure in chosen[1:])):
            continue
        result = _rebar_stretch(chosen, stretch.on_page, next(iter(bars)))
        if result is None:
            continue
        divided, how = result
        measures[stretch.first:stretch.first + stretch.count] = divided
        done.append((stretch, {**where, "kind": "rebar", "assumed": how}))
    if not done:
        return score, report
    for stretch, entry in sorted(done, key=lambda item: item[0].first):
        # the bars as numbered once every stretch before this one is divided
        first = stretch.first + sum(other.on_page - other.count for other, _ in done
                                    if other.first < stretch.first)
        report.rebarred.append({**entry, "bars": list(range(first + 1,
                                                            first + stretch.on_page + 1))})
    numbered = [measure.model_copy(update={"number": index, "display_number": None,
                                           "stable_id": None, "logical_number": None})
                for index, measure in enumerate(measures, 1)]
    rebarred = score.model_copy(update={"parts": [part.model_copy(update={
        "measures": numbered})]})
    return rebarred, report


def repair_draft(score: ScoreSpec, stretches: Sequence[Stretch] = (), *,
                 most: int = MAX_CHANGES, short: bool = False,
                 kinds: frozenset[str] | None = None, not_made: frozenset[str] = NOT_MADE
                 ) -> tuple[ScoreSpec, DraftRepairs]:
    """Drop the padding, re-bar by the page where the bar count disagrees, repair the rhythm."""
    score, report = drop_padding(score)
    score, report = rebar(score, stretches, report=report)
    return repair_rhythm(score, most=most, short=short, kinds=kinds, not_made=not_made,
                         report=report)


def stretches_by_break(score: ScoreSpec, counts: Sequence[Sequence[int]], *,
                       systems: bool) -> list[Stretch]:
    """The stretches to compare: one per system, or one per page, of the first part.

    ``counts`` holds, page by page, the bars the page's bar lines close on
    each staff (a part prints one staff per system). With ``systems`` the
    draft's system breaks are matched staff for staff, and a page whose
    systems the draft does not match is compared as a whole.
    """
    if not score.parts:
        return []
    pages: list[list[list[int]]] = []
    for index, measure in enumerate(score.parts[0].measures):
        if index == 0 or measure.print_new_page:
            pages.append([[]])
        elif measure.print_new_system and systems:
            pages[-1].append([])
        pages[-1][-1].append(index)
    found: list[Stretch] = []
    for number, (page, measured) in enumerate(zip(pages, counts, strict=False), 1):
        staves = [count for count in measured if count > 0]
        if systems and len(page) == len(staves) and len(page) > 1:
            found.extend(Stretch(system[0], len(system), bars, f"page {number}, system {line}")
                         for line, (system, bars) in enumerate(zip(page, staves,
                                                                   strict=True), 1))
            continue
        indices = [index for system in page for index in system]
        if indices:
            found.append(Stretch(indices[0], len(indices), sum(staves), f"page {number}"))
    return found
