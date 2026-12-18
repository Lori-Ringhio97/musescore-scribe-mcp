"""Two recognisers' drafts of the same pages, compared bar by bar.

Two recognisers built differently rarely make the same mistake in the same
bar. Where both write a bar the same way it is very likely right; where they
differ, at least one of them is wrong, and that bar is the one to read again
against the page. Comparing them therefore does not make a better draft so
much as say where a draft needs looking at: the bars both agree on can be
checked quickly, and the attention goes to the rest.

A bar is compared first by its notes: each note's or chord's letters and
octaves and its duration, in time order. That is what decides whether two bars
agree, and what the bars are aligned by - one recogniser often merges, splits
or misses a bar that the other reads, and a bar compared with its neighbour
would be called a disagreement when it is only shifted. Measured on handwritten
parts, bars two recognisers read with the same notes this way were nearly
always right.

Sharps and flats, and rests, are compared apart. A recogniser writes a note's
sharp or flat from the key signature it read, and on a handwritten part both
recognisers misread key signatures often - differently on every staff - so a
bar whose notes agree but whose accidentals do not points at a key signature or
an accidental to check, not at its notes. Measured on handwritten parts,
copisteria's key signatures were far more often right than HanNoReE's, so a
HanNoReE draft can take copisteria's key signature system by system and spell
its notes again from it (:func:`take_key_signatures`). Rests are written in
more than one correct way. Grace notes, cue notes, voices and everything else (a dynamic or a
slur does not make a bar wrong) are left out.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from ..models import ScoreSpec
from ..models.score import EventSpec, KeySignatureSpec, MeasureSpec
from ..score.mscore_file import key_alter

Item = tuple[Any, ...]


def _sounding(measure: MeasureSpec) -> list[EventSpec]:
    events = [event for event in measure.events if event.grace is None and not event.cue]
    events.sort(key=lambda event: (event.staff, Fraction(event.offset)))
    return events


def bar_content(measure: MeasureSpec) -> tuple[Item, ...]:
    """A bar's notes in time order: each with its duration and its letters and octaves."""
    items: list[Item] = []
    for event in _sounding(measure):
        if event.kind == "note":
            items.append((Fraction(event.duration),
                          tuple(sorted((pitch.step, pitch.octave) for pitch in event.pitches))))
        elif event.kind == "unpitched":
            items.append((Fraction(event.duration),
                          event.unpitched.display_step if event.unpitched else None))
    return tuple(items)


def bar_accidentals(measure: MeasureSpec) -> tuple[Item, ...]:
    """The alteration of every note of a bar, in the order of :func:`bar_content`."""
    return tuple(tuple(sorted((pitch.step, pitch.octave, pitch.alter or 0)
                              for pitch in event.pitches))
                 for event in _sounding(measure) if event.kind == "note")


def bar_rests(measure: MeasureSpec) -> tuple[Item, ...]:
    """A bar's rests, where they start and how long they last."""
    return tuple((Fraction(event.offset), Fraction(event.duration))
                 for event in _sounding(measure) if event.kind == "rest")


def _similarity(one: tuple[Item, ...], other: tuple[Item, ...]) -> float:
    if not one and not other:
        return 1.0
    same = sum(1 for a, b in zip(one, other, strict=False) if a == b)
    return same / max(len(one), len(other))


def align_bars(one: list[tuple[Item, ...]], other: list[tuple[Item, ...]]
               ) -> list[tuple[int, int]]:
    """Which bar of ``one`` stands for which bar of ``other``: pairs of indexes, in order.

    The pairing that keeps the order of both and makes the paired bars most
    alike overall; a bar left out of every pair is one the other draft does not
    have.
    """
    rows, columns = len(one), len(other)
    best = [[0.0] * (columns + 1) for _ in range(rows + 1)]
    for i in range(1, rows + 1):
        for j in range(1, columns + 1):
            best[i][j] = max(best[i - 1][j], best[i][j - 1],
                             best[i - 1][j - 1] + _similarity(one[i - 1], other[j - 1]))
    pairs: list[tuple[int, int]] = []
    i, j = rows, columns
    while i and j:
        if best[i][j] == best[i - 1][j - 1] + _similarity(one[i - 1], other[j - 1]):
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif best[i][j] == best[i - 1][j]:
            i -= 1
        else:
            j -= 1
    return pairs[::-1]


@dataclass
class Comparison:
    """How a draft's bars fare against a second recogniser's reading of the same pages.

    Bars are named by their number in the draft, prefixed with the part's
    position (``"2:14"``) when the draft has more than one part. A bar is in
    exactly one of ``agreed``, ``disagreed``, ``accidentals`` (the notes agree,
    their sharps and flats do not), ``rests`` (the notes and accidentals agree,
    the rests do not) and ``unmatched`` (the second draft has no bar for it).
    """

    bars: int = 0
    agreed: list[str] = field(default_factory=list)
    disagreed: list[str] = field(default_factory=list)
    accidentals: list[str] = field(default_factory=list)
    rests: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    second_only: int = 0                                  # bars only the second draft has

    def as_dict(self) -> dict[str, Any]:
        return {
            "bars": self.bars,
            "agreed": len(self.agreed),
            "read_again": self.disagreed,
            "accidentals_differ": self.accidentals,
            "rests_differ": self.rests,
            "only_in_this_draft": self.unmatched,
            "only_in_the_second": self.second_only,
            "note": ("Bars both recognisers read with the same notes and rhythm are very "
                     "likely right. Read the bars in read_again against the page first, "
                     "then only_in_this_draft. In accidentals_differ the notes agree but "
                     "their sharps or flats do not - usually a key signature one of them "
                     "misread, so check the key and the accidentals there; in "
                     "rests_differ only the rests differ."),
        }


def compare_drafts(draft: ScoreSpec, second: ScoreSpec) -> Comparison:
    """Compare ``draft`` with ``second`` bar by bar, part by part in order.

    A bar with no notes in either draft counts as agreed on its notes.
    """
    result = Comparison()
    several = len(draft.parts) > 1
    for index, part in enumerate(draft.parts):
        def name(position: int, *, _part: int = index, _measures=part.measures) -> str:
            number = str(_measures[position].number)
            return f"{_part + 1}:{number}" if several else number

        others = second.parts[index].measures if index < len(second.parts) else []
        mine = [bar_content(measure) for measure in part.measures]
        theirs = [bar_content(measure) for measure in others]
        pairs = align_bars(mine, theirs)
        paired = {i for i, _ in pairs}
        result.bars += len(mine)
        for i, j in pairs:
            one, other = part.measures[i], others[j]
            if mine[i] != theirs[j]:
                result.disagreed.append(name(i))
            elif bar_accidentals(one) != bar_accidentals(other):
                result.accidentals.append(name(i))
            elif bar_rests(one) != bar_rests(other):
                result.rests.append(name(i))
            else:
                result.agreed.append(name(i))
        result.unmatched += [name(i) for i in range(len(mine)) if i not in paired]
        result.second_only += len(theirs) - len(pairs)
    return result


def _keys_in_effect(measures: list[MeasureSpec]) -> list[int]:
    current, keys = 0, []
    for measure in measures:
        if measure.key is not None:
            current = measure.key.fifths
        keys.append(current)
    return keys


def _systems(measures: list[MeasureSpec]) -> list[list[int]]:
    systems: list[list[int]] = []
    for index, measure in enumerate(measures):
        if index == 0 or measure.print_new_system or measure.print_new_page:
            systems.append([])
        systems[-1].append(index)
    return systems


def _respell(measure: MeasureSpec, old: int, new: int) -> None:
    """Spell a bar's notes in the key of ``new`` fifths instead of ``old``.

    A note whose alteration is the one the old key gives its letter took it
    from the key, and takes the new key's instead. A note that differs from its
    key carried a written accidental: it is kept, and so are the notes of the
    same letter and octave after it in the bar.
    """
    held: dict[tuple[str, int], int] = {}
    for event in sorted(measure.events, key=lambda event: Fraction(event.offset)):
        for pitch in event.pitches:
            spot = (pitch.step, pitch.octave)
            if spot in held:
                pitch.alter = held[spot]
            elif (pitch.alter or 0) == key_alter(old, pitch.step):
                pitch.alter = key_alter(new, pitch.step)
            else:
                held[spot] = pitch.alter


def take_key_signatures(draft: ScoreSpec, second: ScoreSpec
                        ) -> tuple[ScoreSpec, list[dict[str, int]]]:
    """The draft spelled in the second draft's key signatures, system by system.

    For each system of the draft, the key signature the second draft has on
    the bars aligned with it (the commonest, if they differ) replaces the
    draft's, and the notes are spelled again from it (see :func:`_respell`).
    Returns the new draft and where its key changed: the system's first bar,
    the key read and the key taken.

    A system that keeps its own key keeps it in force too: when the system
    before it took another key, its first bar states its own again, since it
    would otherwise inherit the one taken and its notes, spelled in the key
    read, would print with accidentals they do not have.
    """
    score = draft.model_copy(deep=True)
    changes: list[dict[str, int]] = []
    for index, part in enumerate(score.parts):
        if index >= len(second.parts):
            break
        mine, theirs = part.measures, second.parts[index].measures
        partner = dict(align_bars([bar_content(measure) for measure in mine],
                                  [bar_content(measure) for measure in theirs]))
        read, other = _keys_in_effect(mine), _keys_in_effect(theirs)
        in_force: int | None = None     # at the end of the last system, as rewritten
        for system in _systems(mine):
            first = system[0]
            votes = Counter(other[partner[i]] for i in system if i in partner)
            taken = votes.most_common(1)[0][0] if votes else None
            if taken is None or all(read[i] == taken for i in system):
                if (in_force is not None and in_force != read[first]
                        and mine[first].key is None):
                    mine[first].key = KeySignatureSpec(fifths=read[first])
                in_force = read[system[-1]]
                continue
            for i in system:
                _respell(mine[i], read[i], taken)
                if mine[i].key is not None or i == first:
                    mine[i].key = KeySignatureSpec(fifths=taken)
            changes.append({"bar": mine[first].number, "read": read[first],
                            "taken": taken})
            in_force = taken
    return score, changes


def key_changes(score: ScoreSpec) -> list[dict[str, int]]:
    """Where the first part's key signature changes after its first bar, and to what.

    A part seldom changes key, and a recogniser restates the key signature it
    reads on every staff, so on a handwritten part a change here is more often
    a misread signature than a real one.
    """
    if not score.parts:
        return []
    changes: list[dict[str, int]] = []
    current: int | None = None
    for position, measure in enumerate(score.parts[0].measures):
        if measure.key is None:
            continue
        if position and current is not None and measure.key.fifths != current:
            changes.append({"bar": measure.number, "fifths": measure.key.fifths})
        current = measure.key.fifths
    return changes


__all__ = ["Comparison", "align_bars", "bar_accidentals", "bar_content", "bar_rests",
           "compare_drafts", "key_changes", "take_key_signatures"]
