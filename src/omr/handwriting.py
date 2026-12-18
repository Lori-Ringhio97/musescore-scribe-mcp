"""Noteheads written by hand: candidates, not readings.

The engraved-head reader slides a box the size of a printed head over the
page, and a copyist's head is nothing like one: a slanted dab of ink half a
space tall, a loop that hangs below its line, a dot on the end of a stem. What
a pen head does share with a printed one is that it is **thicker than the pen**.
Every other mark on a handwritten part - stems, flags, rests, slurs, numbers,
the strokes of a clef - is a line one pen-width across; a head is the one place
the ink pools. So a head is found as ink a box a third of a space square fits
inside, after the pockets of a hollow head are closed (the same pocket rule as
for a printed minim, :func:`heads.fill_holes`).

What comes back is a candidate with what was measured about it - where its
centre falls on the straightened staff, whether it was hollow, whether a stem
leaves it and which way - for the client to accept or reject with the page in
front of it. Its centre is the measure of its pitch. A filled head is a dab,
often slanted, and its centre usually names the right step. A hollow head is a
loop a copyist hangs off its line or space, above or below it by habit, so its
centre is right less often - and its upper edge less often still. Hollow heads are the least certain; read them by
eye.

Outside the staff the centre is the wrong measure altogether. A copyist draws
the ledger lines of a note as short strokes packed closer than the staff's
spaces and nearer the staff than they belong, and heads high above them, so a
head four steps above the staff is measured two or three steps low. What
does not drift is how many strokes there are: one for every line position
between the staff and the note. :func:`hand_ledgers` counts them, and asks the
one question left - does the outermost stroke run through the head, or does
the head sit beyond it?

An accidental is thicker than the pen too: the square a sharp's or a
natural's strokes close reads as a head. It is told apart by its uprights,
which stand on both sides of the square and run on past it - a sharp's both
ways, a natural's left one up and right one down - where a head has one stem,
on one side, running one way (:func:`is_accidental`). On handwritten parts a
musician corrected, dropping those left about a tenth fewer candidates, and
both the notes found and the share of candidates on a note's step rose.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .binarize import ink_mask
from .heads import box_fill, fill_holes
from .runs import run_lengths
from .staves import Staff

#: The side of the square that must fit inside a head, in spaces.
CORE = 0.32
#: How full that square must be.
CORE_FILL = 0.9
#: The square is at least this many pen widths across, so no stroke holds it.
PEN_SQUARE = 1.7
#: Where the square fits, it fits over at least this area, in square spaces:
#: a head holds it over a patch, two strokes crossing at a point.
CORE_AREA = 0.03
#: A pen head leans, and its ink runs on into the stem where the two meet:
#: up to this tall, in spaces, it is still one head and not a smear.
MAX_TALL = 2.0
#: A head is at least this tall, in spaces: a dash or a rest's stroke is not.
MIN_TALL = 0.5
#: And at least this wide: the pool where a flag leaves its stem is narrower.
MIN_WIDE = 0.75
#: A stem runs at least this far, in spaces.
STEM = 1.6
#: A copyist's stem may stop this far short of the head's centre, in spaces.
DETACHED = 2.3
#: A ledger stroke shows on both sides of its head, in these bands of columns
#: (spaces from the head's centre): outside the head, inside the stroke's reach.
LEDGER_MARGIN = (0.62, 1.0)
#: How much of each band a row must ink to be part of a ledger stroke.
LEDGER_COVER = 0.4
#: A ledger stroke is a pen line: thicker than this, in spaces, it is a beam.
LEDGER_THICK = 0.45
#: The outermost stroke runs through the head when it is this close to the
#: head's centre, in spaces; further, and the head sits beyond it.
LEDGER_THROUGH = 0.3


@dataclass(frozen=True)
class Candidate:
    column: float
    row: float
    position: float           # half-spaces below the top line; 0 is the top line
    top: float                # the same for the head's upper edge
    width: float              # in spaces
    height: float             # in spaces
    hollow: bool
    stem: str | None          # "up", "down" or None
    solid: float = 1.0        # ink over ink and closed pockets, around the head
    flag: bool | None = None  # ink leaves the stem's free end: a flag or a beam
    ledgers: int | None = None   # ledger strokes counted, for a head off the staff
    counted: int | None = None   # the step those strokes put the head on

    @property
    def step(self) -> int:
        """The step the head is read on: the ledger count where there is one,
        since off the staff the centre of a pen head is measured low."""
        return self.counted if self.counted is not None else int(round(self.position))

    @property
    def measured(self) -> int:
        """The step the head's centre falls on, whatever the ledgers say."""
        return int(round(self.position))


def _centre(rows: np.ndarray) -> float:
    """The row a head stands on: the median of the rows of its thick ink.

    Not the mean. Where a stem joins a head, or a pen's tail leaves it, the
    ink is thick too, and on a head drawn slanting that thickening hangs off
    one end and pulls the mean towards it, a step out. The median stays with
    the body of the head. On handwritten heads it reads more heads at
    their step and fewer a step out than the mean, the midpoint of the head's
    height or its widest row.
    """
    return float(np.median(rows))


def candidates(pixels: np.ndarray, staff: Staff, *, dark: np.ndarray | None = None,
               low: int = -10, high: int = 18, clef_end: float | None = None,
               pen: float | None = None) -> list[Candidate]:
    """The heads a copyist may have written on one straightened staff crop.

    ``clef_end`` and ``pen`` are for reading a piece of a staff: where its
    clef ends and how wide its pen is, as measured on the whole staff, since a
    piece cut from the middle has no clef and too few strokes to measure a pen
    by.
    """
    spacing = staff.spacing
    dark = ink_mask(pixels, spacing) if dark is None else dark
    filled = pen_pockets(dark, spacing)
    holes = filled & ~dark
    # a staff line is no thicker than a pen stroke and runs through every head
    # on a line; leave it in, the square test is what tells them apart
    core, side, pen = thick_ink(dark, spacing, filled=filled, pen=pen)
    height, width = dark.shape
    from .barlines import header_start, staff_line_pixels

    if clef_end is None:
        # the clef only: a first note may stand close to the key
        clef_end = header_start(dark, staff)
    across = run_lengths(dark, axis=1)
    free = dark & ~staff_line_pixels(dark, spacing, staff)
    found: list[tuple[Candidate, float, Stroke | None]] = []
    for rows, columns in _components(core):
        if rows.size < CORE_AREA * spacing * spacing:
            continue          # where two strokes cross, or a stroke crosses a line
        tall = (rows.max() - rows.min() + side) / spacing
        wide = (columns.max() - columns.min() + side) / spacing
        if tall > MAX_TALL or wide > 1.8 or tall < MIN_TALL or wide < MIN_WIDE:
            continue          # a smear, a block of text or a dash, not one head
        cy, cx = _centre(rows), float(columns.mean())
        if cx < clef_end:
            continue          # the clef's own loops and crossings
        position = (cy - staff.top) / (spacing / 2)
        if not low <= position <= high:
            continue
        r0 = max(0, int(rows.min()) - side // 2)
        r1 = min(height, int(rows.max()) + side // 2 + 1)
        c0 = max(0, int(columns.min()) - side // 2)
        c1 = min(width, int(columns.max()) + side // 2 + 1)
        solid = float(dark[r0:r1, c0:c1].sum()) / max(1.0, float(filled[r0:r1, c0:c1].sum()))
        hollow = float(holes[r0:r1, c0:c1].mean()) >= 0.08
        if is_accidental(dark, cy, (int(columns.min()), int(columns.max())), spacing):
            continue          # the square a sharp's or a natural's strokes close
        stem = _stem(dark, cy, cx, spacing, across=across, pen=pen)
        ledger = hand_ledgers(dark, staff, cy, cx)
        found.append((Candidate(
            column=cx, row=cy, position=position,
            top=(r0 + spacing / 4 - staff.top) / (spacing / 2),
            width=float(wide), height=float(tall), hollow=hollow,
            stem=stem[0] if stem else None, solid=solid,
            flag=_flagged(free, stem, spacing, pen) if stem else None,
            ledgers=ledger[0] if ledger else None,
            counted=ledger[1] if ledger else None), solid, stem))
    # A stem carries its heads at one end; what pools at its other end is
    # where a flag leaves it - and a copyist's flag drawn as an arch closes a
    # pocket against the stem, which reads as a hollow head. So a filled head
    # claims its stem before a hollow one, and the larger before the smaller.
    # Two heads at the same end of one stem are a chord, and both stay.
    kept: list[Candidate] = []
    claimed: list[Stroke] = []
    for candidate, _solid, stroke in sorted(
            found, key=lambda item: (item[0].hollow,
                                     -item[0].width * item[0].height * item[1])):
        if stroke is not None:
            if any(other[0] != stroke[0] and _same_stroke(stroke, other, 2 * pen)
                   for other in claimed):
                continue
            claimed.append(stroke)
        kept.append(candidate)
    return sorted(kept, key=lambda candidate: candidate.column)


def hand_ledgers(dark: np.ndarray, staff: Staff, cy: float, cx: float
                 ) -> tuple[int, int] | None:
    """How many ledger strokes a head off the staff has, and the step they say.

    ``None`` for a head on the staff, or beside it, where there are no ledger
    lines to count. Above the staff, *n* strokes put the head on the *n*-th
    ledger line (step ``-2n``) when the outermost one runs through it, and in
    the space beyond it (``-2n - 1``) when the head sits on it; no stroke at
    all is the space just above the staff. Below the staff the same, from step
    8 downwards. A stroke is ink in both bands either side of the head
    (:data:`LEDGER_MARGIN`), so the head's own ink, its stem and a slur passing
    on one side are not counted, and it is a pen line thin, so a beam is not.
    """
    spacing = staff.spacing
    top, bottom = staff.top, staff.top + 4 * spacing
    if cy < top - 0.25 * spacing:
        side, rows = -1, range(max(0, int(cy - 0.7 * spacing)), int(top - 0.4 * spacing) + 1)
    elif cy > bottom + 0.25 * spacing:
        side, rows = 1, range(int(bottom + 0.4 * spacing),
                              min(dark.shape[0], int(cy + 0.7 * spacing) + 1))
    else:
        return None
    width = dark.shape[1]
    near, far = (int(round(value * spacing)) for value in LEDGER_MARGIN)
    left = dark[:, max(0, int(cx) - far):max(0, int(cx) - near)]
    right = dark[:, min(width, int(cx) + near):min(width, int(cx) + far)]
    if left.shape[1] == 0 or right.shape[1] == 0:
        return None
    inked = [row for row in rows
             if left[row].mean() >= LEDGER_COVER and right[row].mean() >= LEDGER_COVER]
    strokes: list[float] = []
    group: list[int] = []
    for row in [*inked, None]:
        if group and (row is None or row != group[-1] + 1):
            if (group[-1] - group[0] + 1) <= LEDGER_THICK * spacing:
                strokes.append((group[0] + group[-1]) / 2)
            group = []
        if row is not None:
            group.append(row)
    count = len(strokes)
    if count == 0:
        return 0, (-1 if side < 0 else 9)
    outermost = min(strokes) if side < 0 else max(strokes)
    through = abs(outermost - cy) <= LEDGER_THROUGH * spacing
    if side < 0:
        return count, -2 * count - (0 if through else 1)
    return count, 8 + 2 * count + (0 if through else 1)


def _flagged(free: np.ndarray, stroke: Stroke, spacing: float, pen: float) -> bool:
    """Whether ink leaves the stem at its free end: a flag, or a beam to the next stem.

    The free end is the one away from the head - the top of a stem up, the
    bottom of a stem down. A quarter note's stem ends in paper there; an
    eighth's carries a flag or a beam within a space of its end, on one side
    or the other. Staff lines are taken out first, or every stem ending on a
    line would carry one.
    """
    height, width = free.shape
    direction, x_top, x_bottom, top, bottom = stroke
    reach = int(round(1.0 * spacing))
    if direction == "up":
        rows = np.arange(max(0, top - int(0.2 * spacing)), min(height, top + reach))
        x_end, row_end = x_top, top
    else:
        rows = np.arange(max(0, bottom - reach), min(height, bottom + int(0.2 * spacing) + 1))
        x_end, row_end = x_bottom, bottom
    if rows.size == 0:
        return False
    lean = (x_bottom - x_top) / max(1, bottom - top)
    gap = int(round(pen)) + 1
    side = int(round(0.9 * spacing))
    best = 0.0
    for offsets in (np.arange(gap, gap + side), np.arange(-gap - side, -gap)):
        xs = np.round(x_end + lean * (rows - row_end))[:, None] + offsets[None, :]
        inside = (xs >= 0) & (xs < width)
        window = np.where(inside, free[rows[:, None], xs.clip(0, width - 1).astype(int)], False)
        best = max(best, float(window.any(axis=0).mean()))
    return best >= FLAG_SHARE


def _same_stroke(one: Stroke, other: Stroke, near: float) -> bool:
    """Whether two traced strokes are one: they share rows, and there the same columns."""
    top, bottom = max(one[3], other[3]), min(one[4], other[4])
    if top > bottom:
        return False
    row = (top + bottom) / 2

    def at(stroke: Stroke) -> float:
        span = max(1, stroke[4] - stroke[3])
        return stroke[1] + (stroke[2] - stroke[1]) * (row - stroke[3]) / span

    return abs(at(one) - at(other)) <= near


def _components(mask: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """The 8-connected regions of a sparse mask, as row and column arrays."""
    remaining = set(zip(*(index.tolist() for index in np.nonzero(mask)), strict=True))
    regions = []
    while remaining:
        seed = remaining.pop()
        region, frontier = [seed], [seed]
        while frontier:
            row, column = frontier.pop()
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    neighbour = (row + dr, column + dc)
                    if neighbour in remaining:
                        remaining.remove(neighbour)
                        region.append(neighbour)
                        frontier.append(neighbour)
        rows, columns = zip(*region, strict=True)
        regions.append((np.array(rows), np.array(columns)))
    return regions


#: A copyist's hollow head is a loop up to this wide, in spaces, and often not
#: quite closed.
LOOP_WIDE = 1.5
LOOP_TALL = 0.7


def pen_pockets(dark: np.ndarray, spacing: float) -> np.ndarray:
    """The ink with the pocket of every pen loop filled, closed or nearly so.

    A printed minim is a closed ring, and :func:`heads.fill_holes` fills it.
    A copyist draws a hollow head in one stroke that often stops short of where
    it began, and wider and flatter than an engraver's: the gap is closed first
    (a closing by a fifth of a space), then pockets up to a loop's size filled.
    """
    gap = max(3, int(round(0.2 * spacing)))
    grown = box_fill(dark, gap, gap) > 0
    closed = box_fill(grown, gap, gap) >= 1.0 - 1e-9
    white = ~(closed | dark)
    pocket = ((run_lengths(white, axis=0) <= LOOP_TALL * spacing)
              & (run_lengths(white, axis=1) <= LOOP_WIDE * spacing))
    # the closing only finds the pockets: what it added between two strokes
    # that were never one loop - a rest's curls, a flag beside its stem -
    # stays paper
    return dark | (white & pocket)


def thick_ink(dark: np.ndarray, spacing: float, *, filled: np.ndarray | None = None,
              pen: float | None = None) -> tuple[np.ndarray, int, float]:
    """Where the ink is thicker than the pen: the cores of heads, the square, the pen.

    A square a third of a space across - and never less than one and seven
    tenths of the pen's width, so no single stroke holds it - fits inside a
    head and inside nothing else a copyist draws. Pockets are closed first, so
    a hollow head counts as well as a filled one. ``pen`` is measured here
    unless it is given.
    """
    filled = fill_holes(dark, spacing) if filled is None else filled
    pen = pen_width(dark, spacing) if pen is None else pen
    side = max(3, int(round(max(CORE * spacing, PEN_SQUARE * pen))))
    return box_fill(filled, side, side) >= CORE_FILL, side, pen


def pen_width(dark: np.ndarray, spacing: float) -> float:
    """How wide the copyist's pen is: the commonest width of a long upright stroke."""
    vertical = run_lengths(dark, axis=0)
    across = run_lengths(dark, axis=1)[vertical > 1.2 * spacing]
    across = across[(across > 0) & (across < 0.6 * spacing)]
    if across.size < 20:
        return 0.15 * spacing
    return float(np.median(across))


#: The share of the columns beside a stem's free end a flag or beam fills.
FLAG_SHARE = 0.3
#: The leans a pen stem is looked for along, in columns per row. Wider leans
#: and longer bridges find more stems and give more marks a stem they do not
#: have; these are a balance between the two.
STEM_SHEARS = np.linspace(-0.08, 0.08, 9)
#: Gaps a thin grey stroke breaks into in the scan, bridged, in spaces.
STEM_GAP = 0.15


def _closed_down(mask: np.ndarray, gap: int) -> np.ndarray:
    """Close gaps up to ``gap`` rows long down each column: a stroke the scan broke."""
    if gap < 1:
        return mask
    size = gap + 1
    def any_in(m: np.ndarray) -> np.ndarray:
        padded = np.pad(m.astype(np.int32), ((size, size), (0, 0)))
        total = padded.cumsum(axis=0)
        return (total[size + size // 2:size + size // 2 + m.shape[0]]
                - total[size - (size - size // 2):size - (size - size // 2) + m.shape[0]]) > 0
    grown = any_in(mask)
    return ~any_in(~grown)


Stroke = tuple[str, float, float, int, int]    # direction, x at top and bottom, rows


def _stem(dark: np.ndarray, cy: float, cx: float, spacing: float, *,
          across: np.ndarray | None = None, pen: float = 0.0) -> Stroke | None:
    """The stroke at least :data:`STEM` spaces long that ends at the head.

    Its direction, its column at its top and at its bottom, and those rows; ``None``
    when no such stroke ends at the head. A pen stem is drawn to the head's
    edge and often stops short of its middle, so it is looked for ending
    within a space of the head rather than running through it. It leans, so
    it is followed along its lean rather than down one column; and a thin
    grey stroke breaks in the scan, so short gaps are bridged. A crossing in the middle of a bar line or a stem is not a head on
    it.
    """
    height, width = dark.shape
    long = STEM * spacing
    r0 = max(0, int(cy - (STEM + 3) * spacing))
    r1 = min(height, int(cy + (STEM + 3) * spacing) + 1)
    rows = np.arange(r0, r1)
    widened = dark.copy()
    widened[:, 1:] |= dark[:, :-1]
    widened[:, :-1] |= dark[:, 1:]
    columns = np.arange(max(0, int(cx - 1.2 * spacing)), min(width, int(cx + 1.2 * spacing) + 1))
    gap = max(1, int(round(STEM_GAP * spacing)))
    best: tuple[float, Stroke] | None = None
    for shear in sorted(STEM_SHEARS, key=abs):
        shift = np.round(shear * (rows - cy)).astype(int)
        xs = columns[None, :] + shift[:, None]
        inside = (xs >= 0) & (xs < width)
        trace = np.where(inside, widened[rows[:, None], xs.clip(0, width - 1)], False)
        trace = _closed_down(trace, gap)
        padded = np.vstack([np.zeros((1, trace.shape[1]), bool), trace,
                            np.zeros((1, trace.shape[1]), bool)]).astype(np.int8)
        edges = np.diff(padded, axis=0)
        for k, column in enumerate(columns):
            starts = np.flatnonzero(edges[:, k] == 1)
            stops = np.flatnonzero(edges[:, k] == -1)
            for start, stop in zip(starts, stops, strict=True):
                top, bottom = r0 + int(start), r0 + int(stop) - 1
                if bottom - top + 1 < long:
                    continue
                # a stem up leaves the head's right side, a stem down its left
                if across is not None and pen:
                    # a stem is a pen stroke: thin along most of its length,
                    # where a pile of heads is a head wide all the way
                    sample = rows[start:stop]
                    xs_line = np.clip(np.round(column + shear * (sample - cy)).astype(int),
                                      0, width - 1)
                    if np.median(across[sample, xs_line]) > 2.5 * pen:
                        continue
                x_top = float(column + shear * (top - cy))
                x_bottom = float(column + shear * (bottom - cy))
                if (cy - DETACHED * spacing <= bottom <= cy + 0.6 * spacing
                        and top < cy - long / 2 and column >= cx - 0.2 * spacing):
                    found = ("up", x_top, x_bottom, top, bottom)
                    length = cy - top
                elif (cy - 0.6 * spacing <= top <= cy + DETACHED * spacing
                        and bottom > cy + long / 2 and column <= cx + 0.2 * spacing):
                    found = ("down", x_top, x_bottom, top, bottom)
                    length = bottom - cy
                else:
                    continue
                if best is None or length > best[0]:
                    best = (length, found)
    return best[1] if best else None


#: An accidental's upright strokes stand this close beside its pocket, in
#: spaces past the pocket's edge.
UPRIGHT_BESIDE = 0.4
#: An upright reaches at least this far from the pocket's centre, up or down,
#: in spaces, to count as running that way: further than a head's own outline.
UPRIGHT_REACH = 0.6
#: And it is shorter than a bar line, which crosses the whole staff: at most
#: this long from end to end, in spaces.
UPRIGHT_LONGEST = 3.5


def _upright_beside(dark: np.ndarray, cy: float, columns: range,
                    spacing: float) -> tuple[int, int] | None:
    """The longest upright stroke in ``columns`` that passes the row ``cy``:
    how far it reaches above that row and below it, in pixels."""
    height, width = dark.shape
    reach = int(3 * spacing)
    r0, r1 = max(0, int(cy) - reach), min(height, int(cy) + reach + 1)
    best: tuple[int, int] | None = None
    gap = max(1, int(round(STEM_GAP * spacing)))
    middle = int(cy) - r0
    for column in columns:
        if not 0 <= column < width:
            continue
        strip = dark[r0:r1, max(0, column - 1):column + 2].any(axis=1)[:, None]
        strip = _closed_down(strip, gap)[:, 0]
        if not strip[middle]:
            continue
        top = middle
        while top > 0 and strip[top - 1]:
            top -= 1
        bottom = middle
        while bottom < strip.size - 1 and strip[bottom + 1]:
            bottom += 1
        found = (middle - top, bottom - middle)
        if best is None or sum(found) > sum(best):
            best = found
    return best


def is_accidental(dark: np.ndarray, cy: float, columns: tuple[int, int],
                  spacing: float) -> bool:
    """Whether a candidate centred on row ``cy`` is the middle of a sharp or a
    natural.

    A sharp is two upright strokes crossed by two short bars, and the square
    they close reads as a head - hollow, or filled where the bars are thick
    and the pen pools; a natural closes one too. A head has a
    stem on one side, running one way: up from its right, down from its left.
    A sharp's uprights stand on both sides of the square and both run on past
    it, up and down; a natural's left one runs up and its right one down. A
    bar line beside a head runs both ways too, but it crosses the whole staff,
    and an accidental's stroke is shorter (:data:`UPRIGHT_LONGEST`).
    """
    beside = int(round(UPRIGHT_BESIDE * spacing))
    inner = int(round(0.15 * spacing))
    reach = UPRIGHT_REACH * spacing

    def upright(span: range) -> tuple[bool, bool] | None:
        found = _upright_beside(dark, cy, span, spacing)
        if found is None or sum(found) > UPRIGHT_LONGEST * spacing:
            return None
        return found[0] >= reach, found[1] >= reach

    left = upright(range(columns[0] - beside, columns[0] + inner + 1))
    right = upright(range(columns[1] - inner, columns[1] + beside + 1))
    if left is None or right is None:
        return False
    sharp = all(left) and all(right)
    natural = left[0] and right[1]
    return sharp or natural


# ------------------------------------------------------------------ voting
#: The small rotations a staff is read at again when voting, in degrees.
VOTE_ANGLES = (0.3, -0.3, 0.6, -0.6)
#: A rotated reading is made in windows this many spaces wide, with this many
#: spaces of margin either side, so that within each window the staff stays
#: level to a few hundredths of a space and a stem or a ledger stroke at the
#: window's edge is still whole.
VOTE_WINDOW = 12.0
VOTE_MARGIN = 3.0
#: Readings of one head in two variants lie this close, in spaces across and
#: in steps down.
VOTE_NEAR = 0.6
VOTE_STEPS = 2.0


@dataclass(frozen=True)
class Vote:
    """One head as the variants read it: the reading kept, and how they voted."""

    candidate: Candidate
    step: int                 # the step most variants read
    steps: tuple[int, ...]    # the step each variant that found the head read
    variants: int             # how many variants were read

    @property
    def found(self) -> int:
        return len(self.steps)

    @property
    def doubtful(self) -> bool:
        """The variants that found the head do not agree on its step."""
        return len(set(self.steps)) > 1


def rotate(pixels: np.ndarray, degrees: float, centre: tuple[float, float], *,
           paper: float = 255.0) -> np.ndarray:
    """``pixels`` turned by ``degrees`` about ``centre`` (row, column), bilinearly.

    What falls outside the picture comes back as ``paper``. A point at
    ``(row, column)`` of the picture lands where :func:`unrotate` would send
    it back from.
    """
    height, width = pixels.shape
    rows = np.arange(height, dtype=np.float32)[:, None] - centre[0]
    columns = np.arange(width, dtype=np.float32)[None, :] - centre[1]
    source_rows, source_columns = unrotate(rows, columns, degrees, (0.0, 0.0))
    source_rows = source_rows + centre[0]
    source_columns = source_columns + centre[1]
    r0 = np.floor(source_rows).astype(np.int64)
    c0 = np.floor(source_columns).astype(np.int64)
    wr = (source_rows - r0).astype(np.float32)
    wc = (source_columns - c0).astype(np.float32)
    data = np.pad(np.asarray(pixels, dtype=np.float32), 1, constant_values=paper)
    r0, c0 = np.clip(r0 + 1, 0, height), np.clip(c0 + 1, 0, width)
    inside = ((source_rows > -1) & (source_rows < height)
              & (source_columns > -1) & (source_columns < width))
    value = (data[r0, c0] * (1 - wr) * (1 - wc) + data[r0, c0 + 1] * (1 - wr) * wc
             + data[r0 + 1, c0] * wr * (1 - wc) + data[r0 + 1, c0 + 1] * wr * wc)
    return np.where(inside, value, paper).clip(0, 255).astype(np.uint8)


def unrotate(rows: np.ndarray | float, columns: np.ndarray | float, degrees: float,
             centre: tuple[float, float]) -> tuple:
    """Where a point of a picture :func:`rotate` turned by ``degrees`` came from."""
    angle = np.deg2rad(degrees)
    cos, sin = float(np.cos(angle)), float(np.sin(angle))
    down, across = rows - centre[0], columns - centre[1]
    return (centre[0] + down * cos - across * sin, centre[1] + down * sin + across * cos)


def _rotated_reading(pixels: np.ndarray, staff: Staff, degrees: float, *,
                     clef_end: float, pen: float, low: int, high: int
                     ) -> list[tuple[float, int, float, Candidate]]:
    """The heads of a staff turned by ``degrees``, window by window.

    Returns ``(column, step, position, candidate)`` with the column taken back
    to the unturned crop. The step is the one read in the turned window,
    against the staff as if it were still level: what the reader would say
    were the staff straightened that much less well.
    """
    spacing = staff.spacing
    width = pixels.shape[1]
    core = max(8, round(VOTE_WINDOW * spacing))
    margin = max(4, round(VOTE_MARGIN * spacing))
    middle = staff.top + 2 * spacing
    out: list[tuple[float, int, float, Candidate]] = []
    for start in range(0, width, core):
        stop = min(width, start + core)
        left, right = max(0, start - margin), min(width, stop + margin)
        centre = (middle, (right - left) / 2)
        turned = rotate(pixels[:, left:right], degrees, centre)
        for found in candidates(turned, staff, low=low, high=high,
                                clef_end=clef_end - left, pen=pen):
            _, column = unrotate(found.row, found.column, degrees, centre)
            column = float(column) + left
            if start <= column < stop:
                out.append((column, found.step, found.position, found))
    return out


def voted_candidates(pixels: np.ndarray, staff: Staff, *, low: int = -10,
                     high: int = 18, angles: tuple[float, ...] = VOTE_ANGLES
                     ) -> list[Vote]:
    """The heads of one straightened staff crop, read at small rotations and voted on.

    A pen head is read from a handful of thick pixels, and a staff
    straightened from pale, wandering lines is level only to within a fraction
    of a space. A head whose reading turns on either - a blot at the edge of
    the size test, a centre a hair from the boundary between two steps - reads
    differently when the picture is turned a fraction of a degree, where a
    clear one does not. So the crop is read as it is and again turned by each
    of ``angles``, the heads of the readings are matched by place, and:

    * a head is kept when most readings found it - a mark that is a head in
      one reading only was a near thing;
    * its step is the one most readings gave, the unturned reading deciding
      a tie;
    * it is ``doubtful`` when the readings that found it gave more than one
      step - those are the heads to read by eye.

    The turned readings are made in windows a dozen spaces wide
    (:data:`VOTE_WINDOW`), each turned about its own centre, so the staff
    stays level within a window and only the head's own ink is disturbed.
    It costs about as many readings as there are angles, plus one.
    """
    spacing = staff.spacing
    dark = ink_mask(pixels, spacing)
    from .barlines import header_start

    clef_end = header_start(dark, staff)
    pen = pen_width(dark, spacing)
    base = candidates(pixels, staff, dark=dark, low=low, high=high)
    groups: list[list[tuple[float, int, float, Candidate, bool]]] = [
        [(found.column, found.step, found.position, found, True)] for found in base]
    for degrees in angles:
        reading = _rotated_reading(pixels, staff, degrees, clef_end=clef_end, pen=pen,
                                   low=low, high=high)
        pairs = []
        for k, (column, _step, position, _found) in enumerate(reading):
            for g, group in enumerate(groups):
                anchor = group[0]
                across = abs(column - anchor[0]) / spacing
                down = abs(position - anchor[2])
                if across <= VOTE_NEAR and down <= VOTE_STEPS:
                    pairs.append((across + 0.1 * down, k, g))
        used_readings: set[int] = set()
        used_groups: set[int] = set()
        for _cost, k, g in sorted(pairs):
            if k in used_readings or g in used_groups:
                continue
            used_readings.add(k)
            used_groups.add(g)
            groups[g].append((*reading[k], False))
        for k, item in enumerate(reading):
            if k not in used_readings:
                groups.append([(*item, False)])
    variants = 1 + len(angles)
    votes: list[Vote] = []
    for group in groups:
        if 2 * len(group) <= variants:
            continue
        steps = [item[1] for item in group]
        counts = {step: steps.count(step) for step in steps}
        most = max(counts.values())
        unturned = next((item for item in group if item[4]), None)
        tied = [step for step, count in counts.items() if count == most]
        step = (unturned[1] if unturned is not None and unturned[1] in tied
                else min(tied, key=lambda value: abs(value - float(np.median(steps)))))
        kept = unturned or next(item for item in group if item[1] == step)
        candidate = kept[3]
        if unturned is None:
            # a head the unturned reading missed: placed where the others saw it
            candidate = replace(candidate,
                                column=float(np.mean([item[0] for item in group])))
        votes.append(Vote(candidate=candidate, step=step, steps=tuple(steps),
                          variants=variants))
    return sorted(votes, key=lambda vote: vote.candidate.column)
