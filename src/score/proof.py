"""A transcription checked against its page, system by system.

Two things are done here, and they share their bookkeeping.

**Counting.** A score cannot see a bar or a system that was never entered:
the bars that are there add up, and it validates, renders and plays. Only the
page knows how many bars each system holds. :func:`check_bars` reads the
systems of the page, counts each one's bars, and lines the transcription's bars
up against them. A multi-bar rest is one bar on the page and several in the
file, so it is counted as one. The bars of each system can be given, as the
transcriber read them. The check then says whether those systems cover the
transcription's bars with nothing left out and nothing twice, and where the
page counts a different number of bars than the transcription has there. Given
no bars, the page's own counts lay the transcription out.

**Seeing.** :func:`proof_sheet` writes, for each page, an image of every
system of the page with the same bars of the transcription engraved
underneath, one system to one system. Reading two lines that should be the
same, one above the other, finds a wrong note, a missing rest or a misplaced
repeat far faster than comparing a page with a score turned to another place.

Counting bar lines on a page is not reliable: a handwritten bar line can be too
faint to find, and a long stem or a sharp drawn as two strokes looks like one
(:meth:`src.omr.reader.PageReader.handwritten_bars` sets the commonest of these
aside). So a system whose count disagrees is a place to look, with the lines
found and set aside listed. It is not proof of an error.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from ..models import ScoreSpec
from ..omr.annotate import draw_text, write_png
from ..omr.binarize import ink_mask
from ..omr.reader import PageReader

Convert = Callable[[Path, Path], object]

#: The width every strip of a proof sheet is drawn at, in pixels.
SHEET_WIDTH = 1800
#: The resolution the page and the engraving are read at for the sheet.
SHEET_DPI = 150


@dataclass
class PageSystem:
    """One system of the page, and the bars counted on it."""

    page: int
    staff: int
    counted: int
    lines: list[float] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)


@dataclass
class Unit:
    """One bar as the page prints it: a bar, or a whole multi-bar rest.

    ``first`` and ``last`` are bar numbers as the score prints them; ``at`` is
    the position of the first real bar in the score, from 1, the pickup and any
    bar left out of the count included.
    """

    first: int
    last: int
    bars: int
    at: int = 0


def _blank(reader: PageReader, index: int) -> bool:
    """Whether a staff of the page has nothing written on it."""
    # straightened, so the lines of a bent staff stay on their rows
    crop = reader.crop(index, 0.0, 1.0, above=4, below=4, dpi=reader.probe_dpi,
                       straight=True)
    dark = ink_mask(crop.raster.pixels, crop.staff.spacing)
    lines = np.array(crop.staff.lines)
    rows = np.arange(dark.shape[0])
    clear = rows[np.abs(rows[:, None] - lines[None, :]).min(axis=1) > 0.2 * crop.staff.spacing]
    busy = int((dark[clear].mean(axis=0) > 0.02).sum())
    return busy < 3 * crop.staff.spacing


def page_systems(source: Path, pages: Iterable[int], *, handwritten: bool,
                 first_staff: int = 0) -> list[PageSystem]:
    """The systems of ``pages`` with something written on them, in reading order.

    ``first_staff`` skips the staves of the first page before it: where the
    transcription starts part of the way down a page.
    """
    out: list[PageSystem] = []
    for number, page in enumerate(pages):
        reader = PageReader(source, page)
        counts = None if handwritten else reader.systems()
        for index in range(len(reader.staves)):
            if number == 0 and index < first_staff:
                continue
            if _blank(reader, index):
                continue
            if handwritten:
                found = reader.handwritten_bars(index)
                out.append(PageSystem(page, index, found["bars"], found["lines"],
                                      found["dropped"]))
            else:
                assert counts is not None
                out.append(PageSystem(page, index, counts[index],
                                      reader.staff_barlines(index)))
    return out


def units_of(score: ScoreSpec) -> list[Unit]:
    """The transcription's bars as the page prints them, a multi-bar rest as one."""
    measures = score.parts[0].measures
    out: list[Unit] = []
    index = 0
    while index < len(measures):
        measure = measures[index]
        span = max(1, int(getattr(measure, "multiple_rest", None) or 1))
        span = min(span, len(measures) - index)
        out.append(Unit(measure.number, measures[index + span - 1].number, span, index + 1))
        index += span
    return out


def _range(text: str) -> tuple[int, int]:
    found = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+))?\s*", str(text))
    if not found:
        raise ValueError(f"{text!r} is not a bar or a range of bars, such as '92-100'")
    first = int(found.group(1))
    return first, int(found.group(2) or first)


def check_bars(units: list[Unit], systems: list[PageSystem],
               ranges: list[str] | None = None) -> dict[str, Any]:
    """The transcription's bars laid on the page's systems, and what disagrees."""
    plan: list[dict[str, Any]] = []
    problems: list[str] = []
    if ranges is not None:
        if len(ranges) != len(systems):
            problems.append(f"{len(ranges)} systems given and {len(systems)} found on the "
                            "page: the rest are left out")
        taken: set[int] = set()
        for system, text in zip(systems, ranges, strict=False):
            first, last = _range(text)
            inside = [unit for unit in units if first <= unit.first and unit.last <= last]
            for unit in inside:
                if unit.first in taken:
                    problems.append(f"bar {unit.first} is in two systems")
                taken.add(unit.first)
            plan.append(_row(system, inside, first, last))
        missing = [unit.first for unit in units if unit.first not in taken]
        if missing:
            problems.append(f"bars in no system: {_compact(missing)}")
    else:
        at = 0
        for system in systems:
            inside = units[at:at + system.counted]
            at += len(inside)
            if not inside:
                plan.append(_row(system, [], None, None))
                continue
            plan.append(_row(system, inside, inside[0].first, inside[-1].last))
        if at < len(units):
            problems.append(f"the page's systems end before the transcription does: "
                            f"bars {units[at].first}-{units[-1].last} are left over")
    for row in plan:
        if not row["agrees"]:
            problems.append(f"page {row['page']}, staff {row['staff']} (bars "
                            f"{row['bars']}): the page counts {row['page_counted']} bars, "
                            f"the transcription has {row['transcription']}")
    page_total = sum(system.counted for system in systems)
    return {"systems": plan, "page_bars": page_total,
            "transcription_bars": len(units),
            "agree": not problems, "look_at": problems}


def _row(system: PageSystem, inside: list[Unit], first: int | None,
         last: int | None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "page": system.page, "staff": system.staff,
        "bars": f"{first}-{last}" if first is not None else "",
        "page_counted": system.counted, "transcription": len(inside),
        "real_bars": sum(unit.bars for unit in inside),
        "agrees": system.counted == len(inside)}
    if inside and inside[0].at:
        row["first_position"] = inside[0].at
    if system.counted != len(inside):
        row["lines_found"] = system.lines
        if system.dropped:
            row["lines_set_aside"] = system.dropped
    return row


def _compact(numbers: list[int]) -> str:
    runs: list[list[int]] = []
    for number in numbers:
        if runs and number == runs[-1][-1] + 1:
            runs[-1].append(number)
        else:
            runs.append([number])
    return ", ".join(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]) for run in runs)


# -- the sheet ------------------------------------------------------------------------
def _pages_for(rows: list[dict[str, Any]]) -> tuple[list[int], list[tuple[int, dict]]]:
    """The bars of each page of the engraved copy, and the rows shown, by page.

    Each row gets a page of its own; the bars before it that no row holds get
    one too, so that every row's page starts with its own first bar.
    """
    pages: list[int] = []
    shown: list[tuple[int, dict[str, Any]]] = []
    cursor = 1
    for row in rows:
        start = int(row.get("first_position") or cursor)
        if start < cursor:
            continue                    # its bars are already on a page
        if start > cursor:
            pages.append(start - cursor)
        pages.append(int(row["real_bars"]))
        shown.append((len(pages), row))
        cursor = start + int(row["real_bars"])
    return pages, shown


def _strip(reader: PageReader, index: int, *, trim: bool) -> np.ndarray:
    """One staff of a page as a grey strip, with room for what is written around it."""
    crop = reader.crop(index, 0.0, 1.0, above=10, below=10, dpi=SHEET_DPI, fitted=False)
    pixels = crop.raster.pixels
    if trim:
        # the staff's own extent: the columns its middle line is inked in
        middle = round(crop.staff.top + 2 * crop.staff.spacing)
        inked = np.flatnonzero(pixels[max(0, middle - 1):middle + 2].min(axis=0) < 160)
        if inked.size:
            margin = int(2 * crop.staff.spacing)
            pixels = pixels[:, max(0, inked[0] - margin):inked[-1] + margin]
    return pixels


def _scaled(pixels: np.ndarray, width: int) -> np.ndarray:
    height = max(1, round(pixels.shape[0] * width / pixels.shape[1]))
    rows = (np.arange(height) * pixels.shape[0] / height).astype(int)
    columns = (np.arange(width) * pixels.shape[1] / width).astype(int)
    return pixels[rows][:, columns]


def proof_sheet(source: Path, score_mscz: Path, plan: list[dict[str, Any]],
                out_dir: Path, lay_out: Callable[[Path, Path, list[int]], object],
                convert: Convert) -> list[Path]:
    """Write one image per page: each system of the page over the same bars, engraved.

    ``lay_out(score, target, bars_per_page)`` gives each system of the plan a
    page of its own in a copy of the score; ``convert`` prints it. A system's
    bars are found by the position of its first bar (``first_position``), so a
    plan that starts after bar 1 or leaves bars out between two systems is
    engraved with the bars it names: the bars between go on pages of their own,
    which are not shown. A system whose bars start before the end of the one
    before it - a bar in two systems - is left out of the sheet.
    """
    rows = [row for row in plan if row["real_bars"]]
    if not rows:
        return []
    pages, shown = _pages_for(rows)
    if not shown:
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        staged = work / "systems.mscz"
        lay_out(score_mscz, staged, pages)
        printed = work / "systems.pdf"
        convert(staged, printed)
        sheets: dict[int, list[np.ndarray]] = {}
        for number, row in shown:
            original = PageReader(source, row["page"])
            above = _scaled(_strip(original, row["staff"], trim=True), SHEET_WIDTH)
            engraved = PageReader(printed, number)
            below = (_scaled(_strip(engraved, 0, trim=True), SHEET_WIDTH)
                     if engraved.staves else np.full((40, SHEET_WIDTH), 255, np.uint8))
            label = np.full((34, SHEET_WIDTH, 3), 255, np.uint8)
            draw_text(label, row["bars"], 8, 6, (180, 0, 0), scale=3)
            if not row["agrees"]:
                draw_text(label, f"{row['page_counted']}-{row['transcription']}",
                          SHEET_WIDTH - 200, 6, (230, 120, 0), scale=3)
            gap = np.full((8, SHEET_WIDTH), 255, np.uint8)
            rule = np.full((4, SHEET_WIDTH), 120, np.uint8)
            grey = np.concatenate([above, gap, below, gap, rule])
            block = np.concatenate([label, np.repeat(grey[:, :, None], 3, axis=2)])
            sheets.setdefault(row["page"], []).append(block)
    written = []
    for page, blocks in sheets.items():
        target = out_dir / f"proof-page-{page}.png"
        write_png(target, np.concatenate(blocks))
        written.append(target)
    return written
