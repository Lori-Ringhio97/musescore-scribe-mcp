"""Read and rewrite a MuseScore file someone has already corrected by hand.

Most of the plugin builds scores. The tools that use this module work on a score
that already exists - one a musician has corrected, laid out and extracted parts
from - where a round trip through MusicXML would lose all of that. They read the
``.mscz`` itself and write a new one.

Four facts about the file shape everything here:

* **A multi-bar rest is written twice.** Each collapsed group is one extra
  ``<Measure>`` carrying ``<multiMeasureRest>``, written on top of the real bars
  it stands for. So the measure elements are not the bars: :meth:`ScoreFile.bars`
  skips the collapsed ones. They are a display cache; MuseScore rebuilds them,
  and :meth:`ScoreFile.drop_collapsed` removes them where an edit would leave
  them stale - from every staff of a score or a part at once, because the staves
  of one score share one measure list.
* **A note stores three pitches.** ``pitch`` is the sounding MIDI number,
  ``tpc`` spells it at concert pitch and ``tpc2`` spells it as written; an
  instrument's transposition is in its ``<Instrument>``.
* **A part is a second score inside the file** (an *excerpt*), whose elements
  point at the score's through ``<linkedTo>``. A part made before an edit does
  not learn about the edit, so tools that change the score change the parts too.
* **Parts keep their ids; staves are numbered by position.** An excerpt names the
  part it was made from by ``initialPartId``.

Writing is always to a new file, and :func:`checksum` lets a caller confirm the
source did not change while the edit was being made.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

from .divide import walk
from .xml_security import secure_fromstring

#: tpc numbers from -1 (F double flat) to 33 (B double sharp), in fifths.
_TPC_NAMES = ["Fbb", "Cbb", "Gbb", "Dbb", "Abb", "Ebb", "Bbb", "Fb", "Cb", "Gb", "Db",
              "Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#", "G#",
              "D#", "A#", "E#", "B#", "F##", "C##", "G##", "D##", "A##", "E##", "B##"]
_SEMITONE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_ALTER = {"bb": -2, "b": -1, "": 0, "#": 1, "##": 2}
_SHARPS = "FCGDAEB"


def _number(element: ET.Element, tag: str) -> int:
    value = element.findtext(tag)
    if value is None:
        raise ScoreFileError(f"a <{element.tag}> has no <{tag}>")
    return int(value)


def voice_of(measure: ET.Element) -> ET.Element:
    """A measure's first voice, made if the measure has none."""
    voice = measure.find("voice")
    return voice if voice is not None else ET.SubElement(measure, "voice")


class ScoreFileError(RuntimeError):
    """The file is not a MuseScore score these tools can work on."""


def checksum(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tpc_name(tpc: int) -> str:
    return _TPC_NAMES[tpc + 1]


def spelled(pitch: int, tpc: int) -> tuple[str, int, int]:
    """``(letter, alter, octave)`` of a MIDI pitch spelled by a tpc."""
    name = tpc_name(tpc)
    letter, alter = name[0], _ALTER[name[1:]]
    return letter, alter, (pitch - _SEMITONE[letter] - alter) // 12 - 1


def name_of(pitch: int, tpc: int) -> str:
    letter, alter, octave = spelled(pitch, tpc)
    return f"{letter}{'#' * max(alter, 0)}{'b' * max(-alter, 0)}{octave}"


def key_alter(fifths: int, letter: str) -> int:
    """What a key signature of ``fifths`` does to a letter: +1, -1 or 0."""
    if fifths > 0:
        return 1 if letter in _SHARPS[:fifths] else 0
    if fifths < 0:
        return -1 if letter in _SHARPS[::-1][:-fifths] else 0
    return 0


@dataclass
class Note:
    """One notehead, where it is and how it is spelled."""

    bar: int
    voice: int
    at: Fraction
    pitch: int
    tpc: int
    tpc2: int
    element: ET.Element
    chord: ET.Element
    small: bool

    @property
    def sounding(self) -> str:
        return name_of(self.pitch, self.tpc)

    def written(self, chromatic: int) -> str:
        return name_of(self.pitch - chromatic, self.tpc2)

    @property
    def printed(self) -> str | None:
        """The accidental drawn on the note, if any (``accidentalFlat`` ...)."""
        found = self.element.find("Accidental")
        return found.findtext("subtype") if found is not None else None

    @property
    def tied_out(self) -> bool:
        return any(sp.get("type") == "Tie" and sp.find("next") is not None
                   for sp in self.element.findall("Spanner"))

    @property
    def tied_in(self) -> bool:
        return any(sp.get("type") == "Tie" and sp.find("prev") is not None
                   for sp in self.element.findall("Spanner"))

    @property
    def eid(self) -> str | None:
        return self.element.findtext("eid")


@dataclass(frozen=True)
class StaffInfo:
    staff: int            # position in score order, from 1
    part_id: str
    name: str
    abbreviation: str
    chromatic: int        # sounding minus written, in semitones
    diatonic: int


class _Document:
    """One ``.mscx`` inside the file: the score itself, or a part."""

    def __init__(self, path: Path) -> None:
        self.path = path
        data = path.read_bytes()
        text = data.decode("utf-8")
        self.head = text.split("<museScore", 1)[0]
        self.root = secure_fromstring(data)
        score = self.root.find("Score")
        if score is None:
            raise ScoreFileError(f"{path.name} holds no <Score>")
        self.score: ET.Element = score

    def save(self) -> None:
        body = ET.tostring(self.root, encoding="unicode")
        self.path.write_text(self.head + body, encoding="utf-8")


def format_version(path: Path) -> tuple[int, int]:
    """The file format a ``.mscz`` or ``.mscx`` is written in: (3, 2) is MuseScore 3's."""
    path = Path(path)
    if zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as archive:
                name = next((n for n in archive.namelist()
                             if n.endswith(".mscx") and "/" not in n), None)
                if name is None:
                    raise ScoreFileError(f"{path.name} holds no MuseScore score")
                with archive.open(name) as stream:
                    head = stream.read(2000)
        except zipfile.BadZipFile as error:
            raise ScoreFileError(f"{path.name} is not a readable MuseScore file: {error}") \
                from error
    else:
        with path.open("rb") as stream:
            head = stream.read(2000)
    found = re.search(rb'<museScore version="(\d+)\.(\d+)', head)
    if found is None:
        raise ScoreFileError(f"{path.name} does not say which MuseScore format it is in")
    return int(found.group(1)), int(found.group(2))


def in_current_format(source: Path, room: Path, convert: Callable[[Path, Path], object]
                      ) -> tuple[Path, str | None]:
    """``source``, or a copy MuseScore wrote in its own format, and a note if it did.

    New staves and bars are written by the MuseScore installed here. Put into a
    file of MuseScore 3 they are read by the rules of that format, which pass
    over what they do not know - a key signature, for one, and the staff then
    has none. So such a file is first saved by MuseScore, as opening and saving
    it there would.
    """
    version = format_version(source)
    if version[0] >= 4:
        return source, None
    renewed = Path(room) / f"{Path(source).stem}-current.mscz"
    convert(Path(source), renewed)
    with ScoreFile.open(Path(source)) as old, ScoreFile.open(renewed) as new:
        if len(old.parts) != len(new.parts) or len(old.staves()) != len(new.staves()):
            raise ScoreFileError(
                f"{Path(source).name} is in the format of MuseScore {version[0]}, and "
                "converting it here would lose staves or extracted parts: open it in "
                "MuseScore, save it, and try again")
    return renewed, (f"the file was in the format of MuseScore {version[0]}; the result is in "
                     "the current format, as MuseScore writes it when it saves such a file")


class ScoreFile:
    """A ``.mscz`` opened for reading and, through :meth:`save_as`, rewriting."""

    def __init__(self, source: Path, room: Path) -> None:
        self.source = Path(source)
        self.room = room
        try:
            with zipfile.ZipFile(self.source) as archive:
                self.names = archive.namelist()
                archive.extractall(room)
        except zipfile.BadZipFile as error:
            raise ScoreFileError(f"{self.source.name} is not a readable MuseScore file "
                                 f"({error})") from error
        mains = [room / name for name in self.names
                 if name.endswith(".mscx") and "/" not in name]
        if len(mains) != 1:
            raise ScoreFileError(f"expected one score inside {self.source.name}, "
                                 f"found {len(mains)}")
        self.main = _Document(mains[0])
        self.parts = {name.split("/")[1]: _Document(room / name) for name in self.names
                      if name.startswith("Excerpts/") and name.endswith(".mscx")}

    # -- opening and saving -------------------------------------------------------
    @classmethod
    def open(cls, source: Path) -> ScoreFile:
        room = Path(tempfile.mkdtemp(prefix="mscore-file-"))
        try:
            return cls(source, room)
        except Exception:
            shutil.rmtree(room, ignore_errors=True)
            raise

    def close(self) -> None:
        shutil.rmtree(self.room, ignore_errors=True)

    def __enter__(self) -> ScoreFile:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def save_as(self, target: Path) -> Path:
        self.main.save()
        for part in self.parts.values():
            part.save()
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(target.suffix + ".partial")
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as out:
            for name in self.names:
                path = self.room / name
                if path.is_file():
                    out.write(path, name)
        partial.replace(target)
        return target

    # -- staves ----------------------------------------------------------------------
    def staves(self, document: _Document | None = None) -> list[StaffInfo]:
        """The staves in score order, each with the part and transposition it belongs to."""
        doc = document or self.main
        out: list[StaffInfo] = []
        position = 0
        for part in doc.score.findall("Part"):
            instrument = part.find("Instrument")
            for _ in part.findall("Staff"):
                position += 1
                out.append(StaffInfo(
                    staff=position, part_id=part.get("id") or "",
                    name=(instrument.findtext("longName") if instrument is not None else "") or "",
                    abbreviation=(instrument.findtext("shortName")
                                  if instrument is not None else "") or "",
                    chromatic=int((instrument.findtext("transposeChromatic")
                                   if instrument is not None else None) or 0),
                    diatonic=int((instrument.findtext("transposeDiatonic")
                                  if instrument is not None else None) or 0)))
        return out

    def staff(self, wanted: str | int, document: _Document | None = None) -> StaffInfo:
        """A staff by its number from 1, or by its part's name or abbreviation."""
        staves = self.staves(document)
        text = str(wanted).strip()
        if text.isdigit():
            number = int(text)
            if 1 <= number <= len(staves):
                return staves[number - 1]
        else:
            for info in staves:
                if text.casefold() in (info.name.casefold(), info.abbreviation.casefold()):
                    return info
        raise ScoreFileError(f"no staff {wanted!r}; the score has "
                             + ", ".join(f"{s.staff}: {s.name}" for s in staves))

    def staff_element(self, staff: int, document: _Document | None = None) -> ET.Element:
        doc = document or self.main
        element = doc.score.findall("Staff")[staff - 1]
        return element

    def part_of(self, info: StaffInfo) -> tuple[str, _Document] | None:
        """The extracted part made from this staff's part, if there is one."""
        for name, doc in self.parts.items():
            if (doc.score.findtext("initialPartId") or "") == info.part_id:
                return name, doc
        return None

    # -- bars and notes ---------------------------------------------------------------
    @staticmethod
    def bars(staff: ET.Element) -> list[ET.Element]:
        return [m for m in staff.findall("Measure") if m.find("multiMeasureRest") is None]

    @staticmethod
    def bar_length(measure: ET.Element, current: Fraction) -> Fraction:
        written = measure.get("len")
        return Fraction(written) if written else current

    def notes(self, staff: ET.Element) -> Iterator[Note]:
        length = Fraction(3, 4)
        for number, measure in enumerate(self.bars(staff), start=1):
            for time in measure.iter("TimeSig"):
                n, d = time.findtext("sigN"), time.findtext("sigD")
                if n and d:
                    length = Fraction(int(n), int(d))
            this = self.bar_length(measure, length)
            for voice_number, voice in enumerate(measure.findall("voice"), start=1):
                for at, element, _ratio in walk(voice, this):
                    if not isinstance(element, ET.Element) or element.tag != "Chord":
                        continue
                    small = element.find("small") is not None
                    for note in element.findall("Note"):
                        tpc = _number(note, "tpc")
                        out = Note(bar=number, voice=voice_number, at=at,
                                   pitch=_number(note, "pitch"), tpc=tpc,
                                   tpc2=int(note.findtext("tpc2") or tpc),
                                   element=note, chord=element, small=small)
                        yield out

    def key_fifths(self, staff: ET.Element) -> int:
        """The written key signature of a staff at its start, in fifths.

        A ``custom`` key with no accidentals - the "open" key old parts are
        transcribed in - is 0.
        """
        keys = self.written_keys(staff)
        return keys[0] if keys else 0

    def written_keys(self, staff: ET.Element) -> list[int]:
        """The written key signature in force in each real bar of a staff, in fifths.

        A key change counts from the bar it is written in. A signature standing
        after the last note of a bar is the courtesy one announcing the next
        bar's key, and is left to that bar. A key with no number - a ``custom``
        or atonal one - is 0.
        """
        shift: int | None = None
        key = 0
        length = Fraction(4, 4)
        out: list[int] = []
        for measure in self.bars(staff):
            for time in measure.iter("TimeSig"):
                n, d = time.findtext("sigN"), time.findtext("sigD")
                if n and d:
                    length = Fraction(int(n), int(d))
            this = self.bar_length(measure, length)
            for voice in measure.findall("voice"):
                for at, element, _ratio in walk(voice, this):
                    if not isinstance(element, ET.Element) or element.tag != "KeySig":
                        continue
                    if at >= this and at > 0:
                        continue                    # the courtesy before the next bar
                    if element.findtext("concertKey") is not None and \
                            element.findtext("actualKey") is None and shift is None:
                        shift = next((n.tpc2 - n.tpc for n in self.notes(staff)), 0)
                    key = _written_key(element, shift or 0)
            out.append(key)
        return out

    # -- edits shared by the tools ----------------------------------------------------
    @staticmethod
    def drop_collapsed(document: _Document) -> int:
        """Remove the multi-bar-rest display cache from every staff of a document.

        It is a cache, but not an empty one. The collapsed measure is written
        right after the *first* bar of its group, and what was set on the rest as
        a whole lives in it: a double bar line after a long rest, for one, is
        stored there and nowhere else, with the parts' copies linked to it.
        Dropping it with the cache breaks those links and loses the bar line. So
        each original (an element with no ``linkedTo``) is moved first - a bar
        line to the end of the group's last bar, anything else to the start of
        its first - keeping its id, so the links still resolve. Copies go with
        the cache.
        """
        removed = 0
        for staff in document.score.findall("Staff"):
            real: list[ET.Element] = []
            pending: list[tuple[ET.Element, int, int]] = []
            for measure in staff.findall("Measure"):
                if measure.find("multiMeasureRest") is not None:
                    span = int(measure.findtext("multiMeasureRest") or 1)
                    first = len(real) - 1
                    pending.append((measure, first, first + span - 1))
                else:
                    real.append(measure)
            for measure, first, last in pending:
                for voice in measure.findall("voice"):
                    for element in list(voice):
                        if element.tag in ("Rest", "location") or element.find("linkedTo") is not None:
                            continue
                        if element.find("eid") is None:
                            continue
                        if element.tag == "BarLine":
                            home = real[min(last, len(real) - 1)] if real else None
                            if home is not None and not ScoreFile._ends_with_barline(home):
                                voice_of(home).append(element)
                        elif first >= 0:
                            voice_of(real[first]).insert(0, element)
                staff.remove(measure)
                removed += 1
        return removed

    @staticmethod
    def _ends_with_barline(measure: ET.Element) -> bool:
        voice = measure.find("voice")
        if voice is None:
            return False
        tags = [child.tag for child in voice if child.tag not in ("location",)]
        return bool(tags) and tags[-1] == "BarLine"

    @staticmethod
    def linked_copies(document: _Document, eid: str | None) -> list[ET.Element]:
        """Every element of a part that is a copy of the score's element ``eid``."""
        if not eid:
            return []
        return [element for element in document.root.iter()
                if element.findtext("linkedTo") == eid]


def _written_key(signature: ET.Element, shift: int) -> int:
    """The written key a ``<KeySig>`` sets, in fifths; ``shift`` is written minus
    concert, in fifths, for a signature that gives the concert key only."""
    for tag in ("actualKey", "accidental"):
        value = signature.findtext(tag)
        if value is not None:
            return int(value)
    value = signature.findtext("concertKey")
    return int(value) + shift if value is not None else 0


def set_accidental(note: ET.Element, subtype: str | None, *, user: bool = True) -> None:
    """Put an accidental on a note, or take it off with ``subtype=None``.

    ``user`` marks it as placed by hand, which is what keeps MuseScore from
    removing a sign its own rules would not draw - a courtesy sign.
    """
    old = note.find("Accidental")
    if old is not None:
        note.remove(old)
    if subtype is None:
        return
    accidental = ET.Element("Accidental")
    if user:
        ET.SubElement(accidental, "role").text = "1"
    ET.SubElement(accidental, "subtype").text = subtype
    note.insert(1 if note.find("eid") is not None else 0, accidental)


SUBTYPE = {-2: "accidentalDoubleFlat", -1: "accidentalFlat", 0: "accidentalNatural",
           1: "accidentalSharp", 2: "accidentalDoubleSharp"}
