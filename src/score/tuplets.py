"""A tuplet's printed look, carried into the file MuseScore makes from MusicXML.

A copyist writes a triplet's 3 where it is clear: over the heads of a drum fill
whose stems point down, under a run whose stems point up. MusicXML says so on
the tuplet's start - ``placement="above"`` - with ``bracket`` and
``show-number`` beside it, and the plugin writes all three. MuseScore 4.7
reads none of them when it imports MusicXML, not even from a file it exported
itself: every tuplet comes in with its number on the beam side and its bracket
left to the engraver. So a ``.mscz`` made from the plugin's MusicXML puts the 3
under every drum fill the page writes it over.

:func:`read_display` lists what a MusicXML file asks for, tuplet by tuplet, and
:func:`restore` writes it into the ``.mscz`` MuseScore made from that file: a
tuplet is found by its part, staff, bar and the moment its first note starts,
which do not depend on how MuseScore renumbers voices.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

from .divide import walk
from .mscore_file import ScoreFile
from .xml_security import read_musicxml_bytes, secure_fromstring, strip_namespaces

MUSICXML_SUFFIXES = frozenset({".musicxml", ".xml", ".mxl"})

#: MusicXML's words for the side, the bracket and the number, as MuseScore stores them.
_DIRECTION = {"above": "up", "below": "down"}
_BRACKET = {"yes": "1", "no": "2"}
_NUMBER = {"actual": "0", "both": "1", "none": "2"}


@dataclass(frozen=True)
class TupletDisplay:
    """How one tuplet is printed, and where it starts."""

    part: int                 # position of the part in the file, from 0
    bar: int                  # position of the bar in the part, from 0
    staff: int                # staff of the part, from 1
    at: Fraction              # where its first note starts, in whole notes
    direction: str | None     # MuseScore's "up" or "down"
    bracket: str | None       # MuseScore's bracketType
    number: str | None        # MuseScore's numberType

    @property
    def where(self) -> tuple[int, int, int, Fraction]:
        return self.part, self.bar, self.staff, self.at


def is_musicxml(path: Path) -> bool:
    return Path(path).suffix.lower() in MUSICXML_SUFFIXES


def read_display(path: Path) -> list[TupletDisplay]:
    """Every tuplet in a MusicXML file that states its side, bracket or number."""
    root = strip_namespaces(secure_fromstring(read_musicxml_bytes(path)))
    found: list[TupletDisplay] = []
    for part_index, part in enumerate(root.findall("part")):
        divisions = 1
        for bar_index, measure in enumerate(part.findall("measure")):
            cursor = 0
            last_onset = 0
            for element in measure:
                if element.tag == "attributes":
                    divisions = int(element.findtext("divisions") or divisions)
                elif element.tag == "backup":
                    cursor -= int(element.findtext("duration") or 0)
                elif element.tag == "forward":
                    cursor += int(element.findtext("duration") or 0)
                elif element.tag == "note":
                    if element.find("chord") is not None:
                        onset = last_onset
                    else:
                        onset = cursor
                        if element.find("grace") is None:
                            cursor += int(element.findtext("duration") or 0)
                    last_onset = onset
                    found += _starts(element, part_index, bar_index,
                                     Fraction(onset, divisions * 4))
    return found


def _starts(note: ET.Element, part: int, bar: int, at: Fraction) -> list[TupletDisplay]:
    out = []
    for mark in note.findall("notations/tuplet"):
        if mark.get("type") != "start":
            continue
        display = TupletDisplay(
            part=part, bar=bar, staff=int(note.findtext("staff") or 1), at=at,
            direction=_DIRECTION.get(mark.get("placement") or ""),
            bracket=_BRACKET.get(mark.get("bracket") or ""),
            number=_NUMBER.get(mark.get("show-number") or ""))
        if display.direction or display.bracket or display.number:
            out.append(display)
    return out


def restore(score: Path, displays: list[TupletDisplay]) -> dict[str, int]:
    """Write ``displays`` into the tuplets of ``score``, a ``.mscz``, in place."""
    if not displays:
        return {"restored": 0, "not_found": 0}
    with ScoreFile.open(score) as sf:
        tuplets = _tuplets(sf)
        restored = missing = 0
        for display in displays:
            waiting = tuplets.get(display.where)
            if not waiting:
                missing += 1
                continue
            _apply(waiting.pop(0), display)
            restored += 1
        sf.save_as(score)
    return {"restored": restored, "not_found": missing}


def _tuplets(sf: ScoreFile) -> dict[tuple[int, int, int, Fraction], list[ET.Element]]:
    """The score's tuplets by part, bar, staff of the part and starting moment."""
    out: dict[tuple[int, int, int, Fraction], list[ET.Element]] = {}
    staves = sf.main.score.findall("Staff")
    position = 0
    for part_index, part in enumerate(sf.main.score.findall("Part")):
        for staff_of_part in range(1, len(part.findall("Staff")) + 1):
            staff = staves[position]
            position += 1
            length = Fraction(4, 4)
            for bar_index, measure in enumerate(sf.bars(staff)):
                for time in measure.iter("TimeSig"):
                    n, d = time.findtext("sigN"), time.findtext("sigD")
                    if n and d:
                        length = Fraction(int(n), int(d))
                this = sf.bar_length(measure, length)
                for voice in measure.findall("voice"):
                    for at, element, _ratio in walk(voice, this):
                        if element.tag == "Tuplet":
                            key = (part_index, bar_index, staff_of_part, at)
                            out.setdefault(key, []).append(element)
    return out


def _apply(tuplet: ET.Element, display: TupletDisplay) -> None:
    for tag, value in (("direction", display.direction), ("numberType", display.number),
                       ("bracketType", display.bracket)):
        if value is None:
            continue
        element = tuplet.find(tag)
        if element is None:
            element = ET.SubElement(tuplet, tag)
        element.text = value
