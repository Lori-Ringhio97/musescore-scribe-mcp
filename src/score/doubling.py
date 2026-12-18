"""Give an existing line to another instrument, written the way it reads it.

Adding a saxophone section to a score that has none, or a cue staff, or a wind
band's doubling of a string part, is the same operation every time: take the
music of one staff, put it on a new staff, and write it for an instrument that
may transpose, may read a different clef, and may not reach the octave the
original sat in.

Three things have to change and one must not.

**The written spelling.** A MuseScore note stores its *sounding* pitch, the
concert spelling in ``tpc``, and the written spelling in ``tpc2``. Copying a
line to a transposing instrument therefore leaves ``pitch`` and ``tpc`` alone
and rewrites ``tpc2``, shifted by the number of fifths in the instrument's
transposition - two for a B flat instrument, three for an E flat one. The key
signature moves by the same number, which is exactly what ``actualKey`` is for.

**The accidentals.** A concert B flat is a B flat on the oboe and a C on the
soprano saxophone: the same note, and only one of them takes an accidental. So
the explicit ``<Accidental>`` elements are dropped and MuseScore prints what the
new key signature and the new spelling require. It does this reliably - removing
every accidental from a staff and re-rendering gives a pixel-identical page.

**The clef.** The new instrument reads its own, whatever the source read.

**The sounding pitch** is what must not change, except deliberately: ``octaves``
moves a line that does not fit, and nothing else does. A bassoon part handed to
an alto saxophone has to go up, because a quarter of its notes are below the
saxophone's lowest; the report says how many notes fall outside the instrument's
range so the decision is made on a count and not on a feeling.

A doubling may name more than one source. They are tried in order and the first
one that actually plays in a bar provides it, which is how a part written across
a shared desk - trombone here, tuba where the trombone rests - comes back
together on one staff.
"""

from __future__ import annotations

import copy
import json
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

from ..instruments import get_instrument_profile
from .divide import (
    MEASURE_SYSTEM,
    claim_channel,
    indent,
    is_system,
    strip_eids,
    used_channels,
    widen_brackets,
    write_archive,
)
from .mscore_file import ScoreFile
from .xml_security import secure_fromstring

#: Letters in order from C, and the semitone each stands at.
LETTERS = "CDEFGAB"
NATURAL = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
#: The tonal pitch class of each natural letter; MuseScore counts tpc in fifths
#: from F flat, so a natural C is 14 and every fifth up adds one.
TPC_NATURAL = {"F": 13, "C": 14, "G": 15, "D": 16, "A": 17, "E": 18, "B": 19}


class DoublingError(ValueError):
    """The line cannot be given to that instrument."""


@dataclass(frozen=True)
class Source:
    """A staff to take music from, and where to put it.

    ``staff`` is a staff number counting from 1, or a part name matched loosely
    (``"fagotto 1"`` finds ``Fagotto 1``). ``octaves`` moves the line to where
    the new instrument can play it.
    """

    staff: str
    octaves: int = 0


@dataclass(frozen=True)
class Doubling:
    """A new staff, the instrument that reads it, and where its music comes from."""

    name: str
    abbreviation: str
    instrument: str
    sources: tuple[Source, ...]


@dataclass
class DoublingReport:
    name: str
    instrument: str
    staff: str = ""
    lowest: int | None = None
    highest: int | None = None
    notes_written: int = 0
    below_range: int = 0
    above_range: int = 0
    outside_comfort: int = 0
    bars_from: dict[str, list[int]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def fits(self) -> bool:
        return not self.below_range and not self.above_range


def fifths_for(diatonic: int, chromatic: int) -> int:
    """The tpc shift from a concert spelling to the written one.

    MuseScore stores a transposition as written-to-sounding, so an instrument
    that sounds lower carries negative numbers; the written interval is the
    other way round.
    """
    steps = (-diatonic) % 7
    semitones = (-chromatic) % 12
    letter = LETTERS[steps]
    alter = semitones - NATURAL[letter]
    # An interval alters a letter by a couple of semitones at most; anything
    # larger is the octave wrapping round.
    if alter > 6:
        alter -= 12
    elif alter < -6:
        alter += 12
    return TPC_NATURAL[letter] + 7 * alter - 14


def sounds(measure: ET.Element) -> bool:
    return measure.find(".//Chord") is not None


def own_music(measure: ET.Element) -> ET.Element:
    """A copy of a bar with only what belongs to its staff.

    What the whole score shares - rehearsal letters, tempi, jumps, endings,
    the bar's repeats and breaks - lives on the top staff, and a copy of it on
    the new staff would print it twice.
    """
    out = copy.deepcopy(measure)
    for child in list(out):
        if child.tag in MEASURE_SYSTEM:
            out.remove(child)
    for voice in out.findall("voice"):
        for element in list(voice):
            if is_system(element):
                voice.remove(element)
    return out


def retune(measure: ET.Element, *, octaves: int, fifths: int, clef: str) -> list[int]:
    """Rewrite one bar for the new instrument. Returns the pitches it now sounds."""
    pitches: list[int] = []
    for note in measure.iter("Note"):
        sounding = note.find("pitch")
        if sounding is not None and sounding.text:
            moved = int(sounding.text) + 12 * octaves
            sounding.text = str(moved)
            pitches.append(moved)
        concert = note.findtext("tpc")
        if concert is not None:
            written = note.find("tpc2")
            if written is None:
                written = ET.SubElement(note, "tpc2")
            written.text = str(int(concert) + fifths)
        # The printed accidental follows the written spelling and the key, and
        # MuseScore works both out for itself.
        for accidental in note.findall("Accidental"):
            note.remove(accidental)
    for element in measure.iter("Clef"):
        for tag in ("concertClefType", "transposingClefType"):
            found = element.find(tag)
            if found is not None:
                found.text = clef
    for element in measure.iter("KeySig"):
        concert_key = int(element.findtext("concertKey") or 0)
        actual = element.find("actualKey")
        if fifths:
            if actual is None:
                actual = ET.Element("actualKey")
                written_key = element.find("concertKey")
                spot = (list(element).index(written_key) + 1 if written_key is not None
                        else len(element))
                element.insert(spot, actual)
            actual.text = str(concert_key + fifths)
        elif actual is not None:
            element.remove(actual)
    return pitches


def find_staff(score: ET.Element, wanted: str) -> str:
    """Resolve a staff number or a part name to a staff id."""
    staves = [sid for item in score.findall("Staff") if (sid := item.get("id"))]
    if wanted.isdigit() and wanted in staves:
        return wanted
    folded = "".join(ch for ch in wanted.casefold() if ch.isalnum())
    hits = []
    for seat, part in enumerate(score.findall("Part")):
        name = part.findtext("trackName") or ""
        tidy = "".join(ch for ch in name.casefold() if ch.isalnum())
        if tidy == folded or (len(folded) >= 3 and tidy.startswith(folded)):
            hits.append(staves[seat])
    if len(hits) == 1:
        return hits[0]
    names = [part.findtext("trackName") for part in score.findall("Part")]
    if not hits:
        raise DoublingError(f"no staff called {wanted!r}; the score has {names}")
    raise DoublingError(f"{wanted!r} matches more than one staff: {hits}")


def build_part(profile, doubling: Doubling, *, part_id: str,
               port: int, channel: int) -> ET.Element:
    """An ``<Instrument>`` block in the order MuseScore writes one."""
    part = ET.Element("Part", {"id": part_id})
    staff = ET.SubElement(part, "Staff")
    kind = ET.SubElement(staff, "StaffType", {"group": "pitched"})
    ET.SubElement(kind, "name").text = "stdNormal"
    ET.SubElement(part, "trackName").text = doubling.name
    instrument = ET.SubElement(part, "Instrument",
                               {"id": profile.musescore_instrument_id})
    ET.SubElement(instrument, "longName").text = doubling.name
    ET.SubElement(instrument, "shortName").text = doubling.abbreviation
    ET.SubElement(instrument, "trackName").text = profile.name
    # Sounding, not written: MuseScore compares these against Note.pitch.
    for tag, value in (
        ("minPitchP", profile.absolute_sounding_pitch_range.minimum),
        ("maxPitchP", profile.absolute_sounding_pitch_range.maximum),
        ("minPitchA", profile.sounding_pitch_range.minimum),
        ("maxPitchA", profile.sounding_pitch_range.maximum),
    ):
        ET.SubElement(instrument, tag).text = str(value)
    if profile.transpose.chromatic or profile.transpose.diatonic:
        ET.SubElement(instrument, "transposeDiatonic").text = str(profile.transpose.diatonic)
        ET.SubElement(instrument, "transposeChromatic").text = str(profile.transpose.chromatic)
    ET.SubElement(instrument, "instrumentId").text = profile.instrument_sound
    if profile.clefs:
        ET.SubElement(instrument, "clef").text = profile.clefs[0].sign
    channel_element = ET.SubElement(instrument, "Channel", {"name": "normal"})
    program = profile.playback.midi_program or 1
    ET.SubElement(channel_element, "program", {"value": str(program - 1)})
    ET.SubElement(channel_element, "synti").text = "Fluid"
    ET.SubElement(channel_element, "midiPort").text = str(port)
    ET.SubElement(channel_element, "midiChannel").text = str(channel)
    return part


def add_doublings(tree: ET.ElementTree, doublings: list[Doubling], *,
                  after: str) -> list[DoublingReport]:
    """Add one staff per doubling, all of them after the staff named by ``after``.

    Every staff is built from the score as it stands, so the sources keep the
    numbers the caller gave them however many staves are being inserted.
    """
    root = tree.getroot()
    score = root.find("Score") if root is not None else None
    if score is None:
        raise DoublingError("not a MuseScore score")
    parts = score.findall("Part")
    staves = [item for item in score.findall("Staff") if item.get("id")]
    if len(parts) != len(staves):
        raise DoublingError("this score has a part spanning several staves; add it by hand")
    order = [item.get("id") for item in staves]
    seat = order.index(find_staff(score, after))
    # A file saved with multi-bar rests shown holds each collapsed rest as one
    # more <Measure>: a display cache, which MuseScore rebuilds with the new
    # staff in it. Counted, it would put the report's bar numbers out.
    ScoreFile.drop_collapsed(SimpleNamespace(score=score))  # type: ignore[arg-type]
    bars = len(staves[0].findall("Measure"))

    taken = used_channels(score)
    next_id = max(int(part.get("id") or 0) for part in parts) + 1
    built: list[tuple[ET.Element, ET.Element, DoublingReport]] = []

    for doubling in doublings:
        try:
            profile = get_instrument_profile(doubling.instrument)
        except KeyError as error:
            raise DoublingError(f"no instrument {doubling.instrument!r} in the catalog; "
                                "search_instruments lists them") from error
        fifths = fifths_for(profile.transpose.diatonic, profile.transpose.chromatic)
        clef = profile.clefs[0].sign if profile.clefs else "G"
        report = DoublingReport(name=doubling.name, instrument=profile.id)
        picked = [(source, staves[order.index(find_staff(score, source.staff))])
                  for source in doubling.sources]
        for source, body in picked:
            if len(body.findall("Measure")) != bars:
                raise DoublingError(
                    f"{doubling.name}: source {source.staff} has "
                    f"{len(body.findall('Measure'))} bars, the score has {bars}")
        staff = ET.Element("Staff")
        pitches: list[int] = []
        for number in range(bars):
            chosen = next((pair for pair in picked if sounds(pair[1].findall("Measure")[number])),
                          picked[0])
            source, body = chosen
            measure = own_music(body.findall("Measure")[number])
            found = retune(measure, octaves=source.octaves, fifths=fifths, clef=clef)
            if found:
                report.bars_from.setdefault(source.staff, []).append(number + 1)
                pitches.extend(found)
            staff.append(measure)
        strip_eids(staff)

        report.notes_written = len(pitches)
        if pitches:
            report.lowest, report.highest = min(pitches), max(pitches)
            absolute = profile.absolute_sounding_pitch_range
            comfortable = profile.sounding_pitch_range or absolute
            if absolute is not None:
                report.below_range = sum(1 for p in pitches if p < absolute.minimum)
                report.above_range = sum(1 for p in pitches if p > absolute.maximum)
            if comfortable is not None:
                report.outside_comfort = sum(
                    1 for p in pitches
                    if p < comfortable.minimum or p > comfortable.maximum)
            if not report.fits() and absolute is not None:
                report.notes.append(
                    f"{report.below_range + report.above_range} notes outside "
                    f"{profile.name}'s range ({absolute.minimum}-{absolute.maximum}); "
                    f"try another octave")
        port, number = claim_channel(taken)
        part = build_part(profile, doubling, part_id=str(next_id),
                          port=port, channel=number)
        next_id += 1
        built.append((part, staff, report))

    # A bracket reaching across the insertion point has to grow by one for each
    # staff added; the parts list is still the original one here, so each pass
    # sees the same brackets and adds one more.
    for _ in built:
        widen_brackets(parts, seat)
    # Parts first, then the staves, each as a contiguous block: the sources
    # above keep their places and everything below simply moves down.
    at = list(score).index(parts[seat])
    for offset, (part, _staff, _report) in enumerate(built):
        score.insert(at + 1 + offset, part)
    at = list(score).index(staves[seat])
    for offset, (_part, staff, _report) in enumerate(built):
        score.insert(at + 1 + offset, staff)
    renumbered = {item.get("id"): str(index)
                  for index, item in enumerate(score.findall("Staff"), 1)
                  if any(item is old for old in staves)}
    for index, item in enumerate(score.findall("Staff"), 1):
        item.set("id", str(index))
    # The staves that repeat the system marks (MuseScore 4.4's "system object
    # staves") are named by staff number: follow them to theirs.
    for instance in score.findall("SystemObjects/Instance"):
        if instance.get("staffId") in renumbered:
            instance.set("staffId", renumbered[instance.get("staffId")])
    for _part, staff, report in built:
        report.staff = staff.get("id") or ""
    return [report for _part, _staff, report in built]


def add_doubling_file(source: Path, target: Path, *, doublings: list[Doubling],
                      after: str) -> list[DoublingReport]:
    """Add the doublings to a ``.mscz`` and write a new one."""
    with tempfile.TemporaryDirectory() as scratch:
        room = Path(scratch)
        try:
            with zipfile.ZipFile(source) as archive:
                names = archive.namelist()
                archive.extractall(room)
        except zipfile.BadZipFile as error:
            raise DoublingError(f"{source.name} is not a readable MuseScore file "
                                f"({error})") from error
        # The score's own .mscx is the one at the top; a part's is under
        # Excerpts/ and keeps working, since its staves are untouched.
        inner = [room / name for name in names if name.endswith(".mscx") and "/" not in name]
        if len(inner) != 1:
            raise DoublingError(
                f"expected one score inside {source.name}, found {len(inner)}")
        mscx = inner[0]
        tree = ET.ElementTree(secure_fromstring(mscx.read_bytes()))
        reports = add_doublings(tree, doublings, after=after)
        indent(tree.getroot())
        tree.write(mscx, encoding="UTF-8", xml_declaration=True)

        mixer = room / "audiosettings.json"
        if mixer.exists():
            seed_mixer(mixer, tree, [report.name for report in reports])

        write_archive(room, names, target)
    return reports


def seed_mixer(mixer: Path, tree: ET.ElementTree, names: list[str]) -> None:
    """Give each new part a mixer track, copied from one the score already has."""
    root = tree.getroot()
    score = root.find("Score") if root is not None else None
    if score is None:
        return
    data = json.loads(mixer.read_text(encoding="utf-8"))
    tracks = data.get("tracks") or []
    if not tracks:
        return
    template = tracks[0]
    known = {str(item.get("partId")) for item in tracks}
    for part in score.findall("Part"):
        if (part.findtext("trackName") or "") not in names:
            continue
        ident = part.get("id") or ""
        if ident in known:
            continue
        clone = copy.deepcopy(template)
        clone["partId"] = ident
        instrument = part.find("Instrument")
        if instrument is not None:
            clone["instrumentId"] = instrument.get("id")
        tracks.append(clone)
    mixer.write_text(json.dumps(data, indent=4))


__all__ = [
    "Doubling",
    "DoublingError",
    "DoublingReport",
    "Source",
    "add_doubling_file",
    "add_doublings",
    "build_part",
    "fifths_for",
    "find_staff",
    "retune",
]
