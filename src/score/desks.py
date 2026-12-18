"""Find the bars where parts that play the same figure are marked differently.

An orchestral page doubles its music. In any one bar a dozen staves may carry
the same rhythm, and where they do, the engraver marks them alike: the same
slur, the same staccato dots, the same tie over the bar line. That regularity is
the strongest check a transcription has, and it is the one no internal check can
make. A bar that adds up, validates and renders is still wrong if the flute is
slurred and the oboe playing the same figure is not - and a reader working staff
by staff, bar by bar, will produce exactly that, because a slur is easy to miss
once and hard to miss six times.

So this module says nothing about whether a mark is right. It says: these parts
play the same shape here and they are not marked the same, so look. It finds
most of the marks a reader drops: the missing slurs, the staccato dots on one
trumpet and not the other, the tenuto on four of the five parts that share a
phrase.

Two deliberate limits:

* **shape, not pitch.** Parts double at the octave, in thirds, and transposed;
  what they share is the rhythm. Comparing pitch would report every bar.
* **advisory, and one-sided by nature.** Parts do legitimately differ - one
  player takes a breath, one desk is slurred and another tongued - so a
  disagreement is a place to look, not a defect. Read the page.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..models import EventSpec, MeasureSpec, ScoreSpec

# A bar with fewer events than this says too little to be worth comparing: a
# staff holding one whole-bar note has the same shape as every other staff
# holding one, and two parts of different families that happen to share it are
# not a desk. Three events, of which at least two sound, is where the shape
# starts to be evidence that the parts are playing the same figure.
LEAST_EVENTS = 3
LEAST_NOTES = 2


def event_shape(event: EventSpec) -> tuple:
    """What the event contributes to the bar's rhythm, with no pitch in it."""
    return (
        event.kind if event.kind != "unpitched" else "note",
        event.offset,
        event.duration,
        event.notated_duration,
        event.dots,
        bool(event.grace),
        len(event.pitches) if event.kind == "note" else 1,
        event.tuplet.actual_notes if event.tuplet else 0,
    )


def event_marks(event: EventSpec) -> tuple:
    """Everything printed on the event that is not a pitch or a duration."""
    return (
        tuple(sorted(event.articulations)),
        tuple(sorted(event.technical)),
        tuple(sorted(event.ornaments)),
        tuple(sorted(event.ties)),
        tuple(sorted(mark.type for mark in event.slurs)),
        event.fermata or "",
        event.arpeggiate,
        event.tremolo or 0,
    )


def measure_shape(measure: MeasureSpec) -> tuple:
    """The bar's rhythm, in one comparable value."""
    return tuple(event_shape(event) for event in measure.events)


def measure_marks(measure: MeasureSpec) -> tuple:
    return tuple(event_marks(event) for event in measure.events)


def _sounds(measure: MeasureSpec) -> bool:
    notes = [event for event in measure.events if event.kind != "rest"]
    return len(measure.events) >= LEAST_EVENTS and len(notes) >= LEAST_NOTES


CATEGORIES = ("articulations", "technical", "ornaments", "ties", "slurs",
              "fermata", "arpeggiate", "tremolo")


@dataclass
class Desk:
    """Parts that play the same shape in one bar, and how they are marked."""

    measure_number: int
    part_ids: list[str]
    marks_by_part: dict[str, tuple] = field(default_factory=dict)

    def missing(self, *, least_agreeing: int = 3) -> list[dict]:
        """Where most of the desk carries a mark and one part carries none.

        Only that direction is reported, and it is the direction the mistake
        takes. Parts *do* differ on a page - one is slurred where another is
        tongued, one holds a fermata the rest do not - so a mark one part has
        and another lacks is not by itself wrong. What is worth a second look is
        the asymmetry: five staves playing the same figure carry a slur and the
        sixth carries nothing. That is what a reader who missed one produces,
        and it is what an engraver almost never prints.
        """
        out: list[dict] = []
        if len(self.marks_by_part) < least_agreeing:
            return out
        length = min(len(marks) for marks in self.marks_by_part.values())
        for index in range(length):
            for slot, category in enumerate(CATEGORIES):
                counts: dict[object, list[str]] = {}
                for part_id, marks in self.marks_by_part.items():
                    counts.setdefault(marks[index][slot], []).append(part_id)
                empty = counts.get((), counts.get("", counts.get(False, counts.get(0))))
                if not empty:
                    continue
                for value, parts in counts.items():
                    if not value or len(parts) < least_agreeing:
                        continue
                    out.append({
                        "event_index": index,
                        "category": category,
                        "carried_by": parts,
                        "missing_from": empty,
                        "mark": _mark_text(value),
                    })
        return out

    def as_dict(self, *, least_agreeing: int = 3) -> dict:
        return {
            "measure_number": self.measure_number,
            "part_ids": list(self.part_ids),
            "missing": self.missing(least_agreeing=least_agreeing),
        }


def _mark_text(value: object) -> str:
    if isinstance(value, tuple):
        return ",".join(str(item) for item in value)
    return str(value)


def desks(score: ScoreSpec, *, least_parts: int = 2) -> list[Desk]:
    """Every group of parts that share a bar's shape, in bar order."""
    by_number: dict[int, dict[tuple, list[tuple[str, MeasureSpec]]]] = {}
    for part in score.parts:
        for measure in part.measures:
            if not _sounds(measure):
                continue
            shape = measure_shape(measure)
            by_number.setdefault(measure.number, {}).setdefault(
                shape, []).append((part.id, measure))
    out: list[Desk] = []
    for number in sorted(by_number):
        for members in by_number[number].values():
            if len(members) < least_parts:
                continue
            out.append(Desk(
                measure_number=number,
                part_ids=[part_id for part_id, _ in members],
                marks_by_part={part_id: measure_marks(measure)
                               for part_id, measure in members},
            ))
    return out


def disagreements(score: ScoreSpec, *, least_agreeing: int = 3) -> list[Desk]:
    """The desks where one part lacks a mark the rest of them carry."""
    return [desk for desk in desks(score, least_parts=least_agreeing)
            if desk.missing(least_agreeing=least_agreeing)]


def report(score: ScoreSpec, *, least_agreeing: int = 3) -> dict:
    """A summary a caller can print or hand back over the wire."""
    all_desks = desks(score, least_parts=least_agreeing)
    found = [desk for desk in all_desks
             if desk.missing(least_agreeing=least_agreeing)]
    return {
        "desks": len(all_desks),
        "least_agreeing": least_agreeing,
        "disagreements": len(found),
        "measures": sorted({desk.measure_number for desk in found}),
        "details": [desk.as_dict(least_agreeing=least_agreeing)
                    for desk in found],
    }
