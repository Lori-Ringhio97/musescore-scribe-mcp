"""Two versions of a score compared note by note, each difference given a kind.

The use is the correction loop: a musician corrects a transcription by hand,
and what they changed has to be read back - as a list of bars, which says
where, and as a list of kinds, which says why. A hundred pitch changes in one
part all a fifth out are one wrong transposition, not a hundred careless notes;
spelling changes with the same sound are a key or courtesy convention; marks
that differ everywhere are a habit of the transcription. So every difference
gets a kind, and runs of the same kind are reported as one.

Bars are aligned before they are compared - a bar missing from one side is one
difference, not a shift of every bar after it - and notes are aligned within
each voice of each bar the same way. A note is compared by its spelling, not
only its MIDI number, so a G sharp written for an A flat is found; ties and
marks (articulations, fermatas, slurs, ornaments, printed accidentals, the
side a tuplet's number is printed on) are
compared separately so a rhythm that agrees is not hidden by a mark that does
not. A bar's dynamics, words and hairpins, and its repeats, endings and special
bar lines, are compared too: a correction moves a repeat or turns a word into a
volta as often as it changes a note.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from fractions import Fraction
from typing import Any

from ..models import EventSpec, MeasureSpec, PartSpec, PitchSpec, ScoreSpec
from .notation import event_token

_SEMITONE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}

#: The kinds of difference, in the order a report lists them.
KINDS = ("BAR_MISSING", "BAR_EXTRA", "KEY", "TIME", "PITCH", "SPELLING", "DURATION",
         "SUBSTITUTION", "MISSING", "EXTRA", "TIE", "MARKS", "DIRECTION", "BARLINE")

#: Directions compared as a bar's marks: what a player reads, not layout.
_READ_DIRECTIONS = ("dynamic", "words", "wedge", "tempo", "rehearsal", "segno", "coda",
                    "octave_shift", "pedal")


def midi(pitch: PitchSpec) -> int:
    return 12 * (pitch.octave + 1) + _SEMITONE[pitch.step] + pitch.alter


@dataclass(frozen=True)
class Item:
    """One event, reduced to what is compared."""

    event: EventSpec
    position: Fraction
    kind: str
    spelled: tuple[tuple[str, int, int], ...]
    midis: tuple[int, ...]
    length: Fraction
    grace: bool
    ties: tuple[str, ...]
    marks: tuple[str, ...]

    @property
    def key(self) -> tuple:
        """What has to agree for two events to be the same note: no marks, no ties."""
        return (self.kind, self.spelled, self.length, self.grace)

    @property
    def token(self) -> str:
        return event_token(self.event, 0, stems=False)[0]


def _tuplet_side(event: EventSpec) -> list[str]:
    """The side a tuplet's number is printed on, on the note that starts the tuplet."""
    starts = any(mark.type == "start" for mark in event.tuplet_marks)
    if not starts or event.tuplet is None or event.tuplet.placement is None:
        return []
    return [f"tuplet:{event.tuplet.placement}"]


def _item(event: EventSpec) -> Item:
    pitches = sorted(event.pitches, key=midi)
    ties = set(event.ties)
    for pitch in event.pitches:
        ties |= set(pitch.ties)
    marks = sorted(
        [f"articulation:{name}" for name in event.articulations]
        + [f"ornament:{name}" for name in event.ornaments]
        + [f"technical:{name}" for name in event.technical]
        + [f"slur:{slur.type}" for slur in event.slurs]
        + ([f"fermata:{event.fermata}"] if event.fermata else [])
        + ([f"tremolo:{event.tremolo}"] if event.tremolo else [])
        + (["printed accidental"] if event.accidental else [])
        + _tuplet_side(event))
    return Item(event=event, position=Fraction(event.offset), kind=event.kind,
                spelled=tuple((p.step, p.alter, p.octave) for p in pitches),
                midis=tuple(midi(p) for p in pitches),
                length=Fraction(event.duration), grace=event.grace is not None,
                ties=tuple(sorted(ties)), marks=tuple(marks))


def _voices(measure: MeasureSpec) -> dict[tuple[int, int], list[Item]]:
    out: dict[tuple[int, int], list[Item]] = {}
    for order, event in sorted(enumerate(measure.events),
                               key=lambda pair: (Fraction(pair[1].offset), pair[0])):
        del order
        out.setdefault((event.staff, event.voice), []).append(_item(event))
    return out


def _signature(measure: MeasureSpec) -> tuple:
    return tuple(sorted((voice, tuple(item.key for item in items))
                        for voice, items in _voices(measure).items()))


def _directions(measure: MeasureSpec) -> Counter:
    """A bar's dynamics, words, hairpins and the like, and where in the bar they stand.

    The place is part of the mark: an *ff* on the second eighth or a hairpin
    that starts on beat two is not the one on the downbeat, and a correction
    that moves it is a correction.
    """
    out: Counter = Counter()
    for d in measure.directions or []:
        if d.kind not in _READ_DIRECTIONS:
            continue
        text = f"{d.kind}:{d.value if d.value is not None else d.bpm or ''}"
        if Fraction(d.offset):
            text += f"@{d.offset}"
        out[text] += 1
    return out


def _barlines(measure: MeasureSpec) -> Counter:
    """A bar's repeats, endings and special bar lines."""
    out: Counter = Counter()
    for line in measure.barlines or []:
        if line.repeat:
            out[f"repeat:{line.repeat.direction}"] += 1
        elif line.style and line.style != "regular":
            out[f"barline:{line.location}:{line.style}"] += 1
        if line.ending:
            out[f"ending {line.ending.number}:{line.ending.type}"] += 1
    return out


def _rhythm(measure: MeasureSpec) -> tuple:
    """A bar's rhythm alone: where each note or rest starts and how long it lasts."""
    return tuple(sorted((voice, tuple((item.kind == "rest", item.position, item.length)
                                      for item in items))
                        for voice, items in _voices(measure).items()))


#: Costs of pairing two bars in the alignment: the same bar, the same rhythm with
#: other notes, anything else; and of a bar on one side only.
SAME, SAME_RHYTHM, OTHER, GAP = 0, 1, 6, 10


def _align_bars(first: list[MeasureSpec], second: list[MeasureSpec]
                ) -> list[tuple[int | None, int | None]]:
    """The bars of two versions paired in order, ``None`` where one side has none.

    A corrected bar is the bar that was there: one with the same rhythm and
    other pitches is paired at almost no cost, so a run of corrected bars stays
    bar for bar however well one of them matches a later bar - which in
    repeated music it usually does. A bar on one side only costs more than
    pairing two that differ, so a real gap is still found as one gap.
    """
    n, m = len(first), len(second)
    sig_a, sig_b = [_signature(x) for x in first], [_signature(x) for x in second]
    if sig_a == sig_b:
        return [(i, i) for i in range(n)]
    ids: dict[tuple, int] = {}
    key_a = [ids.setdefault(x, len(ids)) for x in sig_a]
    key_b = [ids.setdefault(x, len(ids)) for x in sig_b]
    rh_a = [ids.setdefault(("rhythm", _rhythm(x)), len(ids)) for x in first]
    rh_b = [ids.setdefault(("rhythm", _rhythm(x)), len(ids)) for x in second]

    def cost(i: int, j: int) -> int:
        if key_a[i] == key_b[j]:
            return SAME
        return SAME_RHYTHM if rh_a[i] == rh_b[j] else OTHER

    table = [[j * GAP for j in range(m + 1)]]
    for i in range(1, n + 1):
        above, row = table[-1], [i * GAP]
        for j in range(1, m + 1):
            row.append(min(above[j - 1] + cost(i - 1, j - 1), above[j] + GAP,
                           row[j - 1] + GAP))
        table.append(row)
    pairs: list[tuple[int | None, int | None]] = []
    i, j = n, m
    while i or j:
        if i and j and table[i][j] == table[i - 1][j - 1] + cost(i - 1, j - 1):
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif i and table[i][j] == table[i - 1][j] + GAP:
            pairs.append((i - 1, None))
            i -= 1
        else:
            pairs.append((None, j - 1))
            j -= 1
    return pairs[::-1]


def _match_parts(first: ScoreSpec, second: ScoreSpec
                 ) -> tuple[list[tuple[PartSpec, PartSpec]], list[str], list[str]]:
    """Parts paired by name, then by position for the rest."""
    unpaired = list(second.parts)
    pairs: list[tuple[PartSpec, PartSpec]] = []
    left: list[PartSpec] = []
    for part in first.parts:
        same = [other for other in unpaired
                if other.name.strip().casefold() == part.name.strip().casefold()]
        if same:
            pairs.append((part, same[0]))
            unpaired.remove(same[0])
        else:
            left.append(part)
    for part in list(left):
        if unpaired:
            pairs.append((part, unpaired.pop(0)))
            left.remove(part)
    order = {part.id: index for index, part in enumerate(first.parts)}
    pairs.sort(key=lambda pair: order[pair[0].id])
    return pairs, [part.name for part in left], [part.name for part in unpaired]


class _Report:
    def __init__(self, include_marks: bool) -> None:
        self.include_marks = include_marks
        self.changes: list[dict[str, Any]] = []

    def add(self, kind: str, part: PartSpec, bars: tuple[MeasureSpec | None, MeasureSpec | None],
            positions: tuple[int | None, int | None], **detail: Any) -> None:
        first, second = bars
        self.changes.append({
            "kind": kind, "part": part.name,
            "bar": first.label if first is not None else None,
            "bar_in_second": second.label if second is not None else None,
            "position": positions[0], "position_in_second": positions[1],
            **{key: value for key, value in detail.items() if value is not None}})

    def pair(self, part: PartSpec, bars, positions, voice, a: Item, b: Item) -> None:
        where = {"voice": f"{voice[0]}.{voice[1]}", "offset": str(a.position)}
        if a.key != b.key:
            if a.kind != b.kind or a.grace != b.grace:
                kind = "SUBSTITUTION"
            elif a.length != b.length:
                kind = "DURATION" if a.spelled == b.spelled else "SUBSTITUTION"
            elif a.midis == b.midis:
                kind = "SPELLING"
            else:
                kind = "PITCH"
            interval = (b.midis[-1] - a.midis[-1]
                        if kind == "PITCH" and len(a.midis) == len(b.midis) else None)
            self.add(kind, part, bars, positions, **where, first=a.token, second=b.token,
                     interval=interval, second_midis=list(b.midis),
                     offset_in_second=str(b.position) if b.position != a.position else None)
            return
        if a.ties != b.ties:
            self.add("TIE", part, bars, positions, **where, first=a.token, second=b.token,
                     second_midis=list(b.midis))
        if self.include_marks and a.marks != b.marks:
            self.add("MARKS", part, bars, positions, **where, first=list(a.marks),
                     second=list(b.marks), note=a.token, second_midis=list(b.midis))

    def voice(self, part, bars, positions, voice, first: list[Item], second: list[Item]) -> None:
        """Pair the notes of one voice: by where they start, then by what they are.

        Two notes starting at the same point are the same note however much
        else differs - a corrected pitch is still the note that was there. What
        is left over, because the rhythm moved, is aligned by content.
        """
        at_a: dict[Fraction, list[Item]] = {}
        at_b: dict[Fraction, list[Item]] = {}
        for item in first:
            at_a.setdefault(item.position, []).append(item)
        for item in second:
            at_b.setdefault(item.position, []).append(item)
        left_a: list[Item] = []
        left_b: list[Item] = []
        for position in sorted(set(at_a) | set(at_b)):
            here_a, here_b = at_a.get(position, []), at_b.get(position, [])
            for a, b in zip(here_a, here_b, strict=False):
                self.pair(part, bars, positions, voice, a, b)
            left_a += here_a[len(here_b):]
            left_b += here_b[len(here_a):]
        matcher = SequenceMatcher(None, [item.key for item in left_a],
                                  [item.key for item in left_b], autojunk=False)
        name = f"{voice[0]}.{voice[1]}"
        for op, i1, i2, j1, j2 in matcher.get_opcodes():
            paired = min(i2 - i1, j2 - j1) if op in ("equal", "replace") else 0
            for k in range(paired):
                a, b = left_a[i1 + k], left_b[j1 + k]
                if a.key == b.key:   # the same note, moved: the rhythm around it changed
                    self.add("DURATION", part, bars, positions, voice=name,
                             offset=str(a.position), offset_in_second=str(b.position),
                             first=a.token, second=b.token, second_midis=list(b.midis))
                else:
                    self.pair(part, bars, positions, voice, a, b)
            for item in left_a[i1 + paired:i2]:
                self.add("MISSING", part, bars, positions, voice=name,
                         offset=str(item.position), first=item.token)
            for item in left_b[j1 + paired:j2]:
                self.add("EXTRA", part, bars, positions, voice=name,
                         offset=str(item.position), second=item.token,
                         second_midis=list(item.midis))

    def bar(self, part: PartSpec, a: MeasureSpec, b: MeasureSpec, positions) -> None:
        bars = (a, b)
        if (a.key and a.key.fifths) != (b.key and b.key.fifths):
            self.add("KEY", part, bars, positions,
                     first=a.key.fifths if a.key else None,
                     second=b.key.fifths if b.key else None)
        time_a = f"{a.time.beats}/{a.time.beat_type}" if a.time else None
        time_b = f"{b.time.beats}/{b.time.beat_type}" if b.time else None
        if time_a != time_b:
            self.add("TIME", part, bars, positions, first=time_a, second=time_b)
        voices_a, voices_b = _voices(a), _voices(b)
        for voice in sorted(set(voices_a) | set(voices_b)):
            self.voice(part, bars, positions, voice, voices_a.get(voice, []),
                       voices_b.get(voice, []))
        if not self.include_marks:
            return
        for kind, read in (("DIRECTION", _directions), ("BARLINE", _barlines)):
            mine, theirs = read(a), read(b)
            if mine != theirs:
                self.add(kind, part, bars, positions,
                         first=sorted((mine - theirs).elements()),
                         second=sorted((theirs - mine).elements()))


def _runs(changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Consecutive changes of one kind in one part, as one finding."""
    runs: list[dict[str, Any]] = []
    for change in changes:
        position = change.get("position") or change.get("position_in_second")
        last = runs[-1] if runs else None
        if (last is not None and last["kind"] == change["kind"]
                and last["part"] == change["part"]
                and last.get("interval") == change.get("interval")
                and position is not None and position - last["_last"] <= 1):
            last["count"] += 1
            last["to_bar"] = change.get("bar") or change.get("bar_in_second")
            last["_last"] = position
            continue
        runs.append({"kind": change["kind"], "part": change["part"],
                     "from_bar": change.get("bar") or change.get("bar_in_second"),
                     "to_bar": change.get("bar") or change.get("bar_in_second"),
                     "count": 1, "_last": position,
                     **({"interval": change["interval"]} if "interval" in change else {})})
    out = []
    for run in runs:
        run.pop("_last")
        if run["count"] > 1:
            out.append(run)
    return sorted(out, key=lambda run: -run["count"])


def compare(first: ScoreSpec, second: ScoreSpec, *, parts: list[str] | None = None,
            start: int | None = None, end: int | None = None,
            include_marks: bool = True, limit: int = 200) -> dict[str, Any]:
    """Every difference between two scores, by kind, with the runs they form."""
    pairs, only_first, only_second = _match_parts(first, second)
    if parts:
        wanted = {name.strip().casefold() for name in parts}
        pairs = [pair for pair in pairs
                 if pair[0].name.strip().casefold() in wanted or pair[0].id in parts]
    report = _Report(include_marks)
    for part_a, part_b in pairs:
        measures_a, measures_b = part_a.measures, part_b.measures
        for i, j in _align_bars(measures_a, measures_b):
            if i is None:
                if j is None:
                    continue
                b = measures_b[j]
                if (start is None or b.number >= start) and (end is None or b.number <= end):
                    report.add("BAR_EXTRA", part_a, (None, b), (None, j + 1))
                continue
            a = measures_a[i]
            if (start is not None and a.number < start) or (end is not None and a.number > end):
                continue
            if j is None:
                report.add("BAR_MISSING", part_a, (a, None), (i + 1, None))
            else:
                report.bar(part_a, a, measures_b[j], (i + 1, j + 1))
    counts = Counter(change["kind"] for change in report.changes)
    return {
        "identical": not report.changes and not only_first and not only_second,
        "parts_compared": [{"first": a.name, "second": b.name} for a, b in pairs],
        "parts_only_in_first": only_first,
        "parts_only_in_second": only_second,
        "counts": {kind: counts[kind] for kind in KINDS if counts[kind]},
        "total_changes": len(report.changes),
        "runs": _runs(report.changes)[:50],
        "changes": report.changes[:limit],
        "changes_shown": min(limit, len(report.changes)),
    }
