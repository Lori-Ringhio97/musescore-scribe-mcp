"""Bar lines on one staff, found on the straightened staff and graded.

A part prints one staff per system, so its bar lines are short: they run from
the top line to the bottom line of that staff and no further, and every stem
of a note on or near the staff runs most of that height too. What tells them
apart is documented by the readers that do this well - Audiveris's staff
projector and bar retriever, MuseScore 3's reader, Moonlight's bar-line filter
- and is written here from those descriptions, not from their code:

* **Ink between the outer lines.** Counted on the straightened staff, and
  along the stroke's own lean: a copyist's bar line leans up to about eight
  degrees, and counted down one column it covers half the staff.
* **Narrow, and alone.** At most a space and a half wide, with paper on both
  sides of it once the staff lines are taken out: a beam, a head or a slur
  beside a vertical stroke makes it a stem.
* **Ends on the outer lines.** It starts near the top line and ends near the
  bottom one, and reaches no further than a little beyond either - unless it
  runs on into the next staff, which is what a score's bar lines do.
* **Nothing attached at the ends.** A head sits at one end of a stem; a bar
  line has paper there.

Two strokes closer than three quarters of a space are one double or final bar
line, and are graded as one: each would otherwise find the other beside it and
fail the test of standing alone.

Each line comes back with what it scored on each test (its *impacts*) and a
grade, so a doubtful line says why.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

import numpy as np

from .binarize import ink_mask
from .handwriting import thick_ink
from .runs import run_lengths
from .staves import Staff

#: The share of the staff's height a bar line's ink covers, at least.
COVER = 0.75
#: A line accepted on its grade alone: below this it is a candidate only.
ACCEPT = 0.5
#: An impact below this is a test failed outright, not a weak pass.
FAIL = 0.3
#: The leans tried, in columns per row: about eight degrees either way.
SHEARS = np.linspace(-0.15, 0.15, 31)
#: Two strokes this close, in spaces, are one double bar line.
PAIR = 0.75


@dataclass(frozen=True)
class BarLine:
    column: float
    width: float
    kind: str                     # "single", "double" or "heavy"
    grade: float
    impacts: dict[str, float] = field(default_factory=dict)
    lean: float = 0.0             # columns per row
    joined: bool = False          # runs on into the next staff
    opens: bool = False           # stands before the system's first note: closes no bar

    def as_dict(self, to_fraction) -> dict:
        out = {"x": round(to_fraction(self.column), 5), "kind": self.kind,
               "grade": round(self.grade, 2),
               "impacts": {name: round(value, 2) for name, value in self.impacts.items()}}
        if self.joined:
            out["joined"] = True
        if self.opens:
            out["opens"] = True
        return out


def grade_of(impacts: dict[str, float]) -> float:
    """The geometric mean of the impacts, cut down by any outright failure.

    A mean alone lets one test failed badly hide among five passed well: a
    stem with a head at its end is narrow, inked across the staff and ends on
    the outer lines, and only its attached head says it is not a bar line. So
    the weakest impact, below :data:`FAIL`, scales the grade down with it.
    """
    values = np.array(list(impacts.values()), dtype=float) + 1e-6
    mean = float(np.exp(np.log(values).mean()))
    weakest = float(values.min())
    return mean * min(1.0, weakest / FAIL)


def staff_line_pixels(dark: np.ndarray, spacing: float, staff: Staff | None = None
                      ) -> np.ndarray:
    """The ink that belongs to staff lines: thin down the page, long across it.

    Given the staff of a straightened crop, everything thin that lies on one
    of its five rows is line as well: where a line steps down a pixel, the
    piece on either side of the step is too short to count as long, and left
    in it reads as something attached to whatever crosses the line there.
    """
    thin = run_lengths(dark, axis=0) <= 0.4 * spacing
    lines = thin & (run_lengths(dark, axis=1) >= 1.5 * spacing)
    if staff is not None:
        height = dark.shape[0]
        near = np.zeros(height, dtype=bool)
        half = max(2, int(round(0.15 * spacing)))
        for k in range(5):
            row = int(round(staff.top + k * spacing))
            near[max(0, row - half):min(height, row + half + 1)] = True
        lines |= thin & near[:, None]
    return lines


def sheared_cover(dark: np.ndarray, top: int, bottom: int
                  ) -> tuple[np.ndarray, np.ndarray]:
    """For every column, the best share of the band inked along any lean, and that lean.

    The band is widened by a pixel each way, so a stroke one pixel off its
    straight line still counts as one stroke.
    """
    band = dark[top:bottom + 1]
    height, width = band.shape
    widened = band.copy()
    widened[:, 1:] |= band[:, :-1]
    widened[:, :-1] |= band[:, 1:]
    rows = np.arange(height) - (height - 1) / 2
    columns = np.arange(width)
    best = np.zeros(width)
    lean = np.zeros(width)
    # the smallest lean first: a straight line covers its column as fully at
    # a slight lean as at none, and the lean it is given is followed beyond
    # the staff, where a wrong one walks off the line
    for shear in sorted(SHEARS, key=abs):
        shifted = columns[None, :] + np.round(shear * rows).astype(int)[:, None]
        inside = (shifted >= 0) & (shifted < width)
        hit = np.where(inside, widened[np.arange(height)[:, None],
                                       shifted.clip(0, width - 1)], False)
        cover = hit.mean(axis=0)
        better = cover > best + 1e-9
        best[better] = cover[better]
        lean[better] = shear
    return best, lean


@dataclass
class _Stroke:
    left: int
    right: int
    lean: float
    cover: float
    start: int
    end: int
    joined_top: bool
    joined_bottom: bool

    @property
    def wide(self) -> int:
        return self.right - self.left + 1


def _trace(dark: np.ndarray, column: float, lean: float, middle: float, gap: int
           ) -> tuple[int, int]:
    """The rows a leaning stroke runs between, from the middle out, bridging short gaps."""
    height, width = dark.shape

    def inked(row: int) -> bool:
        x = int(round(column + lean * (row - middle)))
        return bool(dark[row, max(0, x - 1):min(width, x + 2)].any())

    def walk(row: int, step: int) -> int:
        last = row
        while 0 <= row < height:
            if inked(row):
                last = row
                row += step
                continue
            ahead = [row + step * k for k in range(1, gap + 1) if 0 <= row + step * k < height]
            if any(inked(r) for r in ahead):
                row += step
                continue
            break
        return last

    centre = int(round(middle))
    return walk(centre, -1), walk(centre, 1)


#: The clef takes this many spaces from where the staff lines begin, at least.
CLEF = 2.5


def staff_start(dark: np.ndarray, staff: Staff) -> int:
    """The first column where the staff's lines are printed, on a straightened crop.

    At least three of the five lines inked, over a space's run of columns: a
    clef or a brace crossing the lines does not start a staff by itself.
    """
    height, width = dark.shape
    rows = [int(round(staff.top + k * staff.spacing)) for k in range(5)]
    inked = np.zeros(width, dtype=int)
    for row in rows:
        if 0 <= row < height:
            inked += dark[max(0, row - 1):row + 2].any(axis=0)
    run = max(2, int(round(staff.spacing)))
    steady = np.convolve((inked >= 3).astype(int), np.ones(run, dtype=int), "valid") >= 0.9 * run
    found = np.flatnonzero(steady)
    return int(found[0]) if found.size else 0


def staff_end(dark: np.ndarray, staff: Staff) -> int:
    """The last column where the staff's lines are printed, on a straightened crop."""
    flipped = staff_start(dark[:, ::-1], staff)
    return dark.shape[1] - 1 - flipped


def header_start(dark: np.ndarray, staff: Staff) -> float:
    """The first column a bar line may stand in: past the clef at the staff's start."""
    return staff_start(dark, staff) + CLEF * staff.spacing


#: The header's items - clef, key signature, time signature - stand closer
#: than this to each other, in spaces; the first note stands further off.
HEADER_GAP = 1.0
#: And the header is never longer than this, in spaces: seven sharps and a
#: time signature after a clef.
HEADER_LONGEST = 12.0


def header_end(dark: np.ndarray, staff: Staff) -> float:
    """Where the clef, key and time signature at the start of a staff end.

    Their strokes are as tall as a bar line - a time signature's two digits
    cover the staff from top to bottom - and none of them closes a bar. They
    are told from the music by the gap after them (after Audiveris's header
    builder): the items of a header stand close together, the first note
    further off. The walk stops at a stroke that is a bar line, so a system
    with no key and its first note close to the clef cannot swallow a bar.
    """
    spacing = staff.spacing
    height, width = dark.shape
    begin = staff_start(dark, staff)
    free = dark & ~staff_line_pixels(dark, spacing, staff)
    rows = slice(max(0, int(staff.top - spacing)), min(height, int(staff.top + 5 * spacing) + 1))
    inked = free[rows].sum(axis=0) > 1
    band = dark[max(0, int(round(staff.top))):int(round(staff.top + 4 * spacing)) + 1]
    tall = band.mean(axis=0) >= COVER
    end = begin + CLEF * spacing
    limit = min(width, int(begin + HEADER_LONGEST * spacing))
    column = int(end)
    while column < limit:
        ahead = np.flatnonzero(inked[column:limit])
        if ahead.size == 0 or ahead[0] >= HEADER_GAP * spacing:
            break
        first = column + int(ahead[0])
        stop = first
        while stop < limit and inked[stop]:
            stop += 1
        if stop - first <= 0.4 * spacing and tall[first:stop].any():
            break                 # a bar line: the music has begun
        end = column = stop
    return float(end)


def find(pixels: np.ndarray, staff: Staff, *, dark: np.ndarray | None = None,
         start: float = 0.0, joins: Callable[[float, str, float], bool] | None = None
         ) -> list[BarLine]:
    """The bar lines of a straightened staff crop, left to right.

    ``start`` is the first column a bar line may stand in: past the clef,
    whose strokes are as tall as a bar line. ``joins(column, "up" | "down")``
    (with the stroke's lean, in columns per row) says whether a stroke that
    runs out of the crop at that column goes on to
    the neighbouring staff, which a score's bar lines do; without it nothing
    joins, which is right for a part - and a copyist's stem with its flag runs
    out of the crop as readily as a bar line does.
    """
    spacing = staff.spacing
    dark = ink_mask(pixels, spacing) if dark is None else dark
    height, width = dark.shape
    top = int(round(staff.top))
    bottom = int(round(staff.top + 4 * spacing))
    if top < 0 or bottom >= height:
        return []
    middle = (top + bottom) / 2
    cover, lean = sheared_cover(dark, top, bottom)
    candidates = np.flatnonzero((cover >= COVER) & (np.arange(width) >= start))
    if candidates.size == 0:
        return []
    groups: list[list[int]] = [[int(candidates[0])]]
    for column in candidates[1:]:
        if column - groups[-1][-1] <= 1:
            groups[-1].append(int(column))
        else:
            groups.append([int(column)])

    gap = max(1, int(round(0.3 * spacing)))
    strokes: list[_Stroke] = []
    for group in groups:
        if len(group) > 1.5 * spacing:
            continue
        peak = max(group, key=lambda column: cover[column])
        shear = float(lean[peak])
        centre = (group[0] + group[-1]) / 2
        first, last = _trace(dark, centre, shear, middle, gap)
        strokes.append(_Stroke(
            left=group[0], right=group[-1], lean=shear, cover=float(cover[peak]),
            start=first, end=last,
            joined_top=first <= 1 and joins is not None and joins(centre, "up", shear),
            joined_bottom=(last >= height - 2 and joins is not None
                           and joins(centre, "down", shear))))

    def line_like(stroke: _Stroke) -> bool:
        short = max(0.0, (stroke.start - top) / spacing, (bottom - stroke.end) / spacing)
        return short <= 0.5

    clusters: list[list[_Stroke]] = []
    for stroke in strokes:
        if (clusters and line_like(stroke) and line_like(clusters[-1][-1])
                and stroke.left - clusters[-1][-1].right <= PAIR * spacing):
            clusters[-1].append(stroke)
        else:
            clusters.append([stroke])

    free = dark & ~staff_line_pixels(dark, spacing, staff)
    core, _, _ = thick_ink(dark, spacing)
    upright = free & (run_lengths(free, axis=0) >= 0.25 * spacing)
    lines = [_graded(cluster, dark, free, upright, core, staff, middle) for cluster in clusters]
    # A repeat sign or a double bar printed straight after the header opens
    # the system and closes nothing: there is no music before it, and it
    # stands within a few spaces of the header.
    accepted = [line for line in lines if line.grade >= ACCEPT]
    if accepted and start > 0 and accepted[0].column - start <= 3 * spacing:
        opening = accepted[0]
        rows = slice(max(0, int(staff.top - spacing)), min(height, int(staff.top + 5 * spacing)))
        before = free[rows, int(start):max(int(start),
                                            int(opening.column - opening.width / 2) - 2)]
        if before.size == 0 or before.any(axis=0).sum() < 0.3 * spacing:
            lines[lines.index(opening)] = replace(opening, opens=True)
    return lines


def _graded(cluster: list[_Stroke], dark: np.ndarray, free: np.ndarray, upright: np.ndarray,
            core: np.ndarray, staff: Staff, middle: float) -> BarLine:
    spacing = staff.spacing
    height, width = dark.shape
    top = staff.top
    bottom = staff.top + 4 * spacing
    left = min(stroke.left for stroke in cluster)
    right = max(stroke.right for stroke in cluster)
    lean = float(np.mean([stroke.lean for stroke in cluster]))
    start = min(stroke.start for stroke in cluster)
    end = max(stroke.end for stroke in cluster)
    joined_top = any(stroke.joined_top for stroke in cluster)
    joined_bottom = any(stroke.joined_bottom for stroke in cluster)

    def window(row_from: int, row_to: int, offset_from: int, offset_to: int,
               mask: np.ndarray) -> np.ndarray:
        """A strip beside the line, following its lean."""
        rows = np.arange(max(0, row_from), min(height, row_to))
        if rows.size == 0 or offset_to <= offset_from:
            return np.zeros((0, 0), dtype=bool)
        offsets = np.arange(offset_from, offset_to)
        shift = np.round(lean * (rows - middle)).astype(int)
        columns = offsets[None, :] + shift[:, None]
        inside = (columns >= 0) & (columns < width)
        return np.where(inside, mask[rows[:, None], columns.clip(0, width - 1)], False)

    def strip(*args) -> float:
        values = window(*args)
        return float(values.mean()) if values.size else 0.0

    def occupied(*args) -> float:
        values = window(*args)
        return float(values.any(axis=0).mean()) if values.size else 0.0

    side = max(2, int(round(0.35 * spacing)))
    # a head touches its stem, and the next note's head stands half a space
    # or more from a bar line: look only as far as that
    reach = max(2, int(round(0.35 * spacing)))
    rise = max(2, int(round(0.35 * spacing)))
    band_from, band_to = int(round(top)), int(round(bottom)) + 1
    flank = max(strip(band_from, band_to, left - 2 - side, left - 2, free),
                strip(band_from, band_to, right + 3, right + 3 + side, free))
    # A head, a flag or a beam at an end fills the columns beside it; the
    # share of columns holding any ink says so whether the head is solid or
    # a ring, where the share of pixels would call a hollow head paper. Only
    # ink that rises counts: a slur or a tie crossing the bar line runs flat,
    # one stroke thick, and is not attached to anything.
    attached = 0.0
    for row, joined in ((start, joined_top), (end, joined_bottom)):
        if joined:
            continue
        for offsets in ((left - 2 - reach, left - 2), (right + 3, right + 3 + reach)):
            attached = max(attached, occupied(row - rise, row + rise, *offsets, upright))

    # A stem's head sits against it, and a head is the one mark thicker than
    # the pen. The next note after a bar line stands clear of the line.
    head = 0.0
    beside = max(2, int(round(0.45 * spacing)))
    near = max(2, int(round(0.8 * spacing)))
    for offsets in ((left - 1 - beside, left - 1), (right + 2, right + 2 + beside)):
        values = window(start - near, end + near, *offsets, core)
        head = max(head, float(values.sum()) / (0.06 * spacing * spacing))

    short = max(0.0, (start - top) / spacing, (bottom - end) / spacing)
    over = max(0.0, 0.0 if joined_top else (top - start) / spacing,
               0.0 if joined_bottom else (end - bottom) / spacing)
    widest = max(stroke.wide for stroke in cluster)
    impacts = {
        # a bar line is inked down nearly all of the staff; a rest's zigzag
        # or a stem that stops short covers only the three quarters that
        # make it a candidate
        "cover": float(np.clip((max(stroke.cover for stroke in cluster) - 0.7) / 0.2, 0.0, 1.0)),
        "narrow": max(0.0, 1.0 - max(0.0, widest - 0.4 * spacing) / (0.6 * spacing)),
        "ends": max(0.0, 1.0 - max(0.0, short - 0.25) / 0.75),
        "within": max(0.0, 1.0 - max(0.0, over - 0.6) / 1.0),
        "alone": max(0.0, 1.0 - flank / 0.25),
        "free_ends": max(0.0, 1.0 - max(0.0, attached - 0.2) / 0.5),
        "headless": max(0.0, 1.0 - head),
    }
    kind = "single"
    if len(cluster) > 1:
        widths = [stroke.wide for stroke in cluster]
        kind = "heavy" if max(widths) >= 2 * min(widths) else "double"
    # Covering the staff and ending on its outer lines are one test, told
    # twice: a stroke that half passes both - a rest, a stem stopping short -
    # does not span the staff, which is what a bar line does.
    graded = {name: value for name, value in impacts.items() if name not in ("cover", "ends")}
    graded["spans"] = impacts["cover"] * impacts["ends"]
    return BarLine(column=(left + right) / 2, width=float(right - left + 1), kind=kind,
                   grade=grade_of(graded), impacts=impacts, lean=lean,
                   joined=joined_top or joined_bottom)
