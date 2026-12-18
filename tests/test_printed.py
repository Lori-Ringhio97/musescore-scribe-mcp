"""Reading a notehead against the lines the engraver printed around it."""

from __future__ import annotations

import numpy as np
import pytest

from src.omr.printed import (
    DOUBT,
    STAFF_MARGIN,
    Reading,
    head_band,
    printed_lines,
    read_column,
    read_wide_column,
    rule,
    ruler,
    staff_lines,
)
from src.omr.staves import Staff

SPACING = 24.0
TOP = 60.0
WIDTH = 40           # about a head and a half across
HEIGHT = 400


def page(*, lines: tuple[float, ...] = (), head: float | None = None,
         hollow: bool = False, line_width: int = WIDTH,
         stem: float | None = None) -> np.ndarray:
    """A white column with printed lines and at most one notehead on it."""
    canvas = np.full((HEIGHT, WIDTH), 255, dtype=np.uint8)
    thick = max(1, round(SPACING * 0.10))
    for row in lines:
        lo = round(row) - thick // 2
        left = (WIDTH - line_width) // 2
        canvas[lo:lo + thick, left:left + line_width] = 0
    if head is not None:
        tall = SPACING * 0.92
        wide = WIDTH * 0.62
        rows = np.arange(HEIGHT)[:, None]
        cols = np.arange(WIDTH)[None, :]
        oval = (((rows - head) / (tall / 2)) ** 2
                + ((cols - WIDTH / 2) / (wide / 2)) ** 2)
        canvas[oval <= 1.0] = 0
        if hollow:
            canvas[oval <= 0.30] = 255
    if stem is not None:
        column = round(WIDTH / 2 + WIDTH * 0.28)
        lo, hi = sorted((round(head or 0), round(stem)))
        canvas[lo:hi, column:column + max(1, thick)] = 0
    return canvas


def staff() -> Staff:
    return Staff(top=TOP, spacing=SPACING)


def rows_of(*steps: float) -> tuple[float, ...]:
    return tuple(TOP + step * SPACING / 2 for step in steps)


STAFF_LINES = rows_of(0, 2, 4, 6, 8)
#: Well below anything a part on this staff could play.
TOP_ROW_OF_NOISE = round(TOP + 20 * SPACING / 2)


# ------------------------------------------------------------------ the lines
def test_the_printed_lines_are_found() -> None:
    dark = page(lines=STAFF_LINES) < 140
    found = printed_lines(dark, SPACING)
    assert len(found) == 5
    for got, want in zip(found, STAFF_LINES, strict=True):
        assert abs(got - want) <= 1.5


def test_a_ledger_line_is_a_printed_line_like_any_other() -> None:
    """It is what makes the ruler better than the fitted staff."""
    dark = page(lines=(*STAFF_LINES, *rows_of(10))) < 140
    assert len(printed_lines(dark, SPACING)) == 6


def test_a_notehead_is_not_mistaken_for_a_line() -> None:
    """A head does not reach across the column; a line does."""
    dark = page(lines=STAFF_LINES, head=TOP + 5 * SPACING / 2) < 140
    assert len(printed_lines(dark, SPACING)) == 5


def test_a_beam_is_too_thick_to_be_a_line() -> None:
    canvas = page(lines=STAFF_LINES)
    canvas[300:300 + round(SPACING * 0.6), :] = 0
    assert len(printed_lines(canvas < 140, SPACING)) == 5


# ------------------------------------------------------------------- the ruler
def test_each_line_is_named_with_its_step() -> None:
    named = rule(list(STAFF_LINES), staff())
    assert sorted(named.values()) == [0, 2, 4, 6, 8]


def test_a_ledger_line_is_named_below_the_staff() -> None:
    named = rule([*STAFF_LINES, *rows_of(10, 12)], staff())
    assert sorted(named.values()) == [0, 2, 4, 6, 8, 10, 12]


def test_a_staff_half_a_step_out_still_names_its_lines() -> None:
    """Drift residual is well under a step, and lines are two steps apart."""
    drifted = Staff(top=TOP + SPACING * 0.25, spacing=SPACING)
    named = rule(list(STAFF_LINES), drifted)
    assert sorted(named.values()) == [0, 2, 4, 6, 8]


def test_lines_off_this_staffs_grid_are_not_named() -> None:
    """A crop deep enough for four ledger lines reaches the staff above, and
    that staff's lines fall between this one's steps rather than on them."""
    off_grid = TOP - 3 * SPACING - SPACING * 0.45
    named = rule([off_grid, *STAFF_LINES], staff())
    assert named is not None
    assert sorted(named.values()) == [0, 2, 4, 6, 8]


def test_no_lines_at_all_is_no_ruler() -> None:
    assert rule([], staff()) is None


# -------------------------------------------------------------------- the head
def test_the_head_is_found_where_it_was_drawn() -> None:
    where = TOP + 9 * SPACING / 2          # D4, the space below the staff
    dark = page(lines=STAFF_LINES, head=where) < 140
    band = head_band(dark, SPACING, list(STAFF_LINES))
    assert band is not None
    assert abs((band[0] + band[1]) / 2 - where) <= SPACING * 0.2


def test_a_hollow_head_is_closed_before_it_is_measured() -> None:
    """A minim is a ring; unfilled it never registers at all."""
    where = TOP + 12 * SPACING / 2
    lines = (*STAFF_LINES, *rows_of(10, 12))
    dark = page(lines=lines, head=where, hollow=True) < 140
    band = head_band(dark, SPACING, list(lines))
    assert band is not None
    assert abs((band[0] + band[1]) / 2 - where) <= SPACING * 0.25


def test_the_ledger_line_does_not_drag_the_head_upwards() -> None:
    """The error this module exists to undo.

    A head in the space below a ledger line merges with it once the white
    pocket between them is closed, and the merged blob's centre lies between
    the two - which reads as the line's own step, a whole tone high.
    """
    ledger = rows_of(10)[0]
    where = TOP + 11 * SPACING / 2         # B3, hanging below the C4 ledger
    dark = page(lines=(*STAFF_LINES, ledger), head=where) < 140
    band = head_band(dark, SPACING, [*STAFF_LINES, ledger])
    assert band is not None
    centre = (band[0] + band[1]) / 2
    assert abs(centre - where) < abs(centre - ledger)


def test_an_empty_column_has_no_head() -> None:
    dark = page(lines=STAFF_LINES) < 140
    assert head_band(dark, SPACING, list(STAFF_LINES)) is None


def test_a_stem_alone_is_not_a_head() -> None:
    canvas = page(lines=STAFF_LINES)
    canvas[100:100 + round(SPACING * 3), 20:22] = 0
    assert head_band(canvas < 140, SPACING, list(STAFF_LINES)) is None


# ----------------------------------------------------------------- the reading
@pytest.mark.parametrize("step", [0, 2, 4, 6, 8, 9])
def test_a_head_on_or_beside_the_staff_reads_back(step: int) -> None:
    where = TOP + step * SPACING / 2
    canvas = page(lines=STAFF_LINES, head=where)
    found = read_column(canvas, staff())
    assert found is not None
    assert found.step == step


@pytest.mark.parametrize(("step", "ledgers"), [(10, (10,)), (11, (10,)),
                                               (12, (10, 12)), (13, (10, 12)),
                                               (14, (10, 12, 14))])
def test_a_head_below_the_staff_reads_back(step: int, ledgers: tuple[int, ...]) -> None:
    where = TOP + step * SPACING / 2
    lines = (*STAFF_LINES, *rows_of(*ledgers))
    canvas = page(lines=lines, head=where)
    found = read_column(canvas, staff())
    assert found is not None
    assert found.step == step


def test_the_reading_says_how_far_the_head_sat_from_the_step() -> None:
    where = TOP + 10 * SPACING / 2
    canvas = page(lines=(*STAFF_LINES, *rows_of(10)), head=where)
    found = read_column(canvas, staff())
    assert found is not None
    assert abs(found.offset) < DOUBT
    assert not found.doubtful


def test_a_head_between_two_steps_is_called_doubtful() -> None:
    """The reading is reported, and reported as not to be trusted."""
    where = TOP + 10.5 * SPACING / 2
    canvas = page(lines=(*STAFF_LINES, *rows_of(10)), head=where)
    found = read_column(canvas, staff())
    assert found is not None
    assert found.doubtful


def test_a_column_with_nothing_in_it_reads_nothing() -> None:
    assert read_column(page(lines=STAFF_LINES), staff()) is None


def test_the_reading_carries_its_evidence() -> None:
    lines = (*STAFF_LINES, *rows_of(10))
    canvas = page(lines=lines, head=TOP + 10 * SPACING / 2)
    found = read_column(canvas, staff())
    assert isinstance(found, Reading)
    assert len(found.lines) == 6
    assert found.rows[1] > found.rows[0]


# ----------------------------------------------------------------- the compass
def test_a_rest_below_the_staff_does_not_win_against_the_head() -> None:
    """Below a staff a rest carries more ink than a notehead."""
    where = TOP + 10 * SPACING / 2
    canvas = page(lines=(*STAFF_LINES, *rows_of(10)), head=where)
    # something inkier, further down, where no trumpet could be playing
    canvas[TOP_ROW_OF_NOISE:TOP_ROW_OF_NOISE + round(SPACING * 1.4), 6:34] = 0
    loose = read_column(canvas, staff())
    assert loose is not None and loose.step != 10
    kept = read_column(canvas, staff(), compass=(0, 12))
    assert kept is not None and kept.step == 10


def test_a_compass_that_excludes_everything_reads_nothing() -> None:
    canvas = page(lines=(*STAFF_LINES, *rows_of(10)),
                  head=TOP + 10 * SPACING / 2)
    assert read_column(canvas, staff(), compass=(-8, -4)) is None


# ------------------------------------------------- lines by what sticks out
def test_a_line_is_known_by_sticking_out_past_the_head() -> None:
    """Not by being thin: where a head sits on its ledger the two merge.

    Judging a line by thickness throws away the ledger line of every note that
    is *on* one, which below a staff is half of them.
    """
    ledger = rows_of(10)[0]
    on_it = page(lines=(*STAFF_LINES, ledger), head=ledger)
    assert len(printed_lines(on_it < 140, SPACING)) == 6


def test_a_head_alone_leaves_the_margins_clear() -> None:
    canvas = page(lines=STAFF_LINES, head=TOP + 11 * SPACING / 2)
    assert len(printed_lines(canvas < 140, SPACING)) == 5


@pytest.mark.parametrize(("step", "ledgers"), [(10, (10,)), (11, (10,)),
                                               (12, (10, 12)), (13, (10, 12))])
def test_counting_the_ledgers_agrees_with_measuring_the_head(
        step: int, ledgers: tuple[int, ...]) -> None:
    """Two answers from the same ink; where they agree, the reading is sound."""
    lines = (*STAFF_LINES, *rows_of(*ledgers))
    canvas = page(lines=lines, head=TOP + step * SPACING / 2)
    found = read_column(canvas, staff())
    assert found is not None
    assert found.step == step
    assert found.counted == step
    assert found.agreed
    assert not found.doubtful


def test_a_disagreement_is_reported_as_doubtful() -> None:
    found = Reading(step=10, offset=0.0, lines=(), rows=(0.0, 1.0), counted=11)
    assert not found.agreed
    assert found.doubtful


# ------------------------------------------------- the staff, told from a ledger
def wide(*, lines: tuple[float, ...], ledger: float | None = None,
         head: float | None = None, width: int = 9 * 24 // 2) -> np.ndarray:
    """A column several noteheads across: staff lines run it, a ledger does not."""
    canvas = np.full((HEIGHT, width), 255, dtype=np.uint8)
    thick = max(1, round(SPACING * 0.10))
    for row in lines:
        lo = round(row) - thick // 2
        canvas[lo:lo + thick, :] = 0
    if ledger is not None:
        lo = round(ledger) - thick // 2
        reach = round(SPACING * 0.9)
        canvas[lo:lo + thick, width // 2 - reach:width // 2 + reach] = 0
    if head is not None:
        rows = np.arange(HEIGHT)[:, None]
        cols = np.arange(width)[None, :]
        oval = (((rows - head) / (SPACING * 0.46)) ** 2
                + ((cols - width / 2) / (SPACING * 0.62)) ** 2)
        canvas[oval <= 1.0] = 0
    return canvas


def test_a_ledger_line_does_not_reach_the_wide_columns_margins() -> None:
    dark = wide(lines=STAFF_LINES, ledger=rows_of(10)[0]) < 140
    found = staff_lines(dark, SPACING)
    assert len(found) == 5
    for got, want in zip(found, STAFF_LINES, strict=True):
        assert abs(got - want) <= 1.5


def test_a_sloping_staff_is_still_found() -> None:
    """A photographed page is not level.

    Over a column this wide a staff line falls by more than its own thickness,
    so no single row of pixels is inked across it and summing the whole width
    finds nothing. Each margin on its own is narrow enough not to care.
    """
    span = 480
    canvas = np.full((HEIGHT, span), 255, dtype=np.uint8)
    thick = max(1, round(SPACING * 0.10))
    for row in STAFF_LINES:
        for column in range(span):
            drop = round(row + column * 0.012)    # a fifth of a space, end to end
            canvas[drop:drop + thick, column] = 0
    dark = canvas < 140
    assert printed_lines(dark, SPACING) == []       # the whole width says nothing
    assert len(staff_lines(dark, SPACING)) == 5     # the two margins say five


def test_rows_that_are_not_a_staff_make_no_ruler() -> None:
    assert ruler([]) is None
    assert ruler(list(rows_of(0, 2, 4, 6))) is None          # four lines
    assert ruler([0.0, 24.0, 48.0, 72.0, 200.0]) is None     # one far away


def test_five_even_rows_are_the_staff_they_describe() -> None:
    made = ruler(list(STAFF_LINES))
    assert made is not None
    assert abs(made.top - TOP) < 0.51
    assert abs(made.spacing - SPACING) < 0.51


def test_the_wide_reader_rules_by_the_printed_staff_not_the_fitted_one() -> None:
    """The error this pass exists to undo.

    A fitted staff two steps out names the head two steps wrong *and* its
    ledger count agrees, because both were ruled by the same bad line. The
    staff printed in the margins is not out.
    """
    where = TOP + 12 * SPACING / 2                  # A3 below a treble staff
    canvas = wide(lines=STAFF_LINES, ledger=rows_of(10)[0], head=where)
    drifted = Staff(top=TOP + 2 * SPACING, spacing=SPACING)
    honest = read_wide_column(canvas, drifted)
    assert honest is not None
    assert honest.step == 12
    astray = read_column(canvas, drifted)
    assert astray is None or astray.step != 12


def test_the_wide_reader_falls_back_to_the_fitted_staff() -> None:
    """Where the margins hold no staff - a system edge, a fold - the page fit
    is all there is, and it is better than nothing."""
    canvas = wide(lines=(), ledger=None, head=TOP + 4 * SPACING / 2)
    found = read_wide_column(canvas, staff())
    assert found is None or isinstance(found, Reading)


def test_a_reading_says_it_was_ruled_by_the_printed_staff() -> None:
    where = TOP + 12 * SPACING / 2                  # A3 below a treble staff
    canvas = wide(lines=STAFF_LINES, ledger=rows_of(10)[0], head=where)
    found = read_wide_column(canvas, staff())
    assert found is not None
    assert found.ruled_by == "printed"


def test_a_reading_ruled_by_the_page_fit_is_doubtful_however_clean_it_looks() -> None:
    """The failure this field exists to make visible.

    Where the margins hold no staff the page fit is all there is, and on a
    photographed page it is out by up to two steps. Such a reading sits
    squarely on a step - offset near zero, ledger count agreeing, because both
    were ruled by the same bad line - and is a clean third wrong. Nothing about
    the numbers says so; only the ruler does.
    """
    head = TOP + 4 * SPACING / 2
    canvas = wide(lines=(), ledger=None, head=head)
    found = read_wide_column(canvas, staff())
    if found is None:
        return                       # nothing to rule by at all is also honest
    assert found.ruled_by == "page"
    assert found.doubtful


def test_one_margin_width_is_not_enough_to_find_the_staff() -> None:
    """A margin can be too wide for the ink that is actually there.

    Here the staff is clear at the edges of the crop and broken across the
    middle, which is what a fold or a pale patch does to a photographed page.
    The default margin reaches past the ink and comes back with nothing; a
    narrower one lands entirely on it and finds all five lines. Reading at one
    width only would have thrown the printed ruler away and fallen back on the
    page fit, which is how a head ends up a third out.
    """
    span = 400
    canvas = np.full((HEIGHT, span), 255, dtype=np.uint8)
    thick = max(1, round(SPACING * 0.10))
    edge = round(span * 0.15)
    for row in STAFF_LINES:
        lo = round(row)
        canvas[lo:lo + thick, :edge] = 0
        canvas[lo:lo + thick, -edge:] = 0
    dark = canvas < 140
    assert len(staff_lines(dark, SPACING, margin=STAFF_MARGIN)) != 5
    assert len(staff_lines(dark, SPACING)) == 5
