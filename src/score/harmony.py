"""Find the notes that disagree with the chord the rest of the orchestra sounds.

:mod:`~src.score.desks` compares the staves of one bar with each other and
:mod:`~src.score.figures` compares a bar with the other printings of its figure.
Both are blind to pitch on purpose, because parts double at the octave, in
thirds and transposed, and comparing pitch across staves reports every bar.

There is one comparison of pitch that does hold, and it is the one a
transcription gets wrong most often. At any instant the orchestra is sounding a
chord, and a chord spells each letter once: the C in a D7 is either natural in
every part that plays it or sharp in every part that plays it. So when one staff
sounds C natural while another sounds C sharp *at the same time*, one of them is
a misreading - a missed accidental, a written pitch read on the wrong line of a
transposing staff, a seventh copied from the bar before.

This is the check that sees past a transposition. On a horn or clarinet part the
written pitch has no independent meaning: a line read a step out is a plausible
line in a plausible key, and nothing inside the part says otherwise. Put it in
concert pitch beside the parts playing with it and the disagreement is plain.

What it finds is often invisible to both the other checks, because the whole
desk carries it: a seventh spelled sharp in two inner parts, a horn chord a
semitone out, a line copied from the wrong bar.

The limits, which are the reason this is advisory like the rest:

* **it is about simultaneity, not about harmony.** Nothing here knows what
  chord is being played. Two spellings of one letter sounding together is the
  only thing reported, so a wrong note that spells a letter nobody else is
  playing is invisible.
* **a passing note is allowed to clash.** A chromatic run crosses every chord
  it passes through, and a suspension is written to grind. ``least_overlap``
  is what keeps those out: below it a disagreement is a passing one. The
  default is a quaver; lower it to read the short ones too,
  and expect ornament and scale bars to come back.
* **it reports both sides.** Which of the two spellings is wrong is a question
  about the page. What the check knows is that they cannot both be right, and
  how many parts carry each.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise

from ..models import MeasureSpec, PartSpec, ScoreSpec, parse_fraction
from .transposition import concert_pitch_for

# A disagreement shorter than this is a passing one: a scale crossing a held
# chord, an ornament, the small notes before a beat. A quaver is long enough
# that what is returned is usually a real error, and short enough to catch a
# seventh sounded on the second half of a beat.
LEAST_OVERLAP = Fraction(1, 8)


@dataclass(frozen=True)
class Sounding:
    """One concert-pitch note, and the span of the bar over which it sounds."""

    part_id: str
    part_name: str
    voice: int
    start: Fraction
    end: Fraction
    step: str
    alter: int
    octave: int

    @property
    def name(self) -> str:
        return f"{self.step}{_alter_text(self.alter)}{self.octave}"


def _alter_text(alter: int) -> str:
    if alter > 0:
        return "#" * alter
    if alter < 0:
        return "b" * -alter
    return ""


def sounding_notes(part: PartSpec, measure: MeasureSpec) -> list[Sounding]:
    """Every note the part sounds in the bar, in concert pitch.

    Grace notes are left out. They are printed against the beat rather than on
    it, and an acciaccatura is expected to be foreign to the chord it decorates.
    """
    out: list[Sounding] = []
    for event in measure.events:
        if event.kind != "note" or event.grace or not event.pitches:
            continue
        start = parse_fraction(event.offset)
        end = start + parse_fraction(event.duration)
        for pitch in event.pitches:
            concert = concert_pitch_for(pitch, part.transpose)
            out.append(Sounding(
                part_id=part.id,
                part_name=part.name,
                voice=event.voice,
                start=start,
                end=end,
                step=concert.step,
                alter=concert.alter,
                octave=concert.octave,
            ))
    return out


def _slices(notes: list[Sounding]) -> list[tuple[Fraction, Fraction, list[Sounding]]]:
    """The bar cut at every entry and exit, with what is sounding in each piece."""
    points = sorted({note.start for note in notes} | {note.end for note in notes})
    out = []
    for start, end in pairwise(points):
        sounding = [note for note in notes if note.start <= start and note.end >= end]
        if sounding:
            out.append((start, end, sounding))
    return out


def _clashes_in(sounding: list[Sounding]) -> dict[str, dict[int, list[Sounding]]]:
    """Per letter, the spellings being sounded, when there is more than one."""
    by_step: dict[str, dict[int, list[Sounding]]] = {}
    for note in sounding:
        by_step.setdefault(note.step, {}).setdefault(note.alter, []).append(note)
    return {step: spellings for step, spellings in by_step.items()
            if len(spellings) > 1}


def _carriers(notes: list[Sounding]) -> list[str]:
    """The part names sounding a spelling, each named once and in score order."""
    out: list[str] = []
    for note in notes:
        if note.part_name not in out:
            out.append(note.part_name)
    return out


def cross_relations(score: ScoreSpec, *,
                    least_overlap: Fraction | str = LEAST_OVERLAP,
                    first_measure: int | None = None,
                    last_measure: int | None = None) -> list[dict]:
    """Every moment where one letter is sounded with two spellings at once.

    Consecutive slices carrying the same disagreement are reported once: a
    seventh held against its own contradiction for a whole bar is one mistake,
    not one per note that enters underneath it.
    """
    window = (least_overlap if isinstance(least_overlap, Fraction)
              else parse_fraction(least_overlap))
    numbers = _measure_numbers(score)
    out: list[dict] = []
    for number in numbers:
        if first_measure is not None and number < first_measure:
            continue
        if last_measure is not None and number > last_measure:
            continue
        notes: list[Sounding] = []
        for part in score.parts:
            if part.percussion:
                continue
            measure = _measure_numbered(part, number)
            if measure is not None:
                notes.extend(sounding_notes(part, measure))
        out.extend(_measure_clashes(number, notes, window))
    return out


def _measure_clashes(number: int, notes: list[Sounding],
                     window: Fraction) -> list[dict]:
    """The clashes of one bar. Consecutive slices of one clash are one clash; the
    same clash again later in the bar, after a gap, is another, judged on its own
    length."""
    found: dict[tuple, list[dict]] = {}
    for start, end, sounding in _slices(notes):
        for step, spellings in _clashes_in(sounding).items():
            key = (step, tuple(sorted(spellings)),
                   tuple(sorted({(note.part_id, note.alter)
                                 for group in spellings.values()
                                 for note in group})))
            runs = found.setdefault(key, [])
            entry = runs[-1] if runs else None
            if entry is None or parse_fraction(entry["offset"]) + entry["duration"] != start:
                runs.append({
                    "measure_number": number,
                    "step": step,
                    "offset": str(start),
                    "duration": end - start,
                    "spellings": [
                        {"pitch": f"{step}{_alter_text(alter)}",
                         "alter": alter,
                         "parts": _carriers(group),
                         "notes": sorted({note.name for note in group})}
                        for alter, group in sorted(spellings.items())
                    ],
                })
            else:
                entry["duration"] += end - start
    kept = [entry for runs in found.values() for entry in runs if entry["duration"] >= window]
    return [_finished(entry)
            for entry in sorted(kept, key=lambda item: parse_fraction(item["offset"]))]


def _finished(entry: dict) -> dict:
    entry = dict(entry)
    entry["duration"] = str(entry["duration"])
    entry["parts"] = sorted({name for spelling in entry["spellings"]
                             for name in spelling["parts"]})
    return entry


def _measure_numbers(score: ScoreSpec) -> list[int]:
    numbers: list[int] = []
    for part in score.parts:
        for measure in part.measures:
            if measure.number not in numbers:
                numbers.append(measure.number)
    return sorted(numbers)


def _measure_numbered(part: PartSpec, number: int) -> MeasureSpec | None:
    for measure in part.measures:
        if measure.number == number:
            return measure
    return None


def report(score: ScoreSpec, *,
           least_overlap: Fraction | str = LEAST_OVERLAP,
           first_measure: int | None = None,
           last_measure: int | None = None) -> dict:
    """A summary a caller can print or hand back over the wire."""
    found = cross_relations(score, least_overlap=least_overlap,
                            first_measure=first_measure,
                            last_measure=last_measure)
    return {
        "least_overlap": str(least_overlap),
        "clashes": len(found),
        "measures": sorted({item["measure_number"] for item in found}),
        "details": found,
    }
