"""Finding staves where the whole-page matched filter cannot: drawn pages only.

Every page here is drawn with numpy - straight, tilted, bowed, pale, wobbling
and broken staves, with dark notes over pale lines and a dark border around the
sheet - because the finder is measured against where the lines were drawn,
which a scanned page cannot say.
"""

from __future__ import annotations

import numpy as np
import pytest

from src.omr.binarize import (
    faint_ink,
    flatten,
    ink_mask,
    measure_scale,
    paper_level,
    ridge_ink,
    smooth_rows,
)
from src.omr.printed import follow_lines
from src.omr.raster import PageSource
from src.omr.reader import PageReader
from src.omr.staves import (
    Staff,
    find_staves,
    find_staves_locally,
    line_pixels,
    locate_staves,
)

PAPER = 235
INK = 30


def _page(height: int, width: int, paper: int = PAPER) -> np.ndarray:
    return np.full((height, width), paper, dtype=np.uint8)


def _staff(page: np.ndarray, top: float, spacing: float, *, grey: int = INK,
           left: int = 20, right: int | None = None, thick: int = 2,
           course=None, gaps: float = 0.0, seed: int = 0) -> None:
    """Five lines; ``course(column)`` moves them up or down along the page.

    ``gaps`` is the share of each line left out in short pieces, as a pale or
    worn line breaks up.
    """
    right = page.shape[1] - 20 if right is None else right
    rng = np.random.default_rng(seed)
    columns = np.arange(left, right)
    offsets = np.zeros(columns.size) if course is None else course(columns)
    for index in range(5):
        keep = np.ones(columns.size, dtype=bool)
        if gaps:
            for start in rng.integers(0, columns.size, int(gaps * columns.size / 8)):
                keep[start:start + 8] = False
        rows = np.round(top + index * spacing + offsets).astype(int)
        for k in range(thick):
            page[(rows + k)[keep], columns[keep]] = grey


def _heads(page: np.ndarray, top: float, spacing: float, *, every: float = 4.0,
           grey: int = INK, seed: int = 1) -> None:
    """Dark filled heads with stems across a staff, at random steps."""
    rng = np.random.default_rng(seed)
    height, width = page.shape
    rows, cols = np.mgrid[0:height, 0:width]
    for column in np.arange(80, width - 60, every * spacing):
        row = top + rng.integers(-2, 11) * spacing / 2
        near = (((rows - row) / (0.5 * spacing)) ** 2
                + ((cols - column) / (0.65 * spacing)) ** 2) <= 1.0
        page[near] = grey
        stem = int(column + 0.6 * spacing)
        page[int(row - 3.5 * spacing):int(row), stem:stem + 2] = grey


def _close(found: list[Staff], wanted: list[float], spacing: float) -> bool:
    if len(found) != len(wanted):
        return False
    return all(abs(staff.top - top) <= 0.5 * spacing
               and abs(staff.spacing - spacing) <= 0.15 * spacing
               for staff, top in zip(found, wanted, strict=True))


# ----------------------------------------------------------- the paper levelled
def test_the_paper_is_levelled_under_a_shadow() -> None:
    page = _page(300, 400).astype(np.float32)
    page *= np.linspace(0.55, 1.0, 400)[None, :]      # a shadow across the sheet
    page[150:152, 20:380] -= 40                        # one pale line through it
    pixels = page.clip(0, 255).astype(np.uint8)
    flat = flatten(pixels)
    paper = np.delete(flat, [150, 151], axis=0)
    assert np.percentile(paper, 50) > 245
    assert np.ptp(np.median(paper, axis=0)) < 12      # the same white at both edges
    assert flat[150:152, 20:380].mean() < 0.85 * 255   # and the line still darker


def test_the_paper_is_measured_under_the_ink() -> None:
    page = _page(200, 200)
    page[90:110, 50:150] = INK          # a block of ink a few spaces tall
    level = paper_level(page, block=60)
    assert level.min() > 0.9 * PAPER


def test_smoothing_along_the_rows_mends_a_dotted_line() -> None:
    page = _page(60, 300)
    page[30, ::3] = 120                 # a pale line printed as dots
    smoothed = smooth_rows(page, 9)
    assert smoothed[30, 20:280].max() < 0.92 * PAPER
    assert smoothed[10, 20:280].min() >= PAPER - 1


def test_faint_ink_keeps_a_pale_line_the_ink_threshold_loses() -> None:
    page = _page(240, 600)
    page[:, :40] = 5                    # the dark table around a scanned sheet
    page[100:102, 60:580] = 190         # a pale staff line
    page[60:80, 100:120] = INK          # dark ink beside it
    assert not ink_mask(page)[100:102, 60:580].mean() > 0.5
    assert faint_ink(page)[100:102, 60:580].mean() > 0.9


def test_a_ridge_is_a_thin_stroke_and_not_a_blot() -> None:
    page = _page(200, 400)
    page[50:52, 20:380] = 205           # a pale line
    page[120:150, 100:200] = INK        # a blot thirty pixels tall
    ridge = ridge_ink(flatten(page), 4)
    assert ridge[50:52, 20:380].mean() > 0.9
    assert ridge[125:145, 110:190].mean() < 0.05


def test_the_scale_is_not_clipped_to_a_quarter_of_the_page() -> None:
    # a mask of tall strokes only: no spacing to find, and none is invented
    mask = np.zeros((400, 400), dtype=bool)
    mask[:, ::40] = True
    scale = measure_scale(mask)
    assert scale is None or scale.spacing < 100


def test_line_pixels_keep_lines_and_drop_heads_and_stems() -> None:
    page = _page(200, 600)
    _staff(page, 60, 14)
    _heads(page, 60, 14)
    lines = line_pixels(page < 128, length=30, thickness=4)
    assert lines[60:62, 30:580].mean() > 0.6
    assert lines[:50].sum() == 0        # stems above the staff are not lines


# ----------------------------------------------------------- finding the staves
SPACING = 16.0
TOPS = [100.0, 300.0, 500.0, 700.0]


@pytest.mark.parametrize("name, course", [
    ("straight", None),
    ("tilted", lambda columns: 0.02 * (columns - 600)),
    ("bowed", lambda columns: 14.0 * np.sin(np.pi * columns / 1200)),
])
def test_staves_are_found_strip_by_strip(name, course) -> None:
    page = _page(860, 1200)
    for k, top in enumerate(TOPS):
        _staff(page, top, SPACING, course=course, seed=k)
        _heads(page, top, SPACING, seed=k)
    found, spacing = find_staves_locally([page < 128])
    middle = 0.0 if course is None else float(course(np.array([600]))[0])
    assert spacing == pytest.approx(SPACING, abs=1.0)
    assert _close(found, [top + middle for top in TOPS], SPACING), name


def test_a_printed_page_keeps_the_matched_filters_geometry() -> None:
    page = _page(860, 1200)
    for k, top in enumerate(TOPS):
        _staff(page, top, SPACING, seed=k)
        _heads(page, top, SPACING, seed=k)
    mask = ink_mask(page)
    before, spacing_before = find_staves(page, mask=mask)
    after, spacing_after = locate_staves(page, mask=mask)
    assert after == before
    assert spacing_after == spacing_before


def test_a_short_last_system_is_found_too() -> None:
    page = _page(860, 1200)
    for k, top in enumerate(TOPS[:3]):
        _staff(page, top, SPACING, seed=k)
        _heads(page, top, SPACING, seed=k)
    _staff(page, TOPS[3], SPACING, right=330)   # a system of two bars
    found, _ = locate_staves(page, mask=ink_mask(page))
    assert len(found) == 4
    assert found[-1].top == pytest.approx(TOPS[3], abs=0.5 * SPACING)


def _handwritten_page(*, width: int = 1300, gaps: float = 0.15
                      ) -> tuple[np.ndarray, list[float]]:
    """Pale, wobbling, broken staff lines under dark handwriting, in a dark frame."""
    page = _page(900, width, paper=225)
    rng = np.random.default_rng(7)
    tops = [90.0, 270.0, 450.0, 630.0]
    for k, top in enumerate(tops):
        walk = np.cumsum(rng.normal(0, 0.15, width))
        walk -= np.linspace(walk[0], walk[-1], width)          # wanders, returns
        course = (lambda columns, walk=walk: walk[columns] * 0.5
                  + 6.0 * np.sin(np.pi * columns / width))
        _staff(page, top, SPACING, grey=180, course=course, gaps=gaps, seed=k)
        _heads(page, top + 6.0, SPACING, every=5.0, grey=15, seed=10 + k)
    page[:, :45] = 8                                          # the scanner's lid
    page[:30, :] = 8
    noise = rng.normal(0, 4, page.shape)
    middle = [top + 6.0 for top in tops]                      # the bow at mid-page
    return np.clip(page + noise, 0, 255).astype(np.uint8), middle


def test_a_handwritten_page_is_found_where_the_matched_filter_fails() -> None:
    page, tops = _handwritten_page()
    found, spacing = locate_staves(page, mask=ink_mask(page))
    assert spacing == pytest.approx(SPACING, rel=0.12)
    assert _close(found, tops, SPACING)


def test_a_large_page_is_searched_at_half_resolution_and_placed_at_full() -> None:
    page, tops = _handwritten_page(width=1700)
    tall = np.vstack([page, np.full((800, page.shape[1]), 225, dtype=np.uint8)])
    found, spacing = locate_staves(tall, mask=ink_mask(tall))
    assert min(tall.shape) >= 1600
    assert spacing == pytest.approx(SPACING, rel=0.12)
    assert _close(found, tops, SPACING)


def test_nothing_staff_like_gives_no_staves() -> None:
    page = _page(800, 1000)
    page[:, :60] = 5                     # a dark border and nothing else
    page[300:330, 200:800] = INK         # and a black bar
    found, _ = find_staves_locally([page < 128, faint_ink(page)])
    assert found == []


def test_a_reader_finds_the_staves_of_a_handwritten_page(tmp_path) -> None:
    page, tops = _handwritten_page()
    path = tmp_path / "page.pgm"
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0]) + page.tobytes())
    reader = PageReader(PageSource(path, cache_dir=tmp_path / "cache"), 1)
    assert _close(reader.staves, tops, SPACING)


# --------------------------------------------------------------- following them
def test_pale_lines_under_dark_ink_are_still_followed() -> None:
    """The scan's dark edge sets the crop's ink threshold below the pale lines."""
    page, tops = _handwritten_page(gaps=0.05)
    first = int(tops[0] - 6 * SPACING)            # the crop reaches the dark edge
    crop = page[first:int(tops[0] + 10 * SPACING), 60:1280]
    followed = follow_lines(crop, Staff(top=tops[0] - first, spacing=SPACING))
    assert followed is not None
    slices = len(range(0, crop.shape[1] - 48 + 1, 24))
    assert followed.columns >= 0.25 * slices
    middle = followed.tops[crop.shape[1] // 2]
    assert middle == pytest.approx(tops[0] - first, abs=0.5 * SPACING)


# ---------------------------------------------------------- reading at rotations
def test_a_turned_picture_sends_its_points_back_where_they_were() -> None:
    from src.omr.handwriting import rotate, unrotate

    picture = _page(120, 240)
    picture[40:44, 180:184] = INK
    turned = rotate(picture, 4.0, (60.0, 120.0), paper=PAPER)
    rows, columns = np.nonzero(turned < 128)
    back = unrotate(rows.mean(), columns.mean(), 4.0, (60.0, 120.0))
    assert back[0] == pytest.approx(41.5, abs=0.5)
    assert back[1] == pytest.approx(181.5, abs=0.5)


def test_voting_keeps_clear_heads_at_their_step_and_undoubted() -> None:
    from test_omr_handwriting import _note
    from test_omr_handwriting import _page as _hand_page

    from src.omr.handwriting import candidates, voted_candidates

    page, staff = _hand_page()
    steps = [6, 4, 3, 8, 1, 5, 7, 2]
    for k, step in enumerate(steps):
        _note(page, staff, step, 120 + 90 * k, up=step > 4)
    plain = candidates(page, staff)
    voted = voted_candidates(page, staff)
    assert [vote.step for vote in voted] == [found.step for found in plain] == steps
    assert all(vote.found == vote.variants == 5 and not vote.doubtful for vote in voted)


def test_a_head_between_two_steps_is_doubtful_or_dropped() -> None:
    """A dab drawn half way between a line and a space reads either way."""
    from test_omr_handwriting import _dab, _stroke
    from test_omr_handwriting import _page as _hand_page

    from src.omr.handwriting import voted_candidates

    page, staff = _hand_page()
    flags = []
    for k, offset in enumerate((0.42, 0.46, 0.5, 0.54, 0.58)):
        row = staff.row(4) + offset * staff.spacing / 2
        column = 140 + 140 * k
        _dab(page, row, column)
        _stroke(page, (row - 1.2 * staff.spacing, column + 14),
                (row - 4.2 * staff.spacing, column + 14))
        flags.append(column)
    voted = voted_candidates(page, staff)
    near = [vote for vote in voted
            if min(abs(vote.candidate.column - column) for column in flags) < 20]
    # every reading lands on step 4 or 5, and at least one of the five
    # borderline heads is flagged rather than silently given one of them
    assert all(vote.step in (4, 5) for vote in near)
    assert any(vote.doubtful for vote in near) or len(near) < len(flags)
