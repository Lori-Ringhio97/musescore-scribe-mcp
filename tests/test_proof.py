"""A transcription checked against its page: bars counted, systems engraved underneath."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from src.omr.raster import Raster
from src.omr.reader import StaffCrop, _crossed, _empty_between
from src.omr.staves import Staff
from src.score.proof import PageSystem, Unit, check_bars, units_of
from tests.conftest import real_musescore

SPACING = 20
TOP = 40
WIDTH = 1000


def staff_crop() -> tuple[np.ndarray, StaffCrop]:
    """An empty five-line staff, 1000 pixels wide, as ink."""
    dark = np.zeros((TOP + 4 * SPACING + 40, WIDTH), dtype=bool)
    for line in range(5):
        dark[TOP + line * SPACING, :] = True
    raster = Raster(pixels=np.where(dark, 0, 255).astype(np.uint8), dpi=300,
                    origin=(0, 0), page_pixels=(WIDTH, dark.shape[0]))
    return dark, StaffCrop(raster=raster, staff=Staff(top=TOP, spacing=SPACING))


def upright(dark: np.ndarray, column: int, *, overshoot: int = 0) -> None:
    dark[TOP - overshoot:TOP + 4 * SPACING + overshoot + 1, column:column + 2] = True


def test_a_double_bar_has_nothing_between_its_strokes() -> None:
    dark, crop = staff_crop()
    upright(dark, 500)
    upright(dark, 508)
    assert not _crossed(dark, crop, 504 / WIDTH)


def test_a_sharp_drawn_as_two_strokes_has_its_crossbars_between_them() -> None:
    dark, crop = staff_crop()
    upright(dark, 500, overshoot=10)
    upright(dark, 508, overshoot=10)
    for row in (TOP + 28, TOP + 50):        # the two crossbars, clear of the lines
        dark[row:row + 3, 496:516] = True
    assert _crossed(dark, crop, 504 / WIDTH)


def test_staff_paper_after_the_last_bar_is_not_a_bar() -> None:
    dark, crop = staff_crop()
    assert _empty_between(dark, crop, 0.5, 0.9)


def test_a_bar_with_only_a_small_rest_in_it_is_a_bar() -> None:
    dark, crop = staff_crop()
    dark[TOP + 22:TOP + 30, 700:720] = True          # a half rest on the middle line
    assert not _empty_between(dark, crop, 0.5, 0.9)


def test_a_key_change_after_a_double_bar_announces_a_bar_that_is_not_there() -> None:
    dark, crop = staff_crop()
    dark[TOP + 5:TOP + 70, 520:540] = True           # naturals just after the line
    assert _empty_between(dark, crop, 0.5, 0.9, after_double=True)
    assert not _empty_between(dark, crop, 0.5, 0.9)  # after a plain line: a bar


# -- the bars, laid on the systems -----------------------------------------------------
UNITS = [Unit(number, number, 1) for number in range(1, 9)]


def systems(*counts: int) -> list[PageSystem]:
    return [PageSystem(page=1, staff=index, counted=count)
            for index, count in enumerate(counts)]


def test_systems_as_read_that_cover_every_bar_agree() -> None:
    result = check_bars(UNITS, systems(4, 4), ["1-4", "5-8"])
    assert result["agree"] and result["look_at"] == []
    assert [row["bars"] for row in result["systems"]] == ["1-4", "5-8"]


def test_a_bar_in_no_system_is_reported() -> None:
    result = check_bars(UNITS, systems(4, 3), ["1-4", "6-8"])
    assert "bars in no system: 5" in result["look_at"]


def test_a_bar_read_twice_is_reported() -> None:
    result = check_bars(UNITS, systems(4, 5), ["1-4", "4-8"])
    assert "bar 4 is in two systems" in result["look_at"]


def test_a_system_the_page_counts_differently_is_a_place_to_look() -> None:
    result = check_bars(UNITS, systems(5, 4), ["1-4", "5-8"])
    [row, _] = result["systems"]
    assert not row["agrees"] and row["page_counted"] == 5 and row["transcription"] == 4
    assert any("page 1, staff 0" in line for line in result["look_at"])


def test_without_systems_the_page_s_counts_lay_the_bars_out() -> None:
    result = check_bars(UNITS, systems(3, 5))
    assert [row["bars"] for row in result["systems"]] == ["1-3", "4-8"]
    assert result["agree"]


def test_a_multi_bar_rest_is_one_bar_on_the_page() -> None:
    from tests.conftest import build_score

    built = build_score(instruments=["flute"], measures=5)
    built.parts[0].measures[1].multiple_rest = 3            # bars 2-4 as one rest
    assert [(unit.first, unit.last, unit.bars) for unit in units_of(built)] == [
        (1, 1, 1), (2, 4, 3), (5, 5, 1)]


# -- in MuseScore ------------------------------------------------------------------
MUSESCORE = real_musescore()


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_each_system_of_the_page_gets_its_bars_engraved_underneath(tmp_path: Path) -> None:
    from src.score.musicxml import score_to_musicxml
    from src.score.musicxml_import import load_musicxml
    from src.score.notation import measure_events
    from src.score.pages import lay_out_like_source
    from src.score.proof import page_systems, proof_sheet
    from src.score.renderer import MuseScoreRenderer
    from tests.conftest import build_score

    renderer = MuseScoreRenderer()
    built = build_score(instruments=["flute"], measures=8)
    lines = ["c5:1/4 d5:1/4 e5:1/4 f5:1/4", "g5:1/2 g5:1/2"] * 4
    for index, line in enumerate(lines):
        built.parts[0].measures[index].events = measure_events(line, f"m{index}-")
    built.parts[0].measures[3].print_new_system = True     # two systems of four bars
    written = tmp_path / "s.musicxml"
    written.write_text(score_to_musicxml(built), encoding="utf-8")
    mscz, page = tmp_path / "s.mscz", tmp_path / "page.pdf"
    renderer._export_sync(written, mscz)
    renderer._export_sync(mscz, page)

    renderer._export_sync(mscz, tmp_path / "back.musicxml")
    units = units_of(load_musicxml(tmp_path / "back.musicxml"))
    found = page_systems(page, [1], handwritten=False)
    assert len(found) == 2
    result = check_bars(units, found, ["1-3", "4-8"])
    assert result["transcription_bars"] == 8
    images = proof_sheet(page, mscz, result["systems"], tmp_path / "proof",
                         lambda s, t, bars: lay_out_like_source(s, t, bars,
                                                                renderer._export_sync),
                         renderer._export_sync)
    assert [image.name for image in images] == ["proof-page-1.png"]
    assert images[0].read_bytes().startswith(b"\x89PNG")


def test_a_slanted_head_stands_on_its_body_not_on_its_tail() -> None:
    """Thick ink trailing off one end of a head - where its stem joins, or the
    pen leaves it - pulls a mean towards it; the median stays on the body."""
    from src.omr.handwriting import _centre

    body = np.repeat(np.arange(100, 110), 12)       # rows of the head itself
    tail = np.repeat(np.arange(110, 122), 3)        # the thinner run off its end
    rows = np.concatenate([body, tail])
    assert abs(_centre(rows) - 104.5) < abs(float(rows.mean()) - 104.5)
    assert 103 <= _centre(rows) <= 107


def test_each_system_knows_where_its_bars_start_in_the_score() -> None:
    """A pickup counted as bar 0: the system "1-4" starts at the second bar."""
    units = [Unit(number, number, 1, number + 1) for number in range(0, 9)]
    result = check_bars(units, systems(4, 4), ["1-4", "5-8"])
    assert [row["first_position"] for row in result["systems"]] == [2, 6]


def test_the_engraved_strips_hold_the_bars_their_systems_name(tmp_path: Path) -> None:
    """Systems read from bar 92 on are engraved from bar 92, not from bar 1: the bars
    before them, and any a reader left out between two systems, go on pages of
    their own that are not shown."""
    from src.score import proof

    rows = [{"page": 1, "staff": 0, "bars": "92-100", "real_bars": 9, "first_position": 92,
             "agrees": True},
            {"page": 1, "staff": 1, "bars": "101-108", "real_bars": 8, "first_position": 101,
             "agrees": True},
            {"page": 1, "staff": 2, "bars": "112-115", "real_bars": 4, "first_position": 112,
             "agrees": True},
            {"page": 1, "staff": 3, "bars": "114-116", "real_bars": 3, "first_position": 114,
             "agrees": True}]
    pages, shown = proof._pages_for(rows)
    assert pages == [91, 9, 8, 3, 4]
    assert [(page, row["bars"]) for page, row in shown] == [
        (2, "92-100"), (3, "101-108"), (5, "112-115")]
