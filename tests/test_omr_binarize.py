"""Ink decided locally, the page's scale from run lengths, and a levelled profile."""

from __future__ import annotations

import numpy as np

from src.omr.binarize import _window_stats, ink_mask, measure_scale, otsu
from src.omr.staves import find_staves

SPACING = 20


def lit_from_one_side(*, tilt: float = 0.0, height: int = 400, width: int = 1000
                      ) -> np.ndarray:
    """Two staves on paper that darkens from 250 to 150 across the page."""
    page = np.linspace(250, 150, width)[None, :].repeat(height, axis=0)
    columns = np.arange(width)
    for top in (80, 240):
        for line in range(5):
            rows = np.round(top + line * SPACING + tilt * (columns - width / 2)).astype(int)
            for thickness in (0, 1):
                page[rows + thickness, columns] -= 70
    return page.clip(0, 255).astype(np.uint8)


def test_window_statistics_are_exact() -> None:
    values = np.arange(49, dtype=float).reshape(7, 7)
    mean, spread = _window_stats(values, 1)
    assert mean[3, 3] == values[2:5, 2:5].mean()
    assert abs(spread[3, 3] - values[2:5, 2:5].std()) < 1e-9


def test_a_local_threshold_keeps_the_lines_and_drops_the_shadow() -> None:
    page = lit_from_one_side()
    line, paper = 80, 90
    one_number = page < otsu(page)
    assert one_number[paper].mean() > 0.3, "the shadow side is taken for ink"
    for method in ("sauvola", "mean"):
        local = ink_mask(page, SPACING, method=method)
        assert local[line].mean() > 0.95, method
        assert local[paper].mean() < 0.02, method


def test_the_scale_comes_from_run_lengths() -> None:
    scale = measure_scale(ink_mask(lit_from_one_side(), SPACING))
    assert scale is not None
    assert abs(scale.spacing - SPACING) < 0.5 and abs(scale.thickness - 2) < 0.5


def test_beams_show_as_a_second_thickness() -> None:
    page = np.full((200, 600), 255, dtype=np.uint8)
    for line in range(5):
        page[50 + line * SPACING:52 + line * SPACING] = 0
    for x in range(40, 560, 60):
        page[58:64, x:x + 40] = 0            # beams, three times a line's thickness
    scale = measure_scale(page < 128)
    assert scale is not None and scale.beam is not None and 5 <= scale.beam <= 7


def test_a_tilted_page_still_gives_each_staff_where_its_middle_is() -> None:
    page = lit_from_one_side(tilt=0.02)          # 20 rows of rise across the page
    staves, spacing = find_staves(page, mask=ink_mask(page))
    assert [round(staff.top) for staff in staves] == [80, 240]
    assert abs(spacing - SPACING) < 0.5
