"""MusicXML 4 score-partwise import and compressed MXL support.

The importer intentionally targets deterministic round-tripping of the canonical
schema rather than every vendor extension in the MusicXML ecosystem. Unknown
extension elements are ignored; supported musical semantics are preserved.
"""

from __future__ import annotations

import re
import uuid
import zipfile
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal
from xml.etree import ElementTree as ET

from ..instruments import get_instrument_profile
from ..models import (
    BarlineSpec,
    BeamSpec,
    ClefSpec,
    DirectionSpec,
    EndingSpec,
    EventSpec,
    FiguredBassItemSpec,
    FiguredBassSpec,
    HarmonySpec,
    InstrumentChangeSpec,
    KeySignatureSpec,
    LyricSpec,
    MeasureSpec,
    PartGroupSpec,
    PartSpec,
    PitchSpec,
    RepeatSpec,
    ScoreSpec,
    SpannerMark,
    StaffSpec,
    TimeSignatureSpec,
    TransposeSpec,
    TupletSpec,
    UnpitchedSpec,
    normalize_measure_identity,
)
from ..percussion import display_to_line, sound_from_musicxml
from ..swing import STRAIGHT, from_parts
from .musicxml import event_notated_fraction
from .xml_security import (
    read_musicxml_bytes,
    safe_archive_name,
    secure_fromstring,
    strip_namespaces,
)

_NOTE_TYPES: dict[str, Fraction] = {
    "maxima": Fraction(8, 1),
    "long": Fraction(4, 1),
    "breve": Fraction(2, 1),
    "whole": Fraction(1, 1),
    "half": Fraction(1, 2),
    "quarter": Fraction(1, 4),
    "eighth": Fraction(1, 8),
    "16th": Fraction(1, 16),
    "32nd": Fraction(1, 32),
    "64th": Fraction(1, 64),
    "128th": Fraction(1, 128),
    "256th": Fraction(1, 256),
    "512th": Fraction(1, 512),
    "1024th": Fraction(1, 1024),
}


def _strip_namespaces(root: ET.Element) -> ET.Element:
    return strip_namespaces(root)


def _text(element: ET.Element | None, default: str | None = None) -> str | None:
    if element is None or element.text is None:
        return default
    value = element.text.strip()
    return value if value else default


def _int(element: ET.Element | None, default: int = 0) -> int:
    value = _text(element)
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


def _float(element: ET.Element | None, default: float = 0.0) -> float:
    value = _text(element)
    try:
        return float(value) if value is not None else default
    except ValueError:
        return default


def _float_attr(element: ET.Element, name: str, default: float = 0.0) -> float:
    value = element.get(name)
    try:
        return float(value) if value is not None else default
    except ValueError:
        return default


def _frac(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


def _ticks_to_whole(ticks: int, divisions: int) -> Fraction:
    return Fraction(ticks, max(1, divisions) * 4)


def _dot_multiplier(dots: int) -> Fraction:
    multiplier = Fraction(1, 1)
    piece = Fraction(1, 2)
    for _ in range(max(0, dots)):
        multiplier += piece
        piece /= 2
    return multiplier


def _notated_fraction(note: ET.Element, dots: int = 0) -> Fraction | None:
    """Return the *undotted* value of the printed note type.

    ``EventSpec.notated_duration`` stores the bare note-type value, because the
    exporter derives the printed type from it and writes the augmentation dots
    separately. Folding the dots in here would make a dotted note round-trip to
    a longer note type.
    """
    note_type = _text(note.find("type"))
    return _NOTE_TYPES.get(note_type or "")


def _type_from_duration(duration: Fraction, note: ET.Element) -> tuple[Fraction | None, int]:
    """The note type and dots a note written without ``<type>`` is drawn with.

    MusicXML makes ``<type>`` optional, and some writers leave it out (a
    recogniser's output, for one). A plain value is taken as it is, as before;
    a duration that is not one is matched, undoing any tuplet, to a dotted
    value - 3/8 is a dotted quarter, not a note type of 3/8 that no exporter
    can write. A rest marked as filling its measure keeps no type.
    """
    time_mod = note.find("time-modification")
    if time_mod is not None:
        actual = _int(time_mod.find("actual-notes"), 0)
        normal = _int(time_mod.find("normal-notes"), 0)
        if actual >= 2 and normal >= 1:
            duration = duration * Fraction(actual, normal)
    for dots in range(4):
        base = duration / _dot_multiplier(dots)
        if base in _NOTE_TYPES.values():
            return base, dots
    return None, 0


def _occurrences(keys: list) -> list[tuple]:
    """Each key with how many times it has come before: a repeated label stays apart."""
    seen: dict = {}
    out = []
    for key in keys:
        out.append((key, seen.get(key, 0)))
        seen[key] = seen.get(key, 0) + 1
    return out


def _measure_identity(raw: str | None, physical_index: int) -> tuple[int, str | None]:
    """Split a MusicXML measure label into a numeric number and a printed label.

    MusicXML's ``number`` attribute is the printed label, which is free text:
    ``0`` for a pickup, ``1a``/``1b`` for a split measure, ``42A`` for a
    suffixed one. The numeric part becomes the measure number used for ordinary
    addressing, and the label is preserved verbatim so export reproduces the
    source exactly.
    """
    if raw is None:
        return physical_index, None
    label = raw.strip()
    if not label:
        return physical_index, None
    match = re.match(r"^\s*(\d+)", label)
    number = int(match.group(1)) if match else physical_index
    return number, label


def _parse_pitch(note: ET.Element) -> PitchSpec | None:
    pitch = note.find("pitch")
    if pitch is None:
        return None
    step = (_text(pitch.find("step"), "C") or "C").upper()
    alter = _int(pitch.find("alter"), 0)
    octave = _int(pitch.find("octave"), 4)
    return PitchSpec(step=step, alter=alter, octave=octave)  # type: ignore[arg-type]


def _parse_unpitched(
    note: ET.Element, instrument_map: dict[str, dict[str, Any]] | None = None
) -> UnpitchedSpec | None:
    value = note.find("unpitched")
    if value is None:
        return None
    step = (_text(value.find("display-step"), "C") or "C").upper()
    octave = _int(value.find("display-octave"), 5)
    instrument = note.find("instrument")
    instrument_id = instrument.get("id") if instrument is not None else None
    info = (instrument_map or {}).get(instrument_id or "", {})
    midi_unpitched = info.get("midi_unpitched")
    # MusicXML has no field for a sound id, so recover it from the playback note
    # and the instrument's name and sound. Losing it would let the next
    # normalization pass replace this stroke with the part's default one.
    sound = sound_from_musicxml(
        name=info.get("name"),
        instrument_sound=info.get("sound"),
        midi_note=(midi_unpitched - 1) if isinstance(midi_unpitched, int) else None,
    )
    return UnpitchedSpec(
        display_step=step,  # type: ignore[arg-type]
        display_octave=octave,
        instrument_id=instrument_id,
        sound_id=sound.id if sound is not None else None,
        percussion_name=info.get("name"),
        technique=sound.technique if sound is not None else None,
        notehead=_text(note.find("notehead")),
        stem=_text(note.find("stem")),  # type: ignore[arg-type]
        staff_line=display_to_line(step, octave),  # type: ignore[arg-type]
        midi_unpitched=midi_unpitched,
    )


def _notehead_filled(note: ET.Element, unpitched: object | None) -> bool | None:
    """Whether the file says the head is filled; None when it leaves it open."""
    if unpitched is not None:
        return None
    element = note.find("notehead")
    if element is None or element.get("filled") is None:
        return None
    return element.get("filled") == "yes"


def _spanner_mark(element: ET.Element) -> SpannerMark:
    value = element.get("type", "start")
    if value == "let-ring":
        value = "start"
    if value not in {"start", "stop", "continue"}:
        value = "start"
    return SpannerMark(
        type=value,  # type: ignore[arg-type]
        number=max(1, int(element.get("number", "1") or "1")),
        line_type=element.get("line-type"),  # type: ignore[arg-type]
        text=element.get("text"),
    )


def _parse_note_notations(note: ET.Element, event: EventSpec,
                          pitch: PitchSpec | None = None) -> None:
    notations = note.find("notations")
    if notations is None:
        return
    # A tie belongs to the note it is printed on, which matters for a chord:
    # the page can tie one of its notes and move the others, and reading every
    # <tied> onto the event would tie them all.
    target = pitch.ties if pitch is not None else event.ties
    for tied in notations.findall("tied"):
        t = tied.get("type")
        if t in {"start", "stop"} and t not in target:
            target.append(t)  # type: ignore[arg-type]
    event.slurs.extend(_spanner_mark(item) for item in notations.findall("slur"))
    event.glissandi.extend(_spanner_mark(item) for item in notations.findall("glissando"))
    for fermata in notations.findall("fermata"):
        # In MusicXML the fermata *shape* is the element text; the ``type``
        # attribute is the orientation ("upright"/"inverted"), which is not a
        # shape and must not be read as one.
        value = _text(fermata) or "normal"
        if value in {"normal", "angled", "square", "double-angled", "double-square"}:
            event.fermata = value  # type: ignore[assignment]
    if notations.find("arpeggiate") is not None:
        event.arpeggiate = True
    articulations = notations.find("articulations")
    if articulations is not None:
        event.articulations.extend(child.tag for child in articulations)
    technical = notations.find("technical")
    if technical is not None:
        for child in technical:
            if child.tag == "fingering":
                # the finger of this note of the chord, as printed
                finger = (_text(child) or "").strip()
                owner = pitch if pitch is not None else (
                    event.pitches[-1] if event.pitches else None)
                if owner is not None and re.fullmatch(r"\(?[0-5]{1,3}\)?", finger):
                    owner.fingering = " ".join(filter(None, (owner.fingering, finger)))
                continue
            if child.tag == "other-technical":
                name = _text(child)
                if name:
                    event.technical.append(name)
            elif child.tag not in event.technical:
                event.technical.append(child.tag)
    ornaments = notations.find("ornaments")
    if ornaments is not None:
        for child in ornaments:
            if child.tag == "wavy-line":
                event.wavy_lines.append(_spanner_mark(child))
            elif child.tag == "tremolo":
                try:
                    event.tremolo = int(_text(child, "1") or "1")
                except ValueError:
                    pass
            else:
                event.ornaments.append(child.tag)
    tuplet_marks = notations.findall("tuplet")
    event.tuplet_marks.extend(_spanner_mark(item) for item in tuplet_marks)
    # bracket/show-number live on the tuplet notation's start mark in MusicXML,
    # while the canonical model describes the tuplet on every note of the group.
    # The values are read here and propagated over the group afterwards.
    for item in tuplet_marks:
        if item.get("type") != "start" or event.tuplet is None:
            continue
        bracket = item.get("bracket")
        show_number = item.get("show-number")
        placement = item.get("placement")
        if bracket in {"yes", "no"}:
            event.tuplet.bracket = bracket == "yes"
        if show_number in {"actual", "both", "none"}:
            event.tuplet.show_number = show_number  # type: ignore[assignment]
        if placement in {"above", "below"}:
            event.tuplet.placement = placement  # type: ignore[assignment]


def _parse_lyrics(note: ET.Element) -> list[LyricSpec]:
    result: list[LyricSpec] = []
    for lyric in note.findall("lyric"):
        # Syllables an elision joins on one note are texts of their own,
        # (text, elision, text): the lyric is all of them, as printed, "a‿e".
        # An empty elision is drawn as an undertie.
        parts: list[str] = []
        elision: str | None = None
        for item in lyric:
            if item.tag == "text":
                parts.append(_text(item) or "")
            elif item.tag == "elision" and parts:
                sign = item.text or "\u203f"
                elision = elision or sign
                parts.append(sign)
        text = "".join(parts)
        if not text or not parts[0]:
            continue
        number_raw = lyric.get("number", "1")
        try:
            number = max(1, min(16, int(number_raw)))
        except ValueError:
            number = 1
        extend = lyric.find("extend")
        result.append(
            LyricSpec(
                text=text,
                number=number,
                syllabic=_text(lyric.find("syllabic")),  # type: ignore[arg-type]
                extend=extend.get("type") if extend is not None else None,  # type: ignore[arg-type]
                elision=elision,
            )
        )
    return result


_ENCLOSURES = frozenset({"rectangle", "square", "circle", "oval", "bracket", "triangle",
                         "diamond", "none"})


def _text_format(element: ET.Element) -> dict[str, Any]:
    """The look a <words> or <rehearsal> states: style, weight, size and frame.

    The writer states them, and a box round "Fine" or a circle round a
    rehearsal letter is part of the page; reading only the text would lose them
    in every round trip through the model.
    """
    found: dict[str, Any] = {}
    if element.get("font-style") in {"normal", "italic"}:
        found["font_style"] = element.get("font-style")
    if element.get("font-weight") in {"normal", "bold"}:
        found["font_weight"] = element.get("font-weight")
    size = _float_attr(element, "font-size", 0.0)
    if size and float(size).is_integer() and 1 <= size <= 22:
        found["size"] = int(size)
    if element.get("enclosure") in _ENCLOSURES:
        found["enclosure"] = element.get("enclosure")
    return found


def _parse_direction(direction: ET.Element, cursor_ticks: int, divisions: int) -> list[DirectionSpec]:
    result: list[DirectionSpec] = []
    offset_ticks = _int(direction.find("offset"), 0)
    offset = _frac(_ticks_to_whole(max(0, cursor_ticks + offset_ticks), divisions))
    staff = max(1, _int(direction.find("staff"), 1))
    voice_value = _int(direction.find("voice"), 0)
    voice = voice_value if 1 <= voice_value <= 4 else None
    # MusicXML allows only "above" and "below"; anything else is discarded
    # rather than passed through as an unvalidated string.
    raw_placement = direction.get("placement")
    placement: Literal["above", "below"] | None = (
        raw_placement if raw_placement in {"above", "below"} else None  # type: ignore[assignment]
    )
    raw_system = direction.get("system")
    system: Literal["none", "only-top", "also-top"] | None = (
        raw_system if raw_system in {"none", "only-top", "also-top"} else None  # type: ignore[assignment]
    )
    for dtype in direction.findall("direction-type"):
        words = dtype.find("words")
        if words is not None and _text(words):
            result.append(DirectionSpec(kind="words", offset=offset, staff=staff, voice=voice, placement=placement, system=system, value=_text(words), **_text_format(words)))
        rehearsal = dtype.find("rehearsal")
        if rehearsal is not None and _text(rehearsal):
            framed = {key: value for key, value in _text_format(rehearsal).items()
                      if key == "enclosure"}
            result.append(DirectionSpec(kind="rehearsal", offset=offset, staff=staff, voice=voice, placement=placement, system=system, value=_text(rehearsal), **framed))
        dynamics = dtype.find("dynamics")
        if dynamics is not None and list(dynamics):
            result.append(DirectionSpec(kind="dynamic", offset=offset, staff=staff, voice=voice, placement=placement, system=system, value=next(iter(dynamics)).tag))
        wedge = dtype.find("wedge")
        if wedge is not None:
            value = wedge.get("type", "stop")
            if value in {"crescendo", "diminuendo", "stop", "continue"}:
                result.append(DirectionSpec(kind="wedge", offset=offset, staff=staff, voice=voice, placement=placement, system=system, value=value, number=max(1, int(wedge.get("number", "1") or "1")), spread=_float_attr(wedge, "spread", 0.0) or None))
        octave = dtype.find("octave-shift")
        if octave is not None:
            value = octave.get("type", "stop")
            if value in {"up", "down", "stop", "continue"}:
                result.append(DirectionSpec(kind="octave_shift", offset=offset, staff=staff, voice=voice, placement=placement, system=system, value=value, number=max(1, int(octave.get("number", "1") or "1")), size=int(octave.get("size", "8") or "8")))
        pedal = dtype.find("pedal")
        if pedal is not None:
            value = pedal.get("type", "start")
            if value in {"start", "stop", "change", "continue", "resume", "sostenuto"}:
                result.append(DirectionSpec(kind="pedal", offset=offset, staff=staff, voice=voice, placement=placement, system=system, value=value, number=max(1, int(pedal.get("number", "1") or "1"))))
        dashes = dtype.find("dashes")
        if dashes is not None:
            value = dashes.get("type", "start")
            if value in {"start", "stop", "continue"}:
                result.append(DirectionSpec(kind="dashes", offset=offset, staff=staff, voice=voice, placement=placement, system=system, value=value, number=max(1, int(dashes.get("number", "1") or "1"))))
        bracket = dtype.find("bracket")
        if bracket is not None:
            value = bracket.get("type", "start")
            if value in {"start", "stop", "continue"}:
                result.append(DirectionSpec(kind="bracket", offset=offset, staff=staff, voice=voice, placement=placement, system=system, value=value, number=max(1, int(bracket.get("number", "1") or "1")), line_type=bracket.get("line-type")))  # type: ignore[arg-type]
        if dtype.find("segno") is not None:
            result.append(DirectionSpec(kind="segno", offset=offset, staff=staff, voice=voice, placement=placement, system=system))
        if dtype.find("coda") is not None:
            result.append(DirectionSpec(kind="coda", offset=offset, staff=staff, voice=voice, placement=placement, system=system))
        metro = dtype.find("metronome")
        if metro is not None:
            bpm = _float(metro.find("per-minute"), 0.0)
            if bpm > 0:
                beat_unit = _text(metro.find("beat-unit"), "quarter") or "quarter"
                # A dotted metronome mark changes the tempo: "dotted quarter =
                # 72" is 108 quarter notes per minute. Dropping the dots would
                # silently rewrite the tempo, so they are counted here.
                dots = min(3, len(metro.findall("beat-unit-dot")))
                result.append(
                    DirectionSpec(
                        kind="tempo",
                        offset=offset,
                        staff=staff,
                        voice=voice,
                        placement=placement,
                        system=system,
                        bpm=bpm,
                        beat_unit=beat_unit,
                        beat_unit_dots=dots,
                        show_metronome=False if metro.get("print-object") == "no" else None,
                    )
                )
    texts = [item for item in result if item.kind == "words"]
    marks = [item for item in result if item.kind == "tempo" and not item.value]
    if len(texts) == 1 and len(marks) == 1:
        # "Moderato" and its metronome mark in one direction are one tempo
        # text, which is how the writer puts them and how MuseScore reads them:
        # kept apart, the words would come back as staff text beside a bare mark
        mark = marks[0]
        result[result.index(mark)] = DirectionSpec.model_validate(
            {**mark.model_dump(), "value": texts[0].value})
        result.remove(texts[0])
    sound = direction.find("sound")
    if sound is not None and sound.get("tempo"):
        try:
            bpm = float(sound.get("tempo", "0"))
        except ValueError:
            bpm = 0
        texts = [item for item in result if item.kind == "words"]
        if bpm > 0 and not any(item.kind == "tempo" for item in result) and len(texts) == 1:
            # "Allegro moderato" printed with a tempo that plays and no mark:
            # one tempo text, as MuseScore writes it and the page shows it
            result[result.index(texts[0])] = DirectionSpec.model_validate(
                {**texts[0].model_dump(), "kind": "tempo", "bpm": bpm,
                 "show_metronome": False})
        elif bpm > 0 and not any(item.kind == "tempo" for item in result):
            result.append(DirectionSpec(kind="tempo", offset=offset, staff=staff, voice=voice, placement=placement, system=system, bpm=bpm))
    swing = sound.find("swing") if sound is not None else None
    if swing is not None and result:
        # the swing goes with the words or the tempo that ask for it
        ratio, unit = _swing(swing)
        carrier = next((item for item in result if item.kind in ("words", "tempo")),
                       result[0])
        result[result.index(carrier)] = DirectionSpec.model_validate(
            {**carrier.model_dump(), "swing": ratio, "swing_unit": unit})
    return result


def _swing(swing: ET.Element) -> tuple[int, Literal["eighth", "16th"]]:
    """A ``<swing>``'s ratio and the note it swings."""
    unit: Literal["eighth", "16th"] = (
        "16th" if _text(swing.find("swing-type")) == "16th" else "eighth")
    if swing.find("straight") is not None:
        return STRAIGHT, unit
    ratio = from_parts(_float(swing.find("first"), 0.0), _float(swing.find("second"), 0.0))
    return min(80, max(STRAIGHT, ratio)), unit


def _parse_harmony(harmony: ET.Element, cursor_ticks: int, divisions: int) -> HarmonySpec | None:
    root = harmony.find("root")
    if root is None:
        return None
    root_step = (_text(root.find("root-step")) or "C").upper()
    bass = harmony.find("bass")
    offset_ticks = _int(harmony.find("offset"), 0)
    kind = harmony.find("kind")
    return HarmonySpec(
        offset=_frac(_ticks_to_whole(max(0, cursor_ticks + offset_ticks), divisions)),
        root_step=root_step,  # type: ignore[arg-type]
        root_alter=_int(root.find("root-alter"), 0),
        kind=_text(kind, "major") or "major",
        kind_text=kind.get("text") if kind is not None else None,
        bass_step=((_text(bass.find("bass-step")) or "").upper() if bass is not None else None) or None,  # type: ignore[arg-type]
        bass_alter=_int(bass.find("bass-alter"), 0) if bass is not None else 0,
        staff=max(1, _int(harmony.find("staff"), 1)),
        placement=harmony.get("placement"),  # type: ignore[arg-type]
    )


def _parse_figured_bass(
    element: ET.Element, cursor_ticks: int, divisions: int
) -> FiguredBassSpec | None:
    figures: list[FiguredBassItemSpec] = []
    for figure in element.findall("figure"):
        prefix = _text(figure.find("prefix"))
        number = _text(figure.find("figure-number"))
        suffix = _text(figure.find("suffix"))
        if not any((prefix, number, suffix)):
            continue
        figures.append(
            FiguredBassItemSpec(
                prefix=prefix,
                figure_number=number,
                suffix=suffix,
                extend=figure.find("extend") is not None,
            )
        )
    if not figures:
        return None
    duration_ticks = _int(element.find("duration"), 0)
    return FiguredBassSpec(
        offset=_frac(_ticks_to_whole(max(0, cursor_ticks), divisions)),
        duration=(
            _frac(_ticks_to_whole(duration_ticks, divisions)) if duration_ticks > 0 else None
        ),
        staff=1,
        parentheses=element.get("parentheses") == "yes",
        figures=figures,
    )


def _parse_barline(element: ET.Element) -> BarlineSpec:
    repeat_el = element.find("repeat")
    repeat = None
    if repeat_el is not None and repeat_el.get("direction") in {"forward", "backward"}:
        times = repeat_el.get("times")
        repeat = RepeatSpec(
            direction=repeat_el.get("direction"),  # type: ignore[arg-type]
            times=int(times) if times and times.isdigit() else None,
            winged=repeat_el.get("winged"),  # type: ignore[arg-type]
        )
    ending_el = element.find("ending")
    ending = None
    if ending_el is not None and ending_el.get("number") and ending_el.get("type") in {"start", "stop", "discontinue"}:
        ending = EndingSpec(number=ending_el.get("number", "1"), type=ending_el.get("type"), text=_text(ending_el))  # type: ignore[arg-type]
    return BarlineSpec(
        location=element.get("location", "right"),  # type: ignore[arg-type]
        style=_text(element.find("bar-style")),  # type: ignore[arg-type]
        repeat=repeat,
        ending=ending,
        fermata=_text(element.find("fermata")),
    )


def _selected_instruments(sound: ET.Element) -> list[tuple[str, str | None]]:
    """The instruments a ``<sound>`` selects, with the sound it names for each.

    MusicXML 4.0 writes the change as ``<instrument-change id>``, and that is
    what MuseScore exports; ``<instrument id>`` is the form this server wrote
    before, and is still read so that its own files keep their changes.
    """
    selected: list[tuple[str, str | None]] = []
    for item in sound.findall("instrument-change"):
        if item.get("id"):
            selected.append((str(item.get("id")), _text(item.find("instrument-sound"))))
    for item in sound.findall("instrument"):
        if item.get("id"):
            selected.append((str(item.get("id")), None))
    return selected


def _instrument_change(
    xml_instrument_id: str,
    named_sound: str | None,
    instrument_map: dict[str, dict[str, Any]] | None,
    *,
    at_ticks: int,
    divisions: int,
    staff: int,
) -> InstrumentChangeSpec:
    info = (instrument_map or {}).get(xml_instrument_id, {})
    instrument_name = info.get("name") or xml_instrument_id
    instrument_sound = info.get("sound") or named_sound
    canonical_id = instrument_name
    change_transpose = None
    for candidate in (instrument_sound, instrument_name):
        if not candidate:
            continue
        try:
            profile = get_instrument_profile(str(candidate))
        except (KeyError, ValueError):
            continue
        canonical_id = profile.id
        change_transpose = profile.transpose.model_copy(deep=True) if profile.transpose else None
        if not instrument_sound:
            instrument_sound = profile.musicxml_instrument_id
        break
    return InstrumentChangeSpec(
        offset=_frac(_ticks_to_whole(max(0, at_ticks), divisions)),
        staff=staff,
        instrument_id=str(canonical_id),
        instrument_name=str(instrument_name),
        instrument_sound=instrument_sound,
        transpose=change_transpose,
    )


def _names_the_instrument(direction: DirectionSpec, change: InstrumentChangeSpec) -> bool:
    """Whether a word printed where an instrument changes is that change's label.

    MuseScore writes the change as a ``<sound>`` of its own and its text as an
    ordinary words direction beside it - "English Horn", or "To English Horn"
    for a change made in MuseScore.
    """
    if direction.kind != "words" or not direction.value:
        return False
    words = " ".join(direction.value.split()).casefold()
    names = {" ".join(name.split()).casefold()
             for name in (change.instrument_name, change.instrument_id) if name}
    return any(name and name in words for name in names)


def _parse_measure(
    element: ET.Element,
    *,
    number: int,
    display_number: str | None = None,
    current_divisions: int,
    current_time: TimeSignatureSpec,
    current_key: KeySignatureSpec,
    staves: int,
    instrument_map: dict[str, dict[str, Any]] | None = None,
) -> tuple[
    MeasureSpec,
    int,
    TimeSignatureSpec,
    KeySignatureSpec,
    int,
    TransposeSpec | None,
    dict[int, StaffSpec],
]:
    measure = MeasureSpec(
        number=number,
        display_number=display_number,
        implicit=element.get("implicit") == "yes",
    )
    cursor_ticks = 0
    divisions = current_divisions
    time = current_time
    key = current_key
    transpose: TransposeSpec | None = None
    last_onset: dict[tuple[int, int], int] = {}
    staff_records: dict[int, StaffSpec] = {}
    raw_voices: dict[int, list[int]] = {}
    raw_event_voices: dict[str, tuple[int, int]] = {}
    event_by_onset: dict[tuple[int, int, int], EventSpec] = {}
    parsed_staves = staves
    # Whether the measure has moved past its opening attributes: a clef read
    # after that is a change inside the bar, at the position reached.
    started = False
    # The furthest position any voice reached, which is how long an upbeat is.
    reached = 0
    # Figured bass stands before the note it belongs to; several of them before
    # one note follow each other by their durations, as MuseScore reads them.
    figure_at: int | None = None
    waiting_figures: list[FiguredBassSpec] = []
    # Every <transpose> with where it stands: one at an instrument change is
    # that instrument's, not the part's.
    transposes: list[tuple[int, TransposeSpec]] = []
    # Changes read from a <sound> of their own, whose words are a separate
    # direction beside them.
    announced: list[InstrumentChangeSpec] = []

    print_el = element.find("print")
    if print_el is not None:
        measure.print_new_system = print_el.get("new-system") == "yes"
        measure.print_new_page = print_el.get("new-page") == "yes"

    for child in list(element):
        if child.tag == "attributes":
            if child.find("divisions") is not None:
                divisions = max(1, _int(child.find("divisions"), divisions))
            if child.find("staves") is not None:
                parsed_staves = max(parsed_staves, _int(child.find("staves"), parsed_staves))
            key_el = child.find("key")
            if key_el is not None and key_el.find("fifths") is not None:
                key = KeySignatureSpec(
                    fifths=max(-7, min(7, _int(key_el.find("fifths"), 0))),
                    mode=_text(key_el.find("mode"), "major"),
                    cancel=max(-7, min(7, _int(key_el.find("cancel"), 0))) if key_el.find("cancel") is not None else None,
                )
                measure.key = key.model_copy(deep=True)
            time_el = child.find("time")
            if time_el is not None:
                beats = _text(time_el.find("beats"), "4") or "4"
                beat_type = max(1, _int(time_el.find("beat-type"), 4))
                # <senza-misura> stands instead of beats: the bars have no metre
                time = TimeSignatureSpec(beats=beats, beat_type=beat_type, symbol=time_el.get("symbol"),  # type: ignore[arg-type]
                                         senza_misura=time_el.find("senza-misura") is not None)
                measure.time = time.model_copy(deep=True)
            # A clef in the bar's opening attributes takes effect at its head; one
            # written between notes takes effect where it stands, which is what
            # ClefSpec.offset is for. Read at the head, it would move the change
            # to the bar line and replace the bar's opening clef.
            at = (_frac(_ticks_to_whole(cursor_ticks, divisions))
                  if started and cursor_ticks else None)
            for clef in child.findall("clef"):
                sign = _text(clef.find("sign"), "G") or "G"
                if sign == "percussion":
                    line = None
                else:
                    line = _int(clef.find("line"), 2)
                read = ClefSpec(sign=sign, line=line, octave_change=_int(clef.find("clef-octave-change"), 0) or None, staff=max(1, int(clef.get("number", "1") or "1")), offset=at)  # type: ignore[arg-type]
                if at is None:
                    measure.clefs = [item for item in measure.clefs
                                     if item.offset is not None or item.staff != read.staff]
                measure.clefs.append(read)
            transpose_el = child.find("transpose")
            if transpose_el is not None:
                transposes.append((cursor_ticks, TransposeSpec(
                    diatonic=_int(transpose_el.find("diatonic"), 0),
                    chromatic=_int(transpose_el.find("chromatic"), 0),
                    octave_change=_int(transpose_el.find("octave-change"), 0),
                    double=transpose_el.find("double") is not None,
                )))
            for details in child.findall("staff-details"):
                staff_number = max(1, int(details.get("number", "1") or "1"))
                # a small staff is drawn at less than full size (MuseScore: 70)
                size = details.find("staff-size")
                scaling = _float(size, 100.0) if size is not None else 100.0
                if size is not None and size.get("scaling"):
                    scaling = min(scaling, _float_attr(size, "scaling", 100.0))
                staff_records[staff_number] = StaffSpec(
                    number=staff_number,
                    visible=details.get("print-object", "yes") != "no",
                    lines=max(1, min(12, _int(details.find("staff-lines"), 5))),
                    small=scaling < 100,
                )
            ms = child.find("measure-style/multiple-rest")
            if ms is not None:
                value = _int(ms, 0)
                if value >= 2:
                    measure.multiple_rest = value
            repeat_style = child.find("measure-style/measure-repeat")
            if repeat_style is not None and repeat_style.get("type") in {"start", "stop"}:
                measure.measure_repeat = repeat_style.get("type")  # type: ignore[assignment]
            continue

        if child.tag == "backup":
            cursor_ticks = max(0, cursor_ticks - _int(child.find("duration"), 0))
            started, figure_at = True, None
            continue
        if child.tag == "forward":
            cursor_ticks += max(0, _int(child.find("duration"), 0))
            reached = max(reached, cursor_ticks)
            started, figure_at = True, None
            continue
        if child.tag == "direction":
            sound = child.find("sound")
            selected = _selected_instruments(sound) if sound is not None else []
            if not selected:
                measure.directions.extend(_parse_direction(child, cursor_ticks, divisions))
            # The exporter writes an instrument change as a direction whose
            # words carry the new instrument name and whose sound selects
            # it. Reading the words as a separate text direction as well
            # would duplicate the change on every round trip.
            offset_ticks = _int(child.find("offset"), 0)
            for xml_instrument_id, named_sound in selected:
                measure.instrument_changes.append(_instrument_change(
                    xml_instrument_id, named_sound, instrument_map,
                    at_ticks=cursor_ticks + offset_ticks, divisions=divisions,
                    staff=max(1, _int(child.find("staff"), 1))))
            continue
        if child.tag == "sound":
            # MusicXML 4.0's own place for a change, and MuseScore's: a sound in
            # the measure, where the change happens
            for xml_instrument_id, named_sound in _selected_instruments(child):
                change = _instrument_change(
                    xml_instrument_id, named_sound, instrument_map,
                    at_ticks=cursor_ticks + _int(child.find("offset"), 0),
                    divisions=divisions, staff=1)
                measure.instrument_changes.append(change)
                announced.append(change)
            continue
        if child.tag == "harmony":
            harmony = _parse_harmony(child, cursor_ticks, divisions)
            if harmony is not None:
                measure.harmonies.append(harmony)
            continue
        if child.tag == "figured-bass":
            at_ticks = cursor_ticks if figure_at is None else figure_at
            figure = _parse_figured_bass(child, at_ticks, divisions)
            if figure is not None:
                measure.figured_bass.append(figure)
                waiting_figures.append(figure)
                lasting = _int(child.find("duration"), 0)
                figure_at = at_ticks + lasting if lasting > 0 else None
            continue
        if child.tag == "barline":
            measure.barlines.append(_parse_barline(child))
            continue
        if child.tag != "note":
            continue

        # MusicXML voice numbers are part-scoped and continue across staves, so
        # they are collected raw for grouping and remapped to staff-local 1..4
        # values once the whole measure has been read.
        raw_voice = max(1, _int(child.find("voice"), 1))
        staff = max(1, _int(child.find("staff"), 1))
        voice = min(4, raw_voice)
        started = True
        if child.find("chord") is None and child.find("grace") is None:
            # the figures written before this note are figures of its staff
            for figure in waiting_figures:
                figure.staff = staff
            waiting_figures, figure_at = [], None
        raw_voices.setdefault(staff, [])
        if raw_voice not in raw_voices[staff]:
            raw_voices[staff].append(raw_voice)
        duration_ticks = max(0, _int(child.find("duration"), 0))
        is_grace = child.find("grace") is not None
        is_chord = child.find("chord") is not None
        if is_chord:
            onset_ticks = last_onset.get((staff, raw_voice), cursor_ticks)
        else:
            onset_ticks = cursor_ticks
            last_onset[(staff, raw_voice)] = onset_ticks
        dots = len(child.findall("dot"))
        notated = _notated_fraction(child)
        duration = _ticks_to_whole(duration_ticks, divisions)
        rest = child.find("rest")
        if (notated is None and child.find("type") is None and child.find("grace") is None
                and duration > 0 and Fraction(duration) not in _NOTE_TYPES.values()
                and (rest is None or rest.get("measure") != "yes")):
            notated, dots = _type_from_duration(Fraction(duration), child)
        printed_length = notated * _dot_multiplier(dots) if notated is not None else None
        if is_grace:
            grace = child.find("grace")
            if grace is not None and grace.get("slash") == "yes":
                grace_type = "acciaccatura"
            else:
                grace_type = "unmeasured"
            if notated is None:
                notated = Fraction(1, 8)
                printed_length = notated
            duration_text = "0/1"
        else:
            grace_type = None
            duration_text = _frac(
                duration if duration > 0 else (printed_length or Fraction(1, 4))
            )

        pitch = _parse_pitch(child)
        unpitched = _parse_unpitched(child, instrument_map)
        if child.find("rest") is not None:
            kind = "rest"
            pitches: list[PitchSpec] = []
        elif unpitched is not None:
            kind = "unpitched"
            pitches = []
        else:
            kind = "note"
            pitches = [pitch] if pitch is not None else [PitchSpec(step="C", octave=4)]

        key_onset = (staff, raw_voice, onset_ticks)
        if is_chord and kind == "note" and key_onset in event_by_onset and event_by_onset[key_onset].kind == "note":
            event = event_by_onset[key_onset]
            event.pitches.extend(pitches)
            reached = max(reached, onset_ticks + (0 if is_grace else duration_ticks))
            _parse_note_notations(child, event,
                                  pitches[0] if pitches else None)
            for tie in child.findall("tie"):
                t = tie.get("type")
                if (t in {"start", "stop"} and pitches
                        and t not in pitches[0].ties):
                    pitches[0].ties.append(t)  # type: ignore[arg-type]
            event.lyrics.extend(_parse_lyrics(child))
        else:
            accidental_element = child.find("accidental")
            accidental = _text(accidental_element)
            time_mod = child.find("time-modification")
            tuplet = None
            if time_mod is not None:
                actual = _int(time_mod.find("actual-notes"), 0)
                normal = _int(time_mod.find("normal-notes"), 0)
                if actual >= 2 and normal >= 1:
                    tuplet = TupletSpec(actual_notes=actual, normal_notes=normal, normal_type=_text(time_mod.find("normal-type")))
            event = EventSpec(
                kind=kind,  # type: ignore[arg-type]
                offset=_frac(_ticks_to_whole(onset_ticks, divisions)),
                duration=duration_text,
                notated_duration=_frac(notated) if notated is not None else None,
                voice=voice,
                staff=staff,
                pitches=pitches,
                unpitched=unpitched,
                grace=grace_type,  # type: ignore[arg-type]
                cue=child.find("cue") is not None,
                dots=dots,
                accidental=accidental,
                accidental_cautionary=accidental_element is not None
                and accidental_element.get("cautionary") == "yes",
                accidental_parentheses=accidental_element is not None
                and accidental_element.get("parentheses") == "yes",
                tuplet=tuplet,
                # For an unpitched note the notehead and stem describe the
                # percussion mapping, so they are kept in the unpitched block
                # rather than duplicated on the event.
                notehead=None if unpitched is not None else _text(child.find("notehead")),
                notehead_filled=_notehead_filled(child, unpitched),
                stem=None if unpitched is not None else _text(child.find("stem")),  # type: ignore[arg-type]
                print_object=child.get("print-object", "yes") != "no",
            )
            # A note's tie is its own, even on the first note of a chord: the
            # page can tie that one and move the others. Ties every note of
            # the chord carries are moved onto the event by _hoist_shared_ties.
            owner = event.pitches[0] if kind == "note" and event.pitches else None
            tie_target = owner.ties if owner is not None else event.ties
            for tie in child.findall("tie"):
                t = tie.get("type")
                if t in {"start", "stop"} and t not in tie_target:
                    tie_target.append(t)  # type: ignore[arg-type]

            for beam in child.findall("beam"):
                beam_value = _text(beam)
                if beam_value in {"begin", "continue", "end", "forward hook", "backward hook"}:
                    event.beams.append(
                        BeamSpec(
                            number=max(1, int(beam.get("number", "1") or "1")),
                            value=beam_value,  # type: ignore[arg-type]
                        )
                    )
            _parse_note_notations(child, event, owner)
            event.lyrics = _parse_lyrics(child)
            measure.events.append(event)
            event_by_onset[key_onset] = event
            raw_event_voices[event.id] = (staff, raw_voice)

        if not is_chord and not is_grace:
            cursor_ticks += duration_ticks
            reached = max(reached, cursor_ticks)

    if measure.implicit and reached:
        # An upbeat, or a bar split in two: MusicXML gives it no length of its
        # own, only notes that stop short of the time signature. Without the
        # length, the bar would be written back out as a full bar.
        content = _ticks_to_whole(reached, divisions)
        if content < time.duration():
            measure.actual_duration = _frac(content)

    for change in announced:
        # the words MuseScore prints beside its <sound> are the change's label
        label = next((item for item in measure.directions
                      if Fraction(item.offset) == Fraction(change.offset)
                      and _names_the_instrument(item, change)),
                     None)
        if label is not None:
            measure.directions.remove(label)
            change.staff = label.staff
    # A change of instrument brings its transposition where it happens: a
    # <transpose> standing there is the new instrument's. Read as the part's,
    # it would transpose the bars before the change as well.
    unclaimed = list(transposes)
    for change in measure.instrument_changes:
        changes_at = Fraction(change.offset)
        claimed = next((item for item in unclaimed
                        if _ticks_to_whole(item[0], divisions) == changes_at), None)
        if claimed is not None:
            change.transpose = claimed[1]
            unclaimed.remove(claimed)
    transpose = unclaimed[-1][1] if unclaimed else None

    _remap_voices_to_staff_local(measure, raw_voices, raw_event_voices)
    _propagate_tuplet_presentation(measure)
    _hoist_shared_ties(measure)

    # Sorting is stable and deliberately excludes the generated element ids:
    # ties would otherwise be broken by a random UUID, and two imports of the
    # same document would order simultaneous elements differently. Document
    # order is the tiebreak, which keeps the import reproducible.
    measure.events.sort(key=lambda item: (item.staff, item.voice, Fraction(item.offset)))
    measure.directions.sort(key=lambda item: (item.staff, Fraction(item.offset)))
    measure.harmonies.sort(key=lambda item: (item.staff, Fraction(item.offset)))
    measure.figured_bass.sort(key=lambda item: (item.staff, Fraction(item.offset)))
    return measure, divisions, time, key, parsed_staves, transpose, staff_records


def _hoist_shared_ties(measure: MeasureSpec) -> None:
    """A tie every note of a chord carries belongs to the event.

    Ties are read onto the note they are printed on, which is what keeps a
    chord tied on one note only. When they turn out to be on every note of the
    chord the canonical form is the event's own tie, so the two ways of writing
    the same thing do not depend on which end of the import they came through.
    """
    for event in measure.events:
        if not event.pitches:
            continue
        carried = [set(event.ties) | set(pitch.ties) for pitch in event.pitches]
        shared = set.intersection(*carried)
        for tie in ("stop", "start"):
            if tie in shared and tie not in event.ties:
                event.ties.append(tie)
        for pitch in event.pitches:
            pitch.ties = [tie for tie in pitch.ties if tie not in shared]


def _remap_voices_to_staff_local(
    measure: MeasureSpec,
    raw_voices: dict[int, list[int]],
    raw_event_voices: dict[str, tuple[int, int]],
) -> None:
    """Map part-scoped MusicXML voice numbers to staff-local voices 1..4.

    MusicXML numbers voices across a whole part, so a two-staff piano commonly
    uses 1-2 on the upper staff and 5-6 on the lower one. The canonical model
    numbers voices within a staff, so the numbers seen on each staff are mapped
    in ascending order onto 1..4. Clamping instead of mapping would collapse
    voices 5 and 6 onto voice 4.
    """
    mapping: dict[tuple[int, int], int] = {}
    for staff, values in raw_voices.items():
        for index, value in enumerate(sorted(values)):
            mapping[(staff, value)] = min(4, index + 1)
    for event in measure.events:
        address = raw_event_voices.get(event.id)
        if address is None:
            continue
        local = mapping.get(address)
        if local is not None and local != event.voice:
            event.voice = local
    for direction in measure.directions:
        if direction.voice is None:
            continue
        local = mapping.get((direction.staff, direction.voice))
        direction.voice = local if local is not None else min(4, direction.voice)


def _propagate_tuplet_presentation(measure: MeasureSpec) -> None:
    """Copy a tuplet's bracket and number display across its whole group.

    MusicXML states them once, on the notation start mark. The canonical model
    carries them on every note of the tuplet, so an exported document reproduces
    the same presentation from any note of the group.
    """
    streams: dict[tuple[int, int], list[EventSpec]] = {}
    for event in measure.events:
        streams.setdefault((event.staff, event.voice), []).append(event)
    for stream in streams.values():
        active: TupletSpec | None = None
        for event in stream:
            starts = any(mark.type == "start" for mark in event.tuplet_marks)
            stops = any(mark.type == "stop" for mark in event.tuplet_marks)
            if starts and event.tuplet is not None:
                active = event.tuplet
            elif active is not None and event.tuplet is not None:
                if event.tuplet.bracket is None:
                    event.tuplet.bracket = active.bracket
                if event.tuplet.show_number is None:
                    event.tuplet.show_number = active.show_number
                if event.tuplet.placement is None:
                    event.tuplet.placement = active.placement
            if stops:
                active = None


def _part_list(root: ET.Element) -> tuple[dict[str, dict[str, Any]], list[PartGroupSpec]]:
    result: dict[str, dict[str, Any]] = {}
    groups: list[PartGroupSpec] = []
    part_list = root.find("part-list")
    if part_list is None:
        return result, groups
    active_groups: dict[str, dict[str, Any]] = {}
    ordered_parts: list[str] = []
    for child in list(part_list):
        if child.tag == "part-group":
            number = child.get("number", "1")
            if child.get("type") == "start":
                active_groups[number] = {
                    "name": _text(child.find("group-name")),
                    "abbreviation": _text(child.find("group-abbreviation")),
                    "symbol": _text(child.find("group-symbol"), "bracket") or "bracket",
                    "group_barline": _text(child.find("group-barline")),
                    "parts": [],
                }
            elif child.get("type") == "stop" and number in active_groups:
                data = active_groups.pop(number)
                if data["parts"]:
                    symbol = data["symbol"] if data["symbol"] in {"brace", "bracket", "line", "square", "none"} else "bracket"
                    groups.append(PartGroupSpec(name=data["name"], abbreviation=data["abbreviation"], symbol=symbol, group_barline=data["group_barline"], part_ids=list(data["parts"])))  # type: ignore[arg-type]
            continue
        if child.tag != "score-part":
            continue
        part_id = child.get("id") or f"P{len(result) + 1}"
        ordered_parts.append(part_id)
        for data in active_groups.values():
            data["parts"].append(part_id)
        instruments: dict[str, dict[str, Any]] = {}
        score_instruments = child.findall("score-instrument")
        # A percussion part carries one <midi-instrument> per playable sound,
        # each with its own <midi-unpitched>. Reading only the first one loses
        # every stroke but the first, so index them all by id.
        midi_by_id: dict[str, dict[str, Any]] = {}
        for midi_instrument in child.findall("midi-instrument"):
            midi_id = midi_instrument.get("id")
            if not midi_id:
                continue
            unpitched_note = _int(midi_instrument.find("midi-unpitched"), 0) or None
            midi_by_id[midi_id] = {
                "midi_unpitched": unpitched_note,
                "midi_channel": _int(midi_instrument.find("midi-channel"), 1),
                "midi_program": _int(midi_instrument.find("midi-program"), 1),
            }
        for score_instrument in score_instruments:
            xml_id = score_instrument.get("id") or f"{part_id}-I{len(instruments) + 1}"
            instruments[xml_id] = {
                "name": _text(score_instrument.find("instrument-name")),
                "sound": _text(score_instrument.find("instrument-sound")),
                **midi_by_id.get(xml_id, {}),
            }
        instrument = score_instruments[0] if score_instruments else None
        sound = _text(instrument.find("instrument-sound")) if instrument is not None else None
        midi = child.find("midi-instrument")
        result[part_id] = {
            "name": _text(child.find("part-name"), part_id) or part_id,
            "abbreviation": _text(child.find("part-abbreviation")),
            "instrument_name": _text(instrument.find("instrument-name")) if instrument is not None else None,
            "instrument_sound": sound,
            "musicxml_instrument_id": sound,
            "midi_channel": _int(midi.find("midi-channel"), 1) if midi is not None else 1,
            "midi_program": _int(midi.find("midi-program"), 1) if midi is not None else 1,
            "midi_unpitched": (_int(midi.find("midi-unpitched"), 0) or None) if midi is not None else None,
            "instruments": instruments,
        }
    return result, groups


def score_from_musicxml(xml: str | bytes, *, document_id: str | None = None) -> ScoreSpec:
    """Parse a MusicXML score-partwise document into the canonical score model."""
    data = xml.encode("utf-8") if isinstance(xml, str) else xml
    root = strip_namespaces(secure_fromstring(data))
    if root.tag != "score-partwise":
        raise ValueError("Only score-partwise MusicXML documents are supported")

    part_meta, groups = _part_list(root)
    work = root.find("work")
    title = _text(work.find("work-title"), "Imported score") if work is not None else "Imported score"
    movement_title = _text(root.find("movement-title"))
    if movement_title and (not title or title == "Imported score"):
        title = movement_title
    creators = root.findall("identification/creator")
    composer = next((_text(item) for item in creators if item.get("type") == "composer" and _text(item)), None)
    lyricist = next((_text(item) for item in creators if item.get("type") == "lyricist" and _text(item)), None)
    arranger = next((_text(item) for item in creators if item.get("type") == "arranger" and _text(item)), None)

    parts: list[PartSpec] = []
    default_time = TimeSignatureSpec()
    default_key = KeySignatureSpec()
    global_divisions = 480
    master_keys: list[tuple[tuple[int, str], int]] | None = None
    master_templates: list[MeasureSpec] = []

    for part_index, part_el in enumerate(root.findall("part"), start=1):
        part_id = part_el.get("id") or f"P{part_index}"
        meta = part_meta.get(part_id, {"name": part_id})
        divisions = 480
        current_time = TimeSignatureSpec()
        current_key = KeySignatureSpec()
        staves = 1
        part_transpose: TransposeSpec | None = None
        # once the player has changed instrument, a transposition is no longer
        # the one the part started with
        changed_instrument = False
        measures: list[MeasureSpec] = []
        clefs: list[ClefSpec] = []
        staff_details: dict[int, StaffSpec] = {}
        for physical_index, measure_el in enumerate(part_el.findall("measure"), start=1):
            number, display_number = _measure_identity(
                measure_el.get("number"), physical_index
            )
            (
                measure,
                divisions,
                current_time,
                current_key,
                staves,
                measure_transpose,
                measure_staff_details,
            ) = _parse_measure(
                measure_el,
                number=number,
                display_number=display_number,
                current_divisions=divisions,
                current_time=current_time,
                current_key=current_key,
                staves=staves,
                instrument_map=meta.get("instruments", {}),
            )
            staff_details.update(measure_staff_details)
            if (measure_transpose is not None and part_transpose is None
                    and not changed_instrument):
                part_transpose = measure_transpose
            changed_instrument = changed_instrument or bool(measure.instrument_changes)
            opening = [item for item in measure.clefs if item.offset is None]
            if opening and not clefs:
                clefs = [item.model_copy(deep=True) for item in opening]
            measures.append(measure)
        if measures:
            measures[-1] = _without_closing_bar_line(measures[-1])
            measures = [_tempo_back_on_the_box(measure) for measure in measures]
        # each part opens in the key it prints: a transposing part's is not the
        # first part's
        part_key = next((m.key for m in measures if m.key is not None), current_key) or KeySignatureSpec()
        if part_index == 1 and measures:
            global_divisions = divisions
            default_time = next((m.time for m in measures if m.time is not None), current_time) or TimeSignatureSpec()
            default_key = part_key
            master_keys = _occurrences([item.identity_key() for item in measures])
            master_templates = [
                MeasureSpec(
                    number=item.number,
                    display_number=item.display_number,
                    implicit=item.implicit,
                    actual_duration=item.actual_duration,
                )
                for item in measures
            ]
        if master_keys is not None:
            # Later parts are aligned to the first part's measure grid. A part
            # that omits a measure receives an empty measure with the same
            # number and printed label so the grid stays rectangular. A label
            # can repeat - numbering restarts after a section break, so the
            # score has two bars "2" - and the n-th bar of a label pairs with
            # the n-th: keyed by label alone, the second would be replaced by
            # the first.
            existing: dict[tuple, MeasureSpec] = {}
            for key, item in zip(_occurrences([item.identity_key() for item in measures]),
                                 measures, strict=True):
                existing.setdefault(key, item)
            measures = [
                existing.get(key, template.model_copy(deep=True))
                for key, template in zip(master_keys, master_templates, strict=True)
            ]
        resolved_profile = None
        for profile_candidate in (meta.get("instrument_sound"), meta.get("instrument_name"), meta.get("name")):
            if not profile_candidate:
                continue
            try:
                resolved_profile = get_instrument_profile(str(profile_candidate))
                break
            except (KeyError, ValueError):
                continue
        # A percussion part is recognized from its notation, its clef, or its
        # instrument profile, so an empty percussion staff is still marked as
        # percussion after a round trip.
        percussion = (
            any(event.kind == "unpitched" for measure in measures for event in measure.events)
            or any(clef.sign == "percussion" for clef in clefs)
            or bool(resolved_profile is not None and resolved_profile.percussion)
        )
        # MusicXML's <staff-type> is the staff's role (ossia, cue), not what it
        # draws: a drum or tablature staff is told by its clef
        opening_signs = {clef.staff: clef.sign for clef in clefs}
        for staff_number, record in staff_details.items():
            sign = opening_signs.get(staff_number)
            record.staff_type = ("percussion" if sign == "percussion"
                                 else "tablature" if sign == "TAB" else "standard")
        parts.append(
            PartSpec(
                id=part_id,
                name=meta.get("name") or part_id,
                abbreviation=meta.get("abbreviation"),
                instrument_name=meta.get("instrument_name"),
                instrument_sound=meta.get("instrument_sound"),
                musicxml_instrument_id=meta.get("musicxml_instrument_id"),
                musescore_instrument_id=(resolved_profile.musescore_instrument_id if resolved_profile else None),
                preferred_accidentals=(resolved_profile.preferred_accidentals if resolved_profile else "auto"),
                written_pitch_range=(resolved_profile.written_pitch_range.model_copy(deep=True) if resolved_profile and resolved_profile.written_pitch_range else None),
                sounding_pitch_range=(resolved_profile.sounding_pitch_range.model_copy(deep=True) if resolved_profile and resolved_profile.sounding_pitch_range else None),
                absolute_written_pitch_range=(resolved_profile.absolute_written_pitch_range.model_copy(deep=True) if resolved_profile and resolved_profile.absolute_written_pitch_range else None),
                absolute_sounding_pitch_range=(resolved_profile.absolute_sounding_pitch_range.model_copy(deep=True) if resolved_profile and resolved_profile.absolute_sounding_pitch_range else None),
                comfortable_written_pitch_range=(resolved_profile.comfortable_written_pitch_range.model_copy(deep=True) if resolved_profile and resolved_profile.comfortable_written_pitch_range else None),
                comfortable_sounding_pitch_range=(resolved_profile.comfortable_sounding_pitch_range.model_copy(deep=True) if resolved_profile and resolved_profile.comfortable_sounding_pitch_range else None),
                instrument_variant=(resolved_profile.variant if resolved_profile else None),
                midi_channel=meta.get("midi_channel") or 1,
                midi_program=meta.get("midi_program") or 1,
                midi_unpitched=meta.get("midi_unpitched"),
                staves=staves,
                staff_details=[
                    staff_details[key] for key in sorted(staff_details) if key <= staves
                ],
                transpose=part_transpose,
                default_key=part_key.model_copy(deep=True),
                default_clefs=clefs or [ClefSpec(sign="G", line=2, staff=1)],
                percussion=percussion,
                score_order=part_index - 1,
                measures=measures,
            )
        )

    if not parts:
        raise ValueError("MusicXML document contains no parts")
    known = {part.id for part in parts}
    groups = [group for group in groups if all(part_id in known for part_id in group.part_ids)]
    numbers = [key[0][0] for key in (master_keys or [])]
    restarts = numbers != sorted(numbers)
    return normalize_measure_identity(ScoreSpec(
        document_id=document_id or f"imported-{uuid.uuid4().hex[:12]}",
        title=title or "Imported score",
        composer=composer,
        lyricist=lyricist,
        arranger=arranger,
        movement_number=_text(root.find("movement-number")),
        movement_title=movement_title,
        divisions=global_divisions,
        default_time=default_time,
        default_key=default_key,
        parts=parts,
        part_groups=groups,
        measure_numbering_restarts=restarts,
        metadata={"source_type": "musicxml-import"},
    ))


def _safe_zip_name(name: str) -> bool:
    """Retained alias for the hardened archive-name check."""
    return safe_archive_name(name)


def read_musicxml_or_mxl(path: str | Path) -> bytes:
    """Read raw MusicXML bytes from .musicxml/.xml or a guarded .mxl archive."""
    return read_musicxml_bytes(path)


def _without_closing_bar_line(measure: MeasureSpec) -> MeasureSpec:
    """The last bar without the final bar line that only says the piece ends there.

    The writer ends every part with one, so the model does not keep it: bars
    added after this one would otherwise find a final bar line in the middle.
    A final bar line that also closes an ending or holds a fermata keeps those.
    """
    kept: list[BarlineSpec] = []
    for barline in measure.barlines:
        if (barline.location == "right" and barline.style == "light-heavy"
                and barline.repeat is None):
            if barline.ending is None and barline.fermata is None:
                continue
            barline = barline.model_copy(update={"style": None})
        kept.append(barline)
    if len(kept) == len(measure.barlines) and kept == measure.barlines:
        return measure
    return measure.model_copy(update={"barlines": kept})


def _tempo_back_on_the_box(measure: MeasureSpec) -> MeasureSpec:
    """A tempo mark printed beside a rehearsal box, put back on the box's beat.

    The writer prints a tempo mark that shares its beat with a rehearsal mark an
    eighth later, beside the box (``musicxml.BESIDE_THE_BOX``); the model keeps
    it where it belongs, so a file read back is the score that was written.
    """
    from .musicxml import BESIDE_THE_BOX, is_tempo_direction

    boxes = {Fraction(item.offset) for item in measure.directions
             if item.kind == "rehearsal"}
    if not boxes:
        return measure
    moved = False
    directions = []
    for direction in measure.directions:
        at = Fraction(direction.offset)
        if at - BESIDE_THE_BOX in boxes and is_tempo_direction(direction):
            direction = direction.model_copy(update={"offset": _frac(at - BESIDE_THE_BOX)})
            moved = True
        directions.append(direction)
    return measure.model_copy(update={"directions": directions}) if moved else measure


def load_musicxml(path: str | Path, *, document_id: str | None = None) -> ScoreSpec:
    return score_from_musicxml(read_musicxml_or_mxl(path), document_id=document_id)


def write_mxl(xml_text: str, path: str | Path, *, root_name: str = "score.musicxml") -> Path:
    """Write a standards-compatible compressed MusicXML archive."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    container = '''<?xml version="1.0" encoding="UTF-8"?>\n<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n  <rootfiles>\n    <rootfile full-path="%s" media-type="application/vnd.recordare.musicxml+xml"/>\n  </rootfiles>\n</container>\n''' % root_name
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/vnd.recordare.musicxml")
        archive.writestr("META-INF/container.xml", container)
        archive.writestr(root_name, xml_text)
    return target


def _event_fingerprint(event: EventSpec) -> dict[str, Any]:
    return {
        "kind": event.kind,
        "offset": event.offset,
        # A grace note takes no time, and MusicXML gives it no duration: what
        # the model holds there is not part of what a round trip can keep.
        "duration": "0/1" if event.grace else event.duration,
        # Compare the effective note-type value rather than whether the field
        # happens to be stored, so an implied value and an explicit one match.
        # A whole-measure rest has no MusicXML note type, so it is compared on
        # its sounding duration instead.
        "notated_duration": (
            event.duration
            if event.kind == "rest" and event.notated_duration is None
            else _frac(event_notated_fraction(event))
        ),
        "voice": event.voice,
        "staff": event.staff,
        "dots": event.dots,
        "grace": event.grace,
        "cue": event.cue,
        "pitches": [pitch.model_dump(mode="json") for pitch in event.pitches],
        "unpitched": (
            {
                "display_step": event.unpitched.display_step,
                "display_octave": event.unpitched.display_octave,
                "notehead": event.unpitched.notehead,
                "stem": event.unpitched.stem,
            }
            if event.unpitched
            else None
        ),
        "accidental": event.accidental,
        "tuplet": event.tuplet.model_dump(mode="json") if event.tuplet else None,
        "tuplet_marks": [item.model_dump(mode="json") for item in event.tuplet_marks],
        "ties": sorted(event.ties),
        "slurs": [item.model_dump(mode="json") for item in event.slurs],
        "articulations": sorted(event.articulations),
        "ornaments": sorted(event.ornaments),
        "tremolo": event.tremolo,
        "fermata": event.fermata,
        "arpeggiate": event.arpeggiate,
        "glissandi": [item.model_dump(mode="json") for item in event.glissandi],
        "wavy_lines": [item.model_dump(mode="json") for item in event.wavy_lines],
        "lyrics": [item.model_dump(mode="json") for item in event.lyrics],
        "beams": [item.model_dump(mode="json") for item in event.beams],
        "stem": event.stem,
        "notehead": event.notehead,
        "print_object": event.print_object,
        "instrument_id": event.instrument_id,
    }


def _direction_fingerprint(direction: DirectionSpec) -> dict[str, Any]:
    return {
        "kind": direction.kind,
        "offset": direction.offset,
        "staff": direction.staff,
        "voice": direction.voice,
        "value": direction.value,
        "number": direction.number,
        "placement": direction.placement,
        "line_type": direction.line_type,
        "size": direction.size,
        "font_style": direction.font_style,
        "font_weight": direction.font_weight,
        # the writer frames a rehearsal mark in a square unless told otherwise
        "enclosure": direction.enclosure or ("square" if direction.kind == "rehearsal" else None),
        "bpm": direction.bpm,
        "beat_unit": direction.beat_unit if direction.kind == "tempo" else None,
        "beat_unit_dots": direction.beat_unit_dots if direction.kind == "tempo" else 0,
    }


def _canonical_sort(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order items by content so simultaneous elements compare stably.

    Two directions attached to the same offset have no inherent order, and the
    exporter and importer are free to emit them in different sequences. Sorting
    on the serialized content makes the comparison about *what* is present
    rather than about incidental list order.
    """
    import json as _json

    return sorted(items, key=lambda item: _json.dumps(item, sort_keys=True, default=str))


def structural_fingerprint(score: ScoreSpec) -> dict[str, Any]:
    """Deterministic structural fingerprint used for round-trip diagnostics.

    The fingerprint covers everything the canonical schema represents and the
    MusicXML writer emits: instrument identity and transposition, written pitch
    and spelling, durations, voices, staves, tuplets, grace notes, ties, slurs,
    articulations, ornaments, tremolos, dynamics, text, lyrics, harmonies,
    figured bass, instrument changes, key/time/clef changes, repeats, endings,
    navigation marks, spanners, percussion metadata, layout directives, and
    multi-measure rests.

    Empty canonical measures are normalized to the full-measure rest the
    exporter writes for interoperability, so a clean export/import cycle does
    not report a difference that only exists because a measure was left empty.
    """

    def measure_length(time: TimeSignatureSpec) -> str:
        beats = sum(int(piece.strip()) for piece in time.beats.split("+") if piece.strip())
        return _frac(Fraction(beats, time.beat_type))

    parts: list[dict[str, Any]] = []
    for part in score.parts:
        measures: list[dict[str, Any]] = []
        current_time = (
            part.measures[0].time
            if part.measures and part.measures[0].time
            else score.default_time
        )
        for position, measure in enumerate(part.measures):
            if measure.time is not None:
                current_time = measure.time
            # The MusicXML writer must place the effective key, time, and clefs
            # in the first measure's <attributes>, so a re-import reads them as
            # explicit measure attributes. The fingerprint compares *effective*
            # attributes to keep that a semantic identity rather than a
            # spurious difference.
            effective_key = measure.key
            effective_time = measure.time
            effective_clefs = measure.clefs
            if position == 0:
                effective_key = measure.key or part.default_key or score.default_key
                effective_time = measure.time or score.default_time
                # the opening clef of every staff, as the writer puts it there
                opening = {clef.staff: clef for clef in part.default_clefs or score.default_clefs}
                opening.update({clef.staff: clef for clef in measure.clefs
                                if clef.offset is None})
                effective_clefs = [*(opening[staff] for staff in sorted(opening)),
                                   *(clef for clef in measure.clefs if clef.offset is not None)]
            events = [_event_fingerprint(event) for event in measure.events]
            if not events:
                # the rest the writer puts in an empty bar: a measure rest, or
                # in a short bar of one note value, a rest of that value
                length = measure.actual_duration or measure_length(current_time)
                short = (measure.actual_duration is not None
                         and Fraction(length) in _NOTE_TYPES.values())
                for staff in range(1, part.staves + 1):
                    events.append(
                        _event_fingerprint(
                            EventSpec(
                                id=f"auto-rest-staff-{staff}",
                                kind="rest",
                                offset="0/1",
                                duration=length,
                                notated_duration=length if short else None,
                                voice=1,
                                staff=staff,
                            )
                        )
                    )
            measures.append(
                {
                    "number": measure.number,
                    "label": measure.label,
                    "implicit": measure.implicit,
                    "actual_duration": measure.actual_duration,
                    "time": effective_time.model_dump(mode="json") if effective_time else None,
                    "key": effective_key.model_dump(mode="json") if effective_key else None,
                    "clefs": [item.model_dump(mode="json") for item in effective_clefs],
                    "events": _canonical_sort(events),
                    "directions": _canonical_sort(
                        [_direction_fingerprint(item) for item in measure.directions]
                    ),
                    "harmonies": _canonical_sort(
                        [
                            item.model_dump(mode="json", exclude={"id"})
                            for item in measure.harmonies
                        ]
                    ),
                    "figured_bass": _canonical_sort(
                        [
                            item.model_dump(mode="json", exclude={"id"})
                            for item in measure.figured_bass
                        ]
                    ),
                    "instrument_changes": _canonical_sort(
                        [
                            item.model_dump(mode="json", exclude={"id"})
                            for item in measure.instrument_changes
                        ]
                    ),
                    "barlines": _canonical_sort(
                        [item.model_dump(mode="json") for item in measure.barlines]
                    ),
                    "print_new_system": measure.print_new_system,
                    "print_new_page": measure.print_new_page,
                    "multiple_rest": measure.multiple_rest,
                    "measure_repeat": measure.measure_repeat,
                }
            )
        parts.append(
            {
                "id": part.id,
                "name": part.name,
                "abbreviation": part.abbreviation,
                "instrument_sound": part.instrument_sound,
                "staves": part.staves,
                "staff_details": [
                    item.model_dump(mode="json") for item in part.staff_details
                ],
                "percussion": part.percussion,
                "transpose": part.transpose.model_dump(mode="json") if part.transpose else None,
                "default_clefs": [item.model_dump(mode="json") for item in part.default_clefs],
                "measures": measures,
            }
        )
    return {
        "parts": parts,
        "part_groups": [
            item.model_dump(mode="json", exclude={"id"}) for item in score.part_groups
        ],
        "measure_numbering_restarts": score.measure_numbering_restarts,
    }


def fingerprint_differences(
    before: dict[str, Any], after: dict[str, Any], *, limit: int = 200
) -> list[dict[str, Any]]:
    """Return a deterministic, human-readable list of fingerprint differences."""
    differences: list[dict[str, Any]] = []

    def walk(path: str, left: Any, right: Any) -> None:
        if len(differences) >= limit:
            return
        if type(left) is not type(right) and not (
            isinstance(left, (int, float)) and isinstance(right, (int, float))
        ):
            differences.append({"path": path, "source": left, "roundtrip": right})
            return
        if isinstance(left, dict):
            for key in sorted(set(left) | set(right)):
                walk(f"{path}.{key}", left.get(key), right.get(key))
            return
        if isinstance(left, list):
            if len(left) != len(right):
                differences.append(
                    {
                        "path": f"{path}[len]",
                        "source": len(left),
                        "roundtrip": len(right),
                    }
                )
            for index in range(min(len(left), len(right))):
                walk(f"{path}[{index}]", left[index], right[index])
            return
        if left != right:
            differences.append({"path": path, "source": left, "roundtrip": right})

    walk("score", before, after)
    return differences
