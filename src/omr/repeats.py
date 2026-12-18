"""Repeat signs at a bar line: a printed repeat's dots, a copyist's wings.

An engraver prints a repeat as a bar line with two dots in the middle spaces
of the staff, on the side of the music that repeats: after the line to open a
repeat, before it to close one. A copyist may draw it otherwise, and that is
what a reader misses. The bar line is carried past the staff and both its ends
are bent away from it, like a ``[`` opening the passage and a ``]`` closing it;
the dots are small, offset, or left out. A reader who takes those *wings* for a
pencil bracket, or for the pointer of the tempo word that often stands above an
opening repeat, loses the repeat - and nothing in a transcription shows that a
repeat is missing, so no check of the file alone can find it.

Each bar line of a straightened staff crop is looked at for both:

* **wings** - a straight stroke leaving the line's top end upwards or its bottom
  end downwards, slanting 15 to 75 degrees from the upright towards one side,
  at least :data:`WING_LEAST` spaces long. It may start a little beside the
  line's end or after a gap, and the line may run on past the staff before it
  bends. A stem carried on past the staff stands upright, and a beam or a
  ledger line lies flat: neither is a wing.
* **dots** - small marks in the two middle spaces, within two spaces of the
  line on one side, one above the middle line and one below it.

Two long wings bent to one side make a sure repeat. Shorter wings, a wing and
a dot, or the two dots alone are reported as doubts (:data:`CONFIDENCE` says
why); one wing alone is reported only as a bent end of the line
(:data:`REPORTED`). What was seen comes back with a confidence: the finder does not
decide that the music repeats, and a slur ending at a bar line can look like a
wing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .barlines import ACCEPT, BarLine, grade_of, staff_line_pixels
from .staves import Staff

#: The slants a wing is looked for at, in degrees from the upright.
WING_ANGLES = np.arange(15.0, 76.0, 5.0)
#: And it turns at least this far from the bar line's own direction, in
#: degrees: a stem or a bar line carried on past the staff, leaning as it
#: leans inside it, is not bent.
WING_TURN = 20.0
#: A wing is a straight stroke at least this long, in spaces.
WING_LEAST = 1.0
#: And a sure one at least this long: a copyist's wing runs two spaces or
#: more, where the end of a slur, a pencil ring or a hooked sign beside a bar
#: line follows a straight ray for a space or so.
WING_SURE = 2.0
#: And it is followed this far at most, in spaces.
WING_REACH = 3.0
#: Paper a wing may skip and still be one stroke, in spaces.
WING_GAP = 0.2
#: A wing starts within this many spaces of the staff's outer line, past it.
WING_START = 1.0
#: And within this many spaces of the bar line's column.
WING_BESIDE = 0.4
#: A repeat's dots stand this far from the line at most, in spaces.
DOT_REACH = 2.2
#: A dot is at most this tall and wide, in spaces, and at least this large.
DOT_LARGEST = 0.6
DOT_LEAST = 0.02
#: And it is filled: at least this share of its box is ink. What is left of a
#: hollow head once the staff lines are taken out is arcs, which are not.
DOT_FILL = 0.45

#: How sure each combination is. Only two long wings were mostly repeats on
#: handwritten parts a musician corrected; a pair of marks in the middle spaces
#: never was there - a copyist's dots are too small or too far off to tell from
#: a staccato, a digit's end or what a hollow head leaves - so dots only add to
#: wings, and alone they are a doubt.
CONFIDENCE = {"two_wings": 0.9, "short_wings": 0.6, "wing_and_dot": 0.6, "two_dots": 0.6,
              "one_wing": 0.4}

SIDES = {"start": 1, "end": -1}

#: A sign at least this sure is reported at its bar line as a repeat. One wing
#: alone is not: on handwritten parts a musician corrected, a lone wing stood
#: at a real repeat about one time in thirteen, however long it was - it is
#: far more often the tail of the pen bending as the line ends, or a stroke of
#: an accidental beside it. It is reported as a bent end of the line instead,
#: a place to look at when the music suggests a repeat there.
REPORTED = CONFIDENCE["short_wings"]


@dataclass(frozen=True)
class RepeatSign:
    """A repeat sign seen at one bar line, on one side of it."""

    column: float                 # the bar line's column, in the crop's pixels
    side: str                     # "start": the music after it repeats; "end": before it
    confidence: float
    wings: tuple[str, ...] = ()   # "top", "bottom": the ends bent to this side
    dots: int = 0                 # dots in the middle spaces on this side
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self, to_fraction) -> dict[str, Any]:
        return {"x": round(to_fraction(self.column), 5), "side": self.side,
                "confidence": round(self.confidence, 2), "wings": list(self.wings),
                "dots": self.dots}


def staff_line_free(dark: np.ndarray, staff: Staff) -> np.ndarray:
    """The ink of a straightened crop with the five staff lines taken out."""
    return dark & ~staff_line_pixels(dark, staff.spacing, staff)


def wing(free: np.ndarray, staff: Staff, column: float, lean: float, end: str
         ) -> dict[str, Any] | None:
    """The slanting stroke leaving one end of a bar line, if there is one.

    ``end`` is ``"top"`` or ``"bottom"``; ``column`` and ``lean`` (columns per
    row) place the line. Straight rays are cast from points just past the
    staff's outer line, beside the line's column, outwards at every slant of
    :data:`WING_ANGLES` to either side; a ray followed along ink for
    :data:`WING_LEAST` spaces or more is a wing. Returns the side it bends to
    (``"start"`` to the right, ``"end"`` to the left), its length in spaces and
    its slant in degrees, for the longest one found.
    """
    spacing = staff.spacing
    height, width = free.shape
    middle = staff.top + 2 * spacing
    edge = staff.top if end == "top" else staff.top + 4 * spacing
    outward = -1 if end == "top" else 1
    # a pixel of tolerance either way: a pen stroke one pixel wide at a slant
    # the ray does not quite match still counts as followed
    ink = free.copy()
    ink[:, 1:] |= free[:, :-1]
    ink[:, :-1] |= free[:, 1:]
    step = max(1, int(round(0.08 * spacing)))
    rows = edge + outward * np.arange(0.0, WING_START * spacing + 1, step)
    starts_r: list[float] = []
    starts_c: list[float] = []
    beside = WING_BESIDE * spacing
    for row in rows:
        centre = column + lean * (row - middle)
        for offset in np.arange(-beside, beside + 1, step):
            starts_r.append(row)
            starts_c.append(centre + offset)
    r0 = np.array(starts_r)[:, None, None]
    c0 = np.array(starts_c)[:, None, None]
    reach = int(round(WING_REACH * spacing))
    t = np.arange(reach + 1, dtype=float)[None, None, :]
    gap = max(1, int(round(WING_GAP * spacing)))
    # the direction the line itself runs on in, past this end, in degrees
    # towards the right of the upright
    onward = float(np.degrees(np.arctan(lean * outward)))
    best: dict[str, Any] | None = None
    for side, sign in SIDES.items():
        turned = np.abs(sign * WING_ANGLES - onward) >= WING_TURN
        angles = np.radians(WING_ANGLES)[None, :, None]
        r = np.round(r0 + outward * np.cos(angles) * t).astype(int)
        c = np.round(c0 + sign * np.sin(angles) * t).astype(int)
        inside = (r >= 0) & (r < height) & (c >= 0) & (c < width)
        hit = np.where(inside, ink[r.clip(0, height - 1), c.clip(0, width - 1)], False)
        # the run along each ray: it must start on ink, and it ends at the
        # first stretch of paper longer than the gap
        padded = np.concatenate([hit, np.zeros((*hit.shape[:2], gap + 1), bool)], axis=2)
        window = np.lib.stride_tricks.sliding_window_view(padded, gap + 1, axis=2)
        near_ink = window.any(axis=3)[:, :, :hit.shape[2]]
        stops = np.argmin(np.concatenate(
            [near_ink, np.zeros((*hit.shape[:2], 1), bool)], axis=2), axis=2)
        started = hit[:, :, :gap + 1].any(axis=2)
        # the run's length is up to its last inked sample before the stop
        last = np.where(hit & (np.arange(hit.shape[2])[None, None, :] < stops[:, :, None]),
                        np.arange(hit.shape[2])[None, None, :], -1).max(axis=2)
        length = np.where(started & turned[None, :], last, 0) / spacing
        start, angle = np.unravel_index(int(np.argmax(length)), length.shape)
        found = float(length[start, angle])
        if found >= WING_LEAST and (best is None or found > best["length"]):
            best = {"side": side, "length": round(found, 2),
                    "slant": float(WING_ANGLES[angle]),
                    "from": (float(starts_r[start]), float(starts_c[start]))}
    return best


def dots(free: np.ndarray, staff: Staff, column: float, lean: float, side: str
         ) -> list[tuple[float, float]]:
    """The small marks in the two middle spaces on one side of a bar line.

    Returns their centres (row, column). A mark that runs out of the window
    looked in - a head, a digit, a stem - is not a dot.
    """
    from .handwriting import _components

    spacing = staff.spacing
    height, width = free.shape
    sign = SIDES[side]
    middle = staff.top + 2 * spacing
    first_row = int(max(0, round(staff.top + 0.6 * spacing)))
    last_row = int(min(height, round(staff.top + 3.4 * spacing)))
    near, far = 0.25 * spacing, DOT_REACH * spacing
    margin = int(round(0.4 * spacing))
    centre = column
    low = int(max(0, round(centre - far - margin if sign < 0 else centre + near - margin)))
    high = int(min(width, round(centre - near + margin if sign < 0 else centre + far + margin)))
    if high <= low or last_row <= first_row:
        return []
    window = free[first_row:last_row, low:high]
    found: list[tuple[float, float]] = []
    for rows, columns in _components(window):
        tall = (rows.max() - rows.min() + 1) / spacing
        wide = (columns.max() - columns.min() + 1) / spacing
        if tall > DOT_LARGEST or wide > DOT_LARGEST or rows.size < DOT_LEAST * spacing ** 2:
            continue
        if rows.size < DOT_FILL * tall * wide * spacing ** 2:
            continue                       # an arc, not a dot
        if rows.min() == 0 or rows.max() == window.shape[0] - 1 \
                or columns.min() == 0 or columns.max() == window.shape[1] - 1:
            continue                       # runs on past the window
        row = first_row + float(rows.mean())
        col = low + float(columns.mean())
        away = (col - (column + lean * (row - middle))) * sign
        if not near <= away <= far:
            continue
        if not staff.top + 0.9 * spacing <= row <= staff.top + 3.1 * spacing:
            continue
        found.append((row, col))
    return found


def _paired(marks: list[tuple[float, float]], staff: Staff) -> bool:
    """One dot above the middle line and one below it, roughly one over the other."""
    middle = staff.top + 2 * staff.spacing
    above = [m for m in marks if m[0] < middle]
    below = [m for m in marks if m[0] > middle]
    return any(abs(a[1] - b[1]) <= 0.7 * staff.spacing for a in above for b in below)


def signs_at(free: np.ndarray, staff: Staff, column: float, lean: float = 0.0
             ) -> list[RepeatSign]:
    """The repeat signs at one bar line: at most one opening and one closing."""
    ends = {end: wing(free, staff, column, lean, end) for end in ("top", "bottom")}
    out = []
    for side in SIDES:
        bent = tuple(end for end, found in ends.items() if found and found["side"] == side)
        marks = dots(free, staff, column, lean, side)
        paired = _paired(marks, staff)
        count = 2 if paired else min(1, len(marks))
        long = [end for end in bent if (ends[end] or {}).get("length", 0.0) >= WING_SURE]
        if len(long) == 2:
            confidence = CONFIDENCE["two_wings"] + (0.05 if count else 0.0)
        elif len(bent) == 2:
            confidence = CONFIDENCE["short_wings"]
        elif bent and count:
            confidence = CONFIDENCE["wing_and_dot"]
        elif paired:
            confidence = CONFIDENCE["two_dots"]
        elif bent:
            confidence = CONFIDENCE["one_wing"]
        else:
            continue
        evidence: dict[str, Any] = {end: ends[end] for end in bent}
        if marks:
            evidence["dots"] = [(round(r, 1), round(c, 1)) for r, c in marks]
        out.append(RepeatSign(column=column, side=side, confidence=confidence,
                              wings=bent, dots=count, evidence=evidence))
    return out


def forgiven_grade(line: BarLine) -> float:
    """A stroke's grade as a bar line once ink attached at its ends is forgiven.

    The bar-line finder marks a stroke down when something rises beside its
    ends, as a head or a flag does at a stem's end; a wing rises there too, so
    a winged repeat is graded as a stem. Every other test still counts.
    """
    impacts = line.impacts
    graded = {name: value for name, value in impacts.items()
              if name not in ("cover", "ends", "free_ends")}
    graded["spans"] = impacts.get("cover", 0.0) * impacts.get("ends", 0.0)
    return grade_of(graded)


def bar_like(line: BarLine) -> bool:
    """Whether a stroke passes as a bar line once its ends are forgiven."""
    return forgiven_grade(line) >= ACCEPT


#: An opening repeat has music after it: one this close to the end of the
#: staff lines, in spaces, is the edge of the paper or a system's last line.
OPENS_BEFORE_END = 2.0


def find_signs(free: np.ndarray, staff: Staff, lines: list[BarLine], *,
               end: float | None = None) -> list[RepeatSign]:
    """The repeat signs at the bar lines of a straightened staff crop, left to right.

    ``lines`` is everything :func:`src.omr.barlines.find` returned, whatever
    its grade: a winged line may have been graded down for its wings.
    ``end`` is the last column of the staff lines; an opening repeat is not
    looked for at a line that close to it.
    """
    out: list[RepeatSign] = []
    for line in lines:
        if line.grade < ACCEPT and not bar_like(line):
            continue
        for sign in signs_at(free, staff, line.column, line.lean):
            if sign.side == "start" and end is not None \
                    and line.column > end - OPENS_BEFORE_END * staff.spacing:
                continue
            out.append(sign)
    return out
