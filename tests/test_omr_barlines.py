"""Bar lines on one staff, told from stems."""

from __future__ import annotations

import numpy as np
import pytest

from src.omr import barlines
from src.omr.staves import Staff

SPACING = 20
TOP = 100


def staff_with(bar_columns: list[int], stems: list[tuple[int, int]]) -> np.ndarray:
    """A staff with bar lines, and stems carrying a head at one end."""
    page = np.full((300, 900), 255, dtype=np.uint8)
    for line in range(5):
        page[TOP + line * SPACING:TOP + line * SPACING + 2, :] = 0
    for column in bar_columns:
        page[TOP:TOP + 4 * SPACING + 2, column:column + 3] = 0
    for column, head_row in stems:
        # a stem the height of the staff, its head beside its lower end
        page[head_row - 3 * SPACING:head_row + 1, column:column + 2] = 0
        page[head_row - 7:head_row + 7, column - 22:column + 1] = 0
    return page


def test_bar_lines_pass_and_stems_with_heads_do_not() -> None:
    page = staff_with([200, 450, 700], [(320, TOP + 4 * SPACING), (560, TOP + 3 * SPACING)])
    found = barlines.find(page, Staff(top=TOP, spacing=SPACING))
    accepted = [round(line.column) for line in found if line.grade >= barlines.ACCEPT]
    assert accepted == [201, 451, 701]
    refused = [line for line in found if line.grade < barlines.ACCEPT]
    assert refused and max(line.grade for line in refused) < 0.2
    # each was refused for a test it failed outright, not for a weak average
    assert all(min(line.impacts.values()) < barlines.FAIL for line in refused)


def test_two_close_lines_are_one_double_bar() -> None:
    """Graded as one line: each would otherwise find the other beside it."""
    page = staff_with([300, 309], [])
    [line] = barlines.find(page, Staff(top=TOP, spacing=SPACING))
    assert line.kind == "double"
    assert line.grade > 0.9


def test_a_final_bar_line_is_heavy_and_accepted() -> None:
    page = staff_with([300], [])
    page[TOP:TOP + 4 * SPACING + 2, 309:318] = 0
    [line] = barlines.find(page, Staff(top=TOP, spacing=SPACING))
    assert line.kind == "heavy" and line.grade >= barlines.ACCEPT


def test_a_leaning_pen_line_is_found() -> None:
    """A copyist's bar line leans; down one column it covers half the staff."""
    page = staff_with([], [])
    for row in range(TOP, TOP + 4 * SPACING + 2):
        column = int(round(400 + 0.12 * (row - TOP)))
        page[row, column:column + 3] = 0
    [line] = barlines.find(page, Staff(top=TOP, spacing=SPACING))
    assert line.grade >= barlines.ACCEPT
    assert line.lean == pytest.approx(0.12, abs=0.03)


def test_thick_staff_lines_are_not_taken_for_ink_at_the_ends() -> None:
    """Lines seven pixels thick, as a phone photograph at full resolution prints them."""
    page = np.full((400, 900), 255, dtype=np.uint8)
    spacing, top = 30, 120
    for line in range(5):
        page[top + line * spacing - 3:top + line * spacing + 4, :] = 0
    page[top - 3:top + 4 * spacing + 4, 450:454] = 0
    [line] = barlines.find(page, Staff(top=top, spacing=spacing))
    assert line.grade > 0.9


def test_a_stem_whose_head_sits_beside_it_is_not_a_bar_line() -> None:
    """The head at the stem's middle as well as at its end: a copyist's stem
    runs past its head as often as it stops short of it."""
    page = staff_with([], [])
    page[TOP - 10:TOP + 4 * SPACING + 2, 500:503] = 0
    page[TOP + 2 * SPACING - 7:TOP + 2 * SPACING + 7, 503:525] = 0
    [line] = barlines.find(page, Staff(top=TOP, spacing=SPACING))
    assert line.grade < barlines.ACCEPT and line.impacts["headless"] < barlines.FAIL


def test_a_line_that_runs_out_of_the_crop_joins_only_when_told_so() -> None:
    page = staff_with([], [])
    page[TOP:300, 400:403] = 0                       # down to the crop's edge
    staff = Staff(top=TOP, spacing=SPACING)
    [alone] = barlines.find(page, staff)
    assert alone.grade < barlines.ACCEPT and not alone.joined
    [joined] = barlines.find(page, staff, joins=lambda column, side, lean: side == "down")
    assert joined.grade >= barlines.ACCEPT and joined.joined


def test_a_line_running_far_beyond_the_staff_is_not_a_bar_line() -> None:
    page = staff_with([], [])
    page[TOP - 3 * SPACING:TOP + 4 * SPACING + 2, 400:403] = 0    # three spaces above it
    [line] = barlines.find(page, Staff(top=TOP, spacing=SPACING))
    assert line.grade < barlines.ACCEPT and line.impacts["within"] < barlines.FAIL


def test_a_scores_bar_lines_join_the_staves_of_a_system(tmp_path) -> None:
    """Two staves bracketed as one system: each bar line crosses the gap."""
    from src.omr.raster import PageSource
    from src.omr.reader import PageReader

    page = np.full((900, 1200), 255, dtype=np.uint8)
    tops = (200, 400)
    for top in tops:
        for line in range(5):
            page[top + line * SPACING:top + line * SPACING + 2, 60:1140] = 0
    for column in (400, 700, 1000, 1137):
        page[tops[0]:tops[1] + 4 * SPACING + 2, column:column + 3] = 0
    path = tmp_path / "system.pgm"
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0]) + page.tobytes())
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1, probe_dpi=300, read_dpi=300)
    assert len(reader.staves) == 2
    for index in range(2):
        lines = [line for line in reader.bar_lines(index) if line["grade"] >= barlines.ACCEPT]
        assert len(lines) == 4 and all(line.get("joined") for line in lines)
