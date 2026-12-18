"""The texts at the top of a score's first page: title, subtitle, composer, lyricist
and the part's name.

MusicXML carries them as credits, and a score made from it gets them in the
frame above the first system. A score that exists already - one a musician has
corrected by hand - is changed here instead, in the ``.mscz``: in the score's
frame and in the frame of every part, whose texts are linked to the score's so
that a later change in MuseScore reaches both. The score's properties (MuseScore's
File > Project properties) are set alongside: the work title, the composer, the
lyricist and the arranger.

A score of one instrument - a player's part - names its instrument once, at the
top left of the first page, and not beside the systems, and shows a run of empty
bars as one multi-bar rest, as a part prints it: :func:`name_the_part_at_the_top`
does both, and the plugin does it to every score of one part it makes.
"""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

from .file_tools import EditReport
from .jumps import new_eid
from .mscore_file import ScoreFile, ScoreFileError, _Document
from .typography import INSTRUMENT_NAMES, _sheets
from .xml_security import read_musicxml_bytes, secure_fromstring, strip_namespaces

#: The printed texts, in the order they stand in the frame, and MuseScore's style
#: for each: the part's name is printed at the top left.
STYLE = {"title": "title", "subtitle": "subtitle", "composer": "composer",
         "lyricist": "lyricist", "part_name": "instrument_excerpt"}
PRINTED = tuple(STYLE)
#: The score property each credit fills.
PROPERTY = {"title": "workTitle", "composer": "composer", "lyricist": "lyricist",
            "arranger": "arranger"}
#: Words that already say the line is an arrangement.
_ARRANGED = ("arr", "elab", "trascr", "rid.", "orch")


def arranger_line(arranger: str) -> str:
    """The line printed under the composer: "arr. M° Rossi" for "M° Rossi"."""
    words = arranger.strip()
    return words if words.casefold().startswith(_ARRANGED) else f"arr. {words}"


def arranger_name(line: str) -> str:
    """The arranger's name in a printed line, for the score's properties."""
    words = line.strip()
    for prefix in ("arr. ", "arr.", "arr "):
        if words.casefold().startswith(prefix):
            return words[len(prefix):].strip()
    return words


def _lines(text: ET.Element) -> list[str]:
    holder = text.find("text")
    return "".join(holder.itertext()).split("\n") if holder is not None else []


def _frame(doc: _Document) -> ET.Element | None:
    """The frame at the top of the first page: a vertical box before the first bar."""
    staff = doc.score.find("Staff")
    if staff is None:
        return None
    for child in staff:
        if child.tag == "VBox":
            return child
        if child.tag == "Measure":
            return None
    return None


def _texts(frame: ET.Element, style: str) -> list[ET.Element]:
    return [text for text in frame.findall("Text") if text.findtext("style") == style]


def _write(text: ET.Element, words: str) -> None:
    """Put ``words`` in a text, keeping the font it opens with."""
    holder = text.find("text")
    if holder is None:
        holder = ET.SubElement(text, "text")
    fonts = [child for child in holder if child.tag == "font"][:1]
    for child in list(holder):
        holder.remove(child)
    holder.text = None
    if fonts:
        fonts[0].tail = words
        holder.append(fonts[0])
    else:
        holder.text = words


def _place(frame: ET.Element, credit: str) -> int:
    """Where in the frame a new text of ``credit`` goes: after those printed before it."""
    before = {STYLE[name] for name in PRINTED[:PRINTED.index(credit)]}
    index = 0
    for position, child in enumerate(frame):
        if child.tag in ("height", "eid", "linkedTo") or (
                child.tag == "Text" and child.findtext("style") in before):
            index = position + 1
    return index


def _new_text(style: str, words: str, *, eid: str | None = None,
              linked_to: str | None = None) -> ET.Element:
    text = ET.Element("Text")
    if eid:
        ET.SubElement(text, "eid").text = eid
    if linked_to:
        ET.SubElement(text, "linkedTo").text = linked_to
    ET.SubElement(text, "style").text = style
    ET.SubElement(text, "text").text = words
    return text


def _set_property(doc: _Document, name: str, value: str) -> None:
    for tag in doc.score.findall("metaTag"):
        if tag.get("name") == name:
            tag.text = value
            return
    tag = ET.Element("metaTag", name=name)
    tag.text = value
    anchor = doc.score.find("Part")
    doc.score.insert(list(doc.score).index(anchor) if anchor is not None else 0, tag)


def set_credits(source: Path, target: Path, printed: dict[str, str | None],
                arranger: str | None = None) -> EditReport:
    """Write the printed credits and the score's properties, in the score and its parts.

    ``printed`` maps title, subtitle, composer, lyricist or part_name to its new
    words; an empty string takes that text away, and a credit not named is left
    as it is. ``arranger`` is printed as it is done on a band's parts: on the
    right, under the composer and at the composer's size - a second line of the
    composer's text, "arr. M° Rossi" - and an empty string takes it away. The
    frame is then sized by MuseScore to the texts it holds.
    """
    unknown = sorted(set(printed) - set(PRINTED))
    if unknown:
        raise ScoreFileError(f"no printed credit {unknown[0]!r}; the frame prints "
                             + ", ".join(PRINTED))
    wanted = {style: words.strip() for style, words in printed.items() if words is not None}
    if not wanted and arranger is None:
        raise ScoreFileError("name at least one credit to set")
    report = EditReport(str(target))
    with ScoreFile.open(source) as sf:
        frame = _frame(sf.main)
        if frame is None:
            raise ScoreFileError("the score has no title frame above its first bar: add "
                                 "one in MuseScore (Add > Frames > Title frame) first")
        # The composer's text carries the arranger as its second line.
        names = {"composer": wanted.get("composer")}
        if "composer" in wanted or arranger is not None:
            current = next((_lines(text) for text in _texts(frame, STYLE["composer"])), [])
            first = wanted["composer"] if "composer" in wanted else (current[:1] or [""])[0]
            rest = current[1:]
            if arranger is not None:
                rest = [arranger_line(arranger)] if arranger.strip() else []
            # given only the arranger, the composer's name is the one printed;
            # with none printed there is none to give the score's properties
            names["composer"] = first if "composer" in printed or first else None
            wanted["composer"] = "\n".join(line for line in [first, *rest] if line)
        taken = {e.text for doc in [sf.main, *sf.parts.values()]
                 for e in doc.root.iter("eid") if e.text}
        frame_eid = frame.findtext("eid")
        part_frames = {}
        for name, doc in sf.parts.items():
            other = _frame(doc)
            if other is not None and frame_eid and other.findtext("linkedTo") == frame_eid:
                part_frames[name] = other
        for credit, words in wanted.items():
            style = STYLE[credit]
            existing = _texts(frame, style)
            if not words:
                removed = [text.findtext("eid") for text in existing]
                for text in existing:
                    frame.remove(text)
                for other in part_frames.values():
                    for text in _texts(other, style):
                        if text.findtext("linkedTo") in removed:
                            other.remove(text)
                if existing:
                    report.changes.append({"credit": credit, "removed": True})
                continue
            if existing:
                eids = {text.findtext("eid") for text in existing}
                for text in existing[:1]:
                    _write(text, words)
                for other in part_frames.values():
                    for text in _texts(other, style):
                        if text.findtext("linkedTo") in eids:
                            _write(text, words)
                report.changes.append({"credit": credit, "now": words})
                continue
            eid = new_eid(taken)
            frame.insert(_place(frame, credit), _new_text(style, words, eid=eid))
            given = []
            for name, other in part_frames.items():
                if _texts(other, style):     # the part prints its own, as its name
                    report.notes.append(f"{name} keeps its own {credit.replace('_', ' ')}")
                    continue
                other.insert(_place(other, credit), _new_text(style, words, linked_to=eid))
                given.append(name)
            report.changes.append({"credit": credit, "added": words, "in_parts": given})
        properties = {PROPERTY[credit]: words for credit, words in wanted.items()
                      if credit in PROPERTY and credit != "composer"}
        if names["composer"] is not None:
            properties["composer"] = names["composer"]
        if arranger is not None:
            properties["arranger"] = arranger_name(arranger)
        for doc in [sf.main, *sf.parts.values()]:
            for name, value in properties.items():
                _set_property(doc, name, value)
        if properties:
            report.changes.append({"properties": properties})
        if wanted:
            # A frame of fixed height keeps the room of a text taken away, and the
            # composer, printed at its foot, drifts from the title: fit it to its texts.
            for box in [frame, *part_frames.values()]:
                for height in box.findall("height"):
                    box.remove(height)
        unlinked = sorted(set(sf.parts) - set(part_frames))
        if unlinked and wanted:
            report.notes.append("these parts have their own title frame, not linked to the "
                                "score's, and were left as they are: " + ", ".join(unlinked))
        sf.save_as(target)
    return report


def is_one_part_musicxml(path: Path) -> bool:
    """Whether a MusicXML file holds a single part: a player's part, not a score."""
    root = strip_namespaces(secure_fromstring(read_musicxml_bytes(Path(path))))
    return len(root.findall("part-list/score-part")) == 1


#: The style a player's part is printed in besides its names: consecutive empty
#: bars shown as one multi-bar rest, as MuseScore's toggle (Ctrl+Shift+M) does.
PART_STYLE = {"createMultiMeasureRests": "1"}


def name_the_part_at_the_top(path: Path) -> dict[str, object]:
    """In a ``.mscz`` of one part, print the instrument's name only at the top left,
    and its empty bars as multi-bar rests.

    The names beside the systems - long on the first, short after - are hidden,
    and the part's name is written at the top left of the first page, as
    MuseScore heads an extracted part, if the frame does not have it already.
    Every style sheet of the file is set to show consecutive empty bars as one
    multi-bar rest (:data:`PART_STYLE`), so nobody has to switch them on. A
    score of several parts is left as it is.
    """
    with ScoreFile.open(Path(path)) as sf:
        parts = sf.main.score.findall("Part")
        if len(parts) != 1:
            return {"one_part": False}
        for sheet, root in _sheets(sf):
            style = root.find("Style")
            assert style is not None
            for name, value in {**INSTRUMENT_NAMES["none"], **PART_STYLE}.items():
                element = style.find(name)
                if element is None:
                    element = ET.SubElement(style, name)
                element.text = value
            if sheet is not None:
                sheet.write_text('<?xml version="1.0" encoding="UTF-8"?>\n'
                                 + ET.tostring(root, encoding="unicode"), encoding="utf-8")
        instrument = parts[0].find("Instrument")
        name = ((instrument.findtext("longName") if instrument is not None else None)
                or parts[0].findtext("trackName") or "").strip()
        frame = _frame(sf.main)
        added = False
        if name and frame is None:
            staff = sf.main.score.find("Staff")
            if staff is not None:
                frame = ET.Element("VBox")
                ET.SubElement(frame, "height").text = "10"
                staff.insert(0, frame)
        if name and frame is not None and not _texts(frame, STYLE["part_name"]):
            frame.insert(_place(frame, "part_name"),
                         _new_text(STYLE["part_name"], name))
            added = True
        sf.save_as(Path(path))
    return {"one_part": True, "names_beside_systems": "hidden",
            "part_name_at_top": name if added else None, "multi_measure_rests": True}
