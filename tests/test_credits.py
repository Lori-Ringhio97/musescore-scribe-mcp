"""The texts at the top of the first page, and a player's part named only there."""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.score.credits import is_one_part_musicxml, name_the_part_at_the_top, set_credits
from src.score.mscore_file import ScoreFileError

FRAME = ("<VBox><height>10</height><eid>frameEid_A</eid>"
         "<Text><eid>titleEid_A</eid><style>title</style>"
         '<text><font size="24"/>Prova</text></Text>'
         "<Text><eid>composerEid_A</eid><style>composer</style>"
         '<text><font size="12"/>Anonimo</text></Text></VBox>')
PART_FRAME = ("<VBox><height>10</height><eid>pframe_A</eid><linkedTo>frameEid_A</linkedTo>"
              "<Text><eid>ptitle_A</eid><linkedTo>titleEid_A</linkedTo><style>title</style>"
              '<text><font size="24"/>Prova</text></Text>'
              "<Text><eid>pcomp_A</eid><linkedTo>composerEid_A</linkedTo>"
              '<style>composer</style><text><font size="12"/>Anonimo</text></Text>'
              "<Text><style>instrument_excerpt</style><text>Flauto</text></Text></VBox>")
BAR = ("<Measure><voice><Rest><durationType>measure</durationType>"
       "<duration>4/4</duration></Rest></voice></Measure>")


def score(frame: str, parts: int = 1, *, excerpt: bool = False) -> str:
    part_xml = "".join(f'<Part id="{n}"><Staff id="{n}"/><trackName>Flauto {n}</trackName>'
                       f"<Instrument><longName>Flauto {n}</longName></Instrument></Part>"
                       for n in range(1, parts + 1))
    staves = "".join(f'<Staff id="{n}">{frame if n == 1 else ""}{BAR}</Staff>'
                     for n in range(1, parts + 1))
    head = "<initialPartId>1</initialPartId>" if excerpt else ""
    return ('<?xml version="1.0" encoding="UTF-8"?><museScore version="4.70"><Score>'
            f'{head}<Division>480</Division><metaTag name="composer">Anonimo</metaTag>'
            f"{part_xml}{staves}</Score></museScore>")


def archive(path: Path, main: str, part: str | None = None,
            style: str | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("s.mscx", main)
        if part:
            bundle.writestr("Excerpts/0_Flauto/0_Flauto.mscx", part)
        if style:
            bundle.writestr("score_style.mss", style)
    return path


def read(path: Path, member: str = "s.mscx") -> ET.Element:
    with zipfile.ZipFile(path) as bundle:
        return ET.fromstring(bundle.read(member))


def texts(root: ET.Element) -> list[tuple[str | None, str]]:
    frame = root.find("Score/Staff/VBox")
    assert frame is not None
    return [(t.findtext("style"), "".join(t.find("text").itertext()))  # type: ignore[union-attr]
            for t in frame.findall("Text")]


def test_a_subtitle_is_added_under_the_title_and_linked_in_the_part(tmp_path: Path) -> None:
    source = archive(tmp_path / "s.mscz", score(FRAME), score(PART_FRAME, excerpt=True))
    out = tmp_path / "out.mscz"
    report = set_credits(source, out, {"subtitle": "Valzer"})
    main = read(out)
    assert texts(main) == [("title", "Prova"), ("subtitle", "Valzer"),
                           ("composer", "Anonimo")]
    added = main.find("Score/Staff/VBox/Text[2]")
    assert added is not None and added.findtext("eid")
    part = read(out, "Excerpts/0_Flauto/0_Flauto.mscx")
    assert texts(part)[:3] == texts(main)
    linked = part.find("Score/Staff/VBox/Text[2]")
    assert linked is not None and linked.findtext("linkedTo") == added.findtext("eid")
    assert report.changes[0]["in_parts"] == ["0_Flauto"]


def test_the_arranger_is_printed_under_the_composer_at_its_size(tmp_path: Path) -> None:
    """On the right, under the composer, as a band's parts print it."""
    source = archive(tmp_path / "s.mscz", score(FRAME), score(PART_FRAME, excerpt=True))
    out = tmp_path / "out.mscz"
    set_credits(source, out, {}, arranger="M° Rossi")
    main = read(out)
    assert texts(main) == [("title", "Prova"), ("composer", "Anonimo\narr. M° Rossi")]
    font = main.find("Score/Staff/VBox/Text[2]/text/font")
    assert font is not None and font.get("size") == "12"     # the composer's size
    assert ("composer", "Anonimo\narr. M° Rossi") in texts(
        read(out, "Excerpts/0_Flauto/0_Flauto.mscx"))
    tags = {t.get("name"): t.text for t in main.iter("metaTag")}
    assert tags["arranger"] == "M° Rossi" and tags["composer"] == "Anonimo"
    again = tmp_path / "again.mscz"
    set_credits(out, again, {"composer": "G. Verdi"})             # the arranger stays
    assert texts(read(again))[-1] == ("composer", "G. Verdi\narr. M° Rossi")
    set_credits(again, out, {}, arranger="")                       # and can go
    assert texts(read(out))[-1] == ("composer", "G. Verdi")


def test_a_credit_is_replaced_keeping_its_font_or_taken_away(tmp_path: Path) -> None:
    source = archive(tmp_path / "s.mscz", score(FRAME), score(PART_FRAME, excerpt=True))
    out = tmp_path / "out.mscz"
    set_credits(source, out, {"composer": "G. Verdi", "title": ""})
    main = read(out)
    assert texts(main) == [("composer", "G. Verdi")]
    assert main.find("Score/Staff/VBox/height") is None        # fitted to its texts
    font = main.find("Score/Staff/VBox/Text/text/font")
    assert font is not None and font.get("size") == "12"
    assert ("composer", "G. Verdi") in texts(read(out, "Excerpts/0_Flauto/0_Flauto.mscx"))
    assert {t.get("name"): t.text for t in main.iter("metaTag")}["composer"] == "G. Verdi"
    with pytest.raises(ScoreFileError):
        set_credits(source, out, {"dedication": "x"})


STYLE = ('<?xml version="1.0" encoding="UTF-8"?><museScore version="4.70"><Style>'
         "<hideInstrumentNameIfOneInstrument>0</hideInstrumentNameIfOneInstrument>"
         "<firstSystemInstNameVisibility>0</firstSystemInstNameVisibility>"
         "<subsSystemInstNameVisibility>1</subsSystemInstNameVisibility></Style></museScore>")


def test_a_players_part_is_named_once_at_the_top_left(tmp_path: Path) -> None:
    path = archive(tmp_path / "s.mscz", score(FRAME), style=STYLE)
    report = name_the_part_at_the_top(path)
    assert report["part_name_at_top"] == "Flauto 1"
    assert ("instrument_excerpt", "Flauto 1") in texts(read(path))
    with zipfile.ZipFile(path) as bundle:
        style = bundle.read("score_style.mss").decode()
    for setting in ("<firstSystemInstNameVisibility>2<", "<subsSystemInstNameVisibility>2<",
                    "<hideInstrumentNameIfOneInstrument>1<"):
        assert setting in style
    assert name_the_part_at_the_top(path)["part_name_at_top"] is None   # not twice


def test_a_score_of_several_parts_keeps_its_names(tmp_path: Path) -> None:
    path = archive(tmp_path / "s.mscz", score(FRAME, parts=2), style=STYLE)
    before = path.read_bytes()
    assert name_the_part_at_the_top(path) == {"one_part": False}
    assert path.read_bytes() == before


def test_one_part_is_told_from_a_score(tmp_path: Path) -> None:
    one = tmp_path / "one.musicxml"
    two = tmp_path / "two.musicxml"
    head = '<?xml version="1.0"?><score-partwise version="4.0"><part-list>'
    one.write_text(head + '<score-part id="P1"/></part-list></score-partwise>')
    two.write_text(head + '<score-part id="P1"/><score-part id="P2"/></part-list>'
                   "</score-partwise>")
    assert is_one_part_musicxml(one) and not is_one_part_musicxml(two)


def test_a_part_keeps_the_name_it_prints_itself(tmp_path: Path) -> None:
    source = archive(tmp_path / "s.mscz", score(FRAME), score(PART_FRAME, excerpt=True))
    out = tmp_path / "out.mscz"
    report = set_credits(source, out, {"part_name": "Flauto"})
    assert ("instrument_excerpt", "Flauto") in texts(read(out))
    names = [t for t in texts(read(out, "Excerpts/0_Flauto/0_Flauto.mscx"))
             if t[0] == "instrument_excerpt"]
    assert names == [("instrument_excerpt", "Flauto")]
    assert report.notes == ["0_Flauto keeps its own part name"]


def test_a_players_part_shows_its_empty_bars_as_multi_bar_rests(tmp_path: Path) -> None:
    """Every style sheet of a one-part score, the part's own included, without
    anyone pressing the toggle; a score of several parts is left alone."""
    part_style = STYLE.replace("<Style>", "<Style><createMultiMeasureRests>0"
                                          "</createMultiMeasureRests>")
    path = archive(tmp_path / "s.mscz", score(FRAME), score(PART_FRAME, excerpt=True),
                   style=part_style)
    with zipfile.ZipFile(path, "a") as bundle:
        bundle.writestr("Excerpts/0_Flauto/0_Flauto.mss", STYLE)
    assert name_the_part_at_the_top(path)["multi_measure_rests"] is True
    with zipfile.ZipFile(path) as bundle:
        for sheet in ("score_style.mss", "Excerpts/0_Flauto/0_Flauto.mss"):
            style = bundle.read(sheet).decode()
            assert style.count("<createMultiMeasureRests>") == 1, sheet
            assert "<createMultiMeasureRests>1<" in style, sheet
    several = archive(tmp_path / "two.mscz", score(FRAME, parts=2), style=STYLE)
    name_the_part_at_the_top(several)
    with zipfile.ZipFile(several) as bundle:
        assert "createMultiMeasureRests" not in bundle.read("score_style.mss").decode()


def test_an_arranger_alone_leaves_the_composer_property_as_it_is(tmp_path: Path) -> None:
    """A frame printing no composer: the arranger goes in, the property stays."""
    frame = ("<VBox><height>10</height><eid>frameEid_A</eid>"
             "<Text><eid>titleEid_A</eid><style>title</style><text>Prova</text></Text></VBox>")
    source = archive(tmp_path / "s.mscz", score(frame))
    out = tmp_path / "out.mscz"
    set_credits(source, out, {}, arranger="M° Rossi")
    main = read(out)
    assert ("composer", "arr. M° Rossi") in texts(main)
    tags = {t.get("name"): t.text for t in main.iter("metaTag")}
    assert tags["composer"] == "Anonimo" and tags["arranger"] == "M° Rossi"
