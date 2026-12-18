"""Find the staves on a page, and measure where each one really sits.

Two independent problems live here, and both of them produce the same silent
error - a note read as its neighbour - so both are worth the care.

**Finding the staves.** Fitting a staff inside a small crop is not safe: a crop
holds beams that look like lines and often clips a line under a cluster of
noteheads, so the fit can anchor a line a third out and every pitch read from
that crop is then wrong, consistently and invisibly. The staves are therefore
found once on the whole page with a matched filter for "five lines one spacing
apart", where the evidence is overwhelming (:func:`find_staves`).

That filter sums the whole width of the page into one profile, and on an
engraved page that is its strength. On a page of handwriting it is its
weakness: the staff paper is printed pale, the lines wander, a dark border or a
shadow outweighs them in the sum, and the filter comes back with one staff the
size of the page or dozens a pixel apart. :func:`find_staves_locally` looks
instead where a staff line *is* a staff line - in narrow upright strips of the
page, where even a wandering line is straight enough - finds five evenly
spaced lines in each strip, and follows them from strip to strip across the
page. :func:`locate_staves` runs both and keeps the matched filter's geometry
wherever the strips confirm it, so an engraved page reads as it always did.

**Following them.** A printed staff is not straight. Even on a good
engraving, a staff's lines can drift by up to two diatonic steps between the
left margin and the right, differently for each staff on the page - so one row per
line for the whole width is not good enough either. :func:`refine` re-measures
the five lines inside the crop that is about to be read, and :func:`fit_drift`
turns a handful of those measurements into the line the staff actually follows.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

import numpy as np

from .runs import run_lengths


@dataclass(frozen=True)
class Staff:
    """One staff: the row of its top line, and the distance between lines."""

    top: float
    spacing: float

    @property
    def lines(self) -> list[float]:
        return [self.top + index * self.spacing for index in range(5)]

    def step(self, row: float) -> float:
        """A row of the raster as a diatonic position: 0 is the top line."""
        return (row - self.top) / (self.spacing / 2)

    def row(self, step: float) -> float:
        return self.top + step * self.spacing / 2


def ink_profile(pixels: np.ndarray, *, ink: int = 170) -> np.ndarray:
    return (pixels < ink).sum(axis=1).astype(float)


def estimate_spacing(profile: np.ndarray, *, low: int = 4, high: int = 40) -> float:
    """Recover the line spacing by autocorrelating the row-ink profile.

    The smallest strong lag rather than the strongest overall: a staff has four
    gaps of one spacing, so multiples of the true spacing correlate well too.
    """
    centred = profile - profile.mean()
    best, best_score = low, -1e18
    for lag in range(low, high + 1):
        score = float((centred[:-lag] * centred[lag:]).sum())
        if score > best_score * 1.05:
            best, best_score = lag, score
    return float(best)


def levelled_profile(mask: np.ndarray, *, strips: int = 16, steepest: float = 0.03,
                     slopes: int = 61) -> np.ndarray:
    """The row profile of the page as if it were level.

    A page photographed or scanned a little askew puts every staff on a slope,
    and summing ink along rows then smears each line over several rows - a
    whole staff space on a phone photo of a part, which moves the staff a line.
    Instead of rotating the image, the profile is built from vertical strips
    and the strips are shifted against each other by each candidate slope; the
    slope whose lines line up best (the sharpest profile) wins, and the profile
    it gives is the page as seen along that slope, centred on the middle of the
    page. The idea is the one MuseScore 3's own reader used.
    """
    height, width = mask.shape
    edges = np.linspace(0, width, strips + 1).astype(int)
    centres = (edges[:-1] + edges[1:]) / 2 - width / 2
    parts = [mask[:, a:b].sum(axis=1).astype(float) for a, b in pairwise(edges) if b > a]
    rows = np.arange(height, dtype=float)
    best, best_score = None, -1.0
    for slope in np.linspace(-steepest, steepest, slopes):
        total = np.zeros(height)
        for part, centre in zip(parts, centres, strict=False):
            # the strip's lines sit ``slope * centre`` rows lower than at the middle
            total += np.interp(rows + slope * centre, rows, part, left=0.0, right=0.0)
        score = float((total * total).sum())
        if score > best_score:
            best, best_score = total, score
    return best if best is not None else mask.sum(axis=1).astype(float)


def find_staves(pixels: np.ndarray, *, spacing: float | None = None,
                ink: int = 170, mask: np.ndarray | None = None
                ) -> tuple[list[Staff], float]:
    """Every five-line staff on the page, top to bottom.

    The matched filter scores an alignment by the *weakest* of its five rows,
    not their sum: a sum is happy with four strong lines and one absent, which
    is exactly how an alignment ends up a line out. The winner is then compared
    with the two alignments one line either side, and the one whose five rows
    are inked while the rows just outside them are not wins - without that
    second test an alignment one line off still scores well, because four of its
    five rows are real lines.
    """
    if mask is not None:
        # an ink mask decided locally (src/omr/binarize.py): the profile and the
        # spacing then hold on a page lit unevenly, or tilted
        profile = levelled_profile(mask)
        if spacing is None:
            from .binarize import measure_scale

            scale = measure_scale(mask)
            spacing = scale.spacing if scale is not None else None
    else:
        profile = ink_profile(pixels, ink=ink)
    step = estimate_spacing(profile) if spacing is None else float(spacing)
    height = len(profile)
    if height < int(4 * step) + 2:
        return [], step

    scores = np.full(height, -1.0)
    for y in range(0, height - int(4 * step) - 1):
        scores[y] = min(profile[int(round(y + index * step))] for index in range(5))

    apart = int(round(5.5 * step))
    chosen: list[int] = []
    for candidate in np.argsort(scores)[::-1]:
        if scores[candidate] <= 0:
            break
        if all(abs(candidate - taken) >= apart for taken in chosen):
            chosen.append(int(candidate))
    if not chosen:
        return [], step
    chosen.sort()

    # A staff scores far above the page average; keep the peaks that stand out.
    strongest = max(scores[y] for y in chosen)
    kept = [y for y in chosen if scores[y] >= 0.10 * strongest]

    def contrast(y: int) -> float:
        inside = [profile[int(round(y + index * step))] for index in range(5)]
        outside = []
        for offset in (-1, 5):
            row = int(round(y + offset * step))
            if 0 <= row < height:
                outside.append(profile[row])
        return min(inside) - (max(outside) if outside else 0.0)

    refined: list[int] = []
    for y in kept:
        candidates = [y]
        for delta in (-1, 1):
            shifted = int(round(y + delta * step))
            if 0 <= shifted < height - int(4 * step) - 1:
                candidates.append(shifted)
        refined.append(max(candidates, key=contrast))

    unique: list[int] = []
    for y in sorted(refined):
        if not unique or y - unique[-1] >= apart:
            unique.append(y)
    return [Staff(top=float(y), spacing=step) for y in unique], step


# ------------------------------------------------------------ found locally
#: Breaks this many pixels long in a pale line, scanned as dashes, are bridged.
BRIDGE = 2
#: Strips this many spaces wide: narrow enough that a wandering or tilted line
#: stays within a few rows inside one, wide enough to reach past a notehead.
STRIP = 4.0
#: A row of a strip is a line where this share of the strip is line pixels.
STRIP_COVER = 0.3
#: Five rows are one staff when no gap between them differs from another by
#: more than this ratio.
EVEN = 1.35
#: Followed from strip to strip, a staff may move this much of a space.
FOLLOW = 0.5
#: And skip this many strips where a beam, a slur or a smudge hides its lines.
SKIP = 4
#: A staff is followed across at least this many strips, and this many spaces.
LEAST_STRIPS = 3
LEAST_SPAN = 6.0
#: The staves of one page agree on their size: a staff whose spacing is
#: outside these shares of the page's is something else.
SIZES = (0.7, 1.4)


def _bridge_rows(mask: np.ndarray, gap: int) -> np.ndarray:
    """``mask`` with gaps of up to ``gap`` pixels along each row filled in.

    A pale line scanned at a low resolution breaks into dashes; bridging the
    dashes gives the run back the length that tells a line from a note.
    """
    if gap < 1:
        return mask
    width = mask.shape[1]
    index = np.arange(width, dtype=np.int32)[None, :]
    before = np.maximum.accumulate(np.where(mask, index, -(2 * width)), axis=1)
    after = np.minimum.accumulate(np.where(mask, index, 3 * width)[:, ::-1],
                                  axis=1)[:, ::-1]
    return mask | ((after - before) <= gap + 1)


def line_pixels(mask: np.ndarray, *, length: float, thickness: float,
                gap: int = 1) -> np.ndarray:
    """The ink of ``mask`` that could be a staff line: long across, thin down.

    A pixel stays when the horizontal run through it - after gaps of ``gap``
    pixels are bridged - is at least ``length`` long, and the vertical run
    through it at most ``thickness``. A notehead, a beam, a stem, the letters of
    a title and a dark border around a scan all fail one test or the other; the
    staff lines, a ledger line here and there and the flat top of a slur pass.
    """
    across = run_lengths(_bridge_rows(mask, gap), axis=1)
    down = run_lengths(mask, axis=0)
    return mask & (across >= length) & (down <= thickness)


def _column_runs(mask: np.ndarray, columns: int = 400) -> tuple[np.ndarray, np.ndarray]:
    """In evenly spaced columns: every run's length, and each run's distance to the next."""
    width = mask.shape[1]
    lengths: list[np.ndarray] = []
    distances: list[np.ndarray] = []
    for x in np.unique(np.linspace(0, width - 1, min(columns, width)).astype(int)):
        column = mask[:, x].astype(np.int8)
        change = np.flatnonzero(np.diff(np.concatenate(([0], column, [0]))))
        if change.size < 2:
            continue
        starts, ends = change[0::2], change[1::2]
        lengths.append(ends - starts)
        distances.append(np.diff((starts + ends - 1) / 2.0))
    if not lengths:
        return np.zeros(0, dtype=int), np.zeros(0)
    return np.concatenate(lengths), np.concatenate(distances)


def _commonest(values: np.ndarray, low: float, high: float) -> float | None:
    """The commonest whole value in ``[low, high]``, refined by its two neighbours."""
    values = np.round(np.asarray(values)).astype(int)
    values = values[(values >= low) & (values <= high)]
    if values.size < 20:
        return None
    counts = np.bincount(values).astype(float)
    peak = int(np.argmax(counts))
    first, last = max(int(np.ceil(low)), peak - 1), min(len(counts) - 1, peak + 1)
    window = counts[first:last + 1]
    return float((np.arange(first, last + 1) * window).sum() / max(window.sum(), 1.0))


@dataclass
class _Lines:
    """One ink mask's evidence for staff lines: the pixels that could be lines,
    their thickness, and the distance from each run of them to the next below."""

    pixels: np.ndarray
    thickness: float
    distances: np.ndarray


def _lines_of(mask: np.ndarray) -> _Lines | None:
    """The line pixels of one mask, measured before the staff size is known.

    The run has to be long against the page - a sixtieth of its width, two or
    three spaces on any page of music, with breaks of :data:`BRIDGE` pixels
    bridged - and thin against the pen: at most three times the commonest
    upright run of ink, which is a line's or a stroke's width. A beam or a
    blot that still passes is thicker than a line in the strip profile, and
    is dropped there.
    """
    height, width = mask.shape
    lengths, _ = _column_runs(mask)
    pen = _commonest(lengths, 1, max(4, height // 50)) or 2.0
    lines = line_pixels(mask, length=max(8, width // 60),
                        thickness=max(4, round(3 * pen)), gap=BRIDGE)
    lengths, distances = _column_runs(lines)
    thickness = _commonest(lengths, 1, max(4, height // 50))
    if thickness is None:
        return None
    return _Lines(pixels=lines, thickness=thickness,
                  distances=distances[distances >= max(3.0, 2 * thickness)])


def _strip_rows(lines: np.ndarray, spacing: float
                ) -> tuple[np.ndarray, list[list[tuple[float, float]]]]:
    """Each strip's centre, and the rows in it where a line runs, with their strength.

    A strip's profile is how much of each row is line pixels, summed over three
    rows so that a line tilted across the strip still counts in full. A row
    group thicker than half a space is a beam or a blot and is skipped.
    """
    width = lines.shape[1]
    wide = int(max(16, min(round(STRIP * spacing), width // 12)))
    count = max(1, width // wide)
    edges = np.linspace(0, width, count + 1).astype(int)
    cover = (np.add.reduceat(lines.astype(np.float32), edges[:-1], axis=1)
             / np.diff(edges)[None, :])
    summed = cover.copy()
    summed[1:] += cover[:-1]
    summed[:-1] += cover[1:]
    summed = np.minimum(summed, 1.0)
    thickest = max(3.0, 0.5 * spacing) + 2
    found: list[list[tuple[float, float]]] = []
    for strip in range(count):
        rows = np.flatnonzero(summed[:, strip] >= STRIP_COVER)
        here: list[tuple[float, float]] = []
        if rows.size:
            breaks = np.flatnonzero(np.diff(rows) > 1)
            for first, last in zip(np.concatenate(([0], breaks + 1)),
                                   np.concatenate((breaks, [rows.size - 1])), strict=True):
                top, bottom = int(rows[first]), int(rows[last])
                if bottom - top + 1 > thickest:
                    continue
                weight = cover[top:bottom + 1, strip]
                span = np.arange(top, bottom + 1)
                centre = (float((span * weight).sum() / weight.sum()) if weight.sum() > 0
                          else (top + bottom) / 2.0)
                here.append((centre, float(summed[top:bottom + 1, strip].max())))
        found.append(here)
    return (edges[:-1] + edges[1:]) / 2.0, found


def _fives(rows: list[tuple[float, float]], spacing: float
           ) -> list[tuple[float, float, float]]:
    """Every five of ``rows`` evenly spaced about ``spacing`` apart: ``(top, gap, strength)``.

    A strip can hold a ledger line or a beam's edge as well as the staff, so
    two fives one line apart may both be returned; following them across the
    page is what decides between them.
    """
    centres = [row for row, _ in rows]
    out: list[tuple[float, float, float]] = []
    for first, start in enumerate(centres):
        for second in range(first + 1, len(centres)):
            gap = centres[second] - start
            if gap < 0.7 * spacing:
                continue
            if gap > 1.4 * spacing:
                break
            chosen = [first, second]
            for _ in range(3):
                step = (centres[chosen[-1]] - start) / (len(chosen) - 1)
                want = centres[chosen[-1]] + step
                reach = 0.2 * step + 1
                near = [k for k in range(chosen[-1] + 1, len(centres))
                        if abs(centres[k] - want) <= reach]
                if not near:
                    break
                chosen.append(min(near, key=lambda k: abs(centres[k] - want)))
            if len(chosen) < 5:
                continue
            gaps = np.diff([centres[k] for k in chosen])
            if gaps.max() / gaps.min() > EVEN:
                continue
            out.append((start, float(gaps.mean()), sum(rows[k][1] for k in chosen)))
    return out


@dataclass
class _Track:
    """One staff followed across the strips: ``(strip, x, top, spacing, strength)``."""

    points: list[tuple[int, float, float, float, float]] = field(default_factory=list)

    @property
    def spacing(self) -> float:
        return float(np.median([point[3] for point in self.points]))

    @property
    def span(self) -> float:
        return self.points[-1][1] - self.points[0][1]

    @property
    def support(self) -> tuple[int, float]:
        return len(self.points), sum(point[4] for point in self.points)

    def top_at(self, x: float) -> float:
        """The top line's row at column ``x``: between the strips, or carried on past them."""
        xs = np.array([point[1] for point in self.points])
        tops = np.array([point[2] for point in self.points])
        if xs[0] <= x <= xs[-1] or len(xs) < 2:
            return float(np.interp(x, xs, tops))
        near = slice(0, 6) if x < xs[0] else slice(-6, None)
        slope, start = np.polyfit(xs[near], tops[near], 1)
        return float(slope * x + start)

    def predict(self, x: float) -> float:
        last = self.points[-1]
        if len(self.points) < 3:
            return last[2]
        recent = self.points[-6:]
        slope = np.polyfit([point[1] for point in recent], [point[2] for point in recent], 1)[0]
        return float(last[2] + slope * (x - last[1]))


def _follow(centres: np.ndarray, fives: list[list[tuple[float, float, float]]]
            ) -> list[_Track]:
    """Chain the fives of neighbouring strips into staves, left to right.

    A five joins the staff whose course - carried on along its recent slope -
    passes within :data:`FOLLOW` of a space of it, with a spacing within a
    fifth of the staff's; each staff takes one five per strip, the nearest
    first. A staff may skip :data:`SKIP` strips; a five no staff takes starts
    one of its own.
    """
    tracks: list[_Track] = []
    for strip, (x, here) in enumerate(zip(centres, fives, strict=True)):
        pairs = []
        for t, track in enumerate(tracks):
            last = track.points[-1]
            if strip - last[0] > SKIP:
                continue
            expected = track.predict(float(x))
            for c, (top, gap, _strength) in enumerate(here):
                cost = abs(top - expected)
                if cost <= FOLLOW * last[3] and abs(gap - last[3]) <= 0.2 * last[3]:
                    pairs.append((cost, c, t))
        taken_fives: set[int] = set()
        taken_tracks: set[int] = set()
        for _cost, c, t in sorted(pairs):
            if c in taken_fives or t in taken_tracks:
                continue
            taken_fives.add(c)
            taken_tracks.add(t)
            top, gap, strength = here[c]
            tracks[t].points.append((strip, float(x), top, gap, strength))
        for c, (top, gap, strength) in enumerate(here):
            if c not in taken_fives:
                tracks.append(_Track([(strip, float(x), top, gap, strength)]))
    return tracks


def _distance(one: _Track, other: _Track) -> float:
    """How close two followed staves come, top line to top line, where both run."""
    shared = [point[1] for point in one.points
              if other.points[0][1] <= point[1] <= other.points[-1][1]]
    if not shared:
        middle = (one.points[0][1] + one.points[-1][1]) / 2
        return abs(one.top_at(middle) - other.top_at(middle))
    return min(abs(one.top_at(x) - other.top_at(x)) for x in shared)


def find_staves_locally(masks: Sequence[np.ndarray]) -> tuple[list[Staff], float]:
    """Every staff on the page, found strip by strip; and the page's spacing.

    ``masks`` are ink masks of the same page decided different ways: one rule
    keeps dark ink, another pale lines (:func:`~src.omr.binarize.faint_ink`,
    :func:`~src.omr.binarize.ridge_ink`). Each is searched on its own and the
    staves they find are pooled, so a staff any one of them sees is found.

    In each mask, the pixels that could be staff lines are kept
    (:func:`line_pixels`), the page is cut into upright strips a few spaces
    wide, and in every strip the rows where a line runs are listed. Five of
    them evenly spaced are a staff *in that strip*; the fives of neighbouring
    strips are then chained into staves across the page (:func:`_follow`).

    What comes back has passed three tests a real staff passes:

    * it was followed across at least :data:`LEAST_STRIPS` strips and
      :data:`LEAST_SPAN` spaces - a beam, a row of ledger lines or a slur does
      not keep five lines for that long;
    * it does not overlap a staff followed further: two fives one line apart,
      one of them using a ledger line, are one staff and the longer wins;
    * its spacing is within :data:`SIZES` of the page's, which is the spacing
      of most of what was found.

    The spacing itself is the commonest distance from one run of line pixels
    to the next below it, down a column, over every mask - the one distance a page of music repeats
    four times on every staff in every column.

    Each staff is returned with its top line's row at the middle of the page,
    as :func:`levelled_profile` places it, and its own spacing.
    """
    staves, spacing, _ = _found_locally(masks)
    return staves, spacing


def _found_locally(masks: Sequence[np.ndarray]
                   ) -> tuple[list[Staff], float, list[_Track]]:
    """:func:`find_staves_locally`, with every staff followed however briefly."""
    if not masks:
        return [], 0.0, []
    height, width = masks[0].shape
    evidence = [lines for lines in map(_lines_of, masks) if lines is not None]
    if not evidence:
        return [], 0.0, []
    spacing = _commonest(np.concatenate([lines.distances for lines in evidence]),
                         3, height // 8)
    if spacing is None:
        return [], 0.0, []
    tracks: list[_Track] = []
    for lines in evidence:
        centres, rows = _strip_rows(lines.pixels, spacing)
        tracks += _follow(centres, [_fives(found, spacing) for found in rows])
    candidates = [track for track in tracks
                  if len(track.points) >= LEAST_STRIPS and track.span >= LEAST_SPAN * spacing]
    candidates.sort(key=lambda track: track.support, reverse=True)
    kept: list[_Track] = []
    for track in candidates:
        if all(_distance(track, other) >= 4.5 * max(track.spacing, other.spacing)
               for other in kept):
            kept.append(track)
    if not kept:
        return [], spacing, tracks
    sizes = np.array([track.spacing for track in kept])
    weights = np.array([len(track.points) for track in kept], dtype=float)
    order = np.argsort(sizes)
    total = np.cumsum(weights[order])
    page = float(sizes[order][int(np.searchsorted(total, total[-1] / 2))])
    staves = [Staff(top=track.top_at(width / 2), spacing=track.spacing)
              for track in kept if SIZES[0] * page <= track.spacing <= SIZES[1] * page]
    return sorted(staves, key=lambda staff: staff.top), page, tracks


#: A page at least this many pixels each way is searched at half resolution
#: first, and kept there when its staves are at least :data:`POOL_SPACING`
#: pooled pixels apart.
POOL_FROM = 1600
POOL_SPACING = 7.0


def _pool(image: np.ndarray, reduce: Callable[..., np.ndarray]) -> np.ndarray:
    """``image`` at half resolution, each pixel ``reduce`` of the two by two it covers.

    The minimum for a grey page and the maximum (any) for an ink mask: either
    way a line one pixel thick survives the halving.
    """
    height, width = image.shape
    tiles = image[:height - height % 2, :width - width % 2]
    return reduce(tiles.reshape(height // 2, 2, width // 2, 2), axis=(1, 3))


def locate_staves(pixels: np.ndarray, mask: np.ndarray | None = None
                  ) -> tuple[list[Staff], float]:
    """Every staff on the page: the matched filter where the strips confirm it.

    ``mask`` is the page's ink decided locally (:func:`~src.omr.binarize.ink_mask`).
    Both finders are run. :func:`find_staves` - the matched filter over the
    whole page - is precise on an engraved page; :func:`find_staves_locally`
    is the one that holds on a page of handwriting, and it is searched on
    three masks: ``mask``, faint ink against the levelled paper, and thin
    ridges of the levelled page (:mod:`src.omr.binarize`).

    The staves found strip by strip decide **which** staves there are. Where
    the matched filter found the same staff - its top within half a space and
    its spacing within a sixth - its geometry is kept, so the staves of a page
    both finders read alike do not move. A staff only the strips found is
    added. A staff only the matched filter found is kept if it overlaps none
    found strip by strip and five lines were seen where it says in at least
    two strips - a short staff the strips could not follow far enough - and
    dropped otherwise: it is then a line out, a smear between two staves or
    the edge of the scan. When the matched filter measured another spacing
    altogether - lines a pixel apart, or one staff the size of the page - none
    of its staves are used. When the strips find nothing at all the matched
    filter's answer stands, as before.

    Returns the staves top to bottom and the page's spacing: the matched
    filter's when any of its staves were kept, else the strips'.
    """
    from .binarize import faint_ink, flatten, ridge_ink, smooth_rows

    if mask is not None:
        old, old_spacing = find_staves(pixels, mask=mask)
        if not old:
            old, old_spacing = find_staves(pixels)
    else:
        old, old_spacing = find_staves(pixels)

    def search(grey: np.ndarray, dark: np.ndarray | None, factor: int
               ) -> tuple[list[Staff], float, list[float]]:
        flat = flatten(smooth_rows(grey, max(3, grey.shape[1] // 250)))
        faint = faint_ink(grey, flat=flat)
        depth = _commonest(_column_runs(faint)[0], 1, max(4, grey.shape[0] // 50)) or 2.0
        masks = [m for m in (dark, faint, ridge_ink(flat, int(np.ceil(depth)) + 1))
                 if m is not None]
        found, spacing, tracks = _found_locally(masks)
        middle = grey.shape[1] / 2
        # back in the page's own pixels: pooled row r is rows factor*r and on
        seen = [factor * track.top_at(middle) + (factor - 1) / 2 for track in tracks
                if len(track.points) >= 2]
        return ([Staff(top=factor * staff.top + (factor - 1) / 2,
                       spacing=factor * staff.spacing) for staff in found],
                factor * spacing, seen)

    # A page of large staves is searched at half the resolution, which keeps
    # every line - a pooled pixel is ink where any of its four is - at a
    # quarter of the cost; a page of small staves, at its own.
    new: list[Staff] = []
    seen_tops: list[float] = []
    spacing = 0.0
    if min(pixels.shape) >= POOL_FROM:
        new, spacing, seen_tops = search(_pool(pixels, np.min),
                                         None if mask is None else _pool(mask, np.max), 2)
    if spacing < 2 * POOL_SPACING:
        new, spacing, seen_tops = search(pixels, mask, 1)
    if not new:
        return old, old_spacing
    if abs(old_spacing - spacing) > spacing / 6:
        # the matched filter measured another staff size altogether: its staves
        # are lines a pixel apart, or one staff the size of the page
        old = []

    def same(one: Staff, other: Staff) -> bool:
        return (abs(one.top - other.top) <= 0.5 * other.spacing
                and abs(one.spacing - other.spacing) <= other.spacing / 6)

    def overlaps(one: Staff, other: Staff) -> bool:
        return abs(one.top - other.top) < 4.5 * max(one.spacing, other.spacing)

    def seen(staff: Staff) -> bool:
        # five lines in at least two strips, where the matched filter put them
        return any(abs(top - staff.top) <= 0.5 * staff.spacing for top in seen_tops)

    kept_old = [staff for staff in old if any(same(staff, found) for found in new)]
    kept_old += [staff for staff in old if staff not in kept_old and seen(staff)
                 and not any(overlaps(staff, found) for found in new)]
    added = [found for found in new
             if not any(overlaps(found, staff) for staff in kept_old)]
    staves = sorted(kept_old + added, key=lambda staff: staff.top)
    return staves, (old_spacing if kept_old else spacing)


def line_cover(pixels: np.ndarray, spacing: float, *, ink: int = 160
               ) -> np.ndarray:
    """For every row, how much of it a long horizontal run covers.

    A staff line runs the width of the system and nothing else on the page does.
    A beam is long and horizontal too - four of them stacked under a run of
    sixty-fourths span a fifth of a bar - so the run has to be long, and the
    crop wide enough for that to mean something: a window one note wide cannot
    tell a line from a beam that crosses it end to end.
    """
    dark = pixels < ink
    reach = min(3.0 * spacing, 0.85 * pixels.shape[1])
    return (run_lengths(dark, axis=1) > reach).mean(axis=1)


def line_rows(pixels: np.ndarray, spacing: float, *, ink: int = 160,
              cover: float = 0.45) -> list[float]:
    """Every row a staff line runs along, as the centre of its band."""
    across = line_cover(pixels, spacing, ink=ink)
    found = np.flatnonzero(across > cover)
    runs: list[list[int]] = []
    for row in found:
        if runs and row - runs[-1][-1] <= max(2, int(0.15 * spacing)):
            runs[-1].append(int(row))
        else:
            runs.append([int(row)])
    return [float(np.average(run, weights=across[run])) for run in runs]


def refine(pixels: np.ndarray, top: float, spacing: float, *, ink: int = 160,
           reach: float = 1.2) -> tuple[float, float]:
    """Re-measure the five lines inside this crop, near where they are expected.

    Five evenly spaced rows are fitted to the coverage profile by trying every
    shift and spacing in range and keeping the best total. Matching all five at
    once is what makes it safe: the same five rows shifted by one line fit just
    as evenly, and are told apart only by the sixth row being no staff line and
    so covering less. Choosing wrongly there would move the ruler a whole step,
    which is worse than not correcting it at all - so a match that is not clearly
    five lines leaves the geometry alone.
    """
    across = line_cover(pixels, spacing, ink=ink)
    height = across.size

    def sampled(rows: np.ndarray) -> float:
        total = 0.0
        for row in rows:
            index = int(round(row))
            if not 0 <= index < height:
                return -1.0
            low, high = max(0, index - 1), min(height, index + 2)
            total += float(across[low:high].max())
        return total

    best, score = (float(top), float(spacing)), -1.0
    for stretch in np.arange(0.95, 1.0501, 0.01):
        step = spacing * stretch
        for shift in np.arange(-reach, reach + 0.0001, 0.02) * spacing:
            rows = top + shift + step * np.arange(5)
            total = sampled(rows)
            if total > score:
                score, best = total, (float(rows[0]), float(step))
    if score < 3.5:
        return float(top), float(spacing)

    # Polish: each line's own centre of gravity, then a straight line through
    # the five. The grid above lands within a pixel; this takes out that pixel.
    anchor, step = best
    rows = []
    for index in range(5):
        want = anchor + index * step
        low = int(max(0, want - 0.25 * step))
        high = int(min(height, want + 0.25 * step + 1))
        window = across[low:high]
        if window.size == 0 or window.max() <= 0:
            return best
        weight = np.maximum(window - 0.5 * window.max(), 0)
        rows.append(float((weight * np.arange(low, low + window.size)).sum()
                          / weight.sum()))
    slope, intercept = np.polyfit(np.arange(5), rows, 1)
    return float(intercept), float(slope)


def fit_drift(samples: list[tuple[float, float]], *,
              tolerance: float = 0.30) -> tuple[float, float]:
    """A straight line through the offsets measured across a page, in steps.

    Returns ``(a, b)`` so that the offset at fraction ``x`` is ``a + b * x``.

    A line rather than a measurement per bar, because a measurement can be
    wrong: under a bar thick with beams :func:`refine` sometimes picks the wrong
    five rows, and a single bad sample would move that bar's ruler a whole step.
    The drift itself is smooth, so the line is fitted on whichever samples agree
    - every pair is tried and the one with the most inliers wins - and the ones
    that do not agree are dropped.
    """
    if len(samples) < 2:
        return 0.0, 0.0
    best: tuple[list[tuple[float, float]], float, float] | None = None
    for first in range(len(samples)):
        for second in range(first + 1, len(samples)):
            (x1, y1), (x2, y2) = samples[first], samples[second]
            if x2 == x1:
                continue
            slope = (y2 - y1) / (x2 - x1)
            start = y1 - slope * x1
            inliers = [item for item in samples
                       if abs(start + slope * item[0] - item[1]) <= tolerance]
            if best is None or len(inliers) > len(best[0]):
                best = (inliers, start, slope)
    inliers, start, slope = best or ([], 0.0, 0.0)
    if len(inliers) >= 4:
        xs = np.array([item[0] for item in inliers])
        ys = np.array([item[1] for item in inliers])
        slope, start = (float(value) for value in np.polyfit(xs, ys, 1))
    elif len(inliers) < 3:
        return 0.0, 0.0
    return float(start), float(slope)
