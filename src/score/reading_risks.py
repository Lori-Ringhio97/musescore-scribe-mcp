"""Where a transcription read by eye is likeliest to be wrong: the notes to read again.

A transcriber who reads a page by eye makes the same few mistakes again and
again, and comparing transcriptions with the versions a musician corrected
shows which. This module turns them into suspects: places in a finished
``.mscz`` worth looking at again on the page, each with why. It does not
decide that a note is wrong - most suspects are right - it says which notes
to re-read, likeliest first, so that a proof-reading pass covers a few notes
instead of all of them.

Two kinds of evidence are kept apart:

* **page** - the plugin's head reader measured the page and puts the head on
  another step than the file has. It is a disagreement with the page, but the
  reader can be wrong as well, and on a page written by hand it often is.
* **rule** - nothing was measured; the note has the shape of a known mistake.

:data:`KINDS` lists the kinds in the order they are reported: how often a
suspect of each kind turned out to be a real error, on transcriptions a
musician corrected (``docs/TRANSCRIBING.md`` says how this was measured). The
order is advisory: it was measured on a small number of parts, and a hand or a
kind of score can change it.

``repeat_on_page``
    The page and the file disagree about a repeat (with the page only). A
    copyist may draw a repeat with no dots, as a bar line whose ends bend away
    from the staff towards the music that repeats; read as a pencil bracket it
    is lost, and nothing in the file shows a repeat is missing. The page's
    repeat signs (``omr.repeats``) are placed at the file's bars and paired
    with its repeats; a sure sign left over is a suspect.
``double_bar_in_a_phrase``
    A double bar line the music runs through, followed straight by a note,
    with nothing a section starts with after it. On a page written by hand
    the two strokes of a sharp right after a bar line look like a double bar,
    so the note after it has usually lost its sharp - often a leading tone.
``sharp_on_a_sharp_note``
    A sharp printed where the key signature or an earlier sign in the bar
    already makes the note sharp, or a double sharp. A copyist writes a sign
    to change a note, so on a page written by hand this is usually a natural
    read as a sharp: the pair is a chromatic step on one letter (F natural,
    F sharp). A copyist who writes reminder signs makes it a false alarm.
``ledger_note``
    A note on ledger lines above the staff. A copyist packs ledger strokes
    close and sets the head high on them, so it is usually read a step low.
``hollow_head``
    A hollow head inside or above the staff. Its loop hangs off its line and
    its top is taken for its centre, so it is usually read a step high.
``time_signature_change``
    A change of metre, or a tuplet of an unusual number. Transcribers invent
    one to make a misread bar add up, where the page has a rest or a dot.
``multi_bar_rest``
    A run of silent bars, which a part prints as one rest under a number: the
    least legible number on a page, and a wrong one moves every later bar.
``one_bar_rest``
    A single silent bar in a part written by hand (with ``handwritten``). A
    copyist writes a long rest as its count and a stroke across the staff, and
    a 4 written open at the top looks like an H, so a long rest can come in as
    one bar.
``untied_over_the_bar_line``
    In a part written by hand (with ``handwritten``), a long note held to the
    bar line and the same note again, shorter and untied, on the next downbeat:
    the shape a held note takes when the copyist's tie, drawn short of the bar
    line, was read as ending there.
``no_final_bar_line``
    The staff does not end on a final bar line or an end repeat. Every score
    ends on one, even where the page stops on a plain bar line.
``page_step``
    The head reader puts the head a step from where the file has it.

The kinds ``double_bar_in_a_phrase``, ``multi_bar_rest``, ``one_bar_rest`` and
``untied_over_the_bar_line`` are looked for only in a score of one staff - a part: in a
score of many staves the bar lines and the rests belong to the whole score,
not to what was read for this staff. ``no_final_bar_line`` is looked for on
every staff.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import pairwise
from typing import Any
from xml.etree import ElementTree as ET

from .divide import walk
from .mscore_file import ScoreFile, StaffInfo, key_alter, spelled

STEPS = "CDEFGAB"
#: The sides of a repeat: the bar line that opens it and the one that closes it.
SIDES = ("start", "end")

#: The kinds, likeliest to be a real error first. ``basis`` says whether the
#: page was measured or a rule applied; ``why`` is what the reply says.
KINDS: dict[str, dict[str, str]] = {
    "repeat_on_page": {
        "basis": "page",
        "why": "the page draws a repeat at this bar line that the file lacks: a "
               "copyist may draw a repeat with no dots, as a bar line whose ends bend "
               "away from the staff towards the music that repeats",
    },
    "double_bar_in_a_phrase": {
        "basis": "rule",
        "why": "a double bar the music runs through: on a page written by hand the "
               "two strokes of a sharp right after a bar line look like a double "
               "bar, so this note may have lost its sharp and the bar line may not "
               "be there",
    },
    "sharp_on_a_sharp_note": {
        "basis": "rule",
        "why": "a sharp printed on a note the key signature or an earlier sign "
               "already makes sharp (or a double sharp): a copyist writes a sign to "
               "change a note, so on a page written by hand it is usually a natural "
               "read as a sharp - look at this note and the one of its letter before it",
    },
    "ledger_note": {
        "basis": "rule",
        "why": "a note on ledger lines above the staff: count the strokes - read "
               "wrong, it is usually a step too low",
    },
    "hollow_head": {
        "basis": "rule",
        "why": "a hollow head inside or above the staff: read it by the loop's "
               "centre - read wrong, it is usually a step too high",
    },
    "time_signature_change": {
        "basis": "rule",
        "why": "a change of metre or an unusual tuplet is often invented to make a "
               "bar add up: check that the page prints it, and look for a rest or a "
               "dot in the bar",
    },
    "multi_bar_rest": {
        "basis": "rule",
        "why": "the number over a multi-bar rest is the least legible on a page and "
               "a wrong one moves every later bar: count it against bar numbers or "
               "rehearsal marks",
    },
    "one_bar_rest": {
        "basis": "rule",
        "why": "a single silent bar in a part written by hand: a copyist writes a "
               "long rest as its count and a stroke across the staff, and a 4 "
               "written open at the top looks like an H - make sure the sign is a 1, "
               "and count the bars against bar numbers, rehearsal marks or the phrase",
    },
    "untied_over_the_bar_line": {
        "basis": "rule",
        "why": "a long note held to the bar line and the same note again, shorter, on "
               "the next downbeat, with no tie: a copyist's tie often stops short of "
               "the bar line, and read as ending there it is left out - look for an arc",
    },
    "no_final_bar_line": {
        "basis": "rule",
        "why": "the score does not end on a final bar line: give the last bar one, "
               "even where the page stops on a plain bar line",
    },
    "page_step": {
        "basis": "page",
        "why": "the page's head reader puts this head on another step",
    },
}

#: Bottom line of the staff in each MuseScore clef, as a written note.
CLEF_BOTTOM = {"G": "E4", "G8vb": "E3", "G8va": "E5", "G15ma": "E6", "G15mb": "E2",
               "F": "G2", "F8vb": "G1", "F8va": "G3", "F15ma": "G4", "F15mb": "G0",
               "F3": "B2", "F_B": "B2", "F_C": "B2",
               "C1": "C4", "C2": "A3", "C3": "F3", "C4": "D3", "C5": "B2",
               "TAB": "E4", "PERC": "E4"}

#: Tuplets a transcriber meets every day; any other number is worth a look.
COMMON_TUPLETS = {(3, 2), (6, 4), (2, 3), (4, 3), (6, 2)}

_HOLLOW = {"half", "whole", "breve"}


def step_number(letter: str, octave: int) -> int:
    """A note's diatonic step, rising one per letter: C4 is 28."""
    return octave * 7 + STEPS.index(letter)


def _step_of(name: str) -> int:
    return step_number(name[0], int(name[-1]))


@dataclass
class Written:
    """One notehead of the staff, as the page prints it."""

    bar: int
    voice: int
    at: Fraction
    letter: str
    alter: int
    octave: int
    printed: str | None        # the accidental drawn on it, if any
    value: str                 # quarter, half ...
    key: int                   # the written key signature in force, in fifths
    position: int              # steps above the staff's bottom line
    tied_in: bool
    small: bool
    sounding: int              # MIDI pitch

    @property
    def name(self) -> str:
        sign = "#" * max(self.alter, 0) + "b" * max(-self.alter, 0)
        return f"{self.letter}{sign}{self.octave}"


@dataclass
class Suspect:
    """One place to read again, and why."""

    bar: int
    beat: Fraction
    staff: int
    staff_name: str
    kinds: list[str]
    voice: int | None = None
    written: str | None = None
    measured: dict[str, Any] | None = None
    details: list[str] = field(default_factory=list)

    @property
    def rank(self) -> int:
        order = list(KINDS)
        return min(order.index(kind) for kind in self.kinds)

    def as_dict(self) -> dict[str, Any]:
        basis = sorted({KINDS[kind]["basis"] for kind in self.kinds})
        out: dict[str, Any] = {"bar": self.bar, "beat": str(self.beat),
                               "staff": self.staff, "staff_name": self.staff_name}
        if self.voice is not None:
            out["voice"] = self.voice
        if self.written is not None:
            out["written"] = self.written
        out["kind"] = self.kinds[0] if len(self.kinds) == 1 else self.kinds
        out["basis"] = "page" if "page" in basis else "rule"
        if self.measured:
            out["page_reads"] = self.measured
        out["why"] = "; ".join([KINDS[kind]["why"] for kind in self.kinds] + self.details)
        return out


# -- reading the staff --------------------------------------------------------------
def _clef_bottom(code: str | None) -> int:
    name = CLEF_BOTTOM.get(code or "G", "E4")
    return _step_of(name)


def _key_of(element: ET.Element, interval: int) -> int | None:
    """The written key a ``<KeySig>`` sets, in fifths; ``interval`` is written
    minus concert, in fifths."""
    for tag in ("actualKey", "accidental"):
        value = element.findtext(tag)
        if value is not None:
            return int(value)
    value = element.findtext("concertKey")
    if value is not None:
        return int(value) + interval
    if element.find("custom") is not None or element.find("mode") is not None:
        return 0
    return None


def _instrument_clef(score_file: ScoreFile, info: StaffInfo) -> str | None:
    """The clef the staff's instrument is written in when no clef is given."""
    for part in score_file.main.score.findall("Part"):
        if part.get("id") == info.part_id:
            instrument = part.find("Instrument")
            return instrument.findtext("clef") if instrument is not None else None
    return None


def staff_notes(score_file: ScoreFile, info: StaffInfo) -> list[Written]:
    """Every notehead of a staff in bar order, with the key, clef and value it has.

    Positions on the staff come from the clef in force (the part's own clef
    when no clef is written), so a note's distance from the staff is the one
    the page prints.
    """
    element = score_file.staff_element(info.staff)
    interval = next((note.tpc2 - note.tpc for note in score_file.notes(element)), 0)
    bottom = _clef_bottom(_instrument_clef(score_file, info))
    key = 0
    length = Fraction(4, 4)
    out: list[Written] = []
    for number, measure in enumerate(score_file.bars(element), start=1):
        for time in measure.iter("TimeSig"):
            n, d = time.findtext("sigN"), time.findtext("sigD")
            if n and d:
                length = Fraction(int(n), int(d))
        this = score_file.bar_length(measure, length)
        for voice_number, voice in enumerate(measure.findall("voice"), start=1):
            for at, item, _ratio in walk(voice, this):
                if item.tag == "KeySig" and voice_number == 1:
                    found = _key_of(item, interval)
                    if found is not None:
                        key = found
                    continue
                if item.tag == "Clef":
                    code = item.findtext("transposingClefType") or \
                        item.findtext("concertClefType")
                    if code:
                        bottom = _clef_bottom(code)
                    continue
                if item.tag != "Chord":
                    continue
                small = item.find("small") is not None or any(
                    child.tag.startswith(("grace", "acciaccatura", "appoggiatura"))
                    for child in item)
                value = item.findtext("durationType") or ""
                for note in item.findall("Note"):
                    pitch = int(note.findtext("pitch") or 0)
                    tpc = int(note.findtext("tpc") or 14)
                    tpc2 = int(note.findtext("tpc2") or tpc)
                    letter, alter, octave = spelled(pitch - info.chromatic, tpc2)
                    accidental = note.find("Accidental")
                    tied_in = any(sp.get("type") == "Tie" and sp.find("prev") is not None
                                  for sp in note.findall("Spanner"))
                    out.append(Written(
                        bar=number, voice=voice_number, at=at, letter=letter,
                        alter=alter, octave=octave,
                        printed=accidental.findtext("subtype") if accidental is not None
                        else None, value=value, key=key,
                        position=step_number(letter, octave) - bottom,
                        tied_in=tied_in, small=small, sounding=pitch))
    out.sort(key=lambda w: (w.bar, w.at, w.voice))
    return out


# -- the rules -----------------------------------------------------------------------
_LONG = {"half", "whole", "breve"}
#: Note values from the longest, to compare two notes' lengths.
_VALUES = ["long", "breve", "whole", "half", "quarter", "eighth", "16th", "32nd",
           "64th", "128th"]


def _shorter(value: str, than: str) -> bool:
    if value not in _VALUES or than not in _VALUES:
        return False
    return _VALUES.index(value) > _VALUES.index(than)


def untied_over_the_bar_line(notes: list[Written]) -> list[tuple[Written, Written]]:
    """Long notes that end their bar and sound again, untied and shorter, after it.

    Each pair is the held note and the note after the bar line. A copyist's tie
    across a bar line is often drawn short of the line, and a reader who sees it
    end there leaves it out; the same pitch struck again on the downbeat, as a
    shorter note that ends the sound, is how the missing tie shows in the file.
    A note repeated at its own length is a figure, not a held note, and is left.
    """
    last: dict[tuple[int, int], Written] = {}
    first: dict[tuple[int, int], list[Written]] = {}
    for note in notes:
        if note.small:
            continue
        key = (note.bar, note.voice)
        if key not in last or note.at >= last[key].at:
            last[key] = note
        if note.at == 0:
            first.setdefault(key, []).append(note)
    pairs = []
    for (bar, voice), held in sorted(last.items()):
        if held.value not in _LONG:
            continue
        for after in first.get((bar + 1, voice), []):
            if after.sounding == held.sounding and not after.tied_in \
                    and _shorter(after.value, held.value):
                pairs.append((held, after))
    return pairs


def _alter_before(notes: list[Written], index: int) -> int:
    """What the key and the signs earlier in the bar make this note's letter."""
    here = notes[index]
    alter = key_alter(here.key, here.letter)
    for other in notes[:index]:
        if other.bar == here.bar and other.letter == here.letter \
                and other.octave == here.octave and other.at < here.at \
                and not other.small:
            alter = other.alter
    return alter


def sharps_on_sharp_notes(notes: list[Written]) -> list[Written]:
    """Notes printing a sharp their letter already has from the key or the bar,
    and double sharps.

    A courtesy sharp after the letter was altered otherwise in the bar before
    is not one: it restores the key after a change the player just saw. A
    double sharp is a sharp added to a sharp note, and on a page written by
    hand usually a sharp read twice.
    """
    found = []
    for index, note in enumerate(notes):
        if note.tied_in or note.small:
            continue
        if note.alter == 2:
            found.append(note)
            continue
        if note.printed != "accidentalSharp":
            continue
        if _alter_before(notes, index) != 1:
            continue
        earlier = [other for other in notes[:index]
                   if other.bar == note.bar - 1 and other.letter == note.letter]
        if earlier and earlier[-1].alter != 1:
            continue                    # a courtesy sign after last bar's change
        found.append(note)
    return found


def hollow_heads(notes: list[Written]) -> list[Written]:
    """Hollow heads on the staff or above it (under the staff they were read right)."""
    return [note for note in notes if note.value in _HOLLOW and note.position >= 0
            and not note.tied_in and not note.small]


def ledger_notes(notes: list[Written]) -> list[Written]:
    """Notes on ledger lines above the staff (below it they were read right)."""
    return [note for note in notes if note.position >= 10
            and not note.tied_in and not note.small]


def time_changes(score_file: ScoreFile, info: StaffInfo) -> list[dict[str, Any]]:
    """Every change of metre after the first bar, and every tuplet of an unusual number."""
    element = score_file.staff_element(info.staff)
    out: list[dict[str, Any]] = []
    previous: str | None = None
    length = Fraction(4, 4)
    for number, measure in enumerate(score_file.bars(element), start=1):
        for time in measure.iter("TimeSig"):
            n, d = time.findtext("sigN"), time.findtext("sigD")
            if not (n and d):
                continue
            length = Fraction(int(n), int(d))
            metre = f"{n}/{d}"
            if previous is not None and metre != previous:
                out.append({"bar": number, "beat": Fraction(0),
                            "detail": f"the metre changes from {previous} to {metre}"})
            previous = metre
        this = score_file.bar_length(measure, length)
        for voice_number, voice in enumerate(measure.findall("voice"), start=1):
            for at, item, _ratio in walk(voice, this):
                if item.tag != "Tuplet":
                    continue
                actual = int(item.findtext("actualNotes") or 0)
                normal = int(item.findtext("normalNotes") or 0)
                if (actual, normal) not in COMMON_TUPLETS:
                    out.append({"bar": number, "beat": at, "voice": voice_number,
                                "detail": f"a tuplet of {actual} in the time of {normal}"})
    return out


def multi_bar_rests(score_file: ScoreFile, info: StaffInfo, *, least: int = 2
                    ) -> list[dict[str, Any]]:
    """Runs of at least ``least`` silent bars on the staff: what a part prints as one rest.

    A run ends where something a part would print breaks it: a rehearsal
    mark, a change of key or metre, a double or repeat bar line.
    """
    element = score_file.staff_element(info.staff)
    runs: list[list[int]] = []
    current: list[int] = []
    for number, measure in enumerate(score_file.bars(element), start=1):
        silent = measure.find(".//Chord") is None
        breaks = any(measure.find(f".//{tag}") is not None
                     for tag in ("RehearsalMark", "KeySig", "TimeSig"))
        if breaks and current:
            runs.append(current)
            current = []
        if silent:
            current.append(number)
        elif current:
            runs.append(current)
            current = []
        if silent and _ends_section(measure) and current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return [{"bar": run[0], "bars": len(run), "to_bar": run[-1]}
            for run in runs if len(run) >= least]


def ends_without_final_bar_line(score_file: ScoreFile, info: StaffInfo) -> int | None:
    """The last bar, if the staff does not end on a final bar line or an end repeat."""
    bars = score_file.bars(score_file.staff_element(info.staff))
    if not bars:
        return None
    last = bars[-1]
    if last.find("endRepeat") is not None:
        return None
    styles = [line.findtext("subtype") or "normal" for line in last.iter("BarLine")]
    # With no bar line written MuseScore draws a final one; a plain one written
    # by an import or by hand takes its place.
    if not styles or styles[-1] in ("end", "final"):
        return None
    return len(bars)


def _last_and_first(measure: ET.Element) -> tuple[str | None, str | None]:
    """The tags of the first and last chord or rest of a bar's first voice."""
    voice = measure.find("voice")
    if voice is None:
        return None, None
    items = [item.tag for item in voice if item.tag in ("Chord", "Rest")]
    return (items[0], items[-1]) if items else (None, None)


#: What a section starts with, which a double bar before it is expected to mark.
_SECTION_STARTS = ("RehearsalMark", "KeySig", "TimeSig", "Tempo", "StaffText", "SystemText",
                   "Marker", "Jump")


def double_bars_in_phrases(score_file: ScoreFile, info: StaffInfo
                           ) -> list[tuple[int, int]]:
    """Double bar lines the music runs through, as ``(bar before, bar after)``.

    A double bar that ends a section has something after it that a section
    starts with - a rehearsal mark, a new key or metre, a repeat, a tempo or
    words. One followed straight by a note and none of these may be a sharp
    read as a double bar.
    """
    bars = score_file.bars(score_file.staff_element(info.staff))
    # rehearsal marks, tempi and system text are kept on the top staff only
    top = score_file.bars(score_file.staff_element(1))
    out = []
    for number, (measure, following) in enumerate(pairwise(bars), start=1):
        double = any((line.findtext("subtype") or "") == "double"
                     for line in measure.iter("BarLine"))
        if not double or measure.find("endRepeat") is not None:
            continue
        starts = [following] + ([top[number]] if number < len(top) else [])
        if any(bar.find("startRepeat") is not None or any(
                bar.find(f".//{tag}") is not None for tag in _SECTION_STARTS)
               for bar in starts):
            continue
        first, _ = _last_and_first(following)
        if first == "Chord":
            out.append((number, number + 1))
    return out


def _ends_section(measure: ET.Element) -> bool:
    if measure.find("endRepeat") is not None:
        return True
    for line in measure.iter("BarLine"):
        if (line.findtext("subtype") or "normal") not in ("normal", ""):
            return True
    return False


# -- putting them together -------------------------------------------------------------
def rule_suspects(score_file: ScoreFile, info: StaffInfo, *, handwritten: bool
                  ) -> list[Suspect]:
    """The rule-based suspects of one staff.

    ``handwritten`` adds what a hand makes ambiguous (a natural read as a
    sharp, a long rest read as one bar). The double bar and rest rules apply
    only to a score of one staff; the final bar line is checked on every staff.
    """
    notes = staff_notes(score_file, info)
    found: list[tuple[str, Written | dict[str, Any], str | None]] = []
    if handwritten:
        found += [("sharp_on_a_sharp_note", note, None)
                  for note in sharps_on_sharp_notes(notes)]
    a_part = len(score_file.staves()) == 1
    for before, after in (double_bars_in_phrases(score_file, info) if a_part else []):
        first = [note for note in notes if note.bar == after and note.at == 0
                 and not note.small]
        if first:
            found += [("double_bar_in_a_phrase", note,
                       f"the double bar ends bar {before}") for note in first]
        else:
            found.append(("double_bar_in_a_phrase", {"bar": after, "beat": Fraction(0)},
                          f"the double bar ends bar {before}"))
    found += [("time_signature_change", item, item["detail"])
              for item in time_changes(score_file, info)]
    found += [("multi_bar_rest", item,
               f"a rest of {item['bars']} bars ({item['bar']}-{item['to_bar']})")
              for item in (multi_bar_rests(score_file, info) if a_part else [])]
    if handwritten and a_part:
        found += [("one_bar_rest", item, None)
                  for item in multi_bar_rests(score_file, info, least=1)
                  if item["bars"] == 1]
        found += [("untied_over_the_bar_line", note, f"after the {held.value} "
                   f"{held.name} of bar {held.bar}")
                  for held, note in untied_over_the_bar_line(notes)]
    unfinished = ends_without_final_bar_line(score_file, info)
    if unfinished is not None:
        found.append(("no_final_bar_line", {"bar": unfinished}, None))
    found += [("hollow_head", note, None) for note in hollow_heads(notes)]
    found += [("ledger_note", note, None) for note in ledger_notes(notes)]
    return merge(_suspect(kind, item, detail, info) for kind, item, detail in found)


def _suspect(kind: str, item: Written | dict[str, Any], detail: str | None,
             info: StaffInfo) -> Suspect:
    if isinstance(item, Written):
        return Suspect(bar=item.bar, beat=item.at, staff=info.staff,
                       staff_name=info.name, kinds=[kind], voice=item.voice,
                       written=item.name, details=[detail] if detail else [])
    return Suspect(bar=item["bar"], beat=item.get("beat") or Fraction(0),
                   staff=info.staff, staff_name=info.name, kinds=[kind],
                   voice=item.get("voice"), details=[detail] if detail else [])


def key_changes(score_file: ScoreFile, info: StaffInfo) -> set[int]:
    """The bars of a staff, counted from 1, that open with a new key signature."""
    bars = score_file.bars(score_file.staff_element(info.staff))
    return {number for number, measure in enumerate(bars, start=1)
            if number > 1 and measure.find(".//KeySig") is not None}


def page_suspects(found: list[dict[str, Any]], info: StaffInfo,
                  keys: set[int] | None = None) -> list[Suspect]:
    """Suspects from the page reader's disagreements (``omr.evaluate.disagreements``).

    Only heads one step off are kept: that is the misreading looked for. On
    the first beat of a bar in ``keys`` - a new key signature written just
    before the note - the head read may be one of the signature's signs, and
    the suspect says so.
    """
    keys = keys or set()
    out = []
    for item in found:
        if abs(item["steps"]) != 1:
            continue
        measured = {"pitch": item["read"],
                    "steps": item["steps"],
                    "page": item.get("page"), "staff_index": item.get("staff_index"),
                    "x": item.get("x")}
        for extra in ("hollow", "ledgers"):
            if extra in item:
                measured[extra] = item[extra]
        direction = "higher" if item["steps"] > 0 else "lower"
        details = [f"the page reads it a step {direction}, {item['read']}"]
        if int(item["bar"]) in keys and Fraction(item["beat"]) == 0:
            details.append("a new key signature stands just before this note: the "
                           "head read may be one of its sharps or flats")
        out.append(Suspect(bar=item["bar"], beat=Fraction(item["beat"]), staff=info.staff,
                           staff_name=info.name, kinds=["page_step"],
                           voice=item.get("voice"), written=item.get("written"),
                           measured=measured, details=details))
    return out


def file_repeats(score_file: ScoreFile, info: StaffInfo) -> dict[int, set[str]]:
    """The repeats of a staff, by bar counted from 1: ``"start"``, ``"end"`` or both."""
    out: dict[int, set[str]] = {}
    bars = score_file.bars(score_file.staff_element(info.staff))
    for number, measure in enumerate(bars, start=1):
        sides = {side for side, tag in (("start", "startRepeat"), ("end", "endRepeat"))
                 if measure.find(tag) is not None}
        if sides:
            out[number] = sides
    return out


#: A repeat sign seen at least this surely is held against the file.
REPEAT_SURE = 0.75
#: How far, in bars, a sign may be placed from the repeat it stands for:
#: placed by the notes around it, and placed only by counting bar lines.
REPEAT_NEAR = 2
REPEAT_ROUGH = 6


def _matched(signs: list[dict[str, Any]], repeats: list[int]) -> tuple[set[int], set[int]]:
    """Pair page signs with file repeats of one side, in order, each within reach.

    Both lists are in the order of the music. Returns the indices of the signs
    and of the repeats that found a partner: the most pairs, and of those the
    closest - an alignment, so a repeat missing from the file leaves its sign
    unpaired rather than stealing the partner of the next one.
    """
    n, m = len(signs), len(repeats)

    def reach(sign: dict[str, Any]) -> int:
        return REPEAT_ROUGH if sign.get("rough") else REPEAT_NEAR

    # best[i][j]: (pairs, -distance) aligning the first i signs with the first j repeats
    best = [[(0, 0)] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            options = [best[i - 1][j], best[i][j - 1]]
            apart = abs(signs[i - 1]["bar"] - repeats[j - 1])
            if apart <= reach(signs[i - 1]):
                pairs, distance = best[i - 1][j - 1]
                options.append((pairs + 1, distance - apart))
            best[i][j] = max(options)
    used_signs: set[int] = set()
    used_repeats: set[int] = set()
    i, j = n, m
    while i > 0 and j > 0:
        apart = abs(signs[i - 1]["bar"] - repeats[j - 1])
        pairs, distance = best[i - 1][j - 1]
        if apart <= reach(signs[i - 1]) and best[i][j] == (pairs + 1, distance - apart):
            used_signs.add(i - 1)
            used_repeats.add(j - 1)
            i, j = i - 1, j - 1
        elif best[i][j] == best[i - 1][j]:
            i -= 1
        else:
            j -= 1
    return used_signs, used_repeats


def repeat_suspects(score_file: ScoreFile, info: StaffInfo, placed: list[dict[str, Any]],
                    *, least: float = REPEAT_SURE) -> list[Suspect]:
    """The repeats the page draws and the file lacks.

    ``placed`` is the page's repeat signs in page order, with the bar each
    stands at (``omr.evaluate.repeat_places``). The signs seen at least
    ``least`` surely and the file's repeats are paired side by side, in order,
    each pair within :data:`REPEAT_NEAR` bars (:data:`REPEAT_ROUGH` for a sign
    placed only by counting bar lines); a sure sign left without a repeat is a
    suspect - the repeat a reader missed, or one entered at the wrong bar.

    The other way round - a repeat of the file with no sign near it on the
    page - is not reported: on handwritten parts a musician had corrected,
    every such repeat was real and the finder had simply not seen it.
    """
    repeats = file_repeats(score_file, info)
    out: list[Suspect] = []
    for side in SIDES:
        signs = [sign for sign in placed if sign["side"] == side
                 and sign.get("bar") is not None and sign["confidence"] >= least]
        bars = sorted(bar for bar, sides in repeats.items() if side in sides)
        paired, _ = _matched(signs, bars)
        for index, sign in enumerate(signs):
            if index in paired:
                continue
            bar = int(sign["bar"])
            drawn = " and ".join(filter(None, [
                f"wings at its {' and '.join(sign['wings'])}" if sign["wings"] else "",
                f"{sign['dots']} dot{'s' if sign['dots'] != 1 else ''}" if sign["dots"]
                else ""]))
            where = (f"opening a repeat at bar {bar}" if side == "start"
                     else f"closing a repeat after bar {bar}")
            placed_by = ("placed by counting bar lines, so it may be a few bars out"
                         if sign.get("rough") else "placed by the notes around it")
            out.append(Suspect(
                bar=bar, beat=Fraction(0), staff=info.staff, staff_name=info.name,
                kinds=["repeat_on_page"],
                measured={"side": side, "page": sign.get("page"),
                          "staff_index": sign.get("staff_index"), "x": sign.get("x"),
                          "confidence": sign["confidence"], "wings": sign["wings"],
                          "dots": sign["dots"], **({"rough": True} if sign.get("rough")
                                                   else {})},
                details=[f"the page draws a bar line {where} ({drawn}; {placed_by}); "
                         f"the file has no repeat of that side there"]))
    return out


def merge(suspects: Iterable[Suspect]) -> list[Suspect]:
    """One suspect per place, with every kind that names it, most likely first.

    A note named by several kinds comes before one named by the same best
    kind alone.
    """
    by_place: dict[tuple, Suspect] = {}
    for suspect in suspects:
        key = (suspect.staff, suspect.bar, suspect.beat, suspect.voice
               if suspect.written else None, suspect.written)
        held = by_place.get(key)
        if held is None:
            by_place[key] = suspect
            continue
        for kind in suspect.kinds:
            if kind not in held.kinds:
                held.kinds.append(kind)
        held.details += [d for d in suspect.details if d not in held.details]
        held.measured = held.measured or suspect.measured
    order = list(KINDS)
    for suspect in by_place.values():
        suspect.kinds.sort(key=order.index)
    return sorted(by_place.values(),
                  key=lambda s: (s.rank, -len(s.kinds), s.staff, s.bar, s.beat))


#: MuseScore's clef codes as the page reader names them.
READER_CLEFS = {"G": "treble", "F": "bass", "C3": "alto", "C4": "tenor",
                "G8vb": "treble8vb"}


def reader_clef(score_file: ScoreFile, info: StaffInfo) -> str | None:
    """The clef a staff starts in, as the page reader names it (None: one it cannot read)."""
    element = score_file.staff_element(info.staff)
    for clef in element.iter("Clef"):
        code = clef.findtext("transposingClefType") or clef.findtext("concertClefType")
        if code:
            return READER_CLEFS.get(code)
    return READER_CLEFS.get(_instrument_clef(score_file, info) or "G")


def report(score_file: ScoreFile, infos: list[StaffInfo], *, handwritten: bool,
           page: dict[int, list[dict[str, Any]]] | None = None,
           repeats: dict[int, list[dict[str, Any]]] | None = None,
           limit: int = 100) -> dict[str, Any]:
    """The suspects of the staves ``infos``, most likely first, as the tool replies.

    ``page`` maps a staff number to the page reader's disagreements with it
    (``omr.evaluate.disagreements``); staves without one get the rules only.
    ``repeats`` maps a staff number to the page's repeat signs placed at its
    bars (:func:`repeat_suspects`).
    """
    suspects: list[Suspect] = []
    for info in infos:
        suspects += rule_suspects(score_file, info, handwritten=handwritten)
        if page and info.staff in page:
            suspects += page_suspects(page[info.staff], info,
                                      key_changes(score_file, info))
        if repeats and info.staff in repeats:
            suspects += repeat_suspects(score_file, info, repeats[info.staff])
    merged = merge(suspects)
    counts: dict[str, int] = {}
    for suspect in merged:
        for kind in suspect.kinds:
            counts[kind] = counts.get(kind, 0) + 1
    return {
        "suspects": [suspect.as_dict() for suspect in merged[:max(0, limit)]],
        "suspects_found": len(merged),
        "counts": {kind: counts[kind] for kind in KINDS if kind in counts},
        "kinds": {kind: {"rank": rank, "basis": KINDS[kind]["basis"]}
                  for rank, kind in enumerate(KINDS, start=1)},
    }
