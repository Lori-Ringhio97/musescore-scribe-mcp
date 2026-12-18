"""Instrument catalog invariants, multi-staff profiles, and percussion mapping."""

from __future__ import annotations

import pytest

from src.instruments import (
    INSTRUMENT_CATALOG,
    get_instrument_profile,
    instrument_families,
    search_instrument_profiles,
)
from src.percussion import (
    PERCUSSION_SOUNDS,
    default_sound,
    display_to_line,
    line_to_display,
    percussion_catalog,
    resolve_percussion_sound,
    sounds_for_instrument,
)


def test_catalog_is_broad_and_internally_consistent() -> None:
    assert len(INSTRUMENT_CATALOG) >= 70
    ids = [item.id for item in INSTRUMENT_CATALOG]
    assert len(ids) == len(set(ids))
    for profile in INSTRUMENT_CATALOG:
        assert profile.musescore_instrument_id
        assert profile.instrument_sound
        assert profile.name and profile.abbreviation and profile.family
        assert len(profile.clefs) == profile.staves
        assert [clef.staff for clef in profile.clefs] == list(range(1, profile.staves + 1))
        assert profile.percussion != profile.pitched


def test_families_cover_the_orchestra() -> None:
    families = {item["name"] for item in instrument_families()}
    for expected in (
        "woodwinds",
        "saxophones",
        "brass",
        "strings",
        "percussion",
        "pitched percussion",
        "keyboards",
        "voices",
    ):
        assert expected in families


@pytest.mark.parametrize(
    "instrument, tiers",
    [
        ("flute", ("absolute", "standard", "comfortable")),
        ("bb-clarinet", ("absolute", "standard", "comfortable")),
        ("horn", ("absolute", "standard", "comfortable")),
        ("violin", ("absolute", "standard", "comfortable")),
        ("piano", ("absolute", "standard")),
    ],
)
def test_range_tiers_are_present_and_ordered(instrument: str, tiers: tuple[str, ...]) -> None:
    profile = get_instrument_profile(instrument)
    for tier in tiers:
        written = profile.range_for(tier, sounding=False)  # type: ignore[arg-type]
        sounding = profile.range_for(tier, sounding=True)  # type: ignore[arg-type]
        assert written is not None and sounding is not None
        assert written.minimum <= written.maximum
        assert sounding.minimum <= sounding.maximum
    absolute = profile.absolute_sounding_pitch_range
    standard = profile.sounding_pitch_range
    assert absolute is not None and standard is not None
    # The absolute tier can never be narrower than the standard tier.
    assert absolute.minimum <= standard.minimum
    assert absolute.maximum >= standard.maximum


def test_written_range_is_derived_from_the_transposition() -> None:
    profile = get_instrument_profile("bb-clarinet")
    semitones = profile.transpose.total_chromatic()
    assert semitones == -2
    assert profile.sounding_pitch_range is not None
    assert profile.written_pitch_range is not None
    assert (
        profile.written_pitch_range.minimum
        == profile.sounding_pitch_range.minimum - semitones
    )
    assert (
        profile.written_pitch_range.maximum
        == profile.sounding_pitch_range.maximum - semitones
    )


@pytest.mark.parametrize(
    "instrument, chromatic",
    [
        ("piccolo", 12),
        ("flute", 0),
        ("bb-clarinet", -2),
        ("a-clarinet", -3),
        ("bass-clarinet", -14),
        ("eb-clarinet", 3),
        ("alto-saxophone", -9),
        ("baritone-saxophone", -21),
        ("horn", -7),
        ("bb-trumpet", -2),
        ("f-trumpet", 5),
        ("contrabassoon", -12),
        ("contrabass", -12),
        ("celesta", 12),
        ("glockenspiel", 24),
        ("xylophone", 12),
    ],
)
def test_transpositions_match_musescore(instrument: str, chromatic: int) -> None:
    assert get_instrument_profile(instrument).transpose.total_chromatic() == chromatic


def test_the_f_trumpet_sounds_above_the_written_note() -> None:
    """"In F" means a fourth up on a trumpet and a fifth down on a horn.

    The orchestral trumpet in F is the high one: written C sounds F above it,
    which is the opposite direction from the horn a reader is likelier to have
    met. Verified against MuseScore 4.7, which writes ``f-trumpet`` with
    ``transposeChromatic`` 5.
    """
    trumpet = get_instrument_profile("f-trumpet")
    horn = get_instrument_profile("horn")
    assert trumpet.transpose.chromatic == 5
    assert horn.transpose.chromatic == -7
    # written C5 sounds F5 on the trumpet and F4 on the horn
    assert 72 + trumpet.transpose.chromatic == 77
    assert 72 + horn.transpose.chromatic == 65
    assert get_instrument_profile("tromba in fa").id == "f-trumpet"


@pytest.mark.parametrize("instrument", ["classical-guitar", "tenor-voice"])
def test_octave_clef_instruments_do_not_also_transpose(instrument: str) -> None:
    """Guitar and tenor voice are displaced by an octave clef, not a transposition.

    MusicXML pitches for those instruments already are the sounding pitches, so
    a non-zero transposition would move playback an octave off.
    """
    profile = get_instrument_profile(instrument)
    assert profile.transpose.total_chromatic() == 0
    assert profile.clef_octave_change == -1
    assert profile.written_pitch_range == profile.sounding_pitch_range


@pytest.mark.parametrize(
    "instrument, staves, signs",
    [
        ("piano", 2, ["G", "F"]),
        ("harp", 2, ["G", "F"]),
        ("celesta", 2, ["G", "F"]),
        ("harpsichord", 2, ["G", "F"]),
        ("accordion", 2, ["G", "F"]),
        ("organ", 3, ["G", "F", "F"]),
        ("organ-manuals", 2, ["G", "F"]),
    ],
)
def test_multi_staff_profiles_have_one_clef_per_staff(
    instrument: str, staves: int, signs: list[str]
) -> None:
    profile = get_instrument_profile(instrument)
    assert profile.staves == staves
    assert [clef.sign for clef in profile.clefs] == signs


def test_organ_has_an_independent_pedal_staff() -> None:
    organ = get_instrument_profile("organ")
    assert organ.staves == 3
    assert organ.musescore_instrument_id == "pipe-organ"
    assert organ.variant and "pedal" in organ.variant
    manuals = get_instrument_profile("organ-manuals")
    assert manuals.variant_of == "organ"
    assert manuals.staves == 2


def test_variants_are_explicit_rather_than_approximated() -> None:
    variants = {
        item.id: item.variant_of for item in INSTRUMENT_CATALOG if item.variant_of
    }
    assert variants["organ-manuals"] == "organ"
    assert variants["bass-clarinet-bass-clef"] == "bass-clarinet"
    assert variants["euphonium-treble"] == "euphonium"
    assert variants["suspended-cymbal"] == "cymbals"
    treble = get_instrument_profile("euphonium-treble")
    assert treble.transpose.total_chromatic() == -14
    bass_clef = get_instrument_profile("bass-clarinet-bass-clef")
    assert bass_clef.clefs[0].sign == "F"


def test_alias_resolution_and_ambiguity() -> None:
    assert get_instrument_profile("clarinet").id == "bb-clarinet"
    assert get_instrument_profile("double bass").id == "contrabass"
    assert get_instrument_profile("cor anglais").id == "english-horn"
    assert get_instrument_profile("pipe-organ").id == "organ"
    assert get_instrument_profile("guitar").id == "classical-guitar"
    with pytest.raises(KeyError):
        get_instrument_profile("hurdy gurdy")


def test_search_ranks_exact_matches_first() -> None:
    results = search_instrument_profiles("horn", limit=5)
    assert results[0].id == "horn"
    assert search_instrument_profiles("", limit=3) == list(INSTRUMENT_CATALOG)[:3]


# --------------------------------------------------------------- percussion
def test_percussion_profiles_are_unpitched_with_percussion_clefs() -> None:
    for name in (
        "snare-drum",
        "bass-drum",
        "cymbals",
        "suspended-cymbal",
        "triangle",
        "tambourine",
        "tam-tam",
        "woodblock",
        "temple-blocks",
        "percussion",
    ):
        profile = get_instrument_profile(name)
        assert profile.percussion is True
        assert profile.pitched is False
        assert profile.clefs[0].sign == "percussion"
        assert profile.midi_channel == 10
        assert profile.midi_unpitched is not None


def test_pitched_percussion_uses_normal_pitch_semantics() -> None:
    for name in ("timpani", "xylophone", "glockenspiel", "vibraphone", "marimba", "tubular-bells"):
        profile = get_instrument_profile(name)
        assert profile.percussion is False
        assert profile.pitched is True
        assert profile.clefs[0].sign in {"G", "F"}
        assert profile.sounding_pitch_range is not None


@pytest.mark.parametrize(
    "instrument",
    [
        "snare-drum",
        "bass-drum",
        "cymbals",
        "suspended-cymbal",
        "triangle",
        "tambourine",
        "tam-tam",
        "woodblock",
        "percussion",
    ],
)
def test_every_percussion_instrument_has_a_default_sound(instrument: str) -> None:
    sound = default_sound(instrument)
    assert sound is not None
    assert sound.instrument_id == instrument
    assert 0 <= sound.midi_note <= 127
    assert sound.midi_unpitched == sound.midi_note + 1
    assert sound.display_step in {"A", "B", "C", "D", "E", "F", "G"}


def test_percussion_sound_ids_are_unique_and_complete() -> None:
    entries = percussion_catalog()
    assert len(entries) == len(PERCUSSION_SOUNDS)
    assert len({item["id"] for item in entries}) == len(entries)
    for entry in entries:
        assert entry["notehead"]
        assert entry["stem"] in {"up", "down", "none"}


def test_staff_line_and_display_position_are_inverse() -> None:
    # Concert snare sits on MuseScore line 3, which is the C5 position; concert
    # bass drum sits on line 7, which is F4. Both come from MuseScore's own
    # orchestral drumset.
    assert line_to_display(3) == ("C", 5)
    assert line_to_display(7) == ("F", 4)
    for line in range(-4, 10):
        step, octave = line_to_display(line)
        assert display_to_line(step, octave) == line


def test_snare_techniques_are_distinguished_by_notehead() -> None:
    """MuseScore's snare drumset holds exactly two sounds, on the same line."""
    sounds = {item.id: item for item in sounds_for_instrument("snare-drum")}
    assert set(sounds) == {"snare-drum.hit", "snare-drum.side-stick"}
    assert sounds["snare-drum.hit"].musescore_notehead == "normal"
    assert sounds["snare-drum.hit"].notehead == "normal"
    # MuseScore's "cross" notehead group is an X, and MusicXML spells that "x";
    # MusicXML's own "cross" is a plus sign. The two names must not be passed
    # through unchanged.
    assert sounds["snare-drum.side-stick"].musescore_notehead == "cross"
    assert sounds["snare-drum.side-stick"].notehead == "x"
    assert sounds["snare-drum.side-stick"].technique == "side stick"


def test_musicxml_and_musescore_noteheads_do_not_collide() -> None:
    from src.percussion import MUSESCORE_TO_MUSICXML_NOTEHEAD

    assert MUSESCORE_TO_MUSICXML_NOTEHEAD["cross"] == "x"
    assert MUSESCORE_TO_MUSICXML_NOTEHEAD["plus"] == "cross"
    assert MUSESCORE_TO_MUSICXML_NOTEHEAD["xcircle"] == "circle-x"
    assert MUSESCORE_TO_MUSICXML_NOTEHEAD["triangle-down"] == "inverted triangle"
    # Every notehead the table uses must be translatable.
    for sound in PERCUSSION_SOUNDS.values():
        assert sound.notehead


def test_single_instrument_percussion_parts_use_one_staff_line() -> None:
    """MuseScore gives a part holding one instrument a one-line staff.

    Verified against MuseScore 4.7.4 by scripts/verify_musescore_drumsets.py.
    """
    for instrument in ("snare-drum", "bass-drum", "cymbals", "suspended-cymbal",
                       "tam-tam", "tambourine", "triangle"):
        for sound in sounds_for_instrument(instrument):
            assert sound.staff_line == 0, (instrument, sound.id, sound.staff_line)


def test_multi_sound_percussion_spreads_across_the_staff() -> None:
    """Temple blocks and wood blocks are notated on distinct lines."""
    temple = sorted(item.staff_line for item in sounds_for_instrument("temple-blocks"))
    assert temple == [0, 2, 4, 6, 8]
    wood = sorted(item.staff_line for item in sounds_for_instrument("woodblock"))
    assert wood == [-1, 1]


def test_the_two_cymbals_share_a_playback_note() -> None:
    """MuseScore distinguishes the crash pair from the suspended cymbal by
    instrument, not by MIDI note: both play note 57."""
    assert default_sound("cymbals").midi_note == 57
    assert default_sound("suspended-cymbal").midi_note == 57
    assert default_sound("cymbals").musescore_instrument_id == "cymbal"
    assert default_sound("suspended-cymbal").musescore_instrument_id == "crash-cymbal"


def test_percussion_lookup_accepts_both_id_spaces() -> None:
    """MuseScore's instrument ids and the catalog's do not always agree."""
    assert default_sound("woodblock").id == default_sound("wood-blocks").id
    assert default_sound("cymbals").id == default_sound("cymbal").id
    assert default_sound("suspended-cymbal").id == default_sound("crash-cymbal").id


def test_bass_drum_uses_an_upward_stem() -> None:
    """MuseScore's concert bass drum drumset states stem up (DirectionV.UP)."""
    assert default_sound("bass-drum").stem == "up"
    assert default_sound("bass-drum").midi_note == 36


def test_resolve_percussion_sound_accepts_ids_instruments_and_names() -> None:
    # "snare-drum.rim" is kept as an alias: MuseScore calls note 37 the side
    # stick, and a stored score must keep resolving the older name.
    assert resolve_percussion_sound("snare-drum.rim").id == "snare-drum.side-stick"
    assert resolve_percussion_sound("triangle").id == "triangle.open"
    assert resolve_percussion_sound("Tam-tam").id == "tam-tam.hit"
    with pytest.raises(KeyError):
        resolve_percussion_sound("vuvuzela")


def test_every_percussion_instrument_has_a_default_sound() -> None:
    """A part can always be written without naming a stroke."""
    from src.instruments import INSTRUMENT_PROFILES

    for profile in INSTRUMENT_PROFILES.values():
        if not profile.percussion:
            continue
        assert default_sound(profile.musescore_instrument_id or profile.id) is not None, (
            profile.id
        )


def test_a_drum_note_with_no_instrument_takes_the_sound_at_its_position() -> None:
    """A recogniser's drum staff names no instrument: the line is the drum."""
    from src.percussion import sound_at_position

    assert sound_at_position("F", 4).id == "percussion.bass-drum"
    assert sound_at_position("C", 5).id == "percussion.snare"
    assert sound_at_position("C", 5, "x").id == "percussion.snare-rim"
    assert sound_at_position("G", 5, "x").id == "percussion.closed-hi-hat"
    assert sound_at_position("G", 3) is None


def test_an_unnamed_drum_note_is_resolved_by_normalization() -> None:
    from src.models import EventSpec, MeasureSpec, PartSpec, ScoreSpec
    from src.models.score import UnpitchedSpec
    from src.score.normalize import resolve_percussion_events

    event = EventSpec(id="e1", kind="unpitched", duration="1/4",
                      unpitched=UnpitchedSpec(display_step="F", display_octave=4))
    part = PartSpec(id="P13", name="Part 13", percussion=True,
                    measures=[MeasureSpec(number=1, events=[event])])
    resolve_percussion_events(ScoreSpec(title="t", parts=[part]))
    assert event.unpitched.sound_id == "percussion.bass-drum"


def test_transpositions_that_are_easy_to_get_wrong_match_musescore() -> None:
    """MuseScore 4.7.8's instruments.xml: written note to sounding note."""
    expected = {
        "alto-flute": (-3, -5),               # in G: a fourth below
        "piccolo-trumpet": (6, 10),           # in B-flat: a minor seventh above
        "bass-clarinet-bass-clef": (-1, -2),  # German notation: a second below
        "bass-clarinet": (-8, -14),           # treble clef: a ninth below
        "english-horn": (-4, -7),
        "f-trumpet": (3, 5),                  # in F: a fourth above
        "horn": (-4, -7),                     # in F: a fifth below
    }
    for identifier, (diatonic, chromatic) in expected.items():
        transpose = get_instrument_profile(identifier).transpose
        assert (transpose.diatonic, transpose.chromatic) == (diatonic, chromatic), identifier
