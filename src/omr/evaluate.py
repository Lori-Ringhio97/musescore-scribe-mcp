"""How well the page reader reads a page, measured against a corrected score.

A transcription a musician has corrected is ground truth for the page it was
read from. Comparing the reader's output with it says how many of the notes the
reader found, how many of the heads it reported are notes, and how often its
pitch is a step out - which is what any change to the reader has to be measured
by, and what a copyist's hand or a scan's quality does to it.

The comparison is made staff by staff, each staff of the page aligned on its
own against the corrected part (a local alignment, Smith and Waterman's). That
makes it independent of where the part's systems break and of bars the reader
merged or split. A staff is looked for first after the one before it, because
music repeats itself - a reprise matches its first statement as well as its own
bars, and two staves aligned to one passage would leave the other uncounted -
and anywhere in the file only when it is not there, as after a written-out
repeat or a cut. Pitch is compared as the
written step - letter and octave - because that is what a head's position on
the staff says; an accidental is not on the head.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from ..score.mscore_file import ScoreFile, StaffInfo
    from .reader import PageReader

STEPS = "CDEFGAB"

#: Scores of the alignment: a step agreed, a step out, further out, a gap.
MATCH, NEAR, MISS, GAP = 2.0, -0.5, -1.5, -1.0
#: A staff whose best alignment scores less than this matched nothing real.
LEAST_SCORE = 6.0
#: A staff's alignment after the previous staff is kept if it scores at least
#: this share of its best alignment anywhere in the part.
IN_ORDER = 0.8


def step_index(pitch: str) -> int:
    """``"C5"`` → a number that rises one per diatonic step."""
    return int(pitch[-1]) * 7 + STEPS.index(pitch[0].upper())


def align(truth: list[int], read: list[int], *, start: int = 0
          ) -> tuple[list[tuple[int, int, int]], float]:
    """The best local alignment of ``read`` inside ``truth[start:]``.

    Returns ``(truth_index, read_index, steps_apart)`` for every aligned pair,
    in order, and the alignment's score.
    """
    if start:
        pairs, best = align(truth[start:], read)
        return [(note + start, head, apart) for note, head, apart in pairs], best
    n, m = len(truth), len(read)
    table = np.zeros((n + 1, m + 1))
    for i in range(n):
        for j in range(m):
            apart = abs(truth[i] - read[j])
            gain = MATCH if apart == 0 else NEAR if apart == 1 else MISS
            table[i + 1, j + 1] = max(0.0, table[i, j] + gain,
                                      table[i, j + 1] + GAP, table[i + 1, j] + GAP)
    # Of alignments within a note of the best, the earliest in the part: a
    # passage the part states twice matches both statements, and a stray mark
    # that happens to agree with a note before the second must not move it there.
    top = float(table.max())
    rows, _ = np.nonzero(table >= top - MATCH)
    earliest = int(rows.min())
    window = table[earliest:earliest + m + 1]          # that statement, all of it
    i, j = np.unravel_index(int(np.argmax(window)), window.shape)
    i += earliest
    best = float(table[i, j])
    pairs = []
    while i > 0 and j > 0 and table[i, j] > 0:
        apart = abs(truth[i - 1] - read[j - 1])
        gain = MATCH if apart == 0 else NEAR if apart == 1 else MISS
        if abs(table[i, j] - (table[i - 1, j - 1] + gain)) < 1e-9:
            pairs.append((int(i - 1), int(j - 1), apart))
            i, j = i - 1, j - 1
        elif abs(table[i, j] - (table[i - 1, j] + GAP)) < 1e-9:
            i -= 1
        else:
            j -= 1
    return pairs[::-1], best


@dataclass
class Evaluation:
    """What the reader got right on a page, against the corrected part."""

    notes: int = 0                  # notes in the corrected part
    read: int = 0                   # heads the reader reported
    found: int = 0                  # notes some head named at the right step
    right: int = 0                  # heads that named a note's step
    step_out: int = 0               # heads aligned to a note and one step off it
    staves: int = 0
    staves_matched: int = 0
    labels: list[tuple[int, int, int | None]] = field(default_factory=list)

    @property
    def recall(self) -> float:
        return self.found / self.notes if self.notes else 0.0

    @property
    def precision(self) -> float:
        return self.right / self.read if self.read else 0.0

    def as_dict(self) -> dict:
        return {"notes": self.notes, "read": self.read, "found": self.found,
                "recall": round(self.recall, 3), "precision": round(self.precision, 3),
                "step_out": self.step_out, "staves": self.staves,
                "staves_matched": self.staves_matched}


def evaluate(truth: list[str], staves: list[list[str]]) -> Evaluation:
    """Score the pitches read on each staff, in page order, against the part's notes.

    ``truth`` is the corrected part's written pitches in file order (``"E5"``);
    ``staves`` the pitches read on each staff, left to right. ``labels`` holds,
    for every head read, ``(staff, head, truth_index or None)`` - which note it
    was aligned to, if any - for learning from the page.
    """
    result = Evaluation(notes=len(truth), staves=len(staves))
    wanted = [step_index(pitch) for pitch in truth]
    found: set[int] = set()
    after = 0
    for number, pitches in enumerate(staves):
        read = [step_index(pitch) for pitch in pitches]
        result.read += len(read)
        if not read:
            continue
        pairs, score = align(wanted, read, start=after)
        anywhere, best = align(wanted, read)
        if score < IN_ORDER * best:
            pairs, score = anywhere, best          # the file is not in page order here
        if pairs:
            after = pairs[-1][0] + 1
        if score < LEAST_SCORE:
            result.labels += [(number, head, None) for head in range(len(read))]
            continue
        result.staves_matched += 1
        aligned = {head: (note, apart) for note, head, apart in pairs}
        for head in range(len(read)):
            note, apart = aligned.get(head, (None, None))
            result.labels.append((number, head, note))
            if apart == 0:
                result.right += 1
                found.add(note)           # type: ignore[arg-type]
            elif apart == 1:
                result.step_out += 1
    result.found = len(found)
    return result


def disagreements(evaluation: Evaluation, truth: list[str], notes: list[dict[str, Any]],
                  staves: list[list[str]], heads: list[list[dict[str, Any]]]
                  ) -> list[dict[str, Any]]:
    """Every head ``evaluation`` aligned to a note on another step, in file order.

    ``notes`` and ``heads`` say where each of ``truth`` and of ``staves`` is:
    the note's bar and beat, the head's page and place on it. ``steps`` is how
    far the head is from the note, up positive - what the page says against
    what the file says.
    """
    out = []
    for staff, head, note in evaluation.labels:
        if note is None:
            continue
        steps = step_index(staves[staff][head]) - step_index(truth[note])
        if steps:
            out.append({**notes[note], "read": staves[staff][head], "steps": steps,
                        **heads[staff][head]})
    return sorted(out, key=lambda item: (item["bar"], Fraction(item["beat"]), item["voice"]))


def file_notes(score_file: ScoreFile, info: StaffInfo
               ) -> tuple[list[str], list[dict[str, Any]]]:
    """One staff's written steps in file order (``"E5"``), and where each note is.

    One head per voice and onset - the first the file lists, as a chord's
    heads are one onset on the page - and no grace notes. Each place gives the bar (counted
    from 1), the beat (a fraction of a whole note from the bar's start), the
    voice, the written pitch with its accidental and the note's value.
    """
    element = score_file.staff_element(info.staff)
    seen: set[tuple] = set()
    truth: list[str] = []
    where: list[dict[str, Any]] = []
    for note in score_file.notes(element):
        key = (note.bar, str(note.at), note.voice)
        if note.small or key in seen:
            continue
        seen.add(key)
        written = note.written(info.chromatic)
        truth.append(f"{written[0]}{written[-1]}")
        where.append({"bar": note.bar, "beat": str(note.at), "voice": note.voice,
                      "written": written,
                      "value": note.chord.findtext("durationType")})
    return truth, where


@dataclass
class PageReading:
    """The heads read on every staff of one page, left to right."""

    page: int
    staves: list[list[str]]
    heads: list[list[dict[str, Any]]]       # where each head is, and how it looked


def read_page(page_reader: PageReader, number: int, *, clef: str, handwritten: bool,
              stems_only: bool = True, single_line: bool = True,
              read_dpi: int = 600) -> PageReading:
    """Read every staff of one page the way ``read_score_staff`` reads it.

    With ``handwritten`` the staff's candidate heads are read, each with
    whether it is hollow and, off the staff, how many ledger strokes were
    counted. ``stems_only`` keeps only heads a stem leaves.
    """
    staves: list[list[str]] = []
    heads_at: list[list[dict[str, Any]]] = []
    for index in range(len(page_reader.staves)):
        if handwritten:
            heads = [head for head in page_reader.handwritten(
                         index, clef=clef, left=0.0, right=1.0)
                     if head["stem"] or not stems_only]
            staves.append([head["pitch"] for head in heads])
            heads_at.append([
                {"page": number, "staff_index": index, "x": head["x"],
                 "hollow": head["hollow"],
                 **({"ledgers": head["ledgers"]} if "ledgers" in head else {})}
                for head in heads])
        else:
            onsets = [onset for onset in page_reader.read(
                          index, clef=clef, left=0.0, right=1.0,
                          dpi=read_dpi, single_line=single_line)
                      if onset.stem or not stems_only]
            staves.append([pitch for onset in onsets for pitch in onset.pitches])
            heads_at.append([{"page": number, "staff_index": index,
                              "x": round(onset.x, 5)}
                             for onset in onsets for _ in onset.pitches])
    return PageReading(page=number, staves=staves, heads=heads_at)



#: A bar line this close to a repeat sign, as a fraction of the page width,
#: is the sign's own line.
SAME_LINE = 0.003


#: A repeat sign is placed by this many of the nearest notes, voting.
VOTERS = 7
#: And placed only where this share of them agree, all within a staff of it.
AGREE = 0.6


def repeat_places(evaluation: Evaluation, notes: list[dict[str, Any]],
                  heads: list[list[dict[str, Any]]], places: list[tuple[int, int]],
                  signs: dict[tuple[int, int], list[dict[str, Any]]],
                  lines: dict[tuple[int, int], list[float]],
                  open_ends: dict[tuple[int, int], bool] | None = None,
                  first_bar: int | None = 1) -> list[dict[str, Any]]:
    """Every repeat sign seen on the page, with the bar of the file it stands at.

    ``places`` gives the page and staff index of each staff ``evaluation``
    read, in its order; ``signs`` and ``lines`` the repeat signs
    (``PageReader.repeat_signs``) and bar lines of each, and ``open_ends``
    the staves whose last bar runs to the end of the staff with no line.

    A sign is placed from the notes aligned to the file nearest it, by
    counting the bar lines between them: on its own staff or the next one, as
    an opening repeat often stands on a staff of long notes and rests that no
    note was aligned on. A copyist writes a run of silent bars as one bar
    holding a multi-bar rest, so notes that count to the sign without passing
    two or more bars of the file with no note in them are asked first. A note votes only where it agrees with another, a
    bar line or more away, about the bars between them - a passage the music
    states twice aligns notes to the wrong statement - and the nearest such
    notes have to agree. Where they do not, the sign is placed by counting
    every bar line from ``first_bar`` at the start of the first staff (the
    first page of a part starts at bar 1) and marked ``rough``: a bar line
    missed or a stem taken for one moves it, so it may be a few bars out.
    ``bar`` is the bar the sign opens (``start``) or closes (``end``),
    counted from 1 as ``notes`` counts; ``None`` where it cannot be placed.
    """
    open_ends = open_ends or {}
    anchors = sorted((staff, heads[staff][head]["x"], int(notes[note]["bar"]))
                     for staff, head, note in evaluation.labels if note is not None)
    staff_lines = [lines.get(place, []) for place in places]
    ends = [1 if open_ends.get(place) else 0 for place in places]

    def boundaries(first: tuple[int, float], last: tuple[int, float]) -> int:
        """The bar lines strictly between two places on the page, the first earlier."""
        (s1, x1), (s2, x2) = first, last
        if s1 == s2:
            return sum(1 for x in staff_lines[s1] if x1 + SAME_LINE < x < x2 - SAME_LINE)
        count = sum(1 for x in staff_lines[s1] if x > x1 + SAME_LINE) + ends[s1]
        count += sum(len(staff_lines[s]) + ends[s] for s in range(s1 + 1, s2))
        return count + sum(1 for x in staff_lines[s2] if x < x2 - SAME_LINE)

    trusted = []
    for index, anchor in enumerate(anchors):
        for other in anchors[index + 1:index + 1 + VOTERS] + anchors[max(0, index - VOTERS):index]:
            first, second = sorted((anchor, other))
            if second[0] - first[0] > 1:
                continue
            apart = boundaries(first[:2], second[:2])
            if apart >= 1 and second[2] - first[2] == apart:
                trusted.append(anchor)
                break

    def closes(anchor: tuple[int, float, int], staff: int, x: float) -> int:
        """The bar the line at ``(staff, x)`` closes, counted from ``anchor``."""
        anchor_staff, anchor_x, bar = anchor
        if (anchor_staff, anchor_x) < (staff, x):
            return bar + boundaries((anchor_staff, anchor_x), (staff, x))
        return bar - boundaries((staff, x), (anchor_staff, anchor_x)) - 1

    noted = {int(note["bar"]) for note in notes}

    def silent(bar: int) -> bool:
        """Whether a bar of the file is one of two or more with no note: a run a
        copyist may write as one bar holding a multi-bar rest."""
        return bar not in noted and (bar - 1 not in noted or bar + 1 not in noted)

    def across_rests(bar: int, closed: int) -> bool:
        """Whether counting from a note in ``bar`` to the line closing ``closed``
        passes a run of silent bars, which the page may count as one."""
        span = range(bar + 1, closed + 1) if bar <= closed else range(closed + 1, bar)
        return any(silent(number) for number in span)

    def agreed(votes: list[int]) -> int | None:
        if not votes:
            return None
        best = max(votes, key=lambda bar: (votes.count(bar), -votes.index(bar)))
        return best if votes.count(best) >= max(2, AGREE * len(votes)) else None

    out = []
    for staff, place in enumerate(places):
        for sign in signs.get(place, []):
            x = sign["x"]
            near = [(closes(anchor, staff, x), anchor[2]) for anchor in sorted(
                trusted, key=lambda a: (abs(a[0] - staff), abs(a[1] - x)))
                if abs(anchor[0] - staff) <= 1]
            # notes that count to the sign past no silent bars place it first:
            # a multi-bar rest is one bar on the page and many in the file
            clear = [bar for bar, at in near if not across_rests(at, bar)][:VOTERS]
            closed = agreed(clear) if len(clear) >= 2 else None
            if closed is None:
                closed = agreed([bar for bar, _ in near[:VOTERS]])
            rough = False
            if closed is None and first_bar is not None:
                closed = first_bar + boundaries((0, -1.0), (staff, x))
                rough = True
            bar = None if closed is None else closed + 1 if sign["side"] == "start" else closed
            out.append({**sign, "page": place[0], "staff_index": place[1], "bar": bar,
                        **({"rough": True} if rough else {})})
    return out
