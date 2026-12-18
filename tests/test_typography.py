"""A score's fonts and bar numbers set again, nothing else changed."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from src.score.mscore_file import ScoreFileError
from src.score.typography import is_music_font, set_typography

DEFAULTS = {"titleFontFace": "Edwin", "titleFontSize": "22", "titleFontStyle": "0",
            "measureNumberFontFace": "Edwin", "measureNumberFontSize": "8",
            "tabFretNumberFontFace": "FreeSans", "musicalSymbolFont": "Leland",
            "musicalTextFont": "Leland Text", "showMeasureNumber": "1",
            "measureNumberPlacementMode": "above-system"}
OLD = {"titleFontFace": "Leland", "titleFontSize": "12", "titleFontStyle": "0",
       "measureNumberFontFace": "Leland", "measureNumberFontSize": "12",
       "tabFretNumberFontFace": "FreeSans", "musicalSymbolFont": "Leland",
       "musicalTextFont": "Leland", "showMeasureNumber": "1",
       "measureNumberPlacementMode": "on-all-staves"}


def sheet(values: dict[str, str]) -> str:
    body = "".join(f"<{k}>{v}</{k}>" for k, v in values.items())
    return f'<?xml version="1.0" encoding="UTF-8"?><museScore version="4.70"><Style>{body}</Style></museScore>'


SCORE = ('<?xml version="1.0" encoding="UTF-8"?><museScore version="4.70"><Score>'
         '<Division>480</Division><Part id="1"><Staff id="1"/><trackName>Flute</trackName>'
         '</Part><Staff id="1"><Measure><voice><Rest><durationType>measure</durationType>'
         "<duration>4/4</duration></Rest></voice></Measure></Staff></Score></museScore>")


def archive(path: Path, style: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("score.mscx", SCORE)
        bundle.writestr("score_style.mss", sheet(style))
    return path


def fake_musescore(source: Path, target: Path) -> None:
    archive(target, DEFAULTS)


def style_of(path: Path) -> dict[str, str]:
    import re
    with zipfile.ZipFile(path) as bundle:
        text = bundle.read("score_style.mss").decode()
    return dict(re.findall(r"<(\w+)>([^<]*)</\1>", text))


def test_an_old_score_gets_its_texts_back_in_a_text_font(tmp_path: Path) -> None:
    source = archive(tmp_path / "old.mscz", OLD)
    out = tmp_path / "out.mscz"
    set_typography(source, out, text_font="Edwin", music_font="Leland", bar_numbers="system",
                   sizes="musescore", overrides={"titleFontStyle": "1"},
                   convert=fake_musescore)
    style = style_of(out)
    assert style["titleFontFace"] == style["measureNumberFontFace"] == "Edwin"
    assert style["measureNumberFontSize"] == "8" and style["titleFontSize"] == "22"
    assert style["measureNumberPlacementMode"] == "above-system"
    assert style["tabFretNumberFontFace"] == "FreeSans"
    assert style["musicalTextFont"] == "Leland Text" and style["titleFontStyle"] == "1"
    from xml.etree import ElementTree as ET
    with zipfile.ZipFile(out) as bundle:
        written = bundle.read("score.mscx").decode()
    assert ET.canonicalize(written) == ET.canonicalize(SCORE)     # the music is untouched


def test_sizes_can_be_kept_and_bar_numbers_hidden(tmp_path: Path) -> None:
    out = tmp_path / "out.mscz"
    set_typography(archive(tmp_path / "old.mscz", OLD), out, text_font="FreeSerif",
                   music_font="Bravura", bar_numbers="none", sizes="keep", overrides={},
                   convert=fake_musescore)
    style = style_of(out)
    assert style["titleFontFace"] == "FreeSerif" and style["titleFontSize"] == "12"
    assert style["showMeasureNumber"] == "0" and style["musicalSymbolFont"] == "Bravura"


def test_a_music_font_for_the_texts_and_an_unknown_setting_are_refused(tmp_path: Path) -> None:
    source = archive(tmp_path / "old.mscz", OLD)
    assert is_music_font("Leland") and not is_music_font("Leland Text")
    with pytest.raises(ScoreFileError, match="music symbols"):
        set_typography(source, tmp_path / "a.mscz", text_font="Leland", music_font="Leland",
                       bar_numbers="system", sizes="keep", overrides={},
                       convert=fake_musescore)
    with pytest.raises(ScoreFileError, match="no style setting"):
        set_typography(source, tmp_path / "b.mscz", text_font="Edwin", music_font="Leland",
                       bar_numbers="system", sizes="keep", overrides={"titelFontSize": "9"},
                       convert=fake_musescore)


def test_a_players_part_hides_the_names_beside_its_systems(tmp_path: Path) -> None:
    out = tmp_path / "out.mscz"
    set_typography(archive(tmp_path / "old.mscz", OLD), out, text_font="Edwin",
                   music_font="Leland", bar_numbers="keep", sizes="keep", overrides={},
                   convert=fake_musescore, instrument_names="none")
    style = style_of(out)
    assert (style["firstSystemInstNameVisibility"], style["subsSystemInstNameVisibility"],
            style["hideInstrumentNameIfOneInstrument"]) == ("2", "2", "1")
    with pytest.raises(ScoreFileError):
        set_typography(archive(tmp_path / "again.mscz", OLD), tmp_path / "x.mscz",
                       text_font="Edwin", music_font="Leland", bar_numbers="keep",
                       sizes="keep", overrides={}, convert=fake_musescore,
                       instrument_names="sometimes")


def test_a_music_font_gets_the_text_font_musescore_pairs_with_it(tmp_path: Path) -> None:
    """Most are the font's name and " Text"; Emmentaler's is MScore Text and
    Gonville's Gootville Text."""
    for music, text in (("Bravura", "Bravura Text"), ("Emmentaler", "MScore Text"),
                        ("Gonville", "Gootville Text")):
        source = archive(tmp_path / f"{music}.mscz", OLD)
        out = tmp_path / f"{music}-out.mscz"
        set_typography(source, out, text_font="Edwin", music_font=music,
                       bar_numbers="keep", sizes="keep", overrides={},
                       convert=fake_musescore)
        assert style_of(out)["musicalTextFont"] == text
