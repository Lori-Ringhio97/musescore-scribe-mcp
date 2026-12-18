"""Give each player of a shared desk a staff of their own.

An orchestral score puts two players on one staff and expects the reader to
know which of them is playing. The engraver has four ways of saying it, and a
page uses all four within a few bars:

* a **chord of two notes** is the pair divided, the upper player on top;
* **two voices** are the pair divided where their rhythms differ;
* a **single note** is both players in unison - the state an ``a2`` restores
  and, at the head of a passage, the state that holds until something says
  otherwise;
* a **word** hands the line to one of them: ``1.`` on a pair of horns, the
  instrument's own name on a mixed desk like trombone-and-tuba. It stays in
  force until a chord, a second voice or an ``a2`` puts both back on the page.

A fifth case is written rather than said: where one player's voice holds
nothing but rests, that player is tacet, whatever the words nearby claim.

One consequence outlives the notes. A slur, a tie or a hairpin joins two
points, and a spanner that runs from a bar written in two voices into a bar
written in chords is given to one player at its first end and to both at its
second. The player who never received the first end must not keep the second:
:func:`prune_spanners` takes it away and says which bar it came from.

This module reads those conventions off the engraved file and writes two
staves. It works on the MuseScore file itself rather than on the score model
for the same reason :mod:`scripts.splice_measures` does: a MuseScore file
carries its own style sheet and MusicXML does not, so a round trip comes back
with the same notes engraved to different measurements and the page breaks in
new places. Slurs, ties, beams, articulations, tuplets and layout breaks are
carried across as they stand. A desk on the top staff holds what belongs to the
whole score as well - rehearsal letters, tempi, repeats, breaks, jumps, the
frames between the bars - and that stays with the upper player's staff, which
takes the desk's place, keeping the ids the extracted parts link to.

Three rules about marks, because they decide where a dynamic ends up:

* a dynamic or expression marked ``currentVoiceOnly`` belongs to its voice and
  goes to that player alone - this is how the engraver writes ``cresc.`` twice
  on one staff, once for each player;
* a bar that prints one dynamic **above** the staff and another **below** has
  written one for each player: above is the upper, below is the lower. A single
  dynamic says nothing by its side, so this is claimed only where both sides
  are used at once;
* anything else speaks for the desk and is given to both, except on a staff
  that has already stopped playing by the time it arrives.

The words themselves are dropped. ``1.`` and ``a2`` are instructions for
reading a shared staff, and once each player has their own they are worse than
redundant: ``1.`` above the second player's part is simply wrong.

What the caller must decide, because the page cannot: which player a word hands
the music to. On two horns ``1.`` means the first; on a desk of trombone and
tuba the word is ``Tuba`` and it means the lower. :class:`Player` carries those
words, so a desk is described once and read anywhere.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

from ..instruments import get_instrument_profile
from .xml_security import secure_fromstring

Side = Literal["upper", "lower", "both"]
Middle = Literal["upper", "lower"]

DURATIONS: dict[str, Fraction] = {
    "breve": Fraction(2),
    "whole": Fraction(1),
    "half": Fraction(1, 2),
    "quarter": Fraction(1, 4),
    "eighth": Fraction(1, 8),
    "16th": Fraction(1, 16),
    "32nd": Fraction(1, 32),
    "64th": Fraction(1, 64),
    "128th": Fraction(1, 128),
}
FILLING_ORDER = ("whole", "half", "quarter", "eighth", "16th", "32nd", "64th")

# These belong to the bar rather than to either player, so both staves get them.
FURNITURE = (
    "BarLine", "TimeSig", "KeySig", "Clef", "LayoutBreak",
    "StaffTypeChange", "Tempo", "Marker", "Jump", "SystemText",
)
MARKS = ("Dynamic", "Expression", "StaffText")
# What belongs to the whole score rather than to one staff. MuseScore keeps it
# on the top staff only, where the parts link to it, so a staff divided or
# copied from the top one must not get a second copy of it.
SYSTEM_TAGS = frozenset({"RehearsalMark", "Tempo", "Marker", "Jump", "SystemText"})
SYSTEM_SPANNERS = frozenset({"Volta", "GradualTempoChange"})
# What a <Measure> holds besides its voices that is the bar's for every staff:
# its id, repeats, breaks, stretch and numbering, and the jumps and markers.
MEASURE_SYSTEM = frozenset({
    "eid", "startRepeat", "endRepeat", "irregular", "breakMultiMeasureRest", "stretch",
    "noOffset", "measureNumberMode", "LayoutBreak", "Jump", "Marker",
})
# The boxes a staff can hold between its bars; MuseScore keeps them on the top staff.
FRAMES = frozenset({"VBox", "HBox", "TBox", "FBox"})
# A grace note is played out of the beat it decorates and takes no time from
# it, so it must not move the cursor: counting it puts every mark after it in
# the bar - and every spanner anchored to one - at the wrong place.
GRACE_TAGS = frozenset({
    "grace4", "grace8", "grace16", "grace32", "grace64",
    "grace4after", "grace8after", "grace16after", "grace32after",
    "appoggiatura", "acciaccatura",
})
TOGETHER_WORDS = ("a2", "a 2", "a due", "a.2")

# MuseScore keeps channel 9 for drums; a pitched part placed there plays back
# as percussion.
DRUM_CHANNEL = 9
CHANNELS_PER_PORT = 16


class DivideError(ValueError):
    """The desk cannot be divided as asked."""


def is_system(element) -> bool:
    """Whether an element of a voice belongs to the whole score, not to its staff."""
    return element.tag in SYSTEM_TAGS or (
        element.tag == "Spanner" and element.get("type") in SYSTEM_SPANNERS)


@dataclass(frozen=True)
class Player:
    """One of the two players sharing a desk.

    ``words`` are the printed instructions that hand this player the music
    alone - ``("1.", "1")`` for a first horn, ``("Tuba",)`` for the tuba of a
    trombone-and-tuba desk. Matching ignores case and surrounding punctuation.

    ``instrument`` names a catalog profile and is only needed where the two
    players are different instruments; left unset, the player keeps the
    instrument the shared desk already had.
    """

    long_name: str
    short_name: str
    instrument: str | None = None
    words: tuple[str, ...] = ()


@dataclass(frozen=True)
class Desk:
    """A shared staff and the two players on it."""

    upper: Player
    lower: Player
    together: tuple[str, ...] = TOGETHER_WORDS
    # Where the page prints a word the file never recorded: bar -> (position,
    # side). Reading it off the page is the caller's job; acting on it is this
    # module's.
    unwritten: Mapping[int, tuple[Fraction, Side]] = field(default_factory=dict)
    # Who takes the notes between the top and the bottom of a chord of three.
    middle: Middle = "upper"

    def side_for(self, word: str) -> Side | None:
        folded = word.strip().strip(".,;:").casefold()
        if not folded:
            return None
        for candidate in self.together:
            if folded == candidate.strip().strip(".,;:").casefold():
                return "both"
        for side, player in (("upper", self.upper), ("lower", self.lower)):
            for candidate in player.words:
                if folded == candidate.strip().strip(".,;:").casefold():
                    return side  # type: ignore[return-value]
        return None


@dataclass
class DivideReport:
    """What the division found and what it did."""

    notes: list[str] = field(default_factory=list)
    upper_alone: list[int] = field(default_factory=list)
    lower_alone: list[int] = field(default_factory=list)
    together: list[int] = field(default_factory=list)
    silent: list[int] = field(default_factory=list)
    # Bars with a chord of three notes or more: one new staff still has two.
    thick: list[int] = field(default_factory=list)
    # The part the new staff was given, and the one it was copied from: the
    # mixer binds its tracks by part id and needs both.
    added_part: str | None = None
    from_part: str | None = None

    def summary(self) -> str:
        return (
            f"{len(self.together)} bars divided, "
            f"{len(self.upper_alone)} upper alone, "
            f"{len(self.lower_alone)} lower alone, "
            f"{len(self.silent)} silent"
        )


# ---------------------------------------------------------------- reading


def is_grace(element) -> bool:
    return any(child.tag in GRACE_TAGS for child in element)


def written_duration(element, measure_length: Fraction, ratio: Fraction) -> Fraction:
    """How far a chord or rest moves the cursor: tuplets scaled, graces free."""
    if element.tag == "Chord" and is_grace(element):
        return Fraction(0)
    kind = element.findtext("durationType")
    if kind == "measure":
        written = element.findtext("duration")
        return Fraction(written) if written else measure_length
    span = DURATIONS.get(kind or "", Fraction(0))
    dots = element.findtext("dots")
    if dots:
        added = span
        for _ in range(int(dots)):
            added /= 2
            span += added
    return span * ratio


def walk(voice: ET.Element, measure_length: Fraction
         ) -> Iterator[tuple[Fraction, ET.Element, Fraction]]:
    """Yield ``(position, element, tuplet ratio)`` through one voice."""
    where = Fraction(0)
    ratio = Fraction(1)
    stack: list[Fraction] = []
    for element in voice:
        yield where, element, ratio
        tag = element.tag
        if tag in ("Chord", "Rest"):
            where += written_duration(element, measure_length, ratio)
        elif tag == "location":
            where += Fraction(element.findtext("fractions") or 0)
        elif tag == "Tuplet":
            stack.append(ratio)
            ratio *= Fraction(
                int(element.findtext("normalNotes") or 1),
                int(element.findtext("actualNotes") or 1),
            )
        elif tag == "endTuplet":
            ratio = stack.pop() if stack else Fraction(1)


def text_of(element) -> str:
    """The words a text element prints, and nothing else.

    MuseScore keeps the wording in a ``<text>`` child and the properties -
    ``<direction>``, ``<italic>``, ``<offset>``, ``<size>``, ``<family>`` - in
    its siblings. Reading every descendant instead turns a ``1.`` written

    .. code-block:: xml

        <StaffText><direction>up</direction><italic>1</italic>
          <offset x="-5.5" y="-3"/><text><i>1.</i></text></StaffText>

    into ``up11.`` - no whitespace separates one child's text from the next -
    and the desk word is then never recognised. The word is copied onto the
    new staff as if it were an ordinary stage direction and, worse, the solo
    it assigns comes out as a unison.
    """
    found = element.find("text")
    source = element if found is None else found
    return " ".join("".join(source.itertext()).split())


def sounds(voice) -> bool:
    return any(child.tag == "Chord" for child in voice)


def has_gap(voice, length: Fraction) -> bool:
    """Whether a voice leaves part of its bar with nothing written, not even a rest."""
    end = Fraction(0)
    for where, element, ratio in walk(voice, length):
        if element.tag == "location" and Fraction(element.findtext("fractions") or 0) > 0:
            return True
        if element.tag in ("Chord", "Rest"):
            end = where + written_duration(element, length, ratio)
    return end < length


def desk_sides(measure, length: Fraction) -> dict[int, Side]:
    """Which player each dynamic belongs to, where the bar says so.

    An engraver writing two dynamics for two players on one staff puts the
    upper player's above the staff and the lower player's below, and MuseScore
    keeps that choice in ``<direction>``. A desk's single dynamic, though, goes
    wherever it fits - below a bass staff as often as above - so a side means
    nothing on its own. It means something only when one bar uses both sides at
    once, at two different moments: that is two dynamics for two players and
    cannot be read any other way.

    Anything the bar does not say this way is left unclaimed, and a mark left
    unclaimed still speaks for the desk.
    """
    marks: list[tuple[Fraction, str, object]] = []
    for voice in measure.findall("voice"):
        for where, element, _ratio in walk(voice, length):
            if element.tag != "Dynamic":
                continue
            facing = element.findtext("direction")
            if facing in ("up", "down"):
                marks.append((where, facing, element))
    if {facing for _w, facing, _e in marks} != {"up", "down"}:
        return {}
    if len({where for where, _f, _e in marks}) < 2:
        return {}
    return {id(element): ("upper" if facing == "up" else "lower")
            for _where, facing, element in marks}


def spanner_nodes(measure, length: Fraction):
    """Yield ``(position, voice, spanner, owner)`` for one bar.

    A hairpin hangs from the voice, a slur from the chord it leaves and a tie
    from the note it leaves; all three are written ``<Spanner>`` and all three
    are placed by where their owner sits in the bar.
    """
    for index, voice in enumerate(measure.findall("voice"), 1):
        for where, element, _ratio in walk(voice, length):
            if element.tag == "Spanner":
                yield where, index, element, voice
            elif element.tag == "Chord":
                for owner in element.iter():
                    for child in list(owner):
                        if child.tag == "Spanner":
                            yield where, index, child, owner


@dataclass
class _Endpoint:
    """One end of one spanner, and where it says the other end is."""

    kind: str
    voice: int
    here: tuple[int, Fraction]
    there: tuple[int, Fraction]
    role: Literal["start", "end"]
    spanner: ET.Element
    owner: ET.Element
    step: ET.Element


def endpoints(staff) -> list[_Endpoint]:
    """Every spanner end on a staff, with the bar and beat it points at."""
    found: list[_Endpoint] = []
    length = Fraction(1)
    for number, measure in enumerate(staff.findall("Measure"), 1):
        signature = measure.find(".//TimeSig")
        if signature is not None:
            length = Fraction(
                int(signature.findtext("sigN") or 4),
                int(signature.findtext("sigD") or 4),
            )
        for where, voice, spanner, owner in spanner_nodes(measure, length):
            for side, role in (("next", "start"), ("prev", "end")):
                step = spanner.find(side)
                if step is None:
                    continue
                place = step.find("location")
                bars, beats = 0, Fraction(0)
                if place is not None:
                    bars = int(place.findtext("measures") or 0)
                    beats = Fraction(place.findtext("fractions") or 0)
                found.append(_Endpoint(
                    kind=spanner.get("type") or "?",
                    voice=voice,
                    here=(number, where),
                    there=(number + bars, where + beats),
                    role=role,  # type: ignore[arg-type]
                    spanner=spanner, owner=owner, step=step,
                ))
    return found


def prune_spanners(staff, who: str) -> list[str]:
    """Drop every spanner end whose other end went to the other player.

    A slur, a tie or a hairpin is drawn between two points, and dividing a desk
    can leave a staff holding only one of them. It happens wherever a spanner
    crosses between a bar written in two voices and a bar written in chords:
    the two-voice bar gives its end to one player, the chord bar gives its end
    to both, and the player who never had the first end is left with the
    second. Half a spanner is not a shorter spanner - it is a file MuseScore
    has to guess at.

    So a spanner is kept only where both of its ends are, and each one dropped
    is reported. Losing a crescendo is a decision about the music, not a
    detail, and the caller is told which bar to look at.
    """
    records = endpoints(staff)
    waiting: dict[tuple, list[_Endpoint]] = {}
    for record in records:
        if record.role == "end":
            waiting.setdefault((record.kind, record.voice, record.here, record.there), []).append(record)
    paired: set[int] = set()
    for record in records:
        if record.role != "start":
            continue
        bucket = waiting.get((record.kind, record.voice, record.there, record.here))
        if bucket:
            paired.add(id(record))
            paired.add(id(bucket.pop()))
    notes: list[str] = []
    for record in records:
        if id(record) in paired:
            continue
        bar, _beat = record.here
        notes.append(
            f"b{bar}: {who} keeps no {record.kind.lower()} - its "
            f"{'end' if record.role == 'start' else 'start'} is on the other staff"
        )
        record.spanner.remove(record.step)
        if record.spanner.find("next") is None and record.spanner.find("prev") is None:
            if record.spanner in list(record.owner):
                record.owner.remove(record.spanner)
    return notes


# ---------------------------------------------------------------- writing


def rest_run(length: Fraction) -> list[ET.Element]:
    """Rests that fill ``length``, longest first."""
    out: list[ET.Element] = []
    left = length
    for name in FILLING_ORDER:
        span = DURATIONS[name]
        dotted = span + span / 2
        while left >= dotted:
            rest = ET.Element("Rest")
            ET.SubElement(rest, "dots").text = "1"
            ET.SubElement(rest, "durationType").text = name
            out.append(rest)
            left -= dotted
        while left >= span:
            rest = ET.Element("Rest")
            ET.SubElement(rest, "durationType").text = name
            out.append(rest)
            left -= span
    if left:
        raise DivideError(f"cannot fill {length} with plain rests")
    return out


def borrowed(donor, start: Fraction, end: Fraction, length: Fraction
             ) -> list[ET.Element] | None:
    """Copies of the chords and rests that fill ``[start, end)`` of a voice.

    None unless they fill it exactly: a note across either edge, or a tuplet,
    cannot be cut, and a whole-bar rest is no stretch of a bar.
    """
    out: list[ET.Element] = []
    covered = start
    for where, element, ratio in walk(donor, length):
        if element.tag not in ("Chord", "Rest"):
            continue
        span = written_duration(element, length, ratio)
        if span == 0:
            if start <= where < end:
                out.append(copy.deepcopy(element))  # a grace note before its chord
            continue
        if where + span <= start or where >= end:
            continue
        if where != covered or where + span > end or ratio != 1 \
                or element.findtext("durationType") == "measure":
            return None
        out.append(copy.deepcopy(element))
        covered = where + span
    return out if covered == end and out else None


def measure_rest(length: Fraction) -> ET.Element:
    rest = ET.Element("Rest")
    ET.SubElement(rest, "durationType").text = "measure"
    ET.SubElement(rest, "duration").text = f"{length.numerator}/{length.denominator}"
    return rest


def chord_to_rest(chord: ET.Element) -> ET.Element:
    """The same slot, silent: duration only, no slur, tie or accent."""
    rest = ET.Element("Rest")
    for tag in ("dots", "durationType"):
        found = chord.find(tag)
        if found is not None:
            rest.append(copy.deepcopy(found))
    return rest


def share_chord(chord, *, top: bool, middle: Middle) -> None:
    """Leave one player's notes of a chord in it.

    The top note is the upper player's and the bottom one the lower player's.
    A desk of three writes chords of three, and the notes between belong to
    one of the two staves being made: ``middle`` says which. They are never
    dropped - a chord that loses a note looks right on both new staves.
    """
    notes = chord.findall("Note")
    if len(notes) < 2:
        return
    ordered = sorted(notes, key=lambda note: int(note.findtext("pitch") or 0))
    cut = len(ordered) - 1 if middle == "lower" else 1
    for note in ordered[:cut] if top else ordered[cut:]:
        chord.remove(note)


def strip_eids(element):
    """Drop element ids so a copied staff cannot collide with its original."""
    for parent in element.iter():
        for child in list(parent):
            if child.tag == "eid":
                parent.remove(child)
    return element


def strip_own_eids(staff) -> None:
    """Drop the ids of a rewritten staff's own music, keeping those the parts link to.

    The score's marks - rehearsal letters, tempi, jumps, frames, the bars
    themselves - keep their ids on the staff that holds them, so every part
    that shows them still finds them. The notes, rests and the marks of the
    staff itself lose theirs, as on any copy.
    """
    for child in staff:
        if child.tag in FRAMES:
            continue
        if child.tag != "Measure":
            strip_eids(child)
            continue
        for item in child:
            if item.tag != "voice":
                continue                    # the bar's own, kept with the bar
            for element in item:
                if not is_system(element):
                    strip_eids(element)


def dress(measure, original, *, top: bool) -> None:
    """Give a rewritten bar what the original holds besides its voices.

    Both new staves get the bar's attributes (a pickup's length) and what
    belongs to the staff - spacers, visibility, a change of staff type. What
    belongs to the whole score - the bar's id, repeats, breaks, jumps - goes
    to the upper staff alone (``top``), which takes the original's place.
    """
    for name, value in original.attrib.items():
        measure.set(name, value)
    voices = [index for index, child in enumerate(original) if child.tag == "voice"]
    first = voices[0] if voices else len(original)
    before: list[ET.Element] = []
    after: list[ET.Element] = []
    for index, child in enumerate(original):
        if child.tag == "voice" or (child.tag in MEASURE_SYSTEM and not top):
            continue
        (before if index < first else after).append(copy.deepcopy(child))
    for offset, child in enumerate(before):
        measure.insert(offset, child)
    for child in after:
        measure.append(child)


def indent(element, level: int = 0) -> None:
    pad = "\n" + "  " * level
    if len(element):
        if not (element.text or "").strip():
            element.text = pad + "  "
        for child in element:
            indent(child, level + 1)
        if not (element[-1].tail or "").strip():
            element[-1].tail = pad + "  "
    if level and not (element.tail or "").strip():
        element.tail = pad


# ---------------------------------------------------------------- dividing


class Divider:
    """Read one shared staff and build the two that replace it."""

    def __init__(self, staff, desk: Desk):
        self.staff = staff
        self.measures = list(staff.findall("Measure"))
        self.desk = desk
        self.report = DivideReport()

    def run(self) -> tuple[ET.Element, ET.Element]:
        upper = ET.Element("Staff")
        lower = ET.Element("Staff")
        side: Side = "both"
        length = Fraction(1)
        number = 0
        for measure in self.staff:
            if measure.tag != "Measure":
                # a frame between the bars is the score's, kept where it was
                upper.append(copy.deepcopy(measure))
                if measure.tag not in FRAMES:
                    lower.append(copy.deepcopy(measure))
                continue
            number += 1
            signature = measure.find(".//TimeSig")
            if signature is not None:
                length = Fraction(
                    int(signature.findtext("sigN") or 4),
                    int(signature.findtext("sigD") or 4),
                )
            written = measure.get("len")
            this = Fraction(written) if written else length
            first, second, side = self.divide_measure(measure, number, side, this)
            dress(first, measure, top=True)
            dress(second, measure, top=False)
            upper.append(first)
            lower.append(second)
            self.record(number, first, second)
        for staff, player in ((upper, self.desk.upper), (lower, self.desk.lower)):
            self.report.notes.extend(prune_spanners(staff, player.long_name))
        return upper, lower

    def record(self, number: int, first, second) -> None:
        high = any(m.find(".//Chord") is not None for m in [first])
        low = any(m.find(".//Chord") is not None for m in [second])
        if high and low:
            self.report.together.append(number)
        elif high:
            self.report.upper_alone.append(number)
        elif low:
            self.report.lower_alone.append(number)
        else:
            self.report.silent.append(number)

    def divide_measure(self, measure, number: int, side: Side, length: Fraction):
        voices = measure.findall("voice")
        sides = desk_sides(measure, length)
        if len(voices) > 1:
            return self.divide_by_voice(measure, number, length, sides)
        return self.divide_by_chord(measure, number, side, length, sides)

    # -- two voices ------------------------------------------------------
    def divide_by_voice(self, measure, number: int, length: Fraction,
                       sides: Mapping[int, Side] | None = None):
        voices = measure.findall("voice")
        sides = sides or {}
        if len(voices) > 2:
            self.report.notes.append(
                f"b{number}: {len(voices)} voices on the desk, only the first two divided"
            )
        top, bottom = voices[0], voices[1]
        first = self.single_voice_measure(top, None, length, sides, "upper", number)
        second = self.single_voice_measure(bottom, top, length, sides, "lower", number)
        if not sounds(top):
            self.report.notes.append(f"b{number}: upper tacet, written as rests in voice 1")
        if not sounds(bottom) and not has_gap(bottom, length):
            self.report.notes.append(f"b{number}: lower tacet, written as rests in voice 2")
        # Both players are visibly on the page here, so any earlier word has
        # done its work. A word printed *in* this bar is a different matter: it
        # is how the engraver marks one player's entry while the other is still
        # finishing, and it governs the bars that follow.
        side: Side = "both"
        for word in self.words_in(measure, length):
            side = word
        unwritten = self.desk.unwritten.get(number)
        if unwritten is not None:
            side = unwritten[1]
        return first, second, side

    def words_in(self, measure, length: Fraction) -> list[Side]:
        """Every desk word in the bar, in the order they are reached."""
        found: list[tuple[Fraction, Side]] = []
        for voice in measure.findall("voice"):
            for where, element, _ratio in walk(voice, length):
                if not self.is_desk_word(element):
                    continue
                side = self.desk.side_for(text_of(element).split()[-1])
                if side is not None:
                    found.append((where, side))
        return [side for _where, side in sorted(found, key=lambda item: item[0])]

    def single_voice_measure(self, voice, donor, length: Fraction,
                             sides: Mapping[int, Side] | None = None,
                             mine: Side = "both",
                             number: int | None = None) -> ET.Element:
        out = ET.Element("Measure")
        body = ET.SubElement(out, "voice")
        if not sounds(voice) and not (donor is not None and has_gap(voice, length)):
            for source in (donor, voice):
                if source is None:
                    continue
                for element in source:
                    if element.tag in FURNITURE and not (donor is not None
                                                         and is_system(element)):
                        body.append(copy.deepcopy(element))
            body.append(measure_rest(length))
            return out
        if donor is not None:
            for element in donor:
                if element.tag in FURNITURE and not is_system(element):
                    body.append(copy.deepcopy(element))
        # Where the second voice has nothing at all - no note and no rest, a
        # <location> skip or an early end - the page shows one line there, and
        # one line on a shared staff is played by both: the stretch is taken
        # from the first voice. A rest the voice does have keeps its player
        # silent. Where the first voice cannot fill the stretch exactly (a
        # tuplet across its edge, a whole-bar rest) it is written as rests,
        # since alone on a staff a skip has to be.
        where = Fraction(0)
        ratio = Fraction(1)
        stack: list[Fraction] = []
        for element in voice:
            tag = element.tag
            if tag == "location":
                skip = Fraction(element.findtext("fractions") or 0)
                try:
                    if skip <= 0 or ratio != 1:
                        raise DivideError("not a stretch of the bar")
                    body.extend(self.fill(donor, where, where + skip, length, number))
                except DivideError:
                    body.append(copy.deepcopy(element))
                where += skip
                continue
            if tag in ("Chord", "Rest"):
                where += written_duration(element, length, ratio)
            elif tag == "Tuplet":
                stack.append(ratio)
                ratio *= Fraction(int(element.findtext("normalNotes") or 1),
                                  int(element.findtext("actualNotes") or 1))
            elif tag == "endTuplet":
                ratio = stack.pop() if stack else Fraction(1)
            if self.is_desk_word(element):
                continue
            if (sides or {}).get(id(element), mine) != mine:
                continue  # the bar printed this one on the other player's side
            body.append(copy.deepcopy(element))
        if donor is not None and where < length:
            shared = borrowed(donor, where, length, length)
            if shared:
                body.extend(shared)
                self.report.notes.append(
                    f"b{number}: voice 2 ends at {where}; the rest of the bar is "
                    "the one line both play")
        if donor is not None:
            self.share_marks(donor, body, voice, length, sides or {}, mine)
        return out

    def fill(self, donor, start: Fraction, end: Fraction, length: Fraction,
             number: int | None) -> list[ET.Element]:
        """What a stretch with nothing written in this voice is played as."""
        shared = borrowed(donor, start, end, length) if donor is not None else None
        if shared:
            self.report.notes.append(
                f"b{number}: voice 2 empty from {start} to {end}; "
                "the one line there is played by both")
            return shared
        return rest_run(end - start)

    def share_marks(self, donor, body, voice, length: Fraction,
                    sides: Mapping[int, Side] | None = None,
                    mine: Side = "both") -> None:
        """A mark not tied to one voice speaks for both players."""
        playing = [where for where, el, _ in walk(voice, length) if el.tag == "Chord"]
        if not playing:
            return
        last = max(playing)
        for where, element, _ratio in walk(donor, length):
            if element.tag not in MARKS:
                continue
            if element.findtext("voiceAssignment") == "currentVoiceOnly":
                continue
            if self.is_desk_word(element):
                continue
            if (sides or {}).get(id(element), mine) != mine:
                continue  # printed on the other player's side of the staff
            if where > last:
                continue  # this player has already finished the bar
            self.insert_at(body, copy.deepcopy(element), where, length)

    @staticmethod
    def insert_at(body, mark, where: Fraction, length: Fraction) -> None:
        seen = Fraction(0)
        ratio = Fraction(1)
        stack: list[Fraction] = []
        for index, element in enumerate(body):
            if seen >= where:
                body.insert(index, mark)
                return
            tag = element.tag
            if tag in ("Chord", "Rest"):
                seen += written_duration(element, length, ratio)
            elif tag == "location":
                seen += Fraction(element.findtext("fractions") or 0)
            elif tag == "Tuplet":
                stack.append(ratio)
                ratio *= Fraction(
                    int(element.findtext("normalNotes") or 1),
                    int(element.findtext("actualNotes") or 1),
                )
            elif tag == "endTuplet":
                ratio = stack.pop() if stack else Fraction(1)
        body.append(mark)

    # -- one voice -------------------------------------------------------
    def divide_by_chord(self, measure, number: int, side: Side, length: Fraction,
                       sides: Mapping[int, Side] | None = None):
        voice = measure.find("voice")
        sides = sides or {}
        first = ET.Element("Measure")
        second = ET.Element("Measure")
        top = ET.SubElement(first, "voice")
        bottom = ET.SubElement(second, "voice")
        unwritten = self.desk.unwritten.get(number)
        for where, element, _ratio in walk(voice, length):
            if unwritten is not None and where >= unwritten[0]:
                side = unwritten[1]
            if self.is_desk_word(element):
                found = self.desk.side_for(text_of(element).split()[-1])
                if found is not None:
                    side = found
                continue  # the instruction itself is dropped
            if element.tag != "Chord":
                place = sides.get(id(element))
                if place != "lower" or is_system(element):
                    top.append(copy.deepcopy(element))
                if place != "upper" and not is_system(element):
                    bottom.append(copy.deepcopy(element))
                continue
            notes = element.findall("Note")
            if len(notes) >= 2:
                high = copy.deepcopy(element)
                low = copy.deepcopy(element)
                share_chord(high, top=True, middle=self.desk.middle)
                share_chord(low, top=False, middle=self.desk.middle)
                if len(notes) > 2 and number not in self.report.thick:
                    self.report.thick.append(number)
                top.append(high)
                bottom.append(low)
                side = "both"  # both are visibly playing
            elif side == "upper":
                top.append(copy.deepcopy(element))
                bottom.append(chord_to_rest(element))
            elif side == "lower":
                top.append(chord_to_rest(element))
                bottom.append(copy.deepcopy(element))
            else:
                top.append(copy.deepcopy(element))
                bottom.append(copy.deepcopy(element))
        played = voice.find("Chord") is not None
        if played:
            if first.find(".//Chord") is None:
                first = self.tacet_measure(voice, length)
            if second.find(".//Chord") is None:
                second = self.tacet_measure(voice, length, top=False)
        return first, second, side

    @staticmethod
    def tacet_measure(voice, length: Fraction, *, top: bool = True) -> ET.Element:
        out = ET.Element("Measure")
        body = ET.SubElement(out, "voice")
        for element in voice:
            if element.tag in FURNITURE and (top or not is_system(element)):
                body.append(copy.deepcopy(element))
        body.append(measure_rest(length))
        return out

    def is_desk_word(self, element) -> bool:
        if element.tag not in ("StaffText", "Expression"):
            return False
        words = text_of(element).split()
        return bool(words) and self.desk.side_for(words[-1]) is not None


# ---------------------------------------------------------------- the file


def used_channels(score) -> set[tuple[int, int]]:
    taken: set[tuple[int, int]] = set()
    for part in score.findall("Part"):
        instrument = part.find("Instrument")
        if instrument is None:
            continue
        for channel in instrument.findall("Channel"):
            taken.add((
                int(channel.findtext("midiPort") or 0),
                int(channel.findtext("midiChannel") or 0),
            ))
    return taken


def claim_channel(taken: set[tuple[int, int]]) -> tuple[int, int]:
    port = 0
    while True:
        for channel in range(CHANNELS_PER_PORT):
            if channel == DRUM_CHANNEL:
                continue
            if (port, channel) not in taken:
                taken.add((port, channel))
                return port, channel
        port += 1


def dress_part(part, player: Player, *, keep_bracket: bool,
               barline_span: int | None, part_id: str, taken: set[tuple[int, int]]) -> None:
    """Rename a copied part, re-point its instrument and free its channels."""
    part.set("id", part_id)
    track = part.find("trackName")
    if track is not None:
        track.text = player.long_name
    instrument = part.find("Instrument")
    if instrument is None:
        raise DivideError("the desk's part has no instrument")
    # an instrument imported without an abbreviation has no <shortName>
    for at, (tag, words) in enumerate((("longName", player.long_name),
                                       ("shortName", player.short_name))):
        found = instrument.find(tag)
        if found is None:
            found = ET.Element(tag)
            instrument.insert(at, found)
        found.text = words
    if player.instrument is not None:
        apply_instrument(instrument, player.instrument)
    for channel in instrument.findall("Channel"):
        port, number = claim_channel(taken)
        for tag, value in (("midiPort", port), ("midiChannel", number)):
            found = channel.find(tag)
            if found is None:
                found = ET.SubElement(channel, tag)
            found.text = str(value)

    staff = part.find("Staff")
    if not keep_bracket:
        for bracket in staff.findall("bracket"):
            staff.remove(bracket)
    existing = staff.find("barLineSpan")
    if barline_span is None:
        if existing is not None:
            staff.remove(existing)
    else:
        if existing is None:
            existing = ET.SubElement(staff, "barLineSpan")
        existing.text = str(barline_span)


def apply_instrument(instrument, profile_id: str) -> None:
    """Point a copied instrument block at a different catalog instrument."""
    try:
        profile = get_instrument_profile(profile_id)
    except KeyError as error:
        raise DivideError(f"no instrument {profile_id!r} in the catalog; "
                          "search_instruments lists them") from error
    instrument.set("id", profile.musescore_instrument_id)
    # MuseScore compares these against Note.pitch, which is always the sounding
    # pitch, so the sounding range is what belongs here - not the written one,
    # which differs on every transposing instrument.
    settings: list[tuple[str, object]] = [("trackName", profile.name),
                                          ("instrumentId", profile.instrument_sound)]
    for (low, high), span in ((("minPitchP", "maxPitchP"), profile.absolute_sounding_pitch_range),
                              (("minPitchA", "maxPitchA"), profile.sounding_pitch_range)):
        if span is not None:
            settings += [(low, span.minimum), (high, span.maximum)]
    for tag, value in settings:
        found = instrument.find(tag)
        if found is None:
            found = ET.SubElement(instrument, tag)
        found.text = str(value)
    clef = instrument.find("clef")
    if profile.clefs:
        if clef is None:
            clef = ET.SubElement(instrument, "clef")
        clef.text = profile.clefs[0].sign
    elif clef is not None:
        instrument.remove(clef)
    for tag, value in (
        ("transposeDiatonic", profile.transpose.diatonic),
        ("transposeChromatic", profile.transpose.chromatic),
    ):
        found = instrument.find(tag)
        if value:
            if found is None:
                found = ET.SubElement(instrument, tag)
            found.text = str(value)
        elif found is not None:
            instrument.remove(found)
    # Playing styles belong to the instrument that had them.
    for tag in ("glissandoStyle", "singleNoteDynamics"):
        found = instrument.find(tag)
        if found is not None:
            instrument.remove(found)
    channels = instrument.findall("Channel")
    for spare in channels[1:]:
        instrument.remove(spare)
    if channels and profile.playback.midi_program is not None:
        program = channels[0].find("program")
        if program is None:
            program = ET.SubElement(channels[0], "program")
        program.set("value", str(profile.playback.midi_program - 1))
        channels[0].set("name", "normal")


def widen_brackets(parts: list, seat: int) -> None:
    """A bracket that reached across the divided staff now reaches one further.

    Brackets are written on the part they start at and counted in staves, so
    adding a staff inside one silently shortens it: the brace that held the
    brass together stops one staff early and the new player falls outside it.
    """
    for index, part in enumerate(parts):
        staff = part.find("Staff")
        if staff is None:
            continue
        for bracket in staff.findall("bracket"):
            span = int(bracket.get("span") or 1)
            if index <= seat < index + span:
                bracket.set("span", str(span + 1))


def divide_staff(tree, *, staff_id: str, desk: Desk) -> DivideReport:
    """Replace one staff of a parsed score with the two players on it."""
    score = tree.getroot().find("Score")
    if score is None:
        raise DivideError("not a MuseScore score")
    staves = [item for item in score.findall("Staff") if item.get("id")]
    order = [item.get("id") for item in staves]
    if staff_id not in order:
        raise DivideError(f"no staff {staff_id}: the score has {', '.join(order)}")
    seat = order.index(staff_id)
    body = staves[seat]

    # A file saved with multi-bar rests shown holds each collapsed rest as one
    # more <Measure>. Counted as a bar it shifts every bar number after it,
    # the bars of ``alone`` and of the report among them. It is a display cache
    # that MuseScore rebuilds; whatever was set on the rest as a whole is moved
    # to the real bars first. Imported here: mscore_file imports this module.
    from types import SimpleNamespace

    from .mscore_file import ScoreFile
    collapsed = ScoreFile.drop_collapsed(SimpleNamespace(score=score))  # type: ignore[arg-type]

    divider = Divider(body, desk)
    if collapsed:
        divider.report.notes.append(
            f"{collapsed} collapsed multi-bar rests left for MuseScore to rebuild")
    upper, lower = divider.run()

    parts = score.findall("Part")
    if len(parts) != len(staves):
        raise DivideError("this score has a part spanning several staves; divide it by hand")
    part = parts[seat]
    old_id = part.get("id") or str(seat + 1)
    new_id = str(max(int(item.get("id") or 0) for item in parts) + 1)
    taken = used_channels(score)
    # The upper player keeps the desk's own channels: the mixer binds a track
    # to a part id, so moving them would hand every instrument its neighbour's
    # sound.
    for channel in part.find("Instrument").findall("Channel"):
        taken.discard((
            int(channel.findtext("midiPort") or 0),
            int(channel.findtext("midiChannel") or 0),
        ))
    widen_brackets(parts, seat)
    # The desk's own barline reach belongs to the lower player, who is now the
    # last staff of the pair; the upper one joins to its partner.
    reach = part.find("Staff").findtext("barLineSpan")
    upper_part = strip_eids(copy.deepcopy(part))
    lower_part = strip_eids(copy.deepcopy(part))
    dress_part(upper_part, desk.upper, keep_bracket=True,
               barline_span=1, part_id=old_id, taken=taken)
    dress_part(lower_part, desk.lower, keep_bracket=False,
               barline_span=int(reach) if reach else None, part_id=new_id, taken=taken)

    at = list(score).index(part)
    score.remove(part)
    score.insert(at, upper_part)
    score.insert(at + 1, lower_part)

    upper.set("id", staff_id)
    lower.set("id", str(int(staff_id) + 1))
    strip_own_eids(upper)
    strip_eids(lower)
    spot = list(score).index(body)
    score.remove(body)
    score.insert(spot, upper)
    score.insert(spot + 1, lower)
    for later in [item for item in score.findall("Staff") if item.get("id")]:
        if later is upper or later is lower:
            continue
        number = int(later.get("id") or 0)
        if number > int(staff_id):
            later.set("id", str(number + 1))
    # The staves that repeat the system marks (MuseScore 4.4's "system object
    # staves") are named by staff number: follow them to theirs.
    for instance in score.findall("SystemObjects/Instance"):
        named = instance.get("staffId") or ""
        if named.isdigit() and int(named) > int(staff_id):
            instance.set("staffId", str(int(named) + 1))

    divider.report.added_part = new_id
    divider.report.from_part = old_id
    divider.report.notes.append(f"part {new_id} added after part {old_id}")
    return divider.report


def main_score(room: Path, names: list[str], source: Path) -> Path:
    """The score's own ``.mscx``: the one at the top of the archive.

    A ``.mscz`` whose parts have been made also holds one ``.mscx`` per part
    under ``Excerpts/``; those are the parts, not the score.
    """
    mains = [room / name for name in names if name.endswith(".mscx") and "/" not in name]
    if len(mains) != 1:
        raise DivideError(f"expected one score inside {source.name}, found {len(mains)}")
    return mains[0]


def _desk_links(tree: ET.ElementTree, staff_id: str) -> set[str]:
    """The ids a part made from this staff links its own staff to."""
    root = tree.getroot()
    score = root.find("Score") if root is not None else None
    if score is None:
        return set()
    staves = [item for item in score.findall("Staff") if item.get("id")]
    parts = score.findall("Part")
    order = [item.get("id") for item in staves]
    if staff_id not in order or len(parts) != len(staves):
        return set()
    part = parts[order.index(staff_id)]
    return {text for text in (item.findtext("eid") for item in part.findall("Staff"))
            if text}


def _parts_of_the_desk(room: Path, names: list[str], links: set[str]) -> set[str]:
    """The ``Excerpts/`` folders whose part was made from the divided staff."""
    folders: set[str] = set()
    for name in names:
        if not (name.startswith("Excerpts/") and name.endswith(".mscx")):
            continue
        root = secure_fromstring((room / name).read_bytes())
        linked = {item.text for item in root.iter("linkedTo") if item.text}
        if linked & links:
            folders.add(name.split("/")[1])
    return folders


def _drop_from_container(room: Path, folders: set[str]) -> None:
    container = room / "META-INF" / "container.xml"
    if not container.exists():
        return
    root = secure_fromstring(container.read_bytes())
    tree = ET.ElementTree(root)
    for rootfiles in root.iter("rootfiles"):
        for item in list(rootfiles):
            path = item.get("full-path") or ""
            if path.startswith("Excerpts/") and path.split("/")[1] in folders:
                rootfiles.remove(item)
    tree.write(container, encoding="UTF-8", xml_declaration=True)


def divide_desk(source: Path, target: Path, *, staff_id: str, desk: Desk) -> DivideReport:
    """Divide one desk of a ``.mscz`` and write a new ``.mscz``.

    A part already made from the divided staff is left out of the new file:
    it shows the two players on one staff, linked to notes that are now on
    two. ``export_score_parts`` builds the two players' parts from the result.
    Every other part is kept as it is.
    """
    with tempfile.TemporaryDirectory() as scratch:
        room = Path(scratch)
        try:
            with zipfile.ZipFile(source) as archive:
                names = archive.namelist()
                archive.extractall(room)
        except zipfile.BadZipFile as error:
            raise DivideError(f"{source.name} is not a readable MuseScore file "
                              f"({error})") from error
        mscx = main_score(room, names, source)
        tree = ET.ElementTree(secure_fromstring(mscx.read_bytes()))
        stale = _parts_of_the_desk(room, names, _desk_links(tree, staff_id))
        report = divide_staff(tree, staff_id=staff_id, desk=desk)
        indent(tree.getroot())
        tree.write(mscx, encoding="UTF-8", xml_declaration=True)

        mixer = room / "audiosettings.json"
        if mixer.exists():
            carry_mixer_track(mixer, report)

        if stale:
            names = [name for name in names
                     if not (name.startswith("Excerpts/") and name.split("/")[1] in stale)]
            _drop_from_container(room, stale)
            report.notes.append(
                "left out the part already made from this staff "
                f"({', '.join(sorted(stale))}): it showed both players on one "
                "staff; export_score_parts builds one part per player")

        write_archive(room, names, target)
    return report


def write_archive(room: Path, names: list[str], target: Path) -> None:
    """Zip the files ``names`` of ``room`` into ``target``, replacing it whole.

    The archive is written beside the target and moved into place, so a
    failure on the way leaves whatever was there before untouched.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, staged = tempfile.mkstemp(prefix=f".{target.stem}-", suffix=".partial",
                                      dir=target.parent)
    os.close(handle)
    try:
        with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as out:
            for name in names:
                path = room / name
                if path.is_file():
                    out.write(path, name)
        os.replace(staged, target)
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise


def carry_mixer_track(mixer: Path, report: DivideReport) -> None:
    """Give the new part the sound the desk already had."""
    new_id, old_id = report.added_part, report.from_part
    if new_id is None or old_id is None:
        return
    data = json.loads(mixer.read_text(encoding="utf-8"))
    tracks = data.get("tracks") or []
    source = next((item for item in tracks if str(item.get("partId")) == old_id), None)
    if source is None:
        return
    clone = copy.deepcopy(source)
    clone["partId"] = new_id
    tracks.append(clone)
    mixer.write_text(json.dumps(data, indent=4))
    report.notes.append(f"mixer: track for part {new_id} copied from part {old_id}")


__all__ = [
    "Desk",
    "DivideError",
    "DivideReport",
    "Divider",
    "Player",
    "Side",
    "borrowed",
    "desk_sides",
    "divide_desk",
    "divide_staff",
    "endpoints",
    "is_grace",
    "main_score",
    "prune_spanners",
    "spanner_nodes",
    "walk",
    "widen_brackets",
    "written_duration",
]
