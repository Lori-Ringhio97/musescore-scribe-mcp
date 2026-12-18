"""Read noteheads, including the ones that share a stem.

A blob finder is the obvious way to do this and it is wrong for chords. Two
heads a third apart touch, so growing a blob returns one blob two spaces tall
whose centre is the pitch between them - a note nobody plays - and a blob any
taller than that gets discarded, so a chord of a fourth goes missing
altogether. Both failures are silent, and both land on exactly the notes a
reader is least able to check by eye.

Here the head is not grown but solved for. A box the size of a notehead is slid
over the ink, which says how full the staff is at every step; then the set of
steps that best explains that profile is searched for, under the one rule that
makes the answer unique: two heads struck together are at least two steps
apart, because an engraver prints a second side by side rather than stacked.
"""

from __future__ import annotations

import numpy as np

from .runs import run_lengths
from .staves import Staff

# A notehead is about a space tall and a shade wider than it is tall. The box is
# measured a little smaller than the head, so that it fills up at the head's
# centre rather than only at its exact middle pixel.
BOX_TALL = 0.85
BOX_WIDE = 1.15
BAND_TALL = 0.35
BAND_WEIGHT = 0.9
MIN_SCORE = 0.55

# How full the box reads one and two steps away from a head's centre. A head is
# a space tall and the box is 1.7 steps tall, so a step off centre it is still
# two thirds covered - which is why a lone head cannot be told from a chord by
# looking at one step at a time, and why the profile is fitted instead.
SPREAD = {0: 1.0, 1: 0.58, 2: 0.06}
# A head's own step is at least this full. Lower than a solid head needs,
# because a minim is a ring: filling its white centre makes it register at all,
# but the ring is thin where the ellipse turns and the box never quite fills.
PRESENT = 0.76
# How many steps of one column are worth trying, and how many heads a chord may
# hold. Under a beam every step of the staff is full and an exhaustive search
# explodes while the answer is meaningless either way.
MOST_INK = 8
MOST_HEADS = 5
# A grace note is printed at about two thirds size, so the full-size box never
# fills on one. These are for finding them deliberately.
SMALL_TALL = 0.55
SMALL_WIDE = 0.75


def fill_holes(dark: np.ndarray, spacing: float) -> np.ndarray:
    """Close the white centre of a hollow notehead.

    A minim is drawn as a ring, so a box laid over its middle is half empty and
    the head barely registers - which quietly excuses every half and whole note
    on the page from being read at all. The white inside a head is a small
    pocket, short both across and down; the white of a staff space is a space
    tall and the whole system wide, and the gap between two beams is thin but
    runs the length of the beam. Filling only the pockets that are short both
    ways therefore closes heads and leaves the rest of the page alone.
    """
    white = ~dark
    pocket = ((run_lengths(white, axis=0) <= 0.60 * spacing)
              & (run_lengths(white, axis=1) <= 0.80 * spacing))
    return dark | (white & pocket)


def clean(pixels: np.ndarray, spacing: float, *, ink: int = 130) -> np.ndarray:
    """The ink a notehead could be made of: no staff lines, slurs or stems.

    A line is thin down the page and a head is a space tall, so the vertical run
    length tells them apart - and it keeps the head whole where a staff line
    runs through it, because there the line's ink belongs to the head's own run.
    """
    dark = fill_holes(pixels < ink, spacing)
    vertical = run_lengths(dark, axis=0)
    horizontal = run_lengths(dark, axis=1)
    thin = vertical <= 0.30 * spacing
    stems = (vertical > 2.0 * spacing) & (horizontal < 0.45 * spacing)
    return dark & ~thin & ~stems


def box_fill(mask: np.ndarray, tall: int, wide: int, offset: int = 0) -> np.ndarray:
    """For every pixel, how much of a box ``offset`` rows away from it is ink."""
    height, width = mask.shape
    integral = np.zeros((height + 1, width + 1), dtype=np.int32)
    integral[1:, 1:] = np.cumsum(np.cumsum(mask.astype(np.int32), axis=0), axis=1)
    top = np.clip(np.arange(height) - tall // 2 + offset, 0, height)
    bottom = np.clip(top + tall, 0, height)
    left = np.clip(np.arange(width) - wide // 2, 0, width)
    right = np.clip(left + wide, 0, width)
    total = (integral[np.ix_(bottom, right)] - integral[np.ix_(top, right)]
             - integral[np.ix_(bottom, left)] + integral[np.ix_(top, left)])
    area = np.outer(bottom - top, right - left)
    return total / np.maximum(area, 1)


def head_maps(mask: np.ndarray, spacing: float,
              *, tall: float = BOX_TALL, wide: float = BOX_WIDE
              ) -> tuple[np.ndarray, np.ndarray]:
    """How full a head-sized box is everywhere, and how much it looks like a head.

    The second map subtracts the clearer of the two thin bands above and below
    the box. For a lone head both bands are empty; for the seam between two
    heads a third apart both are inked, which is what tells the two apart. The
    clearer band rather than the average, because in a chord of a third one band
    is always full and averaging would score a real head no better than a seam.
    """
    box_h = max(3, int(round(tall * spacing)))
    box_w = max(3, int(round(wide * spacing)))
    band = max(2, int(round(BAND_TALL * spacing)))
    inner = box_fill(mask, box_h, box_w)
    reach = (box_h + band) // 2
    above = box_fill(mask, band, box_w, offset=-reach)
    below = box_fill(mask, band, box_w, offset=+reach)
    return inner, inner - BAND_WEIGHT * np.minimum(above, below)


def peaks(score: np.ndarray, min_score: float) -> tuple[np.ndarray, np.ndarray]:
    """The rows and columns where the score is a local maximum.

    Suppressing pixel by pixel over a whole page means walking a hundred
    thousand candidates; only the top of a ridge can be a head, and finding
    those is four comparisons on the whole array at once. The comparison is
    strict on one side and loose on the other so that a plateau yields its
    corner exactly once.
    """
    low = -1.0
    up = np.full_like(score, low)
    up[1:] = score[:-1]
    down = np.full_like(score, low)
    down[:-1] = score[1:]
    left = np.full_like(score, low)
    left[:, 1:] = score[:, :-1]
    right = np.full_like(score, low)
    right[:, :-1] = score[:, 1:]
    top = ((score > up) & (score >= down) & (score > left) & (score >= right)
           & (score >= min_score))
    return np.nonzero(top)


def onsets(score: np.ndarray, spacing: float, *, min_score: float = MIN_SCORE
           ) -> list[float]:
    """Where along the crop something is struck, as columns of the raster.

    Heads are looked for in both directions and their columns then collected,
    rather than suppressing on the column alone. A dynamic mark under the staff
    is as solid as a notehead and sits under the note it belongs to, so
    suppressing by column lets an `fz` stand in for the minim above it and the
    bar comes back empty.
    """
    ys, xs = peaks(score, min_score)
    if xs.size == 0:
        return []
    order = np.argsort(-score[ys, xs])
    near = 0.60 * spacing
    picked: list[tuple[float, float]] = []
    for index in order:
        y, x = float(ys[index]), float(xs[index])
        if any(abs(y - other_y) < near and abs(x - other_x) < near
               for other_y, other_x in picked):
            continue
        picked.append((y, x))
    columns: list[list[float]] = []
    for _, x in sorted(picked, key=lambda item: item[1]):
        if columns and x - columns[-1][-1] <= 0.5 * spacing:
            columns[-1].append(x)
        else:
            columns.append([x])
    return [sum(group) / len(group) for group in columns]


def profile(inner: np.ndarray, staff: Staff, x: float, *,
            low: int | None = None, high: int | None = None) -> dict[int, float]:
    """How full the box is at every step of the staff, at one column.

    A third of a space either side of the column is sampled, not the column
    alone: the head of a minim is a ring, and the box reads fullest a little off
    its centre where the ring is thickest.
    """
    height, width = inner.shape
    if low is None:
        low = int(np.floor(-staff.top / (staff.spacing / 2)))
    if high is None:
        high = int(np.ceil((height - 1 - staff.top) / (staff.spacing / 2)))
    columns = slice(max(0, int(round(x - 0.33 * staff.spacing))),
                    min(width, int(round(x + 0.33 * staff.spacing)) + 1))
    found: dict[int, float] = {}
    for step in range(low, high + 1):
        row = int(round(staff.row(step)))
        if 0 <= row < height and columns.start < columns.stop:
            found[step] = float(inner[row, columns].max())
    return found


def decode(fills: dict[int, float]) -> tuple[int, ...]:
    """Which steps carry a head, given how full the box is at each of them.

    Every candidate set is scored against the profile it would produce and the
    closest wins. The constraint that makes this well posed is engraving
    practice: heads struck together sit at least two steps apart. Without it a
    solid blob three steps tall has two readings - one head in the middle, or
    two at the ends - and no profile can choose between them.

    Only steps full enough to be a head are candidates, at most ``MOST_INK`` of
    them and at most ``MOST_HEADS`` at a time, and the sets are grown a step at
    a time so the ones the gap rule forbids are never built.
    """
    candidates = sorted(step for step, value in fills.items() if value >= PRESENT)
    if len(candidates) > MOST_INK:
        candidates = sorted(sorted(candidates,
                                   key=lambda step: -fills[step])[:MOST_INK])
    items = sorted(fills.items())
    best: tuple[int, ...] = ()
    best_error = sum(value * value for value in fills.values())

    def error_of(subset: tuple[int, ...]) -> float:
        total = 0.0
        for step, value in items:
            model = 0.0
            for head in subset:
                model += SPREAD.get(abs(step - head), 0.0)
            total += (min(1.0, model) - value) ** 2
        return total

    def grow(start: int, subset: tuple[int, ...]) -> None:
        nonlocal best, best_error
        if subset:
            error = error_of(subset)
            if error < best_error:
                best, best_error = subset, error
            if len(subset) >= MOST_HEADS:
                return
        for index in range(start, len(candidates)):
            step = candidates[index]
            if subset and step - subset[-1] < 2:
                continue
            grow(index + 1, (*subset, step))

    grow(0, ())
    return best
