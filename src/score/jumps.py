"""Lay out a part's jumps: the segno, Fine, To Coda, the D.S. or D.C., and the Coda.

A part read by one player has to be readable at the jump, and that is easiest
when every jump is set the same way ("Laying out a jump" in
docs/TRANSCRIBING.md). :func:`lay_out_jumps` writes that layout into a
``.mscz``, element by element:

* **the segno** - staff text holding the segno symbol, in a circle, on the
  first note or rest of its bar;
* **Fine** - bold staff text in a box, on the first note or rest of its bar;
* **To Coda** - bold staff text in a rounded box, over the last note or rest of
  its bar;
* **the jump** - MuseScore's ``<Jump>``, to the right of the bar's double bar
  line (written where the bar ends with a plain one). The words stand in a
  horizontal frame of :data:`FRAME_AFTER_JUMP` spaces that ends the system; a
  second frame of :data:`FRAME_BEFORE_CODA` spaces opens the next system, so
  the Coda starts indented;
* **no courtesy signature before the jump** - where the bar after the jump
  changes key or metre, the courtesy signature MuseScore draws at the end of the
  jump's bar would stand between the bar line and the words: it is kept, made
  invisible;
* **Coda** - bold staff text in a box, moved left into that indent.

A jump from the last bar needs no frame: its words go under the final bar line.

The texts are what the player reads, but a ``<Jump>`` finds where to go by the
labels of MuseScore's ``<Marker>`` elements - ``segno``, ``fine``, ``coda`` for
To Coda and ``codab`` for the Coda - and with none to find it plays straight
on. So each sign also gets an invisible marker in its bar (:data:`MARKERS`),
and the jump plays as well as prints: D.S., al Fine and al Coda.

The jump, its frames and its bar line belong to the score and are written on
its first staff; the texts go on one staff (the first unless told otherwise).
Every element is written into each extracted part too, the part's copy linked
to the score's through ``<linkedTo>`` as MuseScore links them, so a later change
to one reaches the other. Elements already in place - a segno the bar already
has, a jump already written - are left as they are, so running it twice adds
nothing.

MuseScore fills a system before it looks at the frame that follows it: when the
jump's system is already full, the frame goes onto a line of its own and the
words hang off the page. With a MuseScore command line (``convert``), the score
and each part are laid out and measured, and where that happened the system is
broken a few bars before the jump.
"""

from __future__ import annotations

import copy
import secrets
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from ..errors import MuseScoreMCPError
from .divide import text_of
from .file_tools import EditReport
from .mscore_file import ScoreFile, ScoreFileError, _Document, voice_of
from .xml_security import secure_fromstring

Converter = Callable[[Path, Path], object]

#: Spaces of room for the jump's words, in the frame that ends its system.
FRAME_AFTER_JUMP = 20
#: Spaces of indent before the Coda, which the boxed "Coda" stands in.
FRAME_BEFORE_CODA = 10
#: Times the system holding the jump is broken earlier before giving up.
MAX_BREAKS = 3
#: MuseScore's ``.mpos`` positions are 1/14400 of an inch.
MPOS_PER_MM = 14400 / 25.4
DEFAULT_SPATIUM_MM = 1.764

JUMP_TARGETS = ("segno", "start")
PLAY_UNTIL = ("coda", "fine", "end")
_CHORD_RESTS = ("Chord", "Rest", "MeasureRepeat")
#: The invisible ``<Marker>`` each sign carries, by the label a ``<Jump>`` names
#: it with: the words MuseScore gives that marker and its text style.
MARKERS = {"segno": ("<sym>segno</sym>", "repeat_left"), "fine": ("Fine", "repeat_right"),
           "coda": ("To Coda", "repeat_right"), "codab": ("<sym>coda</sym>", "repeat_left")}


@dataclass
class JumpPlan:
    """Where each sign goes, by bar - the real bars, a multi-bar rest counting
    as the bars it stands for, numbered from 1."""

    segno: int | None = None
    fine: int | None = None
    to_coda: int | None = None
    jump: int | None = None
    jump_text: str | None = None
    jump_to: str | None = None        # "segno" or "start"
    play_until: str | None = None     # "coda", "fine" or "end"
    coda: int | None = None
    staff: str = "1"

    def resolved(self) -> JumpPlan:
        """The plan with the jump's target, end and words filled in and checked."""
        if not any((self.segno, self.fine, self.to_coda, self.jump, self.coda)):
            raise ScoreFileError("name at least one bar: segno, fine, to_coda, jump or coda")
        if self.jump is None:
            return self
        to = self.jump_to or ("segno" if self.segno else "start")
        until = self.play_until or ("coda" if self.coda or self.to_coda
                                    else "fine" if self.fine else "end")
        if to not in JUMP_TARGETS:
            raise ScoreFileError(f"jump_to is one of {JUMP_TARGETS}, not {to!r}")
        if until not in PLAY_UNTIL:
            raise ScoreFileError(f"play_until is one of {PLAY_UNTIL}, not {until!r}")
        words = self.jump_text or ("D.S." if to == "segno" else "D.C.") + \
            {"coda": " al Coda", "fine": " al Fine", "end": ""}[until]
        return JumpPlan(self.segno, self.fine, self.to_coda, self.jump, words, to, until,
                        self.coda, self.staff)

    @property
    def continue_at(self) -> str:
        return "codab" if self.play_until == "coda" else ""


# -- element ids -------------------------------------------------------------------
_EID_DIGITS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def _eid_half(value: int) -> str:
    """A 64-bit number as MuseScore writes it: six bits a digit, lowest first,
    the zero digits at the top left off."""
    digits = []
    for _ in range(11):
        digits.append(_EID_DIGITS[value & 63])
        value >>= 6
    return "".join(digits).rstrip("A") or "A"


def new_eid(taken: set[str]) -> str:
    """A fresh element id, so the part's copy of a new element can link to it."""
    while True:
        eid = f"{_eid_half(secrets.randbits(64))}_{_eid_half(secrets.randbits(64))}"
        if eid not in taken:
            taken.add(eid)
            return eid


# -- the elements, as the player writes them ---------------------------------------
def _staff_text(inner: str, *, size: int, bold: bool = True,
                offset: tuple[float, float] | None = None, frame: int | None = None,
                rounded: bool = False, padding: float = 0.4,
                symbol_size: int | None = None) -> ET.Element:
    element = ET.Element("StaffText")
    ET.SubElement(element, "size").text = str(size)
    if bold:
        ET.SubElement(element, "bold").text = "1"
    if offset is not None:
        ET.SubElement(element, "offset", x=f"{offset[0]:g}", y=f"{offset[1]:g}")
    if frame is not None:
        ET.SubElement(element, "frameType").text = str(frame)
        ET.SubElement(element, "framePadding").text = f"{padding:g}"
        ET.SubElement(element, "frameWidth").text = "0.4"
        if rounded:
            ET.SubElement(element, "frameRound").text = "1"
    if symbol_size is not None:
        ET.SubElement(element, "musicSymbolSize").text = str(symbol_size)
    element.append(secure_fromstring(f"<text>{inner}</text>"))
    return element


def segno_text() -> ET.Element:
    """The segno symbol in a circle."""
    return _staff_text('<font size="16"/><sym>segno</sym>', size=16, bold=False, frame=2,
                       padding=0.5, symbol_size=25)


def boxed_text(words: str, size: int, *, rounded: bool = False,
               offset: tuple[float, float] | None = None) -> ET.Element:
    return _staff_text(f'<b><font size="{size}"/>{_escape(words)}</b>', size=size, frame=1,
                       rounded=rounded, offset=offset)


def jump_element(plan: JumpPlan, *, last: bool) -> ET.Element:
    element = ET.Element("Jump")
    ET.SubElement(element, "style").text = "repeat_right"
    if last:                  # under the final bar line: no frame to stand in
        ET.SubElement(element, "placement").text = "below"
        ET.SubElement(element, "offset", x="0", y="7")
    else:
        ET.SubElement(element, "offset", x=str(FRAME_AFTER_JUMP - 1), y="3")
    element.append(secure_fromstring(
        f'<text><b><font size="15"/>{_escape(plan.jump_text or "")}</b></text>'))
    ET.SubElement(element, "jumpTo").text = plan.jump_to
    ET.SubElement(element, "playUntil").text = plan.play_until
    ET.SubElement(element, "continueAt").text = plan.continue_at
    return element


def marker_element(label: str) -> ET.Element:
    """MuseScore's ``<Marker>`` for a label of :data:`MARKERS`, not printed."""
    words, style = MARKERS[label]
    element = ET.Element("Marker")
    ET.SubElement(element, "visible").text = "0"
    ET.SubElement(element, "style").text = style
    element.append(secure_fromstring(f"<text>{words}</text>"))
    ET.SubElement(element, "label").text = label
    return element


def frame(width: float, *, line_break: bool) -> ET.Element:
    element = ET.Element("HBox")
    ET.SubElement(element, "width").text = f"{width:g}"
    if line_break:
        ET.SubElement(ET.SubElement(element, "LayoutBreak"), "subtype").text = "line"
    return element


def coda_offset(accidentals: int, time_signature: bool) -> float:
    """How far left of the Coda's first note its label goes, into the indent.

    The system opens with a clef, the key signature and, at a change, the time
    signature; the label clears all three and stands in the frame before them.
    """
    header = 3.5 + accidentals + (1 if accidentals else 0) \
        + (2.5 if time_signature else 0) + 1.5
    return -round(FRAME_BEFORE_CODA + header - 0.5, 1)


def _escape(words: str) -> str:
    return words.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# -- finding places in a staff -----------------------------------------------------
def _items(measure: ET.Element) -> tuple[ET.Element, list[ET.Element]]:
    voice = voice_of(measure)
    items = [child for child in voice if child.tag in _CHORD_RESTS]
    if not items:
        raise ScoreFileError("a bar to mark has no note or rest in its first voice")
    return voice, items


def _collapsed_over(staff: ET.Element, index: int) -> ET.Element | None:
    """The multi-bar rest shown in place of real bar ``index`` (from 0), if any."""
    real = -1
    for measure in staff.findall("Measure"):
        span = measure.findtext("multiMeasureRest")
        if span is None:
            real += 1
        elif real <= index <= real + int(span) - 1:
            return measure
    return None


def _before_voices(measure: ET.Element) -> int:
    """Where a measure keeps what belongs to the whole bar: before its voices."""
    return next((i for i, c in enumerate(measure) if c.tag == "voice"), len(measure))


def _after_bar(staff: ET.Element, measure: ET.Element) -> int:
    """Where a frame after ``measure`` goes: past the multi-bar rest shown for it."""
    children = list(staff)
    at = children.index(measure) + 1
    while at < len(children) and children[at].tag == "Measure" \
            and children[at].find("multiMeasureRest") is not None:
        at += 1
    return at


def _framed(staff: ET.Element, measure: ET.Element) -> bool:
    """Whether a frame follows ``measure``: the indent a Coda after it stands in."""
    children = list(staff)
    at = _after_bar(staff, measure)
    return at < len(children) and children[at].tag == "HBox"


def _has_text(measure: ET.Element, words: str) -> bool:
    wanted = words.casefold()
    return any(text_of(element).casefold() == wanted
               for element in measure.iter() if element.tag in ("StaffText", "SystemText"))


def _has_segno(measure: ET.Element) -> bool:
    return any(sym.text == "segno" for sym in measure.iter("sym")) or any(
        "segno" in (marker.findtext("label"), marker.findtext("subtype"))
        or "varsegno" in (marker.findtext("label"), marker.findtext("subtype"))
        for marker in measure.iter("Marker"))


def _has_marker(measure: ET.Element, label: str) -> bool:
    return any(marker.findtext("label") == label for marker in measure.iter("Marker"))


def _written_accidentals(bars: list[ET.Element], index: int, shift: int) -> int:
    """How many sharps or flats the staff prints in the key in force at bar ``index``."""
    found: ET.Element | None = None
    for measure in bars[:index + 1]:
        for key in measure.iter("KeySig"):
            if key.findtext("visible") != "0":
                found = key
    if found is None:
        return 0
    if found.findtext("custom") == "1":
        return len(found.findall("KeySym"))
    for tag, add in (("actualKey", 0), ("accidental", 0), ("concertKey", shift)):
        value = found.findtext(tag)
        if value is not None:
            return abs(int(value) + add)
    return 0


def _end_bar_line(voice: ET.Element, measure: ET.Element, *, repeat: bool | None = None
                  ) -> tuple[ET.Element | None, bool]:
    """The bar line ending the bar, made double where it is plain; and whether made.

    A repeat or a final bar line is left as it is. ``repeat`` says whether the
    bar ends a repeat, for a staff below the first: MuseScore keeps the repeat
    on the first staff's bar only.
    """
    if repeat if repeat is not None else measure.find("endRepeat") is not None:
        return None, False
    children = [child for child in voice if child.tag != "location"]
    line = children[-1] if children and children[-1].tag == "BarLine" else None
    if line is None:
        line = ET.SubElement(voice, "BarLine")
        ET.SubElement(line, "subtype").text = "double"
        return line, True
    subtype = line.find("subtype")
    if subtype is None:
        ET.SubElement(line, "subtype").text = "double"
        return line, True
    if subtype.text in (None, "", "normal"):
        subtype.text = "double"
        return line, True
    return line, False


def _hidden_copy(signature: ET.Element) -> ET.Element:
    hidden = ET.Element(signature.tag)
    ET.SubElement(hidden, "visible").text = "0"
    for child in signature:
        if child.tag not in ("eid", "linkedTo", "visible"):
            hidden.append(copy.deepcopy(child))
    return hidden


def _put_before_bar_line(voice: ET.Element, element: ET.Element) -> None:
    lines = [i for i, child in enumerate(voice) if child.tag == "BarLine"]
    if lines:
        voice.insert(lines[-1], element)
    else:
        voice.append(element)


def _starting(measure: ET.Element) -> dict[str, ET.Element]:
    """The key and time signatures a bar opens with."""
    voice = measure.find("voice")
    found: dict[str, ET.Element] = {}
    if voice is None:
        return found
    for child in voice:
        if child.tag in _CHORD_RESTS:
            break
        if child.tag in ("KeySig", "TimeSig") and child.findtext("visible") != "0":
            found.setdefault(child.tag, child)
    return found


def _linked(element: ET.Element, eid: str) -> ET.Element:
    """The part's copy of a score element: the same properties, linked to it."""
    twin = copy.deepcopy(element)
    for old in twin.findall("eid") + twin.findall("linkedTo"):
        twin.remove(old)
    link = ET.Element("linkedTo")
    link.text = eid
    twin.insert(0, link)
    for inner in twin.iter():          # a frame's line break is the part's own
        if inner is not twin:
            for old in inner.findall("eid"):
                inner.remove(old)
    return twin


def _with_eid(element: ET.Element, taken: set[str]) -> str:
    eid = element.findtext("eid")
    if eid:
        return eid
    eid = new_eid(taken)
    holder = ET.Element("eid")
    holder.text = eid
    element.insert(0, holder)
    return eid


# -- one document: the score or a part ----------------------------------------------
@dataclass
class _Target:
    """A document and, for each of its staves, the score staff it shows."""

    name: str
    document: _Document
    staves: list[tuple[ET.Element, int]]     # (staff element, score staff number)

    @property
    def first(self) -> ET.Element:
        return self.staves[0][0]


def _targets(sf: ScoreFile) -> list[_Target]:
    score = sf.staves()
    out = [_Target("score", sf.main,
                   [(sf.staff_element(info.staff), info.staff) for info in score])]
    for name, document in sf.parts.items():
        pairs = []
        seen: dict[str, int] = {}
        for info in sf.staves(document):
            nth = seen.get(info.part_id, 0)
            seen[info.part_id] = nth + 1
            matches = [s.staff for s in score if s.part_id == info.part_id]
            if nth < len(matches):
                pairs.append((sf.staff_element(info.staff, document), matches[nth]))
        if pairs:
            out.append(_Target(name, document, pairs))
    return out


class _Writer:
    """Writes each sign into the score, then a linked copy into every part."""

    def __init__(self, sf: ScoreFile, plan: JumpPlan, report: EditReport) -> None:
        self.sf, self.plan, self.report = sf, plan, report
        self.targets = _targets(sf)
        self.score = self.targets[0]
        self.taken = {e.text for doc in [sf.main, *sf.parts.values()]
                      for e in doc.root.iter("eid") if e.text}
        self.text_staff = sf.staff(plan.staff).staff
        self.length = len(sf.bars(self.score.first))
        for target in self.targets[1:]:
            if len(sf.bars(target.first)) != self.length:
                raise ScoreFileError(f"the part {target.name} has "
                                     f"{len(sf.bars(target.first))} bars and the score "
                                     f"{self.length}")
        for name in ("segno", "fine", "to_coda", "jump", "coda"):
            bar = getattr(plan, name)
            if bar is not None and not 1 <= bar <= self.length:
                raise ScoreFileError(f"{name} is bar {bar}; the score has bars 1 to "
                                     f"{self.length}")

    def _parts(self) -> list[_Target]:
        return self.targets[1:]

    def _note(self, change: dict) -> None:
        change["in_parts"] = [t.name for t in self._parts()]
        self.report.changes.append(change)

    # staff texts ------------------------------------------------------------------
    def text(self, mark: str, bar: int, made: Callable[[], ET.Element], *,
             last: bool = False, present: Callable[[ET.Element], bool],
             label: str | None = None) -> None:
        score_staff = self.sf.staff_element(self.text_staff)
        measure = self.sf.bars(score_staff)[bar - 1]
        there = present(measure)
        placed = self.marker(label, bar) if label else False
        if there:
            self.report.notes.append(f"bar {bar} already has its {mark}; left as it is")
            if placed:
                self._note({"mark": mark, "bar": bar, "marker": label})
            return
        element = made()
        eid = _with_eid(element, self.taken)
        voice, items = _items(measure)
        voice.insert(list(voice).index(items[-1] if last else items[0]), element)
        for target in self._parts():
            for staff, number in target.staves:
                if number != self.text_staff:
                    continue
                twin_voice, twin_items = _items(self.sf.bars(staff)[bar - 1])
                at = twin_items[-1] if last else twin_items[0]
                twin_voice.insert(list(twin_voice).index(at), _linked(element, eid))
        self._note({"mark": mark, "bar": bar, **({"marker": label} if label else {})})

    def marker(self, label: str, bar: int) -> bool:
        """The invisible marker a jump finds ``label`` by, on the first staff of the
        score and of every part; False where the bar has it already."""
        index = bar - 1
        first_measure = self.sf.bars(self.score.first)[index]
        if _has_marker(first_measure, label):
            return False
        element = marker_element(label)
        eid = _with_eid(element, self.taken)
        first_measure.insert(_before_voices(first_measure), element)
        for target in self._parts():
            measure = self.sf.bars(target.first)[index]
            if not _has_marker(measure, label):
                measure.insert(_before_voices(measure), _linked(element, eid))
        return True

    # the jump ---------------------------------------------------------------------
    def jump(self) -> bool:
        """Write the jump; True when it got a frame after it."""
        plan = self.plan
        bar = plan.jump
        assert bar is not None
        last = bar == self.length
        index = bar - 1
        first_measure = self.sf.bars(self.score.first)[index]
        if first_measure.find("Jump") is not None:
            self.report.notes.append(f"bar {bar} already has a jump; it and its frames "
                                     "are left as they are")
            return False
        element = jump_element(plan, last=last)
        eid = _with_eid(element, self.taken)
        first_measure.insert(_before_voices(first_measure), element)
        for target in self._parts():
            measure = self.sf.bars(target.first)[index]
            measure.insert(_before_voices(measure), _linked(element, eid))
        change: dict = {"mark": "jump", "bar": bar, "text": plan.jump_text,
                        "jump_to": plan.jump_to, "play_until": plan.play_until}
        if last:
            change["placed"] = "under the final bar line, with no frame"
            self._note(change)
            return False
        change["double_bar_line"] = self._double_bar_line(index)
        change["courtesy_hidden"] = self._hide_courtesy(index)
        self._frames(index)
        change["frames"] = [FRAME_AFTER_JUMP, FRAME_BEFORE_CODA]
        self._note(change)
        return True

    def _double_bar_line(self, index: int) -> bool:
        made_any = False
        eids: dict[int, str] = {}
        repeat = self.sf.bars(self.score.first)[index].find("endRepeat") is not None
        for staff, number in self.score.staves:
            measure = self.sf.bars(staff)[index]
            line, made = _end_bar_line(voice_of(measure), measure, repeat=repeat)
            made_any |= made
            if line is not None and made:
                eids[number] = _with_eid(line, self.taken)
        for target in self._parts():
            for staff, number in target.staves:
                if number not in eids:
                    continue
                measure = self.sf.bars(staff)[index]
                line, made = _end_bar_line(voice_of(measure), measure, repeat=repeat)
                if line is not None and made and line.find("linkedTo") is None \
                        and line.find("eid") is None:
                    link = ET.Element("linkedTo")
                    link.text = eids[number]
                    line.insert(0, link)
        return made_any

    def _hide_courtesy(self, index: int) -> list[str]:
        """Keep, invisible, the courtesy signatures the next bar's changes draw."""
        hidden: set[str] = set()
        for target in self.targets:
            for staff, _number in target.staves:
                bars = self.sf.bars(staff)
                changes = _starting(bars[index + 1])
                if not changes:
                    continue
                homes = [bars[index]]
                collapsed = _collapsed_over(staff, index)
                if collapsed is not None:
                    homes.append(collapsed)
                for home in homes:
                    voice = voice_of(home)
                    for tag, signature in changes.items():
                        if any(c.tag == tag and c.findtext("visible") == "0" for c in voice):
                            continue
                        _put_before_bar_line(voice, _hidden_copy(signature))
                        hidden.add({"KeySig": "key", "TimeSig": "time"}[tag])
        return sorted(hidden)

    def _frames(self, index: int) -> None:
        score_measure = self.sf.bars(self.score.first)[index]
        after = frame(FRAME_AFTER_JUMP, line_break=True)
        before = frame(FRAME_BEFORE_CODA, line_break=False)
        eids = [_with_eid(after, self.taken), _with_eid(before, self.taken)]
        at = _after_bar(self.score.first, score_measure)
        self.score.first.insert(at, after)
        self.score.first.insert(at + 1, before)
        for target in self._parts():
            measure = self.sf.bars(target.first)[index]
            at = _after_bar(target.first, measure)
            target.first.insert(at, _linked(after, eids[0]))
            target.first.insert(at + 1, _linked(before, eids[1]))

    # the coda ---------------------------------------------------------------------
    def coda(self) -> None:
        bar = self.plan.coda
        assert bar is not None
        staff = self.sf.staff_element(self.text_staff)
        bars = self.sf.bars(staff)
        offset: tuple[float, float] | None = None
        if not _has_text(bars[bar - 1], "Coda"):
            if bar >= 2 and _framed(self.score.first, self.sf.bars(self.score.first)[bar - 2]):
                shift = next((n.tpc2 - n.tpc for n in self.sf.notes(staff)), 0)
                accidentals = _written_accidentals(bars, bar - 1, shift)
                metre = "TimeSig" in _starting(bars[bar - 1])
                offset = (coda_offset(accidentals, metre), 3)
            else:
                self.report.notes.append(
                    "the Coda does not follow the jump's frames, so its label stands over "
                    "its first note rather than in an indent")
        self.text("Coda", bar, lambda: boxed_text("Coda", 14, offset=offset),
                  present=lambda m: _has_text(m, "Coda"), label="codab")


def _apply(sf: ScoreFile, plan: JumpPlan, report: EditReport) -> bool:
    """Write every sign of ``plan``; True when the jump got its frames."""
    writer = _Writer(sf, plan, report)
    if plan.segno:
        writer.text("segno", plan.segno, segno_text, present=_has_segno, label="segno")
    if plan.fine:
        writer.text("Fine", plan.fine, lambda: boxed_text("Fine", 15),
                    present=lambda m: _has_text(m, "Fine"), label="fine")
    if plan.to_coda:
        writer.text("To Coda", plan.to_coda,
                    lambda: boxed_text("To Coda", 14, rounded=True, offset=(0, -1.5)),
                    last=True, present=lambda m: _has_text(m, "To Coda"), label="coda")
    framed = writer.jump() if plan.jump else False
    if plan.coda:
        writer.coda()
    return framed


# -- making room for the words -----------------------------------------------------
def _laid_out(staff: ET.Element) -> list[int]:
    """For each real bar, the index of the measure MuseScore lays out for it.

    A multi-bar rest is one measure on the page. MuseScore writes it right after
    the first bar of its group, which has already been counted, so the bars of
    the group after the first share that one's index.
    """
    out: list[int] = []
    element, hidden = -1, 0
    for measure in staff.findall("Measure"):
        span = measure.findtext("multiMeasureRest")
        if span is not None:
            hidden = int(span) - 1
            continue
        if hidden:
            hidden -= 1
        else:
            element += 1
        out.append(element)
    return out


def _spatium(document: _Document, room: Path) -> float:
    """The staff space of a document, in millimetres."""
    inline = document.score.findtext("Style/spatium")
    if inline:
        return float(inline)
    for sheet in (document.path.with_suffix(".mss"), room / "score_style.mss"):
        if sheet.is_file():
            value = secure_fromstring(sheet.read_bytes()).findtext("Style/spatium")
            if value:
                return float(value)
    return DEFAULT_SPATIUM_MM


def _on_its_own(document: _Document, scratch: Path) -> Path:
    """A part written as a score of its own, for MuseScore to lay out alone."""
    document.save()
    alone = scratch / "part.mscz"
    with zipfile.ZipFile(alone, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(document.path, "part.mscx")
        sheet = document.path.with_suffix(".mss")
        rootfiles = '<rootfile full-path="part.mscx"/>'
        if sheet.is_file():
            archive.write(sheet, "score_style.mss")
            rootfiles = '<rootfile full-path="score_style.mss"/>' + rootfiles
        archive.writestr("META-INF/container.xml",
                         '<?xml version="1.0" encoding="UTF-8"?>\n<container><rootfiles>'
                         f"{rootfiles}</rootfiles></container>")
    return alone


def _room_after(laid_out: Path, positions: Path, bar: int, spatium: float
                ) -> tuple[float, list[int]]:
    """The space after bar ``bar`` (from 1) on its system, and the bars it shares
    the system with."""
    fresh = _Document(laid_out)
    first = fresh.score.find("Staff")
    if first is None:
        raise ScoreFileError("MuseScore laid out a score with no staff")
    index = _laid_out(first)
    boxes = []
    elements = secure_fromstring(positions.read_bytes()).find("elements")
    for box in elements if elements is not None else []:
        x, width = float(box.get("x") or 0), float(box.get("sx") or 0)
        boxes.append((x + width, float(box.get("y") or 0), int(box.get("page") or 0)))
    if len(index) < bar or index[bar - 1] >= len(boxes):
        raise ScoreFileError("MuseScore's layout and the score disagree on the bars")
    right, y, page = boxes[index[bar - 1]]
    margin = max(r for r, _, p in boxes if p == page)
    system = [number for number, element in enumerate(index, start=1)
              if boxes[element][1] == y and boxes[element][2] == page]
    return (margin - right) / (MPOS_PER_MM * spatium), system


def _break_after(staff: ET.Element, measure: ET.Element) -> bool:
    if measure.find("LayoutBreak") is not None:
        return False
    line_break = ET.Element("LayoutBreak")
    ET.SubElement(line_break, "subtype").text = "line"
    measure.insert(_before_voices(measure), line_break)
    return True


def _break_point(system: list[int], bar: int) -> int | None:
    """The bar to end a system after, so the jump's bar starts a shorter one:
    about halfway between the system's first bar and the jump."""
    start = min(system)
    cut = start + max(1, (bar - start) // 2) - 1
    return cut if start <= cut < bar else None


def _fit(sf: ScoreFile, target: Path, bar: int, convert: Converter,
         report: EditReport) -> None:
    """Break the system earlier wherever the jump's frame went onto a line of its own."""
    for place in _targets(sf):
        breaks: list[int] = []
        fits: bool | None = None
        with tempfile.TemporaryDirectory() as scratch_name:
            scratch = Path(scratch_name)
            for _attempt in range(MAX_BREAKS + 1):
                sf.save_as(target)
                source = target if place.document is sf.main \
                    else _on_its_own(place.document, scratch)
                positions, laid_out = scratch / "layout.mpos", scratch / "layout.mscx"
                try:
                    convert(source, positions)
                    convert(source, laid_out)
                    room, system = _room_after(laid_out, positions, bar,
                                               _spatium(place.document, sf.room))
                except (MuseScoreMCPError, ScoreFileError, OSError, ET.ParseError) as error:
                    report.notes.append(f"{place.name}: the layout could not be measured "
                                        f"({error}); check the jump's system by eye")
                    break
                if room >= FRAME_AFTER_JUMP - 2:
                    fits = True
                    break
                cut = _break_point(system, bar)
                if len(breaks) == MAX_BREAKS or cut is None \
                        or not _break_after(place.first, sf.bars(place.first)[cut - 1]):
                    fits = False
                    report.notes.append(
                        f"{place.name}: the frame after the jump still goes onto a line of "
                        f"its own; break the system before bar {bar} by hand")
                    break
                breaks.append(cut)
        report.changes.append({"layout": place.name, "jump_frame_fits": fits,
                               "line_breaks_added_after_bars": breaks})
    sf.save_as(target)


def lay_out_jumps(source: Path, target: Path, plan: JumpPlan,
                  convert: Converter | None = None) -> EditReport:
    """Write the signs of ``plan`` into the score and its parts, as a new file.

    ``convert(source, output)`` is a MuseScore conversion; given one, the score
    and each part are laid out and the system holding the jump is broken
    earlier where its frame did not fit beside it.
    """
    plan = plan.resolved()
    report = EditReport(str(target))
    with ScoreFile.open(source) as sf:
        framed = _apply(sf, plan, report)
        sf.save_as(target)
        if framed and plan.jump is not None:
            if convert is None:
                report.notes.append("no MuseScore command line: the layout was not checked "
                                    "for the frame after the jump going onto its own line")
            else:
                _fit(sf, target, plan.jump, convert, report)
    return report
