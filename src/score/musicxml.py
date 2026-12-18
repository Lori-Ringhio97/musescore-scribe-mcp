"""Deterministic MusicXML 4.0 generation from canonical score documents."""

from __future__ import annotations

import re
from collections.abc import Iterable
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from ..models import (
    BarlineSpec,
    ClefSpec,
    DirectionSpec,
    EventSpec,
    FiguredBassSpec,
    HarmonySpec,
    InstrumentChangeSpec,
    LayoutSpec,
    MeasureSpec,
    PartGroupSpec,
    PartSpec,
    PitchSpec,
    ScoreSpec,
    TimeSignatureSpec,
    TransposeSpec,
    event_notated_fraction,
    parse_fraction,
)
from ..percussion import default_sound, lookup_sound
from ..swing import STRAIGHT, as_parts
from ..tempo import names_a_tempo, quarters_per_minute, tempo_change
from .validator import duration_to_ticks

DOCTYPE = (
    '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
    '"http://www.musicxml.org/dtds/partwise.dtd">'
)

NOTE_TYPE_BY_FRACTION: dict[Fraction, str] = {
    Fraction(8, 1): "maxima",
    Fraction(4, 1): "long",
    Fraction(2, 1): "breve",
    Fraction(1, 1): "whole",
    Fraction(1, 2): "half",
    Fraction(1, 4): "quarter",
    Fraction(1, 8): "eighth",
    Fraction(1, 16): "16th",
    Fraction(1, 32): "32nd",
    Fraction(1, 64): "64th",
    Fraction(1, 128): "128th",
    Fraction(1, 256): "256th",
    Fraction(1, 512): "512th",
    Fraction(1, 1024): "1024th",
}

ARTICULATIONS = {
    "accent",
    "breath-mark",
    "caesura",
    "detached-legato",
    "doit",
    "falloff",
    "plop",
    "scoop",
    "spiccato",
    "staccatissimo",
    "staccato",
    "stress",
    "strong-accent",
    "tenuto",
    "unstress",
}

ORNAMENTS = {
    "delayed-inverted-turn",
    "delayed-turn",
    "haydn",
    "inverted-mordent",
    "inverted-turn",
    "mordent",
    "schleifer",
    "shake",
    "tremolo",
    "trill-mark",
    "turn",
    "vertical-turn",
}


def _number(value: float | None) -> float | int | None:
    """A whole number as an integer, so 80 bpm is printed "80", not "80.0"."""
    return int(value) if value is not None and float(value).is_integer() else value


def _sub(
    parent: ET.Element,
    tag: str,
    content: object | None = None,
    **attrs: object,
) -> ET.Element:
    element = ET.SubElement(
        parent,
        tag,
        {
            key.replace("_", "-"): str(value)
            for key, value in attrs.items()
            if value is not None
        },
    )
    if content is not None:
        element.text = str(content)
    return element


def _xml_id(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "-", value)
    if not normalized or not normalized[0].isalpha():
        normalized = f"I-{normalized}"
    return normalized


def _ticks(value: str | Fraction, divisions: int) -> int:
    result = duration_to_ticks(parse_fraction(value), divisions)
    if result is None:
        raise ValueError(
            f"Duration {value!r} is not representable with divisions={divisions}. "
            "Increase ScoreSpec.divisions."
        )
    return result


def _note_type(event: EventSpec) -> str:
    fraction_value = event_notated_fraction(event)
    if fraction_value not in NOTE_TYPE_BY_FRACTION:
        raise ValueError(
            f"Cannot map notated duration {fraction_value} for event {event.id} "
            "to a MusicXML note type. Set notated_duration to a standard value."
        )
    return NOTE_TYPE_BY_FRACTION[fraction_value]


def _add_credit(root: ET.Element, score: ScoreSpec) -> None:
    """Title and composer, positioned on the page the score actually has.

    A credit is placed by coordinate, so the coordinates have to come from the
    page the score states, not from constants measured on a default A4 page. A
    score with its own page - a large one engraved with many staves to a system
    - is not that page, and fixed constants would put the title halfway down it
    and the composer below the last system. Worse, a reader classifies a credit
    as the title by how near the top of the page it is, so the wrong y does not
    merely move the title: it stops being the title, and the parts extracted
    from the score inherit whatever it became.

    Both are measured from the page the layout states. MusicXML measures y
    upwards from the bottom of the page, so the top of it is page_height.
    """
    layout = score.layout or LayoutSpec()
    top = layout.page_height - layout.margins.top
    if score.title:
        words = _sub(
            _sub(root, "credit", page="1"),
            "credit-words",
            score.title,
            justify="center",
            valign="top",
            font_size="24",
        )
        words.set("default-x", f"{layout.page_width / 2:.0f}")
        words.set("default-y", f"{top:.0f}")
    if score.subtitle:
        # named as the subtitle, so a reader does not take it for a second title
        credit = _sub(root, "credit", page="1")
        _sub(credit, "credit-type", "subtitle")
        words = _sub(credit, "credit-words", score.subtitle, justify="center",
                     valign="top", font_size="16")
        words.set("default-x", f"{layout.page_width / 2:.0f}")
        words.set("default-y", f"{top - layout.tenths * 0.75:.0f}")
    if score.composer or score.arranger:
        # the arranger as a band's parts print it: under the composer, at its size
        from .credits import arranger_line

        lines = [score.composer or "", arranger_line(score.arranger) if score.arranger else ""]
        words = _sub(
            _sub(root, "credit", page="1"),
            "credit-words",
            "\n".join(line for line in lines if line),
            justify="right",
            valign="top",
            font_size="12",
        )
        words.set("default-x", f"{layout.page_width - layout.margins.right:.0f}")
        words.set("default-y", f"{top - layout.tenths * 1.5:.0f}")


def _add_header(root: ET.Element, score: ScoreSpec) -> None:
    if score.work_number or score.title:
        work = _sub(root, "work")
        if score.work_number:
            _sub(work, "work-number", score.work_number)
        _sub(work, "work-title", score.title)
    if score.movement_number:
        _sub(root, "movement-number", score.movement_number)
    if score.movement_title:
        _sub(root, "movement-title", score.movement_title)

    identification = _sub(root, "identification")
    for creator_type, value in (
        ("composer", score.composer),
        ("lyricist", score.lyricist),
        ("arranger", score.arranger),
    ):
        if value:
            _sub(identification, "creator", value, type=creator_type)
    if score.copyright:
        _sub(identification, "rights", score.copyright)
    # MusicXML's order: creator, rights, encoding, source, miscellaneous
    encoding = _sub(identification, "encoding")
    _sub(encoding, "software", "MuseScore Scribe MCP")
    _sub(
        encoding,
        "supports",
        type="yes",
        element="print",
        attribute="new-system",
        value="yes",
    )
    _sub(
        encoding,
        "supports",
        type="yes",
        element="print",
        attribute="new-page",
        value="yes",
    )
    if score.source:
        _sub(identification, "source", score.source)

    miscellaneous = _sub(identification, "miscellaneous")
    _sub(
        miscellaneous,
        "miscellaneous-field",
        score.document_id,
        name="musescore-mcp-document-id",
    )
    _sub(
        miscellaneous,
        "miscellaneous-field",
        score.revision,
        name="musescore-mcp-revision",
    )
    _sub(
        miscellaneous,
        "miscellaneous-field",
        "yes" if score.concert_pitch else "no",
        name="musescore-mcp-concert-pitch",
    )


def _add_defaults(root: ET.Element, score: ScoreSpec) -> None:
    if score.layout is None:
        return
    layout = score.layout
    defaults = _sub(root, "defaults")
    scaling = _sub(defaults, "scaling")
    _sub(scaling, "millimeters", layout.millimeters)
    _sub(scaling, "tenths", layout.tenths)
    page_layout = _sub(defaults, "page-layout")
    _sub(page_layout, "page-height", layout.page_height)
    _sub(page_layout, "page-width", layout.page_width)
    margins = _sub(page_layout, "page-margins", type="both")
    _sub(margins, "left-margin", layout.margins.left)
    _sub(margins, "right-margin", layout.margins.right)
    _sub(margins, "top-margin", layout.margins.top)
    _sub(margins, "bottom-margin", layout.margins.bottom)
    if layout.system_distance or layout.top_system_distance:
        system_layout = _sub(defaults, "system-layout")
        system_margins = _sub(system_layout, "system-margins")
        _sub(system_margins, "left-margin", 0)
        _sub(system_margins, "right-margin", 0)
        if layout.system_distance:
            _sub(system_layout, "system-distance", layout.system_distance)
        if layout.top_system_distance:
            _sub(system_layout, "top-system-distance", layout.top_system_distance)


def _instrument_change_xml_id(part: PartSpec, change: InstrumentChangeSpec) -> str:
    return _xml_id(f"{part.id}-IC-{change.id}")


def _percussion_instrument_xml_id(part: PartSpec, sound_id: str) -> str:
    return _xml_id(f"{part.id}-P-{sound_id}")


def _part_percussion_sounds(part: PartSpec) -> list[Any]:
    """Distinct percussion sounds used by a part, in first-use order.

    MusicXML identifies an unpitched sound through a ``<score-instrument>`` with
    its own ``<midi-unpitched>``. A part that plays a snare hit and a rim shot
    therefore needs two of them; emitting only one makes every stroke collapse
    onto the same drum in MuseScore.
    """
    result: list[Any] = []
    seen: set[str] = set()
    for measure in part.measures:
        for event in measure.events:
            if event.kind != "unpitched" or event.unpitched is None:
                continue
            mapped = _resolve_percussion(event, part)
            if mapped is None or mapped.id in seen:
                continue
            seen.add(mapped.id)
            result.append(mapped)
    return result


def _part_instrument_changes(part: PartSpec) -> list[InstrumentChangeSpec]:
    result: list[InstrumentChangeSpec] = []
    seen: set[str] = set()
    for measure in part.measures:
        for change in measure.instrument_changes:
            if change.id not in seen:
                result.append(change)
                seen.add(change.id)
    return result


def _add_score_instruments(score_part: ET.Element, instruments: list[dict[str, Any]]) -> None:
    """A part's instruments: every <score-instrument>, then every <midi-instrument>.

    MusicXML keeps the two lists apart - all the score instruments come before
    the first MIDI one - so a part with several instruments (a percussion
    section, a player who changes instrument) cannot write them in pairs.
    """
    for item in instruments:
        score_instrument = _sub(score_part, "score-instrument", id=item["instrument_id"])
        _sub(score_instrument, "instrument-name", item["name"])
        if item["sound"]:
            _sub(score_instrument, "instrument-sound", item["sound"])
    for item in instruments:
        midi_channel = item["midi_channel"]
        midi_program = item["midi_program"]
        midi_unpitched = item.get("midi_unpitched")
        if midi_channel is None and midi_program is None and midi_unpitched is None:
            continue
        midi = _sub(score_part, "midi-instrument", id=item["instrument_id"])
        if midi_channel is not None:
            _sub(midi, "midi-channel", midi_channel)
        if midi_program is not None:
            _sub(midi, "midi-program", midi_program)
        if midi_unpitched is not None:
            _sub(midi, "midi-unpitched", midi_unpitched)
        if item["midi_volume"] is not None:
            _sub(midi, "volume", item["midi_volume"])
        if item["midi_pan"] is not None:
            _sub(midi, "pan", item["midi_pan"])


def _add_part_group_start(
    part_list: ET.Element,
    number: int,
    group: object,
) -> None:
    group_el = _sub(part_list, "part-group", type="start", number=number)
    name = getattr(group, "name", None)
    abbreviation = getattr(group, "abbreviation", None)
    symbol = getattr(group, "symbol", None)
    group_barline = getattr(group, "group_barline", None)
    if name:
        _sub(group_el, "group-name", name)
    if abbreviation:
        _sub(group_el, "group-abbreviation", abbreviation)
    if symbol and symbol != "none":
        _sub(group_el, "group-symbol", symbol)
    if group_barline:
        _sub(group_el, "group-barline", group_barline)


def _add_part_list(root: ET.Element, score: ScoreSpec) -> None:
    part_list = _sub(root, "part-list")
    positions = {part.id: index for index, part in enumerate(score.parts)}
    groups = list(enumerate(score.part_groups, start=1))
    starts: dict[int, list[tuple[int, PartGroupSpec]]] = {}
    stops: dict[int, list[tuple[int, PartGroupSpec]]] = {}
    for number, group in groups:
        first = min(positions[part_id] for part_id in group.part_ids)
        last = max(positions[part_id] for part_id in group.part_ids)
        starts.setdefault(first, []).append((number, group))
        stops.setdefault(last, []).append((number, group))

    for index, part in enumerate(score.parts):
        for number, group in sorted(
            starts.get(index, []),
            key=lambda item: -len(getattr(item[1], "part_ids", [])),
        ):
            _add_part_group_start(part_list, number, group)

        score_part = _sub(part_list, "score-part", id=part.id)
        _sub(score_part, "part-name", part.name)
        if part.abbreviation:
            _sub(score_part, "part-abbreviation", part.abbreviation)

        instruments: list[dict[str, Any]] = [{
            "instrument_id": _xml_id(f"{part.id}-I1"),
            "name": part.instrument_name or part.name,
            "sound": part.instrument_sound or part.musicxml_instrument_id,
            "midi_channel": part.midi_channel,
            "midi_program": part.midi_program,
            "midi_volume": part.midi_volume,
            "midi_pan": part.midi_pan,
            "midi_unpitched": part.midi_unpitched,
        }]
        for sound in _part_percussion_sounds(part):
            instruments.append({
                "instrument_id": _percussion_instrument_xml_id(part, sound.id),
                "name": sound.name,
                "sound": sound.musicxml_sound,
                "midi_channel": part.midi_channel or 10,
                "midi_program": None,
                "midi_volume": part.midi_volume,
                "midi_pan": part.midi_pan,
                "midi_unpitched": sound.midi_unpitched,
            })
        for change in _part_instrument_changes(part):
            instruments.append({
                "instrument_id": _instrument_change_xml_id(part, change),
                "name": change.instrument_name or change.instrument_id,
                "sound": change.instrument_sound,
                "midi_channel": part.midi_channel,
                "midi_program": part.midi_program,
                "midi_volume": part.midi_volume,
                "midi_pan": part.midi_pan,
            })
        _add_score_instruments(score_part, instruments)

        for number, _group in sorted(stops.get(index, []), reverse=True):
            _sub(part_list, "part-group", type="stop", number=number)


def _add_time(attributes: ET.Element, time: TimeSignatureSpec) -> None:
    time_el = _sub(attributes, "time", symbol=time.symbol)
    if time.senza_misura:
        _sub(time_el, "senza-misura", "")
    else:
        _sub(time_el, "beats", time.beats)
        _sub(time_el, "beat-type", time.beat_type)


def _add_attributes(
    measure_el: ET.Element,
    score: ScoreSpec,
    part: PartSpec,
    measure: MeasureSpec,
    *,
    first_measure: bool,
) -> None:
    # A player who takes another instrument reads in its transposition from
    # here on: MuseScore makes the change only when the bar says so as well.
    # A change at the head of the bar goes here; one later in the bar is written
    # where it happens (see _add_measure_contents).
    changed = next((change.transpose for change in measure.instrument_changes
                    if change.transpose is not None
                    and parse_fraction(change.offset) == 0), None)
    needs_attributes = (
        first_measure
        or changed is not None
        or measure.key is not None
        or measure.time is not None
        or any(clef.offset is None for clef in measure.clefs)
        or measure.multiple_rest is not None
        or measure.measure_repeat is not None
    )
    if not needs_attributes:
        return

    attributes = _sub(measure_el, "attributes")
    if first_measure:
        _sub(attributes, "divisions", score.divisions)

    key = measure.key or (
        part.default_key or score.default_key if first_measure else None
    )
    if key:
        key_el = _sub(attributes, "key")
        if key.cancel is not None:
            _sub(key_el, "cancel", key.cancel)
        _sub(key_el, "fifths", key.fifths)
        if key.mode:
            _sub(key_el, "mode", key.mode)

    time = measure.time or (score.default_time if first_measure else None)
    if time:
        _add_time(attributes, time)

    if first_measure and part.staves > 1:
        _sub(attributes, "staves", part.staves)
        # A multi-staff part is braced by default; orchestral brackets are
        # expressed with part groups instead.
        _sub(attributes, "part-symbol", "brace")

    clefs = [clef for clef in measure.clefs if clef.offset is None]
    if first_measure:
        # Every staff opens with a clef. A first bar that names the clef of one
        # staff of a piano does not leave the other without its own.
        opening = {clef.staff: clef for clef in part.default_clefs or score.default_clefs}
        opening.update({clef.staff: clef for clef in clefs})
        clefs = [opening[staff] for staff in sorted(opening)]
    for clef in clefs:
        clef_el = _sub(
            attributes,
            "clef",
            number=clef.staff if part.staves > 1 else None,
        )
        _sub(clef_el, "sign", clef.sign)
        if clef.line is not None:
            _sub(clef_el, "line", clef.line)
        if clef.octave_change is not None:
            _sub(clef_el, "clef-octave-change", clef.octave_change)

    if first_measure:
        for detail in sorted(part.staff_details, key=lambda item: item.number):
            staff_details = _sub(
                attributes,
                "staff-details",
                number=detail.number if part.staves > 1 else None,
                print_object="no" if not detail.visible else None,
            )
            if detail.staff_type != "standard":
                _sub(staff_details, "staff-type", "regular")
            _sub(staff_details, "staff-lines", detail.lines)
            if detail.small:
                # MuseScore's small staff, as it writes and reads it: 70 per cent
                _sub(staff_details, "staff-size", 70, scaling=70)

    interval = changed if changed is not None else (part.transpose if first_measure else None)
    if interval is not None:
        _add_transpose(attributes, interval)

    # a <measure-style> holds one style; two of them are two elements
    if measure.multiple_rest:
        _sub(
            _sub(attributes, "measure-style"),
            "multiple-rest",
            measure.multiple_rest,
            use_symbols="yes",
        )
    if measure.measure_repeat:
        _sub(
            _sub(attributes, "measure-style"),
            "measure-repeat",
            "1",
            type=measure.measure_repeat,
        )


def _add_print(measure_el: ET.Element, measure: MeasureSpec) -> None:
    if not measure.print_new_system and not measure.print_new_page:
        return
    _sub(
        measure_el,
        "print",
        new_system="yes" if measure.print_new_system else None,
        new_page="yes" if measure.print_new_page else None,
    )


def _add_direction_type(
    direction_type: ET.Element,
    direction: DirectionSpec,
) -> None:
    value = direction.value or ""
    if direction.kind == "dynamic":
        dynamics = _sub(direction_type, "dynamics")
        standard = {
            "pppppp",
            "ppppp",
            "pppp",
            "ppp",
            "pp",
            "p",
            "mp",
            "mf",
            "f",
            "ff",
            "fff",
            "ffff",
            "fffff",
            "ffffff",
            "fp",
            "fz",
            "rf",
            "rfz",
            "sf",
            "sffz",
            "sfp",
            "sfpp",
            "sfz",
        }
        if value in standard:
            _sub(dynamics, value)
        else:
            _sub(dynamics, "other-dynamics", value)
    elif direction.kind == "words":
        _sub(
            direction_type,
            "words",
            value,
            font_style=direction.font_style,
            font_weight=direction.font_weight,
            font_size=direction.size,
            enclosure=direction.enclosure,
        )
    elif direction.kind == "rehearsal":
        _sub(
            direction_type,
            "rehearsal",
            value,
            enclosure=direction.enclosure or "square",
        )
    elif direction.kind == "wedge":
        _sub(
            direction_type,
            "wedge",
            type=value,
            number=direction.number,
            spread=direction.spread,
        )
    elif direction.kind == "octave_shift":
        _sub(
            direction_type,
            "octave-shift",
            type=value,
            number=direction.number,
            size=direction.size or 8,
        )
    elif direction.kind == "tempo":
        # a mark taken from the words plays and is not printed: the page has none
        hidden = direction.show_metronome is False
        metronome = _sub(direction_type, "metronome", print_object="no" if hidden else None)
        _sub(metronome, "beat-unit", direction.beat_unit)
        for _ in range(direction.beat_unit_dots):
            _sub(metronome, "beat-unit-dot")
        _sub(metronome, "per-minute", _number(direction.bpm))
    elif direction.kind == "segno":
        _sub(direction_type, "segno")
    elif direction.kind == "coda":
        _sub(direction_type, "coda")
    elif direction.kind == "dashes":
        _sub(
            direction_type,
            "dashes",
            type=value,
            number=direction.number,
        )
    elif direction.kind == "bracket":
        _sub(
            direction_type,
            "bracket",
            type=value,
            number=direction.number,
            line_type=direction.line_type,
        )
    elif direction.kind == "pedal":
        _sub(
            direction_type,
            "pedal",
            type=value,
            number=direction.number,
            line="yes",
        )


def _add_direction(
    measure_el: ET.Element,
    direction: DirectionSpec,
    divisions: int,
) -> None:
    direction_el = _sub(
        measure_el,
        "direction",
        placement=direction.placement,
        directive="yes" if direction.kind == "words" else None,
        system=direction.system,
    )
    if direction.kind == "tempo" and direction.value:
        # "Moderato" and its metronome mark are one tempo text: the words go in
        # a direction-type of their own, before the metronome, in the same
        # direction - written apart, MuseScore shows only the metronome. No
        # bold or size of their own: MuseScore's tempo style prints them, as
        # it prints a tempo mark taken from its palette
        _sub(_sub(direction_el, "direction-type"), "words", direction.value)
    if not (direction.kind == "tempo" and direction.value
            and direction.show_metronome is False):
        # words alone with <sound tempo> are what MuseScore reads as a tempo
        # text that plays and shows only its words
        direction_type = _sub(direction_el, "direction-type")
        _add_direction_type(direction_type, direction)
    offset_ticks = _ticks(direction.offset, divisions)
    if offset_ticks:
        _sub(
            direction_el,
            "offset",
            offset_ticks,
            sound="yes" if direction.kind == "tempo" else None,
        )
    if direction.voice is not None:
        _sub(direction_el, "voice", direction.voice)
    _sub(direction_el, "staff", direction.staff)
    sound: ET.Element | None = None
    if direction.kind == "tempo" and direction.bpm is not None:
        # <sound tempo> counts quarter notes, whatever note the mark counts
        quarters = quarters_per_minute(direction.bpm, direction.beat_unit,
                                       direction.beat_unit_dots)
        sound = _sub(direction_el, "sound", tempo=_number(round(quarters, 3)))
    elif direction.kind == "segno":
        sound = _sub(direction_el, "sound", segno="segno")
    elif direction.kind == "coda":
        sound = _sub(direction_el, "sound", coda="coda")
    if direction.swing is not None:
        _add_swing(sound if sound is not None else _sub(direction_el, "sound"),
                   direction.swing, direction.swing_unit)


def _add_swing(sound: ET.Element, ratio: int, unit: str) -> None:
    """``<swing>`` in a ``<sound>``: ``<straight/>``, or the two halves of a beat."""
    swing = _sub(sound, "swing")
    if ratio == STRAIGHT:
        _sub(swing, "straight")
        return
    first, second = as_parts(ratio)
    _sub(swing, "first", first)
    _sub(swing, "second", second)
    _sub(swing, "swing-type", unit)


def _add_harmony(
    measure_el: ET.Element,
    harmony: HarmonySpec,
    divisions: int,
) -> None:
    harmony_el = _sub(measure_el, "harmony", placement=harmony.placement)
    root = _sub(harmony_el, "root")
    _sub(root, "root-step", harmony.root_step)
    if harmony.root_alter:
        _sub(root, "root-alter", harmony.root_alter)
    _sub(harmony_el, "kind", harmony.kind, text=harmony.kind_text)
    if harmony.bass_step:
        bass = _sub(harmony_el, "bass")
        _sub(bass, "bass-step", harmony.bass_step)
        if harmony.bass_alter:
            _sub(bass, "bass-alter", harmony.bass_alter)
    offset_ticks = _ticks(harmony.offset, divisions)
    if offset_ticks:
        _sub(harmony_el, "offset", offset_ticks)
    _sub(harmony_el, "staff", harmony.staff)


def _add_figured_bass(
    measure_el: ET.Element,
    figure: FiguredBassSpec,
    divisions: int,
    *,
    lasting: str | Fraction | None = None,
) -> None:
    """One figure, written where it stands: before the note it belongs to.

    ``lasting`` is the figure's duration when it differs from the one stored:
    a figure followed by another under the same note has to say how long it
    lasts, because that is how a reader places the next one.
    """
    attrs: dict[str, object] = {}
    if figure.parentheses:
        attrs["parentheses"] = "yes"
    figured = _sub(measure_el, "figured-bass", **attrs)
    for item in figure.figures:
        figure_el = _sub(figured, "figure")
        if item.prefix:
            _sub(figure_el, "prefix", item.prefix)
        if item.figure_number:
            _sub(figure_el, "figure-number", item.figure_number)
        if item.suffix:
            _sub(figure_el, "suffix", item.suffix)
        if item.extend:
            _sub(figure_el, "extend", type="start")
    lasting = lasting if lasting is not None else figure.duration
    if lasting is not None:
        _sub(figured, "duration", _ticks(lasting, divisions))


def _add_instrument_change(
    measure_el: ET.Element,
    part: PartSpec,
    change: InstrumentChangeSpec,
    divisions: int,
) -> None:
    direction_el = _sub(measure_el, "direction")
    direction_type = _sub(direction_el, "direction-type")
    _sub(
        direction_type,
        "words",
        change.instrument_name or change.instrument_id,
        font_style="italic",
    )
    offset_ticks = _ticks(change.offset, divisions)
    if offset_ticks:
        _sub(direction_el, "offset", offset_ticks)
    _sub(direction_el, "staff", change.staff)
    # MusicXML 4.0's <instrument-change>. MuseScore does not read it: it makes
    # the change from the <instrument> the notes after it carry (see
    # score_to_element), and shows these words as staff text.
    sound = _sub(direction_el, "sound")
    selected = _sub(sound, "instrument-change", id=_instrument_change_xml_id(part, change))
    if change.instrument_sound:
        _sub(selected, "instrument-sound", change.instrument_sound)


def _add_pitch(note: ET.Element, pitch: PitchSpec) -> None:
    pitch_el = _sub(note, "pitch")
    _sub(pitch_el, "step", pitch.step)
    if pitch.alter:
        _sub(pitch_el, "alter", pitch.alter)
    _sub(pitch_el, "octave", pitch.octave)


def _resolve_percussion(event: EventSpec, part: PartSpec):
    """Return the percussion mapping entry backing an unpitched event."""
    unpitched = event.unpitched
    if unpitched is None:
        return None
    if unpitched.sound_id:
        mapped = lookup_sound(unpitched.sound_id)
        if mapped is not None:
            return mapped
    for candidate in (part.musescore_instrument_id, part.id):
        if candidate:
            mapped = default_sound(candidate)
            if mapped is not None:
                return mapped
    return None


# Where a percussion note sits on a one-line staff.
#
# The percussion catalog gives every sound a MuseScore drumset line, and those
# lines describe a *five-line* drum staff: line 0 is its top line. A one-line
# staff has one position, and it is not that one - MuseScore re-bases an
# imported drum line by how many lines the staff has, so the pair that lands on
# the top line of five lands three ledger lines above a single line, which is
# where the whole part ends up if this is ignored.
#
# The value below is measured, twice and in two ways, because it cannot be
# derived: the offset MuseScore applies is not part of the MusicXML
# specification, which only says the pair is a staff position and leaves a clef
# with no pitch meaning to each program.
#
# What settles it is MuseScore's own drum line, which is 0 for a note on the
# line and negative above it: E4 imports as line 0, F4 as -1, G4 as -2. A
# rendering confirms it - at E4 the line runs through the middle of the head,
# at F4 the head rests on the line, and at G4 it is a space above with a ledger
# stroke through it.
#
# A round trip does not settle it: a note written at G4 comes back from
# MuseScore as G4, but that only shows the file says what it was given. The
# question is where the *line* is, and only the drum line and the ink answer it.
ONE_LINE_DISPLAY: tuple[str, int] = ("E", 4)


def _staff_lines(part: PartSpec, staff: int) -> int:
    """How many lines the part draws for one of its staves."""
    for detail in part.staff_details:
        if detail.number == staff:
            return detail.lines
    return 5


def _add_unpitched(note: ET.Element, event: EventSpec, part: PartSpec) -> None:
    assert event.unpitched is not None
    mapped = _resolve_percussion(event, part)
    step: str = event.unpitched.display_step
    octave = event.unpitched.display_octave
    asked = not (step == "C" and octave == 5)
    if mapped is not None and not asked:
        step = mapped.display_step
        octave = mapped.display_octave
    if not asked and _staff_lines(part, event.staff) == 1:
        # One line, one position: every sound the staff carries sits on it,
        # whatever line the catalog would give it on a staff of five.
        step, octave = ONE_LINE_DISPLAY
    unpitched = _sub(note, "unpitched")
    _sub(unpitched, "display-step", step)
    _sub(unpitched, "display-octave", octave)


# The <technical> marks worth naming for an orchestral part. Anything else a
# caller asks for is written as <other-technical>, which is what MusicXML
# provides for exactly that.
TECHNICAL = {
    "up-bow",
    "down-bow",
    "harmonic",
    "open-string",
    "stopped",
    "snap-pizzicato",
    "thumb-position",
    "double-tongue",
    "triple-tongue",
    "flip",
    "smear",
    "open",
    "half-muted",
    "fingernails",
    "heel",
    "toe",
    "golpe",
}


def _add_technical(notations: ET.Element, event: EventSpec,
                   pitch: PitchSpec | None = None) -> None:
    finger = pitch.fingering if pitch is not None else None
    if not event.technical and not finger:
        return
    technical = _sub(notations, "technical")
    for one in (finger or "").split():
        _sub(technical, "fingering", one)
    for mark in event.technical:
        if mark == "harmonic":
            # <harmonic> needs to say which kind it is, and the natural one is
            # what a string player's circle over the note means.
            _sub(_sub(technical, "harmonic"), "natural")
        elif mark in TECHNICAL:
            _sub(technical, mark)
        else:
            _sub(technical, "other-technical", mark)


def _note_ties(event: EventSpec, pitch: PitchSpec | None) -> list[str]:
    """The ties of one printed note: the event's, plus the pitch's own."""
    ties: list[str] = list(event.ties)
    if pitch is not None:
        ties.extend(tie for tie in pitch.ties if tie not in ties)
    return ties


def _add_articulations(notations: ET.Element, event: EventSpec) -> None:
    if event.articulations:
        articulations = _sub(notations, "articulations")
        for articulation in event.articulations:
            if articulation in ARTICULATIONS:
                attrs = {"type": "up"} if articulation == "strong-accent" else {}
                _sub(articulations, articulation, **attrs)
            else:
                _sub(articulations, "other-articulation", articulation)
    if event.ornaments or event.tremolo or event.wavy_lines:
        ornaments = _sub(notations, "ornaments")
        for ornament in event.ornaments:
            if ornament in ORNAMENTS and ornament != "tremolo":
                _sub(ornaments, ornament)
            else:
                _sub(ornaments, "other-ornament", ornament)
        if event.tremolo:
            _sub(ornaments, "tremolo", event.tremolo, type="single")
        for mark in event.wavy_lines:
            _sub(
                ornaments,
                "wavy-line",
                type=mark.type,
                number=mark.number,
            )


def _add_notations(note: ET.Element, event: EventSpec,
                   pitch: PitchSpec | None = None, *,
                   chord_member: bool = False) -> None:
    """The marks printed on one note of the event.

    A chord is written as one note followed by its other notes carrying
    ``<chord/>``, and the marks split into two kinds. A tie and an arpeggio
    belong to each note and are written on all of them. Everything else - a
    slur, a staccato dot, a trill, a tuplet bracket - belongs to the *event*,
    and writing it again on every note of the chord does not print it twice: it
    creates that many spanners. A slur written on a two-note chord opens twice
    and closes once, which leaves a slur number open for the rest of the part,
    and a reader that tracks slurs by number then quietly drops every later slur
    that reuses it. The file looks right, and the slurs are missing only once
    MuseScore has read it.
    """
    ties = _note_ties(event, pitch)
    finger = pitch.fingering if pitch is not None else None
    if chord_member:
        if not ties and not event.arpeggiate and not finger:
            return
        notations = _sub(note, "notations")
        for tie in ties:
            _sub(notations, "tied", type=tie)
        if event.arpeggiate:
            _sub(notations, "arpeggiate")
        if finger:
            technical = _sub(notations, "technical")
            for one in finger.split():
                _sub(technical, "fingering", one)
        return
    needs = bool(
        ties
        or finger
        or event.slurs
        or event.articulations
        or event.technical
        or event.ornaments
        or event.fermata
        or event.arpeggiate
        or event.tremolo
        or event.glissandi
        or event.wavy_lines
        or event.tuplet_marks
    )
    if not needs:
        return
    notations = _sub(note, "notations")
    for tie in ties:
        _sub(notations, "tied", type=tie)
    # A note that ends one slur and begins the next: the end first, or a reader
    # that tells slurs apart by number finds the number taken and loses both.
    for slur in sorted(event.slurs, key=lambda mark: mark.type == "start"):
        _sub(
            notations,
            "slur",
            type=slur.type,
            number=slur.number,
            line_type=slur.line_type,
        )
    _add_articulations(notations, event)
    _add_technical(notations, event, pitch)
    if event.fermata:
        _sub(notations, "fermata", event.fermata, type="upright")
    if event.arpeggiate:
        _sub(notations, "arpeggiate")
    for gliss in event.glissandi:
        tag = "slide" if gliss.line_type == "solid" else "glissando"
        _sub(
            notations,
            tag,
            gliss.text or "",
            type=gliss.type,
            number=gliss.number,
            line_type=gliss.line_type,
        )
    for mark in event.tuplet_marks:
        attrs: dict[str, object] = {
            "type": mark.type,
            "number": mark.number,
        }
        if event.tuplet and mark.type == "start":
            if event.tuplet.bracket is not None:
                attrs["bracket"] = "yes" if event.tuplet.bracket else "no"
            if event.tuplet.show_number is not None:
                attrs["show-number"] = event.tuplet.show_number
            if event.tuplet.placement is not None:
                attrs["placement"] = event.tuplet.placement
        _sub(notations, "tuplet", **attrs)


def _add_lyrics(note: ET.Element, event: EventSpec) -> None:
    # MusicXML's order: syllabic, text, then (elision, text) for every syllable
    # the elision joins on the same note, then extend. ``text`` holds the whole
    # lyric as printed, "a‿e", and the elision is the sign between syllables.
    for lyric in event.lyrics:
        lyric_el = _sub(note, "lyric", number=lyric.number)
        if lyric.syllabic:
            _sub(lyric_el, "syllabic", lyric.syllabic)
        syllables = lyric.text.split(lyric.elision) if lyric.elision else [lyric.text]
        if len(syllables) == 1 and lyric.elision:
            # an elision with nothing after it on this note still needs a text
            syllables.append("")
        _sub(lyric_el, "text", syllables[0])
        for syllable in syllables[1:]:
            _sub(lyric_el, "elision", lyric.elision)
            _sub(lyric_el, "text", syllable)
        if lyric.extend:
            _sub(lyric_el, "extend", type=lyric.extend)


def _add_single_note(
    measure_el: ET.Element,
    event: EventSpec,
    pitch: PitchSpec | None,
    divisions: int,
    *,
    part: PartSpec,
    chord_member: bool,
    full_measure_rest: bool = False,
) -> None:
    attrs: dict[str, object] = {}
    if not event.print_object:
        attrs["print-object"] = "no"
    if event.color:
        attrs["color"] = event.color
    note = _sub(measure_el, "note", **attrs)
    # MusicXML's order: grace, cue, chord, the pitch, duration, tie, instrument
    if event.grace:
        grace_attrs: dict[str, object] = {}
        if event.grace == "acciaccatura":
            grace_attrs["slash"] = "yes"
        _sub(note, "grace", **grace_attrs)
    if event.cue:
        _sub(note, "cue")
    if chord_member:
        _sub(note, "chord")

    if event.kind == "rest":
        _sub(note, "rest", measure="yes" if full_measure_rest else None)
    elif event.kind == "unpitched":
        _add_unpitched(note, event, part)
    elif pitch is not None:
        _add_pitch(note, pitch)

    if not event.grace:
        _sub(note, "duration", _ticks(event.duration, divisions))
    if not event.cue:
        # a cue note has no <tie> in MusicXML; its <tied> notation carries it
        for tie in _note_ties(event, pitch):
            _sub(note, "tie", type=tie)

    event_instrument_id = event.instrument_id
    if event.kind == "unpitched" and event.unpitched:
        # Prefer the per-sound score-instrument so MuseScore can tell one
        # stroke from another.
        mapped_sound = _resolve_percussion(event, part)
        if mapped_sound is not None:
            _sub(
                note,
                "instrument",
                id=_percussion_instrument_xml_id(part, mapped_sound.id),
            )
            event_instrument_id = None
        else:
            event_instrument_id = event_instrument_id or event.unpitched.instrument_id
    if event_instrument_id:
        _sub(note, "instrument", id=_xml_id(event_instrument_id))
    _sub(note, "voice", event.voice)
    # MusicXML makes <type> optional for a whole-measure rest, which is what
    # lets a measure in 3/4, 5/4, or 7/8 be written without inventing a
    # notated duration that no note type can express.
    if not (full_measure_rest and event.kind == "rest"):
        _sub(note, "type", _note_type(event))
        for _ in range(event.dots):
            _sub(note, "dot")
    if event.accidental and not chord_member:
        # The event has one accidental, and it is its first note's: written on
        # every note of a chord it would print that note's sign on the others.
        _sub(
            note,
            "accidental",
            event.accidental,
            cautionary="yes" if event.accidental_cautionary else None,
            parentheses=("yes" if event.accidental_parentheses
                         else "no" if event.accidental_cautionary else None),
        )
    if event.tuplet:
        time_mod = _sub(note, "time-modification")
        _sub(time_mod, "actual-notes", event.tuplet.actual_notes)
        _sub(time_mod, "normal-notes", event.tuplet.normal_notes)
        if event.tuplet.normal_type:
            _sub(time_mod, "normal-type", event.tuplet.normal_type)
    stem = event.stem
    notehead = event.notehead
    if event.kind == "unpitched" and event.unpitched is not None:
        mapped = _resolve_percussion(event, part)
        stem = stem or event.unpitched.stem or (mapped.stem if mapped else None)
        notehead = notehead or event.unpitched.notehead or (
            mapped.notehead if mapped else None
        )
    if stem:
        _sub(note, "stem", stem)
    if notehead:
        filled = event.notehead_filled
        _sub(note, "notehead", notehead,
             filled=None if filled is None else ("yes" if filled else "no"))
    _sub(note, "staff", event.staff)
    if not chord_member:
        # A beam belongs to the chord, not to each of its notes.
        for beam in event.beams:
            _sub(note, "beam", beam.value, number=beam.number)
    _add_notations(note, event, pitch, chord_member=chord_member)
    _add_lyrics(note, event)


def _add_event(
    measure_el: ET.Element,
    event: EventSpec,
    divisions: int,
    *,
    part: PartSpec,
    full_measure_rest: bool = False,
) -> None:
    if event.kind in {"rest", "unpitched"}:
        _add_single_note(
            measure_el,
            event,
            None,
            divisions,
            part=part,
            chord_member=False,
            full_measure_rest=full_measure_rest,
        )
        return
    for index, pitch in enumerate(event.pitches):
        _add_single_note(
            measure_el,
            event,
            pitch,
            divisions,
            part=part,
            chord_member=index > 0,
        )


def _add_forward(
    measure_el: ET.Element,
    ticks: int,
    *,
    voice: int,
    staff: int,
) -> None:
    if ticks <= 0:
        return
    forward = _sub(measure_el, "forward")
    _sub(forward, "duration", ticks)
    _sub(forward, "voice", voice)
    _sub(forward, "staff", staff)


def _add_backup(measure_el: ET.Element, ticks: int) -> None:
    if ticks <= 0:
        return
    backup = _sub(measure_el, "backup")
    _sub(backup, "duration", ticks)


def _full_measure_rest(measure_duration: Fraction, staff: int = 1) -> EventSpec:
    return EventSpec(
        id=f"auto-rest-staff-{staff}",
        kind="rest",
        offset="0/1",
        duration=str(measure_duration),
        notated_duration="1/1",
        voice=1,
        staff=staff,
    )


def _add_clef(parent: ET.Element, clef: ClefSpec, part: PartSpec) -> None:
    attributes = _sub(parent, "attributes")
    clef_el = _sub(attributes, "clef",
                   number=clef.staff if part.staves > 1 else None)
    _sub(clef_el, "sign", clef.sign)
    if clef.line is not None:
        _sub(clef_el, "line", clef.line)
    if clef.octave_change is not None:
        _sub(clef_el, "clef-octave-change", clef.octave_change)


#: How far after a rehearsal mark a tempo mark on the same beat is printed.
BESIDE_THE_BOX = Fraction(1, 8)


def is_tempo_direction(direction: DirectionSpec) -> bool:
    """A tempo mark, or words that name a tempo or a change of tempo."""
    if direction.kind == "tempo":
        return True
    return direction.kind == "words" and (
        tempo_change(direction.value or "") is not None
        or names_a_tempo(direction.value or ""))


def _beside_rehearsal_marks(measure: MeasureSpec,
                            measure_duration: Fraction) -> list[DirectionSpec]:
    """The bar's directions, with a tempo mark moved off a rehearsal mark's beat.

    MuseScore prints a rehearsal mark and a tempo mark on the same beat one over
    the other. A player's part prints the tempo beside the box, so a tempo mark
    or tempo-change words on a rehearsal mark's beat go an eighth later, where
    the bar is long enough to have one.
    """
    boxes = {parse_fraction(item.offset) for item in measure.directions
             if item.kind == "rehearsal"}
    if not boxes:
        return list(measure.directions)
    out = []
    for direction in measure.directions:
        at = parse_fraction(direction.offset)
        if at in boxes and is_tempo_direction(direction) \
                and at + BESIDE_THE_BOX < measure_duration:
            direction = direction.model_copy(
                update={"offset": f"{(at + BESIDE_THE_BOX).numerator}/{(at + BESIDE_THE_BOX).denominator}"})
        out.append(direction)
    return out


def _add_measure_contents(
    measure_el: ET.Element,
    score: ScoreSpec,
    part: PartSpec,
    measure: MeasureSpec,
    measure_duration: Fraction,
) -> None:
    for direction in sorted(
        _beside_rehearsal_marks(measure, measure_duration),
        key=lambda item: (
            parse_fraction(item.offset),
            item.staff,
            item.voice or 0,
            item.id,
        ),
    ):
        _add_direction(measure_el, direction, score.divisions)

    for harmony in sorted(
        measure.harmonies,
        key=lambda item: (parse_fraction(item.offset), item.staff, item.id),
    ):
        _add_harmony(measure_el, harmony, score.divisions)

    for change in sorted(
        measure.instrument_changes,
        key=lambda item: (parse_fraction(item.offset), item.staff, item.id),
    ):
        _add_instrument_change(measure_el, part, change, score.divisions)

    streams: dict[tuple[int, int], list[EventSpec]] = {}
    for event in measure.events:
        streams.setdefault((event.staff, event.voice), []).append(event)

    # Every staff of a part needs content in every measure. A multi-staff part
    # with material on only one staff would otherwise export a measure with no
    # note at all for the other staff, which readers have to guess about.
    for staff in range(1, part.staves + 1):
        if not any(key[0] == staff for key in streams):
            streams[(staff, 1)] = [_full_measure_rest(measure_duration, staff)]

    ordered_streams = sorted(
        streams.items(),
        key=lambda item: (item[0][0], item[0][1]),
    )
    measure_ticks = _ticks(measure_duration, score.divisions)
    # What changes part-way through the bar is written between the notes, in
    # the first stream that can carry it. A clef is an <attributes> element
    # put once, in the staff's first stream: MusicXML puts a clef on the staff,
    # not on the voice, and repeating it after a <backup> would print it again
    # for every voice on that staff. A change of transposition belongs to the
    # whole part and goes in the bar's first stream. A figure stands before the
    # note it belongs to, in its staff's first stream.
    staves_done: set[int] = set()
    position = 0
    for stream_index, ((staff, voice), events) in enumerate(ordered_streams):
        marks: list[tuple[int, int, Any]] = []
        figures: list[FiguredBassSpec] = []
        if staff not in staves_done:
            staves_done.add(staff)
            for clef in measure.clefs:
                if clef.offset is not None and clef.staff == staff:
                    marks.append((_ticks(clef.offset, score.divisions), 1, clef))
            figures = sorted((figure for figure in measure.figured_bass
                              if figure.staff == staff),
                             key=lambda item: (parse_fraction(item.offset), item.id))
        if stream_index == 0:
            for change in measure.instrument_changes:
                if change.transpose is not None and parse_fraction(change.offset) > 0:
                    marks.append((_ticks(change.offset, score.divisions), 0, change.transpose))
        marks.sort(key=lambda item: (item[0], item[1]))
        if stream_index:
            _add_backup(measure_el, position)
        position = 0

        def move_to(target: int, *, voice: int = voice, staff: int = staff) -> None:
            nonlocal position
            if target > position:
                _add_forward(measure_el, target - position, voice=voice, staff=staff)
            elif target < position:
                _add_backup(measure_el, position - target)
            position = target

        def place_marks(upto: int, marks: list[tuple[int, int, Any]] = marks) -> None:
            while marks and marks[0][0] <= upto:
                at, _order, mark = marks.pop(0)
                move_to(at)
                if isinstance(mark, ClefSpec):
                    _add_clef(measure_el, mark, part)
                else:
                    _add_transpose(_sub(measure_el, "attributes"), mark)

        def place_figures(group: list[FiguredBassSpec]) -> None:
            # several figures under one note follow one another by duration
            for index, figure in enumerate(group):
                lasting = figure.duration
                if lasting is None and index + 1 < len(group):
                    lasting = str(parse_fraction(group[index + 1].offset)
                                  - parse_fraction(figure.offset))
                _add_figured_bass(measure_el, figure, score.divisions, lasting=lasting)

        # a stable sort: grace notes at one offset keep the order they were written
        # in (an imported event's id is random, and ordering by it shuffled them)
        for event in sorted(
            events,
            key=lambda item: (
                parse_fraction(item.offset),
                item.grace is None,
            ),
        ):
            offset = _ticks(event.offset, score.divisions)
            place_marks(offset)
            if offset > position:
                move_to(offset)
            lasting = 0 if event.grace else _ticks(event.duration, score.divisions)
            if not event.grace and figures:
                end = parse_fraction(event.offset) + parse_fraction(event.duration)
                group = [figure for figure in figures if parse_fraction(figure.offset) < end]
                figures = figures[len(group):]
                place_figures(group)
            # A short bar - an upbeat - prints the rest it holds, the quarter
            # rest of a 1/4 pickup, not a whole-bar rest: a reader draws a
            # measure rest as a whole rest whatever the bar's length.
            full_measure_rest = (
                event.kind == "rest"
                and parse_fraction(event.offset) == 0
                and parse_fraction(event.duration) == measure_duration
                and len(events) == 1
                and not (
                    measure.actual_duration is not None
                    and event_notated_fraction(event) == measure_duration
                    and measure_duration in NOTE_TYPE_BY_FRACTION
                )
            )
            _add_event(
                measure_el,
                event,
                score.divisions,
                part=part,
                full_measure_rest=full_measure_rest,
            )
            position += lasting
        # a change after the last note starts, or inside a note held to the bar
        # line, is still written, at its own position
        place_marks(measure_ticks)
        for figure in figures:
            move_to(_ticks(figure.offset, score.divisions))
            place_figures([figure])
        if position < measure_ticks:
            move_to(measure_ticks)


def _add_transpose(attributes: ET.Element, interval: TransposeSpec) -> None:
    transpose = _sub(attributes, "transpose")
    _sub(transpose, "diatonic", interval.diatonic)
    _sub(transpose, "chromatic", interval.chromatic)
    if interval.octave_change:
        _sub(transpose, "octave-change", interval.octave_change)
    if interval.double:
        _sub(transpose, "double")


def _add_barline(measure_el: ET.Element, barline: BarlineSpec) -> None:
    """Write one barline, at the end of the measure or at a given position.

    Where the element sits inside the measure is not decoration: a reader takes
    a ``<barline>`` written last as the measure's *right* barline whatever its
    ``location`` says. A left barline appended after the notes is therefore
    silently dropped - a double bar asked for at the start of a section would
    come out as a plain one, with nothing in the file, the validator or the
    round trip to say so. So a left barline is
    written first, before the print and the attributes, and every other one
    last.
    """
    barline_el = _sub(measure_el, "barline", location=barline.location)
    # MusicXML's order: bar-style, fermata, ending, repeat
    if barline.style:
        _sub(barline_el, "bar-style", barline.style)
    if barline.fermata:
        _sub(barline_el, "fermata", barline.fermata)
    if barline.ending:
        # The printed label is optional in MusicXML; MuseScore derives it from
        # the ending number. Emitting the number as text would come back as an
        # explicit label the document never carried.
        _sub(
            barline_el,
            "ending",
            barline.ending.text,
            number=barline.ending.number,
            type=barline.ending.type,
        )
    if barline.repeat:
        _sub(
            barline_el,
            "repeat",
            direction=barline.repeat.direction,
            times=barline.repeat.times,
            winged=barline.repeat.winged,
        )


def score_to_element(score: ScoreSpec) -> ET.Element:
    root = ET.Element("score-partwise", {"version": "4.0"})
    _add_header(root, score)
    _add_defaults(root, score)
    _add_credit(root, score)
    _add_part_list(root, score)

    for part in score.parts:
        part_el = _sub(root, "part", id=part.id)
        current_time = score.default_time
        # Where the player takes another instrument, each note says which one it
        # is played on: MuseScore makes an instrument change only from that.
        changes = any(m.instrument_changes for m in part.measures) and not part.percussion
        playing = f"{part.id}-I1"
        for index, measure in enumerate(part.measures):
            if measure.time:
                current_time = measure.time
            if changes:
                # a note before a change in its bar is still played on the
                # instrument the bar began with
                timeline = sorted(measure.instrument_changes,
                                  key=lambda item: parse_fraction(item.offset))
                at_start = playing

                def played_on(event: EventSpec, at_start: str = at_start,
                              timeline: list[InstrumentChangeSpec] = timeline,
                              part_id: str = part.id) -> str:
                    current = at_start
                    for change in timeline:
                        if parse_fraction(change.offset) <= parse_fraction(event.offset):
                            current = f"{part_id}-IC-{change.id}"
                    return current

                if timeline:
                    playing = f"{part.id}-IC-{timeline[-1].id}"
                measure = measure.model_copy(update={"events": [
                    event.model_copy(update={"instrument_id": played_on(event)})
                    if event.kind != "rest" and not event.instrument_id else event
                    for event in measure.events]})
            measure_duration = (
                parse_fraction(measure.actual_duration)
                if measure.actual_duration is not None
                else current_time.duration()
            )
            # MusicXML's measure ``number`` attribute is the *printed label*, so
            # "0", "1a", and "42A" are written verbatim and round-trip exactly.
            attrs: dict[str, object] = {"number": measure.label}
            if measure.implicit:
                attrs["implicit"] = "yes"
            if measure.width is not None:
                attrs["width"] = measure.width
            measure_el = _sub(part_el, "measure", **attrs)
            # Left barlines first, before the print and the attributes: see
            # _add_barline. The measure element is empty here, so appending is
            # inserting at the front.
            for barline in measure.barlines:
                if barline.location == "left":
                    _add_barline(measure_el, barline)
            _add_print(measure_el, measure)
            _add_attributes(
                measure_el,
                score,
                part,
                measure,
                first_measure=index == 0,
            )
            _add_measure_contents(
                measure_el,
                score,
                part,
                measure,
                measure_duration,
            )
            closing = (_closing_barlines(measure.barlines)
                       if index == len(part.measures) - 1 else measure.barlines)
            for barline in closing:
                if barline.location != "left":
                    _add_barline(measure_el, barline)
    return root


def _closing_barlines(barlines: list[BarlineSpec]) -> list[BarlineSpec]:
    """The last bar's bar lines, ending the piece with a final bar line.

    A copyist often stops on a plain bar line, and MusicXML reads a bar with no
    bar line as a plain one, so MuseScore would end the score on one. The
    piece ends there all the same, and players read the end from a final bar
    line: a plain, double or missing one becomes one. An end repeat, which
    sends the player back, is kept.
    """
    right = [barline for barline in barlines if barline.location == "right"]
    if not right:
        return [*barlines, BarlineSpec(style="light-heavy")]
    return [barline.model_copy(update={"style": "light-heavy"})
            if (barline.location == "right" and barline.repeat is None
                and barline.style in (None, "regular", "light-light"))
            else barline
            for barline in barlines]


def score_to_musicxml(score: ScoreSpec, *, pretty: bool = True) -> str:
    root = score_to_element(score)
    if pretty:
        ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode", xml_declaration=False)
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        + DOCTYPE
        + "\n"
        + body
        + "\n"
    )


def write_musicxml(score: ScoreSpec, path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    content = score_to_musicxml(score)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(target)
    return target


def subset_score(score: ScoreSpec, start_measure: int, end_measure: int) -> ScoreSpec:
    """Return a self-contained measure range suitable for rendering."""
    if start_measure < 0 or end_measure < start_measure:
        raise ValueError("Invalid measure range")

    subset = deepcopy(score)
    subset.document_id = f"{score.document_id}-m{start_measure}-{end_measure}"
    subset.title = f"{score.title} - measures {start_measure}-{end_measure}"

    for source_part, target_part in zip(score.parts, subset.parts, strict=True):
        effective_time = deepcopy(score.default_time)
        effective_key = deepcopy(source_part.default_key or score.default_key)
        base_clefs = source_part.default_clefs or score.default_clefs
        effective_clefs = {clef.staff: deepcopy(clef) for clef in base_clefs}
        effective_transpose = deepcopy(source_part.transpose)
        selected: list[MeasureSpec] = []

        for source_measure in source_part.measures:
            if source_measure.number < start_measure:
                if source_measure.time is not None:
                    effective_time = deepcopy(source_measure.time)
                if source_measure.key is not None:
                    effective_key = deepcopy(source_measure.key)
                # the clef each staff ends the bar in, in the order the changes
                # happen, carried to the head of the range
                for clef in sorted(source_measure.clefs,
                                   key=lambda item: parse_fraction(item.offset or "0/1")):
                    effective_clefs[clef.staff] = clef.model_copy(update={"offset": None})
                for change in sorted(source_measure.instrument_changes,
                                     key=lambda item: parse_fraction(item.offset)):
                    if change.transpose is not None:
                        effective_transpose = deepcopy(change.transpose)
                continue
            if source_measure.number > end_measure:
                break

            measure = deepcopy(source_measure)
            if not selected:
                if measure.time is None:
                    measure.time = deepcopy(effective_time)
                if measure.key is None:
                    measure.key = deepcopy(effective_key)
                merged_clefs = {
                    staff: deepcopy(clef)
                    for staff, clef in effective_clefs.items()
                }
                for clef in measure.clefs:
                    if clef.offset is None:
                        merged_clefs[clef.staff] = deepcopy(clef)
                measure.clefs = [
                    *(merged_clefs[staff] for staff in sorted(merged_clefs)),
                    *(deepcopy(clef) for clef in measure.clefs if clef.offset is not None),
                ]
            selected.append(measure)

        if not selected:
            raise ValueError("The requested range does not contain any measures")
        target_part.measures = selected
        # a player who changed instrument before the range reads the range in
        # that instrument's transposition
        target_part.transpose = effective_transpose

    return subset


def iter_score_events(
    score: ScoreSpec,
) -> Iterable[tuple[PartSpec, MeasureSpec, EventSpec]]:
    for part in score.parts:
        for measure in part.measures:
            for event in measure.events:
                yield part, measure, event
