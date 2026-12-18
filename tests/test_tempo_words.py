"""A tempo given only in words plays at the standard mark for them; and the other
things a part copied from a printed page needs: a pickup bar 0, each part's own
key, framed words, a subtitle, a file from an old MuseScore."""

from __future__ import annotations

import asyncio
import zipfile
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.instruments import PartTemplate
from src.models import DirectionSpec
from src.score.frames import TextFrame, read_frames, restore_frames
from src.score.initializer import build_initialized_score
from src.score.musicxml import score_to_musicxml, write_musicxml
from src.score.musicxml_import import score_from_musicxml
from src.score.normalize import normalize_score
from src.score.notation import measure_events
from src.score.renderer import MuseScoreRenderer
from src.score.validator import validate_score
from src.tempo import (
    beat_of,
    names_a_tempo,
    quarters_per_minute,
    returns_to,
    standard_bpm,
    tempo_change,
)
from tests.conftest import build_score, posix_only, real_musescore


# ------------------------------------------------------------------ the table
@pytest.mark.parametrize(("words", "kind", "printed"), [
    ("rit.", "ritardando", "rit."), ("RIT.", "ritardando", "RIT."),
    ("poco rit.", "ritardando", "poco rit."), ("rall. - - -", "rallentando", "rall."),
    ("molto rall...", "rallentando", "molto rall."), ("Ritardando", "ritardando", "Ritardando"),
    ("accel. poco a poco", "accelerando", "accel. poco a poco"),
    ("poco a poco string.", "stringendo", "poco a poco string."),
    ("rit. e dim.", "ritardando", "rit. e dim."), ("allarg.", "allargando", "allarg."),
    ("smorz.", "smorzando", "smorz."), ("morendo", "morendo", "morendo"),
])
def test_a_tempo_change_is_the_palettes_line_with_the_pages_words(
        words: str, kind: str, printed: str) -> None:
    found = tempo_change(words)
    assert found is not None and (found.kind, found.words) == (kind, printed)


@pytest.mark.parametrize("words", ["a tempo", "Tempo I", "Andante sostenuto", "ritenuto",
                                   "STOP", "dolce", "", "Strings"])
def test_words_that_change_no_tempo_little_by_little_are_not_a_tempo_change(
        words: str) -> None:
    assert tempo_change(words) is None


def test_a_heading_that_names_a_tempo_is_told_from_a_character_and_a_change() -> None:
    assert names_a_tempo("Allegro moderato") and names_a_tempo("a tempo")
    assert names_a_tempo("Poco lento") and names_a_tempo("Tempo I")
    assert not names_a_tempo("dolce allegro") and not names_a_tempo("rit.")


@pytest.mark.parametrize(("words", "bpm"), [
    ("Allegro moderato", 116), ("Allegro", 138), ("Allegro con brio", 138),
    ("Andante", 92), ("Adagio", 72), ("Largo", 50), ("Moderato", 112),
    ("Presto", 184), ("Mäßig", 100), ("Très vif", 184), ("Tempo di marcia", 116),
])
def test_a_tempo_word_gives_the_middle_of_its_standard_range(words: str, bpm: int) -> None:
    guess = standard_bpm(words)
    assert guess is not None and guess.bpm == bpm
    assert guess.low <= guess.bpm <= guess.high


def test_molto_takes_the_far_end_and_non_troppo_the_near_one() -> None:
    allegro = standard_bpm("Allegro").bpm  # type: ignore[union-attr]
    assert standard_bpm("Allegro molto vivo").bpm > allegro  # type: ignore[union-attr]
    assert standard_bpm("Allegro, poco") .bpm < allegro  # type: ignore[union-attr]
    assert standard_bpm("Adagio assai").bpm < standard_bpm("Adagio").bpm  # type: ignore[union-attr]


def test_words_that_name_no_tempo_give_none_and_a_return_is_recognised() -> None:
    for words in ("Pesante", "Maestoso", "rit.", "dolce", "", None):
        assert standard_bpm(words) is None
    assert returns_to("Tempo I") == returns_to("Tempo primo") == "first"
    assert returns_to("a tempo") == "last"
    assert returns_to("Andante") is None


def test_the_beat_is_the_metres_and_sound_tempo_counts_quarters() -> None:
    assert beat_of("3", 4) == ("quarter", 0)
    assert beat_of("2", 2) == ("half", 0)
    assert beat_of("6", 8) == ("quarter", 1)
    assert beat_of("3", 8) == ("eighth", 0)
    assert quarters_per_minute(72, "quarter", 1) == 108
    assert quarters_per_minute(60, "half") == 120


# ------------------------------------------------------------------ the model
def test_a_tempo_with_words_and_no_number_takes_the_standard_mark_unprinted() -> None:
    tempo = DirectionSpec(kind="tempo", value="Allegro moderato")
    assert (tempo.bpm, tempo.bpm_from, tempo.show_metronome) == (116, "term", False)
    page = DirectionSpec(kind="tempo", value="Moderato", bpm=100)
    assert (page.bpm, page.bpm_from, page.show_metronome) == (100, None, None)
    with pytest.raises(ValueError, match="words that name a tempo"):
        DirectionSpec(kind="tempo", value="Pesante")


def score_with(words_by_bar: dict[int, str], *, time: str = "3/4", length: str = "3/4"):
    bars = max(words_by_bar)
    score = build_score(instruments=["flute"], measures=bars, time_signature=time,
                        document_id="tempo")
    for measure in score.parts[0].measures:
        measure.events = measure_events(f"c5:{length}", f"m{measure.number}")
        if measure.number in words_by_bar:
            measure.directions.append(DirectionSpec(
                kind="words", value=words_by_bar[measure.number], placement="above"))
    return score


def tempos(score) -> list[tuple]:
    return [(m.number, d.kind, d.value, d.bpm, d.beat_unit, d.beat_unit_dots)
            for m in score.parts[0].measures for d in m.directions]


def test_tempo_words_become_a_tempo_that_plays_when_the_score_is_committed() -> None:
    score = normalize_score(score_with({1: "Allegro moderato", 2: "Pesante", 3: "Andante",
                                        4: "Tempo I"}))
    assert tempos(score) == [(1, "tempo", "Allegro moderato", 116, "quarter", 0),
                             (2, "words", "Pesante", None, "quarter", 0),
                             (3, "tempo", "Andante", 92, "quarter", 0),
                             (4, "tempo", "Tempo I", 116, "quarter", 0)]
    assert validate_score(score).valid


def test_in_six_eight_the_standard_mark_counts_dotted_quarters() -> None:
    score = normalize_score(score_with({1: "Andante", 2: "a tempo"}, time="6/8",
                                       length="3/4"))
    assert tempos(score) == [(1, "tempo", "Andante", 92, "quarter", 1),
                             (2, "tempo", "a tempo", 92, "quarter", 1)]


def test_a_return_with_nothing_to_return_to_is_reported() -> None:
    score = normalize_score(score_with({1: "a tempo"}))
    assert [i.code for i in validate_score(score).errors] == ["TEMPO_WITHOUT_BPM"]


# ------------------------------------------------------------------ MusicXML
def test_an_unprinted_mark_is_words_and_a_sound_tempo_and_reads_back_as_one_tempo() -> None:
    score = normalize_score(score_with({1: "Andante"}, time="6/8", length="3/4"))
    written = score_to_musicxml(score)
    direction = ET.fromstring(written.split("\n", 2)[2]).find("part/measure/direction")
    assert direction is not None
    assert direction.find(".//metronome") is None
    assert direction.findtext(".//words") == "Andante"
    assert direction.find("sound").get("tempo") == "138"     # 92 dotted quarters
    [back] = score_from_musicxml(written).parts[0].measures[0].directions
    assert (back.kind, back.value, back.bpm, back.show_metronome) == (
        "tempo", "Andante", 138, False)


def test_words_are_written_at_their_size_and_the_subtitle_as_a_subtitle() -> None:
    score = score_with({1: "Basso"})
    score.parts[0].measures[0].directions[0].size = 8
    score.subtitle = "I. Allegro"
    root = ET.fromstring(score_to_musicxml(score).split("\n", 2)[2])
    assert root.find(".//words").get("font-size") == "8"
    subtitle = [c for c in root.findall("credit") if c.findtext("credit-type") == "subtitle"]
    assert [c.findtext("credit-words") for c in subtitle] == ["I. Allegro"]


# ------------------------------------------------------------------ the initializer
def test_each_part_prints_its_own_key_and_a_pickup_is_bar_zero() -> None:
    score = build_initialized_score(
        title="Suite", measures=3, first_measure_number=0, pickup="1/4",
        time_signature="3/4", key_fifths=-3,
        parts=[PartTemplate(instrument=name) for name in
               ("flute", "clarinet", "alto-saxophone", "baritone-saxophone", "horn")])
    assert [p.default_key.fifths for p in score.parts] == [-3, -1, 0, 0, -2]
    first = score.parts[0].measures[0]
    assert (first.number, first.actual_duration, first.implicit) == (0, "1/4", True)
    copied = build_initialized_score(
        title="Part", measures=1, key_fifths=0, key_is_written=True,
        parts=[PartTemplate(instrument="baritone-saxophone")])
    assert copied.parts[0].default_key.fifths == 0
    with pytest.raises(ValueError, match="first_measure_number 0 is a pickup"):
        build_initialized_score(title="x", measures=2, first_measure_number=0,
                                parts=[PartTemplate(instrument="flute")])
    with pytest.raises(ValueError, match="shorter than its bar"):
        build_initialized_score(title="x", measures=2, pickup="3/4", time_signature="3/4",
                                parts=[PartTemplate(instrument="flute")])


# ------------------------------------------------------------------ frames
def test_a_framed_word_is_found_where_it_stands(tmp_path: Path) -> None:
    score = score_with({1: "Basso"})
    score.parts[0].measures[0].directions[0].enclosure = "rectangle"
    score.parts[0].measures[0].directions[0].offset = "1/2"
    score.parts[0].measures[0].directions.append(
        DirectionSpec(kind="rehearsal", value="A", enclosure="none"))
    path = write_musicxml(score, tmp_path / "f.musicxml")
    assert sorted(read_frames(path), key=lambda f: f.at) == [
        TextFrame(part=0, bar=0, staff=1, at=Fraction(0), text="A", frame="0"),
        TextFrame(part=0, bar=0, staff=1, at=Fraction(1, 2), text="Basso", frame="1")]


def test_the_frame_is_written_into_the_text_musescore_made(tmp_path: Path) -> None:
    document = ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
                '<Part id="1"><Staff id="1"/></Part><Staff id="1"><Measure><voice>'
                '<TimeSig><sigN>3</sigN><sigD>4</sigD></TimeSig>'
                '<StaffText><text><font size="8"/>Basso</text></StaffText>'
                '<Chord><durationType>half</durationType><Note><pitch>72</pitch><tpc>14</tpc>'
                '</Note></Chord><StaffText><text>Basso</text></StaffText>'
                '<Chord><durationType>quarter</durationType><Note><pitch>72</pitch>'
                '<tpc>14</tpc></Note></Chord></voice></Measure></Staff></Score></museScore>')
    path = tmp_path / "f.mscz"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("f.mscx", document)
    report = restore_frames(path, [TextFrame(part=0, bar=0, staff=1, at=Fraction(1, 2),
                                             text="Basso", frame="1")])
    assert report == {"restored": 1, "not_found": 0}
    with zipfile.ZipFile(path) as archive:
        texts = ET.fromstring(archive.read("f.mscx")).iter("StaffText")
        assert [t.findtext("frameType") for t in texts] == [None, "1"]


# ------------------------------------------------------------------ an old file
@posix_only
def test_a_file_musescore_will_not_open_as_it_stands_is_opened_anyway(
        tmp_path: Path, make_settings) -> None:
    script = tmp_path / "mscore"
    script.write_text(
        "#!/bin/sh\nforce=no\n"
        'while [ $# -gt 0 ]; do case "$1" in -o) shift; out="$1";; -f) force=yes;; esac; '
        "shift; done\n"
        'if [ "$force" = yes ]; then printf "XML" > "$out"; exit 0; fi\nexit 40\n')
    script.chmod(0o755)
    renderer = MuseScoreRenderer(make_settings(musescore_executable=str(script)))
    source = tmp_path / "old.mscz"
    source.write_bytes(b"PK")
    result = asyncio.run(renderer.export(source, tmp_path / "out.musicxml"))
    assert result["forced"] is True and "anyway" in result["forced_note"]
    assert (tmp_path / "out.musicxml").read_text() == "XML"


# ------------------------------------------------------------------ in MuseScore
MUSESCORE = real_musescore()


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_musescore_plays_the_word_and_keeps_the_frame_and_the_subtitle(tmp_path: Path) -> None:
    score = score_with({1: "Allegro moderato", 2: "Basso"})
    score.parts[0].measures[1].directions[0].enclosure = "rectangle"
    score.subtitle = "I. Allegro"
    normalize_score(score)
    source = write_musicxml(score, tmp_path / "s.musicxml")
    result = MuseScoreRenderer()._export_sync(source, tmp_path / "s.mscx")
    assert result["frames"] == {"restored": 1, "not_found": 0}
    root = ET.parse(tmp_path / "s.mscx").getroot()
    [tempo] = root.iter("Tempo")
    assert float(tempo.findtext("tempo") or 0) == pytest.approx(116 / 60, abs=1e-3)
    assert "".join(tempo.find("text").itertext()) == "Allegro moderato"  # type: ignore[union-attr]
    framed = [t for t in root.iter("StaffText") if "Basso" in "".join(t.itertext())]
    assert [t.findtext("frameType") for t in framed] == ["1"]
    assert "I. Allegro" in [
        "".join(t.find("text").itertext()) for t in root.iter("Text")  # type: ignore[union-attr]
        if t.findtext("style") == "subtitle"]


def test_an_accented_tempo_word_names_a_tempo() -> None:
    """French and German terms are matched folded; the heading test must fold them too."""
    for words in ("Très lent", "Animé", "Modéré", "Mäßig", "Più lento"):
        assert names_a_tempo(words), words


def test_a_term_slower_than_the_metronome_keeps_its_own_range() -> None:
    """The nearest metronome mark to Larghissimo's 22 is 40, outside its range."""
    for term in ("Larghissimo", "Grave", "Adagissimo"):
        guess = standard_bpm(term)
        assert guess is not None and guess.low <= guess.bpm <= guess.high, (term, guess)
