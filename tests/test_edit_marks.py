"""Marks added, moved, changed and removed in an existing MuseScore file."""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.score.marks import MarksError, _make_technique, edit_score_marks, technique_of
from tests.conftest import real_musescore

MUSESCORE = real_musescore()
pytestmark = [pytest.mark.musescore,
              pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line")]


@pytest.fixture
def made(tmp_path: Path):
    """A three-bar flute part in MuseScore's own file, an ff on bar 1."""
    from src.models import DirectionSpec
    from src.score.musicxml import score_to_musicxml
    from src.score.notation import measure_events
    from src.score.renderer import MuseScoreRenderer
    from tests.conftest import build_score

    renderer = MuseScoreRenderer()
    built = build_score(instruments=["flute"], measures=3)
    for index, line in enumerate(("c5:1/4 d5:1/4 e5:1/4 f5:1/4",
                                  "g5:1/8 a5:1/8 r:1/4 g5:1/2", "c5:1/1")):
        built.parts[0].measures[index].events = measure_events(line, f"m{index}-")
    built.parts[0].measures[0].directions = [DirectionSpec(kind="dynamic", value="ff")]
    source = tmp_path / "s.musicxml"
    source.write_text(score_to_musicxml(built), encoding="utf-8")
    mscz = tmp_path / "s.mscz"
    renderer._export_sync(source, mscz)
    return mscz, renderer._export_sync


def _read(path: Path, convert, tmp_path: Path):
    from src.score.musicxml_import import load_musicxml
    from src.score.notation import score_notation

    out = tmp_path / f"{path.stem}.musicxml"
    convert(path, out)
    return [row.get("marks", []) for row in
            score_notation(load_musicxml(out), marks=True)[0]["measures"]]


def test_a_dynamic_moves_and_words_are_added_and_changed(made, tmp_path: Path) -> None:
    source, convert = made
    out = tmp_path / "out.mscz"
    edit_score_marks(source, out, "1", [
        {"action": "move", "mark": "dynamic", "bar": 1, "value": "ff",
         "to_bar": 2, "to_beat": "1/8"},
        {"action": "add", "mark": "text", "bar": 3, "text": "dolce", "placement": "below"},
        {"action": "change", "mark": "text", "bar": 3, "text": "dolce", "new_text": "espress."},
        {"action": "add", "mark": "rehearsal", "bar": 2, "text": "2", "frame": "square"},
    ], convert)
    marks = _read(out, convert, tmp_path)
    assert marks[0] == []
    assert "dynamic ff @1/8" in marks[1] and any(m.startswith("rehearsal 2") for m in marks[1])
    assert marks[2] == ["words espress."]


def test_a_hairpin_is_added_from_one_beat_to_another_and_removed(made, tmp_path: Path) -> None:
    source, convert = made
    out, back = tmp_path / "out.mscz", tmp_path / "back.mscz"
    edit_score_marks(source, out, "1", [
        {"action": "add", "mark": "hairpin", "value": "diminuendo", "bar": 1, "beat": "1/4",
         "to_bar": 2, "to_beat": "1/4"}], convert)
    assert "wedge diminuendo @1/4" in _read(out, convert, tmp_path)[0]
    edit_score_marks(out, back, "1", [{"action": "remove", "mark": "hairpin", "bar": 1}],
                     convert)
    assert not any("wedge" in m for marks in _read(back, convert, tmp_path) for m in marks)


def test_a_repeat_opens_and_closes_where_asked(made, tmp_path: Path) -> None:
    source, convert = made
    out = tmp_path / "out.mscz"
    edit_score_marks(source, out, "1", [
        {"action": "start_repeat", "bar": 2},
        {"action": "bar_line", "bar": 3, "style": "end_repeat"},
        {"action": "add", "mark": "ending", "text": "1.", "bar": 3}], convert)
    marks = _read(out, convert, tmp_path)
    assert "repeat forward" in marks[1]
    assert "repeat backward" in marks[2] and "ending 1 start" in marks[2]


def test_nothing_is_written_when_one_change_cannot_be_made(made, tmp_path: Path) -> None:
    source, convert = made
    out = tmp_path / "out.mscz"
    with pytest.raises(MarksError) as caught:
        edit_score_marks(source, out, "1", [
            {"action": "add", "mark": "dynamic", "bar": 1, "value": "zz"},
            {"action": "add", "mark": "text", "bar": 2, "beat": "3/8", "text": "x"},
            {"action": "remove", "mark": "dynamic", "bar": 3, "value": "pp"},
            {"action": "add", "mark": "dynamic", "bar": 9, "value": "p"}], convert)
    problems = caught.value.problems
    assert [problem["change"] for problem in problems] == [1, 2, 3, 4]
    assert "not a dynamic" in problems[0]["problem"]
    assert "no note or rest starts" in problems[1]["problem"]
    assert "no dynamic in bar 3" in problems[2]["problem"]
    assert "there is no bar 9" in problems[3]["problem"]
    assert not out.exists()


def _mscx(path: Path) -> ET.Element:
    with zipfile.ZipFile(path) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".mscx")
                    and not n.startswith("Excerpts/"))
        return ET.fromstring(archive.read(name))


def _lines(root: ET.Element) -> list[tuple[int, str, str, str]]:
    """Each tempo change of the top staff: (bar, words, kind, where it ends)."""
    staff = root.find("Score/Staff")
    assert staff is not None
    out = []
    for number, measure in enumerate(staff.findall("Measure"), start=1):
        for spanner in measure.iter("Spanner"):
            inner = spanner.find("GradualTempoChange")
            if spanner.get("type") == "GradualTempoChange" and inner is not None:
                where = spanner.find("next/location")
                assert where is not None
                out.append((number, inner.findtext("beginText") or "",
                            inner.findtext("tempoChangeType") or "",
                            f"{where.findtext('measures') or 0} "
                            f"{where.findtext('fractions') or 0}"))
    return out


def test_tempo_words_given_as_text_are_written_as_the_palettes_tempo_marks(
        made, tmp_path: Path) -> None:
    source, convert = made
    out = tmp_path / "out.mscz"
    report = edit_score_marks(source, out, "1", [
        {"action": "add", "mark": "text", "bar": 1, "text": "Andante"},
        {"action": "add", "mark": "text", "bar": 2, "beat": "1/4", "text": "poco rit."},
        {"action": "add", "mark": "text", "bar": 3, "text": "a tempo"},
    ], convert)
    assert [change["added"] for change in report.changes] == ["tempo", "tempo_change", "tempo"]
    assert all("palette" in change["note"] for change in report.changes)
    root = _mscx(out)
    assert not list(root.iter("StaffText"))
    andante, back = root.iter("Tempo")
    assert back.findtext("type") == "aTempo" and back.findtext("followText") == "1"
    assert back.findtext("tempo") == andante.findtext("tempo")
    # a bar long, but the "a tempo" on the next downbeat comes sooner
    assert _lines(root) == [(2, "poco rit.", "ritardando", "1 -1/4")]


def test_a_tempo_change_runs_where_asked_and_is_removed(made, tmp_path: Path) -> None:
    source, convert = made
    out, back = tmp_path / "out.mscz", tmp_path / "back.mscz"
    edit_score_marks(source, out, "1", [
        {"action": "add", "mark": "tempo_change", "text": "rall.", "bar": 1, "beat": "1/4",
         "to_bar": 2, "to_beat": "1/2"}], convert)
    assert _lines(_mscx(out)) == [(1, "rall.", "rallentando", "1 1/4")]
    edit_score_marks(out, back, "1", [
        {"action": "remove", "mark": "tempo_change", "bar": 1, "text": "rall."}], convert)
    assert _lines(_mscx(back)) == []


def test_a_tempo_change_or_a_return_that_cannot_be_is_a_problem(made, tmp_path: Path) -> None:
    source, convert = made
    with pytest.raises(MarksError) as caught:
        edit_score_marks(source, tmp_path / "out.mscz", "1", [
            {"action": "add", "mark": "tempo_change", "text": "dolce", "bar": 1},
            {"action": "add", "mark": "text", "text": "a tempo", "bar": 2}], convert)
    first, second = caught.value.problems
    assert "a tempo change is rit., rall." in first["problem"]
    assert "no tempo before it" in second["problem"]


def test_musicxml_tempo_words_come_out_as_the_palettes_marks(tmp_path: Path) -> None:
    """MuseScore reads a MusicXML "rit." as staff text and its dashes as a text
    line; the file it makes has the palette's tempo change in their place."""
    from src.models import DirectionSpec
    from src.score.musicxml import score_to_musicxml
    from src.score.normalize import resolve_tempo_words
    from src.score.notation import measure_events
    from src.score.renderer import MuseScoreRenderer
    from tests.conftest import build_score

    built = build_score(instruments=["flute", "oboe"], measures=4)
    for part in built.parts:
        for index, line in enumerate(("c5:1/4 d5:1/4 e5:1/4 f5:1/4", "g5:1/2 g5:1/2",
                                      "c5:1/1", "e5:1/1")):
            part.measures[index].events = measure_events(line, f"{part.id}m{index}-")
    flute, oboe = (part.measures for part in built.parts)
    flute[0].directions = [DirectionSpec(kind="words", value="Andante", font_weight="bold",
                                         size=12)]
    flute[1].directions = [DirectionSpec(kind="words", value="rit.", offset="1/2")]
    oboe[1].directions = [DirectionSpec(kind="words", value="rit.", offset="1/2")]
    flute[2].directions = [DirectionSpec(kind="words", value="rall.", offset="0"),
                           DirectionSpec(kind="dashes", value="start", offset="0")]
    flute[3].directions = [DirectionSpec(kind="dashes", value="stop", offset="1/1")]
    resolve_tempo_words(built)
    source, out = tmp_path / "t.musicxml", tmp_path / "t.mscz"
    source.write_text(score_to_musicxml(built), encoding="utf-8")
    result = MuseScoreRenderer()._export_sync(source, out)
    assert result["tempo_marks"]["tempo_changes"] == 2
    root = _mscx(out)
    assert not list(root.iter("StaffText")) and not list(root.iter("TextLine"))
    (andante,) = root.iter("Tempo")
    words = andante.find("text")
    assert words is not None and words.text == "Andante" and not list(words)
    # the oboe's "rit." is the flute's: one line over the system, up to the
    # "rall." on the next downbeat; the dashes are the rall.'s line
    assert _lines(root) == [(2, "rit.", "ritardando", "1 -1/2"),
                            (3, "rall.", "rallentando", "1 1/1")]


def test_a_tempo_change_drawn_as_a_text_line_and_a_bold_tempo_become_the_palettes(
        tmp_path: Path) -> None:
    """MusicXML from elsewhere puts "rit." and its dashes in one direction, which
    MuseScore reads as a text line, and prints its tempo words bold at a size."""
    from src.score.renderer import MuseScoreRenderer

    def bar(number: int, direction: str = "") -> str:
        head = ("<attributes><divisions>1</divisions><time><beats>4</beats>"
                "<beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line>"
                "</clef></attributes>") if number == 1 else ""
        return (f'<measure number="{number}">{head}{direction}<note><pitch><step>C</step>'
                "<octave>5</octave></pitch><duration>4</duration><type>whole</type>"
                "</note></measure>")

    tempo = ('<direction placement="above"><direction-type><words font-weight="bold" '
             'font-size="12">Allegro</words></direction-type><sound tempo="138"/></direction>')
    rit = ('<direction placement="above"><direction-type><words>rit.</words>'
           '</direction-type><direction-type><dashes type="start" number="1"/>'
           "</direction-type></direction>")
    stop = '<direction><direction-type><dashes type="stop" number="1"/></direction-type></direction>'
    back = ('<direction placement="above"><direction-type><words font-weight="bold">a tempo'
            '</words></direction-type><sound tempo="138"/></direction>')
    source = tmp_path / "x.musicxml"
    source.write_text(
        '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0"><part-list>'
        '<score-part id="P1"><part-name>Flute</part-name></score-part></part-list>'
        f'<part id="P1">{bar(1, tempo)}{bar(2, rit)}{bar(3)}{bar(4, stop + back)}</part>'
        "</score-partwise>", encoding="utf-8")
    out = tmp_path / "x.mscz"
    result = MuseScoreRenderer()._export_sync(source, out)
    assert result["tempo_marks"] == {"tempo_changes": 1, "returns": 1, "unformatted": 2,
                                    "techniques": 0}
    root = _mscx(out)
    assert not list(root.iter("TextLine"))
    allegro, again = root.iter("Tempo")
    assert [t.find("text").text for t in (allegro, again)] == ["Allegro", "a tempo"]  # type: ignore[union-attr]
    assert again.findtext("type") == "aTempo"
    assert _lines(root) == [(2, "rit.", "ritardando", "2 0")]


@pytest.fixture
def two_staves(tmp_path: Path):
    """A flute and an oboe, two bars of quarters each, in MuseScore's own file."""
    from src.score.musicxml import score_to_musicxml
    from src.score.notation import measure_events
    from src.score.renderer import MuseScoreRenderer
    from tests.conftest import build_score

    renderer = MuseScoreRenderer()
    built = build_score(instruments=["flute", "oboe"], measures=2)
    for part in built.parts:
        for index, measure in enumerate(part.measures):
            measure.events = measure_events("c5:1/4 d5:1/4 e5:1/4 f5:1/4",
                                            f"{part.id}m{index}-")
    source = tmp_path / "two.musicxml"
    source.write_text(score_to_musicxml(built), encoding="utf-8")
    mscz = tmp_path / "two.mscz"
    renderer._export_sync(source, mscz)
    return mscz, renderer._export_sync


def _read_parts(path: Path, convert, tmp_path: Path) -> list[list[list[str]]]:
    from src.score.musicxml_import import load_musicxml
    from src.score.notation import score_notation

    out = tmp_path / f"{path.stem}.musicxml"
    convert(path, out)
    return [[row.get("marks", []) for row in part["measures"]]
            for part in score_notation(load_musicxml(out), marks=True)]


def test_a_change_that_names_its_staff_goes_there(two_staves, tmp_path: Path) -> None:
    source, convert = two_staves
    out = tmp_path / "out.mscz"
    report = edit_score_marks(source, out, "1", [
        {"action": "add", "mark": "text", "bar": 1, "text": "IN 2"},
        {"action": "add", "mark": "text", "bar": 2, "text": "IN 2", "staff": "2"},
        {"action": "add", "mark": "hairpin", "value": "decrescendo", "bar": 1,
         "beat": "1/4", "to_bar": 1, "to_beat": "3/4", "staff": "2"}], convert)
    flute, oboe = _read_parts(out, convert, tmp_path)
    assert flute[0] == ["words IN 2"] and flute[1] == []
    assert oboe[1] == ["words IN 2"]
    assert "wedge diminuendo @1/4" in oboe[0]
    assert not any("wedge" in mark for mark in flute[0])
    assert report.changes[1]["staff"] and "staff" not in report.changes[0]


def test_a_key_a_change_does_not_take_is_a_problem(two_staves, tmp_path: Path) -> None:
    source, convert = two_staves
    out = tmp_path / "out.mscz"
    with pytest.raises(MarksError) as caught:
        edit_score_marks(source, out, "1", [
            {"action": "add", "mark": "text", "bar": 1, "text": "IN 2", "stave": "2"},
            {"action": "add", "mark": "text", "bar": 1, "text": "x", "staff": "9"}], convert)
    problems = caught.value.problems
    assert "the key 'stave' is not part of a change" in problems[0]["problem"]
    assert "no staff '9'" in problems[1]["problem"] and problems[1]["staff"] == "9"
    assert not out.exists()


@pytest.mark.parametrize(("words", "kind"), [
    ("pizz.", "pizzicato"), ("Arco", "natural"), ("con  sord.", "mute"),
    ("senza sord.", "open"), ("col legno", "col_legno"), ("sul pont.", "sul_ponticello"),
    ("dolce", None), ("", None), (None, None)])
def test_words_that_name_a_way_of_playing_are_known(words, kind) -> None:
    assert technique_of(words) == kind


def test_pizz_and_arco_become_the_palettes_techniques_with_their_words() -> None:
    """As staff text they print and never sound; as the palette's marks they play."""
    pizz = ET.fromstring("<StaffText><eid>a</eid><text>pizz.</text></StaffText>")
    _make_technique(pizz, "pizzicato")
    assert pizz.tag == "PlayTechAnnotation"
    assert pizz.findtext("playTechType") == "pizzicato" and pizz.findtext("text") == "pizz."
    arco = ET.fromstring("<StaffText><text>arco</text></StaffText>")
    _make_technique(arco, "natural")
    assert arco.tag == "PlayTechAnnotation" and arco.find("playTechType") is None
