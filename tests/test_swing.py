"""Words that ask for swing play it: in the model, in MusicXML, in the file MuseScore
makes from it, and in a finished file changed by edit_score_file_marks."""

from __future__ import annotations

import zipfile
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from pydantic import ValidationError

from src.models import DirectionSpec
from src.score.marks import MarksError, edit_marks
from src.score.mscore_file import ScoreFile
from src.score.musicxml import score_to_musicxml, write_musicxml
from src.score.musicxml_import import load_musicxml
from src.score.notation import measure_events, measure_marks, score_notation
from src.score.renderer import MuseScoreRenderer
from src.score.swings import (
    Swing,
    add_to_notation,
    file_swings,
    read_swings,
    restore_swings,
)
from src.swing import as_parts, from_parts, swing_of
from tests.conftest import build_score, real_musescore


# ------------------------------------------------------------------ the words
@pytest.mark.parametrize(("words", "ratio", "unit"), [
    ("Swing", 67, "eighth"), ("Swing Feel", 67, "eighth"), ("Medium swing", 67, "eighth"),
    ("Shuffle", 67, "eighth"), ("Swung 8ths", 67, "eighth"), ("16th swing", 67, "16th"),
    ("Straight 8ths", 50, "eighth"), ("Even eighths", 50, "eighth"), ("Straight", 50, "eighth"),
    ("No swing", 50, "eighth"), ("Latin", 50, "eighth"), ("Bossa nova", 50, "eighth"),
    ("Straight 16ths", 50, "16th"),
])
def test_words_that_name_a_feel_give_its_swing(words: str, ratio: int, unit: str) -> None:
    feel = swing_of(words)
    assert feel is not None and (feel.ratio, feel.unit) == (ratio, unit)


@pytest.mark.parametrize("words", ["Straight mute", "con sord.", "Allegro", "Pesante", "",
                                   None, "dolce"])
def test_other_words_ask_for_no_swing(words: str | None) -> None:
    assert swing_of(words) is None


@pytest.mark.parametrize("ratio", range(51, 81))
def test_a_ratio_survives_musicxml_first_and_second(ratio: int) -> None:
    first, second = as_parts(ratio)
    assert from_parts(first, second) == ratio
    assert as_parts(67) == (2, 1) and as_parts(60) == (3, 2) and as_parts(75) == (3, 1)


# ------------------------------------------------------------------ the model
def test_a_heading_that_names_a_feel_swings_and_others_do_not() -> None:
    assert DirectionSpec(kind="words", value="Swing feel").swing == 67
    assert DirectionSpec(kind="tempo", value="Medium swing", bpm=160).swing == 67
    assert DirectionSpec(kind="words", value="Latin").swing == 50
    assert DirectionSpec(kind="words", value="Swung 16ths").swing_unit == "16th"
    assert DirectionSpec(kind="words", value="dolce").swing is None
    assert DirectionSpec(kind="rehearsal", value="Swing").swing is None
    assert DirectionSpec(kind="words", value="Swing", swing=60).swing == 60
    with pytest.raises(ValidationError):
        DirectionSpec(kind="words", value="Swing", swing=95)


def swing_score():
    score = build_score(instruments=["alto-saxophone"], measures=3, document_id="swing")
    heads = {1: DirectionSpec(kind="tempo", value="Swing feel", bpm=160),
             2: DirectionSpec(kind="words", value="Latin"),
             3: DirectionSpec(kind="words", value="Swing", offset="1/2")}
    for measure in score.parts[0].measures:
        measure.events = measure_events("c5:1/8 d5:1/8 e5:1/4 f5:1/8 g5:1/8 a5:1/4",
                                        f"m{measure.number}")
        measure.directions.append(heads[measure.number])
    return score


def test_musicxml_says_the_swing_and_reads_it_back(tmp_path: Path) -> None:
    root = ET.fromstring(score_to_musicxml(swing_score()).split("\n", 2)[2])
    sounds = [d.find("sound") for d in root.iter("direction")]
    first = sounds[0]
    assert first is not None and first.get("tempo") == "160"
    assert [first.findtext("swing/first"), first.findtext("swing/second"),
            first.findtext("swing/swing-type")] == ["2", "1", "eighth"]
    assert sounds[1] is not None and sounds[1].find("swing/straight") is not None
    path = write_musicxml(swing_score(), tmp_path / "s.musicxml")
    back = load_musicxml(path)
    swung = [(m.number, d.swing) for m in back.parts[0].measures for d in m.directions
             if d.swing is not None]
    assert swung == [(1, 67), (2, 50), (3, 67)]
    assert read_swings(path) == [
        Swing(0, 0, 1, Fraction(0), 67, "eighth", "Swing feel"),
        Swing(0, 1, 1, Fraction(0), 50, "eighth", "Latin"),
        Swing(0, 2, 1, Fraction(1, 2), 67, "eighth", "Swing")]


def test_another_programs_swing_is_read_as_its_ratio(tmp_path: Path) -> None:
    path = write_musicxml(swing_score(), tmp_path / "s.musicxml")
    text = path.read_text().replace("<first>2</first>", "<first>3</first>", 1)
    text = text.replace("<swing-type>eighth</swing-type>", "<swing-type>16th</swing-type>", 1)
    path.write_text(text)
    [direction] = [d for d in load_musicxml(path).parts[0].measures[0].directions
                   if d.swing is not None]
    assert (direction.swing, direction.swing_unit) == (75, "16th")


def test_the_marks_say_how_the_bar_plays() -> None:
    measures = swing_score().parts[0].measures
    assert "swing 67" in measure_marks(measures[0])
    assert "straight" in measure_marks(measures[1])
    assert "swing 67 @1/2" in measure_marks(measures[2])
    assert not any("swing" in m for m in measure_marks(measures[0], swing=False)
                   if not m.startswith("tempo"))


# ------------------------------------------------------------------ MuseScore's file
FILE = ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
        '<Part id="1"><Staff id="1"/></Part><Staff id="1">'
        '<Measure><voice><TimeSig><sigN>2</sigN><sigD>4</sigD></TimeSig>'
        '<StaffText><swing unit="eighth" ratio="50"/><text>Swing</text></StaffText>'
        '<Chord><durationType>half</durationType><Note><pitch>72</pitch><tpc>14</tpc>'
        '</Note></Chord></voice></Measure>'
        '<Measure><voice><Chord><durationType>quarter</durationType><Note><pitch>72</pitch>'
        '<tpc>14</tpc></Note></Chord><Tempo><tempo>2</tempo><text>Swing feel</text></Tempo>'
        '<Chord><durationType>quarter</durationType><Note><pitch>74</pitch><tpc>16</tpc>'
        '</Note></Chord></voice></Measure>'
        '</Staff></Score></museScore>')


def made_file(tmp_path: Path) -> Path:
    path = tmp_path / "f.mscz"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("f.mscx", FILE)
    return path


def staff_texts(path: Path) -> list[ET.Element]:
    with zipfile.ZipFile(path) as archive:
        return list(ET.fromstring(archive.read("f.mscx")).iter("StaffText"))


def test_the_ratio_musescore_misread_is_set_right_and_a_tempo_gets_a_hidden_text(
        tmp_path: Path) -> None:
    path = made_file(tmp_path)
    report = restore_swings(path, [
        Swing(0, 0, 1, Fraction(0), 67, "eighth", "Swing"),
        Swing(0, 1, 1, Fraction(1, 4), 67, "eighth", "Swing feel"),
        Swing(0, 5, 1, Fraction(0), 50, "eighth")])
    assert report == {"restored": 1, "added": 1, "not_found": 1}
    texts = staff_texts(path)
    assert [t.find("swing").attrib for t in texts] == [  # type: ignore[union-attr]
        {"unit": "eighth", "ratio": "67"}, {"unit": "eighth", "ratio": "67"}]
    assert [t.findtext("visible") for t in texts] == [None, "0"]
    with zipfile.ZipFile(path) as archive:
        second = ET.fromstring(archive.read("f.mscx")).findall(".//Measure")[1]
    # before the note it stands on, the second beat
    assert [c.tag for c in second.find("voice")] == [  # type: ignore[union-attr]
        "Chord", "Tempo", "StaffText", "Chord"]
    assert [(s.bar, s.describe()) for s in file_swings(path)] == [
        (0, "swing 67"), (1, "swing 67 @1/4, not printed")]


def test_a_file_swing_is_reported_among_its_bars_marks(tmp_path: Path) -> None:
    path = made_file(tmp_path)
    score = build_score(instruments=["flute"], measures=2, time_signature="2/4")
    rows = score_notation(score, marks=True)
    add_to_notation(rows, score, file_swings(path))
    assert [m.get("marks") for m in rows[0]["measures"]] == [["straight"], None]


NUMBERS = {"1": 1, "2": 2}


def test_a_swing_is_added_changed_and_removed_in_a_finished_file(tmp_path: Path) -> None:
    path = made_file(tmp_path)
    with ScoreFile.open(path) as sf:
        edit_marks(sf, "1", [
            {"action": "add", "mark": "swing", "bar": 2, "beat": "1/4",
             "text": "Straight 8ths"},
            {"action": "change", "mark": "swing", "bar": 1, "ratio": 60},
        ], NUMBERS)
        sf.save_as(tmp_path / "a.mscz")
    assert [(s.bar, s.describe(), s.words) for s in file_swings(tmp_path / "a.mscz")] == [
        (0, "swing 60", "Swing"), (1, "straight @1/4", "Straight 8ths")]
    with ScoreFile.open(tmp_path / "a.mscz") as sf:
        edit_marks(sf, "1", [
            {"action": "remove", "mark": "swing", "bar": 2},
            {"action": "add", "mark": "swing", "bar": 2},
        ], NUMBERS)
        sf.save_as(tmp_path / "b.mscz")
    assert [(s.bar, s.describe()) for s in file_swings(tmp_path / "b.mscz")] == [
        (0, "swing 60"), (1, "swing 67, not printed")]


def test_a_swing_out_of_range_changes_nothing(tmp_path: Path) -> None:
    with ScoreFile.open(made_file(tmp_path)) as sf, pytest.raises(MarksError) as error:
        edit_marks(sf, "1", [{"action": "add", "mark": "swing", "bar": 1, "ratio": 95},
                             {"action": "add", "mark": "swing", "bar": 2, "unit": "half"}],
                   NUMBERS)
    assert [p["problem"][:14] for p in error.value.problems] == [
        "a swing's rati", "a swing's unit"]


# ------------------------------------------------------------------ in MuseScore
MUSESCORE = real_musescore()


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_musescore_plays_the_swing_the_words_ask_for(tmp_path: Path) -> None:
    source = write_musicxml(swing_score(), tmp_path / "s.musicxml")
    result = MuseScoreRenderer()._export_sync(source, tmp_path / "s.mscz")
    # the tempo's swing has no staff text of MuseScore's making to stand on
    assert result["swing"] == {"restored": 2, "added": 1, "not_found": 0}
    assert [(s.bar, s.describe()) for s in file_swings(tmp_path / "s.mscz")] == [
        (0, "swing 67, not printed"), (1, "straight"), (2, "swing 67 @1/2")]
