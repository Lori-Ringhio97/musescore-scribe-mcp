"""A text's frame, carried into the file MuseScore makes from MusicXML.

A player's part marks where the music changes hands with a word in a box -
the name of the part whose line it takes over, and its own name where it takes
its own line back - and a publisher prints its rehearsal letters with a box or
without one. MusicXML says so with ``enclosure`` on ``<words>`` and
``<rehearsal>``, and the plugin writes it. MuseScore's MusicXML import reads none of it: every
word comes in unframed and every rehearsal letter in the style's square. As
with a tuplet's side (:mod:`.tuplets`), the frame is written into the ``.mscz``
MuseScore made: a text is found by its part, staff, bar, position and words.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

from .divide import text_of, walk
from .mscore_file import ScoreFile
from .xml_security import read_musicxml_bytes, secure_fromstring, strip_namespaces

#: MusicXML's enclosures as MuseScore's frameType: none, rectangle, circle.
_FRAME = {"none": "0", "rectangle": "1", "square": "1", "circle": "2", "oval": "2"}
#: The MuseScore elements a direction's words become.
_TEXTS = ("StaffText", "SystemText", "RehearsalMark", "Tempo")


@dataclass(frozen=True)
class TextFrame:
    """The frame one text is printed in, and where it stands."""

    part: int        # position of the part in the file, from 0
    bar: int         # position of the bar in the part, from 0
    staff: int       # staff of the part, from 1
    at: Fraction     # where it stands in the bar, in whole notes
    text: str
    frame: str       # MuseScore's frameType

    @property
    def where(self) -> tuple[int, int, int, Fraction, str]:
        return self.part, self.bar, self.staff, self.at, self.text


def musicxml_directions(path: Path) -> Iterator[tuple[int, int, int, Fraction, ET.Element]]:
    """Every ``<direction>`` of a MusicXML file: (part, bar, staff, where, element).

    Part and bar are positions from 0, the staff is the part's from 1, and
    ``where`` is the place in the bar in whole notes, its offset included.
    """
    root = strip_namespaces(secure_fromstring(read_musicxml_bytes(path)))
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
                    onset = last_onset if element.find("chord") is not None else cursor
                    if element.find("chord") is None and element.find("grace") is None:
                        cursor += int(element.findtext("duration") or 0)
                    last_onset = onset
                elif element.tag == "direction":
                    at = cursor + int(element.findtext("offset") or 0)
                    staff = int(element.findtext("staff") or 1)
                    yield (part_index, bar_index, staff, Fraction(at, divisions * 4),
                           element)


def read_frames(path: Path) -> list[TextFrame]:
    """Every word and rehearsal mark in a MusicXML file that states its enclosure."""
    found: list[TextFrame] = []
    for part, bar, staff, at, direction in musicxml_directions(path):
        for mark in direction.iter():
            if mark.tag not in ("words", "rehearsal"):
                continue
            frame = _FRAME.get(mark.get("enclosure") or "")
            text = " ".join("".join(mark.itertext()).split())
            if frame is not None and text:
                found.append(TextFrame(part=part, bar=bar, staff=staff, at=at,
                                       text=text, frame=frame))
    return found


def restore_frames(score: Path, frames: list[TextFrame]) -> dict[str, int]:
    """Write ``frames`` into the texts of ``score``, a ``.mscz``, in place."""
    if not frames:
        return {"restored": 0, "not_found": 0}
    with ScoreFile.open(score) as sf:
        texts = _texts(sf)
        restored = missing = 0
        for frame in frames:
            waiting = texts.get(frame.where)
            if not waiting:
                missing += 1
                continue
            element = waiting.pop(0)
            found = element.find("frameType")
            if found is None:
                found = ET.Element("frameType")
                element.insert(1 if len(element) and element[0].tag == "eid" else 0, found)
            found.text = frame.frame
            restored += 1
        sf.save_as(score)
    return {"restored": restored, "not_found": missing}


def score_bars(sf: ScoreFile) -> Iterator[tuple[int, int, int, ET.Element, Fraction]]:
    """Every bar of the score's staves: (part, staff, bar, measure, length).

    Part and bar are positions from 0, the staff is the part's from 1: the
    places :func:`musicxml_directions` gives, in the file MuseScore made.
    """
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
                yield (part_index, staff_of_part, bar_index, measure,
                       sf.bar_length(measure, length))


def _texts(sf: ScoreFile) -> dict[tuple[int, int, int, Fraction, str], list[ET.Element]]:
    out: dict[tuple[int, int, int, Fraction, str], list[ET.Element]] = {}
    for part_index, staff_of_part, bar_index, measure, length in score_bars(sf):
        for voice in measure.findall("voice"):
            for at, element, _ratio in walk(voice, length):
                if element.tag in _TEXTS:
                    key = (part_index, bar_index, staff_of_part, at, text_of(element))
                    out.setdefault(key, []).append(element)
    return out
