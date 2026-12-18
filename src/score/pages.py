"""Lay a score out page for page like the source it was read from.

A transcription is proof-read beside the page it came from. MuseScore fills its
systems by width, so its pages soon stop matching the source's: the bar the
reader is looking for is on another page, and every page turn means counting.
:func:`lay_out_like_source` gives each page of the score the bars of one page
of the source, one system to a page, as a handwritten full score has them:

* **a page break after the last bar of each source page**, on the score's first
  staff, where MuseScore keeps its layout breaks. Line and page breaks already
  there are taken out first, since they would split a page; section breaks stay;
* **narrower bars where a page does not fit on one system.** With a MuseScore
  command line the score is laid out and measured, and where a page's bars ran
  onto a second system their stretch is lowered and the score laid out again;
  a page still too wide at the narrowest stretch makes the staff space of the
  whole score smaller, a step at a time, down to :data:`SMALLEST_SPATIUM_MM`.

Only the score is changed. The extracted parts keep their own layout, which
follows the player's page, not the source's. Bars are the real bars, a
multi-bar rest counting as the bars it stands for, from 1, the pickup and any
bar left out of the count included. Bars after the last page given are left to
MuseScore, so a score whose last pages are still to come keeps its open end.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path
from xml.etree import ElementTree as ET

from ..errors import MuseScoreMCPError
from .file_tools import EditReport
from .jumps import _before_voices, _laid_out
from .mscore_file import ScoreFile, ScoreFileError, _Document
from .xml_security import secure_fromstring

Converter = Callable[[Path, Path], object]

#: Times the score is laid out again before giving up on a page.
MAX_ROUNDS = 12
#: What each narrowing multiplies a page's stretch by.
NARROWING = 0.85
#: The narrowest stretch given; below it MuseScore's own minimum spacing rules.
NARROWEST = 0.45
#: What each round multiplies the staff space by, once a page is at its narrowest.
SHRINKING = 0.92
#: The smallest staff space given, in millimetres: a 5.2 mm staff, still readable.
SMALLEST_SPATIUM_MM = 1.3
#: MuseScore 4's staff space when the style does not set one, in millimetres.
DEFAULT_SPATIUM_MM = 1.75
_BREAKS_TO_REPLACE = ("line", "page")
_STYLE_SHEET = "score_style.mss"


def _pages(bars_per_page: list[int], bars: int) -> list[tuple[int, int]]:
    """The first and last bar (from 1) of each page."""
    if not bars_per_page:
        raise ScoreFileError("give the number of bars on each page of the source")
    if any(count < 1 for count in bars_per_page):
        raise ScoreFileError("every page of the source holds at least one bar")
    if sum(bars_per_page) > bars:
        raise ScoreFileError(f"the pages hold {sum(bars_per_page)} bars and the score has "
                             f"{bars}")
    out, first = [], 1
    for count in bars_per_page:
        out.append((first, first + count - 1))
        first += count
    return out


def _stretch(measure: ET.Element) -> float:
    written = measure.findtext("stretch")
    return float(written) if written else 1.0


def _set_stretch(measure: ET.Element, value: float) -> None:
    element = measure.find("stretch")
    if element is None:
        element = ET.Element("stretch")
        measure.insert(_before_voices(measure), element)
    element.text = f"{value:.2f}"


class _Style:
    """The staff space of a score: in its style sheet, or MuseScore's default."""

    def __init__(self, sf: ScoreFile) -> None:
        self.score = sf.main.score
        self.sheet = sf.room / _STYLE_SHEET
        self.inline = sf.main.score.find("Style")
        self.root: ET.Element | None = None
        if self.sheet.is_file():
            self.root = secure_fromstring(self.sheet.read_bytes())

    def _styles(self) -> list[ET.Element]:
        found = [self.inline] if self.inline is not None else []
        if self.root is not None:
            style = self.root.find("Style")
            if style is not None:
                found.append(style)
        return found

    @property
    def spatium(self) -> float:
        for style in self._styles():
            value = style.findtext("spatium")
            if value:
                return float(value)
        return DEFAULT_SPATIUM_MM

    def set_spatium(self, value: float) -> None:
        styles = self._styles()
        if not styles:      # no sheet and no inline style: the score carries one
            self.inline = ET.Element("Style")
            self.score.insert(0, self.inline)
            styles = [self.inline]
        for style in styles:
            element = style.find("spatium")
            if element is None:
                element = ET.SubElement(style, "spatium")
            element.text = f"{value:.3f}"
        if self.root is not None:
            body = ET.tostring(self.root, encoding="unicode")
            self.sheet.write_text('<?xml version="1.0" encoding="UTF-8"?>\n' + body,
                                  encoding="utf-8")


def _replace_breaks(bars: list[ET.Element], pages: list[tuple[int, int]]) -> list[int]:
    """Take out the line and page breaks, then break after each page; returns the
    bars whose breaks were taken out and not put back."""
    ends = {last for _, last in pages}
    removed: list[int] = []
    for number, measure in enumerate(bars, start=1):
        for found in measure.findall("LayoutBreak"):
            if found.findtext("subtype") in _BREAKS_TO_REPLACE:
                measure.remove(found)
                if number not in ends:
                    removed.append(number)
        if number in ends:
            page_break = ET.Element("LayoutBreak")
            ET.SubElement(page_break, "subtype").text = "page"
            measure.insert(_before_voices(measure), page_break)
    return removed


def _systems(laid_out: Path, positions: Path) -> list[tuple[int, float]]:
    """For each real bar, the page and the height of the system MuseScore put it on."""
    fresh = _Document(laid_out)
    first = fresh.score.find("Staff")
    if first is None:
        raise ScoreFileError("MuseScore laid out a score with no staff")
    index = _laid_out(first)
    elements = secure_fromstring(positions.read_bytes()).find("elements")
    boxes = [(int(box.get("page") or 0), float(box.get("y") or 0))
             for box in (elements if elements is not None else [])]
    if not index or max(index) >= len(boxes):
        raise ScoreFileError("MuseScore's layout and the score disagree on the bars")
    return [boxes[element] for element in index]


def _split(systems: list[tuple[int, float]], pages: list[tuple[int, int]]) -> list[int]:
    """The pages (from 1) whose bars MuseScore did not keep on one system."""
    return [number for number, (first, last) in enumerate(pages, start=1)
            if len(set(systems[first - 1:last])) > 1]


def _fit(sf: ScoreFile, target: Path, bars: list[ET.Element],
         pages: list[tuple[int, int]], convert: Converter, report: EditReport
         ) -> list[int] | None:
    """Narrow the pages that ran onto a second system, then make the staff space
    smaller once a page is at its narrowest; returns the pages that still do not
    fit, or None where the layout could not be measured."""
    style = _Style(sf)
    spatium = original = style.spatium
    narrowed: dict[int, float] = {}
    split: list[int] = []
    with tempfile.TemporaryDirectory() as scratch_name:
        scratch = Path(scratch_name)
        for _round in range(MAX_ROUNDS + 1):
            sf.save_as(target)
            positions, laid_out = scratch / "layout.mpos", scratch / "layout.mscx"
            try:
                convert(target, positions)
                convert(target, laid_out)
                systems = _systems(laid_out, positions)
            except (MuseScoreMCPError, ScoreFileError, OSError, ET.ParseError) as error:
                report.notes.append(f"the layout could not be measured ({error}); check "
                                    "by eye that each page holds one system")
                return None
            split = _split(systems, pages)
            if not split:
                break
            at_narrowest = False
            for page in split:
                first, last = pages[page - 1]
                stretch = min(_stretch(m) for m in bars[first - 1:last])
                if stretch <= NARROWEST + 1e-6:
                    at_narrowest = True
                    continue
                stretch = max(NARROWEST, stretch * NARROWING)
                for measure in bars[first - 1:last]:
                    _set_stretch(measure, stretch)
                narrowed[page] = stretch
            if at_narrowest:
                if spatium <= SMALLEST_SPATIUM_MM + 1e-6:
                    break
                spatium = max(SMALLEST_SPATIUM_MM, spatium * SHRINKING)
                style.set_spatium(spatium)
    if narrowed:
        report.changes.append({"narrowed_pages": {str(page): round(stretch, 2) for
                                                  page, stretch in sorted(narrowed.items())}})
    if spatium != original:
        report.changes.append({"staff_space_mm": {"was": round(original, 3),
                                                  "now": round(spatium, 3)}})
    return split


def lay_out_like_source(source: Path, target: Path, bars_per_page: list[int],
                        convert: Converter | None = None) -> EditReport:
    """Give each page of the score the bars of one page of the source, as a new file.

    ``bars_per_page`` counts the bars on each page of the source, in order.
    ``convert(source, output)`` is a MuseScore conversion; given one, the score
    is laid out and measured, and a page whose bars ran onto a second system is
    narrowed until they fit.
    """
    report = EditReport(str(target))
    with ScoreFile.open(source) as sf:
        bars = sf.bars(sf.staff_element(1))
        pages = _pages(bars_per_page, len(bars))
        removed = _replace_breaks(bars, pages)
        report.changes.append({"page_breaks_after_bars": [last for _, last in pages],
                               "pages": len(pages)})
        if removed:
            report.changes.append({"breaks_removed_after_bars": removed})
        if sum(bars_per_page) < len(bars):
            report.notes.append(f"bars {sum(bars_per_page) + 1}-{len(bars)} come after the "
                                "last page given and are laid out by MuseScore")
        sf.save_as(target)
        if convert is None:
            report.notes.append("no MuseScore command line: check by eye that each page "
                                "holds its bars on one system")
            return report
        split = _fit(sf, target, bars, pages, convert, report)
        if split is None:
            return report
        report.changes.append({"pages_on_one_system": len(pages) - len(split),
                               "pages_still_split": split})
        if split:
            report.notes.append("pages " + ", ".join(map(str, split)) + " still run onto "
                                "a second system at the smallest staff space; widen the "
                                "page margins or narrow those bars by hand")
        sf.save_as(target)
    return report
