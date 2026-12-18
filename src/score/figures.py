"""Find the bars where a figure the score repeats is marked differently.

:mod:`~src.score.desks` compares the staves of one bar with each other, and it
has one blind spot that matters: a mark the *whole* desk is missing is invisible
to it, because the desk agrees. That is the commoner mistake, not the rarer one
- a reader who misreads a figure on the staff they read it from copies the
misreading to every staff they copy it to.

What sees past it is the other axis. A piece states its figures over and over,
and an engraver marks a figure the same way every time it is printed: the same
slur over the same two quavers, the same dot on the same short note. So a bar
can be compared not with its neighbours on the page but with every other bar in
the score that has its rhythm - which includes the bars where the reader did get
the mark, and the bars the reader has already corrected.

A figure such as "crotchet, two quavers" may be printed dozens of times, and
nearly every printing carries the same slur. A bar that lacks it is either a
place where the figure really is different - the tail of a longer line - or a
slur the reader missed, and the page says which. Run over bars nobody has
checked yet, the bars it returns are the work list.

The same two limits as the desk check, for the same reasons:

* **shape, not pitch.** What repeats is the rhythm; the figure is transposed,
  inverted and re-harmonised freely.
* **advisory, and one direction only.** Only a mark that the majority carries
  and this bar lacks is reported. A bar that carries a mark the others do not is
  not evidence of anything: that is what an engraver writes when this statement
  of the figure is the one that is different.

Grace notes are deliberately not part of the shape. A missing acciaccatura would
otherwise make the bar a different figure and hide itself; left out of the
shape and compared as a mark, it is reported like any other.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..models import EventSpec, MeasureSpec, PartSpec, ScoreSpec

# A figure shorter than this is not a figure. Two events is "a note and a rest",
# which every part plays in every bar, and comparing the marks on those reports
# the whole score.
LEAST_EVENTS = 3

# How many times a figure has to be printed before the way it is usually marked
# is evidence rather than an accident, and how much of the time the usual
# marking has to be the one used. Below six and seven tenths the check starts
# reporting the bars where an engraver genuinely varies a repeat.
LEAST_INSTANCES = 6
MAJORITY = 0.7

# Ties are deliberately not here. A tie belongs to the join between two bars
# rather than to the figure inside one, and the same figure is tied onward in
# one place and stopped in another for reasons that have nothing to do with how
# it is marked.
CATEGORIES = ("articulations", "technical", "ornaments", "slurs", "fermata",
              "arpeggiate", "tremolo", "graces")


def event_marks(event: EventSpec) -> tuple:
    """Everything printed on the event that is not a pitch or a duration."""
    return (
        tuple(sorted(event.articulations)),
        tuple(sorted(event.technical)),
        tuple(sorted(event.ornaments)),
        tuple(sorted(mark.type for mark in event.slurs)),
        event.fermata or "",
        event.arpeggiate,
        event.tremolo or 0,
    )


def _grace_run(events: list[EventSpec], index: int) -> tuple:
    """The small notes printed against the event at ``index``, as a value.

    Their pitches are left out for the same reason the figure's are: what is
    being compared is whether the engraver printed an acciaccatura here, not
    which one.
    """
    run = 0
    cursor = index - 1
    while cursor >= 0 and events[cursor].grace:
        run += 1
        cursor -= 1
    return (run,) if run else ()


def sounding(measure: MeasureSpec) -> list[EventSpec]:
    """The bar's events with the grace notes taken out."""
    return [event for event in measure.events if not event.grace]


def figure_shape(measure: MeasureSpec) -> tuple:
    """The bar's rhythm, with neither pitch nor grace notes in it."""
    return tuple(
        (event.kind if event.kind != "unpitched" else "note",
         event.offset,
         event.duration,
         event.notated_duration,
         event.dots,
         event.tuplet.actual_notes if event.tuplet else 0)
        for event in sounding(measure)
    )


def figure_marks(measure: MeasureSpec) -> tuple:
    """Everything printed on the bar's sounding events, the graces included."""
    events = measure.events
    out: list[tuple] = []
    for index, event in enumerate(events):
        if event.grace:
            continue
        out.append((*event_marks(event), _grace_run(events, index)))
    return tuple(out)


@dataclass
class Instance:
    """One printing of a figure: which part, which bar, and how it is marked."""

    part_id: str
    measure_number: int
    marks: tuple


@dataclass
class Figure:
    """Every bar of the score that has one rhythm, and how each is marked."""

    shape: tuple
    instances: list[Instance] = field(default_factory=list)

    def usual(self) -> tuple[tuple, int] | None:
        """The marking most of the printings share, if most of them share one."""
        counts: dict[tuple, int] = {}
        for instance in self.instances:
            counts[instance.marks] = counts.get(instance.marks, 0) + 1
        marks, count = max(counts.items(), key=lambda item: item[1])
        if count / len(self.instances) < MAJORITY:
            return None
        return marks, count

    def odd(self, *, least_instances: int = LEAST_INSTANCES) -> list[dict]:
        """The printings that lack a mark the usual marking carries."""
        if len(self.instances) < least_instances:
            return []
        agreed = self.usual()
        if agreed is None:
            return []
        usual, count = agreed
        out: list[dict] = []
        for instance in self.instances:
            if instance.marks == usual:
                continue
            for index in range(min(len(usual), len(instance.marks))):
                for slot, category in enumerate(CATEGORIES):
                    wanted = usual[index][slot]
                    if not wanted or instance.marks[index][slot]:
                        continue
                    out.append({
                        "part_id": instance.part_id,
                        "measure_number": instance.measure_number,
                        "event_index": index,
                        "category": category,
                        "mark": _mark_text(wanted),
                        "printed_this_way": count,
                        "printed_at_all": len(self.instances),
                    })
        return out


def _mark_text(value: object) -> str:
    if isinstance(value, tuple):
        return ",".join(str(item) for item in value)
    return str(value)


def _worth_comparing(measure: MeasureSpec) -> bool:
    events = sounding(measure)
    return (len(events) >= LEAST_EVENTS
            and any(event.kind != "rest" for event in events))


def figures(score: ScoreSpec, *, parts: list[PartSpec] | None = None
            ) -> list[Figure]:
    """Every rhythm the score prints more than once, and where it prints it."""
    found: dict[tuple, Figure] = {}
    for part in parts if parts is not None else score.parts:
        for measure in part.measures:
            if not _worth_comparing(measure):
                continue
            shape = figure_shape(measure)
            figure = found.setdefault(shape, Figure(shape=shape))
            figure.instances.append(Instance(
                part_id=part.id,
                measure_number=measure.number,
                marks=figure_marks(measure),
            ))
    return list(found.values())


def odd_ones_out(score: ScoreSpec, *, least_instances: int = LEAST_INSTANCES
                 ) -> list[dict]:
    """Every bar that is marked unlike the other printings of its figure."""
    out: list[dict] = []
    for figure in figures(score):
        out.extend(figure.odd(least_instances=least_instances))
    out.sort(key=lambda item: (item["measure_number"], item["part_id"],
                               item["event_index"]))
    return out


def report(score: ScoreSpec, *, least_instances: int = LEAST_INSTANCES,
           first_measure: int | None = None, last_measure: int | None = None
           ) -> dict:
    """A summary a caller can print or hand back over the wire.

    The whole score is always compared - a figure's usual marking comes from
    everywhere it is printed, and the bars already corrected are the best
    evidence there is - but the answer can be narrowed to the range still being
    read.
    """
    found = odd_ones_out(score, least_instances=least_instances)
    if first_measure is not None:
        found = [item for item in found
                 if item["measure_number"] >= first_measure]
    if last_measure is not None:
        found = [item for item in found
                 if item["measure_number"] <= last_measure]
    return {
        "figures": sum(1 for figure in figures(score)
                       if len(figure.instances) >= least_instances),
        "least_instances": least_instances,
        "odd": len(found),
        "measures": sorted({item["measure_number"] for item in found}),
        "details": found,
    }
