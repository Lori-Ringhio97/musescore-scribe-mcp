"""Built-in MuseScore instrument profiles used by high-level tools.

The catalog is a convenience layer, not a closed world: callers can always
provide an explicit :class:`~src.models.PartSpec` with any valid MuseScore
instrument id and MusicXML sound id.

Data provenance
---------------

The MuseScore instrument ids, MuseScore MusicXML ``instrumentId`` sound
strings, written transpositions, staff counts, default clefs, and pitch ranges
in this module were verified against an installed MuseScore Studio 4.7 build.
``scripts/verify_musescore_instruments.py`` reproduces that verification: it
writes one MusicXML part per profile, converts it with the MuseScore command
line, and compares the ``<Instrument>`` blocks MuseScore produces with the
values below.

Two conventions matter and are easy to get wrong:

* **MuseScore pitch ranges are sounding (concert) pitches.** MuseScore compares
  them against ``Note.pitch``, which is always the sounding pitch. This module
  therefore stores *sounding* ranges as the source of truth and derives the
  written ranges by removing the written-to-sounding transposition, so the two
  representations can never drift apart. The ``absolute`` tier is MuseScore's
  professional range, the ``standard`` tier is MuseScore's amateur range, and
  the ``comfortable`` tier is a conservative inset used for exposed writing.
* **Some instruments displace an octave with the clef, not a transposition.**
  Classical guitar and tenor voice are notated on a treble clef marked ``8``
  and their MusicXML pitches already are the sounding pitches, so their
  transposition is zero and the octave lives in ``ClefSpec.octave_change``.
  Piccolo, celesta, glockenspiel, xylophone, double bass, contrabassoon, and
  bass flute really do transpose, so they carry a non-zero interval.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import ClefSpec, PitchRangeSpec, TransposeSpec
from .percussion import PercussionSound, sounds_for_instrument

Accidentals = Literal["auto", "sharps", "flats"]
RangeTierName = Literal["absolute", "standard", "comfortable"]


class PartTemplate(BaseModel):
    """Compact part definition accepted by the full-score initializer."""

    model_config = ConfigDict(extra="forbid")

    instrument: str = Field(description="Catalog ID, MuseScore ID, or unique alias")
    id: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_.-]*$")
    name: str | None = None
    abbreviation: str | None = None
    soloist: bool = False
    visible: bool = True


class PlaybackSpec(BaseModel):
    """Default playback metadata written to MusicXML and used by MuseScore."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    midi_program: int | None = Field(default=1, ge=1, le=128)
    midi_channel: int | None = Field(default=1, ge=1, le=16)
    midi_volume: float | None = Field(default=80.0, ge=0, le=100)
    midi_pan: float | None = Field(default=0.0, ge=-90, le=90)
    midi_unpitched: int | None = Field(default=None, ge=1, le=128)


class InstrumentProfile(BaseModel):
    """Metadata required to create, replace, transpose, and play a score part."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    aliases: tuple[str, ...] = ()
    name: str
    abbreviation: str
    family: str
    musescore_instrument_id: str
    # MuseScore's MusicXML importer selects an instrument from the sound id plus
    # the declared transposition. A handful of MuseScore variants (bass-clef
    # notation, alternative crooks) are not reachable that way, so the id the
    # importer actually produces is recorded separately. The direct bridge uses
    # ``musescore_instrument_id`` with ``Score.replaceInstrument``.
    musescore_import_id: str | None = None
    musicxml_instrument_id: str | None = None
    instrument_sound: str | None = None
    staves: int = Field(default=1, ge=1, le=8)
    clefs: tuple[ClefSpec, ...] = (ClefSpec(sign="G", line=2, staff=1),)
    transpose: TransposeSpec = TransposeSpec()
    playback: PlaybackSpec = PlaybackSpec()
    # Sounding ranges are authoritative; written ranges are derived.
    absolute_sounding_pitch_range: PitchRangeSpec | None = None
    sounding_pitch_range: PitchRangeSpec | None = None
    comfortable_sounding_pitch_range: PitchRangeSpec | None = None
    absolute_written_pitch_range: PitchRangeSpec | None = None
    written_pitch_range: PitchRangeSpec | None = None
    comfortable_written_pitch_range: PitchRangeSpec | None = None
    variant: str | None = None
    variant_of: str | None = None
    preferred_accidentals: Accidentals = "auto"
    percussion: bool = False
    pitched: bool = True

    # Backwards-compatible playback accessors -----------------------------
    @property
    def midi_program(self) -> int | None:
        return self.playback.midi_program

    @property
    def midi_channel(self) -> int | None:
        return self.playback.midi_channel

    @property
    def midi_unpitched(self) -> int | None:
        return self.playback.midi_unpitched

    @property
    def long_name(self) -> str:
        return self.name

    @property
    def short_name(self) -> str:
        return self.abbreviation

    @property
    def octave_transposition(self) -> int:
        """Whole octaves of the written-to-sounding interval, if any."""
        chromatic = self.transpose.total_chromatic()
        return chromatic // 12 if chromatic % 12 == 0 else 0

    @property
    def clef_octave_change(self) -> int:
        """Octave displacement carried by the notated clef rather than a transposition."""
        return self.clefs[0].octave_change or 0 if self.clefs else 0

    @property
    def percussion_sounds(self) -> tuple[PercussionSound, ...]:
        return sounds_for_instrument(self.id)

    @model_validator(mode="after")
    def validate_profile(self) -> InstrumentProfile:
        if len(self.clefs) != self.staves:
            raise ValueError(
                f"instrument {self.id} declares {self.staves} staves but "
                f"{len(self.clefs)} clefs"
            )
        expected_staffs = list(range(1, self.staves + 1))
        if [clef.staff for clef in self.clefs] != expected_staffs:
            raise ValueError(
                f"instrument {self.id} clefs must cover staves {expected_staffs} in order"
            )
        if self.percussion and self.pitched:
            raise ValueError(f"instrument {self.id} cannot be both percussion and pitched")
        return self

    def range_for(self, tier: RangeTierName, *, sounding: bool) -> PitchRangeSpec | None:
        if tier == "absolute":
            return (
                self.absolute_sounding_pitch_range
                if sounding
                else self.absolute_written_pitch_range
            )
        if tier == "comfortable":
            return (
                self.comfortable_sounding_pitch_range
                if sounding
                else self.comfortable_written_pitch_range
            )
        return self.sounding_pitch_range if sounding else self.written_pitch_range

    def search_text(self) -> str:
        return " ".join(
            [
                self.id,
                self.name,
                self.abbreviation,
                self.family,
                self.musescore_instrument_id,
                self.musicxml_instrument_id or "",
                self.instrument_sound or "",
                self.variant or "",
                *self.aliases,
            ]
        ).casefold()

    def as_dict(self) -> dict[str, Any]:
        payload = self.model_dump(mode="json")
        payload.update(
            {
                "long_name": self.long_name,
                "short_name": self.short_name,
                "octave_transposition": self.octave_transposition,
                "musescore_import_id": self.musescore_import_id
                or self.musescore_instrument_id,
                "clef_octave_change": self.clef_octave_change,
                "midi_program": self.midi_program,
                "midi_channel": self.midi_channel,
                "midi_unpitched": self.midi_unpitched,
                "percussion_sounds": [item.as_dict() for item in self.percussion_sounds],
            }
        )
        return payload


_CLEF_SPECS: dict[str, tuple[str, int | None, int]] = {
    # token: (sign, line, octave_change)
    "G": ("G", 2, 0),
    "G8vb": ("G", 2, -1),
    "G8va": ("G", 2, 1),
    "F": ("F", 4, 0),
    "F8vb": ("F", 4, -1),
    "C3": ("C", 3, 0),
    "C4": ("C", 4, 0),
    "PERC": ("percussion", None, 0),
}


def _clefs(tokens: Iterable[str]) -> tuple[ClefSpec, ...]:
    result: list[ClefSpec] = []
    for index, token in enumerate(tokens, start=1):
        sign, line, octave = _CLEF_SPECS[token]
        result.append(
            ClefSpec(
                sign=sign,  # type: ignore[arg-type]
                line=line,
                octave_change=octave or None,
                staff=index,
            )
        )
    return tuple(result)


def _shift(value: tuple[int, int] | None, semitones: int) -> PitchRangeSpec | None:
    if value is None:
        return None
    low = max(0, min(127, value[0] - semitones))
    high = max(0, min(127, value[1] - semitones))
    if high < low:
        low, high = high, low
    return PitchRangeSpec(minimum=low, maximum=high)


def _range(value: tuple[int, int] | None) -> PitchRangeSpec | None:
    if value is None:
        return None
    return PitchRangeSpec(minimum=value[0], maximum=value[1])


def _profile(
    id: str,
    name: str,
    abbreviation: str,
    family: str,
    *,
    ms_id: str | None = None,
    import_id: str | None = None,
    sound: str | None = None,
    clefs: tuple[str, ...] = ("G",),
    diatonic: int = 0,
    chromatic: int = 0,
    octave_change: int = 0,
    program: int | None = 1,
    channel: int | None = 1,
    unpitched: int | None = None,
    absolute: tuple[int, int] | None = None,
    standard: tuple[int, int] | None = None,
    comfortable: tuple[int, int] | None = None,
    variant: str | None = None,
    variant_of: str | None = None,
    aliases: Iterable[str] = (),
    accidentals: Accidentals = "auto",
    percussion: bool = False,
) -> InstrumentProfile:
    """Build a profile from MuseScore-verified sounding ranges.

    ``absolute``, ``standard``, and ``comfortable`` are inclusive *sounding*
    MIDI ranges. Written ranges are derived by removing the transposition.
    """
    transpose = TransposeSpec(
        diatonic=diatonic, chromatic=chromatic, octave_change=octave_change
    )
    semitones = transpose.total_chromatic()
    if standard is None:
        standard = absolute
    if absolute is None:
        absolute = standard
    return InstrumentProfile(
        id=id,
        aliases=tuple(aliases),
        name=name,
        abbreviation=abbreviation,
        family=family,
        musescore_instrument_id=ms_id or id,
        musescore_import_id=import_id,
        musicxml_instrument_id=sound,
        instrument_sound=sound,
        staves=len(clefs),
        clefs=_clefs(clefs),
        transpose=transpose,
        playback=PlaybackSpec(
            midi_program=program,
            midi_channel=channel,
            midi_unpitched=unpitched,
        ),
        absolute_sounding_pitch_range=_range(absolute),
        sounding_pitch_range=_range(standard),
        comfortable_sounding_pitch_range=_range(comfortable),
        absolute_written_pitch_range=_shift(absolute, semitones),
        written_pitch_range=_shift(standard, semitones),
        comfortable_written_pitch_range=_shift(comfortable, semitones),
        variant=variant,
        variant_of=variant_of,
        preferred_accidentals=accidentals,
        percussion=percussion,
        pitched=not percussion,
    )


_PROFILES: list[InstrumentProfile] = [
    # ---------------------------------------------------------------- flutes
    _profile(
        "piccolo", "Piccolo", "Picc.", "woodwinds",
        sound="wind.flutes.flute.piccolo", diatonic=7, chromatic=12, program=73,
        absolute=(74, 108), standard=(74, 105), comfortable=(76, 100),
        aliases=("ottavino",),
    ),
    _profile(
        "flute", "Flute", "Fl.", "woodwinds",
        sound="wind.flutes.flute", program=74,
        absolute=(59, 98), standard=(60, 93), comfortable=(60, 88),
        aliases=("flauto", "c flute"),
    ),
    _profile(
        "alto-flute", "Alto Flute", "A. Fl.", "woodwinds",
        sound="wind.flutes.flute.alto", diatonic=-3, chromatic=-5, program=74,
        absolute=(55, 91), standard=(55, 88), comfortable=(57, 84),
        aliases=("flute in g",),
    ),
    _profile(
        "bass-flute", "Bass Flute", "B. Fl.", "woodwinds",
        sound="wind.flutes.flute.bass", diatonic=-7, chromatic=-12, program=74,
        absolute=(48, 81), standard=(48, 77), comfortable=(50, 74),
    ),
    # ----------------------------------------------------------- double reeds
    _profile(
        "oboe", "Oboe", "Ob.", "woodwinds",
        sound="wind.reed.oboe", program=69,
        absolute=(58, 96), standard=(58, 87), comfortable=(60, 84),
    ),
    _profile(
        "oboe-damore", "Oboe d'amore", "Ob. d'am.", "woodwinds",
        ms_id="oboe-d'amore", sound="wind.reed.oboe-damore",
        diatonic=-2, chromatic=-3, program=69,
        absolute=(56, 87), standard=(56, 84), comfortable=(58, 81),
        aliases=("oboe d'amore", "oboe damore"),
    ),
    _profile(
        "english-horn", "English Horn", "E. Hn.", "woodwinds",
        sound="wind.reed.english-horn", diatonic=-4, chromatic=-7, program=70,
        absolute=(52, 83), standard=(52, 81), comfortable=(53, 78),
        aliases=("cor anglais", "corno inglese"),
    ),
    _profile(
        "heckelphone", "Heckelphone", "Heck.", "woodwinds",
        sound="wind.reed.heckelphone", diatonic=-7, chromatic=-12, program=69,
        absolute=(45, 78), standard=(45, 75),
    ),
    _profile(
        "bassoon", "Bassoon", "Bsn.", "woodwinds",
        sound="wind.reed.bassoon", clefs=("F",), program=71,
        absolute=(34, 76), standard=(34, 69), comfortable=(36, 65),
        aliases=("fagotto", "fagott"),
    ),
    _profile(
        "contrabassoon", "Contrabassoon", "Cbsn.", "woodwinds",
        sound="wind.reed.contrabassoon", clefs=("F",),
        diatonic=-7, chromatic=-12, program=71,
        absolute=(22, 60), standard=(22, 57), comfortable=(24, 53),
        aliases=("double bassoon", "contrafagotto"),
    ),
    # -------------------------------------------------------------- clarinets
    _profile(
        "eb-clarinet", "Clarinet in E-flat", "Cl. in E-flat", "woodwinds",
        sound="wind.reed.clarinet.eflat", diatonic=2, chromatic=3, program=72,
        absolute=(55, 99), standard=(55, 94), comfortable=(57, 89),
        accidentals="sharps", aliases=("e-flat clarinet",),
    ),
    _profile(
        "d-clarinet", "Clarinet in D", "Cl. in D", "woodwinds",
        sound="wind.reed.clarinet.d", diatonic=1, chromatic=2, program=72,
        absolute=(54, 98), standard=(54, 93),
        accidentals="sharps",
    ),
    _profile(
        "bb-clarinet", "Clarinet in B-flat", "Cl. in B-flat", "woodwinds",
        sound="wind.reed.clarinet.bflat", diatonic=-1, chromatic=-2, program=72,
        absolute=(50, 94), standard=(50, 89), comfortable=(52, 84),
        accidentals="sharps",
        aliases=("clarinet", "b-flat clarinet", "clarinetto in sib", "klarinette"),
    ),
    _profile(
        "a-clarinet", "Clarinet in A", "Cl. in A", "woodwinds",
        sound="wind.reed.clarinet.a", diatonic=-2, chromatic=-3, program=72,
        absolute=(49, 93), standard=(49, 88), comfortable=(51, 83),
        accidentals="sharps", aliases=("clarinet in a",),
    ),
    _profile(
        "alto-clarinet", "Alto Clarinet in E-flat", "A. Cl.", "woodwinds",
        sound="wind.reed.clarinet.alto", diatonic=-5, chromatic=-9, program=72,
        absolute=(43, 84), standard=(43, 80), accidentals="sharps",
    ),
    _profile(
        "bass-clarinet", "Bass Clarinet in B-flat", "B. Cl.", "woodwinds",
        ms_id="bb-bass-clarinet", sound="wind.reed.clarinet.bass",
        diatonic=-8, chromatic=-14, program=72,
        absolute=(34, 82), standard=(37, 75), comfortable=(38, 72),
        accidentals="sharps",
        aliases=("bb-bass-clarinet", "bass clarinet", "clarinetto basso",
                 "clarinetto basso in sib"),
    ),
    _profile(
        "bass-clarinet-bass-clef", "Bass Clarinet in B-flat (bass clef)", "B. Cl.",
        "woodwinds",
        ms_id="bb-bass-clarinet-bass-clef", import_id="bb-bass-clarinet",
        sound="wind.reed.clarinet.bass",
        # German notation: written in the bass clef a major second above the
        # sound, not a ninth as in the treble clef (MuseScore's own definition)
        clefs=("F",), diatonic=-1, chromatic=-2, program=72,
        absolute=(34, 82), standard=(37, 75),
        variant="bass-clef notation", variant_of="bass-clarinet",
        accidentals="sharps",
    ),
    _profile(
        "contrabass-clarinet", "Contrabass Clarinet in B-flat", "Cb. Cl.", "woodwinds",
        sound="wind.reed.clarinet.contrabass", diatonic=-15, chromatic=-26, program=72,
        absolute=(22, 70), standard=(25, 65), accidentals="sharps",
    ),
    # ------------------------------------------------------------ saxophones
    _profile(
        "sopranino-saxophone", "Sopranino Saxophone", "Sn. Sax.", "saxophones",
        sound="wind.reed.saxophone.sopranino", diatonic=2, chromatic=3, program=65,
        absolute=(61, 90), standard=(61, 87), accidentals="sharps",
    ),
    _profile(
        "soprano-saxophone", "Soprano Saxophone", "S. Sax.", "saxophones",
        sound="wind.reed.saxophone.soprano", diatonic=-1, chromatic=-2, program=65,
        absolute=(56, 91), standard=(56, 87), comfortable=(58, 84),
        accidentals="sharps", aliases=("soprano sax",),
    ),
    _profile(
        "alto-saxophone", "Alto Saxophone", "A. Sax.", "saxophones",
        sound="wind.reed.saxophone.alto", diatonic=-5, chromatic=-9, program=66,
        absolute=(49, 92), standard=(49, 80), comfortable=(51, 77),
        accidentals="sharps", aliases=("alto sax", "sax alto"),
    ),
    _profile(
        "tenor-saxophone", "Tenor Saxophone", "T. Sax.", "saxophones",
        sound="wind.reed.saxophone.tenor", diatonic=-8, chromatic=-14, program=67,
        absolute=(44, 87), standard=(44, 75), comfortable=(46, 72),
        accidentals="sharps", aliases=("tenor sax", "sax tenore"),
    ),
    _profile(
        "baritone-saxophone", "Baritone Saxophone", "Bar. Sax.", "saxophones",
        sound="wind.reed.saxophone.baritone", diatonic=-12, chromatic=-21, program=68,
        absolute=(36, 80), standard=(36, 68), comfortable=(38, 65),
        variant="low-A instrument range included in the absolute tier",
        accidentals="sharps", aliases=("baritone sax", "bari sax", "sax baritono"),
    ),
    _profile(
        "bass-saxophone", "Bass Saxophone", "B. Sax.", "saxophones",
        sound="wind.reed.saxophone.bass", diatonic=-15, chromatic=-26, program=68,
        absolute=(32, 70), standard=(32, 65), accidentals="sharps",
    ),
    # ----------------------------------------------------------------- brass
    _profile(
        "horn", "Horn in F", "Hn.", "brass",
        sound="brass.french-horn", diatonic=-4, chromatic=-7, program=61,
        absolute=(31, 77), standard=(41, 69), comfortable=(43, 67),
        accidentals="flats",
        aliases=("french horn", "corno in fa", "f horn", "waldhorn"),
    ),
    _profile(
        "wagner-tuba", "Wagner Tuba in F", "Wag. Tba.", "brass",
        ms_id="f-wagner-tuba", import_id="bb-wagner-tuba",
        sound="brass.wagner-tuba",
        diatonic=-4, chromatic=-7, program=61,
        absolute=(40, 79), standard=(40, 75), accidentals="flats",
        aliases=("tenor tuba",),
    ),
    _profile(
        "bb-trumpet", "Trumpet in B-flat", "Tpt. in B-flat", "brass",
        sound="brass.trumpet.bflat", diatonic=-1, chromatic=-2, program=57,
        absolute=(52, 85), standard=(52, 80), comfortable=(55, 77),
        accidentals="sharps",
        aliases=("trumpet", "b-flat trumpet", "tromba in sib", "trompete"),
    ),
    _profile(
        "c-trumpet", "Trumpet in C", "Tpt. in C", "brass",
        sound="brass.trumpet.c", program=57,
        absolute=(52, 85), standard=(54, 82), comfortable=(57, 79),
    ),
    _profile(
        "d-trumpet", "Trumpet in D", "Tpt. in D", "brass",
        sound="brass.trumpet.d", diatonic=1, chromatic=2, program=57,
        absolute=(54, 88), standard=(56, 84),
    ),
    _profile(
        "eb-trumpet", "Trumpet in E-flat", "Tpt. in E-flat", "brass",
        sound="brass.trumpet.eflat", diatonic=2, chromatic=3, program=57,
        absolute=(57, 87), standard=(57, 84),
    ),
    # The high trumpet of the nineteenth-century orchestra: it sounds a
    # perfect fourth *above* the written note, not the fifth below that "in F"
    # suggests to anyone used to the horn. Parts marked "Trompete in F" are played today on a B flat
    # trumpet reading a fifth higher.
    _profile(
        "f-trumpet", "Trumpet in F", "Tpt. in F", "brass",
        sound="brass.trumpet.f", diatonic=3, chromatic=5, program=57,
        absolute=(59, 91), standard=(65, 82),
        aliases=("trompete in f", "tromba in fa", "high f trumpet"),
    ),
    _profile(
        "piccolo-trumpet", "Piccolo Trumpet in B-flat", "Picc. Tpt.", "brass",
        ms_id="bb-piccolo-trumpet", sound="brass.trumpet.piccolo",
        diatonic=6, chromatic=10, program=57,
        absolute=(59, 89), standard=(59, 86),
        aliases=("piccolo-trumpet-bb", "piccolo trumpet"),
    ),
    _profile(
        "bass-trumpet", "Bass Trumpet in B-flat", "B. Tpt.", "brass",
        ms_id="bb-bass-trumpet", sound="brass.trumpet.bass",
        diatonic=-8, chromatic=-14, program=57,
        absolute=(40, 70), standard=(40, 67),
    ),
    _profile(
        "flugelhorn", "Flugelhorn", "Flug.", "brass",
        sound="brass.flugelhorn", diatonic=-1, chromatic=-2, program=57,
        absolute=(52, 82), standard=(52, 79), accidentals="sharps",
    ),
    _profile(
        "cornet", "Cornet in B-flat", "Cnt.", "brass",
        ms_id="bb-cornet", sound="brass.cornet", diatonic=-1, chromatic=-2, program=57,
        absolute=(52, 82), standard=(52, 79), accidentals="sharps",
    ),
    _profile(
        "alto-trombone", "Alto Trombone", "A. Tbn.", "brass",
        sound="brass.trombone.alto", clefs=("C3",), program=58,
        absolute=(45, 77), standard=(45, 74),
    ),
    _profile(
        "trombone", "Trombone", "Tbn.", "brass",
        sound="brass.trombone", clefs=("F",), program=58,
        absolute=(36, 74), standard=(40, 71), comfortable=(41, 67),
        aliases=("tenor trombone", "posaune"),
    ),
    _profile(
        "bass-trombone", "Bass Trombone", "B. Tbn.", "brass",
        sound="brass.trombone.bass", clefs=("F",), program=58,
        absolute=(21, 77), standard=(32, 65), comfortable=(34, 62),
    ),
    _profile(
        "contrabass-trombone", "Contrabass Trombone", "Cb. Tbn.", "brass",
        sound="brass.trombone.contrabass", clefs=("F",), program=58,
        absolute=(18, 72), standard=(28, 62),
    ),
    _profile(
        "euphonium", "Euphonium", "Euph.", "brass",
        sound="brass.euphonium", clefs=("F",), program=59,
        absolute=(40, 74), standard=(40, 70),
    ),
    _profile(
        "euphonium-treble", "Euphonium (treble clef)", "Euph.", "brass",
        ms_id="euphonium-treble", sound="brass.euphonium",
        diatonic=-8, chromatic=-14, program=59,
        absolute=(40, 74), standard=(40, 70),
        variant="British brass-band treble-clef notation", variant_of="euphonium",
        accidentals="sharps",
    ),
    _profile(
        "baritone-horn", "Baritone Horn", "Bar. Hn.", "brass",
        sound="brass.baritone-horn", clefs=("F",), program=59,
        absolute=(40, 70), standard=(40, 67),
    ),
    _profile(
        "tuba", "Tuba", "Tba.", "brass",
        sound="brass.tuba", clefs=("F",), program=59,
        absolute=(22, 72), standard=(28, 58), comfortable=(29, 55),
        aliases=("bass tuba", "contrabass tuba"),
    ),
    # ---------------------------------------------------- pitched percussion
    _profile(
        "timpani", "Timpani", "Timp.", "pitched percussion",
        sound="drum.timpani", clefs=("F",), program=48,
        absolute=(36, 62), standard=(38, 60), comfortable=(40, 58),
        aliases=("kettledrums", "timpano"),
    ),
    _profile(
        "glockenspiel", "Glockenspiel", "Glock.", "pitched percussion",
        sound="pitched-percussion.glockenspiel", diatonic=14, chromatic=24, program=10,
        absolute=(77, 108), standard=(79, 108),
        aliases=("orchestra bells",),
    ),
    _profile(
        "crotales", "Crotales", "Crot.", "pitched percussion",
        sound="metal.crotales", diatonic=14, chromatic=24, program=10,
        absolute=(84, 108), standard=(84, 108),
        aliases=("antique cymbals",),
    ),
    _profile(
        "xylophone", "Xylophone", "Xyl.", "pitched percussion",
        sound="pitched-percussion.xylophone", diatonic=7, chromatic=12, program=14,
        absolute=(60, 108), standard=(65, 96),
    ),
    _profile(
        "vibraphone", "Vibraphone", "Vib.", "pitched percussion",
        sound="pitched-percussion.vibraphone", program=12,
        absolute=(48, 96), standard=(53, 89),
        aliases=("vibes",),
    ),
    _profile(
        "marimba", "Marimba", "Mar.", "pitched percussion",
        sound="pitched-percussion.marimba", program=13,
        absolute=(36, 96), standard=(45, 96),
    ),
    _profile(
        "tubular-bells", "Tubular Bells", "T. Bells", "pitched percussion",
        sound="pitched-percussion.tubular-bells", program=15,
        absolute=(60, 79), standard=(60, 79),
        aliases=("chimes",),
    ),
    # -------------------------------------------------- unpitched percussion
    _profile(
        "snare-drum", "Snare Drum", "S.D.", "percussion",
        sound="drum.snare-drum", clefs=("PERC",), program=None, channel=10,
        unpitched=39, percussion=True, aliases=("side drum",),
    ),
    _profile(
        "bass-drum", "Bass Drum", "B.D.", "percussion",
        sound="drum.bass-drum", clefs=("PERC",), program=None, channel=10,
        unpitched=37, percussion=True, aliases=("gran cassa", "concert bass drum"),
    ),
    _profile(
        "cymbals", "Crash Cymbals", "Cym.", "percussion",
        ms_id="cymbal", sound="metal.cymbal.crash", clefs=("PERC",),
        program=None, channel=10, unpitched=58, percussion=True,
        aliases=("cymbal", "piatti", "crash cymbals"),
    ),
    _profile(
        "suspended-cymbal", "Suspended Cymbal", "Sus. Cym.", "percussion",
        ms_id="crash-cymbal", sound="metal.cymbal.suspended", clefs=("PERC",),
        program=None, channel=10, unpitched=60, percussion=True,
        variant=(
            "MuseScore labels this instrument 'Suspended Cymbal' and identifies "
            "it as crash-cymbal, while its 'Crash Cymbals' instrument is "
            "identified as cymbal"
        ),
        variant_of="cymbals",
        aliases=("suspended cymbal",),
    ),
    _profile(
        "hand-clap", "Hand Clap", "Hd. Clp.", "percussion",
        sound="effect.hand-clap", clefs=("PERC",), program=None, channel=10,
        unpitched=40, percussion=True, aliases=("clap", "battito di mani", "palmas"),
    ),
    _profile(
        "castanets", "Castanets", "Cast.", "percussion",
        sound="wood.castanets", clefs=("PERC",), program=None, channel=10,
        unpitched=86, percussion=True, aliases=("castanet", "nacchere"),
    ),
    _profile(
        "tam-tam", "Tam-tam", "Tam-t.", "percussion",
        sound="metal.tamtam", clefs=("PERC",),
        program=None, channel=10, unpitched=53, percussion=True,
        aliases=("gong",),
    ),
    _profile(
        "triangle", "Triangle", "Tri.", "percussion",
        sound="metal.triangle", clefs=("PERC",),
        program=None, channel=10, unpitched=82, percussion=True,
    ),
    _profile(
        "tambourine", "Tambourine", "Tamb.", "percussion",
        sound="drum.tambourine", clefs=("PERC",),
        program=None, channel=10, unpitched=55, percussion=True,
    ),
    _profile(
        "woodblock", "Wood Blocks", "W. Bl.", "percussion",
        ms_id="wood-blocks", sound="wood.wood-block", clefs=("PERC",),
        program=None, channel=10, unpitched=77, percussion=True,
        aliases=("wood block", "wood-blocks", "temple blocks"),
    ),
    _profile(
        "temple-blocks", "Temple Blocks", "Temp. Bl.", "percussion",
        ms_id="temple-blocks", sound="wood.temple-block", clefs=("PERC",),
        program=None, channel=10, unpitched=77, percussion=True,
        aliases=("temple block",),
    ),
    _profile(
        "percussion", "Percussion", "Perc.", "percussion",
        sound="drum.group.set", clefs=("PERC",),
        program=None, channel=10, unpitched=39, percussion=True,
        aliases=("mixed percussion", "orchestral percussion", "aux percussion"),
    ),
    # --------------------------------------------------------------- strings
    _profile(
        "violin", "Violin", "Vln.", "strings",
        sound="strings.violin", program=41,
        absolute=(55, 103), standard=(55, 88), comfortable=(55, 84),
        aliases=("violino", "geige"),
    ),
    _profile(
        "viola", "Viola", "Vla.", "strings",
        sound="strings.viola", clefs=("C3",), program=42,
        absolute=(48, 93), standard=(48, 79), comfortable=(48, 76),
        aliases=("bratsche",),
    ),
    _profile(
        "violoncello", "Violoncello", "Vc.", "strings",
        sound="strings.cello", clefs=("F",), program=43,
        absolute=(36, 90), standard=(36, 67), comfortable=(36, 64),
        aliases=("cello", "violoncelle"),
    ),
    _profile(
        "contrabass", "Contrabass", "Cb.", "strings",
        sound="strings.contrabass", clefs=("F",),
        diatonic=-7, chromatic=-12, program=44,
        absolute=(24, 67), standard=(28, 62), comfortable=(28, 55),
        aliases=("double bass", "double-bass", "string bass", "contrabasso", "kontrabass"),
    ),
    # ---------------------------------------------- keyboards and plucked
    _profile(
        "harp", "Harp", "Hp.", "keyboards and plucked strings",
        sound="pluck.harp", clefs=("G", "F"), program=47,
        absolute=(23, 104), standard=(23, 104),
        aliases=("arpa", "harfe"),
    ),
    _profile(
        "piano", "Piano", "Pno.", "keyboards",
        sound="keyboard.piano", clefs=("G", "F"), program=1,
        absolute=(21, 108), standard=(21, 108),
        aliases=("pianoforte", "klavier"),
    ),
    _profile(
        "celesta", "Celesta", "Cel.", "keyboards",
        sound="keyboard.celesta", clefs=("G", "F"),
        diatonic=7, chromatic=12, program=9,
        absolute=(48, 113), standard=(48, 113),
        aliases=("celeste",),
    ),
    _profile(
        "harpsichord", "Harpsichord", "Hpschd.", "keyboards",
        sound="keyboard.harpsichord", clefs=("G", "F"), program=7,
        absolute=(29, 89), standard=(29, 89),
        aliases=("cembalo", "clavecin"),
    ),
    _profile(
        "accordion", "Accordion", "Acc.", "keyboards",
        sound="keyboard.accordion", clefs=("G", "F"), program=22,
        absolute=(28, 97), standard=(36, 93),
    ),
    _profile(
        "organ", "Organ", "Org.", "keyboards",
        ms_id="pipe-organ", import_id="organ", sound="keyboard.organ.pipe",
        clefs=("G", "F", "F"), program=20,
        absolute=(24, 108), standard=(24, 108),
        variant="two manual staves and an independent pedal staff",
        aliases=("pipe organ", "pipe-organ", "orgel", "orgue"),
    ),
    _profile(
        "organ-manuals", "Organ (manuals only)", "Org.", "keyboards",
        ms_id="organ", sound="keyboard.organ", clefs=("G", "F"), program=20,
        absolute=(36, 108), standard=(36, 108),
        variant="two manual staves without a pedal staff", variant_of="organ",
    ),
    _profile(
        "classical-guitar", "Classical Guitar", "Gtr.", "plucked strings",
        ms_id="guitar-nylon", sound="pluck.guitar.nylon-string", clefs=("G8vb",),
        program=25,
        absolute=(40, 83), standard=(40, 83), comfortable=(40, 76),
        aliases=("guitar", "chitarra", "nylon-string guitar", "guitar-nylon"),
    ),
    _profile(
        "mandolin", "Mandolin", "Mdn.", "plucked strings",
        sound="pluck.mandolin", program=26,
        absolute=(55, 100), standard=(55, 85),
    ),
    # ---------------------------------------------------------------- voices
    _profile(
        "voice", "Voice", "V.", "voices",
        sound="voice.vocals", program=54,
        absolute=(36, 94), standard=(40, 79),
    ),
    _profile(
        "soprano", "Soprano", "S.", "voices",
        sound="voice.soprano", program=54,
        absolute=(60, 84), standard=(60, 79), comfortable=(62, 76),
    ),
    _profile(
        "mezzo-soprano", "Mezzo-soprano", "M.S.", "voices",
        sound="voice.mezzo-soprano", program=54,
        absolute=(57, 81), standard=(57, 77),
    ),
    _profile(
        "alto-voice", "Alto", "A.", "voices",
        ms_id="alto", sound="voice.alto", program=54,
        absolute=(52, 77), standard=(55, 74), comfortable=(55, 72),
        aliases=("contralto",),
    ),
    _profile(
        "tenor-voice", "Tenor", "T.", "voices",
        ms_id="tenor", sound="voice.tenor", clefs=("G8vb",), program=54,
        absolute=(48, 72), standard=(48, 69), comfortable=(48, 67),
    ),
    _profile(
        "baritone-voice", "Baritone", "Bar.", "voices",
        ms_id="baritone", sound="voice.baritone", clefs=("F",), program=54,
        absolute=(41, 65), standard=(43, 64),
    ),
    _profile(
        "bass-voice", "Bass", "B.", "voices",
        ms_id="bass", sound="voice.bass", clefs=("F",), program=54,
        absolute=(38, 62), standard=(41, 60),
    ),
]

INSTRUMENT_CATALOG: tuple[InstrumentProfile, ...] = tuple(_PROFILES)

_BY_ID: dict[str, InstrumentProfile] = {item.id: item for item in _PROFILES}
INSTRUMENT_PROFILES: dict[str, InstrumentProfile] = dict(_BY_ID)
for _item in _PROFILES:
    INSTRUMENT_PROFILES.setdefault(_item.musescore_instrument_id, _item)

_ALIAS_INDEX: dict[str, list[InstrumentProfile]] = {}
for _item in _PROFILES:
    for _alias in _item.aliases:
        _ALIAS_INDEX.setdefault(_alias.casefold(), []).append(_item)
    _ALIAS_INDEX.setdefault(_item.name.casefold(), []).append(_item)
    if _item.instrument_sound:
        _ALIAS_INDEX.setdefault(_item.instrument_sound.casefold(), []).append(_item)


def get_instrument_profile(profile_id: str) -> InstrumentProfile:
    """Resolve a catalog id, MuseScore id, MusicXML sound, name, or unique alias."""
    key = profile_id.strip().casefold()
    direct = _BY_ID.get(key) or INSTRUMENT_PROFILES.get(key)
    if direct is not None:
        return direct
    matches = _ALIAS_INDEX.get(key, [])
    unique = {item.id: item for item in matches}
    if len(unique) == 1:
        return next(iter(unique.values()))
    if not unique:
        raise KeyError(f"Unknown instrument profile: {profile_id}")
    raise KeyError(
        f"Ambiguous instrument profile {profile_id!r}; candidates: "
        f"{', '.join(sorted(unique))}"
    )


def search_instrument_profiles(query: str = "", *, limit: int = 25) -> list[InstrumentProfile]:
    """Return catalog entries ordered by exact ID/name match and text relevance."""
    normalized = query.strip().casefold()
    bounded = max(1, min(limit, len(_PROFILES)))
    if not normalized:
        return list(_PROFILES)[:bounded]

    def rank(item: InstrumentProfile) -> tuple[int, int, str]:
        id_text = item.id.casefold()
        name_text = item.name.casefold()
        if normalized == id_text:
            score = 0
        elif normalized == name_text:
            score = 1
        elif normalized in {alias.casefold() for alias in item.aliases}:
            score = 2
        elif id_text.startswith(normalized) or name_text.startswith(normalized):
            score = 3
        elif normalized in item.search_text():
            score = 4
        else:
            score = 99
        return score, len(item.name), item.name

    ranked = [item for item in sorted(_PROFILES, key=rank) if rank(item)[0] < 99]
    return ranked[:bounded]


def instrument_families() -> list[dict[str, Any]]:
    """Return catalog families with their member counts."""
    counts: dict[str, int] = {}
    for item in _PROFILES:
        counts[item.family] = counts.get(item.family, 0) + 1
    return [{"name": name, "instruments": count} for name, count in sorted(counts.items())]
