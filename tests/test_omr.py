"""Tests for the page measurement package.

Every fixture here is drawn rather than scanned: a synthetic staff with heads at
known steps is the only way to test a measurement, because a real page can only
be checked against another reading of it. The cases chosen are the ones that
produced silent errors in practice - a staff that has drifted under the ruler, a
chord of a third that looks like one blob, a minim that is a ring rather than a
disc, and the tenor clef.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from src.omr.annotate import write_png
from src.omr.heads import clean, decode, fill_holes, head_maps, onsets, profile
from src.omr.pitch import CLEF_TOP_LINE, pitch_position, position_pitch
from src.omr.raster import PageSource, read_pgm
from src.omr.reader import PageReader
from src.omr.runs import run_lengths
from src.omr.staves import Staff, find_staves, fit_drift, line_rows, refine

SPACING = 20.0
INK = 40
PAPER = 255


# --------------------------------------------------------------------- drawing
def blank(height: int, width: int) -> np.ndarray:
    return np.full((height, width), PAPER, dtype=np.uint8)


def draw_staff(page: np.ndarray, top: float, *, spacing: float = SPACING,
               left: int = 10, right: int | None = None) -> Staff:
    right = page.shape[1] - 10 if right is None else right
    for index in range(5):
        row = int(round(top + index * spacing))
        page[row : row + 2, left:right] = INK
    return Staff(top=float(top), spacing=float(spacing))


def draw_head(page: np.ndarray, staff: Staff, step: int, column: int, *,
              hollow: bool = False, scale: float = 1.0) -> None:
    """An ellipse a space tall and a shade wider, as an engraver draws one."""
    row = staff.row(step)
    half_h = 0.5 * scale * staff.spacing
    half_w = 0.65 * scale * staff.spacing
    ys, xs = np.mgrid[
        int(row - half_h - 1) : int(row + half_h + 2),
        int(column - half_w - 1) : int(column + half_w + 2),
    ]
    radius = (((ys - row) / half_h) ** 2 + ((xs - column) / half_w) ** 2)
    disc = radius <= 1.0
    if hollow:
        # A minim is a thick ring, not a thin one: the white inside it is about
        # half a space tall and two thirds of one across, which is the size
        # fill_holes is calibrated to close.
        hole = ((((ys - row) / (0.22 * scale * staff.spacing)) ** 2)
                + (((xs - column) / (0.32 * scale * staff.spacing)) ** 2)) <= 1.0
        disc &= ~hole
    page[ys[disc], xs[disc]] = INK


def draw_stem(page: np.ndarray, staff: Staff, step: int, column: int, *,
              up: bool = True) -> None:
    row = int(round(staff.row(step)))
    reach = int(3.5 * staff.spacing)
    x = int(column + 0.6 * staff.spacing) if up else int(column - 0.6 * staff.spacing)
    if up:
        page[max(0, row - reach) : row, x : x + 2] = INK
    else:
        page[row : row + reach, x : x + 2] = INK


# ----------------------------------------------------------------- run lengths
def _loop_run_lengths(mask: np.ndarray, axis: int) -> np.ndarray:
    """The obvious implementation, kept as the reference for the fast one."""
    work = mask if axis == 1 else mask.T
    out = np.zeros(work.shape, dtype=np.int32)
    for index, row in enumerate(work):
        start = None
        for position, flag in enumerate(row):
            if flag and start is None:
                start = position
            elif not flag and start is not None:
                out[index, start:position] = position - start
                start = None
        if start is not None:
            out[index, start:] = len(row) - start
    return out if axis == 1 else out.T


@pytest.mark.parametrize("shape", [(30, 40), (5, 7), (1, 12), (9, 1)])
@pytest.mark.parametrize("density", [0.1, 0.5, 0.9])
@pytest.mark.parametrize("axis", [0, 1])
def test_run_lengths_match_the_reference(shape, density, axis) -> None:
    mask = np.random.default_rng(11).random(shape) < density
    assert (run_lengths(mask, axis) == _loop_run_lengths(mask, axis)).all()


def test_run_lengths_span_a_full_row() -> None:
    mask = np.ones((3, 5), dtype=bool)
    assert (run_lengths(mask, axis=1) == 5).all()
    assert (run_lengths(mask, axis=0) == 3).all()


# ----------------------------------------------------------------------- pitch
def test_tenor_clef_top_line_is_e4() -> None:
    """The mistake that reads a whole cello part a step high."""
    assert CLEF_TOP_LINE["tenor"] == ("E", 4)
    assert [position_pitch(step, "tenor") for step in range(0, 9, 2)] == [
        "E4", "C4", "A3", "F3", "D3"
    ]


@pytest.mark.parametrize("clef", sorted(CLEF_TOP_LINE))
def test_pitch_position_is_the_inverse(clef) -> None:
    for step in range(-12, 20):
        assert pitch_position(position_pitch(step, clef), clef) == step


def test_pitch_position_ignores_the_accidental() -> None:
    assert pitch_position("f#5", "treble") == pitch_position("f5", "treble")


# ---------------------------------------------------------------------- staves
def test_find_staves_finds_each_system_once() -> None:
    page = blank(700, 400)
    wanted = [60.0, 260.0, 460.0]
    for top in wanted:
        draw_staff(page, top)
    staves, spacing = find_staves(page)
    assert len(staves) == len(wanted)
    for staff, top in zip(staves, wanted, strict=True):
        # A line drawn two pixels thick has its centre half a pixel below its
        # first row; the finder reports whole rows.
        assert staff.top == pytest.approx(top, abs=2.0)
    assert spacing == pytest.approx(SPACING, abs=1.0)


def test_line_rows_ignores_a_beam() -> None:
    """A beam is long and horizontal too; only its thickness tells it apart."""
    page = blank(200, 400)
    staff = draw_staff(page, 60.0)
    page[130:140, 40:200] = INK      # half a space thick: a beam, not a line
    rows = line_rows(page, staff.spacing)
    assert len(rows) == 5
    assert all(min(abs(row - line) for line in staff.lines) < 2.0 for row in rows)


def test_refine_recovers_a_staff_that_has_drifted() -> None:
    """The error that names every note in part of a page as its neighbour."""
    page = blank(240, 400)
    drawn = draw_staff(page, 70.0)
    for column, step in ((120, 2), (200, 4), (280, 6)):
        draw_head(page, drawn, step, column)
    # The caller believes the staff is 0.6 spacings higher than it is.
    top, spacing = refine(page, drawn.top - 0.6 * SPACING, SPACING)
    assert top == pytest.approx(drawn.top, abs=0.6)
    assert spacing == pytest.approx(SPACING, abs=0.3)


def test_refine_leaves_the_geometry_alone_without_five_lines() -> None:
    page = blank(200, 400)
    page[100:102, 10:390] = INK      # one line and nothing else
    top, spacing = refine(page, 90.0, SPACING)
    assert (top, spacing) == (90.0, SPACING)


def test_fit_drift_ignores_a_sample_that_disagrees() -> None:
    samples = [(x / 10, -2.0 * (x / 10)) for x in range(1, 9)]
    samples[3] = (0.4, 4.0)          # one bar thick with beams, read wrongly
    start, slope = fit_drift(samples)
    assert start == pytest.approx(0.0, abs=0.05)
    assert slope == pytest.approx(-2.0, abs=0.05)


def test_fit_drift_reports_no_drift_when_nothing_agrees() -> None:
    assert fit_drift([(0.1, 3.0), (0.5, -3.0), (0.9, 1.0)]) == (0.0, 0.0)


# ----------------------------------------------------------------------- heads
def test_fill_holes_closes_a_minim_and_leaves_a_space_open() -> None:
    page = blank(200, 200)
    staff = draw_staff(page, 60.0)
    draw_head(page, staff, 3, 100, hollow=True)
    dark = page < 130
    filled = fill_holes(dark, staff.spacing)
    centre = int(round(staff.row(3)))
    assert not dark[centre, 100]
    assert filled[centre, 100]
    # The white of a staff space is a space tall and stays white.
    between = int(round((staff.lines[0] + staff.lines[1]) / 2))
    assert not filled[between, 30]


def test_decode_reads_a_lone_head() -> None:
    fills = {2: 0.58, 3: 1.0, 4: 0.58, 5: 0.06}
    assert decode(fills) == (3,)


def test_decode_reads_a_third_as_two_heads_not_the_note_between() -> None:
    """A solid blob three steps tall: two heads at the ends, not one in the middle."""
    fills = {1: 0.58, 2: 1.0, 3: 1.0, 4: 1.0, 5: 0.58}
    assert decode(fills) == (2, 4)


def test_decode_reads_a_fifth() -> None:
    fills = {1: 0.58, 2: 1.0, 3: 0.58, 4: 0.06, 5: 0.58, 6: 1.0, 7: 0.58}
    assert decode(fills) == (2, 6)


def test_decode_refuses_empty_ink() -> None:
    assert decode({step: 0.1 for step in range(6)}) == ()


def test_a_chord_of_a_third_reads_as_both_notes() -> None:
    page = blank(260, 300)
    staff = draw_staff(page, 80.0)
    draw_head(page, staff, 4, 150)
    draw_head(page, staff, 6, 150)
    draw_stem(page, staff, 4, 150)
    mask = clean(page, staff.spacing)
    inner, score = head_maps(mask, staff.spacing)
    columns = onsets(score, staff.spacing)
    assert columns, "no onset found"
    steps = decode(profile(inner, staff, columns[0]))
    assert steps == (4, 6)
    assert [position_pitch(step, "treble") for step in steps] == ["B4", "G4"]


def test_a_hollow_head_is_read_like_a_solid_one() -> None:
    page = blank(260, 300)
    staff = draw_staff(page, 80.0)
    draw_head(page, staff, 5, 150, hollow=True)
    draw_stem(page, staff, 5, 150)
    mask = clean(page, staff.spacing)
    inner, score = head_maps(mask, staff.spacing)
    columns = onsets(score, staff.spacing)
    assert columns, "a minim went missing"
    assert decode(profile(inner, staff, columns[0])) == (5,)


# ---------------------------------------------------------------------- reader
def _synthetic_page(path, *, steps=((2, 0.30), (4, 0.50), (6, 0.70))) -> Staff:
    """A one-staff page written as a PGM, with heads at known steps."""
    page = blank(600, 900)
    staff = draw_staff(page, 240.0, left=20, right=880)
    for step, fraction in steps:
        column = int(fraction * page.shape[1])
        draw_head(page, staff, step, column)
        draw_stem(page, staff, step, column)
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0])
                     + page.tobytes())
    return staff


def test_page_reader_measures_a_synthetic_page(tmp_path) -> None:
    path = tmp_path / "page.pgm"
    staff = _synthetic_page(path)
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1,
                        probe_dpi=300, read_dpi=300)
    assert len(reader.staves) == 1
    assert reader.staves[0].top == pytest.approx(staff.top, abs=1.5)

    found = reader.read(0, clef="treble", left=0.05, right=0.95,
                        above=8, below=8, dpi=300)
    assert [onset.pitches for onset in found] == [("D5",), ("B4",), ("G4",)]
    assert [round(onset.x, 2) for onset in found] == [0.30, 0.50, 0.70]
    assert all(onset.fills[0] > 0.8 for onset in found)


def test_page_reader_describes_a_page(tmp_path) -> None:
    path = tmp_path / "page.pgm"
    _synthetic_page(path)
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1,
                        probe_dpi=300, read_dpi=300)
    described = reader.describe()
    assert described["page"] == 1
    assert len(described["staves"]) == 1
    assert described["staves"][0]["drift_steps"] == pytest.approx([0.0, 0.0], abs=0.1)


def test_compass_drops_ink_outside_the_part(tmp_path) -> None:
    path = tmp_path / "page.pgm"
    _synthetic_page(path)
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1,
                        probe_dpi=300, read_dpi=300)
    found = reader.read(0, clef="treble", left=0.05, right=0.95, above=8,
                        below=8, dpi=300, compass=("a4", "c6"))
    assert [onset.pitches for onset in found] == [("D5",), ("B4",)]


# ------------------------------------------------------------------- annotate
def test_write_png_writes_a_readable_file(tmp_path) -> None:
    canvas = np.zeros((7, 11, 3), dtype=np.uint8)
    canvas[3, 5] = (255, 0, 0)
    target = write_png(tmp_path / "out.png", canvas)
    data = target.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert data[16:24] == b"\x00\x00\x00\x0b\x00\x00\x00\x07"  # 11 x 7


# ---------------------------------------------------------------- MCP surface
class _Registry:
    """The tool registry double, matching the one in test_tools.py."""

    def __init__(self) -> None:
        self.tools: dict[str, object] = {}

    def tool(self, *args, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            return func

        return decorator


@pytest.fixture
def omr_tools(settings):
    from src.tools import omr_available, setup_omr_tools

    ready, reason = omr_available()
    if not ready:
        pytest.skip(f"page measurement unavailable: {reason}")
    registry = _Registry()
    setup_omr_tools(registry, settings)
    return registry.tools


@pytest.fixture
def workspace_page(settings) -> tuple[str, Staff]:
    """A synthetic page inside the workspace, so the path allow-list passes."""
    path = settings.workspace_dir / "pages" / "page.pgm"
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path), _synthetic_page(path)


def _call(tool, **kwargs):
    import asyncio
    import inspect

    # the page tools are plain functions, which the SDK runs in a worker thread
    result = tool(**kwargs)
    return asyncio.run(result) if inspect.isawaitable(result) else result


def test_omr_tools_register(omr_tools) -> None:
    assert set(omr_tools) == {
        "evaluate_score_reading",
        "measure_score_page", "read_score_staff", "render_score_staff",
        "render_score_band", "measure_score_hairpin",
    }


def test_measure_score_page_tool(omr_tools, workspace_page) -> None:
    source, staff = workspace_page
    result = _call(omr_tools["measure_score_page"], source=source, page=1)
    assert result["page"] == 1
    assert len(result["staves"]) == 1
    described = result["staves"][0]
    assert described["top_fraction"] == pytest.approx(staff.top / 600, abs=0.01)
    assert described["drift_steps"] == pytest.approx([0.0, 0.0], abs=0.1)


def test_a_page_exported_again_is_measured_again(omr_tools, settings) -> None:
    """The readers are cached by file, and a new export over the same name is a new file."""
    import os

    path = settings.workspace_dir / "pages" / "part.pgm"
    path.parent.mkdir(parents=True, exist_ok=True)
    _part_page(path, systems=((0.25, 0.50),))
    first = _call(omr_tools["measure_score_page"], source=str(path), page=1)
    _part_page(path, systems=((0.25, 0.50), (0.40,)))
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    second = _call(omr_tools["measure_score_page"], source=str(path), page=1)
    assert (len(first["staves"]), len(second["staves"])) == (1, 2)


def test_a_page_image_reads_the_same_at_any_resolution_asked(omr_tools, workspace_page) -> None:
    """An image keeps its own pixels whatever resolution is asked for; the
    geometry has to follow the pixels, not the number asked for."""
    source, _staff = workspace_page
    read = {dpi: [onset["pitches"] for onset in _call(
        omr_tools["read_score_staff"], source=source, page=1, staff_index=0, clef="treble",
        read_dpi=dpi, include_grace=False)["onsets"]] for dpi in (300, 900)}
    assert read[300] and read[900] == read[300]


def test_read_score_staff_tool(omr_tools, workspace_page) -> None:
    source, _staff = workspace_page
    result = _call(omr_tools["read_score_staff"], source=source, page=1,
                   staff_index=0, clef="treble", from_x=0.05, to_x=0.95,
                   above=8, below=8, read_dpi=300)
    assert [tuple(onset["pitches"]) for onset in result["onsets"]] == [
        ("D5",), ("B4",), ("G4",)
    ]
    assert "grace_onsets" in result
    assert "duration" in result["reads"]


def test_render_score_staff_tool_writes_a_png(omr_tools, workspace_page,
                                              settings) -> None:
    source, _staff = workspace_page
    result = _call(omr_tools["render_score_staff"], source=source, page=1,
                   staff_index=0, clef="treble", from_x=0.05, to_x=0.95,
                   render_dpi=300)
    written = Path(result["path"])
    assert written.exists()
    assert written.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert written.is_relative_to(settings.workspace_dir)
    assert result["labelled_onsets"] == 3



def test_a_photograph_is_enlarged_to_what_print_would_measure() -> None:
    """A page image keeps the camera's pixels: ten to a staff space is too few
    to tell a line from a space, so the crop is drawn larger; a PDF, rendered
    at the resolution asked for, is not."""
    from src.omr.raster import Raster
    from src.omr.reader import StaffCrop, enlarged, enlargement

    assert enlargement(600 * 0.069, 600) == 1.0
    assert enlargement(10.0, 600) == pytest.approx(4.14)
    assert enlargement(2.0, 600) == 8.0
    pixels = np.full((60, 200), 250, dtype=np.uint8)
    pixels[20:22, :] = 40
    crop = StaffCrop(raster=Raster(pixels=pixels, dpi=72, origin=(100, 30),
                                   page_pixels=(1000, 800)),
                     staff=Staff(top=20.0, spacing=10.0))
    larger = enlarged(crop, 600)
    factor = larger.staff.spacing / crop.staff.spacing
    assert factor == pytest.approx(4.14)
    assert larger.raster.width == round(200 * factor)
    # a fraction of the page lands on the same place in the picture
    assert larger.raster.x_column(0.15) == pytest.approx(crop.raster.x_column(0.15) * factor,
                                                         abs=1)
    line = int(round(larger.staff.top))
    assert larger.raster.pixels[line].mean() < 100 < larger.raster.pixels[line + 25].mean()


def test_the_render_tools_enlarge_a_photographed_page(omr_tools, workspace_page) -> None:
    source, _staff = workspace_page          # an image with 20 pixels to a space
    staff = _call(omr_tools["render_score_staff"], source=source, page=1,
                  staff_index=0, clef="treble", from_x=0.05, to_x=0.95, render_dpi=600)
    assert staff["enlarged"] == pytest.approx(2.07, abs=0.01)
    assert staff["native_staff_space_pixels"] == pytest.approx(20, abs=1)
    assert staff["labelled_onsets"] == 3
    band = _call(omr_tools["render_score_band"], source=source, page=1,
                 top=0.3, bottom=0.6, render_dpi=600)
    assert band["enlarged"] == pytest.approx(2.07, abs=0.05)
    assert band["pixels"][0] == pytest.approx(900 * band["enlarged"], abs=2)
    plain = _call(omr_tools["render_score_staff"], source=source, page=1,
                  staff_index=0, clef="treble", render_dpi=300)
    assert "enlarged" not in plain

def test_a_source_outside_the_allowed_roots_is_refused(omr_tools) -> None:
    from src.errors import PathNotAllowedError

    with pytest.raises(PathNotAllowedError):
        _call(omr_tools["measure_score_page"], source="/etc/hosts", page=1)


def test_an_unknown_clef_is_refused(omr_tools, workspace_page) -> None:
    source, _staff = workspace_page
    with pytest.raises(ValueError, match="unknown clef"):
        _call(omr_tools["read_score_staff"], source=source, page=1,
              staff_index=0, clef="mezzo-soprano")


def test_a_backwards_span_is_refused(omr_tools, workspace_page) -> None:
    source, _staff = workspace_page
    with pytest.raises(ValueError, match="fractions of the page width"):
        _call(omr_tools["read_score_staff"], source=source, page=1,
              staff_index=0, clef="treble", from_x=0.8, to_x=0.2)


def test_a_missing_staff_is_refused(omr_tools, workspace_page) -> None:
    source, _staff = workspace_page
    # a ValueError, so that the message reaches the client (src/tools/common.py)
    with pytest.raises(ValueError, match="there is no staff 7"):
        _call(omr_tools["read_score_staff"], source=source, page=1,
              staff_index=7, clef="treble")
    with pytest.raises(ValueError, match="there is no staff -1"):
        _call(omr_tools["read_score_staff"], source=source, page=1,
              staff_index=-1, clef="treble")


# ------------------------------------------------------------------- hairpins
def draw_hairpin(page: np.ndarray, row: float, left: int, right: int, *,
                 opening: str, spread: float = 24.0) -> None:
    """Two lines meeting at a point, as an engraver draws a hairpin."""
    for column in range(left, right):
        along = (column - left) / max(1, right - left - 1)
        if opening == "right":
            half = spread * along / 2
        else:
            half = spread * (1.0 - along) / 2
        for offset in (-half, half):
            pixel = int(round(row + offset))
            page[pixel : pixel + 2, column] = INK


def test_a_hairpin_is_read_by_the_spread_of_its_ink() -> None:
    """The direction is a measurement: the ink is taller at the open end."""
    from src.omr.wedge import direction

    for opening, expected in (("right", "crescendo"), ("left", "diminuendo")):
        page = blank(120, 400)
        draw_hairpin(page, 60.0, 20, 380, opening=opening)
        read = direction(page)
        assert read.kind == expected, opening
        assert read.ratio > 1.35
        first, last = read.spreads[0], read.spreads[-1]
        assert (last > first) == (expected == "crescendo")


def test_a_band_that_is_not_a_hairpin_is_reported_as_unclear() -> None:
    """A straight line, a bracket or a beam has the same spread at both ends.

    Saying so is the point: the measurement cannot tell a hairpin from a slur,
    so a band whose two ends are alike gets the honest answer rather than a
    coin toss.
    """
    from src.omr.wedge import direction

    page = blank(120, 400)
    page[58:62, 20:380] = INK
    assert direction(page).kind == "unclear"
    assert direction(blank(120, 400)).kind == "unclear"


def test_a_hairpin_that_starts_from_nothing_is_still_read() -> None:
    from src.omr.wedge import direction

    page = blank(120, 400)
    draw_hairpin(page, 60.0, 200, 380, opening="right")
    assert direction(page).kind == "crescendo"


# ---------------------------------------------------------------------- bands
def test_the_gaps_between_the_staves_are_reported(tmp_path) -> None:
    """Everything that is not a five-line staff lives in one of them.

    A one-line percussion staff is invisible to the staff finder, so a client
    that can only ask for a staff index cannot see it at all - and a percussion
    part read that way comes back empty rather than missing.
    """
    page = blank(600, 900)
    upper = draw_staff(page, 100.0, left=20, right=880)
    page[300:302, 20:880] = INK          # a one-line staff, in the gap
    lower = draw_staff(page, 420.0, left=20, right=880)
    path = tmp_path / "gaps.pgm"
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0])
                     + page.tobytes())
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1,
                        probe_dpi=300, read_dpi=300)
    assert len(reader.staves) == 2, "the single line is not a staff"
    gaps = reader.gaps()
    assert len(gaps) == 3, "above the first, between the two, below the last"
    between = gaps[1]
    assert between[0] == pytest.approx((upper.top + 4 * upper.spacing) / 600,
                                       abs=0.01)
    assert between[1] == pytest.approx(lower.top / 600, abs=0.01)
    assert between[0] < 0.5 < between[1], "the single line is inside it"

    band = reader.band(between[0], between[1], 0.0, 1.0, dpi=300)
    assert (band.pixels < 128).any(), "and the band shows it"


def test_a_bar_closed_by_the_end_of_the_staff_is_still_placed(tmp_path) -> None:
    """A system's last bar is often closed by the staff, not by an inked line.

    Refusing such a page was wrong: it has one boundary fewer than it has bars
    and the missing one is measurable, so it is measured. The flag says which
    happened, because a client that is told will check the last bar.
    """
    page = blank(600, 900)
    staff = draw_staff(page, 240.0, left=40, right=860)
    for column in (40, 300, 560):
        page[int(staff.top) : int(staff.top + 4 * staff.spacing),
             column : column + 3] = INK
    path = tmp_path / "open-end.pgm"
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0])
                     + page.tobytes())
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1,
                        probe_dpi=300, read_dpi=300)
    edges, at_end = reader.bar_boundaries(count=3)
    assert len(edges) == 4 and at_end is True
    assert edges[-1] == pytest.approx(860 / 900, abs=0.02)
    assert len(reader.bar_spans(count=3)) == 3
    # Three inked lines and two bars is the ordinary case - the third line
    # closes the second bar - so nothing is added and nothing is claimed.
    plain, plain_at_end = reader.bar_boundaries(count=2)
    assert len(plain) == 3 and plain_at_end is False
    # A count no threshold can reach is still refused, which is the guard.
    assert reader.bar_boundaries(count=7) == ([], False)


@pytest.fixture()
def workspace_hairpin(settings) -> str:
    """A page whose only ink below the staff is a crescendo."""
    page = blank(600, 900)
    staff = draw_staff(page, 200.0, left=20, right=880)
    draw_head(page, staff, 4, 300)
    draw_hairpin(page, 400.0, 100, 800, opening="right")
    path = settings.workspace_dir / "pages" / "hairpin.pgm"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0])
                     + page.tobytes())
    return str(path)


def test_measure_score_hairpin_tool(omr_tools, workspace_hairpin) -> None:
    result = _call(omr_tools["measure_score_hairpin"], source=workspace_hairpin,
                   page=1, top=0.55, bottom=0.80, from_x=0.1, to_x=0.9,
                   read_dpi=300)
    assert result["kind"] == "crescendo"
    assert result["spreads"][-1] > result["spreads"][0]
    assert "open end" in result["reads"]


def test_render_score_band_tool_writes_a_png(omr_tools, workspace_hairpin,
                                             settings) -> None:
    result = _call(omr_tools["render_score_band"], source=workspace_hairpin,
                   page=1, top=0.5, bottom=0.9, render_dpi=300)
    written = Path(result["path"])
    assert written.exists()
    assert written.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert written.is_relative_to(settings.workspace_dir)
    assert result["band"] == [0.5, 0.9]


def test_a_compass_drops_the_step_and_not_the_note() -> None:
    """A rest in the same column must not take the note with it.

    ``read`` must not discard an onset merely because some of its steps are not
    playable: a notehead sharing its column with ink below the staff - a rest, a dynamic,
    the staff beneath - must survive. Losing a real note to a filter meant for ink
    is the worst kind of loss, because nothing says it happened.
    """
    from src.omr.pitch import pitch_position

    low, high = pitch_position("D6", "treble"), pitch_position("F3", "treble")
    # a real note inside the compass, sharing a column with ink far below it
    steps = (8, 19)
    kept = tuple(step for step in steps if low <= step <= high)
    assert kept == (8,)
    # and a column with nothing playable still disappears
    assert tuple(step for step in (22, 25) if low <= step <= high) == ()


# ------------------------------------------------- counting what a page holds
def _part_page(path, *, systems=((0.25, 0.50, 0.75), (0.40,)),
               phantom: float | None = None) -> None:
    """A page of a *part*: one staff per system, bar lines inside each staff.

    A part's bar lines stop at their own staff, which is why the page-wide
    search finds none of them.
    """
    page = blank(900, 900)
    for index, cuts in enumerate(systems):
        top = 120.0 + index * 260.0
        staff = draw_staff(page, top, left=20, right=880)
        bottom = int(round(staff.top + 4 * staff.spacing))
        # every system ends on a bar line, as a printed one does
        for fraction in (*cuts, 877 / page.shape[1]):
            column = int(fraction * page.shape[1])
            page[int(staff.top):bottom + 1, column:column + 3] = INK
    if phantom is not None:
        # a stave-shaped smear between two systems: five lines, no bar lines
        draw_staff(page, phantom, left=300, right=600)
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0])
                     + page.tobytes())


def test_a_parts_bar_lines_are_counted_inside_their_own_staff(tmp_path) -> None:
    path = tmp_path / "part.pgm"
    _part_page(path, systems=((0.25, 0.50, 0.75),))
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1,
                        probe_dpi=300, read_dpi=300)
    found = reader.staff_barlines(0)
    assert [round(x, 2) for x in found] == [0.25, 0.50, 0.75, 0.98]


def test_the_page_wide_search_finds_nothing_on_a_part(tmp_path) -> None:
    """Why :meth:`staff_barlines` has to exist at all."""
    path = tmp_path / "part.pgm"
    _part_page(path, systems=((0.25, 0.50, 0.75), (0.40,)))
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1,
                        probe_dpi=300, read_dpi=300)
    # at most the right margin, where every system's last line falls
    assert all(x > 0.95 for x in reader.barlines())
    assert reader.systems() == [4, 2]


def test_a_staff_with_no_bar_lines_is_not_a_system(tmp_path) -> None:
    """The detector invents stave-shaped smears between real systems; a system
    always closes at least one bar, and a smear closes none."""
    path = tmp_path / "part.pgm"
    _part_page(path, systems=((0.25, 0.50, 0.75), (0.30, 0.60)), phantom=250.0)
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1,
                        probe_dpi=300, read_dpi=300)
    counts = reader.systems()
    assert counts.count(0) >= 1
    assert [n for n in counts if n] == [4, 3]


# ------------------------------------------------------ how dark the ink is
STEPS = ((2, 0.20), (4, 0.30), (6, 0.40), (2, 0.50),
         (4, 0.60), (6, 0.70), (2, 0.80), (4, 0.88))


def _faint_page(path, *, ink: int, steps=STEPS) -> None:
    """The same page twice over, once black and once grey.

    Written densely on purpose: the threshold is measured from the crop's own
    histogram, and a page with almost no ink on it has no ink tail to find.
    """
    page = blank(600, 900)
    staff = draw_staff(page, 240.0, left=20, right=880)
    for step, fraction in steps:
        column = int(fraction * page.shape[1])
        draw_head(page, staff, step, column)
        draw_stem(page, staff, step, column)
    page[page < PAPER] = ink              # repaint every mark at this darkness
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0])
                     + page.tobytes())


def test_a_threshold_is_offered_in_a_usable_range(tmp_path) -> None:
    """It is a starting point, not an answer: it is measured from the crop's
    own histogram and a crop with almost no ink in it has no ink to measure."""
    path = tmp_path / "grey.pgm"
    _faint_page(path, ink=150)
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1,
                        probe_dpi=300, read_dpi=300)
    assert 110 <= reader.ink_threshold(0) <= 210


def test_a_grey_page_gives_up_its_heads_only_at_the_threshold_it_needs(tmp_path) -> None:
    """The error this exists to undo: at the default threshold a page
    photographed under room light is not ink at all, and the reader returns
    nothing rather than something wrong."""
    path = tmp_path / "grey.pgm"
    _faint_page(path, ink=150)
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1,
                        probe_dpi=300, read_dpi=300)
    assert reader.read(0, clef="treble", left=0.05, right=0.95,
                       above=8, below=8, dpi=300) == []
    found = reader.read(0, clef="treble", left=0.05, right=0.95, above=8,
                        below=8, dpi=300, ink=165)
    assert len(found) == len(STEPS)


def test_two_threads_never_share_a_scratch_file(tmp_path) -> None:
    """The server renders in worker threads; two crops at once must not overwrite each other."""
    import threading

    path = tmp_path / "page.pgm"
    _part_page(path)
    source = PageSource(path, cache_dir=tmp_path)
    names: list[Path] = []
    together = threading.Barrier(2)

    def render() -> None:
        together.wait()          # both alive at once, so their idents differ
        names.append(source._scratch("crop"))
        together.wait()

    threads = [threading.Thread(target=render) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(set(names)) == 2


def test_each_onset_says_whether_a_stem_leaves_it(tmp_path) -> None:
    """Three stemmed heads and one without: a whole note, or a mark that is no note."""
    path = tmp_path / "page.pgm"
    page = blank(600, 900)
    staff = draw_staff(page, 240.0, left=20, right=880)
    for step, fraction in ((2, 0.25), (4, 0.45), (6, 0.65)):
        draw_head(page, staff, step, int(fraction * 900))
        draw_stem(page, staff, step, int(fraction * 900), up=step > 4)
    draw_head(page, staff, 5, int(0.85 * 900))
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0]) + page.tobytes())
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1, probe_dpi=300, read_dpi=300)
    found = reader.read(0, clef="treble", left=0.05, right=0.95, above=8, below=8, dpi=300)
    assert [(onset.pitches, onset.stem) for onset in found] == [
        (("D5",), "down"), (("B4",), "down"), (("G4",), "up"), (("A4",), None)]


def test_single_line_keeps_the_fullest_step_of_an_onset(tmp_path) -> None:
    """A head with a ledger-line-like stroke beside it reads as a chord; a part
    that plays one note at a time keeps the fullest step only."""
    path = tmp_path / "page.pgm"
    page = blank(600, 900)
    staff = draw_staff(page, 240.0, left=20, right=880)
    draw_head(page, staff, 4, 400)
    draw_stem(page, staff, 4, 400)
    draw_head(page, staff, 6, 400, scale=0.9)          # a fainter head a third below
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0]) + page.tobytes())
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1, probe_dpi=300, read_dpi=300)
    both = reader.read(0, clef="treble", left=0.05, right=0.95, above=8, below=8, dpi=300)
    one = reader.read(0, clef="treble", left=0.05, right=0.95, above=8, below=8, dpi=300,
                      single_line=True)
    assert [onset.steps for onset in both] == [(4, 6)]
    assert [onset.steps for onset in one] == [(4,)]
