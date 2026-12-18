"""Read a score out of a PDF a notation program wrote, from its drawing itself.

A PDF exported by MuseScore (or by any program that prints with a SMuFL music
font) is not a picture. Every notehead, rest, accidental and articulation is a
character of the music font, with a code that says what it is and a position
given to a thousandth of a space; the staff lines, stems, beams and bar lines
are strokes and filled shapes with exact corners. Rendering such a page to
pixels and recognising it again throws that away and puts back errors that the
file never had. So this module reads the drawing: a head's step is arithmetic,
not a measurement, and a sharp is a sharp because the file says U+E262.

``mutool`` (MuPDF's command line) lists the drawing operations; it is run as a
separate program, like poppler and MuseScore. What is read:

* staves of five lines or one, systems, bar lines, repeats;
* clefs, key and time signatures, where they change;
* notes, chords, rests, dots, beams, flags, tuplets, stem tremolos, and two
  voices on one staff;
* ties, slurs, articulations, bowings, fermatas, dynamics, hairpins, words;
* rests of several bars.

Nothing is guessed. A symbol the reader does not know, a mark that stands at no
note and a bar that does not add up are listed as problems, with their place.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import pairwise
from pathlib import Path
from xml.etree import ElementTree as ET

from ..errors import MuseScoreMCPError

F = Fraction


class EngravedError(MuseScoreMCPError):
    """The file has no drawing to read, or mutool is missing."""

    code = "ENGRAVED_PDF_ERROR"


HEADS = {0xE0A2: F(1), 0xE0A3: F(1, 2), 0xE0A4: F(1, 4), 0xE0A0: F(2), 0xE0A1: F(2),
         0xE0A9: F(1, 4), 0xE0A8: F(1, 2)}
CROSS_HEADS = (0xE0A9, 0xE0A8)
RESTS = {0xE4E2: F(2), 0xE4E3: F(1), 0xE4E4: F(1, 2), 0xE4E5: F(1, 4), 0xE4E6: F(1, 8),
         0xE4E7: F(1, 16), 0xE4E8: F(1, 32), 0xE4E9: F(1, 64),
         0xE4F4: F(1), 0xE4F5: F(1, 2)}
FLAGS = {code: 1 + (code - 0xE240) // 2 for code in range(0xE240, 0xE24A)}
ACCIDENTALS = {0xE260: -1, 0xE261: 0, 0xE262: 1, 0xE263: 2, 0xE264: -2}
#: A clef and the diatonic number (7 * octave + step, C = 0) of its staff's bottom line.
CLEFS = {0xE050: ("G", 2, 0, 30), 0xE052: ("G", 2, -1, 23), 0xE053: ("G", 2, 1, 37),
         0xE062: ("F", 4, 0, 18), 0xE064: ("F", 4, -1, 11), 0xE065: ("F", 4, 1, 25),
         0xE069: ("percussion", None, 0, 30), 0xE06A: ("percussion", None, 0, 30)}
ARTICULATIONS = {
    0xE4A0: ("accent",), 0xE4A1: ("accent",), 0xE4A2: ("staccato",), 0xE4A3: ("staccato",),
    0xE4A4: ("tenuto",), 0xE4A5: ("tenuto",), 0xE4A6: ("staccatissimo",),
    0xE4A7: ("staccatissimo",), 0xE4AC: ("strong-accent",), 0xE4AD: ("strong-accent",),
    0xE4AE: ("strong-accent", "staccato"), 0xE4AF: ("strong-accent", "staccato"),
    0xE4B0: ("accent", "staccato"), 0xE4B1: ("accent", "staccato"),
    0xE4B2: ("tenuto", "staccato"), 0xE4B3: ("tenuto", "staccato"),
    0xE4B4: ("tenuto", "accent"), 0xE4B5: ("tenuto", "accent"),
    0xE610: ("down-bow",), 0xE611: ("down-bow",), 0xE612: ("up-bow",), 0xE613: ("up-bow",),
    0xE566: ("trill-mark",)}
FERMATAS = (0xE4C0, 0xE4C1)
DYNAMICS = {0xE520: "p", 0xE521: "m", 0xE522: "f", 0xE523: "r", 0xE524: "s", 0xE525: "z",
            0xE526: "n", 0xE52B: "pp", 0xE52A: "ppp", 0xE52C: "mp", 0xE52D: "mf",
            0xE52F: "ff", 0xE530: "fff", 0xE534: "fp", 0xE535: "fz", 0xE536: "sf",
            0xE537: "sfp", 0xE539: "sfz", 0xE53B: "sffz"}
REPEAT_DOT = 0xE044
REPEAT_DOTS = 0xE043
AUGMENTATION_DOT = 0xE1E7
DIGITS = {0xE080 + n: n for n in range(10)}
COMMON, CUT = 0xE08A, 0xE08B
#: Drawn beside the music and carrying nothing of it: the brackets' ends and braces.
IGNORED = {0xE000, 0xE003, 0xE004, *range(0xECA0, 0xECB8)}   # brackets; a metronome mark's note
STEPS = "CDEFGAB"
SHARP_ORDER, FLAT_ORDER = "FCGDAEB", "BEADGCF"


# -- the drawing ---------------------------------------------------------------------
@dataclass(frozen=True)
class Glyph:
    code: int
    x: float
    y: float
    size: float


@dataclass(frozen=True)
class Text:
    words: str
    x: float
    y: float
    size: float
    font: str
    right: float


@dataclass(frozen=True)
class Line:
    x0: float
    y0: float
    x1: float
    y1: float
    width: float


@dataclass(frozen=True)
class Shape:
    """A filled outline: its corners, sub-path by sub-path."""

    parts: tuple[tuple[tuple[float, float], ...], ...]

    @property
    def x0(self) -> float:
        return min(x for part in self.parts for x, _y in part)

    @property
    def x1(self) -> float:
        return max(x for part in self.parts for x, _y in part)

    @property
    def y0(self) -> float:
        return min(y for part in self.parts for _x, y in part)

    @property
    def y1(self) -> float:
        return max(y for part in self.parts for _x, y in part)


@dataclass(frozen=True)
class Arc:
    """A tie or slur: where it starts and ends, and how far it bows up (+) or down."""

    x0: float
    y0: float
    x1: float
    y1: float
    bow: float
    width: float = 0.0


@dataclass
class Drawing:
    page: int
    glyphs: list[Glyph] = field(default_factory=list)
    texts: list[Text] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    shapes: list[Shape] = field(default_factory=list)
    arcs: list[Arc] = field(default_factory=list)
    brackets: list[tuple[tuple[float, float], ...]] = field(default_factory=list)
    boxes: list[tuple[float, float, float, float]] = field(default_factory=list)


def _matrix(text: str | None) -> tuple[float, ...]:
    values = tuple(float(v) for v in (text or "1 0 0 1 0 0").split())
    return values if len(values) == 6 else (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _at(m: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def _path(element: ET.Element, m: tuple[float, ...]) -> tuple[list[list[tuple[float, float]]],
                                                              list[list[tuple[float, float]]]]:
    """A path's corner points and its curves, both sub-path by sub-path."""
    corners: list[list[tuple[float, float]]] = []
    curves: list[list[tuple[float, float]]] = []
    for op in element:
        if op.tag == "moveto":
            corners.append([_at(m, float(op.get("x", 0)), float(op.get("y", 0)))])
        elif op.tag == "lineto" and corners:
            corners[-1].append(_at(m, float(op.get("x", 0)), float(op.get("y", 0))))
        elif op.tag == "curveto" and corners:
            points = [_at(m, float(op.get(f"x{n}", 0)), float(op.get(f"y{n}", 0)))
                      for n in (1, 2, 3)]
            curves.append([corners[-1][-1], *points])
            corners[-1].append(points[-1])
    return corners, curves


#: A character XML 1.0 does not allow, written as itself.
NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
#: A character written as a numeric reference.
REFERENCE = re.compile(r"&#(x[0-9A-Fa-f]+|[0-9]+);")


def _allowed_reference(match: re.Match[str]) -> str:
    number = match.group(1)
    code = int(number[1:], 16) if number[0] == "x" else int(number)
    return match.group(0) if code <= 0x10FFFF and not NOT_XML.match(chr(code)) else "\ufffd"


def _well_formed(trace: str) -> str:
    """``trace`` with every character XML cannot hold made U+FFFD.

    ``mutool`` writes a glyph's ``unicode`` as the PDF's font maps it, and a font
    may map a glyph to U+FFFE, U+FFFF or a control character, raw or as a
    reference (older versions), which no XML parser accepts. Such a glyph is
    not a music symbol (those are private-use characters, which XML allows), so
    it stands as an unknown character, as mutool already writes most of them.
    """
    return REFERENCE.sub(_allowed_reference, NOT_XML.sub("\ufffd", trace))


def drawing_of(trace: str, page: int) -> Drawing:
    """The drawing of one page, from the text ``mutool trace`` prints for it."""
    try:
        root = ET.fromstring(_well_formed(trace))
    except ET.ParseError as error:
        raise EngravedError(f"mutool's listing of page {page}'s drawing could not be "
                            f"read: {error}") from error
    out = Drawing(page)
    for element in root.iter():
        if element.tag == "fill_text":
            _read_text(element, out)
        elif element.tag == "stroke_path":
            _read_stroke(element, out)
        elif element.tag == "fill_path":
            m = _matrix(element.get("transform"))
            corners, curves = _path(element, m)
            if (element.get("color") or "0").split()[0] not in ("0", "0.0") and not curves:
                continue                # the page's white ground
            if not curves:
                out.shapes.append(Shape(tuple(tuple(part) for part in corners)))
    # a slur entered twice is printed twice in one place, and is one slur
    out.arcs = list({tuple(round(v, 1) for v in (a.x0, a.y0, a.x1, a.y1, a.bow)): a
                     for a in out.arcs}.values())
    return out


def _read_text(element: ET.Element, out: Drawing) -> None:
    m = _matrix(element.get("transform"))
    words, start, size, font, right = "", None, 0.0, "", 0.0
    for span in element.findall("span"):
        trm = [float(v) for v in (span.get("trm") or "1 0 0 1").split()]
        for glyph in span.findall("g"):
            x, y = _at(m, float(glyph.get("x", 0)), float(glyph.get("y", 0)))
            character = glyph.get("unicode") or ""
            scale = abs(trm[0] * m[0])
            if len(character) == 1 and 0xE000 <= ord(character) <= 0xF8FF:
                out.glyphs.append(Glyph(ord(character), x, y, scale))
                continue
            if start is None:
                start, size, font = (x, y), scale, span.get("font") or ""
            words += character
            right = x + float(glyph.get("adv") or 0) * scale
    if start is not None and words.strip():
        out.texts.append(Text(" ".join(words.split()), start[0], start[1], size, font, right))


def _read_stroke(element: ET.Element, out: Drawing) -> None:
    m = _matrix(element.get("transform"))
    width = float(element.get("linewidth") or 0) * abs(m[0])
    corners, curves = _path(element, m)
    if curves:
        lines = sum(1 for op in element if op.tag == "lineto")
        if lines >= 3:                  # a rehearsal mark's rounded box
            points = [p for part in corners for p in part]
            out.boxes.append((min(x for x, _y in points), min(y for _x, y in points),
                              max(x for x, _y in points), max(y for _x, y in points)))
            return
        start, end = curves[0][0], curves[0][3]
        middle = (curves[0][1][1] + curves[0][2][1]) / 2
        if start[0] > end[0]:
            start, end = end, start
        out.arcs.append(Arc(*start, *end, (start[1] + end[1]) / 2 - middle, width))
        return
    for part in corners:
        if len(part) == 2:
            (x0, y0), (x1, y1) = part
            if x1 < x0 or (x1 == x0 and y1 < y0):
                x0, y0, x1, y1 = x1, y1, x0, y0
            out.lines.append(Line(x0, y0, x1, y1, width))
        elif len(part) == 3:
            out.brackets.append(tuple(part))
        elif len(part) >= 4:
            out.boxes.append((min(x for x, _y in part), min(y for _x, y in part),
                              max(x for x, _y in part), max(y for _x, y in part)))


#: Seconds ``mutool trace`` may take over the pages asked for.
TRACE_TIMEOUT = 300


def available() -> bool:
    return shutil.which("mutool") is not None


def read_drawings(path: Path, pages: list[int] | None = None) -> list[Drawing]:
    """The drawings of a PDF's pages (all of them by default)."""
    if not available():
        raise EngravedError("reading a PDF's own drawing needs mutool (the mupdf-tools "
                            "package)")
    try:
        run = subprocess.run(["mutool", "trace", str(path),
                              ",".join(map(str, pages)) if pages else "1-N"],
                             capture_output=True, timeout=TRACE_TIMEOUT, check=False)
    except subprocess.TimeoutExpired as error:
        raise EngravedError(f"mutool did not list {path.name}'s drawing within "
                            f"{TRACE_TIMEOUT} seconds; ask for fewer pages") from error
    text = run.stdout.decode("utf-8", "replace")
    found = []
    for match in re.finditer(r'<page number="(\d+)".*?</page>', text, re.S):
        found.append(drawing_of(match.group(0), int(match.group(1))))
    if not found:
        raise EngravedError("mutool listed no pages",
                            details={"stderr": run.stderr.decode("utf-8", "replace")[-500:]})
    return found


def is_engraved(drawing: Drawing) -> bool:
    """Whether a page's music is drawn with a SMuFL font, so that it can be read."""
    return (sum(1 for g in drawing.glyphs if g.code in HEADS or g.code in RESTS) > 0
            and len(drawing.lines) > 4)


# -- staves and bars -----------------------------------------------------------------
@dataclass
class Staff:
    top: float
    bottom: float
    left: float
    right: float
    lines: int
    space: float

    @property
    def middle(self) -> float:
        return (self.top + self.bottom) / 2


@dataclass
class BarLine:
    x0: float
    x1: float
    strokes: int
    heavy: bool
    forward: bool = False
    backward: bool = False
    heavy_first: bool = False


@dataclass
class Chord:
    """A chord or a rest, as drawn."""

    x: float                       # its left edge
    centre: float
    heads: list[Glyph]
    value: Fraction                # what it is worth as printed, dots included
    rest: bool = False
    stem: Line | None = None
    up: bool | None = None
    beams: int = 0
    dots: int = 0
    tremolo: int = 0
    steps: list[int] = field(default_factory=list)      # diatonic numbers
    printed: dict[int, int] = field(default_factory=dict)   # step -> accidental drawn
    alters: dict[int, int] = field(default_factory=dict)
    marks: list[str] = field(default_factory=list)
    fermata: bool = False
    tuplet: tuple[int, int] | None = None
    tuplet_start: bool = False
    tuplet_stop: bool = False
    ties_from: set[int] = field(default_factory=set)
    ties_to: set[int] = field(default_factory=set)
    slur_starts: int = 0
    slur_stops: int = 0
    fingers: dict[int, str] = field(default_factory=dict)   # step -> finger printed
    whole_bar: bool = False
    cross: bool = False
    grace: str | None = None       # "slashed" or "plain"
    voice: int = 1
    onset: Fraction = field(default_factory=F)
    top: float = 0.0
    bottom: float = 0.0
    bar: Bar | None = None

    @property
    def lasting(self) -> Fraction:
        if self.grace:
            return F(0)
        return self.value * F(self.tuplet[1], self.tuplet[0]) if self.tuplet else self.value


@dataclass
class Bar:
    number: int
    staff: int
    x0: float
    x1: float
    page: int
    system: int
    length: Fraction
    key: int
    clef: int
    key_change: int | None = None
    time_change: tuple[int, int] | None = None
    clef_change: int | None = None
    voices: dict[int, list[Chord]] = field(default_factory=dict)
    words: list[tuple[Fraction, str, str, str]] = field(default_factory=list)
    many: int = 1                  # how many bars a multi-bar rest stands for
    lines: int = 5                 # of its staff
    left: BarLine | None = None
    right: BarLine | None = None
    chords: list[Chord] = field(default_factory=list)


@dataclass
class Hairpin:
    kind: str
    start: tuple[int, Fraction]
    stop: tuple[int, Fraction]
    below: bool = True


@dataclass
class Reading:
    """What a PDF holds: for each staff of its systems, its bars in order."""

    staves: list[list[Bar]] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    hairpins: list[list[Hairpin]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)


def _space(drawing: Drawing) -> float:
    """The staff space: a SMuFL font is drawn at four of them to its em."""
    sizes = Counter(round(g.size, 3) for g in drawing.glyphs
                    if g.code in HEADS or g.code in RESTS or g.code in CLEFS)
    return sizes.most_common(1)[0][0] / 4 if sizes else 0.0


def staves_of(drawing: Drawing) -> list[Staff]:
    """The staves of a page, top to bottom."""
    space = _space(drawing)
    flat = [line for line in drawing.lines if abs(line.y1 - line.y0) < 0.02
            and line.x1 - line.x0 > 2 * space]
    if not flat or not space:
        return []
    by_width: dict[float, float] = defaultdict(float)
    for line in flat:
        by_width[round(line.width, 3)] += line.x1 - line.x0
    # ledger lines are many and short; the staff's own are the longest in all
    width = max(by_width, key=lambda w: by_width[w])
    rows: list[list[float]] = []
    for line in sorted((item for item in flat if abs(item.width - width) < 0.01),
                       key=lambda item: item.y0):
        if rows and abs(rows[-1][0] - line.y0) < 0.04 * space:
            rows[-1][1] = min(rows[-1][1], line.x0)
            rows[-1][2] = max(rows[-1][2], line.x1)
        else:
            rows.append([line.y0, line.x0, line.x1])
    rows = [row for row in rows if row[2] - row[1] > 8 * space]
    out: list[Staff] = []
    index = 0
    while index < len(rows):
        run = [rows[index]]
        while index + len(run) < len(rows) and abs(
                rows[index + len(run)][0] - run[-1][0] - space) < 0.06 * space:
            run.append(rows[index + len(run)])
        out.append(Staff(run[0][0], run[-1][0], sorted(r[1] for r in run)[len(run) // 2],
                         max(r[2] for r in run), len(run), space))
        index += len(run)
    return out


def _systems(drawing: Drawing, staves: list[Staff]) -> list[list[int]]:
    """The staves joined by a line at their left edge, as lists of positions."""
    owner = list(range(len(staves)))
    for line in drawing.lines:
        if abs(line.x1 - line.x0) > 0.02:
            continue
        joined = [i for i, staff in enumerate(staves)
                  if abs(line.x0 - staff.left) < 0.8 * staff.space
                  and line.y0 <= staff.bottom + (0.15 if staff.lines > 1 else 2.1) * staff.space
                  and line.y1 >= staff.top - (0.15 if staff.lines > 1 else 2.1) * staff.space]
        for other in joined[1:]:
            a, b = owner[joined[0]], owner[other]
            owner = [a if value == b else value for value in owner]
    groups: dict[int, list[int]] = defaultdict(list)
    for index, value in enumerate(owner):
        groups[value].append(index)
    return sorted(groups.values())


def _head_width(head: Glyph) -> float:
    return 1.18 * head.size / 4


def _touches(line: Line, head: Glyph, space: float) -> bool:
    width = _head_width(head)
    return ((abs(line.x0 - head.x) < 0.25 * space or abs(line.x0 - head.x - width) < 0.25 * space)
            and line.y0 - 0.4 * space <= head.y <= line.y1 + 0.4 * space)


class _Page:
    """One page taken apart: its staves, with what stands on each."""

    def __init__(self, drawing: Drawing, problems: list[str]) -> None:
        self.drawing = drawing
        self.problems = problems
        self.staves = staves_of(drawing)
        self.systems = _systems(drawing, self.staves)
        self.space = self.staves[0].space if self.staves else 1.0
        self.heads = [g for g in drawing.glyphs if g.code in HEADS]
        self.home: dict[int, int] = {}
        self.dots: dict[int, set[float]] | None = None
        if self.staves:
            self._find_homes()
        upright = [line for line in drawing.lines if abs(line.x1 - line.x0) < 0.02]
        self.stems: list[Line] = []
        self.uprights: list[Line] = []
        for line in upright:
            near = [h for h in self.heads if _touches(line, h, self.space)]
            (self.stems if near else self.uprights).append(line)

    def _find_homes(self) -> None:
        """Which staff each symbol belongs to.

        Between two staves the nearer one is not always it: a note high above
        its staff may stand closer to the staff over it. Its ledger lines say
        whose it is, and an accidental goes with the head it stands against.
        """
        space = self.space
        ledgers = [line for line in self.drawing.lines if abs(line.y1 - line.y0) < 0.02
                   and line.x1 - line.x0 < 4 * space]
        for head in self.heads:
            options = []
            middle = head.x + _head_width(head) / 2
            for index, staff in enumerate(self.staves):
                if staff.top - 0.6 * space <= head.y <= staff.bottom + 0.6 * space:
                    options = [(0, 0.0, index)]
                    break
                above = head.y < staff.top
                away = staff.top - head.y if above else head.y - staff.bottom
                count = int(away / space + 0.1)
                if not count or count > 9:
                    continue
                edge = staff.top if above else staff.bottom
                rungs = [edge + (-k if above else k) * space for k in range(1, count + 1)]
                if all(any(abs(line.y0 - y) < 0.1 * space and line.x0 - 0.2 * space <= middle
                           <= line.x1 + 0.2 * space for line in ledgers) for y in rungs):
                    options.append((1, away, index))
            self.home[id(head)] = min(options)[2] if options else self.nearest(head.y)
        for glyph in self.drawing.glyphs:
            if glyph.code in HEADS:
                continue
            home = self.nearest(glyph.y)
            if glyph.code in ACCIDENTALS:
                beside = [h for h in self.heads if abs(h.y - glyph.y) < 0.15 * space
                          and 0 < h.x - glyph.x < 5 * space]
                if beside:
                    home = self.home[id(min(beside, key=lambda h: h.x))]
            self.home[id(glyph)] = home

    def nearest(self, y: float) -> int:
        return min(range(len(self.staves)),
                   key=lambda i: max(self.staves[i].top - y, y - self.staves[i].bottom, 0.0))

    def say(self, staff: int, x: float, what: str) -> None:
        self.problems.append(f"page {self.drawing.page}, staff {staff + 1}, x {x:.0f}: {what}")

    # bar lines ----------------------------------------------------------------------
    def bar_lines(self, index: int) -> list[BarLine]:
        staff = self.staves[index]
        space = staff.space
        found = []
        for line in self.uprights:
            if staff.lines > 1:
                across = line.y0 <= staff.top + 0.25 * space and \
                    line.y1 >= staff.bottom - 0.25 * space
            else:
                # taller than the ends of a multi-bar rest's thick line
                across = line.y0 < staff.top - 1.5 * space and line.y1 > staff.top + 1.5 * space
            if across and staff.left - space < line.x0 < staff.right + space:
                found.append(line)
        found.sort(key=lambda line: line.x0)
        groups: list[list[Line]] = []
        for line in found:
            if groups and line.x0 - groups[-1][-1].x0 < 1.3 * space:
                groups[-1].append(line)
            else:
                groups.append([line])
        dots = [g for g in self.drawing.glyphs if g.code in (REPEAT_DOT, REPEAT_DOTS)
                and staff.top - space < g.y < staff.bottom + space]
        out = []
        for group in groups:
            xs = sorted({round(line.x0, 1) for line in group})
            heavy = [line for line in group if line.width > 0.35 * space]
            bar = BarLine(group[0].x0, group[-1].x0, len(xs), bool(heavy),
                          heavy_first=bool(heavy) and heavy[0].x0 <= xs[0] + 0.05)
            bar.forward = any(0 < g.x - bar.x1 < 1.5 * space for g in dots)
            bar.backward = any(0 < bar.x0 - g.x < 1.5 * space for g in dots)
            out.append(bar)
        return out


def _line_step(clef: int) -> int:
    return C_CLEFS[clef][3] if clef in C_CLEFS else CLEFS[clef][3]


#: A C clef on each line: the same glyph, told apart by where it stands.
C_CLEFS = {-line: ("C", line, 0, 28 - 2 * (line - 1)) for line in range(1, 6)}


def clef_spec(clef: int) -> tuple[str, int | None, int]:
    """A clef the reader found: its sign, its line and its octave change."""
    sign, line, octave, _bottom = C_CLEFS[clef] if clef in C_CLEFS else CLEFS[clef]
    return sign, line, octave


def _key_steps(clef: int, fifths: int) -> list[int]:
    """The staff steps (0 the bottom line) a key signature is drawn on."""
    order = SHARP_ORDER if fifths > 0 else FLAT_ORDER
    sharps = [8, 5, 9, 6, 3, 7, 4]          # in the treble clef, from the bottom line
    flats = [4, 7, 3, 6, 2, 5, 1]
    treble = sharps if fifths > 0 else flats
    bottom = _line_step(clef) % 7
    out = []
    for letter, high in zip(order[:abs(fifths)], treble, strict=False):
        step = (STEPS.index(letter) - bottom) % 7
        while step + 7 <= high + 1:
            step += 7
        out.append(step)
    return out


def _step_of(staff: Staff, y: float) -> int:
    return round((staff.bottom - y) / (staff.space / 2)) if staff.lines > 1 \
        else round((staff.top - y) / (staff.space / 2)) + 4


def _matched(edges: list[tuple[float, int, int]]) -> dict[int, int]:
    """Each number with one group, the nearest first, and then as many as can be: a
    number left over takes a group whose own number has another to go to."""
    taken: dict[int, int] = {}                  # group -> number
    given: dict[int, int] = {}
    for _cost, number, group in sorted(edges):
        if number not in given and group not in taken:
            given[number], taken[group] = group, number
    options: dict[int, list[int]] = defaultdict(list)
    for _cost, number, group in sorted(edges):
        options[number].append(group)

    def settle(number: int, seen: set[int]) -> bool:
        for group in options[number]:
            if group in seen:
                continue
            seen.add(group)
            if group not in taken or settle(taken[group], seen):
                given[number], taken[group] = group, number
                return True
        return False

    for number in options:
        if number not in given:
            settle(number, set())
    return given


def _on_its_side(glyph: Glyph, chord: Chord) -> bool:
    """SMuFL has every articulation twice, to stand above a note and below it: the
    code says on which side its note is, so a dot between two staves is no doubt."""
    if glyph.code == 0xE566 or glyph.code in (0xE610, 0xE612):
        return glyph.y < chord.bottom
    heads = [head.y for head in chord.heads]
    return glyph.y < max(heads) if glyph.code % 2 == 0 else glyph.y > min(heads)


def _voices(chords: list[Chord], length: Fraction, middle: float, space: float
            ) -> list[tuple[int, Fraction]] | None:
    """Each chord's voice and onset, or None if no reading of the bar adds up.

    What stands in one column sounds together, and a column further right
    sounds later. A bar is first read as one voice; if that does not fill it,
    as two, the upper one in every column where both have something. The lower
    voice may come and go, as an engraver leaves its rests out.
    """
    columns: list[list[int]] = []
    for n, chord in enumerate(chords):
        if chord.grace:
            continue
        if columns and chord.centre - chords[columns[-1][0]].centre < 0.9 * space:
            columns[-1].append(n)
        else:
            columns.append([n])
    if any(len(column) > 2 for column in columns):
        return None

    def higher(n: int) -> tuple:
        chord = chords[n]
        if chord.rest:
            return (1, chord.heads[0].y)
        return (0 if chord.up else 2, chord.heads[0].y)

    best: list[tuple[int, list[tuple[int, Fraction] | None]]] = []

    def search(column: int, ends: tuple[Fraction, Fraction], last: Fraction, cost: int,
               given: list[tuple[int, Fraction] | None]) -> None:
        if best and cost >= best[0][0]:
            return
        if column == len(columns):
            if ends[0] == length and ends[1] <= length:
                total = cost + (1 if ends[1] not in (0, length) else 0)
                if not best or total < best[0][0]:
                    best[:] = [(total, list(given))]
            return
        here = sorted(columns[column], key=higher)
        if len(here) == 2:
            at = ends[0]
            if at <= last or ends[1] > at:
                return
            gap = 1 if ends[1] < at else 0
            new = list(given)
            new[here[0]], new[here[1]] = (1, at), (2, at)
            search(column + 1, (at + chords[here[0]].lasting, at + chords[here[1]].lasting),
                   at, cost + gap, new)
            return
        n = here[0]
        chord = chords[n]
        for voice in (0, 1):
            at = ends[voice]
            if at <= last or at >= length:
                continue
            new = list(given)
            new[n] = (voice + 1, at)
            after = (at + chord.lasting, ends[1]) if voice == 0 else (ends[0], at + chord.lasting)
            against = 2 if (voice == 1 and chord.up) else 0
            search(column + 1, after, at, cost + voice + against, new)

    search(0, (F(0), F(0)), F(-1), 0, [None] * len(chords))
    if not best:
        return None
    told = best[0][1]
    # a grace note stands at the onset, and in the voice, of the note it leans on
    for n in range(len(chords) - 1, -1, -1):
        if told[n] is None:
            told[n] = told[n + 1] if n + 1 < len(chords) else (1, length)
    return [item for item in told if item is not None]


@dataclass
class _State:
    """What is in force on a staff where a bar starts."""

    key: int = 0
    clef: int | None = None
    time: tuple[int, int] = (4, 4)
    number: int = 1


class _Reader:
    def __init__(self, drawings: list[Drawing]) -> None:
        self.out = Reading()
        self.pages = [_Page(d, self.out.problems) for d in drawings if staves_of(d)]
        self.arcs: dict[int, list[tuple[int, _Page, int, Arc]]] = defaultdict(list)
        self.open_hairpins: dict[int, bool] = {}

    # one staff ----------------------------------------------------------------------
    def read(self) -> Reading:
        count = max(len(system) for page in self.pages for system in page.systems)
        self.out.staves = [[] for _ in range(count)]
        self.out.names = [""] * count
        self.out.hairpins = [[] for _ in range(count)]
        self.state = [_State() for _ in range(count)]
        order = 0
        for page in self.pages:
            read: list[tuple[list[int], list[list[Bar]]]] = []
            for system in page.systems:
                if len(system) != count:
                    self.out.problems.append(
                        f"page {page.drawing.page}: a system of {len(system)} staves where "
                        f"others have {count}; its staves are read from the top down")
                read.append((system, [self.read_staff(page, index, position, order)
                                      for position, index in enumerate(system)]))
                for index, bars in zip(*read[-1], strict=True):
                    for bar in bars:
                        self.chords(page, index, bar)
                order += 1
            self.tuplets(page, read)
            for system, found in read:
                self.place(page, system, found)
        for position, bars in enumerate(self.out.staves):
            self.accidentals(bars)
            self.curves(position, bars)
        return self.out

    def read_staff(self, page: _Page, index: int, position: int, order: int) -> list[Bar]:
        staff = page.staves[index]
        space = staff.space
        lines = page.bar_lines(index)
        if lines and lines[0].x1 < staff.left + 1.5 * space and not lines[0].forward:
            lines = lines[1:]
        if not lines or (lines[-1].x0 < staff.right - 2 * space and self._has_notes(
                page, index, lines[-1].x1, staff.right + space)):
            lines.append(BarLine(staff.right, staff.right, 0, False))
        state = self.state[position]
        if not self.out.names[position]:
            names = [t.words for t in page.drawing.texts
                     if t.right < staff.left and abs(t.y - staff.middle) < 2.2 * space]
            self.out.names[position] = " ".join(names)
        bars: list[Bar] = []
        left = staff.left
        left_line: BarLine | None = None
        for line in lines:
            if line.forward and line.x0 < staff.left + 14 * space and not bars \
                    and not self._has_notes(page, index, left, line.x0):
                self._header(page, index, position, left, line.x0, state, None)
                left, left_line = line.x1, line
                continue
            bar = Bar(state.number, position, left, line.x0, page.drawing.page, order,
                      F(*state.time), state.key, state.clef or 0xE050)
            bar.left, bar.right, bar.lines = left_line, line, staff.lines
            self._header(page, index, position, left, line.x0, state, bar)
            bar.length, bar.key = F(*state.time), state.key
            bar.clef = state.clef or 0xE050
            bar.many = self._many(page, index, bar)
            state.number += bar.many
            bars.append(bar)
            left, left_line = line.x1, line
        self.out.staves[position].extend(bars)
        return bars

    def _has_notes(self, page: _Page, index: int, x0: float, x1: float) -> bool:
        return any(x0 < g.x < x1 and page.home[id(g)] == index
                   for g in page.drawing.glyphs if g.code in HEADS or g.code in RESTS)

    def _many(self, page: _Page, index: int, bar: Bar) -> int:
        """The bars a multi-bar rest stands for: its thick line and the number over it."""
        staff = page.staves[index]
        thick = [line for line in page.drawing.lines
                 if abs(line.y1 - line.y0) < 0.02 and line.width > 0.5 * staff.space
                 and bar.x0 < line.x0 < bar.x1
                 and staff.top - 0.1 < line.y0 < staff.bottom + 0.1]
        if not thick:
            return 1
        digits = sorted((g for g in page.drawing.glyphs if g.code in DIGITS
                         and bar.x0 < g.x < bar.x1
                         and staff.top - 5 * staff.space < g.y
                         < staff.top - (1.5 if staff.lines == 1 else 0) * staff.space),
                        key=lambda g: g.x)
        if not digits:
            page.say(index, bar.x0, "a rest of several bars without its number")
            return 1
        return int("".join(str(DIGITS[g.code]) for g in digits))

    # clef, key and time -------------------------------------------------------------
    def _header(self, page: _Page, index: int, position: int, x0: float, x1: float,
                state: _State, bar: Bar | None) -> None:
        staff = page.staves[index]
        space = staff.space
        here = [g for g in page.drawing.glyphs if x0 - 0.3 * space <= g.x < x1 + 0.2 * space
                and page.home[id(g)] == index]
        first = min((g.x for g in here if g.code in HEADS or g.code in RESTS), default=x1)
        clefs = [g for g in here if (g.code in CLEFS or g.code == 0xE05C) and g.x < first]
        for glyph in sorted(clefs, key=lambda g: g.x):
            code = glyph.code
            if code == 0xE05C:
                code = -(1 + round((staff.bottom - glyph.y) / space))
            if state.clef is not None and code != state.clef and bar is not None:
                bar.clef_change = code
            state.clef = code
        if state.clef is None:
            state.clef = 0xE050
        # what is left of the accidentals once the notes have theirs is the key
        taken = {id(a) for chord_accidentals in self._note_accidentals(page, index, here).values()
                 for a in chord_accidentals}
        spare = sorted((g for g in here if g.code in ACCIDENTALS and id(g) not in taken),
                       key=lambda g: g.x)
        if spare:
            signs = [ACCIDENTALS[g.code] for g in spare]
            steps = [_step_of(staff, g.y) for g in spare]
            shown = [(s, p) for s, p in zip(signs, steps, strict=True) if s]
            fifths = sum(1 if s > 0 else -1 for s, _p in shown)
            wanted = _key_steps(state.clef, fifths) if fifths else []
            if sorted(p % 7 for _s, p in shown) != sorted(p % 7 for p in wanted) \
                    or len({s for s, _p in shown}) > 1:
                page.say(index, spare[0].x, f"accidentals {signs} at steps {steps} belong to "
                                            "no note and are no key signature")
            elif fifths != state.key:
                if bar is not None:
                    bar.key_change = fifths
                state.key = fifths
        digits = [g for g in here if g.code in DIGITS and staff.top - 0.2 * space <= g.y
                  <= staff.bottom + 0.2 * space]
        if staff.lines == 1:
            digits = [g for g in here if g.code in DIGITS
                      and abs(g.y - staff.top) <= 1.3 * space]
        if digits:
            upper = "".join(str(DIGITS[g.code]) for g in sorted(digits, key=lambda g: g.x)
                            if g.y < staff.middle)
            lower = "".join(str(DIGITS[g.code]) for g in sorted(digits, key=lambda g: g.x)
                            if g.y >= staff.middle)
            if upper and lower:
                time = (int(upper), int(lower))
                if time != state.time or state.number == 1:
                    if bar is not None:
                        bar.time_change = time
                    state.time = time
            else:
                page.say(index, digits[0].x, "half a time signature")
        for glyph in here:
            if glyph.code in (COMMON, CUT):
                state.time = (4, 4) if glyph.code == COMMON else (2, 2)
                if bar is not None:
                    bar.time_change = state.time

    def _note_accidentals(self, page: _Page, index: int, here: list[Glyph]
                          ) -> dict[int, list[Glyph]]:
        """The accidentals that stand against a head of their own step: head id -> them."""
        staff = page.staves[index]
        space = staff.space
        heads = [g for g in here if g.code in HEADS]
        signs = [g for g in here if g.code in ACCIDENTALS]
        out: dict[int, list[Glyph]] = {}
        for sign in signs:
            same = [h for h in heads if abs(h.y - sign.y) < 0.15 * space
                    and 0 < h.x - sign.x < 5 * space]
            if not same:
                continue
            head = min(same, key=lambda h: h.x)
            # nothing but this chord's other accidentals may stand between the two
            between = sorted(g.x for g in signs if sign.x <= g.x < head.x)
            edges = [*between, min(h.x for h in heads if abs(h.x - head.x) < 1.4 * space)]
            widest = max(b - a for a, b in pairwise(edges))
            if widest < 1.65 * space:
                out.setdefault(id(head), []).append(sign)
        return out

    # notes --------------------------------------------------------------------------
    def place(self, page: _Page, system: list[int], found: list[list[Bar]]) -> None:
        """Everything the page draws on one system, put into its bars."""
        everything = [chord for bars in found for bar in bars for chord in bar.chords]
        for bars in found:
            for bar in bars:
                self.rhythm(page, system[bar.staff], bar)
        self.articulations(page, system, everything)
        self.fingerings(page, system, everything)
        self.directions(page, system, found)
        self.hairpins(page, system, found)
        for arc in page.drawing.arcs:
            choice = self._arc_staff(page, system, arc, everything)
            if choice is not None:
                self.arcs[choice].append((found[choice][0].system, page, system[choice], arc))

    def chords(self, page: _Page, index: int, bar: Bar) -> None:
        staff = page.staves[index]
        space = staff.space
        here = [g for g in page.drawing.glyphs
                if bar.x0 - 0.2 * space < g.x < bar.x1 and page.home[id(g)] == index]
        heads = [g for g in here if g.code in HEADS]
        signs = self._note_accidentals(page, index, here)
        flags = [g for g in page.drawing.glyphs if g.code in FLAGS]
        bottom = _line_step(bar.clef)
        groups: list[tuple[Line | None, list[Glyph]]] = []
        stemmed: set[int] = set()
        for upright in page.stems:
            if not bar.x0 - space < upright.x0 < bar.x1 + space:
                continue
            on = [h for h in heads if _touches(upright, h, space) and HEADS[h.code] < 1]
            if on:
                groups.append((upright, on))
                stemmed |= {id(h) for h in on}
        for head in sorted((h for h in heads if id(h) not in stemmed), key=lambda h: h.x):
            near = next((g for g in groups if g[0] is None
                         and abs(g[1][0].x - head.x) < 1.4 * space), None)
            if near is not None:
                near[1].append(head)
            else:
                groups.append((None, [head]))
        for stem, on in groups:
            value = min(HEADS[h.code] for h in on)
            chord = Chord(min(h.x for h in on), 0.0, sorted(on, key=lambda h: -h.y), value,
                          stem=stem, cross=any(h.code in CROSS_HEADS for h in on))
            chord.centre = chord.x + 0.59 * space
            chord.top, chord.bottom = min(h.y for h in on), max(h.y for h in on)
            if stem is not None:
                above = chord.top - stem.y0
                below = stem.y1 - chord.bottom
                chord.up = above > below
                tip = stem.y0 if chord.up else stem.y1
                chord.centre = (stem.x0 - 0.59 * space if chord.up else stem.x0 + 0.59 * space)
                chord.beams = self._beams(page, stem, chord)
                flag = [g for g in flags if abs(g.x - stem.x0) < 0.3 * space
                        and abs(g.y - tip) < 1.2 * space]
                if on[0].size < 3.4 * space:
                    chord.grace = "slashed" if any(
                        abs(line.y1 - line.y0) > 0.3 * space and line.x1 - line.x0 > 0.3 * space
                        and line.x0 < stem.x0 < line.x1
                        and stem.y0 - space < (line.y0 + line.y1) / 2 < stem.y1 + space
                        for line in page.drawing.lines) else "plain"
                if flag:
                    chord.beams = max(chord.beams, FLAGS[flag[0].code])
                if value == F(1, 4):
                    chord.value = F(1, 4) / 2 ** chord.beams
                chord.top, chord.bottom = min(chord.top, stem.y0), max(chord.bottom, stem.y1)
                chord.tremolo = self._tremolo(page, stem)
            elif value < 1:
                page.say(index, chord.x, "a head without its stem")
            self._dot(chord, len({x for h in on for x in self.dotted(page).get(id(h), ())}))
            for head in chord.heads:
                step = bottom + _step_of(staff, head.y)
                if step in chord.steps:
                    continue
                chord.steps.append(step)
                for sign in signs.get(id(head), []):
                    chord.printed[step] = ACCIDENTALS[sign.code]
            chord.steps.sort()
            chord.bar = bar
            bar.chords.append(chord)
        for glyph in here:
            if glyph.code not in RESTS:
                continue
            chord = Chord(glyph.x, glyph.x + 0.5 * space, [glyph], RESTS[glyph.code], rest=True)
            self._dot(chord, len(self.dotted(page).get(id(glyph), ())))
            chord.top, chord.bottom, chord.bar = glyph.y - space, glyph.y + space, bar
            bar.chords.append(chord)
        bar.chords.sort(key=lambda c: c.x)
        self.out.counts["heads"] += len(heads)

    def dotted(self, page: _Page) -> dict[int, set[float]]:
        """The augmentation dots of each head and rest: the nearest one to their left."""
        if page.dots is None:
            space = page.space
            page.dots = defaultdict(set)
            for dot in page.drawing.glyphs:
                if dot.code != AUGMENTATION_DOT:
                    continue
                near = [(dot.x - g.x, abs(dot.y - g.y), g) for g in page.drawing.glyphs
                        if (g.code in HEADS or g.code in RESTS) and 0 < dot.x - g.x < 4 * space
                        and abs(dot.y - g.y) < (0.7 if g.code in HEADS else 1.2) * space]
                if not near:
                    page.say(page.nearest(dot.y), dot.x, "a dot beside no note")
                    continue
                page.dots[id(min(near, key=lambda item: item[:2])[2])].add(round(dot.x, 1))
        return page.dots

    @staticmethod
    def _dot(chord: Chord, count: int) -> None:
        chord.dots = count
        chord.value = chord.value * (2 - F(1, 2 ** count))

    def _beams(self, page: _Page, stem: Line, chord: Chord) -> int:
        space = page.space
        found = 0
        for shape in page.drawing.shapes:
            if len(shape.parts) != 1 or not shape.x0 - 0.15 * space <= stem.x0 \
                    <= shape.x1 + 0.15 * space:
                continue
            if self._is_tremolo(shape, stem, space):
                continue
            where = self._height_at(shape, stem.x0)
            if stem.y0 - 0.45 * space <= where <= stem.y1 + 0.45 * space:
                found += 1
        return found

    @staticmethod
    def _height_at(shape: Shape, x: float) -> float:
        corners = sorted(set(shape.parts[0]))
        left = [y for px, y in corners if abs(px - shape.x0) < 0.05]
        right = [y for px, y in corners if abs(px - shape.x1) < 0.05]
        if not left or not right or shape.x1 - shape.x0 < 0.01:
            return (shape.y0 + shape.y1) / 2
        a, b = sum(left) / len(left), sum(right) / len(right)
        return a + (b - a) * (x - shape.x0) / (shape.x1 - shape.x0)

    @staticmethod
    def _is_tremolo(shape: Shape, stem: Line, space: float) -> bool:
        middle = (shape.x0 + shape.x1) / 2
        return shape.x1 - shape.x0 < 1.8 * space and abs(middle - stem.x0) < 0.2 * space

    def _tremolo(self, page: _Page, stem: Line) -> int:
        space = page.space
        for shape in page.drawing.shapes:
            if self._is_tremolo(shape, stem, space) and shape.y1 > stem.y0 - space \
                    and shape.y0 < stem.y1 + space:
                return len(shape.parts)
        return 0

    # tuplets ------------------------------------------------------------------------
    def tuplets(self, page: _Page, read: list[tuple[list[int], list[list[Bar]]]]) -> None:
        space = page.space
        numbers = [t for t in page.drawing.texts if re.fullmatch(r"\d", t.words)
                   and "Italic" in t.font]
        choices: list[tuple[float, int, int, list[Chord], Bar]] = []
        for which, number in enumerate(numbers):
            middle = (number.x + number.right) / 2
            sides = [b for b in page.drawing.brackets
                     if min(abs(p[0] - middle) for p in b) < 3 * space
                     and abs(sum(p[1] for p in b) / 3 - number.y) < 1.8 * space]
            for index, bars in ((i, b) for system, found in read
                                for i, b in zip(system, found, strict=True)):
                staff = page.staves[index]
                away = max(staff.top - number.y, number.y - staff.bottom, 0)
                if away > 9 * space:
                    continue
                for bar in bars:
                    if not bar.x0 <= middle <= bar.x1:
                        continue
                    if sides:
                        x0 = min(p[0] for b in sides for p in b) - 0.7 * space
                        x1 = max(p[0] for b in sides for p in b) + 0.7 * space
                        group = [c for c in bar.chords if x0 <= c.centre <= x1]
                    else:
                        group = self._beamed(page, bar, middle)
                    if group:
                        edge = min(abs(number.y - y) for c in group for y in (c.top, c.bottom))
                        choices.append((edge, which, index, group, bar))
        # the nearest first, each number to one group and each group to one number:
        # a 3 between two staves may have notes on both sides
        given = _matched([(edge, which, id(group[0])) for edge, which, _i, group, _b in choices])
        for _edge, which, index, group, _bar in choices:
            if given.get(which) != id(group[0]):
                continue
            number = numbers[which]
            middle = (number.x + number.right) / 2
            actual = int(number.words)
            normal = {3: 2, 5: 4, 6: 4, 7: 4, 9: 8, 2: 3, 4: 3}.get(actual, actual)
            group.sort(key=lambda c: c.x)
            total = sum((c.value for c in group), F(0))
            unit = total / actual
            if unit.numerator != 1:
                page.say(index, middle,
                         f"a tuplet of {actual} holding {total} of written value")
            for chord in group:
                chord.tuplet = (actual, normal)
            group[0].tuplet_start, group[-1].tuplet_stop = True, True
        for which, number in enumerate(numbers):
            # a bar number may be in italics too; it stands where its system starts
            near = min(page.staves, key=lambda s: abs(s.middle - number.y))
            if which not in given and number.x > near.left + 2 * space:
                page.say(page.nearest(number.y), number.x,
                         f"a tuplet's {number.words} over no notes")

    def _beamed(self, page: _Page, bar: Bar, middle: float) -> list[Chord]:
        space = page.space
        best: list[Chord] = []
        size = None
        for shape in page.drawing.shapes:
            if len(shape.parts) != 1 or not shape.x0 <= middle <= shape.x1:
                continue
            on = [c for c in bar.chords if c.stem is not None
                  and shape.x0 - 0.2 * space <= c.stem.x0 <= shape.x1 + 0.2 * space
                  and c.stem.y0 - 0.5 * space <= self._height_at(shape, c.stem.x0)
                  <= c.stem.y1 + 0.5 * space]
            if len(on) > 1 and (size is None or shape.x1 - shape.x0 > size):
                best, size = on, shape.x1 - shape.x0
        if best:
            x0, x1 = min(c.x for c in best), max(c.x for c in best)
            best = [c for c in bar.chords if x0 <= c.x <= x1 and (c in best or c.rest)]
        return best

    # rhythm -------------------------------------------------------------------------
    def rhythm(self, page: _Page, index: int, bar: Bar) -> None:
        if bar.many > 1:
            return
        chords = bar.chords
        if len(chords) == 1 and chords[0].rest and chords[0].value == 1:
            chords[0].whole_bar = True
            chords[0].value = bar.length
            bar.voices = {1: chords}
            return
        told = _voices(chords, bar.length, page.staves[index].middle, page.space)
        if told is None:
            total = sum((c.lasting for c in chords), F(0))
            bar.voices = {1: chords}
            page.say(index, bar.x0, f"bar {bar.number} holds {total} of {bar.length}: "
                                    f"{[str(c.value) for c in chords]}")
            at = F(0)
            for chord in chords:
                chord.onset = at
                at += chord.lasting
            return
        for chord, (voice, onset) in zip(chords, told, strict=True):
            chord.voice, chord.onset = voice, onset
            bar.voices.setdefault(voice, []).append(chord)

    # marks --------------------------------------------------------------------------
    def articulations(self, page: _Page, system: list[int], chords: list[Chord]) -> None:
        space = page.space
        low = page.staves[system[0]].top - 9 * space
        high = page.staves[system[-1]].bottom + 9 * space
        for glyph in page.drawing.glyphs:
            if not low <= glyph.y <= high:
                continue
            known = (glyph.code in ARTICULATIONS or glyph.code in FERMATAS)
            if not known:
                if not (glyph.code in HEADS or glyph.code in RESTS or glyph.code in FLAGS
                        or glyph.code in ACCIDENTALS or glyph.code in CLEFS
                        or glyph.code in DIGITS or glyph.code in DYNAMICS
                        or glyph.code in IGNORED
                        or glyph.code in (REPEAT_DOT, REPEAT_DOTS, AUGMENTATION_DOT, COMMON,
                                          CUT, 0xE05C)):
                    page.say(page.nearest(glyph.y), glyph.x,
                             f"a symbol this reader does not know, U+{glyph.code:04X}")
                continue
            if page.nearest(glyph.y) not in system and len(page.systems) > 1 and not any(
                    c.top - 4 * space < glyph.y < c.bottom + 4 * space for c in chords
                    if abs(c.centre - glyph.x) < 1.2 * space):
                continue
            # a mark's origin is its middle or its left edge, by the symbol
            near = [(max(c.top - glyph.y, glyph.y - c.bottom, 0.0)
                     + 2 * min(abs(c.centre - glyph.x), abs(c.centre - glyph.x - 0.5 * space)), c)
                    for c in chords
                    if min(abs(c.centre - glyph.x), abs(c.centre - glyph.x - 0.7 * space))
                    < 1.2 * space]
            # a mark moved by hand to its note's other side is still that note's
            near = [item for item in near if _on_its_side(glyph, item[1])] or near
            if not near:
                page.say(page.nearest(glyph.y), glyph.x,
                         f"U+{glyph.code:04X} stands at no note")
                continue
            chord = min(near, key=lambda item: item[0])[1]
            if glyph.code in FERMATAS:
                chord.fermata = True
            else:
                chord.marks.extend(ARTICULATIONS[glyph.code])
            self.out.counts[f"U+{glyph.code:04X}"] += 1

    def fingerings(self, page: _Page, system: list[int], chords: list[Chord]) -> None:
        """The fingers printed over or under the notes: small upright digits.

        A tuplet's number is a digit too, but italic, and a bar number stands at
        a bar line, not over a note. A finger above a chord is its top note's,
        one below it the bottom note's; two stacked are two fingers of the one.
        """
        space = page.space
        low = page.staves[system[0]].top - 9 * space
        high = page.staves[system[-1]].bottom + 9 * space
        found: list[tuple[float, Chord, bool, str]] = []
        for text in page.drawing.texts:
            words = text.words.strip()
            if not re.fullmatch(r"\(?[0-5]\)?", words) or "Italic" in text.font \
                    or text.size > 2.1 * space or not low <= text.y <= high:
                continue
            centre = (text.x + text.right) / 2
            near = [(max(c.top - text.y, text.y - c.bottom, 0.0) + 2 * abs(c.centre - centre), c)
                    for c in chords if not c.rest and c.steps
                    and abs(c.centre - centre) < 1.2 * space
                    and c.top - 5 * space < text.y < c.bottom + 5 * space]
            if not near:
                continue
            chord = min(near, key=lambda item: item[0])[1]
            found.append((text.y, chord, text.y < (chord.top + chord.bottom) / 2, words))
        for _y, chord, above, words in sorted(found, key=lambda item: item[0]):
            # read from the top: of two over a chord the upper is the upper note's
            steps = sorted(chord.steps, reverse=above)
            free = [s for s in steps if s not in chord.fingers]
            step = free[0] if free else steps[0]
            chord.fingers[step] = " ".join(filter(None, (chord.fingers.get(step), words)))
            self.out.counts["fingering"] += 1

    def _moment(self, bars: list[Bar], x: float, space: float, *, after: bool = False
                ) -> tuple[Bar, Fraction] | None:
        """The bar and the beat that stand at ``x``."""
        bar = next((b for b in bars if b.x0 - space <= x < b.x1 - 0.2 * space), None)
        if bar is None:
            return None
        chords = [c for c in bar.chords]
        if not chords or bar.many > 1 or chords[0].whole_bar:
            return bar, F(0)
        if after:
            later = [c for c in chords if c.centre > x]
            return bar, (min(c.onset for c in later) if later else bar.length)
        return bar, min(chords, key=lambda c: abs(c.centre - x - 0.6 * space)).onset

    def directions(self, page: _Page, system: list[int], found: list[list[Bar]]) -> None:
        space = page.space
        top, bottom = page.staves[system[0]], page.staves[system[-1]]
        others = [i for s in page.systems for i in s if i not in system]
        dynamics: dict[tuple[int, float], list[Glyph]] = defaultdict(list)
        for glyph in page.drawing.glyphs:
            if glyph.code in DYNAMICS and page.nearest(glyph.y) in system:
                dynamics[(0, round(glyph.y, 1))].append(glyph)
        for row in dynamics.values():
            row.sort(key=lambda g: g.x)
            runs = [[row[0]]]
            for glyph in row[1:]:
                (runs[-1].append(glyph) if glyph.x - runs[-1][-1].x < 2.5 * space
                 else runs.append([glyph]))
            for run in runs:
                value = "".join(DYNAMICS[g.code] for g in run)
                above = [p for p, i in enumerate(system) if page.staves[i].middle < run[0].y]
                position = above[-1] if above else 0
                where = self._moment(found[position], run[0].x, space)
                if where:
                    where[0].words.append((where[1], "dynamic", value, "below"))
        heading = self._heading(page, top, space)
        for text in page.drawing.texts:
            if re.fullmatch(r"[\d\s]+", text.words) or text.x < top.left + space:
                continue
            if text in heading:
                continue
            if not top.top - 14 * space < text.y < bottom.bottom + 8 * space:
                continue
            if others and page.nearest(text.y) not in system:
                # words stand over their staff: the system below them is theirs
                below = [i for i in range(len(page.staves)) if page.staves[i].top > text.y]
                if not below or below[0] not in system:
                    continue
            elif others:
                below = [i for i in range(len(page.staves)) if page.staves[i].top > text.y]
                if below and below[0] not in system:
                    continue
            under = [p for p, i in enumerate(system) if page.staves[i].top > text.y]
            position = under[0] if under else len(system) - 1
            boxed = any(x0 - 1 <= text.x <= x1 + 1 and y0 - 1 <= text.y <= y1 + 1
                        for x0, y0, x1, y1 in page.drawing.boxes)
            where = self._moment(found[position], text.x, space)
            if boxed:
                centre = (text.x + text.right) / 2
                opens = min(found[position], key=lambda b: abs(b.x0 - centre))
                if abs(opens.x0 - centre) < 3 * space:
                    where = opens, F(0)
            if where is None:
                page.say(system[position], text.x, f"the words {text.words!r} stand in no bar")
                continue
            where[0].words.append((F(0) if boxed else where[1],
                                   "rehearsal" if boxed else "words", text.words, "above"))

    @staticmethod
    def _heading(page: _Page, top: Staff, space: float) -> set[Text]:
        """The title, subtitle and names over a page's first system: no player's words.

        They are known by their size, or by standing flush with the right end
        of the staff where a title stands too.
        """
        above = [t for t in page.drawing.texts if t.y < top.top - 3 * space]
        if top.top > min(staff.top for staff in page.staves):
            return set()
        titles = [t for t in above if t.size > 2.6 * space and not any(
            x0 - 1 <= t.x <= x1 + 1 and y0 - 1 <= t.y <= y1 + 1
            for x0, y0, x1, y1 in page.drawing.boxes)]
        if not titles:
            return set()
        return set(titles) | {t for t in above if abs(t.right - top.right) < 2 * space}

    @staticmethod
    def _wedges(page: _Page) -> list[tuple[float, float, float, float, float]]:
        """The hairpins' pieces: (left, right, opening at the left, at the right, height).

        One with its point on this system is a single bent line; the rest of one
        cut by a system's end is two lines that do not meet.
        """
        space = page.space
        out = []
        for bent in page.drawing.brackets:
            (ax, ay), (px, py), (bx, by) = bent
            if abs(ax - bx) < 0.1 * space and abs((ay + by) / 2 - py) < 0.1 * space \
                    and 0.1 * space < abs(ay - by) < 4 * space:
                wide = abs(ay - by)
                out.append((px, ax, 0.0, wide, py) if px < ax else (ax, px, wide, 0.0, py))
        slanted = [line for line in page.drawing.lines if line.x1 - line.x0 > 2 * space
                   and 0.02 * space < abs(line.y1 - line.y0) < 3 * space]
        used: set[int] = set()
        for line in slanted:
            twin = next((o for o in slanted if o is not line and id(o) not in used
                         and abs(o.x0 - line.x0) < 0.1 * space
                         and abs(o.x1 - line.x1) < 0.1 * space
                         and (o.y1 - o.y0) * (line.y1 - line.y0) < 0
                         and abs(o.y0 - line.y0) < 4 * space), None)
            if twin is None or id(line) in used:
                continue
            used |= {id(line), id(twin)}
            out.append((line.x0, line.x1, abs(line.y0 - twin.y0), abs(line.y1 - twin.y1),
                        (line.y0 + twin.y0) / 2))
        return sorted(out)

    def hairpins(self, page: _Page, system: list[int], found: list[list[Bar]]) -> None:
        space = page.space
        for x0, x1, opens, closes, y in self._wedges(page):
            # a hairpin stands under its staff; over the page's first one, above it
            above = [i for i, staff in enumerate(page.staves) if staff.middle < y]
            owner = above[-1] if above else 0
            if owner not in system:
                continue
            position = system.index(owner)
            bars = found[position]
            kind = "crescendo" if closes > opens else "diminuendo"
            start = self._moment(bars, x0, space) or (bars[0], F(0))
            stop = self._moment(bars, x1, space, after=True) or (bars[-1], bars[-1].length)
            kept = self.out.hairpins[position]
            cut = min(opens, closes) > 0.15 * space or (
                kind == "diminuendo" and bool(self.open_hairpins.get(position)))
            joins = kept and kept[-1].kind == kind and x0 < bars[0].x0 + 8 * space and (
                opens > 0.15 * space if kind == "crescendo"
                else bool(self.open_hairpins.get(position)))
            if joins and cut:
                kept[-1].stop = (stop[0].number, stop[1])
            else:
                kept.append(Hairpin(kind, (start[0].number, start[1]),
                                    (stop[0].number, stop[1]), bool(above)))
            self.open_hairpins[position] = kind == "diminuendo" and closes > 0.15 * space

    # ties and slurs -----------------------------------------------------------------
    def _arc_staff(self, page: _Page, system: list[int], arc: Arc, chords: list[Chord]
                   ) -> int | None:
        middle = (arc.y0 + arc.y1) / 2
        if page.nearest(middle) not in system and len(page.systems) > 1:
            # a long slur over high notes may stand nearer the next staff
            near = [c for c in chords if abs(c.centre - arc.x0) < 1.5 * page.space
                    and c.top - 2 * page.space < arc.y0 < c.bottom + 2 * page.space]
            if not near:
                return None
        best = None
        for end_x, end_y in ((arc.x0, arc.y0), (arc.x1, arc.y1)):
            for chord in chords:
                if chord.rest or abs(chord.centre - end_x) > 1.6 * page.space:
                    continue
                if (chord.bottom < end_y - 0.2 * page.space) if arc.bow > 0 \
                        else (chord.top > end_y + 0.2 * page.space):
                    continue        # a curve that bows up stands over its notes
                away = max(chord.top - end_y, end_y - chord.bottom, 0.0) \
                    + 0.5 * abs(chord.centre - end_x)
                if best is None or away < best[0]:
                    best = (away, chord.bar.staff if chord.bar else 0)
        if best is None:
            page.say(page.nearest(middle), arc.x0, "a curve that stands at no note")
            return None
        return best[1]

    def curves(self, position: int, bars: list[Bar]) -> None:
        """Ties and slurs of one staff, those cut by a system's end joined again."""
        chords = [c for bar in bars for c in bar.chords if not c.rest]
        order = {id(c): n for n, c in enumerate(chords)}
        waiting: list[tuple[Chord, bool]] = []
        arcs = sorted(self.arcs.get(position, []), key=lambda item: (item[0], item[3].x0))
        for system, page, index, arc in arcs:
            space = page.space
            here = [c for c in chords if c.bar is not None and c.bar.system == system]
            staff = page.staves[index]
            start = self._curve_end(here, arc.x0, arc.y0, space)
            stop = self._curve_end(here, arc.x1, arc.y1, space)
            cut_right = arc.x1 > staff.right - 1.2 * space and (stop is None or stop is start)
            first = here[0] if here else None
            cut_left = first is not None and arc.x0 < first.x - 0.4 * space
            if cut_left:
                start = None
            if cut_right:
                stop = None
            if start is stop and start is not None:
                page.say(index, arc.x0, "a curve that starts and ends on one note")
                continue
            if start is None and stop is None:
                page.say(index, arc.x0, "a curve with neither end at a note")
                continue
            if stop is None and start is not None:
                waiting.append((start, self._level(start, arc.y0, space)))
                continue
            assert stop is not None
            level = self._level(stop, arc.y1, space)
            if start is None:
                if not waiting:
                    page.say(index, arc.x0, "a curve that comes from no earlier system")
                    continue
                same = [w for w in waiting if w[1] == level] or waiting
                start, first_level = same[0]
                waiting.remove(same[0])
                level = level and first_level
            else:
                level = level and self._level(start, arc.y0, space)
            consecutive = order[id(stop)] - order[id(start)] == 1 or (
                start.voice != 1 and start.bar is not stop.bar)
            shared = set(start.steps) & set(stop.steps)
            if level and consecutive and shared and self._is_tie(start, stop, arc, space):
                step = min(shared, key=lambda s: abs(self._y_of(page, index, stop, s) - arc.y1)
                           if s not in stop.ties_to else 1e9)
                start.ties_from.add(step)
                stop.ties_to.add(step)
            else:
                start.slur_starts += 1
                stop.slur_stops += 1
        for chord, _level in waiting:
            self.out.problems.append(
                f"staff {position + 1}, bar {chord.bar.number if chord.bar else '?'}: a curve "
                "leaves the system and never arrives")

    @staticmethod
    def _y_of(page: _Page, index: int, chord: Chord, step: int) -> float:
        return next((h.y for h in chord.heads
                     if chord.bar is not None
                     and _line_step(chord.bar.clef) + _step_of(page.staves[index], h.y) == step),
                    chord.heads[0].y)

    @staticmethod
    def _level(chord: Chord, y: float, space: float) -> bool:
        """Whether a curve's end stands against a head, as a tie's does."""
        return any(abs(h.y - y) < 1.0 * space for h in chord.heads)

    @staticmethod
    def _is_tie(start: Chord, stop: Chord, arc: Arc, space: float) -> bool:
        """The same pitch, unbroken, joined by a level curve: nothing new is struck."""
        same = {s for s in start.steps if start.alters.get(s) == stop.alters.get(s)
                or s not in stop.printed}
        return bool(same & set(stop.steps)) and abs(arc.y1 - arc.y0) < 0.6 * space

    def _curve_end(self, chords: list[Chord], x: float, y: float, space: float) -> Chord | None:
        near = [c for c in chords if c.x - 1.3 * space < x < c.x + 2.7 * space]
        if not near:
            return None
        return min(near, key=lambda c: max(c.top - y, y - c.bottom, 0.0)
                   + 1.5 * abs(c.centre - x))

    # pitches ------------------------------------------------------------------------
    def accidentals(self, bars: list[Bar]) -> None:
        """What each note sounds as written: the key, then the bar's own accidentals."""
        for bar in bars:
            state: dict[int, int] = {}
            order = SHARP_ORDER if bar.key > 0 else FLAT_ORDER
            signature = {STEPS.index(letter): (1 if bar.key > 0 else -1)
                         for letter in order[:abs(bar.key)]}
            for chord in sorted(bar.chords, key=lambda c: (c.x, c.voice)):
                for step in chord.steps:
                    if step in chord.printed:
                        state[step] = chord.printed[step]
                    chord.alters[step] = state.get(step, signature.get(step % 7, 0))


def read_engraved(path: Path, pages: list[int] | None = None) -> Reading:
    """Read the music a notation program's PDF draws."""
    drawings = [d for d in read_drawings(path, pages) if is_engraved(d)]
    if not drawings:
        raise EngravedError(f"{path.name} draws no music with a SMuFL font: it is a scan, or "
                            "was printed with an older music font; read it as a picture")
    return _Reader(drawings).read()


# -- as measure notation -------------------------------------------------------------
_FLAG = {"accent": ">", "staccato": "!", "tenuto": "_", "strong-accent": "^",
         "down-bow": "b", "up-bow": "v", "trill-mark": "T"}


def _pitch(step: int, alter: int, key: int, courtesy: bool) -> str:
    letter = STEPS[step % 7]
    order = SHARP_ORDER if key > 0 else FLAT_ORDER
    in_key = (1 if key > 0 else -1) if letter in order[:abs(key)] else 0
    sign = {0: "n" if in_key else "", 1: "#", -1: "_", 2: "##", -2: "__"}[alter]
    if alter == in_key and not courtesy:
        sign = ""
    return f"{letter.lower()}{sign}{step // 7}"


def token(chord: Chord, bar: Bar, unpitched: bool = False) -> str:
    """One chord or rest in the plugin's measure notation."""
    value = chord.value
    text = f"{value.numerator}/{value.denominator}"
    if chord.grace:
        text += "G" if chord.grace == "slashed" else "g"
    if chord.rest:
        return f"r:{text}" + ("F" if chord.fermata else "")
    flags = "".join(_FLAG[m] for m in dict.fromkeys(chord.marks) if m in _FLAG)
    flags += "F" if chord.fermata else ""
    flags += "(" * min(chord.slur_starts, 1) + ")" * min(chord.slur_stops, 1)
    if unpitched:
        return f"x:{text}{flags}"
    whole = set(chord.steps)
    all_from, all_to = chord.ties_from == whole, chord.ties_to == whole
    flags += ("~" if all_from else "") + ("+" if all_to else "")
    courtesy = False
    names = []
    for step in chord.steps:
        name = _pitch(step, chord.alters[step], bar.key, False)
        if step in chord.ties_to and not all_to:
            name += "+"
        if step in chord.ties_from and not all_from:
            name += "~"
        name += "".join(f"^{one}" for one in chord.fingers.get(step, "").split())
        names.append(name)
    if step_reminders(chord, bar):
        courtesy = True
    return f"{','.join(names)}:{text}{flags}{'%' if courtesy else ''}"


def step_reminders(chord: Chord, bar: Bar) -> list[int]:
    """The steps whose printed accidental only repeats what was in force already."""
    order = SHARP_ORDER if bar.key > 0 else FLAT_ORDER
    signature = {STEPS.index(letter): (1 if bar.key > 0 else -1)
                 for letter in order[:abs(bar.key)]}
    out = []
    for step, sign in chord.printed.items():
        before = [c for c in bar.chords if c.x < chord.x and step in c.steps]
        in_force = before[-1].alters[step] if before else signature.get(step % 7, 0)
        if sign == in_force:
            out.append(step)
    return out


def notation(bar: Bar, unpitched: bool = False) -> dict[int, str]:
    """A bar's voices in the measure notation, tuplets in braces."""
    out = {}
    for voice, chords in bar.voices.items():
        parts = []
        for chord in chords:
            text = token(chord, bar, unpitched)
            if chord.tuplet_start and chord.tuplet:
                text = f"{{{chord.tuplet[0]}:{chord.tuplet[1]} {text}"
            if chord.tuplet_stop:
                text += "}"
            parts.append(text)
        out[voice] = " ".join(parts)
    return out
