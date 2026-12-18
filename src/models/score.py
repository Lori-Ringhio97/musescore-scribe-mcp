"""Canonical score-document models used by the MCP server.

Durations and offsets are rational strings measured in whole notes. For
example, ``1/4`` is a quarter note and ``1/12`` is the performed duration of an
eighth-note triplet. The representation is independent of MuseScore's cursor
state and is suitable for instrumental parts, chamber scores, and full scores.
"""

from __future__ import annotations

import uuid
from fractions import Fraction
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..swing import swing_of
from ..tempo import returns_to, standard_bpm

SCHEMA_VERSION = "2.1"
SUPPORTED_SCHEMA_VERSIONS = ("2.0", "2.1")
FractionString = Annotated[str, Field(pattern=r"^\s*-?\d+(?:/\d+)?\s*$")]
Step = Literal["A", "B", "C", "D", "E", "F", "G"]
TieType = Literal["start", "stop"]
EventKind = Literal["note", "rest", "unpitched"]
GraceKind = Literal["unmeasured", "acciaccatura", "appoggiatura"]
BeamValue = Literal["begin", "continue", "end", "forward hook", "backward hook"]


def make_id(prefix: str) -> str:
    """Return a short, stable-looking identifier suitable for JSON and XML."""
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def parse_fraction(value: str | int | Fraction) -> Fraction:
    """Parse a canonical rational value without floating-point rounding."""
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value, 1)
    try:
        return Fraction(str(value).strip())
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"Invalid rational value: {value!r}") from exc


def normalize_fraction(value: str | int | Fraction) -> str:
    """Normalize a rational value to ``numerator/denominator`` form."""
    fraction_value = parse_fraction(value)
    return f"{fraction_value.numerator}/{fraction_value.denominator}"


class StrictModel(BaseModel):
    """Base model that rejects misspelled or unsupported fields."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class StaffPlaced(Protocol):
    """What the staff-bounds check needs from any element it validates.

    Events, directions, harmonies, figured bass, and instrument changes are
    unrelated models that all carry an id and a staff number. Naming the shape
    they share keeps the check readable, and lets a type checker verify that a
    model added to that list actually has both fields.
    """

    id: str
    staff: int


class PitchSpec(StrictModel):
    """One written pitch, and optionally the tie that belongs to it alone.

    The pitch is the note as its part prints it, before the instrument's
    transposition is applied: the writer, the live sync, the round-trip check
    and the instrument replacement all read it that way. That holds in a score
    shown at concert pitch too: ``concert_pitch`` changes the display only.

    A tie on :class:`EventSpec` belongs to the whole event, which is right for
    a single note and wrong for a chord where the page holds one note and moves
    the others - the horn that keeps its C while the third steps up. ``ties``
    here is that case: it is added to whatever the event carries, so a chord can
    tie one of its notes without tying the rest.
    """

    step: Step
    alter: int = Field(default=0, ge=-3, le=3)
    octave: int = Field(ge=-1, le=9)
    ties: list[TieType] = Field(default_factory=list)
    # The fingers printed at this note, as printed: "1", "(4)", or "0 (4)" for an
    # open string with the fourth finger as the other choice.
    fingering: str | None = Field(default=None,
                                  pattern=r"^\(?[0-5]{1,3}\)?( \(?[0-5]{1,3}\)?){0,2}$")


class PitchRangeSpec(StrictModel):
    """Inclusive MIDI-pitch range used for optional playability checks."""

    minimum: int = Field(ge=0, le=127)
    maximum: int = Field(ge=0, le=127)

    @model_validator(mode="after")
    def validate_order(self) -> PitchRangeSpec:
        if self.maximum < self.minimum:
            raise ValueError("pitch-range maximum must be greater than or equal to minimum")
        return self


class UnpitchedSpec(StrictModel):
    """MusicXML-style unpitched percussion display and playback data.

    ``display_step``/``display_octave`` are the *notated staff position*, which
    MusicXML requires and which is unrelated to the playback sound.
    ``midi_unpitched`` is MusicXML's one-based percussion note. ``sound_id``
    refers to an entry in :mod:`src.percussion` so that a caller can name a
    technique ("snare-drum.rim") instead of restating every field.
    """

    display_step: Literal["A", "B", "C", "D", "E", "F", "G"] = "C"
    display_octave: int = Field(default=5, ge=-1, le=9)
    midi_unpitched: int | None = Field(default=None, ge=1, le=128)
    instrument_id: str | None = None
    sound_id: str | None = None
    percussion_name: str | None = None
    technique: str | None = None
    notehead: str | None = None
    stem: Literal["up", "down", "none", "double"] | None = None
    staff_line: int | None = Field(default=None, ge=-12, le=12)


class TimeSignatureSpec(StrictModel):
    beats: str = Field(default="4", min_length=1)
    beat_type: int = Field(default=4, ge=1, le=1024)
    symbol: Literal["common", "cut"] | None = None
    senza_misura: bool = False

    @field_validator("beats")
    @classmethod
    def validate_beats(cls, value: str) -> str:
        groups = value.replace(" ", "").split("+")
        if not groups or any(not item.isdigit() or int(item) <= 0 for item in groups):
            raise ValueError("beats must be a positive integer or additive meter such as '3+2'")
        return "+".join(str(int(item)) for item in groups)

    def duration(self) -> Fraction:
        return sum((Fraction(int(group), self.beat_type) for group in self.beats.split("+")), Fraction())


class KeySignatureSpec(StrictModel):
    fifths: int = Field(default=0, ge=-7, le=7)
    mode: str | None = "major"
    cancel: int | None = Field(default=None, ge=-7, le=7)


class ClefSpec(StrictModel):
    """A clef, and where in the measure it takes effect.

    ``offset`` is what makes a clef change *inside* a bar expressible. A part
    that climbs out of its clef changes where the music does, not where the bar
    does - a cello reaching up for a cantabile takes the tenor clef in the
    middle of the run that gets it there - and a clef written only at the head
    of the measure moves that change to the bar line, which prints the run
    itself a sixth out of place. ``None`` means the head of the measure, which
    is where a clef usually is.
    """

    sign: Literal["G", "F", "C", "percussion", "TAB", "none"] = "G"
    line: int | None = Field(default=2, ge=1, le=5)
    octave_change: int | None = Field(default=None, ge=-3, le=3)
    staff: int = Field(default=1, ge=1)
    offset: FractionString | None = None

    @field_validator("offset", mode="before")
    @classmethod
    def normalize_offset(cls, value: Any) -> Any:
        return None if value is None else normalize_fraction(value)


class TransposeSpec(StrictModel):
    """Written-to-sounding transposition, following MusicXML semantics.

    ``chromatic`` and ``diatonic`` may contain the complete interval, as used by
    MuseScore's instrument catalog, or may be combined with ``octave_change``.
    The helper methods always return the complete interval.
    """

    diatonic: int = 0
    chromatic: int = 0
    octave_change: int = 0
    double: bool = False

    def total_diatonic(self) -> int:
        return self.diatonic + (7 * self.octave_change)

    def total_chromatic(self) -> int:
        return self.chromatic + (12 * self.octave_change)


class TupletSpec(StrictModel):
    actual_notes: int = Field(ge=2, le=64)
    normal_notes: int = Field(ge=1, le=64)
    normal_type: str | None = None
    bracket: bool | None = None
    show_number: Literal["actual", "both", "none"] | None = None
    #: The side the number is printed on, as the page prints it. None leaves it
    #: to the engraver, who puts it on the beam side: under stems that point down.
    placement: Literal["above", "below"] | None = None


class SpannerMark(StrictModel):
    type: Literal["start", "stop", "continue"]
    number: int = Field(default=1, ge=1, le=16)
    line_type: Literal["solid", "dashed", "dotted", "wavy"] | None = None
    text: str | None = None


class BeamSpec(StrictModel):
    number: int = Field(default=1, ge=1, le=8)
    value: BeamValue


class LyricSpec(StrictModel):
    text: str
    number: int = Field(default=1, ge=1, le=16)
    syllabic: Literal["single", "begin", "middle", "end"] | None = None
    extend: Literal["start", "continue", "stop"] | None = None
    elision: str | None = None


class EventSpec(StrictModel):
    id: str = Field(default_factory=lambda: make_id("event"))
    kind: EventKind
    offset: FractionString = "0/1"
    duration: FractionString
    notated_duration: FractionString | None = None
    voice: int = Field(default=1, ge=1, le=4)
    staff: int = Field(default=1, ge=1)
    pitches: list[PitchSpec] = Field(default_factory=list)
    unpitched: UnpitchedSpec | None = None
    instrument_id: str | None = None
    grace: GraceKind | None = None
    cue: bool = False
    dots: int = Field(default=0, ge=0, le=4)
    accidental: str | None = None
    accidental_cautionary: bool = False
    accidental_parentheses: bool = False
    tuplet: TupletSpec | None = None
    tuplet_marks: list[SpannerMark] = Field(default_factory=list)
    ties: list[TieType] = Field(default_factory=list)
    slurs: list[SpannerMark] = Field(default_factory=list)
    articulations: list[str] = Field(default_factory=list)
    technical: list[str] = Field(default_factory=list)
    ornaments: list[str] = Field(default_factory=list)
    fermata: Literal["normal", "angled", "square", "double-angled", "double-square"] | None = None
    arpeggiate: bool = False
    tremolo: int | None = Field(default=None, ge=1, le=8)
    glissandi: list[SpannerMark] = Field(default_factory=list)
    wavy_lines: list[SpannerMark] = Field(default_factory=list)
    lyrics: list[LyricSpec] = Field(default_factory=list)
    notehead: str | None = None
    # Whether the head is filled in. MusicXML leaves it to the reader by
    # default, and a reader fills a head by duration - so a diamond on a
    # demisemiquaver comes out solid, where an engraved harmonic is hollow.
    # Say so explicitly and the printed head is reproduced.
    notehead_filled: bool | None = None
    stem: Literal["up", "down", "none", "double"] | None = None
    beams: list[BeamSpec] = Field(default_factory=list)
    print_object: bool = True
    color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")

    @field_validator("offset", "duration", "notated_duration", mode="before")
    @classmethod
    def normalize_rationals(cls, value: Any) -> Any:
        if value is None:
            return None
        return normalize_fraction(value)

    @model_validator(mode="after")
    def validate_event(self) -> EventSpec:
        offset = parse_fraction(self.offset)
        duration = parse_fraction(self.duration)
        if offset < 0:
            raise ValueError("event offset cannot be negative")
        if self.grace:
            if duration < 0:
                raise ValueError("grace-note duration cannot be negative")
            if self.notated_duration is None:
                raise ValueError("grace notes require notated_duration")
        elif duration <= 0:
            raise ValueError("event duration must be greater than zero")

        if self.kind == "note":
            if not self.pitches:
                raise ValueError("note events require at least one pitch")
            if self.unpitched is not None:
                raise ValueError("pitched notes cannot contain unpitched data")
        elif self.kind == "unpitched":
            if self.pitches:
                raise ValueError("unpitched events cannot contain pitched-note data")
            if self.unpitched is None:
                raise ValueError("unpitched events require unpitched display data")
        else:
            if self.pitches or self.unpitched is not None:
                raise ValueError("rest events cannot contain pitch data")

        if "wavy-line" in self.ornaments:
            raise ValueError("Use wavy_lines for start/stop wavy-line spanners")
        return self


def dotted_multiplier(dots: int) -> Fraction:
    """How much longer a note is for its dots: 1, 3/2, 7/4, ..."""
    result = Fraction(1)
    addition = Fraction(1, 2)
    for _ in range(dots):
        result += addition
        addition /= 2
    return result


def event_notated_fraction(event: EventSpec) -> Fraction:
    """The undotted note-type value an event is written with.

    Not the same as its duration: a dot, or a tuplet, makes a note sound for
    longer or shorter than the note type it is drawn as. This is the value that
    decides which head and how many flags or beams the note is drawn with, so
    it is what both the exporter and the validator have to ask for.
    """
    if event.notated_duration is not None:
        return parse_fraction(event.notated_duration)
    base = parse_fraction(event.duration) / dotted_multiplier(event.dots)
    if event.tuplet:
        base *= Fraction(event.tuplet.actual_notes, event.tuplet.normal_notes)
    return base


DirectionKind = Literal[
    "dynamic",
    "words",
    "rehearsal",
    "wedge",
    "octave_shift",
    "tempo",
    "segno",
    "coda",
    "dashes",
    "bracket",
    "pedal",
]


class DirectionSpec(StrictModel):
    id: str = Field(default_factory=lambda: make_id("direction"))
    kind: DirectionKind
    offset: FractionString = "0/1"
    staff: int = Field(default=1, ge=1)
    voice: int | None = Field(default=None, ge=1, le=4)
    placement: Literal["above", "below"] | None = None
    value: str | None = None
    number: int = Field(default=1, ge=1, le=16)
    line_type: Literal["solid", "dashed", "dotted", "wavy"] | None = None
    size: int | None = Field(default=None, ge=1, le=22)
    spread: float | None = Field(default=None, ge=0)
    bpm: float | None = Field(default=None, gt=0, le=1000)
    beat_unit: str = "quarter"
    beat_unit_dots: int = Field(default=0, ge=0, le=3)
    font_style: Literal["normal", "italic"] | None = None
    font_weight: Literal["normal", "bold"] | None = None
    enclosure: Literal["rectangle", "square", "circle", "oval", "bracket", "triangle", "diamond", "none"] | None = None
    # Whether the direction belongs to the system rather than to this part.
    # A tempo or character heading is printed once, above the top staff of the
    # score - but it governs every player, so it has to appear in every part.
    # "only-top" says so; MusicXML's default, and None here, means it belongs
    # to this part alone.
    system: Literal["none", "only-top", "also-top"] | None = None
    # A tempo's metronome mark printed with its words. None prints it when the
    # page gave one; a mark taken from the standard for the words is not printed.
    show_metronome: bool | None = None
    # Where a tempo's bpm came from: "page", or "term" - the standard mark for
    # its words (see src/tempo.py), which follows the metre's beat.
    bpm_from: Literal["page", "term"] | None = None
    # How the eighths play from here on, as words and tempo headings ask for
    # it: the share of the beat the first half takes, in percent - 67 the
    # triplet swing "Swing" means, 50 straight (see src/swing.py). None for
    # words that name no feel; words that do name one set it.
    swing: int | None = Field(default=None, ge=50, le=80)
    swing_unit: Literal["eighth", "16th"] = "eighth"

    @field_validator("offset", mode="before")
    @classmethod
    def normalize_offset(cls, value: Any) -> str:
        return normalize_fraction(value)

    @model_validator(mode="after")
    def validate_direction(self) -> DirectionSpec:
        if parse_fraction(self.offset) < 0:
            raise ValueError("direction offset cannot be negative")
        if self.kind == "tempo" and self.bpm is None:
            guess = standard_bpm(self.value)
            if guess is not None:
                # "Allegro moderato" with no number: the standard mark for it
                self.bpm = guess.bpm
                self.bpm_from = "term"
                if self.show_metronome is None:
                    self.show_metronome = False
            elif returns_to(self.value) is None:
                # "Tempo I" and "a tempo" take their bpm from the tempos before
                # them when the score is normalized; nothing else can go without
                raise ValueError("tempo directions require bpm, or words that name a "
                                 "tempo ('Allegro moderato', 'Andante', 'Tempo I')")
        if self.swing is None and self.kind in ("words", "tempo"):
            # "Swing feel", "Shuffle", "Straight 8ths": the words change how the
            # eighths play, as a tempo word changes the tempo
            feel = swing_of(self.value)
            if feel is not None:
                self.swing = feel.ratio
                self.swing_unit = feel.unit
        value_required = {
            "dynamic",
            "words",
            "rehearsal",
            "wedge",
            "octave_shift",
            "dashes",
            "bracket",
            "pedal",
        }
        if self.kind in value_required and not self.value:
            raise ValueError(f"{self.kind} directions require value")

        allowed_values = {
            "wedge": {"crescendo", "diminuendo", "stop", "continue"},
            "octave_shift": {"up", "down", "stop", "continue"},
            "dashes": {"start", "stop", "continue"},
            "bracket": {"start", "stop", "continue"},
            "pedal": {"start", "stop", "change", "continue", "resume", "sostenuto"},
        }
        permitted = allowed_values.get(self.kind)
        if permitted is not None and self.value not in permitted:
            raise ValueError(
                f"{self.kind} direction value must be one of: {', '.join(sorted(permitted))}"
            )
        return self


class HarmonySpec(StrictModel):
    """A chord symbol or harmony indication at an absolute measure offset."""

    id: str = Field(default_factory=lambda: make_id("harmony"))
    offset: FractionString = "0/1"
    root_step: Literal["A", "B", "C", "D", "E", "F", "G"]
    root_alter: int = Field(default=0, ge=-2, le=2)
    kind: str = "major"
    kind_text: str | None = None
    bass_step: Literal["A", "B", "C", "D", "E", "F", "G"] | None = None
    bass_alter: int = Field(default=0, ge=-2, le=2)
    staff: int = Field(default=1, ge=1)
    placement: Literal["above", "below"] | None = None

    @field_validator("offset", mode="before")
    @classmethod
    def normalize_offset(cls, value: Any) -> str:
        return normalize_fraction(value)


class FiguredBassItemSpec(StrictModel):
    """One figure of a figured-bass group."""

    prefix: str | None = None
    figure_number: str | None = None
    suffix: str | None = None
    extend: bool = False


class FiguredBassSpec(StrictModel):
    """A figured-bass indication attached to an offset in a measure."""

    id: str = Field(default_factory=lambda: make_id("figured-bass"))
    offset: FractionString = "0/1"
    duration: FractionString | None = None
    staff: int = Field(default=1, ge=1)
    parentheses: bool = False
    figures: list[FiguredBassItemSpec] = Field(min_length=1)

    @field_validator("offset", "duration", mode="before")
    @classmethod
    def normalize_rationals(cls, value: Any) -> Any:
        if value is None:
            return None
        return normalize_fraction(value)


class InstrumentChangeSpec(StrictModel):
    """Instrument change starting at an offset in a measure."""

    id: str = Field(default_factory=lambda: make_id("instrument-change"))
    offset: FractionString = "0/1"
    staff: int = Field(default=1, ge=1)
    instrument_id: str
    instrument_name: str | None = None
    instrument_sound: str | None = None
    transpose: TransposeSpec | None = None

    @field_validator("offset", mode="before")
    @classmethod
    def normalize_offset(cls, value: Any) -> str:
        return normalize_fraction(value)


class RepeatSpec(StrictModel):
    direction: Literal["forward", "backward"]
    times: int | None = Field(default=None, ge=2, le=99)
    winged: Literal["none", "straight", "curved", "double-straight", "double-curved"] | None = None


class EndingSpec(StrictModel):
    number: str
    type: Literal["start", "stop", "discontinue"]
    text: str | None = None


class BarlineSpec(StrictModel):
    location: Literal["left", "right", "middle"] = "right"
    style: Literal[
        "regular",
        "dotted",
        "dashed",
        "heavy",
        "light-light",
        "light-heavy",
        "heavy-light",
        "heavy-heavy",
        "tick",
        "short",
        "none",
    ] | None = None
    repeat: RepeatSpec | None = None
    ending: EndingSpec | None = None
    fermata: str | None = None


class MeasureSpec(StrictModel):
    """One measure column of the score.

    A printed measure number is *not* a usable identity: real scores contain
    ``0`` pickups, split measures numbered ``1``/``1a``, suffixed labels such as
    ``42A``, and numbering that restarts between movements. Identity is
    therefore layered:

    ``stable_id``
        Collision-resistant identifier for the measure column. It is shared by
        every part, is preserved across edits, and is the safest patch address.
    ``physical_index``
        One-based position in the part's measure list, derived from the list
        itself rather than stored. It always addresses exactly one measure.
    ``number``
        Numeric measure number used for ordinary human addressing. It may
        repeat when a printed label is split, so it is not unique on its own.
    ``display_number``
        The exact printed label, preserved verbatim for MusicXML round trips.
    ``logical_number``
        Optional movement-local number when a score restarts numbering.
    """

    stable_id: str | None = None
    number: int = Field(ge=0)
    display_number: str | None = Field(default=None, max_length=32)
    logical_number: int | None = Field(default=None, ge=0)
    implicit: bool = False
    width: float | None = Field(default=None, gt=0)
    actual_duration: FractionString | None = None
    time: TimeSignatureSpec | None = None
    key: KeySignatureSpec | None = None
    clefs: list[ClefSpec] = Field(default_factory=list)
    events: list[EventSpec] = Field(default_factory=list)
    directions: list[DirectionSpec] = Field(default_factory=list)
    harmonies: list[HarmonySpec] = Field(default_factory=list)
    figured_bass: list[FiguredBassSpec] = Field(default_factory=list)
    instrument_changes: list[InstrumentChangeSpec] = Field(default_factory=list)
    barlines: list[BarlineSpec] = Field(default_factory=list)
    print_new_system: bool = False
    print_new_page: bool = False
    multiple_rest: int | None = Field(default=None, ge=2, le=999)
    measure_repeat: Literal["start", "stop"] | None = None

    @property
    def label(self) -> str:
        """Printed label, falling back to the numeric measure number."""
        return self.display_number if self.display_number is not None else str(self.number)

    def identity_key(self) -> tuple[int, str]:
        """Key that must agree across every part of a score."""
        return self.number, self.label

    @field_validator("actual_duration", mode="before")
    @classmethod
    def normalize_actual_duration(cls, value: Any) -> Any:
        if value is None:
            return None
        return normalize_fraction(value)

    @model_validator(mode="after")
    def validate_unique_ids(self) -> MeasureSpec:
        ids = [item.id for item in self.events]
        ids.extend(item.id for item in self.directions)
        ids.extend(item.id for item in self.harmonies)
        ids.extend(item.id for item in self.figured_bass)
        ids.extend(item.id for item in self.instrument_changes)
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate element id in measure {self.label}")
        return self


class StaffSpec(StrictModel):
    """Per-staff presentation settings inside one part."""

    number: int = Field(ge=1, le=8)
    visible: bool = True
    lines: int = Field(default=5, ge=1, le=12)
    staff_type: Literal["standard", "percussion", "tablature", "grid"] = "standard"
    small: bool = False
    label: str | None = None


class PartSpec(StrictModel):
    id: str = Field(default_factory=lambda: make_id("part"), pattern=r"^[A-Za-z_][A-Za-z0-9_.-]*$")
    name: str
    abbreviation: str | None = None
    instrument_name: str | None = None
    instrument_sound: str | None = None
    musescore_instrument_id: str | None = None
    musicxml_instrument_id: str | None = None
    midi_channel: int | None = Field(default=1, ge=1, le=16)
    midi_program: int | None = Field(default=1, ge=1, le=128)
    midi_volume: float | None = Field(default=80.0, ge=0, le=100)
    midi_pan: float | None = Field(default=0.0, ge=-90, le=90)
    midi_unpitched: int | None = Field(default=None, ge=1, le=128)
    staves: int = Field(default=1, ge=1, le=8)
    staff_details: list[StaffSpec] = Field(default_factory=list)
    transpose: TransposeSpec | None = None
    default_key: KeySignatureSpec | None = None
    default_clefs: list[ClefSpec] = Field(default_factory=list)
    preferred_accidentals: Literal["auto", "sharps", "flats"] = "auto"
    # ``written_pitch_range`` / ``sounding_pitch_range`` are the standard
    # practical ranges used for default validation. Absolute and comfortable
    # ranges let orchestration-aware clients distinguish impossible notes from
    # merely demanding or exposed writing.
    written_pitch_range: PitchRangeSpec | None = None
    sounding_pitch_range: PitchRangeSpec | None = None
    absolute_written_pitch_range: PitchRangeSpec | None = None
    absolute_sounding_pitch_range: PitchRangeSpec | None = None
    comfortable_written_pitch_range: PitchRangeSpec | None = None
    comfortable_sounding_pitch_range: PitchRangeSpec | None = None
    instrument_variant: str | None = None
    percussion: bool = False
    soloist: bool = False
    visible: bool = True
    score_order: int | None = Field(default=None, ge=0)
    measures: list[MeasureSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_part(self) -> PartSpec:
        # Printed labels legitimately repeat when numbering restarts between
        # movements, so the uniqueness key is the stable id. Numbering policy is
        # checked at score level, where the restart flag lives.
        stable_ids = [m.stable_id for m in self.measures if m.stable_id is not None]
        if len(stable_ids) != len(set(stable_ids)):
            raise ValueError(f"part {self.id} contains duplicate measure stable_id values")
        for detail in self.staff_details:
            if detail.number > self.staves:
                raise ValueError(
                    f"staff detail {detail.number} exceeds part {self.id} staff count {self.staves}"
                )
        if len({detail.number for detail in self.staff_details}) != len(self.staff_details):
            raise ValueError(f"part {self.id} contains duplicate staff_details entries")
        for clef in self.default_clefs:
            if clef.staff > self.staves:
                raise ValueError(f"default clef uses staff {clef.staff}, but part {self.id} has {self.staves} staves")
        for measure in self.measures:
            placed: list[StaffPlaced] = [
                *measure.events,
                *measure.directions,
                *measure.harmonies,
                *measure.figured_bass,
                *measure.instrument_changes,
            ]
            for element in placed:
                if element.staff > self.staves:
                    raise ValueError(
                        f"element {element.id} uses staff {element.staff}, but part {self.id} has {self.staves} staves"
                    )
        return self

    def measure_at_index(self, physical_index: int) -> MeasureSpec:
        """Return the measure at a one-based physical index."""
        if physical_index < 1 or physical_index > len(self.measures):
            raise KeyError(
                f"part {self.id} has no measure at physical index {physical_index}"
            )
        return self.measures[physical_index - 1]


class PartGroupSpec(StrictModel):
    """A bracket/brace group over a contiguous set of score parts."""

    id: str = Field(default_factory=lambda: make_id("group"))
    name: str | None = None
    abbreviation: str | None = None
    symbol: Literal["brace", "bracket", "line", "square", "none"] = "bracket"
    group_barline: Literal["yes", "no", "Mensurstrich"] | None = None
    part_ids: list[str] = Field(min_length=1)

    @field_validator("part_ids")
    @classmethod
    def unique_part_ids(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("part-group part_ids must be unique")
        return value


class PageMarginsSpec(StrictModel):
    left: float = Field(default=56.7, ge=0)
    right: float = Field(default=56.7, ge=0)
    top: float = Field(default=56.7, ge=0)
    bottom: float = Field(default=56.7, ge=0)


class LayoutSpec(StrictModel):
    tenths: float = Field(default=40.0, gt=0)
    millimeters: float = Field(default=7.05556, gt=0)
    page_height: float = Field(default=1683.78, gt=0)
    page_width: float = Field(default=1190.55, gt=0)
    margins: PageMarginsSpec = Field(default_factory=PageMarginsSpec)
    system_distance: float | None = Field(default=None, gt=0)
    top_system_distance: float | None = Field(default=None, gt=0)


class ScoreSpec(StrictModel):
    schema_version: str = SCHEMA_VERSION
    document_id: str = Field(default_factory=lambda: make_id("score"))
    revision: int = Field(default=1, ge=1)
    title: str
    subtitle: str | None = None
    composer: str | None = None
    lyricist: str | None = None
    arranger: str | None = None
    copyright: str | None = None
    source: str | None = None
    work_number: str | None = None
    movement_number: str | None = None
    movement_title: str | None = None
    divisions: int = Field(default=480, ge=1, le=100800)
    default_time: TimeSignatureSpec = Field(default_factory=TimeSignatureSpec)
    default_key: KeySignatureSpec = Field(default_factory=KeySignatureSpec)
    default_clefs: list[ClefSpec] = Field(default_factory=lambda: [ClefSpec()])
    concert_pitch: bool = False
    measure_numbering_restarts: bool = False
    score_order_id: str | None = None
    layout: LayoutSpec | None = Field(default_factory=LayoutSpec)
    parts: list[PartSpec]
    part_groups: list[PartGroupSpec] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_score(self) -> ScoreSpec:
        if self.schema_version not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError(
                f"Unsupported score schema version {self.schema_version!r}; "
                f"expected one of {', '.join(SUPPORTED_SCHEMA_VERSIONS)}"
            )
        if not self.parts:
            raise ValueError("a score must contain at least one part")
        part_ids = [item.id for item in self.parts]
        if len(part_ids) != len(set(part_ids)):
            raise ValueError("duplicate part id")

        # Every part shares the same measure grid. Parts are compared on the
        # ordered (number, printed label) pairs so that split labels such as
        # "1" followed by "1a" and restarted numbering round-trip exactly.
        expected_keys: list[tuple[int, str]] | None = None
        for part in self.parts:
            keys = [measure.identity_key() for measure in part.measures]
            if expected_keys is None:
                expected_keys = keys
            elif keys != expected_keys:
                raise ValueError(
                    "all parts must contain the same ordered measure numbers and labels"
                )

        expected_stable: list[str | None] | None = None
        for part in self.parts:
            stable = [measure.stable_id for measure in part.measures]
            if any(item is None for item in stable):
                continue
            if expected_stable is None:
                expected_stable = stable
            elif stable != expected_stable:
                raise ValueError(
                    "measure stable_id sequences must be identical in every part"
                )

        if expected_keys:
            numbers = [key[0] for key in expected_keys]
            if numbers != sorted(numbers) and not self.measure_numbering_restarts:
                raise ValueError(
                    "measure numbers decrease; set measure_numbering_restarts=true "
                    "for a score whose numbering restarts between movements"
                )
            if len(set(expected_keys)) != len(expected_keys) and not (
                self.measure_numbering_restarts or self.metadata.get("allow_repeated_labels")
            ):
                duplicates = sorted(
                    {key for key in expected_keys if expected_keys.count(key) > 1}
                )
                raise ValueError(
                    "the score repeats a printed measure label "
                    f"({', '.join(repr(item[1]) for item in duplicates)}); set "
                    "measure_numbering_restarts=true when that is intended"
                )

        known_parts = set(part_ids)
        part_positions = {part_id: index for index, part_id in enumerate(part_ids)}
        for group in self.part_groups:
            unknown = [part_id for part_id in group.part_ids if part_id not in known_parts]
            if unknown:
                raise ValueError(f"part group {group.id} references unknown parts: {', '.join(unknown)}")
            positions = sorted(part_positions[part_id] for part_id in group.part_ids)
            if positions != list(range(positions[0], positions[-1] + 1)):
                raise ValueError(f"part group {group.id} must contain a contiguous range of parts")
        return self

    # ------------------------------------------------------------ measures
    def measure_grid(self) -> list[MeasureSpec]:
        """Return the reference measure column list, taken from the first part."""
        return self.parts[0].measures if self.parts else []

    def measure_labels(self) -> list[str]:
        return [measure.label for measure in self.measure_grid()]

    def resolve_measure_index(
        self,
        *,
        number: int | None = None,
        display_number: str | None = None,
        stable_id: str | None = None,
        physical_index: int | None = None,
    ) -> int:
        """Resolve any measure address to a one-based physical index.

        Exactly one address is required. ``stable_id`` and ``physical_index``
        always identify a single measure. ``display_number`` identifies a single
        measure whenever the printed labels are unique. ``number`` is rejected
        when it matches several measures, so that a patch can never silently
        edit the wrong half of a split measure.
        """
        provided = [
            value
            for value in (number, display_number, stable_id, physical_index)
            if value is not None
        ]
        if len(provided) != 1:
            raise ValueError(
                "exactly one of number, display_number, stable_id, or "
                "physical_index must be supplied"
            )
        grid = self.measure_grid()
        if physical_index is not None:
            if physical_index < 1 or physical_index > len(grid):
                raise KeyError(f"no measure at physical index {physical_index}")
            return physical_index
        if stable_id is not None:
            matches = [
                index
                for index, measure in enumerate(grid, start=1)
                if measure.stable_id == stable_id
            ]
            if not matches:
                raise KeyError(f"no measure with stable_id {stable_id!r}")
            return matches[0]
        if display_number is not None:
            matches = [
                index
                for index, measure in enumerate(grid, start=1)
                if measure.label == display_number
            ]
            if not matches:
                raise KeyError(f"no measure with printed label {display_number!r}")
            if len(matches) > 1:
                raise ValueError(
                    f"printed label {display_number!r} is ambiguous; it matches "
                    f"physical indexes {matches}. Address the measure by "
                    "stable_id or physical_index."
                )
            return matches[0]
        matches = [
            index for index, measure in enumerate(grid, start=1) if measure.number == number
        ]
        if not matches:
            raise KeyError(f"no measure numbered {number}")
        if len(matches) > 1:
            labels = [grid[index - 1].label for index in matches]
            raise ValueError(
                f"measure number {number} is ambiguous; it matches printed labels "
                f"{labels} at physical indexes {matches}. Address the measure by "
                "display_number, stable_id, or physical_index."
            )
        return matches[0]

    def summary(self) -> dict[str, Any]:
        grid = self.measure_grid()
        measure_count = len(grid)
        event_count = sum(len(measure.events) for part in self.parts for measure in part.measures)
        direction_count = sum(len(measure.directions) for part in self.parts for measure in part.measures)
        harmony_count = sum(len(measure.harmonies) for part in self.parts for measure in part.measures)
        return {
            "document_id": self.document_id,
            "revision": self.revision,
            "schema_version": self.schema_version,
            "title": self.title,
            "parts": len(self.parts),
            "staves": sum(part.staves for part in self.parts),
            "part_groups": len(self.part_groups),
            "measures": measure_count,
            "first_measure": grid[0].number if grid else None,
            "last_measure": grid[-1].number if grid else None,
            "first_measure_label": grid[0].label if grid else None,
            "last_measure_label": grid[-1].label if grid else None,
            "measure_numbering_restarts": self.measure_numbering_restarts,
            "events": event_count,
            "directions": direction_count,
            "harmonies": harmony_count,
        }


def normalize_measure_identity(score: ScoreSpec) -> ScoreSpec:
    """Fill in missing measure ``stable_id`` values consistently across parts.

    Documents written by earlier schema versions have no measure stable ids.
    They are assigned here from the shared measure grid - the first part's
    measures - so every part receives the same identifier for the same measure
    column. An id the first part already has is kept; a column it has none for
    gets a new one, and another part whose id for that column differs is given
    the first part's, since a measure is addressed through the first part
    (:meth:`ScoreSpec.resolve_measure_index`).
    """
    grid = score.measure_grid()
    assigned: list[str] = []
    used = {
        measure.stable_id
        for part in score.parts
        for measure in part.measures
        if measure.stable_id
    }
    for index, measure in enumerate(grid, start=1):
        if measure.stable_id:
            assigned.append(measure.stable_id)
            continue
        candidate = f"m-{index:05d}"
        suffix = 0
        while candidate in used:
            suffix += 1
            candidate = f"m-{index:05d}-{suffix}"
        used.add(candidate)
        assigned.append(candidate)
    for part in score.parts:
        for measure, stable_id in zip(part.measures, assigned, strict=False):
            if measure.stable_id != stable_id:
                measure.stable_id = stable_id
    score.schema_version = SCHEMA_VERSION
    return score
