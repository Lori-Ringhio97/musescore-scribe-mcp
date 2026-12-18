"""Add, move, change and remove the marks of an existing MuseScore file.

The notes of a finished score are corrected bar by bar (:mod:`.correct`). What
a proof-reading turns up as often is a mark: an *ff* that belongs a bar later,
a word that is missing, a hairpin that starts on the second beat, a double bar
that is really a repeat. Rebuilding a bar for that would be heavy-handed, and
the mark is a single element of the file. So it is changed there, and nothing
else is touched.

What can be changed:

* **dynamics, words, rehearsal marks and tempo marks.** They can be added,
  moved, re-worded or removed. Each stands at the start of a note or rest,
  where MuseScore attaches it.
* **hairpins and endings.** They can be added or removed, from one place to
  another.
* **the line that ends a bar:** normal, double, final, or the end of a repeat;
  and **the start of a repeat**.
* **swing:** how the eighths play from a note on - swung, or straight again.
  It is a system text, so every staff plays it, printed with the words given
  or, given none, not printed.
* **tempo changes:** "rit.", "rall.", "accel." and the other lines of
  MuseScore's Tempo palette, which play the change.

Tempo words are MuseScore's own tempo marks, as its palette has them, never
staff text in a bold or a size of its own: words given as text that name a
tempo ("Andante", "a tempo", "Tempo I") are written as a tempo mark, and words
that name a tempo change ("rit.", "poco rall.") as the palette's line for it.
"a tempo" and "Tempo I" return to the tempo before them or the first one.
:func:`palette_tempo_marks` does the same to a whole file that MuseScore made
from MusicXML, where the words come in as staff text.

Each change made in the score is made in every extracted part that shows the
staff. In a part the element is linked to the score's, as MuseScore links it.
Repeats and bar lines are the whole score's, so they go on every staff of the
score and of every part. Endings, rehearsal marks, tempo marks, tempo changes
and swing stand over the whole system, so they go on the top staff of the
score and of every part, where MuseScore keeps them. If any change cannot be
made, the file is left as it was and every problem is reported at once.

A file that shows multi-bar rests keeps each collapsed rest, with a copy of the
marks at its head, as a display cache. It is dropped from every score or part
a change is made in, and MuseScore makes it again when it opens the file.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from typing import Any
from xml.etree import ElementTree as ET

from ..swing import STRAIGHT, TRIPLET, swing_of
from ..tempo import (
    TempoChange,
    beat_of,
    names_a_tempo,
    quarters_per_minute,
    returns_to,
    standard_bpm,
    tempo_change,
)
from .divide import text_of, walk
from .file_tools import EditReport
from .jumps import _linked, _Target, _targets, _with_eid
from .mscore_file import ScoreFile, ScoreFileError
from .notation import swing_line
from .swings import CARRIERS, hidden_text, ratio_of, set_swing

_CHORD_RESTS = ("Chord", "Rest")

#: The marks a change names, and the MuseScore element each one is.
ELEMENTS = {"dynamic": "Dynamic", "text": "StaffText", "rehearsal": "RehearsalMark",
            "tempo": "Tempo", "hairpin": "HairPin", "ending": "Volta",
            "swing": "SystemText", "tempo_change": "GradualTempoChange"}
#: The elements a mark can have become: words that name a playing technique
#: ("pizz.", "arco") are written as the palette's technique, and are still text.
FOUND_AS = {"text": ("StaffText", "PlayTechAnnotation")}
#: Marks that stand over the whole system, written on the top staff.
SYSTEM_MARKS = ("rehearsal", "tempo", "ending", "swing", "tempo_change")
#: Marks that run from one place to another.
SPANNING = ("hairpin", "ending", "tempo_change")
#: A string player's or brass player's words for how to play, and the playing
#: technique of MuseScore's palette each one is: written so, they are played.
TECHNIQUES = {"pizz": "pizzicato", "pizz.": "pizzicato", "pizzicato": "pizzicato",
              "arco": "natural", "ord": "natural", "ord.": "natural", "ordinario": "natural",
              "nat": "natural", "nat.": "natural", "naturale": "natural",
              "con sord": "mute", "con sord.": "mute", "con sordina": "mute", "mute": "mute",
              "muted": "mute", "senza sord": "open", "senza sord.": "open",
              "senza sordina": "open", "open": "open", "col legno": "col_legno",
              "sul pont": "sul_ponticello", "sul pont.": "sul_ponticello",
              "sul ponticello": "sul_ponticello"}


def technique_of(text: str | None) -> str | None:
    """The playing technique words name ("pizz.", "arco", "con sord."), or None."""
    return TECHNIQUES.get(" ".join((text or "").casefold().split()))


def _make_technique(element: ET.Element, kind: str) -> None:
    """A staff text made the palette's playing technique, in place: same words."""
    element.tag = "PlayTechAnnotation"
    for old in element.findall("playTechType"):
        element.remove(old)
    if kind != "natural":           # MuseScore writes nothing for its default
        holder = ET.Element("playTechType")
        holder.text = kind
        element.insert(0, holder)


#: "a tempo" and "Tempo I" as MuseScore's tempo marks name them.
RETURNS = {"last": "aTempo", "first": "tempoPrimo"}
#: What a tempo change is, for a change that names something else.
TEMPO_CHANGES = ("rit., rall., accel., allarg., string., smorz., sost., calando, "
                 "lentando, morendo or precipitando, with poco or molto before it "
                 "if the page has them")
FRAMES = {"none": "0", "square": "1", "rectangle": "1", "circle": "2"}
HAIRPINS = {"crescendo": "0", "diminuendo": "1"}
#: Other names a musician gives a hairpin, and the hairpin each one is.
HAIRPIN_NAMES = {"cresc": "crescendo", "cresc.": "crescendo", "<": "crescendo",
                 "decrescendo": "diminuendo", "decresc": "diminuendo",
                 "decresc.": "diminuendo", "dim": "diminuendo", "dim.": "diminuendo",
                 ">": "diminuendo"}
#: Everything a change may say. Anything else is a slip - "stave" for "staff",
#: "to_measure" for "to_bar" - that would otherwise be ignored without a word.
KEYS = frozenset((
    "action", "mark", "bar", "position", "beat", "staff", "value", "text", "placement",
    "frame", "bpm", "to_bar", "to_position", "to_beat", "new_text", "new_value", "style",
    "on", "closed", "ratio", "unit"))
END_LINES = {"normal": None, "double": "double", "final": "end", "dashed": "dashed",
             "dotted": "dotted", "heavy": "heavy", "end_repeat": None}
ACTIONS = ("add", "remove", "move", "change", "bar_line", "start_repeat")
#: The dynamics MuseScore draws.
DYNAMICS = frozenset((
    "pppppp", "ppppp", "pppp", "ppp", "pp", "p", "mp", "mf", "f", "ff", "fff", "ffff",
    "fffff", "ffffff", "fp", "pf", "sf", "sfz", "sff", "sffz", "sfp", "sfpp", "rfz", "rf",
    "fz", "m", "r", "s", "z", "n"))


class MarksError(ValueError):
    """The changes cannot be made; ``problems`` lists each one and why."""

    def __init__(self, message: str, problems: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.problems = problems


@dataclass
class _Bar:
    number: Any          # as the musician reads it
    index: int           # position in the file, from 1
    length: Fraction


def _beat(value: Any) -> Fraction:
    return Fraction(str(value)) if value not in (None, "") else Fraction(0)


def _lengths(sf: ScoreFile, staff: ET.Element) -> list[Fraction]:
    out = []
    length = Fraction(4, 4)
    for measure in sf.bars(staff):
        for time in measure.iter("TimeSig"):
            n, d = time.findtext("sigN"), time.findtext("sigD")
            if n and d:
                length = Fraction(int(n), int(d))
        out.append(sf.bar_length(measure, length))
    return out


def _times(sf: ScoreFile, staff: ET.Element) -> list[tuple[int, int]]:
    out = []
    current = (4, 4)
    for measure in sf.bars(staff):
        for time in measure.iter("TimeSig"):
            n, d = time.findtext("sigN"), time.findtext("sigD")
            if n and d:
                current = (int(n), int(d))
        out.append(current)
    return out


def _spot(measure: ET.Element, length: Fraction, beat: Fraction
          ) -> tuple[ET.Element, int]:
    """Where an element standing at ``beat`` goes: (voice, index to insert at).

    Before the note or rest that starts there, in the first voice that has
    one. The end of the bar is the end of the first voice, before its bar line.
    """
    voices = measure.findall("voice")
    if not voices:
        raise ScoreFileError("the bar has no voice")
    if beat == length:
        voice = voices[0]
        children = list(voice)
        at = len(children)
        while at and children[at - 1].tag == "BarLine":
            at -= 1
        return voice, at
    for voice in voices:
        for position, element, _ratio in walk(voice, length):
            if element.tag in _CHORD_RESTS and position == beat:
                return voice, list(voice).index(element)
    raise ScoreFileError(f"no note or rest starts at beat {beat}; a mark stands at "
                         "the start of a note or rest")


def _found(measure: ET.Element, length: Fraction, tag: str | tuple[str, ...], *,
           swing: bool = False) -> list[tuple[Fraction, ET.Element, ET.Element]]:
    """Every ``tag`` element of a bar (or of any of the ``tag`` given): (beat,
    voice, element).

    With ``swing``, every staff or system text that carries a swing instead.
    """
    tags = (tag,) if isinstance(tag, str) else tag
    out = []
    for voice in measure.findall("voice"):
        for position, element, _ratio in walk(voice, length):
            if swing:
                if element.tag in CARRIERS and element.find("swing") is not None:
                    out.append((position, voice, element))
                continue
            starts = (element.tag == "Spanner" and element.get("type") in tags
                      and any(element.find(name) is not None for name in tags))
            if element.tag in tags or starts:
                out.append((position, voice, element))
    return out


def _words(element: ET.Element) -> str:
    swing = element.find("swing") if element.tag in CARRIERS else None
    if swing is not None:
        feel = swing_line(*ratio_of(swing))
        shown = element.findtext("visible") != "0"
        return f"{text_of(element)} ({feel})" if shown else f"({feel}, not printed)"
    if element.tag == "Dynamic":
        return element.findtext("subtype") or ""
    if element.tag == "Spanner":
        inner = element.find("HairPin")
        if inner is not None:
            return "crescendo" if (inner.findtext("subtype") or "0") == "0" else "diminuendo"
        for tag in ("Volta", "GradualTempoChange"):
            inner = element.find(tag)
            if inner is not None:
                return inner.findtext("beginText") or ""
        return ""
    return text_of(element)


def _location(holder: ET.Element, side: str, measures: int, fractions: Fraction) -> None:
    for old in holder.findall(side):
        holder.remove(old)
    where = ET.SubElement(ET.SubElement(holder, side), "location")
    if measures:
        ET.SubElement(where, "measures").text = str(measures)
    if fractions:      # always n/d, as MuseScore writes it: "1/1", not "1"
        value = Fraction(fractions)
        ET.SubElement(where, "fractions").text = f"{value.numerator}/{value.denominator}"


class _Editor:
    def __init__(self, sf: ScoreFile, staff: str,
                 numbers: dict[str, int | None]) -> None:
        self.sf = sf
        self.info = sf.staff(staff)
        self.targets = _targets(sf)
        self.taken = {e.text for doc in [sf.main, *sf.parts.values()]
                      for e in doc.root.iter("eid") if e.text}
        self.repeated = {key for key, at in numbers.items() if at is None}
        self.numbers = {key: at for key, at in numbers.items() if at is not None}
        score_staff = sf.staff_element(self.info.staff)
        self.lengths = _lengths(sf, score_staff)
        self.times = _times(sf, score_staff)
        self.report = EditReport(output_path="")
        for target in self.targets[1:]:
            if len(sf.bars(target.first)) != len(self.lengths):
                raise ScoreFileError(f"the part {target.name} has {len(sf.bars(target.first))} "
                                     f"bars and the score {len(self.lengths)}")

    # where things are --------------------------------------------------------------
    def bar(self, number: Any) -> _Bar:
        key = str(number)
        if key not in self.numbers:
            raise ScoreFileError(f"there is no bar {number}" + (
                "; its number appears more than once, so give its position instead"
                if key in self.repeated else ""))
        index = self.numbers[key]
        return _Bar(number, index, self.lengths[index - 1])

    def locate(self, change: dict) -> _Bar:
        if "position" in change:
            index = int(change["position"])
            if not 1 <= index <= len(self.lengths):
                raise ScoreFileError(f"position {index} is outside 1-{len(self.lengths)}")
            return _Bar(self._number_of(index), index, self.lengths[index - 1])
        return self.bar(change.get("bar"))

    def end_of(self, change: dict, bar: _Bar) -> _Bar:
        """The bar a change ends in or moves to: ``to_position``, ``to_bar``, or its own."""
        if "to_position" in change:
            return self.locate({"position": change["to_position"]})
        if "to_bar" in change:
            return self.bar(change["to_bar"])
        return bar

    def staves(self, system: bool) -> list[tuple[_Target, ET.Element]]:
        """The staves a mark goes on, in the score and its parts: the named staff,
        or the top staff of each document for a mark over the whole system."""
        out = []
        for target in self.targets:
            if system:
                out.append((target, target.first))
                continue
            for staff, number in target.staves:
                if number == self.info.staff:
                    out.append((target, staff))
        return out

    def measure(self, staff: ET.Element, bar: _Bar) -> ET.Element:
        return self.sf.bars(staff)[bar.index - 1]

    # placing ------------------------------------------------------------------------
    def put(self, element: ET.Element, bar: _Bar, beat: Fraction, system: bool) -> None:
        """``element`` into the score at ``bar``/``beat``, a linked copy into each part."""
        if not 0 <= beat <= bar.length:
            raise ScoreFileError(f"beat {beat} is outside bar {bar.number} "
                                 f"(0 to {bar.length})")
        eid = _with_eid(element, self.taken)
        for target, staff in self.staves(system):
            voice, at = _spot(self.measure(staff, bar), bar.length, beat)
            voice.insert(at, element if target is self.targets[0] else _linked(element, eid))

    def take(self, element: ET.Element, voice: ET.Element) -> None:
        """``element`` out of the score, and its linked copies out of every part."""
        eid = element.findtext("eid")
        voice.remove(element)
        if not eid:
            return
        for target in self.targets[1:]:
            for twin in self.sf.linked_copies(target.document, eid):
                for parent in target.document.root.iter():
                    if twin in list(parent):
                        parent.remove(twin)
                        break

    def pick(self, change: dict, bar: _Bar, kind: str, system: bool
             ) -> tuple[Fraction, ET.Element, ET.Element]:
        """The one mark a change names, in the score."""
        tag = FOUND_AS.get(kind, (ELEMENTS[kind],))
        swing = kind == "swing"
        # a swing may stand on the staff named, as a staff text, or over the system
        staves = [self.staves(system)[0][1]] + (
            [staff for _t, staff in self.staves(False)[:1]] if swing else [])
        every = [item for staff in dict.fromkeys(staves)
                 for item in _found(self.measure(staff, bar), bar.length, tag,
                                    swing=swing)]
        found = every
        wanted = change.get("value", change.get("text"))
        if wanted is not None:
            found = [item for item in found
                     if _words(item[2]).casefold() == str(wanted).casefold()
                     or text_of(item[2]).casefold() == str(wanted).casefold()]
        if "beat" in change:
            found = [item for item in found if item[0] == _beat(change["beat"])]
        if len(found) != 1:
            present = [f"{_words(e)!s} @{b}" for b, _v, e in every]
            raise ScoreFileError(
                f"{'no' if not found else len(found)} {kind} in bar {bar.number} "
                f"matches; the bar has {present or 'none'}")
        return found[0]

    # the marks ----------------------------------------------------------------------
    def made(self, change: dict, kind: str, bar: _Bar) -> ET.Element:
        if kind == "dynamic":
            value = str(change.get("value") or "")
            if value not in DYNAMICS:
                raise ScoreFileError(f"'{value}' is not a dynamic MuseScore draws; one of "
                                     f"{', '.join(sorted(DYNAMICS, key=len))}")
            element = ET.Element("Dynamic")
            ET.SubElement(element, "subtype").text = value
            return element
        if kind == "swing":
            return self.swing_text(change)
        text = change.get("text")
        if not text:
            raise ScoreFileError(f"a {kind} needs its text")
        if kind == "tempo":
            element = ET.Element("Tempo")
            bpm = change.get("bpm")
            back = returns_to(str(text))
            if bpm is None and back:
                # "a tempo", "Tempo I": the palette's kind, at the tempo it returns to
                ET.SubElement(element, "tempo").text = self.tempo_before(
                    bar, _beat(change.get("beat")), back)
                ET.SubElement(element, "followText").text = "1"
                ET.SubElement(element, "type").text = RETURNS[back]
            else:
                if bpm is None:
                    guess = standard_bpm(str(text))
                    if guess is None:
                        raise ScoreFileError(f"'{text}' names no tempo; give bpm")
                    bpm = guess.bpm
                beats, beat_type = self.times[bar.index - 1]
                unit, dots = beat_of(str(beats), beat_type)
                per_second = quarters_per_minute(float(bpm), unit, dots) / 60
                ET.SubElement(element, "tempo").text = f"{per_second:.6f}"
                ET.SubElement(element, "followText").text = "0"
        else:
            element = ET.Element("RehearsalMark" if kind == "rehearsal" else "StaffText")
        if change.get("placement") == "below":
            ET.SubElement(element, "placement").text = "below"
        frame = change.get("frame")
        if frame is not None:
            if frame not in FRAMES:
                raise ScoreFileError(f"frame is one of {', '.join(FRAMES)}")
            ET.SubElement(element, "frameType").text = FRAMES[frame]
        words = ET.SubElement(element, "text")
        words.text = str(text)
        return element

    def swing_text(self, change: dict) -> ET.Element:
        """A system text that swings the eighths, or plays them straight again."""
        text = change.get("text")
        ratio, unit = _swing_of(change)
        if not text:
            return hidden_text(ratio, unit, self.taken, tag="SystemText")
        element = ET.Element("SystemText")
        set_swing(element, ratio, unit)
        if change.get("placement") == "below":
            ET.SubElement(element, "placement").text = "below"
        ET.SubElement(element, "text").text = str(text)
        return element

    def spanner(self, change: dict, kind: str, bar: _Bar, beat: Fraction) -> Fraction:
        """A hairpin, an ending or a tempo change, from ``bar``/``beat`` to
        ``to_bar``/``to_beat``; where it starts, which a tempo change may move."""
        if kind == "tempo_change":
            found = tempo_change(str(change.get("text") or change.get("value") or ""))
            if found is None:
                raise ScoreFileError(f"a tempo change is {TEMPO_CHANGES}")
            beat = self.common_onset(bar, beat)
            if {"to_bar", "to_position", "to_beat"} & change.keys():
                end_bar = self.end_of(change, bar)
                end_beat = self.common_onset(end_bar, _beat(change["to_beat"])
                                             if "to_beat" in change else end_bar.length,
                                             later=True)
            else:
                end_bar, end_beat = self.tempo_change_end(bar, beat)
            self.place(kind, gradual_tempo_change(found), bar, beat, end_bar, end_beat)
            return beat
        end_bar = self.end_of(change, bar)
        if "to_beat" in change:
            end_beat = _beat(change["to_beat"])
        elif kind == "ending":
            end_beat = end_bar.length
        else:
            raise ScoreFileError("a hairpin needs to_bar and to_beat, where it ends")
        if kind == "hairpin":
            value = str(change.get("value") or "")
            if value not in HAIRPINS:
                raise ScoreFileError("a hairpin's value is crescendo or diminuendo "
                                     "(also cresc., decrescendo, dim.)")
            inner = ET.Element("HairPin")
            ET.SubElement(inner, "subtype").text = HAIRPINS[value]
            if change.get("placement") == "above":
                ET.SubElement(inner, "placement").text = "above"
        else:
            text = str(change.get("text") or "")
            numbers = "".join(c if c.isdigit() else " " for c in text).split()
            if not numbers:
                raise ScoreFileError("an ending needs its text, such as '1.' or '1, 2.'")
            inner = ET.Element("Volta")
            if change.get("closed", True):
                ET.SubElement(inner, "endHookType").text = "1"
            ET.SubElement(inner, "beginText").text = text
            ET.SubElement(inner, "endings").text = ", ".join(numbers)
        self.place(kind, inner, bar, beat, end_bar, end_beat)
        return beat

    def place(self, kind: str, inner: ET.Element, bar: _Bar, beat: Fraction,
              end_bar: _Bar, end_beat: Fraction) -> None:
        """A spanner holding ``inner`` into the score and, linked, every part."""
        if (end_bar.index, end_beat) <= (bar.index, beat):
            raise ScoreFileError("it ends before it starts")
        if end_beat == end_bar.length and end_bar.index < len(self.lengths):
            end_bar, end_beat = self._bar_at(end_bar.index + 1), Fraction(0)
        start = ET.Element("Spanner", type=ELEMENTS[kind])
        start.append(inner)
        measures, fractions = end_bar.index - bar.index, end_beat - beat
        _location(start, "next", measures, fractions)
        end = ET.Element("Spanner", type=ELEMENTS[kind])
        _location(end, "prev", -measures, -fractions)
        eid = _with_eid(inner, self.taken)
        system = kind in SYSTEM_MARKS
        for target, staff in self.staves(system):
            here = start if target is self.targets[0] else self._linked_spanner(start, eid)
            voice, at = _spot(self.measure(staff, bar), bar.length, beat)
            voice.insert(at, here)
            voice, at = _spot(self.measure(staff, end_bar), end_bar.length, end_beat)
            voice.insert(at, copy.deepcopy(end))

    @staticmethod
    def _linked_spanner(start: ET.Element, eid: str) -> ET.Element:
        twin = copy.deepcopy(start)
        for child in twin:
            if child.tag in ("HairPin", "Volta", "GradualTempoChange"):
                twin.remove(child)
                twin.insert(0, _linked(child, eid))
        return twin

    def _number_of(self, index: int) -> Any:
        return next((number for number, at in self.numbers.items() if at == index),
                    f"position {index}")

    def _bar_at(self, index: int) -> _Bar:
        return _Bar(self._number_of(index), index, self.lengths[index - 1])

    # tempo marks --------------------------------------------------------------------
    def onsets(self, index: int) -> set[Fraction]:
        """Where a system mark can stand in bar ``index``: the beats at which a note
        or rest starts on the top staff of the score and of every part, and the
        bar's end."""
        length = self.lengths[index - 1]
        common: set[Fraction] | None = None
        for target in self.targets:
            measure = self.sf.bars(target.first)[index - 1]
            here = {at for voice in measure.findall("voice")
                    for at, element, _r in walk(voice, length)
                    if element.tag in _CHORD_RESTS} | {length}
            common = here if common is None else common & here
        return common or {Fraction(0), length}

    def common_onset(self, bar: _Bar, beat: Fraction, *, later: bool = False) -> Fraction:
        """``beat``, or the nearest place before it (after it, ``later``) where a
        line over the system can start or end on every top staff."""
        if not 0 <= beat <= bar.length:
            raise ScoreFileError(f"beat {beat} is outside bar {bar.number} "
                                 f"(0 to {bar.length})")
        places = self.onsets(bar.index)
        if later:
            return min(at for at in places if at >= beat)
        return max((at for at in places if at <= beat), default=Fraction(0))

    def tempo_change_end(self, bar: _Bar, beat: Fraction) -> tuple[_Bar, Fraction]:
        """Where a tempo change ends that does not say: a bar after it starts, or
        sooner at the next tempo mark or tempo change."""
        last = len(self.lengths)
        if bar.index < last:
            limit = (bar.index + 1, min(beat, self.lengths[bar.index]))
        else:
            limit = (bar.index, bar.length)
        top = self.targets[0].first
        for index in range(bar.index, limit[0] + 1):
            measure = self.sf.bars(top)[index - 1]
            length = self.lengths[index - 1]
            for tag in ("Tempo", "GradualTempoChange"):
                for at, _voice, _element in _found(measure, length, tag):
                    if (bar.index, beat) < (index, at) < limit:
                        limit = (index, at)
        end = self._bar_at(limit[0])
        # a tempo mark stands where a note starts; a bar on, the line stops on
        # the last note or rest that starts by then
        return end, self.common_onset(end, limit[1])

    def tempo_before(self, bar: _Bar, beat: Fraction, back: str) -> str:
        """The tempo "a tempo" (``back`` "last") or "Tempo I" ("first") returns
        to, as MuseScore stores it: quarter notes a second."""
        top = self.targets[0].first
        found: list[str] = []
        for index in range(1, bar.index + 1):
            measure = self.sf.bars(top)[index - 1]
            for at, _voice, element in _found(measure, self.lengths[index - 1], "Tempo"):
                if (index, at) < (bar.index, beat) and element.findtext("tempo"):
                    found.append(element.findtext("tempo") or "")
        if not found:
            raise ScoreFileError("there is no tempo before it to return to; give bpm")
        return found[0] if back == "first" else found[-1]

    def palette_tempo(self) -> dict[str, int]:
        """The file's tempo words made MuseScore's own tempo marks, as the
        palette has them (see :func:`palette_tempo_marks`)."""
        plain = returns = techniques = 0
        for document in [self.sf.main, *self.sf.parts.values()]:
            for element in document.root.iter("Tempo"):
                plain += _palette_style(element)
                returns += _return_kind(element)
            for element in list(document.root.iter("StaffText")):
                kind = technique_of(text_of(element))
                if kind is not None and element.find("swing") is None:
                    _make_technique(element, kind)
                    techniques += document is self.sf.main
        found = []
        for staff, _number in self.targets[0].staves:
            for index, measure in enumerate(self.sf.bars(staff), start=1):
                length = self.lengths[index - 1]
                for voice in measure.findall("voice"):
                    for at, element, _r in walk(voice, length):
                        if element.tag in CARRIERS and element.find("swing") is None:
                            change = tempo_change(text_of(element))
                        elif _is_line_start(element, "TextLine"):
                            # words and dashes in one MusicXML direction
                            change = tempo_change(element.findtext("TextLine/beginText"))
                        else:
                            continue
                        if change is not None:
                            found.append((staff, index, at, voice, element, change))
        # one line for the same words over several staves, the top staff's; the
        # last first, so that each line sees where the next one starts
        lines: dict[tuple[int, str], tuple[Fraction, TempoChange, Any]] = {}
        for staff, index, at, voice, element, change in found:
            if element.tag == "Spanner":
                dashes: tuple[int, Fraction] | None = self._take_line(
                    staff, voice, element, index, at)
            else:
                dashes = self._dashes_from(staff, voice, index, at)
                self.take(element, voice)
            lines.setdefault((index, change.kind), (at, change, dashes))
        for (index, _kind), (at, change, dashes) in sorted(
                lines.items(), key=lambda item: (item[0][0], item[1][0]), reverse=True):
            bar = self._bar_at(index)
            beat = self.common_onset(bar, at)
            if dashes is None:
                end_bar, end_beat = self.tempo_change_end(bar, beat)
            else:
                end_bar = self._bar_at(dashes[0])
                end_beat = self.common_onset(end_bar, dashes[1], later=True)
            self.place("tempo_change", gradual_tempo_change(change), bar, beat,
                       end_bar, end_beat)
        return {"tempo_changes": len(lines), "returns": returns, "unformatted": plain,
                "techniques": techniques}

    def _dashes_from(self, staff: ET.Element, voice: ET.Element,
                     index: int, at: Fraction) -> tuple[int, Fraction] | None:
        """Where the dashed line after tempo-change words ends, taking the line out:
        MusicXML's words and dashes come in as a staff text and a text line."""
        length = self.lengths[index - 1]
        for position, element, _r in walk(voice, length):
            if position == at and _is_line_start(element, "TextLine") \
                    and not element.findtext("TextLine/beginText"):
                return self._take_line(staff, voice, element, index, at)
        return None

    def _take_line(self, staff: ET.Element, voice: ET.Element, element: ET.Element,
                   index: int, at: Fraction) -> tuple[int, Fraction]:
        """A text line taken out of its staff, both its ends; where it ended."""
        where = element.find("next/location")
        measures = int(where.findtext("measures") or 0) if where is not None else 0
        fractions = Fraction(where.findtext("fractions") or 0) if where is not None else 0
        voice.remove(element)
        end_index, end_beat = index + measures, at + fractions
        if 1 <= end_index <= len(self.lengths):
            # every end the line has: MuseScore writes two for a line that
            # ends with the score
            ending = self.sf.bars(staff)[end_index - 1]
            for owner in ending.findall("voice"):
                ends = [item for spot, item, _ in walk(owner, self.lengths[end_index - 1])
                        if item.tag == "Spanner" and item.get("type") == "TextLine"
                        and item.find("prev") is not None and spot == end_beat]
                for item in ends:
                    owner.remove(item)
        while end_index < len(self.lengths) and end_beat >= self.lengths[end_index - 1]:
            end_beat -= self.lengths[end_index - 1]
            end_index += 1
        return end_index, min(end_beat, self.lengths[end_index - 1])

    def drop_spanner(self, start: ET.Element, voice: ET.Element, bar: _Bar,
                     beat: Fraction, kind: str) -> None:
        """A spanner's start, its end, and both ends in every part."""
        where = start.find("next/location")
        measures = int(where.findtext("measures") or 0) if where is not None else 0
        fractions = Fraction(where.findtext("fractions") or 0) if where is not None else 0
        inner = start.find(ELEMENTS[kind])
        eid = inner.findtext("eid") if inner is not None else None
        end_index, end_beat = bar.index + measures, beat + fractions
        for _target, staff in self.staves(kind in SYSTEM_MARKS):
            measure = self.sf.bars(staff)[bar.index - 1]
            for _b, owner, element in _found(measure, bar.length, ELEMENTS[kind]):
                hit = element.find(ELEMENTS[kind])
                if element is start or (hit is not None and eid and
                                        hit.findtext("linkedTo") == eid):
                    owner.remove(element)
            if 1 <= end_index <= len(self.lengths):
                ending = self.sf.bars(staff)[end_index - 1]
                for owner in ending.findall("voice"):
                    for position, element, _r in walk(owner, self.lengths[end_index - 1]):
                        if element.tag == "Spanner" and element.get("type") == ELEMENTS[kind] \
                                and element.find("prev") is not None \
                                and position == end_beat:
                            owner.remove(element)
                            break

    def end_line(self, bar: _Bar, style: str) -> None:
        if style not in END_LINES:
            raise ScoreFileError(f"style is one of {', '.join(END_LINES)}")
        for target in self.targets:
            for staff, _number in target.staves:
                measure = self.sf.bars(staff)[bar.index - 1]
                for old in measure.findall("endRepeat"):
                    measure.remove(old)
                for voice in measure.findall("voice"):
                    for line in _closing_lines(voice):
                        voice.remove(line)
                if style == "end_repeat":
                    repeat = ET.Element("endRepeat")
                    repeat.text = "2"
                    measure.insert(_before_voices(measure), repeat)
                elif END_LINES[style]:
                    first = measure.find("voice")
                    if first is not None:
                        line = ET.SubElement(first, "BarLine")
                        ET.SubElement(line, "subtype").text = END_LINES[style]

    def start_repeat(self, bar: _Bar, on: bool) -> None:
        for target in self.targets:
            for staff, _number in target.staves:
                measure = self.sf.bars(staff)[bar.index - 1]
                for old in measure.findall("startRepeat"):
                    measure.remove(old)
                if on:
                    measure.insert(_before_voices(measure), ET.Element("startRepeat"))

    # one change ---------------------------------------------------------------------
    def apply(self, change: dict) -> dict:
        unknown = sorted(set(change) - KEYS)
        if unknown:
            raise ScoreFileError(
                f"{'the key' if len(unknown) == 1 else 'the keys'} "
                f"{', '.join(repr(key) for key in unknown)} "
                f"{'is' if len(unknown) == 1 else 'are'} not part of a change; "
                f"a change takes {', '.join(sorted(KEYS))}")
        if change.get("mark") == "hairpin" and change.get("value") is not None:
            value = str(change["value"]).strip().casefold()
            change["value"] = HAIRPIN_NAMES.get(value, value)
        if change.get("staff") in (None, ""):
            return self._apply(change)
        # this change names its own staff: the call's staff is the default only
        default = self.info
        self.info = self.sf.staff(str(change["staff"]))
        try:
            return {**self._apply(change), "staff": self.info.name or self.info.staff}
        finally:
            self.info = default

    def _apply(self, change: dict) -> dict:
        action = change.get("action", "add")
        if action not in ACTIONS:
            raise ScoreFileError(f"action is one of {', '.join(ACTIONS)}")
        bar = self.locate(change)
        if action == "bar_line":
            self.end_line(bar, str(change.get("style", "normal")))
            return {"bar": bar.number, "bar_line": change.get("style", "normal")}
        if action == "start_repeat":
            self.start_repeat(bar, bool(change.get("on", True)))
            return {"bar": bar.number, "start_repeat": bool(change.get("on", True))}
        kind = str(change.get("mark", ""))
        if kind not in ELEMENTS:
            raise ScoreFileError(f"mark is one of {', '.join(ELEMENTS)}")
        palette = None
        if action == "add" and kind == "text":
            given = str(change.get("text") or "")
            if tempo_change(given) is not None:
                kind = palette = "tempo_change"
            elif names_a_tempo(given):
                kind = palette = "tempo"
        system = kind in SYSTEM_MARKS
        spanning = kind in SPANNING
        beat = _beat(change.get("beat"))
        if action == "add":
            if spanning:
                beat = self.spanner(change, kind, bar, beat)
            else:
                element = self.made(change, kind, bar)
                technique = technique_of(change.get("text")) if kind == "text" else None
                if technique is not None:
                    _make_technique(element, technique)
                    palette = "technique"
                self.put(element, bar, beat, system)
            done = {"bar": bar.number, "added": kind, "beat": str(beat)}
            if palette:
                what = {"tempo_change": "tempo change", "tempo": "tempo mark",
                        "technique": "playing technique"}[palette]
                done["note"] = (f"'{change.get('text')}' is a {what} of MuseScore's palette "
                                "and is written as one, not as staff text, so it plays")
            return done
        at, voice, element = self.pick(change, bar, kind, system)
        if action == "remove":
            if spanning:
                self.drop_spanner(element, voice, bar, at, kind)
            else:
                self.take(element, voice)
            return {"bar": bar.number, "removed": kind, "was": _words(element)}
        if spanning:
            raise ScoreFileError(f"a {kind} is removed and added again, not {action}d")
        if action == "change":
            words = change.get("new_text", change.get("new_value"))
            if words is not None:
                if kind == "dynamic":
                    if str(words) not in DYNAMICS:
                        raise ScoreFileError(f"'{words}' is not a dynamic MuseScore draws; one "
                                             f"of {', '.join(sorted(DYNAMICS, key=len))}")
                    element.find("subtype").text = str(words)  # type: ignore[union-attr]
                    # the loudness it plays at is the old dynamic's: MuseScore sets
                    # the new one's when there is none
                    for old in element.findall("velocity"):
                        element.remove(old)
                else:
                    holder = element.find("text")
                    if holder is None:
                        holder = ET.SubElement(element, "text")
                    holder.clear()
                    holder.text = str(words)
                    if kind == "text":
                        technique = technique_of(str(words))
                        if technique is not None:
                            _make_technique(element, technique)
                        elif element.tag == "PlayTechAnnotation":
                            element.tag = "StaffText"     # words, no longer a technique
                            for old in element.findall("playTechType"):
                                element.remove(old)
            if kind == "swing" and ({"ratio", "unit"} & change.keys()):
                current, unit = ratio_of(element.find("swing"))  # type: ignore[arg-type]
                ratio, unit = _swing_of({"ratio": current, "unit": unit, **change})
                set_swing(element, ratio, unit)
            if "frame" in change:
                for old in element.findall("frameType"):
                    element.remove(old)
                if change["frame"] not in FRAMES:
                    raise ScoreFileError(f"frame is one of {', '.join(FRAMES)}")
                frame = ET.Element("frameType")
                frame.text = FRAMES[change["frame"]]
                element.insert(1 if len(element) and element[0].tag == "eid" else 0, frame)
            self._relink(element)
            return {"bar": bar.number, "changed": kind, "now": _words(element)}
        # move
        target_bar = self.end_of(change, bar)
        target_beat = _beat(change.get("to_beat"))
        self.take(element, voice)
        for twin in element.findall("linkedTo"):
            element.remove(twin)
        self.put(element, target_bar, target_beat, system)
        return {"bar": bar.number, "moved": kind, "to_bar": target_bar.number,
                "to_beat": str(target_beat)}

    def _relink(self, element: ET.Element) -> None:
        """A changed mark's copies in the parts, made again from it."""
        eid = element.findtext("eid")
        for target in self.targets[1:]:
            for twin in self.sf.linked_copies(target.document, eid):
                for parent in target.document.root.iter():
                    children = list(parent)
                    if twin in children:
                        parent.remove(twin)
                        parent.insert(children.index(twin), _linked(element, eid or ""))
                        break


def _is_line_start(element: ET.Element, kind: str) -> bool:
    return (element.tag == "Spanner" and element.get("type") == kind
            and element.find(kind) is not None)


def gradual_tempo_change(change: TempoChange) -> ET.Element:
    """A tempo change's line, as MuseScore's palette writes it into a file."""
    inner = ET.Element("GradualTempoChange")
    for tag, value in (("tempoChangeType", change.kind), ("beginHookHeight", "1.9"),
                       ("endHookType", "0"), ("endHookHeight", "1.9"),
                       ("beginText", change.words)):
        ET.SubElement(inner, tag).text = value
    ET.SubElement(inner, "beginTextOffset", x="0", y="0")
    ET.SubElement(inner, "continueText").text = f"({change.words})"
    return inner


#: The properties a hand-made tempo text carries that the tempo style decides.
_HAND_MADE = ("bold", "size", "family")


def _palette_style(element: ET.Element) -> int:
    """A tempo text left to the tempo style: its own bold, size and font taken out.

    1 if it had any. Symbols - a metronome mark's note - stay.
    """
    changed = 0
    for tag in _HAND_MADE:
        for old in element.findall(tag):
            element.remove(old)
            changed = 1
    words = element.find("text")
    if words is not None and _unwrap(words, ("b", "font")):
        changed = 1
    return changed


def _unwrap(holder: ET.Element, tags: tuple[str, ...]) -> bool:
    """``holder`` without its ``tags`` elements, their words and contents kept."""
    changed = False
    index = 0
    while index < len(holder):
        child = holder[index]
        if child.tag not in tags:
            changed |= _unwrap(child, tags)
            index += 1
            continue
        changed = True
        inner = list(child)
        before = holder[index - 1] if index else None
        lead = child.text or ""
        if before is None:
            holder.text = (holder.text or "") + lead
        else:
            before.tail = (before.tail or "") + lead
        holder.remove(child)
        for offset, item in enumerate(inner):
            holder.insert(index + offset, item)
        tail = child.tail or ""
        if inner:
            inner[-1].tail = (inner[-1].tail or "") + tail
        elif before is None:
            holder.text = (holder.text or "") + tail
        else:
            before.tail = (before.tail or "") + tail
    return changed


def _return_kind(element: ET.Element) -> int:
    """"a tempo" and "Tempo I" made the palette's kinds of tempo mark: 1 if changed."""
    back = returns_to(text_of(element))
    if back is None or element.findtext("type") == RETURNS[back]:
        return 0
    for old in element.findall("type") + element.findall("followText"):
        element.remove(old)
    at = next((i + 1 for i, child in enumerate(element) if child.tag == "tempo"), 0)
    follow = ET.Element("followText")
    follow.text = "1"
    kind = ET.Element("type")
    kind.text = RETURNS[back]
    element.insert(at, follow)
    element.insert(at + 1, kind)
    return 1


def palette_tempo_marks(path: Any) -> dict[str, int]:
    """Make the tempo words of a ``.mscz`` MuseScore's own tempo marks, in place.

    MuseScore reads a MusicXML "rit." as staff text and a bold "Andante" as a
    tempo text in a bold of its own; its palette has a line for the first and
    the tempo style for the second. So words that name a tempo change become
    the palette's line - from the words to the end of their dashes, or else a
    bar on or to the next tempo mark, whichever is sooner - over the system, once
    however many staves print them; a tempo text loses its own bold, size and
    font; and "a tempo" and "Tempo I" become the palette's kinds. Returns how
    many of each.
    """
    from pathlib import Path

    with ScoreFile.open(Path(path)) as sf:
        showing = _showing_rests(sf)
        done = _Editor(sf, "1", {}).palette_tempo()
        if any(done.values()):
            _drop_stale_rests(showing)
            sf.save_as(Path(path))
    return done


def tempo_words_in(musicxml: Any) -> bool:
    """Whether a MusicXML file has words that :func:`palette_tempo_marks` changes."""
    from .frames import musicxml_directions

    for *_where, direction in musicxml_directions(musicxml):
        tempo = direction.find("sound[@tempo]") is not None
        for words in direction.iter("words"):
            text = "".join(words.itertext())
            if tempo_change(text) is not None or returns_to(text) or technique_of(text):
                return True
            if (tempo or names_a_tempo(text)) and (
                    words.get("font-weight") or words.get("font-size")
                    or words.get("font-family")):
                return True
    return False


def _swing_of(change: dict) -> tuple[int, str]:
    """The ratio and unit a swing change asks for.

    ``ratio`` is a number from 50 (straight) to 80, or "straight"; without
    one, the words decide ("Swing", "Straight 8ths", "Latin"), and a swing
    named by nothing else is the triplet swing, 67.
    """
    feel = swing_of(str(change.get("text") or ""))
    given = change.get("ratio")
    if given is None:
        ratio = feel.ratio if feel is not None else TRIPLET
    elif str(given).strip().lower() == "straight":
        ratio = STRAIGHT
    else:
        ratio = int(given)
        if not STRAIGHT <= ratio <= 80:
            raise ScoreFileError("a swing's ratio is 50 (straight) to 80; 67 is the "
                                 "triplet swing")
    unit = str(change.get("unit") or (feel.unit if feel is not None else "eighth"))
    if unit not in ("eighth", "16th"):
        raise ScoreFileError("a swing's unit is eighth or 16th")
    return ratio, unit


def _closing_lines(voice: ET.Element) -> list[ET.Element]:
    """The bar lines that end a voice: those after its last note or rest."""
    children = list(voice)
    last = max((i for i, c in enumerate(children) if c.tag in _CHORD_RESTS), default=-1)
    return [c for c in children[last + 1:] if c.tag == "BarLine"]


def _before_voices(measure: ET.Element) -> int:
    return next((i for i, c in enumerate(measure) if c.tag == "voice"), len(measure))


def _showing_rests(sf: ScoreFile) -> list[tuple[Any, bytes]]:
    """Each document that holds a multi-bar-rest display cache, as it is now."""
    return [(document, ET.tostring(document.root))
            for document in [sf.main, *sf.parts.values()]
            if any(measure.find("multiMeasureRest") is not None
                   for measure in document.score.iter("Measure"))]


def _drop_stale_rests(before: list[tuple[Any, bytes]]) -> None:
    """The multi-bar-rest cache out of each document a change was made in.

    The cache keeps a copy of the marks at the head of each collapsed rest, and
    MuseScore draws the copy: a dynamic changed or taken away there would still
    show. Dropped, the cache is made again when MuseScore opens the file.
    """
    for document, as_it_was in before:
        if ET.tostring(document.root) != as_it_was:
            ScoreFile.drop_collapsed(document)


def edit_marks(sf: ScoreFile, staff: str, changes: Iterable[dict],
               numbers: dict[str, int | None]) -> EditReport:
    """Make ``changes`` in ``sf``, all of them or none.

    ``numbers`` maps each bar number, as a string the way the musician reads
    it, to the bar's position in the file from 1, or to None for a number
    that more than one bar carries.
    """
    showing = _showing_rests(sf)
    editor = _Editor(sf, staff, numbers)
    problems = []
    given = list(enumerate(changes, start=1))
    # a tempo change that does not say where it ends stops at the next tempo
    # mark, so it goes in after the marks the same call adds
    order = ([item for item in given if not _ends_at_a_tempo_mark(item[1])]
             + [item for item in given if _ends_at_a_tempo_mark(item[1])])
    done: dict[int, dict] = {}
    for index, change in order:
        try:
            done[index] = editor.apply(dict(change))
        except (ScoreFileError, ValueError, KeyError, ZeroDivisionError) as error:
            problems.append({"change": index, **{k: change.get(k) for k in
                                                 ("action", "mark", "bar", "staff")
                                                 if k in change},
                             "problem": str(error).strip("'\"")})
    if problems:
        problems.sort(key=lambda problem: int(problem["change"] or 0))
        raise MarksError(f"nothing was written: {len(problems)} change(s) cannot be made",
                         problems)
    _drop_stale_rests(showing)
    editor.report.changes.extend(done[index] for index, _change in given)
    return editor.report


def _ends_at_a_tempo_mark(change: dict) -> bool:
    """Whether a change adds a tempo change whose end the marks around it decide."""
    if change.get("action", "add") != "add" or \
            {"to_bar", "to_position", "to_beat"} & change.keys():
        return False
    if change.get("mark") == "tempo_change":
        return True
    return change.get("mark") == "text" and tempo_change(str(change.get("text") or "")) is not None


def bar_numbers(converted_musicxml: Any) -> dict[str, int | None]:
    """Each bar number as MuseScore prints it, mapped to the bar's position from 1.

    A number more than one bar carries (numbering that starts again after a
    section) maps to None: such a bar is named by its position instead.
    """
    from .musicxml_import import load_musicxml

    score = load_musicxml(converted_musicxml)
    out: dict[str, int | None] = {}
    if not score.parts:
        return out
    for index, measure in enumerate(score.parts[0].measures, start=1):
        key = str(measure.number)
        out[key] = None if key in out else index
    return out


def edit_score_marks(source: Any, staged: Any, staff: str, changes: Iterable[dict],
                     convert: Any) -> EditReport:
    """Write ``source`` to ``staged`` with ``changes`` made to its marks."""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as scratch:
        read = Path(scratch) / "read.musicxml"
        convert(Path(source), read)
        numbers = bar_numbers(read)
    with ScoreFile.open(Path(source)) as sf:
        report = edit_marks(sf, staff, changes, numbers)
        sf.save_as(Path(staged))
    report.output_path = str(staged)
    return report
