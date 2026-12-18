"""Read a notehead against the lines the engraver printed around it.

:mod:`src.omr.heads` solves for heads against the staff as the page geometry
places it, and on a flat scan that is right. On a photograph of a curved page it
is not, and a part that lives below the staff is where it goes wrong.

Two errors compound there. The first is the ruler: :meth:`PageReader.crop`
corrects a staff's drift at the midpoint of the span it is given, and on a
phone-scanned page the staves run up to two diatonic steps out of true from one
end of a system to the other, so any span wider than a bar is ruled against a
line that is right in the middle and wrong at both ends. The second is the
evidence: a note below the staff sits on a ledger line, a ledger line is ink at
its own step, and after the white pocket between line and head is closed the two
are one blob whose centre lies between them. So a head centred on B3 can read
as C4 with a full fill - the wrong answer winning outright, because the blob's
centre is pulled up by the line and the ruler is half a step low to meet it.

The fix is to stop using the fitted staff as the ruler where a better one is
printed. A ledger line *is* the line of its step: the engraver drew it there,
one space from its neighbour, in the same ink as the staff. So in a column the
width of a notehead:

* the rows inked nearly all the way across are the printed lines, staff and
  ledger alike, and they are the ruler;
* everything else is the head, and its centre is read off that ruler.

What settles the pitch is not where the head's centre falls - on this ink that
is a guess to within half a step either way - but **how many ledger lines the
engraver drew**. He draws one for every line position between the staff and the
note, so below a treble staff a head with one ledger is C4 or B3, with two is A3
or G3, with three is F3 or E3, and with none is D4 or inside the staff. Counting
them narrows the answer to two neighbours before the head is looked at at all.

The last bit is then a question with two answers rather than a measurement: is
the lowest ledger line struck **through** the head, or does the head hang
**below** it? A head is never between. That is the reading a person makes at a
glance and a centroid makes badly.

This is slower than :func:`~src.omr.heads.onsets` and it reads one column at a
time, so it is for confirming pitches on a page that cannot be trusted, not for
sweeping a clean one.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise

import numpy as np

from .heads import fill_holes
from .staves import Staff

#: A column this wide around the onset: wide enough that a ledger line shows
#: outside the notehead on both sides, narrow enough that the staff does not
#: drift inside it and the next note stays out.
COLUMN = 1.6
#: A row is a printed line where this much of the column's *margins* is inked.
#: A ledger line runs past the head on both sides; a head does not reach them.
LINE_COVER = 0.72
#: How much of each side of the column is margin - outside the widest notehead.
MARGIN = 0.14
#: A printed line is thin: taller than this and it is a beam or a blot.
LINE_TALL = 0.38
#: And this thin, so this much either side of it is what has to come out.
LINE_THICK = 0.09
#: A head fills at least this much of the column, averaged over its own height.
#: A head is about one space wide and the column is one and a half, so even a
#: solid head only covers two thirds of it, and an oval averages less again.
HEAD_COVER = 0.22
#: How far from a printed line a head's centre may sit before the reading is
#: called doubtful: a head is either on a line or in a space, never between.
DOUBT = 0.35
#: A crop tall enough to hold four ledger lines also holds part of the staff
#: above, whose lines are not on this staff's grid. A line is this staff's only
#: if it sits this close to one of its even steps.
ON_GRID = 0.8
#: And only within the compass a part can write in: beyond this the ink belongs
#: to a neighbour.
REACH = (-12, 22)


@dataclass(frozen=True)
class Reading:
    """One notehead, measured against the lines printed around it."""

    step: int
    offset: float
    """How far the head sat from that step, in steps. Near zero is a clean read."""
    lines: tuple[float, ...]
    """The printed line rows the reading was ruled by."""
    rows: tuple[float, float]
    """The head's top and bottom row."""
    ruled_by: str = "printed"
    """Which staff ruled the reading: ``"printed"`` or ``"page"``.

    :func:`read_wide_column` measures against the five lines printed in the
    crop's margins where it can find them, and against the page fit where it
    cannot. On a photographed page the fit is out by up to two diatonic steps
    at the ends of a system, so a reading ruled by it can be a clean third
    wrong while looking perfectly confident - the head sits squarely on a step,
    the offset is near zero, and the step is the wrong one. A fallback reading
    is worth an eye even when nothing about it looks doubtful, which is why it
    says so here and counts as doubtful below.
    """
    counted: int | None = None
    """What counting the ledger lines said, where there were any.

    Two independent answers from the same ink: where they agree the reading is
    as good as this page allows, and where they differ it is worth an eye. The
    count is the stronger of the two on blurred ink - an engraver draws a line
    per line-position between the staff and the note, so the number of them
    fixes the pitch to within a step before the head is measured at all - but
    it depends on every ledger line being found, which a fold or a blot can
    defeat.
    """

    @property
    def doubtful(self) -> bool:
        return (abs(self.offset) > DOUBT
                or self.ruled_by != "printed"
                or (self.counted is not None and self.counted != self.step))

    @property
    def agreed(self) -> bool:
        return self.counted is not None and self.counted == self.step


def printed_lines(dark: np.ndarray, spacing: float, *,
                  cover: float = LINE_COVER,
                  margin: float | None = None) -> list[float]:
    """The rows of the lines printed in this column, top to bottom.

    Staff lines and ledger lines are the same thing to this: ink that runs
    across the column. What tells a line from a notehead is that the line
    **sticks out past the head on both sides**, so the margins of the column
    are where it is looked for. Judging by thickness instead loses exactly the
    lines that matter: where a head sits on its ledger the two merge into one
    thick group, and a thickness test throws away the ledger line of every note
    that is on one.
    """
    width = dark.shape[1]
    edge = round((margin if margin is not None else MARGIN) * width)
    if edge >= 1:
        outer = np.concatenate([dark[:, :edge], dark[:, -edge:]], axis=1)
    else:
        outer = dark
    across = outer.sum(axis=1) / max(1, outer.shape[1])
    rows = [y for y in range(len(across)) if across[y] >= cover]
    groups: list[list[int]] = []
    for row in rows:
        if groups and row - groups[-1][-1] <= max(2, round(0.12 * spacing)):
            groups[-1].append(row)
        else:
            groups.append([row])
    return [sum(group) / len(group) for group in groups
            if len(group) <= max(2, round(LINE_TALL * spacing))]





def head_band(dark: np.ndarray, spacing: float, lines: list[float], *,
              cover: float = HEAD_COVER,
              within: tuple[float, float] | None = None
              ) -> tuple[float, float] | None:
    """The rows of the notehead: the best space-tall band that is not a line.

    The lines come out first and the head is closed afterwards, in that order.
    A minim is a ring and has to be filled or it never registers; fill it while
    the ledger line is still there and the fill bridges the two, which is the
    very error this module exists to undo.

    Only the line's own thickness is taken out. Take out a generous strip
    instead and a head sitting *on* the line loses its middle, which is most of
    the notes a part below the staff plays. Closing the pockets afterwards
    mends the hairline through such a head - a short gap both ways - while
    leaving the full space between a head and the ledger above it open.
    """
    body = dark.copy()
    reach = max(1, round(LINE_THICK * spacing))
    for row in lines:
        lo = max(0, round(row) - reach)
        hi = min(body.shape[0], round(row) + reach + 1)
        if lo >= hi:
            continue
        # Erase the line, then put back whatever the head owns: a column with
        # ink on both sides of the strip had a head running through it. The
        # gap is one we made ourselves and is wider than fill_holes will close,
        # so closing it is this function's job, not that one's.
        above = body[lo - 1] if lo > 0 else np.zeros(body.shape[1], dtype=bool)
        below = body[hi] if hi < body.shape[0] else np.zeros(body.shape[1], dtype=bool)
        body[lo:hi] = False
        body[lo:hi] |= (above & below)
    body = fill_holes(body, spacing)
    across = body.sum(axis=1) / max(1, body.shape[1])
    tall = max(3, round(spacing * 0.9))
    if len(across) < tall:
        return None
    window = np.convolve(across, np.ones(tall) / tall, mode="same")
    if within is not None:
        # A rest, a dynamic or the staff below can hold more ink than the head;
        # searching outside the range the player could sound finds them instead.
        outside = np.ones(len(window), dtype=bool)
        lo = max(0, round(within[0]))
        hi = min(len(window), round(within[1]) + 1)
        outside[lo:hi] = False
        window = np.where(outside, -1.0, window)
    best = int(np.argmax(window))
    if window[best] < cover:
        return None
    # grow out from the peak while the row still carries most of the head's ink
    floor = across[best] * 0.55
    top = bottom = best
    while top > 0 and across[top - 1] >= floor:
        top -= 1
    while bottom < len(across) - 1 and across[bottom + 1] >= floor:
        bottom += 1
    if (bottom - top) > 2.2 * spacing:
        return None          # a stem, a beam, or a run of rests, not a head
    return float(top), float(bottom)


def rule(lines: list[float], staff: Staff) -> dict[float, int] | None:
    """Name each printed line with the step it stands at.

    The staff says roughly where the steps are; the printed lines say exactly
    where two of them fell. Lines are two steps apart, so as long as the staff
    is less than a step out - which drift residual is - the nearest expected
    step names each line without ambiguity.

    Lines that are not on this staff's grid are dropped rather than named. A
    crop deep enough for four ledger lines reaches the staff above, and its
    lines are on their own grid; taking them for this one puts the whole ruler
    out.
    """
    named: dict[float, int] = {}
    for row in lines:
        step = staff.step(row)
        nearest = round(step / 2) * 2
        if abs(step - nearest) > ON_GRID:
            continue
        if not REACH[0] <= nearest <= REACH[1]:
            continue
        named[row] = nearest
    if not named:
        return None
    if len(set(named.values())) != len(named):
        return None          # two lines claiming one step: the staff is too far out
    return named


def count_ledgers(named: dict[float, int], band: tuple[float, float],
                  spacing: float) -> int | None:
    """The step the ledger lines say, or None if they say nothing.

    Below the staff the engraver draws a line for every line-position between
    it and the note, so *n* of them puts the head on the last one or in the
    space under it - two neighbours, and which of the two is a question with
    two answers rather than a measurement.
    """
    centre = (band[0] + band[1]) / 2
    below = sorted((row for row, step in named.items() if step > 8))
    above = sorted((row for row, step in named.items() if step < 0), reverse=True)
    if centre > max((row for row, step in named.items() if step == 8), default=-1e9):
        reached = [row for row in below if row < centre + spacing * 0.42]
        if not reached:
            return 9                                  # the space under the staff
        last = reached[-1]
        on_it = abs(last - centre) < spacing * 0.42
        return named[last] + (0 if on_it else 1)
    if centre < min((row for row, step in named.items() if step == 0), default=1e9):
        reached = [row for row in above if row > centre - spacing * 0.42]
        if not reached:
            return -1
        last = reached[-1]
        on_it = abs(last - centre) < spacing * 0.42
        return named[last] - (0 if on_it else 1)
    return None


def read_column(pixels: np.ndarray, staff: Staff, *, ink: int = 140,
                compass: tuple[int, int] | None = None) -> Reading | None:
    """Measure the one notehead in this column against its printed lines.

    ``compass`` is the part's written range in steps, highest first, and is
    worth giving: below a staff a quarter rest carries more ink than a
    notehead, so a column holding both is read as the rest unless the search is
    kept inside the range the player could sound.
    """
    dark = pixels < ink
    lines = printed_lines(dark, staff.spacing)
    named = rule(lines, staff)
    if named is None:
        return None
    within = None
    if compass is not None:
        high, low = min(compass), max(compass)
        within = (staff.row(high) - staff.spacing / 2,
                  staff.row(low) + staff.spacing / 2)
    band = head_band(dark, staff.spacing, lines, within=within)
    if band is None:
        return None
    centre = (band[0] + band[1]) / 2
    anchor = min(named, key=lambda row: abs(row - centre))
    step = named[anchor] + (centre - anchor) / (staff.spacing / 2)
    return Reading(step=round(step), offset=step - round(step),
                   lines=tuple(lines), rows=band,
                   counted=count_ledgers(named, band, staff.spacing))


#: A staff line runs the width of the system; a ledger line is about a notehead
#: wide. Look this many spacings across and only a staff line reaches both
#: margins - which is what tells the two apart when, inside a column one
#: notehead wide, they look identical.
SPAN = 9.0
#: How much of the wide column's margins a staff line inks.
STAFF_COVER = 0.92
#: And how much of each side of that column is margin: well outside the longest
#: ledger line, which reaches about one notehead past its head.
STAFF_MARGIN = 0.2
#: The margins to try, in order, before giving the staff up for unreadable.
#: One width does not do: a narrow margin can fall in the white between two
#: ledger lines and a wide one can reach a beam, a slur or the next note, and
#: either way the column comes back with four rows instead of five. Trying
#: three widths turns many of those into a reading, and a reading ruled by the
#: printed lines is worth more than one ruled by the page fit.
STAFF_MARGINS = (STAFF_MARGIN, 0.13, 0.28)


def staff_lines(dark: np.ndarray, spacing: float, *,
                cover: float = STAFF_COVER,
                margin: float | None = None,
                margins: tuple[float, ...] = STAFF_MARGINS) -> list[float]:
    """The staff's own five lines, read off a column wide enough to tell.

    :func:`printed_lines` cannot separate a staff line from a ledger line: in a
    column one notehead wide both run clean across it. A ledger line reaches
    about one notehead past its head and stops; a staff line does not. So look
    at two margins set several noteheads apart, and keep only what appears in
    **both** - the staff, and nothing else.

    Each margin is read on its own rather than the two being summed together,
    because a photographed page is not level: over the whole width of such a
    column a staff line falls far enough that no single row of pixels is inked
    across it, and summing finds nothing at all. One margin is narrow enough
    for the slope not to matter, and a line's row at the centre is the average
    of where it crosses the two.

    This is what makes the ruler independent of the page fit. The fitted staff
    is one curve through a whole system and is out by up to two diatonic steps
    at the ends of a photographed page - enough to name a head two steps wrong
    with both its own measurement and its ledger count agreeing, because both
    were ruled by the same bad line. These five rows are the staff *here*,
    under this notehead.
    """
    width = dark.shape[1]
    reach = spacing * 0.9
    best: list[float] = []
    for width_of_margin in (margins if margin is None else (margin,)):
        edge = max(1, round(width_of_margin * width))
        left = printed_lines(dark[:, :edge], spacing, cover=cover, margin=0.5)
        right = printed_lines(dark[:, -edge:], spacing, cover=cover, margin=0.5)
        if not left or not right:
            continue
        found: list[float] = []
        for row in left:
            near = min(right, key=lambda other: abs(other - row))
            if abs(near - row) <= reach:
                found.append((row + near) / 2)
        if len(found) == 5:
            return found
        if len(found) > len(best):
            best = found
    return best


def ruler(rows: list[float]) -> Staff | None:
    """The staff those rows describe, or None if they are not a staff.

    Five lines, evenly spaced. Anything else means the column caught a system
    edge, a fold, or the staff above, and a ruler built from it would be worse
    than the fitted one.
    """
    if len(rows) != 5:
        return None
    gaps = [b - a for a, b in pairwise(rows)]
    if min(gaps) <= 0 or max(gaps) / min(gaps) > 1.25:
        return None
    return Staff(top=rows[0], spacing=sum(gaps) / len(gaps))


def read_wide_column(pixels: np.ndarray, staff: Staff, *, ink: int = 140,
                     column: float = COLUMN,
                     compass: tuple[int, int] | None = None) -> Reading | None:
    """Measure the notehead at the centre of a wide crop.

    The crop is wide so that :func:`staff_lines` can find the staff in its
    margins; the head is then measured in the notehead-wide strip at the
    centre, where its ledger lines are unmistakable. ``staff`` is the page fit
    and is used only where those margins do not yield five clean lines.
    """
    dark = pixels < ink
    printed = ruler(staff_lines(dark, staff.spacing))
    here = printed or staff
    half = max(2, round(column * here.spacing / 2))
    middle = dark.shape[1] // 2
    strip = dark[:, max(0, middle - half):middle + half]
    lines = printed_lines(strip, here.spacing)
    named = rule(lines, here)
    if named is None:
        return None
    within = None
    if compass is not None:
        high, low = min(compass), max(compass)
        within = (here.row(high) - here.spacing / 2,
                  here.row(low) + here.spacing / 2)
    band = head_band(strip, here.spacing, lines, within=within)
    if band is None:
        return None
    centre = (band[0] + band[1]) / 2
    anchor = min(named, key=lambda row: abs(row - centre))
    step = named[anchor] + (centre - anchor) / (here.spacing / 2)
    return Reading(step=round(step), offset=step - round(step),
                   lines=tuple(lines), rows=band,
                   ruled_by="printed" if printed is not None else "page",
                   counted=count_ledgers(named, band, here.spacing))


#: How wide a slice :func:`follow_lines` reads the five lines in, in spacings:
#: narrow enough that a slanting line stays in a few rows of pixels, wide enough
#: that its margins reach past a notehead.
FOLLOW_SLICE = 3.0


@dataclass(frozen=True)
class Followed:
    """A staff's five lines as printed, column by column across a crop."""

    tops: np.ndarray        # the top line's row in every column
    spacings: np.ndarray    # the distance between lines in every column
    columns: int            # how many slices actually yielded five lines

    def row(self, step: float, column: int) -> float:
        column = min(max(column, 0), len(self.tops) - 1)
        return float(self.tops[column] + step * self.spacings[column] / 2)


def _five(rows: list[float], spacing: float) -> list[Staff]:
    """Every run of five evenly spaced rows among ``rows``: the staves they could be.

    A slice can catch a beam, a ledger line or a line of the next staff as well
    as its own five, so the five are looked for rather than taken as the list.
    """
    out: list[Staff] = []
    for first in rows:
        five = [first]
        for k in range(1, 5):
            near = min(rows, key=lambda row: abs(row - (first + k * spacing)))
            if abs(near - (first + k * spacing)) > 0.2 * spacing:
                break
            five.append(near)
        staff = ruler(five) if len(five) == 5 else None
        if staff is not None:
            out.append(staff)
    return out


def follow_lines(pixels: np.ndarray, staff: Staff, *,
                 slice_spacings: float = FOLLOW_SLICE) -> Followed | None:
    """Where the staff's own lines run, slice by slice across the crop.

    The page fit is one straight line - or one gentle curve - through a whole
    system. A handwritten part on staff paper photographed with a phone slants
    and bows more than that: the fitted ruler can be a whole step out at one
    end of a system, so that every guide names the note beside the one it
    crosses. Here each narrow slice finds its own five
    lines (:func:`staff_lines`), the five nearest the fitted staff are kept,
    and the columns between are interpolated. Slices where a stem, a beam or a
    slur hides a line are skipped rather than guessed. ``None`` when no slice
    yields five lines.

    The ink threshold is measured on the crop: staff paper is printed grey, and
    under room light lighter still at one edge than the other. Where that
    threshold leaves the lines in fewer than half the slices - pale staff
    paper under dark ink, which a threshold set between the ink and the paper
    puts on the paper's side - the crop is levelled and the lines are looked
    for as anything a sixth darker than the paper around them
    (:func:`~src.omr.binarize.faint_ink`), and whichever finds the lines in
    more slices is followed.
    """
    width = pixels.shape[1]
    low, paper = float(np.percentile(pixels, 2)), float(np.median(pixels))
    ink = min(225.0, max(110.0, low + 0.6 * (paper - low)))
    span = max(8, round(slice_spacings * staff.spacing))
    starts = list(range(0, max(1, width - span + 1), max(1, span // 2)))

    def fives_in(dark: np.ndarray) -> list[list[Staff]]:
        return [_five(staff_lines(dark[:, left:left + span], staff.spacing), staff.spacing)
                for left in starts]

    found = fives_in(pixels < ink)
    if sum(1 for here in found if here) < 0.5 * len(starts):
        from .binarize import faint_ink, flatten, smooth_rows

        smoothed = smooth_rows(pixels, max(3, round(0.5 * staff.spacing)))
        flat = flatten(smoothed, block=max(16, round(3 * staff.spacing)))
        pale = fives_in(faint_ink(pixels, flat=flat))
        if sum(1 for here in pale if here) > sum(1 for here in found if here):
            found = pale
    # Follow the staff from the slice nearest where it is expected, outwards:
    # each slice takes the five lines nearest the ones just accepted, so a staff
    # that climbs several spaces across a long crop is followed, and a slice
    # that only found the staff above or below - or a beam - is skipped.
    seeds = [(abs(candidate.top - staff.top), index)
             for index, candidates in enumerate(found) for candidate in candidates]
    if not seeds:
        return None
    distance, seed = min(seeds)
    if distance > 2.5 * staff.spacing:
        return None
    chosen: dict[int, Staff] = {
        seed: min(found[seed], key=lambda candidate: abs(candidate.top - staff.top))}
    for direction in (1, -1):
        last = chosen[seed]
        index = seed + direction
        while 0 <= index < len(starts):
            near = [candidate for candidate in found[index]
                    if abs(candidate.top - last.top) <= 0.5 * staff.spacing]
            if near:
                last = min(near, key=lambda candidate: abs(candidate.top - last.top))
                chosen[index] = last
            index += direction
    order = sorted(chosen)
    centres = np.array([starts[index] + span / 2 for index in order])
    tops = np.array([chosen[i].top for i in order])
    gaps = np.array([chosen[i].spacing for i in order])
    columns = np.arange(width, dtype=float)
    return Followed(tops=_extend(columns, centres, tops),
                    spacings=np.interp(columns, centres, gaps),
                    columns=len(order))


def _extend(columns: np.ndarray, centres: np.ndarray, values: np.ndarray,
            *, reach: int = 4) -> np.ndarray:
    """Interpolate between the samples, and carry the slope on past the last ones.

    The lines cannot be followed right up to where a staff ends - a slice there
    holds lines on one side only - so the last few columns are filled in. Held
    level, they are wrong exactly where a photographed page bends most, at its
    edges; carried on along the slope of the last few samples, they follow it.
    """
    out = np.interp(columns, centres, values)
    if len(centres) < 2:
        return out
    for end in (0, -1):
        picked = slice(0, reach) if end == 0 else slice(-reach, None)
        xs, ys = centres[picked], values[picked]
        if len(xs) < 2:
            continue
        slope, intercept = np.polyfit(xs, ys, 1)
        beyond = columns < centres[0] if end == 0 else columns > centres[-1]
        out[beyond] = slope * columns[beyond] + intercept
    return out


def straighten(pixels: np.ndarray, followed: Followed, *, ink_free: int = 255
               ) -> tuple[np.ndarray, Staff]:
    """The crop resampled column by column so the staff runs straight.

    Every column is stretched and shifted vertically so that its own five
    lines - as :func:`follow_lines` found them - land on the same five rows:
    the median position and spacing of the crop. Columns keep their place, so
    a position across the page means what it meant before; only rows move. A
    curved photograph, a page scanned askew and a handwritten staff that bows
    then read like an engraved page, by every measurement that assumes the
    staff is straight. Rows the stretch reaches past the crop come out as
    paper.
    """
    height, width = pixels.shape
    top = float(np.median(followed.tops))
    spacing = float(np.median(followed.spacings))
    rows = np.arange(height, dtype=np.float32)[:, None]
    source = (followed.tops.astype(np.float32)[None, :]
              + (rows - top) * (followed.spacings.astype(np.float32)[None, :] / spacing))
    lower = np.floor(source)
    weight = source - lower
    lower = lower.astype(np.int64)
    inside = (lower >= 0) & (lower + 1 < height)
    first = np.clip(lower, 0, height - 1)
    second = np.clip(lower + 1, 0, height - 1)
    columns = np.arange(width)[None, :]
    values = (pixels[first, columns] * (1 - weight) + pixels[second, columns] * weight)
    out = np.where(inside, values, ink_free)
    return np.clip(np.round(out), 0, 255).astype(np.uint8), Staff(top=top, spacing=spacing)


__all__ = [
    "COLUMN",
    "DOUBT",
    "FOLLOW_SLICE",
    "LINE_THICK",
    "MARGIN",
    "SPAN",
    "Followed",
    "Reading",
    "count_ledgers",
    "follow_lines",
    "head_band",
    "printed_lines",
    "read_column",
    "read_wide_column",
    "rule",
    "ruler",
    "staff_lines",
    "straighten",
]
