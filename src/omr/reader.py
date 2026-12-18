"""Read one staff of one page: the measurement layer the client reads against.

Nothing here decides what a note *is*. It reports where the ink sits, how
confident that reading is, and what pitch a head at that position would be in
the clef it was told about - the arithmetic a reader would otherwise do by
counting ledger lines a thousand times. Durations, accidentals, voices and
beams are left to the client, which can see the page.

The two things it does insist on are the two that produce silent errors:

* the staves are found on the whole page, not inside the crop being read;
* the staff's drift across the page is measured and applied, so a note near a
  margin is not read as its neighbour.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path

import numpy as np

from . import barlines as barline_finder
from . import repeats as repeat_finder
from .binarize import ink_mask
from .heads import (
    MIN_SCORE,
    SMALL_TALL,
    SMALL_WIDE,
    clean,
    decode,
    head_maps,
    onsets,
    profile,
)
from .pitch import position_pitch
from .raster import PROBE_DPI, READ_DPI, PageSource, Raster
from .runs import run_lengths
from .staves import Staff, fit_drift, locate_staves, refine

DRIFT_WINDOWS = 7
DRIFT_WIDTH = 0.12


@dataclass(frozen=True)
class Onset:
    """One place along the staff where something is struck."""

    x: float
    steps: tuple[int, ...]
    pitches: tuple[str, ...]
    fills: tuple[float, ...]
    stem: str | None = None       # "up", "down", or None: no stem leaves the heads

    def as_dict(self) -> dict:
        out = {"x": round(self.x, 5), "steps": list(self.steps),
               "pitches": list(self.pitches),
               "fills": [round(value, 2) for value in self.fills]}
        out["stem"] = self.stem
        return out


@dataclass
class StaffCrop:
    """A rendered crop with the staff geometry that belongs to it."""

    raster: Raster
    staff: Staff


#: Inches between two lines of a printed part's staff (a 7 mm staff).
STAFF_SPACE_INCHES = 0.069


def enlarge(pixels: np.ndarray, factor: float) -> np.ndarray:
    """``pixels`` resampled ``factor`` times larger, with the contrast stretched.

    For looking at, not measuring: bilinear, so a line stays a line, and the
    grey of a photograph spread over the full range so its ink reads as ink.
    """
    height, width = pixels.shape
    rows = np.clip((np.arange(round(height * factor)) + 0.5) / factor - 0.5, 0, height - 1)
    cols = np.clip((np.arange(round(width * factor)) + 0.5) / factor - 0.5, 0, width - 1)
    r0, c0 = rows.astype(int), cols.astype(int)
    r1, c1 = np.minimum(r0 + 1, height - 1), np.minimum(c0 + 1, width - 1)
    wr, wc = (rows - r0)[:, None], (cols - c0)[None, :]
    grey = pixels.astype(np.float32)
    top = grey[r0][:, c0] * (1 - wc) + grey[r0][:, c1] * wc
    bottom = grey[r1][:, c0] * (1 - wc) + grey[r1][:, c1] * wc
    resampled = top * (1 - wr) + bottom * wr
    low, high = np.percentile(resampled, (2, 98))
    if high > low:
        resampled = (resampled - low) * (255.0 / (high - low))
    return np.clip(resampled, 0, 255).astype(np.uint8)


def enlargement(spacing: float, dpi: int, *, most: float = 8.0) -> float:
    """How much to enlarge a picture whose staff spaces are ``spacing`` pixels.

    A PDF is rendered at the resolution asked for, so its staff spaces already
    measure what ``dpi`` gives and the answer is 1. A photograph keeps the
    camera's pixels whatever is asked: a phone picture of a part leaves about
    ten between two lines, too few to tell a line from a space by eye. It is
    enlarged until a space measures what the same part printed would at
    ``dpi``, at most ``most`` times.
    """
    if spacing <= 0:
        return 1.0
    factor = dpi * STAFF_SPACE_INCHES / spacing
    return min(most, factor) if factor > 1.25 else 1.0


def enlarged(crop: StaffCrop, dpi: int) -> StaffCrop:
    """``crop`` enlarged by :func:`enlargement`, its geometry scaled with it."""
    factor = enlargement(crop.staff.spacing, dpi)
    if factor == 1.0:
        return crop
    raster = crop.raster
    pixels = enlarge(raster.pixels, factor)
    scaled = Raster(pixels=pixels, dpi=raster.dpi * factor,
                    origin=(round(raster.origin[0] * factor), round(raster.origin[1] * factor)),
                    page_pixels=(round(raster.page_pixels[0] * factor),
                                 round(raster.page_pixels[1] * factor)))
    staff = Staff(top=(crop.staff.top + 0.5) * factor - 0.5,
                  spacing=crop.staff.spacing * factor)
    return StaffCrop(raster=scaled, staff=staff)


def _band(crop: StaffCrop) -> tuple[int, int]:
    staff = crop.staff
    height = crop.raster.height
    return (max(0, int(round(staff.top))), min(height, int(round(staff.lines[-1])) + 1))


def _off_the_lines(crop: StaffCrop, rows: np.ndarray) -> np.ndarray:
    """The rows of ``rows`` clear of the five staff lines."""
    clear = 0.2 * crop.staff.spacing
    lines = np.array(crop.staff.lines)
    return rows[np.abs(rows[:, None] - lines[None, :]).min(axis=1) > clear]


def _crossed(dark: np.ndarray, crop: StaffCrop, x: float) -> bool:
    """Whether ink crosses between the two strokes of a double line at ``x``.

    A double bar has nothing between its strokes but the staff lines; a sharp
    drawn as two strokes has its crossbars there.
    """
    spacing = crop.staff.spacing
    centre = int(round(crop.raster.x_column(x)))
    reach = max(2, int(round(0.7 * spacing)))
    first, last = _band(crop)
    left, right = max(0, centre - reach), min(dark.shape[1], centre + reach + 1)
    window = dark[first:last, left:right]
    if window.size == 0:
        return False
    upright = window.mean(axis=0) >= 0.6
    columns = np.flatnonzero(upright)
    if columns.size < 2:
        return False
    gaps = np.flatnonzero(np.diff(columns) > 1)
    if gaps.size == 0:
        return False
    inner = slice(left + int(columns[gaps[0]]) + 1, left + int(columns[gaps[0] + 1]))
    rows = _off_the_lines(crop, np.arange(first, last))
    if rows.size == 0 or inner.stop <= inner.start:
        return False
    across = dark[rows, inner].all(axis=1)
    return bool(across.sum() >= 1)


def _empty_between(dark: np.ndarray, crop: StaffCrop, start: float, end: float, *,
                   after_double: bool = False) -> bool:
    """Whether nothing but the staff lines is written between two bar lines.

    A key or clef change standing just after the first line, with empty staff
    after it, is nothing written too: it announces a bar that is not there.
    """
    spacing = crop.staff.spacing
    left = int(round(crop.raster.x_column(start) + 0.6 * spacing))
    right = int(round(crop.raster.x_column(end) - 0.6 * spacing))
    if right - left < spacing:
        return False
    first = max(0, int(round(crop.staff.top - 2 * spacing)))
    last = min(dark.shape[0], int(round(crop.staff.lines[-1] + 2 * spacing)))
    rows = _off_the_lines(crop, np.arange(first, last))
    if rows.size == 0:
        return False
    # anything at all: a rest is small, and a stem thin
    busy = np.flatnonzero(dark[rows, left:right].mean(axis=0) > 0.02)
    if busy.size < 0.5 * spacing:
        return True
    # a key or clef change just after a double bar, and nothing after it
    return bool(after_double and busy[-1] < 3 * spacing and (right - left) > 5 * spacing)


class PageReader:
    """Measurement of one page of one document."""

    def __init__(self, source: PageSource | Path | str, page: int = 1, *,
                 probe_dpi: int = PROBE_DPI, read_dpi: int = READ_DPI,
                 cache_dir: Path | str | None = None) -> None:
        self.source = (source if isinstance(source, PageSource)
                       else PageSource(source, cache_dir=cache_dir))
        self.page = int(page)
        self.probe_dpi = int(probe_dpi)
        self.read_dpi = int(read_dpi)
        self._staves: list[Staff] | None = None
        self._spacing: float = 0.0
        self._drift: dict[int, tuple[float, float]] = {}
        self._probe_ink: np.ndarray | None = None
        self._lines: dict[int, tuple[list[dict], list[dict]]] = {}

    # ---------------------------------------------------------------- geometry
    @property
    def probe(self) -> Raster:
        return self.source.whole(self.page, dpi=self.probe_dpi)

    @property
    def probe_ink(self) -> np.ndarray:
        """The probe page's ink, decided locally; measured once."""
        if self._probe_ink is None:
            self._probe_ink = ink_mask(self.probe.pixels)
        return self._probe_ink

    @property
    def staves(self) -> list[Staff]:
        """Every five-line staff on the page, measured on the whole page."""
        if self._staves is None:
            # ink decided locally, so an unevenly lit photograph keeps its
            # lines; the matched filter where it is right, the staves followed
            # strip by strip where it is not (a page of handwriting)
            self._staves, self._spacing = locate_staves(self.probe.pixels,
                                                        mask=self.probe_ink)
        return self._staves

    def staff_space(self, raster: Raster) -> float:
        """The page's typical staff space, in the pixels of ``raster``; 0 with no staff."""
        if not self.staves:
            return 0.0
        return self._spacing * self._scale_of(raster)

    def _scale_of(self, raster: Raster) -> float:
        """How many of this raster's pixels make one of the probe's.

        For a PDF it is the ratio of the resolutions asked for. A page image
        is rendered at its own resolution whatever is asked for, so the ratio
        is taken from the pixels actually returned.
        """
        probe_height = self.probe.page_pixels[1]
        return raster.page_pixels[1] / probe_height if probe_height else 1.0

    def staff_at(self, index: int) -> Staff:
        staves = self.staves
        # counted from 0, top to bottom: a negative index would read the right
        # staff but check its bar lines against the wrong neighbours
        if not 0 <= index < len(staves):
            raise ValueError(
                f"page {self.page} has {len(staves)} staves (indices 0 to "
                f"{len(staves) - 1}); there is no staff {index}"
                if staves else f"no staff was found on page {self.page}"
            )
        return staves[index]

    def barlines(self, *, ink: float = 0.35) -> list[float]:
        """Every bar line the page prints, as fractions of the page width.

        Measured on the ink itself rather than laid out proportionally: bar
        widths on an engraved page follow the music, not the arithmetic, and a
        bar placed by proportion puts notes in the wrong bar near its edges.
        The count is the caller's guard - a threshold that returns one line per
        bar boundary has found the bar lines and nothing else.
        """
        staves = self.staves
        if not staves:
            return []
        pixels = self.probe.pixels
        height, width = pixels.shape
        top = int(max(0, staves[0].top))
        bottom = int(min(height, staves[-1].lines[-1]))
        band = pixels[top:bottom] < 160
        reach = band.sum(axis=0) / max(1, band.shape[0])
        close = 0.01 * width
        found: list[list[int]] = []
        for column in np.flatnonzero(reach > ink):
            if found and column - found[-1][-1] <= close:
                found[-1].append(int(column))
            else:
                found.append([int(column)])
        return [sum(run) / len(run) / width for run in found]

    def ink_threshold(self, index: int, *, left: float = 0.06,
                      right: float = 0.98, dpi: int | None = None) -> int:
        """How dark this page's ink actually is, measured on the page itself.

        :func:`~src.omr.heads.clean` defaults to a threshold that suits a scan
        whose ink is black. A page photographed under room light is grey, and
        at that default many of its noteheads are not ink at all and are lost.

        The ink sits in the dark tail of a crop and the paper at its median,
        and the valley between them is where the threshold belongs. Pass the
        result to :meth:`read` rather than changing the default - a darker scan
        is better served by the darker number, and a threshold chosen on one
        page should not quietly move on the next.
        """
        crop = self.crop(index, left, right, above=12, below=12, dpi=dpi)
        pixels = crop.raster.pixels
        dark = float(np.percentile(pixels, 5))
        paper = float(np.median(pixels))
        return int(round(min(210.0, max(110.0, dark + 0.35 * (paper - dark)))))

    def staff_barlines(self, index: int, *, ink: float = 0.9,
                       join: float = 0.006) -> list[float]:
        """The bar lines of **one** staff, as fractions of the page width.

        :meth:`barlines` looks for ink running from the top staff of the page
        to the bottom, which is what a full score prints. A part prints one
        staff per system and its bar lines reach no further than that staff, so
        on a part the page-wide search finds nothing at all and the bars have
        to be counted staff by staff.
        """
        graded = [line["x"] for line in self.bar_lines(index)
                  if line["grade"] >= barline_finder.ACCEPT and not line.get("opens")]
        if graded:
            return graded
        staff = self.staff_at(index)
        pixels = self.probe.pixels
        height, width = pixels.shape
        # The fallback, for a staff whose lines cannot be followed: a flat band
        # across the staff, and deliberately so. Sliding it to
        # follow a page that leans is worse: let a column pick
        # its own offset and a note stem finds one where it spans the band, and
        # every stem reads as a bar line. What a leaning page costs is a count
        # that comes back low - which is why the count is advisory and the
        # thing to trust is the number of *systems*, not of bars.
        top = int(max(0, staff.top))
        bottom = int(min(height, staff.lines[-1] + 1))
        band = pixels[top:bottom] < 160
        if band.size == 0:
            return []
        reach = band.sum(axis=0) / max(1, band.shape[0])
        close = join * width
        start = barline_finder.header_start(pixels < 160, staff)
        found: list[list[int]] = []
        for column in np.flatnonzero((reach >= ink) & (np.arange(width) >= start)):
            if found and column - found[-1][-1] <= close:
                found[-1].append(int(column))
            else:
                found.append([int(column)])
        return [sum(run) / len(run) / width for run in found]

    def bar_lines(self, index: int, *, doubtful: float = 0.2) -> list[dict]:
        """The bar lines of one staff, each with its grade and what it scored.

        Found on the staff straightened across the whole page width
        (:mod:`src.omr.barlines`): ink between the outer lines, narrow, alone,
        ending on the outer lines, nothing attached at the ends. A line graded
        at or above ``barlines.ACCEPT`` is a bar line; one between ``doubtful``
        and that is reported too, so the client can look at it rather than
        never hear of it.
        """
        lines, _ = self._lines_and_repeats(index)
        return [line for line in lines if line["grade"] >= doubtful]

    def repeat_signs(self, index: int, *, least: float = 0.0) -> list[dict]:
        """The repeat signs at the bar lines of one staff, left to right.

        Each is a bar line (``x``) with the ``side`` that repeats - ``start``
        where the music after it does, ``end`` where the music before it does -
        the ``wings`` seen (the line's ends bent away from the staff towards
        that side) and the ``dots`` in the middle spaces, with a
        ``confidence`` (:mod:`src.omr.repeats`). Candidates, not decisions:
        ``least`` keeps those at least that sure.
        """
        _, signs = self._lines_and_repeats(index)
        return [sign for sign in signs if sign["confidence"] >= least]

    def _lines_and_repeats(self, index: int) -> tuple[list[dict], list[dict]]:
        """Every stroke graded as a bar line on one staff, and the repeat signs at them.

        A line whose ends bend away into a sure repeat's wings is graded as
        though nothing were attached to its ends: the wings are what the finder
        took for a head or a flag there.
        """
        if index in self._lines:
            return self._lines[index]
        crop = self.crop(index, 0.0, 1.0, above=6, below=6, dpi=self.probe_dpi,
                         straight=True)
        dark = ink_mask(crop.raster.pixels, crop.staff.spacing)
        found = barline_finder.find(
            crop.raster.pixels, crop.staff, dark=dark,
            start=barline_finder.header_end(dark, crop.staff),
            joins=lambda column, side, lean: self._joins(
                index, crop.raster.x_fraction(column), side, lean))
        free = repeat_finder.staff_line_free(dark, crop.staff)
        signs = repeat_finder.find_signs(free, crop.staff, found,
                                         end=barline_finder.staff_end(dark, crop.staff))
        lines = []
        for line in found:
            here = [sign for sign in signs if sign.column == line.column]
            winged = any(sign.confidence >= repeat_finder.CONFIDENCE["two_wings"]
                         for sign in here)
            if winged and line.grade < barline_finder.ACCEPT:
                line = replace(line, grade=repeat_finder.forgiven_grade(line))
            entry = line.as_dict(crop.raster.x_fraction)
            reported = [sign for sign in here if sign.confidence >= repeat_finder.REPORTED]
            if reported:
                entry["repeat"] = [{"side": sign.side,
                                    "confidence": round(sign.confidence, 2)}
                                   for sign in reported]
            bent = [{"side": sign.side, "end": end} for sign in here
                    if sign.confidence < repeat_finder.REPORTED for end in sign.wings]
            if bent:
                entry["bent_end"] = bent
            lines.append(entry)
        self._lines[index] = (lines, [sign.as_dict(crop.raster.x_fraction)
                                      for sign in signs])
        return self._lines[index]

    def _joins(self, index: int, x: float, side: str, lean: float = 0.0) -> bool:
        """Whether ink runs at ``x`` from this staff all the way to its neighbour.

        A score's bar line crosses the gap between the staves of a system; a
        stem, however long its flag, stops short of the next staff. The line
        is followed along its lean, in columns per row: across a gap of
        several spaces a leaning line moves off a fixed column.
        """
        staves = self.staves
        other = index - 1 if side == "up" else index + 1
        if not 0 <= other < len(staves):
            return False
        here, there = staves[index], staves[other]
        first, last = ((there.lines[-1], here.top) if side == "up"
                       else (here.lines[-1], there.top))
        dark = self.probe_ink
        height, width = dark.shape
        column = x * width
        middle = here.top + 2 * here.spacing
        rows = np.arange(int(round(first)), int(round(last)) + 1)
        rows = rows[(rows >= 0) & (rows < height)]
        if rows.size == 0:
            return False
        reach = max(2, int(round(0.25 * here.spacing)))
        centres = np.round(column + lean * (rows - middle)).astype(int)
        offsets = np.arange(-reach, reach + 1)
        xs = (centres[:, None] + offsets[None, :]).clip(0, width - 1)
        return float(dark[rows[:, None], xs].any(axis=1).mean()) >= 0.9

    def systems(self, *, ink: float = 0.9) -> list[int]:
        """How many bars each staff of this page holds, in page order.

        This is the count a transcription has to be checked against, and it is
        the only check that finds a **system that was never entered**. A score
        missing one is missing nothing it can notice on its own: the bars that
        are there add up, the ties close, it validates and it renders. Only the
        page knows.

        Every bar is closed by a bar line, the last one by the line at the end
        of the system; a line at the very start of the system, which a score
        prints across its staves, is in the clef's room and is not counted. A
        staff the detector invented - a stave-shaped smear between two real
        ones - carries no bar lines and is reported as ``0``. Read the list,
        do not trust it blindly: a bar line the finder missed makes a system
        come back one short.
        """
        return [len(self.staff_barlines(index, ink=ink)) + self.last_bar_open(index)
                for index in range(len(self.staves))]

    def handwritten_bars(self, index: int) -> dict:
        """How many bars one staff of a part written by hand holds, and why.

        A copyist's page offers the bar-line finder three strokes that look
        like bar lines and are not:

        * **a long stem**, which crosses the staff but stops short of one of
          its outer lines beside a notehead. A copyist's bar line may stop
          short too, but nothing is written against it;
        * **a sharp drawn as two upright strokes**, which looks like a double
          bar but has ink crossing between its strokes, where a double bar has
          only the staff lines;
        * **the end of the staff paper** after the copyist's last bar, ruled
          by the paper's own line with nothing written before it.

        These are left out and reported under ``dropped`` with the reason, so
        the count can be checked. A bar line the finder never saw still makes
        the count one short: read the list rather than trusting it blindly.
        """
        crop = self.crop(index, 0.0, 1.0, above=6, below=6, dpi=self.probe_dpi,
                         straight=True)
        dark = ink_mask(crop.raster.pixels, crop.staff.spacing)
        kept: list[dict] = []
        dropped: list[dict] = []
        staff = self.staff_at(index)
        space = staff.spacing / self.probe.page_pixels[0]
        # a stem stands at the edge of its head: half the head's width from its
        # centre, and a wide hollow head puts it further out
        heads = [(head["x"], (0.5 * head["size"][0] + 0.5) * space)
                 for head in self.handwritten(index, clef="treble", left=0.0, right=1.0)
                 if head["stem"]]
        for line in self.bar_lines(index):
            if line["grade"] < barline_finder.ACCEPT or line.get("opens"):
                continue
            short = line["impacts"].get("ends", 1.0) < 0.8
            if short and any(abs(x - line["x"]) <= reach for x, reach in heads):
                dropped.append({"x": line["x"], "reason": "stops short of an outer "
                                "line beside a notehead: a stem"})
            elif line["kind"] == "double" and _crossed(dark, crop, line["x"]):
                dropped.append({"x": line["x"], "reason": "ink crosses between the "
                                "strokes: a sharp"})
            else:
                kept.append(line)
        while len(kept) >= 2 and _empty_between(
                dark, crop, kept[-2]["x"], kept[-1]["x"],
                after_double=kept[-2]["kind"] in ("double", "heavy")):
            dropped.append({"x": kept.pop()["x"], "reason": "nothing written before "
                            "it: the end of the staff paper"})
        lines = [line["x"] for line in kept]
        bars = len(lines) + self.last_bar_open(index, lines=lines)
        return {"bars": bars, "lines": lines, "dropped": dropped}

    def last_bar_open(self, index: int, *, lines: list[float] | None = None) -> int:
        """1 when the staff runs on past its last bar line with music on it.

        Some editions close a system's last bar with the end of the staff and
        no line; that bar is printed and has to be counted. Staff paper whose
        lines run on, empty, past a copyist's last bar line is not a bar.
        """
        if lines is None:
            lines = self.staff_barlines(index)
        staff = self.staff_at(index)
        dark = self.probe_ink
        height, width = dark.shape
        middle = int(round(staff.top + 2 * staff.spacing))
        if not 0 <= middle < height:
            return 0
        inked = np.flatnonzero(dark[middle])
        if inked.size == 0:
            return 0
        end = int(inked[-1])
        last = int(round(lines[-1] * width)) if lines else 0
        if end - last < 2 * staff.spacing:
            return 0
        rows = slice(max(0, int(staff.top - staff.spacing)),
                     min(height, int(staff.lines[-1] + staff.spacing)))
        band = dark[rows, last + int(staff.spacing):end - 2]
        if band.size == 0:
            return 0
        # the staff lines alone ink about a tenth of the band in every column
        busy = band.mean(axis=0) > 0.25
        return int(busy.sum() >= staff.spacing)

    def system_right(self, *, ink: int = 170) -> float:
        """Where the staff lines stop, as a fraction of the page width.

        The last bar of a system is often closed by the end of the staff rather
        than by an inked bar line, so this is the boundary that finishes it.
        Measured on the staff lines themselves - the median over the staves, so
        one staff whose line is broken under a dense bar cannot move it.
        """
        pixels = self.probe.pixels
        width = float(pixels.shape[1])
        ends: list[float] = []
        for staff in self.staves:
            row = int(round(staff.top + 2 * staff.spacing))
            if not 0 <= row < pixels.shape[0]:
                continue
            dark = np.flatnonzero(pixels[row] < ink)
            if dark.size:
                ends.append(float(dark[-1] + 1) / width)
        if not ends:
            return 1.0
        return round(float(np.median(ends)), 5)

    def bar_boundaries(self, *, count: int | None = None,
                       ink_steps: tuple[float, ...] = (0.50, 0.45, 0.40, 0.35,
                                                       0.30)
                       ) -> tuple[list[float], bool]:
        """The page's bar boundaries, and whether the last one is the margin.

        With ``count`` given, thresholds are tried until one returns exactly
        ``count + 1`` bar lines. That is the guard: a page whose bar lines
        cannot be counted is a page whose bars cannot be placed, and saying so
        is better than placing them wrongly.

        A page that returns exactly ``count`` lines is not such a page, though,
        and is not refused. A system whose last bar is closed by the end
        of the staff rather than by an inked line prints one boundary fewer
        than it has - so the end of the staff is measured and used as the last
        boundary. The flag says which of the two happened, because a client
        that is told will check the last bar and one that is not will not.
        """
        for ink in ink_steps:
            edges = self.barlines(ink=ink)
            if count is None:
                if len(edges) >= 2:
                    return edges, False
                continue
            if len(edges) == count + 1:
                return edges, False
        if count is not None:
            for ink in ink_steps:
                edges = self.barlines(ink=ink)
                if len(edges) == count:
                    right = self.system_right()
                    if right > edges[-1]:
                        return [*edges, right], True
        return [], False

    def bar_spans(self, *, count: int | None = None,
                  ink_steps: tuple[float, ...] = (0.50, 0.45, 0.40, 0.35, 0.30)
                  ) -> list[tuple[float, float]]:
        """The page's bars as spans of its width, or [] if they cannot be placed."""
        edges, _ = self.bar_boundaries(count=count, ink_steps=ink_steps)
        return [(edges[n], edges[n + 1]) for n in range(len(edges) - 1)]

    def gaps(self) -> list[tuple[float, float]]:
        """The bands between the five-line staves, as fractions of the height.

        Everything a page prints that is not a five-line staff lives in one of
        these: a one-line percussion staff, the dynamics and hairpins under a
        staff, the words over the system. The staff finder cannot see any of it,
        so a client that only ever asks for a staff index is blind to it - and a
        percussion part read that way comes back empty rather than missing.

        The band above the first staff and the one below the last are included,
        which is where a title, a tempo word and a page number sit.
        """
        staves = self.staves
        if not staves:
            return []
        height = float(self.probe.page_pixels[1])
        edges: list[tuple[float, float]] = []
        first = staves[0]
        edges.append((0.0, first.top / height))
        for above, below in pairwise(staves):
            edges.append(((above.top + 4 * above.spacing) / height,
                          below.top / height))
        last = staves[-1]
        edges.append(((last.top + 4 * last.spacing) / height, 1.0))
        return [(round(top, 5), round(bottom, 5)) for top, bottom in edges]

    def band(self, top: float, bottom: float, left: float = 0.0,
             right: float = 1.0, *, dpi: int | None = None) -> Raster:
        """Any horizontal band of the page, by fractions of its height.

        The counterpart to :meth:`crop`, which can only be given a staff. This
        is what reads a staff the five-line finder does not return, and what a
        hairpin or a row of words is measured in.
        """
        if not 0.0 <= top < bottom <= 1.0:
            raise ValueError("top and bottom are fractions of the page "
                             "height, with top < bottom")
        if not 0.0 <= left < right <= 1.0:
            raise ValueError("left and right are fractions of the page "
                             "width, with left < right")
        return self.source.crop(self.page, (left, top, right, bottom),
                                dpi=int(dpi or self.read_dpi))

    # ------------------------------------------------------------------- crops
    def crop(self, index: int, left: float, right: float, *,
             above: int = 12, below: int = 12, dpi: int | None = None,
             fitted: bool = True, straight: bool = False) -> StaffCrop:
        """One staff's band of the page, with its geometry in the crop's pixels.

        ``above`` and ``below`` are in diatonic steps beyond the staff, so a
        part that writes on the fourth ledger line can be given room without
        pulling in the staff above it.

        ``straight`` follows the staff's own lines across the crop and resamples
        it so they run level (:func:`src.omr.printed.straighten`): the answer to
        a photographed page that curves and a handwritten staff that bows,
        where one fitted line is a step out somewhere along the crop. Columns
        keep their place; rows are in the straightened frame. Where the lines
        cannot be followed the fitted crop is returned, as without it.
        """
        if straight:
            straightened = self._straight_crop(index, left, right, above=above,
                                               below=below, dpi=dpi)
            if straightened is not None:
                return straightened
        dpi = int(dpi or self.read_dpi)
        staff = self.staff_at(index)
        scale = dpi / self.probe_dpi
        top = staff.top * scale
        spacing = staff.spacing * scale
        page_height = self.probe.page_pixels[1] * scale
        first = max(0.0, top - (above + 1) * spacing / 2)
        last = min(page_height, top + 4 * spacing + (below + 1) * spacing / 2)
        raster = self.source.crop(
            self.page, (left, first / page_height, right, last / page_height),
            dpi=dpi,
        )
        actual = self._scale_of(raster)
        if actual != scale:
            # a page image keeps its own resolution whatever is asked for
            top, spacing = staff.top * actual, staff.spacing * actual
        inside = Staff(top=top - raster.origin[1], spacing=spacing)
        if fitted:
            start, slope = self.drift(index)
            offset = start + slope * (left + right) / 2
            inside = Staff(top=inside.top + offset * spacing / 2,
                           spacing=spacing)
        else:
            refined_top, refined_spacing = refine(raster.pixels, inside.top,
                                                  inside.spacing)
            inside = Staff(top=refined_top, spacing=refined_spacing)
        return StaffCrop(raster=raster, staff=inside)

    def _straight_crop(self, index: int, left: float, right: float, *, above: int,
                       below: int, dpi: int | None) -> StaffCrop | None:
        from .printed import follow_lines, straighten

        # Crop with room for the staff to wander, follow it, level it, then cut
        # the band that was asked for out of the levelled picture.
        room = 4
        wide = self.crop(index, left, right, above=above + 2 * room,
                         below=below + 2 * room, dpi=dpi)
        followed = follow_lines(wide.raster.pixels, wide.staff)
        if followed is None or followed.columns < 2:
            return None
        level, staff = straighten(wide.raster.pixels, followed)
        first = int(max(0, round(staff.top - (above + 1) * staff.spacing / 2)))
        last = int(min(level.shape[0],
                       round(staff.top + 4 * staff.spacing + (below + 1) * staff.spacing / 2)))
        raster = Raster(pixels=level[first:last], dpi=wide.raster.dpi,
                        origin=(wide.raster.origin[0], wide.raster.origin[1] + first),
                        page_pixels=wide.raster.page_pixels)
        return StaffCrop(raster=raster, staff=Staff(top=staff.top - first,
                                                   spacing=staff.spacing))

    def bend(self, index: int) -> float | None:
        """How far this staff strays from any straight line, in diatonic steps.

        The fitted drift is a straight line; a photographed page curves, and a
        handwritten staff bows. This is the largest distance between the lines
        as printed - followed column by column across the page - and the best
        straight line through them. Above about half a step, a reading that
        assumes the staff is straight names some notes as their neighbours;
        the readers here straighten their crops for that reason, and this says
        how much there was to straighten. ``None`` when the lines cannot be
        followed.
        """
        from .printed import follow_lines

        crop = self.crop(index, 0.02, 0.98, above=8, below=8, dpi=self.probe_dpi)
        followed = follow_lines(crop.raster.pixels, crop.staff)
        if followed is None or followed.columns < 4:
            return None
        columns = np.arange(len(followed.tops), dtype=float)
        line = np.polyfit(columns, followed.tops, 1)
        stray = np.abs(followed.tops - np.polyval(line, columns)).max()
        return round(float(stray / (np.median(followed.spacings) / 2)), 2)

    # ------------------------------------------------------------------- drift
    def drift(self, index: int, *, windows: int = DRIFT_WINDOWS,
              width: float = DRIFT_WIDTH, dpi: int = 600
              ) -> tuple[float, float]:
        """How far this staff runs from where the page geometry puts it.

        Returns ``(a, b)`` in diatonic steps, so the offset at fraction ``x`` is
        ``a + b * x``. Measured in windows across the page and fitted as a line;
        see :func:`src.omr.staves.fit_drift` for why a line and not a
        measurement per bar.
        """
        if index in self._drift:
            return self._drift[index]
        staff = self.staff_at(index)
        samples: list[tuple[float, float]] = []
        span = 1.0 - width - 0.10
        for step in range(windows):
            left = 0.06 + span * step / max(1, windows - 1)
            crop = self.crop(index, left, left + width, above=8, below=8,
                             dpi=dpi, fitted=False)
            scale = self._scale_of(crop.raster)
            expected = staff.top * scale - crop.raster.origin[1]
            offset = ((crop.staff.top - expected)
                      / (crop.staff.spacing / 2))
            samples.append((left + width / 2, offset))
        self._drift[index] = fit_drift(samples)
        return self._drift[index]

    # -------------------------------------------------------------------- read
    def read(self, index: int, *, clef: str, left: float = 0.06,
             right: float = 0.98, above: int = 12, below: int = 12,
             dpi: int | None = None, min_score: float = MIN_SCORE,
             compass: tuple[str, str] | None = None,
             ink: int | None = None, straight: bool = True,
             single_line: bool = False) -> list[Onset]:
        """Every notehead of one staff over one span of the page.

        ``compass`` is the part's written range as ``(lowest, highest)``. A crop
        wide enough to hold a ledger note also holds a slice of the staff above,
        and ink that cannot be a note the player could sound is better dropped
        here than explained later.

        ``ink`` raises or lowers the threshold that separates ink from paper.
        The default suits a scan whose ink is black; for a photographed page
        ask :meth:`ink_threshold` what this one needs.

        What is dropped is the *step*, not the onset. A rest, a dynamic or a
        slice of the staff below can leave ink in the same column as a real
        note, and discarding the whole column because one of its steps is
        unplayable loses the note as well - silently, which is the worst way to
        lose one. An onset left with no playable step disappears; one with a
        playable step keeps it.

        ``single_line`` is for a part that plays one note at a time - most wind
        and brass parts. Ledger lines, beams and stems beside a head fill the
        head-sized box at a second step often enough that many of a single
        line's onsets come back as two-note chords; keeping only the fullest
        step finds more of the notes and fewer false ones.

        Each onset says whether a stem leaves its heads. Every head but a whole
        note has one, and a rest, an accidental or a dynamic has none, so
        keeping only the onsets with a stem drops much of what is not a note.
        """
        from .handwriting import _stem, pen_width

        crop = self.crop(index, left, right, above=above, below=below, dpi=dpi,
                         straight=straight)
        dark = ink_mask(crop.raster.pixels, crop.staff.spacing)
        across = run_lengths(dark, axis=1)
        pen = pen_width(dark, crop.staff.spacing)
        mask = (clean(crop.raster.pixels, crop.staff.spacing) if ink is None
                else clean(crop.raster.pixels, crop.staff.spacing, ink=ink))
        inner, score = head_maps(mask, crop.staff.spacing)
        limits = None
        if compass is not None:
            from .pitch import pitch_position

            low, high = compass
            limits = (pitch_position(high, clef), pitch_position(low, clef))
        # the clef, key and time signature at the start of a system are ink
        # in a head's box and are never notes
        header = (barline_finder.header_end(dark, crop.staff) if left <= 0.06 else 0.0)
        found: list[Onset] = []
        for column in onsets(score, crop.staff.spacing, min_score=min_score):
            if column < header:
                continue
            fills = profile(inner, crop.staff, column)
            steps = decode(fills)
            if limits:
                steps = tuple(step for step in steps
                              if limits[0] <= step <= limits[1])
            if not steps:
                continue
            if single_line and len(steps) > 1:
                steps = (max(steps, key=lambda step: fills[step]),)
            stems = [_stem(dark, crop.staff.row(step), column, crop.staff.spacing,
                           across=across, pen=pen) for step in steps]
            stem = next((found_stem[0] for found_stem in stems if found_stem), None)
            found.append(Onset(
                x=crop.raster.x_fraction(column),
                steps=steps,
                pitches=tuple(position_pitch(step, clef) for step in steps),
                fills=tuple(fills[step] for step in steps),
                stem=stem,
            ))
        return found

    def measure(self, index: int, x: float, *, clef: str,
                column: float | None = None, dpi: int = 900,
                compass: tuple[str, str] | None = None,
                ink: int | None = None):
        """Measure the notehead at ``x`` against the lines printed around it.

        Slower than :meth:`read` and it takes one column at a time, but it does
        not depend on the fitted staff being right: a photographed page curves,
        and a part below the staff writes on ledger lines whose ink pulls a
        head's centre toward them. See :mod:`src.omr.printed` for what goes
        wrong and why the printed lines are the better ruler.

        ``compass`` is the part's written range as ``(lowest, highest)``, and
        is worth giving here for the same reason as on :meth:`read`: below the
        staff a rest holds more ink than a notehead. ``ink`` matters more here
        than anywhere: this reader finds the staff by looking for rows inked
        nearly all the way across a column, and on a page photographed under
        room light none of them are, at the default threshold. It then returns
        nothing at all - which is honest, and useless. Ask
        :meth:`ink_threshold` what this page needs.

        Returns a :class:`~src.omr.printed.Reading` and the pitch name, or
        ``(None, None)`` where no head could be measured.
        """
        from .pitch import pitch_position, position_pitch
        from .printed import COLUMN, SPAN, read_wide_column

        limits = None
        if compass is not None:
            low, high = compass
            limits = (pitch_position(high, clef), pitch_position(low, clef))
        staff = self.staff_at(index)
        # The crop is cut wide enough for the staff lines to be told from the
        # ledger lines in its margins; the head itself is measured in the
        # notehead-wide strip at its centre.
        span = SPAN * staff.spacing / self.probe.page_pixels[0]
        crop = self.crop(index, max(0.0, x - span / 2), min(1.0, x + span / 2),
                         above=12, below=12, dpi=dpi)
        found = read_wide_column(crop.raster.pixels, crop.staff,
                                 column=column or COLUMN, compass=limits,
                                 **({} if ink is None else {"ink": ink}))
        if found is None:
            return None, None
        return found, position_pitch(found.step, clef)

    def small_heads(self, index: int, *, clef: str, left: float = 0.06,
                    right: float = 0.98, above: int = 12, below: int = 12,
                    dpi: int | None = None) -> list[Onset]:
        """The grace notes: heads printed at about two thirds size.

        Found with a smaller box, and reported separately - a grace note takes
        no time from its bar, so mixing the two lists would break the
        arithmetic that checks a bar adds up.
        """
        crop = self.crop(index, left, right, above=above, below=below, dpi=dpi,
                         straight=True)
        mask = clean(crop.raster.pixels, crop.staff.spacing)
        small_inner, small_score = head_maps(mask, crop.staff.spacing,
                                             tall=SMALL_TALL, wide=SMALL_WIDE)
        full_inner, _ = head_maps(mask, crop.staff.spacing)
        found: list[Onset] = []
        for column in onsets(small_score, crop.staff.spacing, min_score=0.75):
            fills = profile(small_inner, crop.staff, column)
            steps = decode(fills)
            if not steps:
                continue
            # A full-size head fills the small box too; keep only what the
            # full-size box does *not* explain.
            big = profile(full_inner, crop.staff, column)
            if all(big.get(step, 0.0) >= 0.85 for step in steps):
                continue
            found.append(Onset(
                x=crop.raster.x_fraction(column),
                steps=steps,
                pitches=tuple(position_pitch(step, clef) for step in steps),
                fills=tuple(fills[step] for step in steps),
            ))
        return found

    def handwritten(self, index: int, *, clef: str, left: float = 0.06,
                    right: float = 0.98, above: int = 12, below: int = 12,
                    compass: tuple[str, str] | None = None, vote: bool = False
                    ) -> list[dict]:
        """Heads a copyist may have written on one staff: candidates to check.

        The engraved-head reader finds nothing on a handwritten part. This
        looks instead for ink thicker than the pen (:mod:`src.omr.handwriting`)
        on the straightened staff, at the probe resolution - a pen head is
        large - and reports each with what was measured about it. The pitch
        of a hollow head is the least certain: its centre names the step more
        often than its upper edge does, but less often than a filled head's
        centre does, so read hollow heads by eye.

        Off the staff a head's centre is the wrong measure: a copyist packs
        ledger strokes close and low and heads ride high on them, so the
        centre reads a step or a third low. There the step is the one the
        counted strokes give (``ledgers``), with the measured one beside it
        (``measured_step``). The count is right more often than the centre,
        but not always: read every ledger note by eye, counting the strokes.

        ``vote`` reads the staff again at small rotations and keeps what most
        readings agree on (:func:`src.omr.handwriting.voted_candidates`): each
        head then says how many of the readings found it (``votes``) and
        whether they disagreed on its step (``doubtful``). It is off by
        default: on a test of thirty handwritten part pages it read about two
        and a half times slower, found as many notes, dropped a few false
        heads (precision 0.203 to 0.213), and the heads it marked doubtful
        were wrong more often than the rest (27 against 19 in a hundred) - a
        pointer to the heads to look at, not a correction.
        """
        from .handwriting import Vote, candidates, voted_candidates

        crop = self.crop(index, left, right, above=above, below=below,
                         dpi=self.probe_dpi, straight=True)
        low, high = -above, 8 + below
        if compass is not None:
            from .pitch import pitch_position

            low = max(low, pitch_position(compass[1], clef))
            high = min(high, pitch_position(compass[0], clef))
        readings: list = (
            voted_candidates(crop.raster.pixels, crop.staff, low=low, high=high)
            if vote else candidates(crop.raster.pixels, crop.staff, low=low, high=high))
        out = []
        for reading in readings:
            found = reading.candidate if isinstance(reading, Vote) else reading
            step = reading.step
            entry = {"x": round(crop.raster.x_fraction(found.column), 5),
                     "step": step, "pitch": position_pitch(step, clef),
                     "position": round(found.position, 2)}
            if isinstance(reading, Vote):
                entry.update(votes=[reading.found, reading.variants],
                             doubtful=reading.doubtful)
            if found.ledgers is not None:
                # off the staff: the strokes counted name the step, and what
                # the head's centre measured is kept beside it to compare
                entry.update(ledgers=found.ledgers, measured_step=found.measured,
                             measured_pitch=position_pitch(found.measured, clef))
            out.append({**entry,
                        "hollow": found.hollow, "stem": found.stem, "flag": found.flag,
                        "size": [round(found.width, 2), round(found.height, 2)],
                        "solid": round(found.solid, 2)})
        return out

    # ------------------------------------------------------------------- ties
    def tie_ink(self, index: int, *, clef: str, at: float, step: int,
                dpi: int | None = None) -> float:
        """How much tie-shaped ink straddles a bar line at one pitch's height.

        A tie is only ever drawn between two heads of the same pitch, so the
        pitches say where one *could* be; this says whether the engraver drew
        one. The box is filtered by run length - a tie is thin down the page and
        long across it - which removes everything else that lives near a bar
        line: a notehead is thick, a stem and the bar line are tall, a beam is
        both thicker and further out.
        """
        dpi = int(dpi or self.read_dpi)
        crop = self.crop(index, max(0.0, at - 0.02), min(1.0, at + 0.02),
                         above=12, below=12, dpi=dpi)
        pixels = crop.raster.pixels
        spacing = crop.staff.spacing
        centre = crop.staff.row(step)
        edge = crop.raster.x_column(at)
        left = int(round(edge - 2.0 * spacing))
        right = int(round(edge + 2.0 * spacing))
        top = int(round(centre - 1.6 * spacing))
        bottom = int(round(centre + 1.6 * spacing))
        if not (left >= 0 and right < pixels.shape[1]
                and top >= 0 and bottom < pixels.shape[0]):
            return -1.0
        box = pixels[top:bottom, left:right] < 160
        down = run_lengths(box, axis=0)
        across = run_lengths(box, axis=1)
        box = box & (down <= max(3, int(0.12 * spacing))) & (across >= 0.8 * spacing)
        rows = np.arange(top, bottom)[:, None] - centre
        box = box & (np.abs(rows) >= 0.45 * spacing) & (np.abs(rows) <= 1.7 * spacing)
        for line in crop.staff.lines:
            row = int(round(line)) - top
            for near in range(row - 2, row + 3):
                if 0 <= near < box.shape[0]:
                    box[near] = False
        column = int(round(edge)) - left
        for near in range(column - 3, column + 4):
            if 0 <= near < box.shape[1]:
                box[:, near] = False
        return float(box.sum())

    # ---------------------------------------------------------------- summary
    def describe(self, *, bars: int | None = None) -> dict:
        """Everything measurable about the page, for a client to read against."""
        staves = self.staves
        return {
            "source": str(self.source.path),
            "page": self.page,
            "probe_dpi": self.probe_dpi,
            "read_dpi": self.read_dpi,
            "page_pixels": list(self.probe.page_pixels),
            "spacing_pixels": round(self._spacing, 3),
            "staves": [
                {
                    "index": index,
                    "top_fraction": round(staff.top / self.probe.page_pixels[1], 5),
                    "spacing_fraction": round(
                        staff.spacing / self.probe.page_pixels[1], 5),
                    "drift_steps": [round(value, 3) for value in self.drift(index)],
                    "bend_steps": self.bend(index),
                    "bar_lines": self.bar_lines(index),
                }
                for index, staff in enumerate(staves)
            ],
            "gaps": [list(gap) for gap in self.gaps()],
            "barlines": [round(value, 5) for value in self.barlines()],
            "system_right": self.system_right(),
            "bars": [[round(a, 5), round(b, 5)]
                     for a, b in self.bar_spans(count=bars)],
            "bars_closed_at_staff_end": self.bar_boundaries(count=bars)[1],
        }
