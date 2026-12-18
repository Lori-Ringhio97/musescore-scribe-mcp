"""Laying a score out page for page like its source, on generated files only."""

from __future__ import annotations

import os
import subprocess
import zipfile
from collections.abc import Callable
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from src.score import pages
from src.score.mscore_file import ScoreFileError
from src.score.pages import lay_out_like_source
from tests.conftest import real_musescore

STYLE = ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Style>'
         "<pageWidth>8.27</pageWidth><spatium>1.76389</spatium></Style></museScore>")


def bar(*, measure: str = "") -> str:
    """A 2/4 bar of two crotchets."""
    notes = "".join(f"<Chord><durationType>quarter</durationType><Note><pitch>{p}</pitch>"
                    f"<tpc>{t}</tpc></Note></Chord>" for p, t in ((60, 14), (62, 16)))
    return f"<Measure>{measure}<voice>{notes}</voice></Measure>"


def line_break(subtype: str) -> str:
    return f"<LayoutBreak><subtype>{subtype}</subtype></LayoutBreak>"


def write_mscz(path: Path, bars: list[str], *, style: bool = True) -> Path:
    head = "<TimeSig><sigN>2</sigN><sigD>4</sigD></TimeSig>"
    first = bars[0].replace("<voice>", f"<voice>{head}", 1)
    score = ('<?xml version="1.0" encoding="UTF-8"?>\n<museScore version="4.70"><Score>'
             "<Division>480</Division>"
             '<Part id="1"><Staff><StaffType group="pitched"/></Staff>'
             "<Instrument><longName>Flauto</longName></Instrument></Part>"
             '<Staff id="1"><VBox><Text><style>title</style><text>Prova</text></Text></VBox>'
             + first + "".join(bars[1:]) + "</Staff></Score></museScore>")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Prova.mscx", score)
        if style:
            archive.writestr("score_style.mss", STYLE)
    return path


def read(path: Path, member: str = "Prova.mscx") -> ET.Element:
    with zipfile.ZipFile(path) as archive:
        return ET.fromstring(archive.read(member))


def real_bars(root: ET.Element) -> list[ET.Element]:
    staff = root.find("Score/Staff")
    assert staff is not None
    return staff.findall("Measure")


def breaks(root: ET.Element) -> dict[int, list[str]]:
    return {n: [b.findtext("subtype") or "" for b in m.findall("LayoutBreak")]
            for n, m in enumerate(real_bars(root), start=1) if m.find("LayoutBreak") is not None}


def stretches(root: ET.Element) -> list[float]:
    return [float(m.findtext("stretch") or 1) for m in real_bars(root)]


def spatium(path: Path) -> float:
    return float(read(path, "score_style.mss").findtext("Style/spatium") or 0)


def fake_musescore(fits: Callable[[list[float], float], list[bool]],
                   log: list[Path] | None = None) -> pages.Converter:
    """A conversion that lays out the score the way ``fits`` says: given each bar's
    stretch and the staff space, whether each bar stays on its page's system.
    A bar that does not is put on a second system, lower on the same page."""

    def convert(source: Path, output: Path) -> None:
        if log is not None:
            log.append(source)
        with zipfile.ZipFile(source) as archive:
            score = archive.read("Prova.mscx")
            sheet = ET.fromstring(archive.read("score_style.mss")) \
                if "score_style.mss" in archive.namelist() else None
        if output.suffix == ".mscx":
            output.write_bytes(score)
            return
        root = ET.fromstring(score)
        written = (sheet.findtext("Style/spatium") if sheet is not None
                   else root.findtext("Score/Style/spatium"))
        space = float(written or 1.75)
        page, rows = 0, []
        for measure, stays in zip(real_bars(root), fits(stretches(root), space),
                                  strict=True):
            rows.append((page, 0 if stays else 20_000))
            if measure.find("LayoutBreak") is not None:
                page += 1
        elements = "".join(f'<element id="{i}" x="1000" y="{y}" sx="5000" sy="4000" '
                           f'page="{p}"/>' for i, (p, y) in enumerate(rows))
        output.write_text(f"<score><elements>{elements}</elements></score>")

    return convert


# -- the breaks ---------------------------------------------------------------------
def test_each_page_of_the_source_ends_with_a_page_break(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    report = lay_out_like_source(write_mscz(tmp_path / "s.mscz", [bar() for _ in range(9)]),
                                 target, [3, 4, 2])
    assert breaks(read(target)) == {3: ["page"], 7: ["page"], 9: ["page"]}
    assert report.changes[0] == {"page_breaks_after_bars": [3, 7, 9], "pages": 3}
    assert "no MuseScore command line" in report.notes[-1]


def test_old_line_breaks_go_and_section_breaks_stay(tmp_path: Path) -> None:
    bars = [bar() for _ in range(6)]
    bars[1] = bar(measure=line_break("line"))
    bars[2] = bar(measure=line_break("page"))
    bars[4] = bar(measure=line_break("section"))
    target = tmp_path / "out.mscz"
    report = lay_out_like_source(write_mscz(tmp_path / "s.mscz", bars), target, [3, 3])
    assert breaks(read(target)) == {3: ["page"], 5: ["section"], 6: ["page"]}
    assert {"breaks_removed_after_bars": [2]} in report.changes


def test_bars_after_the_last_page_are_left_to_musescore(tmp_path: Path) -> None:
    target = tmp_path / "out.mscz"
    report = lay_out_like_source(write_mscz(tmp_path / "s.mscz", [bar() for _ in range(7)]),
                                 target, [2, 3])
    assert breaks(read(target)) == {2: ["page"], 5: ["page"]}
    assert any("bars 6-7" in note for note in report.notes)


def test_pages_holding_more_bars_than_the_score_are_refused(tmp_path: Path) -> None:
    source = write_mscz(tmp_path / "s.mscz", [bar() for _ in range(4)])
    with pytest.raises(ScoreFileError, match="hold 5 bars"):
        lay_out_like_source(source, tmp_path / "out.mscz", [2, 3])
    with pytest.raises(ScoreFileError, match="at least one"):
        lay_out_like_source(source, tmp_path / "out.mscz", [2, 0])
    with pytest.raises(ScoreFileError, match="number of bars"):
        lay_out_like_source(source, tmp_path / "out.mscz", [])


# -- fitting each page on one system ---------------------------------------------------
def test_a_page_that_runs_over_is_narrowed_then_the_staff_space_shrinks(
        tmp_path: Path) -> None:
    # bars 4-6 (page 2) fit only once narrowed to the narrowest stretch and the
    # staff space is below 1.6 mm; page 1 always fits
    def fits(stretch: list[float], space: float) -> list[bool]:
        tight = min(stretch[3:6]) <= pages.NARROWEST + 1e-6 and space < 1.6
        return [True] * 3 + [n == 3 or tight for n in range(3, 6)]

    log: list[Path] = []
    target = tmp_path / "out.mscz"
    report = lay_out_like_source(write_mscz(tmp_path / "s.mscz", [bar() for _ in range(6)]),
                                 target, [3, 3], fake_musescore(fits, log))
    laid = stretches(read(target))
    assert laid[:3] == [1, 1, 1]
    assert laid[3:] == [pages.NARROWEST] * 3
    assert spatium(target) < 1.6
    assert {"pages_on_one_system": 2, "pages_still_split": []} in report.changes
    assert {"narrowed_pages": {"2": pages.NARROWEST}} in report.changes
    shrunk = next(c["staff_space_mm"] for c in report.changes if "staff_space_mm" in c)
    assert shrunk["was"] == pytest.approx(1.764) and shrunk["now"] < 1.6
    assert not report.notes
    assert log                                        # MuseScore laid it out


def test_a_score_with_no_style_sheet_gets_its_staff_space_inline(tmp_path: Path) -> None:
    def fits(stretch: list[float], space: float) -> list[bool]:
        return [True, space < 1.7]

    target = tmp_path / "out.mscz"
    lay_out_like_source(write_mscz(tmp_path / "s.mscz", [bar(), bar()], style=False),
                        target, [2], fake_musescore(fits))
    assert float(read(target).findtext("Score/Style/spatium") or 0) < 1.7


def test_a_page_that_never_fits_is_reported(tmp_path: Path) -> None:
    def never(stretch: list[float], space: float) -> list[bool]:
        return [True, False, True, True]

    target = tmp_path / "out.mscz"
    report = lay_out_like_source(write_mscz(tmp_path / "s.mscz", [bar() for _ in range(4)]),
                                 target, [2, 2], fake_musescore(never))
    assert {"pages_on_one_system": 1, "pages_still_split": [1]} in report.changes
    assert "pages 1 still run onto a second system" in report.notes[-1]
    assert spatium(target) == pytest.approx(pages.SMALLEST_SPATIUM_MM)


def test_a_layout_that_cannot_be_measured_claims_nothing(tmp_path: Path) -> None:
    def broken(source: Path, output: Path) -> None:
        output.write_text("<score><elements/></score>")

    target = tmp_path / "out.mscz"
    report = lay_out_like_source(write_mscz(tmp_path / "s.mscz", [bar() for _ in range(4)]),
                                 target, [2, 2], broken)
    assert not any("pages_on_one_system" in change for change in report.changes)
    assert "could not be measured" in report.notes[-1]
    assert breaks(read(target)) == {2: ["page"], 4: ["page"]}


MUSESCORE = real_musescore()


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_musescore_puts_each_source_page_on_a_page_of_its_own(tmp_path: Path) -> None:
    assert MUSESCORE is not None

    def convert(source: Path, output: Path) -> None:
        environment = dict(os.environ)
        environment.setdefault("QT_QPA_PLATFORM", "offscreen")
        subprocess.run([MUSESCORE, "-o", str(output), str(source)], capture_output=True,
                       timeout=600, env=environment, check=False)
        assert output.exists()

    target = tmp_path / "out.mscz"
    report = lay_out_like_source(write_mscz(tmp_path / "s.mscz", [bar() for _ in range(9)]),
                                 target, [3, 4, 2], convert)
    assert {"pages_on_one_system": 3, "pages_still_split": []} in report.changes
    positions = tmp_path / "out.mpos"
    convert(target, positions)
    root = ET.parse(positions).getroot()
    assert [int(e.get("page") or 0) for e in root.iter("element")] == \
        [0, 0, 0, 1, 1, 1, 1, 2, 2]
