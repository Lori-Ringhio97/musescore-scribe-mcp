"""Find where a passage and its restatement disagree about a note.

:mod:`~src.score.desks` and :mod:`~src.score.figures` compare marks and are
blind to pitch on purpose. :mod:`~src.score.harmony` compares pitch, but only
where two spellings of one letter sound at once - so a wrong note that spells a
letter nobody else is playing is invisible to it, and that is a large class.

A piece states its music more than once. Where it does, the two statements are
the same notes: an orchestrator re-scores a reprise - a part drops out, a flute
gets its run back, the ending is different - but the tune is the tune. So a bar
and its restatement are two readings of the same thing, and where they disagree
one of them is a misreading. That catches the plain wrong note, the one nothing
else can see, and it catches it in whichever of the two statements was read
carelessly.

Finding the restatement is the whole problem, and rhythm is what finds it. Two
bars belong to the same passage when most of the orchestra plays the same
rhythm in both; a run of such bars is a reprise. Pitch is then compared only in
the parts whose rhythm actually matches, because a part that was re-scored is
not evidence about anything.

Most of what it reports is a real error: a note a step out in one of the two
statements, in either of them. Where the notes agree, the marks on them are
compared as well, and an accent or staccato in one statement only is listed
apart, as a mark difference. Some is a place where the page really does
differ, which is why this reports a disagreement and not a defect.

The limits:

* **a passage restated must not overlap itself.** An accompaniment figure
  repeated bar after bar matches its own neighbour in every part, and the one
  line moving above it then reads as a disagreement in every bar. Requiring the
  gap to be at least as long as the passage throws all of that out.
* **a sequence is not a reprise.** A figure restated a fourth higher has the
  same rhythm and none of the same notes. What tells the two apart is not
  length - a sequence can run for eight bars - but how much agrees: a reprise
  is the same notes with a few disagreements, a sequence is different notes
  everywhere. ``LEAST_PITCH_AGREEMENT`` is that line, and it keeps a
  sequence's many disagreements out of the report.
* **silence is not agreement.** Two thirds of an orchestra rests through most
  passages, and a resting part matches a resting part perfectly. Counting those
  inflates the agreement of any two bars whose accompaniment happens to share a
  rhythm, so that a passage and an unrelated one a few bars later come back as
  a restatement. Only the parts that actually play are counted.
* **it says which bars disagree, not which one is wrong.** That is a question
  about the page.

A restatement can also be **transposed**: a song that modulates for its last
chorus, a section stated again a semitone lower. Its notes all differ from the
first statement's, by one interval, so it is still two readings of one thing,
and in a part it can be the only second reading there is. So the bars are
compared under the interval most of them agree on, counted in letters and in
semitones both: a diatonic sequence keeps its letters and changes its
semitones, and is still dropped, while a passage moved bodily by one interval
is a restatement, and a note that does not move with the rest is the
disagreement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction

from ..models import MeasureSpec, PartSpec, ScoreSpec

# Shorter than this is not a reprise. Nearly every accompaniment bar in a piece
# shares its rhythm with nearly every other, so two or three matching bars say
# nothing; four consecutive ones, across the whole orchestra, is a passage.
LEAST_RUN = 4

# How much of the orchestra has to play the same rhythm in both bars. A reprise
# is re-scored, so demanding all of it finds nothing; a little under two
# thirds is enough.
LEAST_AGREEMENT = 0.6

# And how much of it has to play the same *notes* before the passage counts as
# a restatement rather than a sequence. A reprise disagrees in a handful of
# places; a sequence disagrees everywhere, because it is the same figure at a
# different pitch. A true reprise agrees in nearly all of its part-bars and a
# sequence in well under half of them; the line sits between.
LEAST_PITCH_AGREEMENT = 0.8


def rhythm(measure: MeasureSpec) -> tuple:
    """The bar's rhythm, with no pitch in it."""
    return tuple(
        (event.kind if event.kind != "unpitched" else "note",
         event.offset,
         event.duration,
         event.notated_duration,
         event.dots,
         bool(event.grace),
         event.voice,
         event.tuplet.actual_notes if event.tuplet else 0)
        for event in measure.events
    )


def voicing(measure: MeasureSpec) -> tuple:
    """The bar's pitches, in order, with no rhythm in it."""
    return tuple(
        tuple((pitch.step, pitch.alter, pitch.octave) for pitch in event.pitches)
        for event in measure.events
    )


def marking(measure: MeasureSpec) -> tuple:
    """Each event's articulations, ornaments and fermata, in order."""
    return tuple(
        frozenset([*event.articulations, *event.technical, *event.ornaments,
                   *([f"fermata:{event.fermata}"] if event.fermata else [])])
        for event in measure.events
    )


_LETTERS = "CDEFGAB"
_SEMITONES = (0, 2, 4, 5, 7, 9, 11)

#: A shift of nothing: the passage restated at its own pitch.
UNMOVED = (0, 0)


def _place(pitch: tuple) -> tuple[int, int]:
    """A spelled pitch as (letters from C0, semitones from C0)."""
    step, alter, octave = pitch
    index = _LETTERS.index(step)
    return octave * 7 + index, octave * 12 + _SEMITONES[index] + int(alter)


def shift(one: tuple | None, other: tuple | None) -> tuple[int, int] | None:
    """The one interval that takes every note of ``one`` to ``other``.

    In letters and in semitones; ``None`` when there is no single interval -
    a chord with a note more, or a note that moves differently from the rest.
    """
    if not one or not other or len(one) != len(other):
        return None
    found: tuple[int, int] | None = None
    for first, second in zip(one, other, strict=True):
        if len(first) != len(second):
            return None
        for a, b in zip(sorted(first, key=_place), sorted(second, key=_place), strict=True):
            (letters_a, semis_a), (letters_b, semis_b) = _place(a), _place(b)
            moved = (letters_b - letters_a, semis_b - semis_a)
            if found is None:
                found = moved
            elif moved != found:
                return None
    return found


_NAMES = {0: "unison", 1: "second", 2: "third", 3: "fourth", 4: "fifth",
          5: "sixth", 6: "seventh"}


def describe(moved: tuple[int, int]) -> str:
    """``(-1, -1)`` as "a minor second down", for a reader."""
    letters, semis = moved
    if moved == UNMOVED:
        return "at its own pitch"
    way = "up" if (letters, semis) > (0, 0) else "down"
    letters, semis = abs(letters), abs(semis)
    octaves, letters = divmod(letters, 7)
    semis -= 12 * octaves
    perfect = letters in (0, 3, 4)
    natural = _SEMITONES[letters]
    if perfect:
        quality = {0: "perfect", 1: "augmented", -1: "diminished"}.get(semis - natural, "altered")
    else:
        quality = {0: "major", -1: "minor", 1: "augmented", -2: "diminished"}.get(
            semis - natural, "altered")
    name = f"{quality} {_NAMES[letters]}"
    if octaves:
        name += f" and {octaves} octave{'s' if octaves > 1 else ''}"
    return f"a {name} {way}"


def sounds(measure: MeasureSpec) -> bool:
    """Whether the part plays anything at all in this bar."""
    return any(event.kind != "rest" and event.pitches for event in measure.events)


@dataclass
class Reprise:
    """A passage and the place the score states it again."""

    first: int
    second: int
    length: int
    agreement: float = 0.0
    differences: list[dict] = field(default_factory=list)
    moved: tuple[int, int] = UNMOVED
    #: notes the two statements play alike but mark differently: an accent or
    #: staccato read in one statement and missed in the other
    mark_differences: list[dict] = field(default_factory=list)


def _by_number(part: PartSpec) -> dict[int, MeasureSpec]:
    return {measure.number: measure for measure in part.measures}


def _agreement(rhythms: dict[str, dict[int, tuple]], a: int, b: int) -> float:
    """How much of the orchestra plays the same rhythm in both bars."""
    shared = [part_id for part_id, bars in rhythms.items() if a in bars and b in bars]
    if not shared:
        return 0.0
    alike = sum(1 for part_id in shared if rhythms[part_id][a] == rhythms[part_id][b])
    return alike / len(shared)


def reprises(score: ScoreSpec, *, least_run: int = LEAST_RUN,
             least_agreement: float = LEAST_AGREEMENT,
             least_pitch_agreement: float = LEAST_PITCH_AGREEMENT
             ) -> list[Reprise]:
    """Every passage the score states twice, and where the two disagree."""
    rhythms: dict[str, dict[int, tuple]] = {}
    voicings: dict[str, dict[int, tuple]] = {}
    markings: dict[str, dict[int, tuple]] = {}
    sounding: dict[str, dict[int, bool]] = {}
    names: dict[str, str] = {}
    numbers: list[int] = []
    for part in score.parts:
        names[part.id] = part.name
        rhythms[part.id] = {}
        voicings[part.id] = {}
        markings[part.id] = {}
        sounding[part.id] = {}
        for number, measure in _by_number(part).items():
            rhythms[part.id][number] = rhythm(measure)
            voicings[part.id][number] = voicing(measure)
            markings[part.id][number] = marking(measure)
            sounding[part.id][number] = sounds(measure)
            if number not in numbers:
                numbers.append(number)
    numbers.sort()

    paired = {(a, b) for index, a in enumerate(numbers) for b in numbers[index + 1:]
              if _agreement(rhythms, a, b) >= least_agreement}

    found: list[Reprise] = []
    for a, b in sorted(paired):
        if (a - 1, b - 1) in paired:      # keep only where a run starts
            continue
        length = 0
        while (a + length, b + length) in paired:
            length += 1
        if length < least_run or b - a < length:
            # A passage compared with a shifted copy of itself is an ostinato or
            # a sequence, not a restatement. A real reprise does not overlap the
            # music it repeats.
            continue
        compared: list[tuple[str, int, int, tuple[int, int] | None]] = []
        for step in range(length):
            for part_id in rhythms:
                one, other = a + step, b + step
                if rhythms[part_id].get(one) != rhythms[part_id].get(other):
                    continue                # this part was re-scored: no evidence
                if not sounding[part_id].get(one):
                    continue                # silence agrees with silence about nothing
                compared.append((part_id, one, other,
                                 shift(voicings[part_id].get(one),
                                       voicings[part_id].get(other))))
        if not compared:
            continue
        # the interval most of the bars move by; at its own pitch on a tie
        counts: dict[tuple[int, int], int] = {}
        for *_where, moved in compared:
            if moved is not None:
                counts[moved] = counts.get(moved, 0) + 1
        moved = max(counts, key=lambda key: (counts[key], key == UNMOVED), default=UNMOVED)
        entry = Reprise(first=a, second=b, length=length, moved=moved)
        for part_id, one, other, part_moved in compared:
            if part_moved == moved:
                entry.mark_differences.extend(_mark_differences(
                    part_id, names[part_id], one, other,
                    markings[part_id].get(one), markings[part_id].get(other),
                    _by_number_of(score, part_id, one)))
                continue
            difference = {
                "part_id": part_id,
                "part_name": names[part_id],
                "measure_number": one,
                "restated_at": other,
                "pitches": _text(voicings[part_id].get(one)),
                "restated_pitches": _text(voicings[part_id].get(other)),
            }
            if moved != UNMOVED:
                difference["expected_pitches"] = _text(
                    _moved(voicings[part_id].get(one), moved))
            entry.differences.append(difference)
        if not entry.differences and not entry.mark_differences:
            continue
        agreement = 1 - len(entry.differences) / len(compared)
        if agreement < least_pitch_agreement:
            continue                        # a sequence, not a restatement
        entry.agreement = agreement
        found.append(entry)
    return found


def _by_number_of(score: ScoreSpec, part_id: str, number: int) -> MeasureSpec | None:
    part = next((part for part in score.parts if part.id == part_id), None)
    return _by_number(part).get(number) if part is not None else None


def _mark_differences(part_id: str, name: str, one: int, other: int,
                      first: tuple | None, second: tuple | None,
                      measure: MeasureSpec | None) -> list[dict]:
    """The notes of two agreeing bars whose marks differ, one entry each."""
    if not first or not second or measure is None or len(first) != len(second):
        return []
    out = []
    for event, mine, theirs in zip(measure.events, first, second, strict=True):
        if mine != theirs and event.kind != "rest":
            out.append({"part_id": part_id, "part_name": name,
                        "measure_number": one, "restated_at": other,
                        "offset": str(Fraction(event.offset)),
                        "marks": sorted(mine), "restated_marks": sorted(theirs)})
    return out


def _moved(value: tuple | None, moved: tuple[int, int]) -> tuple | None:
    """``value`` with every pitch moved by ``moved``, spelled by its letter."""
    if not value:
        return value
    out = []
    for pitches in value:
        chord = []
        for pitch in pitches:
            letters, semis = _place(pitch)
            letters += moved[0]
            semis += moved[1]
            octave, index = divmod(letters, 7)
            alter = semis - (octave * 12 + _SEMITONES[index])
            chord.append((_LETTERS[index], alter, octave))
        out.append(tuple(chord))
    return tuple(out)


def _text(value: tuple | None) -> str:
    if not value:
        return ""
    out = []
    for pitches in value:
        if not pitches:
            out.append("r")
            continue
        out.append(".".join(f"{step}{_alter(alter)}{octave}"
                            for step, alter, octave in pitches))
    return " ".join(out)


def _alter(alter: int) -> str:
    if alter > 0:
        return "#" * alter
    if alter < 0:
        return "b" * -alter
    return ""


def report(score: ScoreSpec, *, least_run: int = LEAST_RUN,
           least_agreement: float = LEAST_AGREEMENT,
           least_pitch_agreement: float = LEAST_PITCH_AGREEMENT) -> dict:
    """A summary a caller can print or hand back over the wire."""
    found = reprises(score, least_run=least_run, least_agreement=least_agreement,
                     least_pitch_agreement=least_pitch_agreement)
    return {
        "least_run": least_run,
        "least_agreement": least_agreement,
        "least_pitch_agreement": least_pitch_agreement,
        "reprises": len(found),
        "passages": [{"first_measure": entry.first,
                      "restated_at": entry.second,
                      "measures": entry.length,
                      "agreement": round(entry.agreement, 3),
                      **({"transposed": describe(entry.moved),
                          "transposed_semitones": entry.moved[1]}
                         if entry.moved != UNMOVED else {}),
                      "differences": entry.differences,
                      **({"mark_differences": entry.mark_differences}
                         if entry.mark_differences else {})}
                     for entry in found],
        "differences": sum(len(entry.differences) for entry in found),
        "mark_differences": sum(len(entry.mark_differences) for entry in found),
    }
