"""Checks and edits on a MuseScore file that already exists.

Each of these is needed when a transcribed part is added to a score a
musician has already corrected by hand, or when corrections come back. They
work on the
``.mscz`` (see :mod:`.mscore_file`), never through MusicXML, and every edit
writes a new file.

Checks:

* :func:`compare_transpositions` - two staves that should be one part in two
  transpositions: the same sounding notes, rhythm and ties, each spelled the way
  its own instrument reads it, with the same marks.
* :func:`cancellations` - the notes that change their letter's accidental from
  the bar before back to what the key signature says, with no sign printed. An
  older engraver prints that sign every time and MuseScore does not; where no
  sign is on the page either, the note is usually tied. A transposition opens
  new ones of these that the original part did not have.

Edits:

* :func:`add_courtesy_accidentals` - print the sign on those notes.
* :func:`rename_part` - a part's printed name and abbreviation, in the score and
  in its extracted part.
* :func:`give_parts_rehearsal_marks` - give every extracted part the score's
  rehearsal letters, which a part made before the letters existed never gets.
* :func:`clear_key_signature` - take a staff's key signature away, with the
  accidentals MuseScore then needs, in the score and in its part.
* :func:`add_parts` - put new staves, converted from MusicXML by MuseScore, into
  the score without rebuilding it.
* :func:`mark_notes` - colour the notes a comparison found different, in a copy.
* :func:`cut_bars` and :func:`delete_bars` - take bars out of every staff, or
  each staff's own bars, in the score and its parts.
* :func:`scale_tempo` - every tempo multiplied by one factor, for practice audio.

:func:`key_changes_drawn_by_layout` says which key changes owe their double bar
line to the layout alone, so that a change of layout can move it.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import pairwise
from pathlib import Path
from xml.etree import ElementTree as ET

from .divide import text_of, walk
from .mscore_file import (
    SUBTYPE,
    Note,
    ScoreFile,
    ScoreFileError,
    StaffInfo,
    _Document,
    key_alter,
    set_accidental,
    spelled,
    voice_of,
)
from .xml_security import secure_fromstring

Converter = Callable[[Path, Path], object]

_DURATION = {"whole": Fraction(1), "half": Fraction(1, 2), "quarter": Fraction(1, 4),
             "eighth": Fraction(1, 8), "16th": Fraction(1, 16), "32nd": Fraction(1, 32),
             "64th": Fraction(1, 64)}
_LETTERS = "CDEFGAB"
_SEMI = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


@dataclass
class Finding:
    bar: int
    kind: str
    detail: str

    def as_dict(self) -> dict:
        return {"bar": self.bar, "kind": self.kind, "detail": self.detail}


@dataclass
class EditReport:
    output_path: str
    changes: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# -- what a staff says, bar by bar --------------------------------------------------
def _length(chord: ET.Element) -> str:
    kind = chord.findtext("durationType") or "?"
    return kind + "." * int(chord.findtext("dots") or 0)


def _sounding(sf: ScoreFile, staff: ET.Element) -> dict[int, list[tuple]]:
    """Per bar: what sounds - position, voice, pitch, length, tie - with no spelling."""
    out: dict[int, list[tuple]] = {}
    for note in sf.notes(staff):
        if note.small:
            continue
        out.setdefault(note.bar, []).append(
            (note.at, note.voice, note.pitch, _length(note.chord), note.tied_out))
    return out


def _concert(sf: ScoreFile, staff: ET.Element) -> dict[int, list[tuple]]:
    """Per bar: each note's position, voice and concert spelling."""
    out: dict[int, list[tuple]] = {}
    for note in sf.notes(staff):
        if not note.small:
            out.setdefault(note.bar, []).append((note.at, note.voice, note.sounding))
    return {bar: sorted(notes) for bar, notes in out.items()}


def _marks(sf: ScoreFile, staff: ET.Element) -> dict[int, list[tuple]]:
    """Per bar: dynamics, hairpins, fermatas, staff texts and articulations.

    Rehearsal letters, voltas and repeat signs are left out: they belong to the
    score, and MuseScore keeps them on its first staff only.
    """
    out: dict[int, list[tuple]] = {}
    for number, measure in enumerate(sf.bars(staff), start=1):
        items: list[tuple] = []
        for voice in measure.findall("voice"):
            for element in voice:
                tag = element.tag
                if tag == "Dynamic":
                    items.append(("dynamic", element.findtext("subtype")))
                elif tag == "Fermata":
                    items.append(("fermata", element.findtext("subtype")))
                elif tag in ("StaffText", "Expression"):
                    items.append(("text", text_of(element)))
                elif tag == "Spanner" and element.get("type") == "HairPin" \
                        and (hairpin := element.find("HairPin")) is not None:
                    items.append(("hairpin", hairpin.findtext("subtype") or "0",
                                  element.findtext("next/location/measures") or "0",
                                  element.findtext("next/location/fractions") or "0"))
                elif tag == "Chord":
                    for art in element.findall("Articulation"):
                        # above or below depends on the stem, not on the music
                        kind = (art.findtext("subtype") or "").replace("Above", "")
                        items.append(("articulation", kind.replace("Below", "")))
        if items:
            out[number] = sorted(items)
    return out


def _expected_written(sounding_pitch: int, sounding_tpc: int, info: StaffInfo) -> str:
    """How an instrument that sounds ``info.chromatic`` semitones off writes a note."""
    letter, alter, octave = spelled(sounding_pitch, sounding_tpc)
    index = _LETTERS.index(letter) - info.diatonic
    new_letter = _LETTERS[index % 7]
    new_octave = octave + index // 7
    want = _SEMI[letter] + alter + 12 * octave - info.chromatic
    new_alter = want - (_SEMI[new_letter] + 12 * new_octave)
    return f"{new_letter}{'#' * max(new_alter, 0)}{'b' * max(-new_alter, 0)}{new_octave}"


# -- checks --------------------------------------------------------------------------
def compare_transpositions(sf: ScoreFile, first: StaffInfo, second: StaffInfo
                           ) -> list[Finding]:
    """Where two staves stop being the same part in two transpositions."""
    a, b = sf.staff_element(first.staff), sf.staff_element(second.staff)
    findings: list[Finding] = []
    if len(sf.bars(a)) != len(sf.bars(b)):
        findings.append(Finding(0, "bars", f"{len(sf.bars(a))} bars against {len(sf.bars(b))}"))
    sound_a, sound_b = _sounding(sf, a), _sounding(sf, b)
    concert_a, concert_b = _concert(sf, a), _concert(sf, b)
    for bar in sorted(set(sound_a) | set(sound_b)):
        if sound_a.get(bar, []) != sound_b.get(bar, []):
            findings.append(Finding(bar, "sound",
                                    "the sounding notes, their lengths or their ties differ"))
        elif concert_a.get(bar, []) != concert_b.get(bar, []):
            # the same pitch, one letter in one part and another in the other
            spelled_a = [n for *_, n in concert_a.get(bar, [])]
            spelled_b = [n for *_, n in concert_b.get(bar, [])]
            findings.append(Finding(bar, "spelling",
                                    f"in concert {first.name} has {spelled_a}, "
                                    f"{second.name} has {spelled_b}"))
    for info, staff in ((first, a), (second, b)):
        for note in sf.notes(staff):
            if note.small:
                continue
            want = _expected_written(note.pitch, note.tpc, info)
            have = note.written(info.chromatic)
            if have != want:
                findings.append(Finding(note.bar, "spelling",
                                        f"{info.name}: {note.sounding} written {have}, "
                                        f"its transposition writes {want}"))
    marks_a, marks_b = _marks(sf, a), _marks(sf, b)
    for bar in sorted(set(marks_a) | set(marks_b)):
        only_a = sorted(set(marks_a.get(bar, [])) - set(marks_b.get(bar, [])))
        only_b = sorted(set(marks_b.get(bar, [])) - set(marks_a.get(bar, [])))
        if only_a or only_b:
            findings.append(Finding(bar, "marks", f"only {first.name}: {only_a}; "
                                                  f"only {second.name}: {only_b}"))
    return findings


def cancellations(sf: ScoreFile, info: StaffInfo, staff: ET.Element | None = None
                  ) -> list[Note]:
    """Notes back to the key's accidental after the bar before, with nothing printed.

    The key is the one in force in the note's bar. A bar that opens a new key
    is left out: the new signature is the sign the player reads there.
    """
    staff = staff if staff is not None else sf.staff_element(info.staff)
    keys = sf.written_keys(staff)
    by_bar: dict[int, list[Note]] = {}
    for note in sf.notes(staff):
        if not note.small:
            by_bar.setdefault(note.bar, []).append(note)
    found: list[Note] = []
    for bar in sorted(by_bar):
        fifths = keys[bar - 1] if bar <= len(keys) else 0
        if bar > 1 and bar - 2 < len(keys) and keys[bar - 2] != fifths:
            continue
        previous = by_bar.get(bar - 1, [])
        last: dict[tuple[str, int], int] = {}
        for note in sorted(previous, key=lambda n: n.at):
            letter, alter, octave = spelled(note.pitch - info.chromatic, note.tpc2)
            last[(letter, octave)] = alter
        seen: set[tuple[str, int]] = set()
        for note in sorted(by_bar[bar], key=lambda n: n.at):
            letter, alter, octave = spelled(note.pitch - info.chromatic, note.tpc2)
            where = (letter, octave)
            if where in seen:
                continue
            seen.add(where)
            if where not in last or last[where] == alter:
                continue
            if alter != key_alter(fifths, letter) or note.printed or note.tied_in:
                continue
            found.append(note)
    return found


# -- edits ---------------------------------------------------------------------------
def _part_staff(sf: ScoreFile, info: StaffInfo) -> ET.Element | None:
    """This staff's copy in the part extracted from it, if there is one.

    A part can hold more than its own staff - a hidden copy of another, say - so
    the copy is found by the part id it carries, not by position.
    """
    found = sf.part_of(info)
    if found is None:
        return None
    doc = found[1]
    for other in sf.staves(doc):
        if other.part_id == info.part_id:
            return sf.staff_element(other.staff, doc)
    return None


def _key(note: Note) -> tuple:
    return (note.bar, note.voice, note.at, note.pitch)


def _matching(sf: ScoreFile, info: StaffInfo) -> dict[tuple, list[ET.Element]]:
    """The part's notes, by where they are, for finding a score note's copy."""
    staff = _part_staff(sf, info)
    out: dict[tuple, list[ET.Element]] = {}
    if staff is not None:
        for note in sf.notes(staff):
            out.setdefault(_key(note), []).append(note.element)
    return out


def add_courtesy_accidentals(source: Path, target: Path,
                             staves: list[str] | None = None) -> EditReport:
    """Print the sign on every :func:`cancellations` note, in the score and its part."""
    report = EditReport(str(target))
    with ScoreFile.open(source) as sf:
        chosen = [sf.staff(s) for s in staves] if staves else sf.staves()
        for info in chosen:
            copies = _matching(sf, info)
            for note in cancellations(sf, info):
                letter, alter, octave = spelled(note.pitch - info.chromatic, note.tpc2)
                subtype = SUBTYPE[alter]
                set_accidental(note.element, subtype)
                in_part = copies.get(_key(note), [])
                for copy in in_part:
                    set_accidental(copy, subtype)
                report.changes.append({
                    "staff": info.staff, "name": info.name, "bar": note.bar,
                    "note": f"{letter}{'#' * max(alter, 0)}{'b' * max(-alter, 0)}{octave}",
                    "sign": subtype, "in_part": bool(in_part)})
        sf.save_as(target)
    if not report.changes:
        report.notes.append("no note changes its accidental across a bar line unsigned")
    return report


def _long_name(part: ET.Element) -> str:
    instrument = part.find("Instrument")
    return (instrument.findtext("longName") if instrument is not None else None) or ""


def _set_child(parent: ET.Element, tag: str, text: str, *, before: str | None = None,
               after: str | None = None) -> None:
    """Write ``text`` into ``parent``'s ``tag``; a missing one is made in front of
    ``before`` or behind ``after``, else first."""
    child = parent.find(tag)
    if child is None:
        child = ET.Element(tag)
        children = list(parent)
        anchor = parent.find(before or after or "") if (before or after) else None
        where = 0 if anchor is None else children.index(anchor) + (1 if after else 0)
        parent.insert(where, child)
    child.text = text


def rename_part(source: Path, target: Path, staff: str, name: str,
                abbreviation: str | None = None) -> EditReport:
    """Give a part a new name, and an abbreviation, in the score and in its extracted part.

    The name a score prints before the first system and the abbreviation before
    the others are the instrument's long and short names; the part's own name,
    which MuseScore lists in its Instruments panel, is changed with them. An
    extracted part that holds this part alone is named after it, as MuseScore
    names a new one, and the part name in its title frame follows.
    """
    name = name.strip()
    if not name:
        raise ScoreFileError("give the part a name")
    report = EditReport(str(target))
    with ScoreFile.open(source) as sf:
        info = sf.staff(staff)
        places: list[tuple[str, _Document]] = [("score", sf.main), *sf.parts.items()]
        for label, doc in places:
            parts = doc.score.findall("Part")
            mine = [part for part in parts if part.get("id") == info.part_id]
            for part in mine:
                instrument = part.find("Instrument")
                if instrument is None:
                    raise ScoreFileError(f"part {info.part_id} in {label} has no instrument")
                old = (_long_name(part), instrument.findtext("shortName") or "")
                _set_child(part, "trackName", name, before="Instrument")
                _set_child(instrument, "longName", name)
                if abbreviation is not None:
                    _set_child(instrument, "shortName", abbreviation.strip(),
                               after="longName")
                report.changes.append({"in": label, "from": list(old),
                                       "to": [name, instrument.findtext("shortName") or ""]})
            if doc is sf.main or not mine or len(parts) != 1:
                continue
            old_title = doc.score.findtext("name")
            _set_child(doc.score, "name", name, before="Division")
            for tag in doc.score.findall("metaTag"):
                if tag.get("name") == "partName":
                    tag.text = name
            for text in doc.score.iter("Text"):
                if text.findtext("style") == "instrument_excerpt" and text.find("text") \
                        is not None:
                    text.find("text").text = name  # type: ignore[union-attr]
            report.changes.append({"in": label, "part_renamed": [old_title, name]})
        sf.save_as(target)
    return report


def give_parts_rehearsal_marks(source: Path, target: Path) -> EditReport:
    """Give each extracted part every rehearsal letter the score has."""
    report = EditReport(str(target))
    with ScoreFile.open(source) as sf:
        letters = []
        for number, measure in enumerate(sf.bars(sf.staff_element(1)), start=1):
            for mark in measure.iter("RehearsalMark"):
                if mark.find("linkedTo") is None and mark.findtext("eid"):
                    letters.append((number, mark.findtext("eid"), text_of(mark)))
        if not letters:
            raise ScoreFileError("the score's first staff has no rehearsal letters to give")
        for name, doc in sf.parts.items():
            bars = sf.bars(sf.staff_element(1, doc))
            have = {number for number, measure in enumerate(bars, start=1)
                    if measure.find(".//RehearsalMark") is not None}
            added = []
            for number, eid, text in letters:
                if number in have or number > len(bars):
                    continue
                voice = voice_of(bars[number - 1])
                mark = ET.Element("RehearsalMark")
                ET.SubElement(mark, "linkedTo").text = eid
                ET.SubElement(mark, "text").text = text
                voice.insert(0, mark)
                added.append(text)
            if added:
                ScoreFile.drop_collapsed(doc)
                report.changes.append({"part": name, "added": added})
        sf.save_as(target)
    if not report.changes:
        report.notes.append("every part already has every letter")
    return report


def clear_key_signature(source: Path, target: Path, staff: str, convert: Converter
                        ) -> EditReport:
    """Remove a staff's key signature, in the score and its part, with its accidentals.

    An old part that prints no key signature writes every accidental out, and a
    transposed copy of it can come back from MuseScore with one. Taking the
    signature away is not enough on its own: the notes it covered need their
    flats or sharps printed, and the naturals it needed are no longer needed.
    MuseScore works those out when it lays the score out, but only for the
    score - the part keeps the old signs - so the score is laid out once by
    ``convert`` and the signs it settles on are written into both. Taking the
    key away also opens changes of accidental that now print nothing; those get
    their courtesy sign.
    """
    report = EditReport(str(target))
    with tempfile.TemporaryDirectory() as scratch:
        staged = Path(scratch) / "staged.mscz"
        laid_out = Path(scratch) / "laid-out.mscx"
        signed = Path(scratch) / "signed.mscz"
        with ScoreFile.open(source) as sf:
            info = sf.staff(staff)
            element = sf.staff_element(info.staff)
            in_part = _part_staff(sf, info)
            removed, eids = 0, set()
            for holder in [h for h in element.iter()]:
                for child in list(holder):
                    if child.tag == "KeySig":
                        eids.add(child.findtext("eid"))
                        holder.remove(child)
                        removed += 1
            if in_part is not None:
                for holder in [h for h in in_part.iter()]:
                    for child in list(holder):
                        if child.tag == "KeySig" and child.findtext("linkedTo") in eids:
                            holder.remove(child)
                            removed += 1
            if not removed:
                raise ScoreFileError(f"{info.name} has no key signature to remove")
            sf.save_as(staged)
            convert(staged, laid_out)
            fresh = _Document(laid_out)
            fresh_staff = fresh.score.findall("Staff")[info.staff - 1]
            settled = {_key(n): n.element.find("Accidental") for n in sf.notes(fresh_staff)}
            copies = _matching(sf, info)
            changed = 0
            for note in sf.notes(element):
                sign = settled.get(_key(note))
                want = (sign.findtext("subtype"), sign.findtext("role") == "1") \
                    if sign is not None else None
                for target_note in [note.element, *copies.get(_key(note), [])]:
                    current = target_note.find("Accidental")
                    have = ((current.findtext("subtype"), current.findtext("role") == "1")
                            if current is not None else None)
                    if have != want:
                        set_accidental(target_note, want[0] if want else None,
                                       user=bool(want and want[1]))
                        changed += 1
            report.changes.append({"staff": info.staff, "name": info.name,
                                   "key_signatures_removed": removed,
                                   "accidentals_rewritten": changed})
            sf.save_as(signed)
        courtesy = add_courtesy_accidentals(signed, target, [str(staff)])
    report.changes.extend(courtesy.changes)
    return report


#: Marks that belong to the score rather than to a staff. MuseScore keeps them
#: on the first staff only (with linked copies where it shows them elsewhere).
#: A tempo change's line ("rit.", "rall.") is one of them, as a tempo mark is:
#: MuseScore copies it into every part, whatever staves the part has.
SYSTEM_TAGS = frozenset({"RehearsalMark", "Tempo", "Marker", "Jump", "SystemText"})
SYSTEM_SPANNERS = frozenset({"Volta", "GradualTempoChange"})


def _is_system(element: ET.Element) -> bool:
    return element.tag in SYSTEM_TAGS or (
        element.tag == "Spanner" and element.get("type") in SYSTEM_SPANNERS)


def _strip_score_level(staff: ET.Element) -> None:
    """Take out of a staff what belongs to the score: everything a ``<Measure>``
    holds besides its voices (its id, repeat signs, breaks), and the system marks
    inside its voices."""
    for measure in staff.findall("Measure"):
        for child in list(measure):
            if child.tag != "voice":
                measure.remove(child)
        for voice in measure.findall("voice"):
            for child in list(voice):
                if _is_system(child):
                    voice.remove(child)


def _carry_score_level(old: ET.Element, new: ET.Element, sf: ScoreFile) -> int:
    """Move the score's own marks from the staff that was first to the one that is.

    Moved, not copied: the elements keep their ids, so every part that links to
    a letter or a volta still finds it.
    """
    moved = 0
    length = Fraction(3, 4)
    for old_bar, new_bar in zip(sf.bars(old), sf.bars(new), strict=True):
        for time in old_bar.iter("TimeSig"):
            n, d = time.findtext("sigN"), time.findtext("sigD")
            if n and d:
                length = Fraction(int(n), int(d))
        first_voice = next((i for i, c in enumerate(new_bar) if c.tag == "voice"), 0)
        for child in [c for c in old_bar if c.tag != "voice"]:
            old_bar.remove(child)
            new_bar.insert(first_voice, child)
            first_voice += 1
            moved += 1
        new_voices = new_bar.findall("voice")
        for index, voice in enumerate(old_bar.findall("voice")):
            target = new_voices[min(index, len(new_voices) - 1)]
            here = [(at, element) for at, element, _ in walk(voice, sf.bar_length(old_bar, length))
                    if isinstance(element, ET.Element) and _is_system(element)]
            slot = 0
            for at, element in here:
                voice.remove(element)
                if at:
                    forward = ET.Element("location")
                    ET.SubElement(forward, "fractions").text = str(at)
                    back = ET.Element("location")
                    ET.SubElement(back, "fractions").text = str(-at)
                    for piece in (forward, element, back):
                        target.insert(slot, piece)
                        slot += 1
                else:
                    target.insert(slot, element)
                    slot += 1
                moved += 1
    return moved


#: MuseScore's style value that draws a double bar line before a key change only
#: where the change begins a system, with a courtesy key signature ending the
#: line before it (``keySigCourtesyBarlineMode``).
DOUBLE_ONLY_BEFORE_COURTESY = "2"


def _style_value(sf: ScoreFile, name: str) -> str | None:
    """A style setting of the score: its own inline style, else its style sheet."""
    inline = sf.main.score.findtext(f"Style/{name}")
    if inline is not None:
        return inline.strip()
    sheet = sf.room / "score_style.mss"
    if sheet.is_file():
        value = secure_fromstring(sheet.read_bytes()).findtext(f"Style/{name}")
        if value is not None:
            return value.strip()
    return None


def key_changes_drawn_by_layout(sf: ScoreFile, staff: ET.Element) -> list[int]:
    """The bars whose key change has a double bar line before it only by layout.

    With :data:`DOUBLE_ONLY_BEFORE_COURTESY` set, MuseScore draws the double
    bar before a key change only where the change opens a system, and a
    single one where it falls inside a line. Neither is in the file, so a
    change of layout - staves added, breaks moved - adds or takes away the
    double bar. A bar line written in the bar before, or a repeat, is kept
    whatever the layout; those bars are not listed.
    """
    if (_style_value(sf, "keySigCourtesyBarlineMode") != DOUBLE_ONLY_BEFORE_COURTESY
            or _style_value(sf, "doubleBarlineBeforeKeySig") == "1"):
        return []
    bars = sf.bars(staff)
    out = []
    for number, (before, measure) in enumerate(pairwise(bars), start=2):
        if measure.find(".//KeySig") is None:
            continue
        if before.find("endRepeat") is not None or measure.find("startRepeat") is not None:
            continue
        if any((line.findtext("subtype") or "normal") not in ("normal", "")
               for line in before.iter("BarLine")):
            continue
        out.append(number)
    return out


def _join_the_family(old_parts: list[ET.Element], new_parts: list[ET.Element], index: int,
                     position: str) -> None:
    """Take new parts into the bracket and the bar lines of the part they are placed at.

    A part put after another, or between two of a family, belongs with them: a
    second trumpet stands inside the brass bracket, and the bar lines run
    through its staff. One put before the first of a family stays outside.
    """
    beside = index - 1 if position.startswith("after:") else index
    if position in ("first", "last") or not 0 <= beside < len(old_parts):
        return
    count = sum(len(part.findall("Staff")) for part in new_parts)
    starts, at = [], 0
    for part in old_parts:
        starts.append(at)
        at += len(part.findall("Staff"))
    here = starts[beside]
    after = position.startswith("after:")
    inside = False
    for part, start in zip(old_parts, starts, strict=True):
        for offset, staff in enumerate(part.findall("Staff")):
            for bracket in staff.findall("bracket"):
                span, first = int(bracket.get("span") or 1), start + offset
                if span > 1 and (first <= here if after else first < here) \
                        and here < first + span:
                    bracket.set("span", str(span + count))
                    inside = True
    last_before = old_parts[index - 1].findall("Staff")[-1] if index else None
    if last_before is None or not inside:
        return
    joined = last_before.findtext("barLineSpan") == "1"
    new = [staff for part in new_parts for staff in part.findall("Staff")]
    for staff in new if joined else [last_before, *new[:-1]]:
        if staff.find("barLineSpan") is None:
            brackets = [i for i, child in enumerate(staff) if child.tag in ("StaffType", "bracket")]
            span_element = ET.Element("barLineSpan")
            span_element.text = "1"
            staff.insert(brackets[-1] + 1 if brackets else 0, span_element)


def add_parts(source: Path, new_staves: Path, target: Path, *,
              position: str = "first") -> EditReport:
    """Put the staves of ``new_staves`` (a MuseScore file) into the score.

    ``new_staves`` is what MuseScore writes when it converts the new parts'
    MusicXML: a ``.mscx`` or ``.mscz`` with the same number of bars as the
    score. ``position`` is ``first``, ``last``, ``before:NAME`` or
    ``after:NAME``.

    Everything that belongs to the score stays the score's. The new staves keep
    only their own music: their measure ids, repeat signs, rehearsal letters,
    voltas, tempo marks and tempo changes are left out, because the score has
    its own. If they go in first, the score's own marks move onto the new first
    staff - moved with their ids, so the parts already extracted still find
    them - along with the title frame.

    The score's parts keep their ids, so every part extracted from it still
    points at the right one; the new parts take fresh ids; the staves are
    renumbered by position. The multi-bar-rest display cache is dropped from
    every staff, for MuseScore to rebuild with the new staves in it.
    """
    report = EditReport(str(target))
    with ScoreFile.open(source) as sf:
        incoming_file = ScoreFile.open(new_staves) if new_staves.suffix == ".mscz" else None
        incoming = incoming_file.main if incoming_file else _Document(new_staves)
        try:
            score = sf.main.score
            old_parts, old_staves = score.findall("Part"), score.findall("Staff")
            new_parts = incoming.score.findall("Part")
            new_staff_elements = incoming.score.findall("Staff")
            if not new_parts:
                raise ScoreFileError(f"{new_staves.name} has no parts")
            ScoreFile.drop_collapsed(sf.main)
            ScoreFile.drop_collapsed(incoming)
            by_layout = key_changes_drawn_by_layout(sf, old_staves[0])
            bars = len(sf.bars(old_staves[0]))
            for staff in new_staff_elements:
                if len(sf.bars(staff)) != bars:
                    raise ScoreFileError(f"the new staves have {len(sf.bars(staff))} bars "
                                         f"and the score {bars}")
            names = [_long_name(p) for p in old_parts]
            if position == "first":
                index = 0
            elif position == "last":
                index = len(old_parts)
            elif position.startswith(("before:", "after:")):
                wanted = position.split(":", 1)[1].strip().casefold()
                matches = [i for i, name in enumerate(names) if name.casefold() == wanted]
                if not matches:
                    raise ScoreFileError(f"no part named {position.split(':', 1)[1]!r}; "
                                         f"the parts are {names}")
                index = matches[0] + (1 if position.startswith("after:") else 0)
            else:
                raise ScoreFileError("position is first, last, before:NAME or after:NAME")
            staves_before = sum(len(p.findall("Staff")) for p in old_parts[:index])

            for staff in new_staff_elements:
                for box in list(staff.findall("VBox")):
                    staff.remove(box)
                _strip_score_level(staff)
            taken = {int(p.get("id") or 0) for p in old_parts if (p.get("id") or "").isdigit()}
            fresh = max(taken, default=0) + 1
            for part in new_parts:
                part.set("id", str(fresh))
                fresh += 1

            moved = 0
            if staves_before == 0:
                title = old_staves[0].find("VBox")
                if title is not None:
                    old_staves[0].remove(title)
                    new_staff_elements[0].insert(0, title)
                moved = _carry_score_level(old_staves[0], new_staff_elements[0], sf)

            _join_the_family(old_parts, new_parts, index, position)
            parts = old_parts[:index] + new_parts + old_parts[index:]
            staves = (old_staves[:staves_before] + new_staff_elements
                      + old_staves[staves_before:])
            where = list(score).index(old_parts[0])
            for element in old_parts + old_staves:
                score.remove(element)
            for offset, element in enumerate(parts + staves):
                score.insert(where + offset, element)
            renumbered = {staff.get("id"): str(number)
                          for number, staff in enumerate(staves, start=1)
                          if staff in old_staves}
            for number, staff in enumerate(staves, start=1):
                staff.set("id", str(number))
            # The staves that repeat the system marks (MuseScore 4.4's "system
            # object staves") are named by staff number: follow them to theirs.
            for instance in score.findall("SystemObjects/Instance"):
                if instance.get("staffId") in renumbered:
                    instance.set("staffId", renumbered[instance.get("staffId")])
            report.changes.append({
                "added": [_long_name(p) for p in new_parts],
                "at_staff": staves_before + 1,
                "staves_now": len(staves),
                "score_marks_moved_to_the_new_first_staff": moved})
            if sf.parts:
                report.notes.append("parts extracted before this keep working and do not "
                                    "include the new instruments: extract theirs in MuseScore")
            if by_layout:
                report.notes.append(
                    "the score's style draws the double bar line before a key change only "
                    "where the change opens a system; the new staves move the system "
                    "breaks, so the double bar before the key change at bar"
                    f"{'s' if len(by_layout) > 1 else ''} "
                    f"{', '.join(str(bar) for bar in by_layout)} may come or go. Where the "
                    "page prints one, write it into the bar before as a double bar line")
            sf.save_as(target)
        finally:
            if incoming_file is not None:
                incoming_file.close()
    return report


# -- marking differences ---------------------------------------------------------------
#: The colour each kind of difference is painted in a marked copy.
DIFFERENCE_COLOURS = {
    "PITCH": (220, 0, 0), "SPELLING": (220, 0, 0), "SUBSTITUTION": (220, 0, 0),
    "EXTRA": (220, 0, 0), "DURATION": (0, 90, 230), "TIE": (230, 130, 0),
    "MARKS": (230, 130, 0),
}


def _paint(note: ET.Element, colour: tuple[int, int, int]) -> None:
    """Colour a note the way MuseScore 4 writes it: a <color> first in the <Note>."""
    for old in note.findall("color"):
        note.remove(old)
    painted = ET.Element("color", {"r": str(colour[0]), "g": str(colour[1]),
                                   "b": str(colour[2]), "a": "255"})
    note.insert(0, painted)


def mark_notes(source: Path, target: Path, marks: list[dict]) -> EditReport:
    """Colour the notes named by ``marks`` in a copy of the score.

    Each mark gives the part's position in the score (from 0), the staff within
    the part (from 1), the bar's position among the real bars (from 1), the
    offset in the bar, the written MIDI pitches to colour (empty: every note
    starting there) and the colour. Only the score is painted; its parts are
    left as they are, since the copy is for reading the differences.
    """
    report = EditReport(str(target))
    painted = 0
    unfound: list[dict] = []
    with ScoreFile.open(source) as sf:
        parts: list[list[StaffInfo]] = []
        for info in sf.staves():
            if not parts or parts[-1][0].part_id != info.part_id:
                parts.append([])
            parts[-1].append(info)
        notes_of: dict[int, list[Note]] = {}
        for mark in marks:
            if mark["part"] >= len(parts) or mark["staff"] > len(parts[mark["part"]]):
                unfound.append(mark)
                continue
            info = parts[mark["part"]][mark["staff"] - 1]
            if info.staff not in notes_of:
                notes_of[info.staff] = list(sf.notes(sf.staff_element(info.staff)))
            hit = [note for note in notes_of[info.staff]
                   if note.bar == mark["bar"] and note.at == mark["offset"]
                   and (not mark["midis"] or note.pitch - info.chromatic in mark["midis"])]
            for note in hit:
                _paint(note.element, mark["colour"])
            painted += len(hit)
            if not hit:
                unfound.append(mark)
        sf.save_as(target)
    report.changes.append({"notes_coloured": painted})
    if unfound:
        report.notes.append(f"{len(unfound)} difference(s) had no note to colour in the "
                            f"marked score (a missing note, or a rest)")
    return report


# -- taking bars out -----------------------------------------------------------------------
#: What a bar can carry that the bars after it depend on.
_CARRIED = ("KeySig", "TimeSig", "Clef", "startRepeat", "endRepeat")


def _reach(spanner: ET.Element, side: str) -> int:
    """How many bars a spanner's ``next`` (or ``prev``) end lies from this bar."""
    measures = spanner.findtext(f"{side}/location/measures")
    return int(measures) if measures else 0


def _set_reach(spanner: ET.Element, side: str, measures: int) -> None:
    """Point a spanner's ``next`` (or ``prev``) end ``measures`` bars from this bar."""
    location = spanner.find(f"{side}/location")
    if location is None:
        return
    held = location.find("measures")
    if not measures:
        if held is not None:
            location.remove(held)
        return
    if held is None:
        held = ET.Element("measures")
        location.insert(0, held)
    held.text = str(measures)


def _score_staves_of(sf: ScoreFile, document: _Document) -> list[int]:
    """For each staff of a document, the score staff it shows.

    A part can hold more than its own staff - a hidden copy of another part,
    say - so each staff is matched by the part id it carries, not by position.
    """
    score = sf.staves()
    seen: dict[str, int] = {}
    out: list[int] = []
    for info in sf.staves(document):
        nth = seen.get(info.part_id, 0)
        seen[info.part_id] = nth + 1
        matches = [s.staff for s in score if s.part_id == info.part_id]
        if nth >= len(matches):
            raise ScoreFileError(f"an extracted part holds a staff of part {info.part_id!r} "
                                 "that the score does not have: extract it again in "
                                 "MuseScore first")
        out.append(matches[nth])
    return out


def cut_bars(source: Path, target: Path, cuts: dict[int, list[tuple[int, int]]]
             ) -> EditReport:
    """The score with bars taken out of each staff, ``cuts`` naming them by staff.

    ``cuts`` maps every staff number (from 1) to the ranges of real bars, from
    1, to take out of it; each staff must lose as many bars as the others, so
    that they still line up. Most often every staff loses the same bars
    (:func:`delete_bars`). Different bars are for a staff whose music was
    entered a few bars out against the others - a repeat one part writes out
    and another plays - so each staff moves up by its own bars. Marks the
    whole score shares (rehearsal letters, tempi, repeats, breaks) live on the
    top staff and move with its bars. The parts extracted from the score lose
    the same bars as their staves. A tie, slur or hairpin crossing into the
    bars taken out from outside is refused; one reaching over them, from a bar
    before to a bar after, is shortened by the bars taken out. A key, time
    signature, clef or repeat inside them goes with them, and the reply names
    it.
    """
    report = EditReport(str(target))
    carried: list[str] = []
    with ScoreFile.open(source) as sf:
        staves = len(sf.main.score.findall("Staff"))
        if sorted(cuts) != list(range(1, staves + 1)):
            raise ScoreFileError(f"name the bars to take out of each of the {staves} staves")
        for staff, ranges in cuts.items():
            if any(first < 1 or last < first for first, last in ranges):
                raise ScoreFileError(f"staff {staff}: give each range as first and last bar, "
                                     f"from 1")
        counts = {staff: sum(last - first + 1 for first, last in ranges)
                  for staff, ranges in cuts.items()}
        if len(set(counts.values())) != 1:
            raise ScoreFileError(f"every staff must lose as many bars as the others: {counts}")
        documents = [("score", sf.main, list(range(1, staves + 1)))]
        for name, document in sf.parts.items():
            documents.append((name, document, _score_staves_of(sf, document)))
        for name, document, own in documents:
            ScoreFile.drop_collapsed(document)
            for element, score_staff in zip(document.score.findall("Staff"), own, strict=True):
                ranges = cuts[score_staff]

                def taken(number: int, ranges: list[tuple[int, int]] = ranges) -> bool:
                    return any(first <= number <= last for first, last in ranges)

                bars = ScoreFile.bars(element)
                if any(last > len(bars) for _, last in ranges):
                    raise ScoreFileError(f"the score has {len(bars)} bars")
                for number, measure in enumerate(bars, start=1):
                    inside = taken(number)
                    for spanner in measure.iter("Spanner"):
                        for side in ("next", "prev"):
                            if spanner.find(side) is None:
                                continue
                            reach = _reach(spanner, side)
                            other = number + reach
                            low, high = sorted((number, other))
                            if inside != taken(other):
                                raise ScoreFileError(
                                    f"a {spanner.get('type', 'spanner').lower()} on staff "
                                    f"{score_staff} runs from bar {low} to bar {high}, across "
                                    f"the bars taken out")
                            if inside:
                                continue
                            # both ends stay: the bars taken out between them
                            # bring the far end nearer
                            between = sum(1 for bar in range(low + 1, high) if taken(bar))
                            if between:
                                _set_reach(spanner, side,
                                           reach - between if reach > 0 else reach + between)
                    if inside:
                        if name == "score":
                            carried += [f"{tag} in bar {number} of staff {score_staff}"
                                        for tag in _CARRIED
                                        if measure.find(f".//{tag}") is not None]
                        element.remove(measure)
        sf.save_as(target)
    report.changes.append({"bars_taken_out": {str(staff): ranges
                                              for staff, ranges in cuts.items()},
                           "count": next(iter(counts.values()))})
    if carried:
        report.notes.append("went with the bars taken out: " + ", ".join(carried))
    return report


def delete_bars(source: Path, target: Path, first: int, last: int) -> EditReport:
    """The score without bars ``first`` to ``last`` (real bars, from 1), on every staff.

    For a passage entered twice or rests a part does not have: the bars go
    from every staff of the score and of every part extracted from it, so the
    music after them moves up and keeps its marks (:func:`cut_bars`).
    """
    if first < 1 or last < first:
        raise ScoreFileError("give the first and last bar to take out, from 1")
    with ScoreFile.open(source) as sf:
        staves = len(sf.main.score.findall("Staff"))
    return cut_bars(source, target, {staff: [(first, last)]
                                     for staff in range(1, staves + 1)})


# -- practice tempo ------------------------------------------------------------------------
#: MuseScore's tempo when a score marks none: 120 crotchets a minute, as it stores it.
DEFAULT_TEMPO = 2.0


def scale_tempo(source: Path, target: Path, factor: float) -> EditReport:
    """A copy of the score with every tempo multiplied by ``factor``.

    For practice audio: the same music slower (or faster), every tempo change
    kept in proportion. MuseScore stores a tempo as crotchets per second and,
    with ``followText``, re-reads it from the printed text - so the text is
    told not to be followed, or the old tempo would come back on load. A score
    with no tempo mark plays at MuseScore's default, and gets one at the start.
    The parts are scaled too, since MuseScore exports a part from its own file.
    """
    report = EditReport(str(target))
    scaled = 0
    with ScoreFile.open(source) as sf:
        for document in [sf.main, *sf.parts.values()]:
            tempos = list(document.score.iter("Tempo"))
            for tempo in tempos:
                value = tempo.find("tempo")
                if value is None:
                    continue
                value.text = f"{float(value.text or DEFAULT_TEMPO) * factor:.6g}"
                follow = tempo.find("followText")
                if follow is None:
                    follow = ET.SubElement(tempo, "followText")
                follow.text = "0"
                scaled += 1
            if not tempos:
                staves = document.score.findall("Staff")
                bars = ScoreFile.bars(staves[0]) if staves else []
                if bars:
                    mark = ET.Element("Tempo")
                    ET.SubElement(mark, "tempo").text = f"{DEFAULT_TEMPO * factor:.6g}"
                    ET.SubElement(mark, "followText").text = "0"
                    ET.SubElement(mark, "text").text = ""
                    voice_of(bars[0]).insert(0, mark)
                    scaled += 1
        sf.save_as(target)
    report.changes.append({"tempo_marks_scaled": scaled, "factor": factor})
    return report
