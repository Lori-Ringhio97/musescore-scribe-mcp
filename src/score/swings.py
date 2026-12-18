"""Swing carried into the file MuseScore makes from MusicXML, and read back from it.

MuseScore swings the eighths from a staff text that carries
``<swing unit="eighth" ratio="67"/>``: on a staff text, that staff; on a system
text, every staff. An empty unit plays them straight again.

MusicXML says it with ``<sound><swing>``, and MuseScore 4.7 reads it wrongly
twice over. It takes ``<first>2</first><second>1</second>`` for a ratio of 50,
the second over the first, so a triplet swing comes in straight. And it keeps
no swing that stands with a tempo mark - "♩ = 160 Swing feel" - since only a
staff text can carry one. As with a text's frame (:mod:`.frames`), the swing is
written into the ``.mscz`` MuseScore made: the ratio set right on the staff
text MuseScore made, or a staff text that plays and is not printed where it
made none.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

from ..swing import STRAIGHT, from_parts
from .divide import text_of, walk
from .frames import musicxml_directions, score_bars
from .jumps import _with_eid
from .mscore_file import ScoreFile
from .notation import swing_line

#: The MuseScore texts that can carry a swing.
CARRIERS = ("StaffText", "SystemText")
_CHORD_RESTS = ("Chord", "Rest")


@dataclass(frozen=True)
class Swing:
    """A change of swing and where it stands."""

    part: int        # position of the part in the file, from 0
    bar: int         # position of the bar in the part, from 0
    staff: int       # staff of the part, from 1
    at: Fraction     # where it stands in the bar, in whole notes
    ratio: int       # the first half's share of the beat, in percent; 50 is straight
    unit: str        # "eighth" or "16th"
    words: str = ""  # the words that ask for it, if a text does
    shown: bool = True

    @property
    def where(self) -> tuple[int, int, int]:
        return self.part, self.bar, self.staff

    def describe(self) -> str:
        """``"swing 67"``, ``"swing 16th 67"`` or ``"straight"``, and where it stands."""
        line = swing_line(self.ratio, self.unit)
        if self.at:
            line += f" @{self.at.numerator}/{self.at.denominator}"
        return line if self.shown else f"{line}, not printed"


def swing_element(ratio: int, unit: str) -> ET.Element:
    """MuseScore's ``<swing>``: the note it swings and the ratio, or straight."""
    if ratio == STRAIGHT:
        return ET.Element("swing", unit="", ratio=str(STRAIGHT))
    return ET.Element("swing", unit=unit, ratio=str(ratio))


def ratio_of(swing: ET.Element) -> tuple[int, str]:
    """A MuseScore ``<swing>``'s ratio and unit: straight when it names no note."""
    unit = swing.get("unit") or ""
    if unit not in ("eighth", "16th"):
        return STRAIGHT, "eighth"
    try:
        return int(swing.get("ratio") or STRAIGHT), unit
    except ValueError:
        return STRAIGHT, unit


def read_swings(path: Path) -> list[Swing]:
    """Every ``<sound><swing>`` in a MusicXML file, with the words beside it."""
    found: list[Swing] = []
    for part, bar, staff, at, direction in musicxml_directions(path):
        swing = direction.find("sound/swing")
        if swing is None:
            continue
        unit = "16th" if (swing.findtext("swing-type") or "").strip() == "16th" else "eighth"
        if swing.find("straight") is not None:
            ratio = STRAIGHT
        else:
            try:
                first = float(swing.findtext("first") or 0)
                second = float(swing.findtext("second") or 0)
            except ValueError:
                first = second = 0
            ratio = min(80, max(STRAIGHT, from_parts(first, second)))
        words = " ".join(" ".join("".join(w.itertext()) for w in direction.iter("words"))
                         .split())
        found.append(Swing(part, bar, staff, at, ratio, unit, words))
    return found


def restore_swings(score: Path, swings: list[Swing]) -> dict[str, int]:
    """Write ``swings`` into ``score``, a ``.mscz`` MuseScore made, in place."""
    if not swings:
        return {"restored": 0, "added": 0, "not_found": 0}
    with ScoreFile.open(score) as sf:
        bars = {(part, bar, staff): (measure, length)
                for part, staff, bar, measure, length in score_bars(sf)}
        taken = {e.text for e in sf.main.root.iter("eid") if e.text}
        restored = added = missing = 0
        for swing in swings:
            place = bars.get(swing.where)
            if place is None:
                missing += 1
                continue
            measure, length = place
            texts = [element for voice in measure.findall("voice")
                     for at, element, _r in walk(voice, length)
                     if element.tag in CARRIERS and at == swing.at]
            carrier = next((t for t in texts if t.find("swing") is not None), None)
            if carrier is None and swing.words:
                carrier = next((t for t in texts if text_of(t) == swing.words), None)
            if carrier is None:
                carrier = hidden_text(swing.ratio, swing.unit, taken)
                insert_at(measure, length, swing.at, carrier)
                added += 1
            else:
                set_swing(carrier, swing.ratio, swing.unit)
                restored += 1
        sf.save_as(score)
    return {"restored": restored, "added": added, "not_found": missing}


def set_swing(element: ET.Element, ratio: int, unit: str) -> None:
    """Give a staff or system text the swing ``ratio``, in place of any it had."""
    for old in element.findall("swing"):
        element.remove(old)
    element.insert(0, swing_element(ratio, unit))


def hidden_text(ratio: int, unit: str, taken: set[str], tag: str = "StaffText"
                ) -> ET.Element:
    """A text that changes the swing and is not printed."""
    element = ET.Element(tag)
    _with_eid(element, taken)
    element.insert(0, swing_element(ratio, unit))
    ET.SubElement(element, "visible").text = "0"
    ET.SubElement(element, "text").text = "Straight" if ratio == STRAIGHT else "Swing"
    return element


def insert_at(measure: ET.Element, length: Fraction, at: Fraction,
              element: ET.Element) -> None:
    """``element`` into the bar's first voice, before the note or rest at ``at``.

    Where no note or rest starts there, before the first one after it, or at
    the end of the bar.
    """
    voice = measure.find("voice")
    if voice is None:
        voice = ET.SubElement(measure, "voice")
    for position, child, _ratio in walk(voice, length):
        if child.tag in _CHORD_RESTS and position >= at:
            voice.insert(list(voice).index(child), element)
            return
    children = list(voice)
    end = len(children)
    while end and children[end - 1].tag == "BarLine":
        end -= 1
    voice.insert(end, element)


def file_swings(path: Path) -> list[Swing]:
    """Every swing a ``.mscz`` plays, on the staff it stands on."""
    found: list[Swing] = []
    with ScoreFile.open(path) as sf:
        for part, staff, bar, measure, length in score_bars(sf):
            for voice in measure.findall("voice"):
                for at, element, _r in walk(voice, length):
                    swing = element.find("swing") if element.tag in CARRIERS else None
                    if swing is None:
                        continue
                    ratio, unit = ratio_of(swing)
                    found.append(Swing(part, bar, staff, at, ratio, unit,
                                       words=text_of(element),
                                       shown=element.findtext("visible") != "0"))
    return found


def add_to_notation(rows: list[dict], score: object, found: list[Swing]) -> None:
    """Put each swing a file plays among the marks of its bar in ``rows``.

    ``rows`` are :func:`.notation.score_notation`'s, for ``score``, the file
    as MuseScore converts it: parts and bars are matched by position.
    """
    parts = getattr(score, "parts", [])
    by_part = {row.get("part_id"): row for row in rows}
    for swing in found:
        if swing.part >= len(parts) or swing.bar >= len(parts[swing.part].measures):
            continue
        part = parts[swing.part]
        number = part.measures[swing.bar].number
        row = by_part.get(part.id)
        if row is None:
            continue
        for measure in row["measures"]:
            if measure["number"] == number:
                measure.setdefault("marks", []).append(swing.describe())
                break


__all__ = ["CARRIERS", "Swing", "add_to_notation", "file_swings", "hidden_text", "insert_at", "ratio_of",
           "read_swings", "restore_swings", "set_swing", "swing_element"]
