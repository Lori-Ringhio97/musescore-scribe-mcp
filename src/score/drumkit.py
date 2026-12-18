"""Change how a drum kit writes its sounds, in a MuseScore file that already exists.

A drum staff is a legend more than a staff. Where each instrument sits and what
its head looks like are the copyist's choice, and in MuseScore they are not
properties of the notes but of the part's drum kit: every ``<Drum pitch=...>``
of the ``<Instrument>`` gives its sound a ``line``, a ``head``, a default
``voice`` and a ``stem``. So a bass drum the copyist writes under the staff is
one setting, not a part to re-enter, and a player who prefers MuseScore's own
place for it is answered the same way.

Two things on the notes have to follow the kit, and this module changes them
with it:

* **a head stored on the note.** MuseScore writes ``<head>`` on a drum note
  whose head is not a plain one, so a kit changed from ``cross`` to ``normal``
  leaves every note it had already written with its cross. A head given here is
  written on the notes of that sound too (and taken off them for ``normal``);
* **the stem of a chord of that sound alone**, where a stem is given.

And one thing the kit cannot say: **which sound a stroke is.** A word under the
staff - *cerchio*, *rim*, *cross stick* - changes the sound of the strokes after
it, not their place, and a player may want those strokes written as another of
the kit's sounds from some bar on. :class:`SoundSwap` moves the notes of one
sound to another over a range of bars, taking the new sound's head.

A sound the kit lacks (a tom in the second space) is added with a line and a
name. The score's kit and the kit of the part extracted from it are changed
alike, and so are the notes in both.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from .file_tools import EditReport
from .mscore_file import ScoreFile, ScoreFileError, StaffInfo, _Document

#: MuseScore's ``<stem>`` in a drum kit: 0 lets the voice decide.
STEMS = {"auto": "0", "up": "1", "down": "2"}
_STEM_DIRECTION = {"up": "up", "down": "down"}
_HEAD = re.compile(r"^[a-z][a-z0-9-]*$")
#: A drum note's spelling does not show; MuseScore stores one, and this is the
#: one it writes for each pitch class.
_TPC = {0: 14, 1: 21, 2: 16, 3: 11, 4: 18, 5: 13, 6: 20, 7: 15, 8: 22, 9: 17, 10: 12, 11: 19}


@dataclass(frozen=True)
class KitSound:
    """What to change about one sound of the kit, or a sound to add to it.

    ``sound`` is the kit's pitch number or its name for the sound ("Bass
    Drum"). ``line`` is the staff position, 0 the top line and counting down
    in steps (the bottom line is 8, the space under the staff 9). A sound the
    kit does not have is added: give it a pitch number, a ``line`` and a
    ``name``.
    """

    sound: str
    line: int | None = None
    head: str | None = None
    stem: str | None = None
    name: str | None = None

    def checked(self) -> KitSound:
        if self.head is not None and not _HEAD.match(self.head):
            raise ScoreFileError(f"{self.head!r} is not a MuseScore notehead name "
                                 "(normal, cross, xcircle, diamond, ...)")
        if self.stem is not None and self.stem not in STEMS:
            raise ScoreFileError(f"stem is one of {sorted(STEMS)}, not {self.stem!r}")
        if self.line is not None and not -12 <= self.line <= 20:
            raise ScoreFileError(f"line {self.line} is off any staff")
        return self


@dataclass(frozen=True)
class SoundSwap:
    """The notes of one sound written as another, over a range of bars (from 1)."""

    from_sound: str
    to_sound: str
    first_bar: int = 1
    last_bar: int | None = None


def _kit(document: _Document, part_id: str | None) -> ET.Element | None:
    """The ``<Instrument>`` holding a drum kit, in the part ``part_id`` or the only one."""
    for part in document.score.findall("Part"):
        if part_id is not None and part.get("id") not in (part_id, None):
            continue
        instrument = part.find("Instrument")
        if instrument is not None and instrument.find("Drum") is not None:
            return instrument
    return None


def _drums(kit: ET.Element) -> dict[int, ET.Element]:
    return {int(drum.get("pitch") or -1): drum for drum in kit.findall("Drum")}


def _pitch(kit: ET.Element, sound: str) -> int | None:
    """The pitch of a sound named by number or by the kit's name for it."""
    text = str(sound).strip()
    if text.lstrip("-").isdigit():
        return int(text)
    for pitch, drum in _drums(kit).items():
        if (drum.findtext("name") or "").casefold() == text.casefold():
            return pitch
    return None


def _set(drum: ET.Element, tag: str, value: str) -> None:
    element = drum.find(tag)
    if element is None:
        element = ET.SubElement(drum, tag)
    element.text = value


def _apply_sound(kit: ET.Element, change: KitSound) -> tuple[int, bool]:
    """Change or add one sound in one kit; returns its pitch and whether it was added."""
    pitch = _pitch(kit, change.sound)
    drums = _drums(kit)
    if pitch is None or pitch not in drums:
        if pitch is None or change.line is None or not change.name:
            raise ScoreFileError(
                f"the kit has no sound {change.sound!r}; to add one give its pitch "
                "number, a line and a name. The kit has: "
                + ", ".join(f"{p} {d.findtext('name')}" for p, d in sorted(drums.items())))
        drum = ET.Element("Drum", {"pitch": str(pitch)})
        for tag, value in (("head", change.head or "normal"), ("line", str(change.line)),
                           ("voice", "0" if change.line <= 4 else "1"),
                           ("name", change.name),
                           ("stem", STEMS[change.stem or ("up" if change.line <= 4
                                                          else "down")])):
            ET.SubElement(drum, tag).text = value
        # in pitch order among the others, as MuseScore writes them
        lower = [d for p, d in sorted(drums.items()) if p < pitch]
        children = list(kit)
        if lower:
            index = children.index(lower[-1]) + 1
        else:
            index = children.index(kit.findall("Drum")[0])
        kit.insert(index, drum)
        return pitch, True
    drum = drums[pitch]
    if change.line is not None:
        _set(drum, "line", str(change.line))
    if change.head is not None:
        _set(drum, "head", change.head)
    if change.stem is not None:
        _set(drum, "stem", STEMS[change.stem])
    if change.name:
        _set(drum, "name", change.name)
    return pitch, False


def _write_head(note: ET.Element, head: str) -> None:
    old = note.find("head")
    if head == "normal":
        if old is not None:
            note.remove(old)
        return
    if old is None:
        old = ET.Element("head")
        anchor = note.find("tpc")
        note.insert(list(note).index(anchor) + 1 if anchor is not None else len(note), old)
    old.text = head


def _set_stem(chord: ET.Element, stem: str) -> None:
    direction = _STEM_DIRECTION.get(stem)
    old = chord.find("StemDirection")
    if direction is None:
        if old is not None:
            chord.remove(old)
        return
    if old is None:
        old = ET.Element("StemDirection")
        anchor = chord.find("durationType")
        chord.insert(list(chord).index(anchor) + 1 if anchor is not None else 0, old)
    old.text = direction


def _places(sf: ScoreFile, info: StaffInfo) -> list[tuple[str, _Document, ET.Element, ET.Element]]:
    """(name, document, kit, staff) for the score and the part extracted from it."""
    out = []
    kit = _kit(sf.main, info.part_id)
    if kit is None:
        raise ScoreFileError(f"{info.name or info.staff} is not a drum staff: its "
                             "instrument has no drum kit")
    out.append(("score", sf.main, kit, sf.staff_element(info.staff)))
    found = sf.part_of(info)
    if found is not None:
        name, document = found
        part_kit = _kit(document, None)
        staves = document.score.findall("Staff")
        if part_kit is not None and staves:
            out.append((name, document, part_kit, staves[0]))
    return out


def set_drum_kit(source, target, staff: str, sounds: list[KitSound],
                 swaps: list[SoundSwap] | None = None) -> EditReport:
    """Change, add and swap the sounds of one drum staff's kit, as a new file."""
    swaps = swaps or []
    if not sounds and not swaps:
        raise ScoreFileError("give at least one sound to change or one swap")
    sounds = [sound.checked() for sound in sounds]
    report = EditReport(str(target))
    with ScoreFile.open(source) as sf:
        info = sf.staff(staff)
        for name, _document, kit, element in _places(sf, info):
            bars = sf.bars(element)
            for change in sounds:
                pitch, added = _apply_sound(kit, change)
                heads = stems = 0
                for bar in bars:
                    for chord in bar.iter("Chord"):
                        notes = chord.findall("Note")
                        mine = [n for n in notes if n.findtext("pitch") == str(pitch)]
                        if change.head is not None:
                            for note in mine:
                                _write_head(note, change.head)
                                heads += 1
                        if change.stem is not None and mine and len(mine) == len(notes):
                            _set_stem(chord, change.stem)
                            stems += 1
                report.changes.append({"in": name, "sound": pitch, "added": added,
                                       "notes_given_the_head": heads,
                                       "chords_given_the_stem": stems})
            drums = _drums(kit)
            for swap in swaps:
                old, new = _pitch(kit, swap.from_sound), _pitch(kit, swap.to_sound)
                if old is None or new is None or new not in drums:
                    raise ScoreFileError(f"the kit has no sound {swap.to_sound!r}"
                                         if new is None or new not in drums
                                         else f"the kit has no sound {swap.from_sound!r}")
                last = swap.last_bar or len(bars)
                if not 1 <= swap.first_bar <= last <= len(bars):
                    raise ScoreFileError(f"bars {swap.first_bar}-{last} are not in a staff "
                                         f"of {len(bars)} bars")
                head = drums[new].findtext("head") or "normal"
                moved = 0
                for bar in bars[swap.first_bar - 1:last]:
                    for note in bar.iter("Note"):
                        if note.findtext("pitch") == str(old):
                            note.find("pitch").text = str(new)  # type: ignore[union-attr]
                            tpc = note.find("tpc")
                            if tpc is not None:
                                tpc.text = str(_TPC[new % 12])
                            _write_head(note, head)
                            moved += 1
                report.changes.append({"in": name, "swapped": [old, new],
                                       "bars": [swap.first_bar, last], "notes": moved})
        sf.save_as(target)
    return report
