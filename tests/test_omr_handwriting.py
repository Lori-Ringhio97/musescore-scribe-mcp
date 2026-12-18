"""Heads written by hand: found where the ink is thicker than the pen.

A drawn staff in a copyist's style - a pen a fifth of a space wide, heads that
are slanted dabs, stems that stop short of their heads, a flag whose corner
pools ink, rests made of strokes and a half rest that is a thick dash.
"""

from __future__ import annotations

import numpy as np
import pytest

from src.omr.handwriting import candidates, pen_width
from src.omr.staves import Staff

SPACING = 25.0
PEN = 5.0
INK = 30


def _page() -> tuple[np.ndarray, Staff]:
    page = np.full((300, 900), 255, dtype=np.uint8)
    top = 100.0
    for index in range(5):
        row = int(round(top + index * SPACING))
        page[row - 1:row + 2, 10:890] = INK
    return page, Staff(top=top, spacing=SPACING)


def _stroke(page: np.ndarray, start: tuple[float, float], end: tuple[float, float],
            width: float = PEN) -> None:
    """A pen line from ``start`` to ``end``, as (row, column)."""
    (r0, c0), (r1, c1) = start, end
    rows, columns = np.mgrid[0:page.shape[0], 0:page.shape[1]]
    dr, dc = r1 - r0, c1 - c0
    length = max(1e-9, dr * dr + dc * dc)
    t = np.clip(((rows - r0) * dr + (columns - c0) * dc) / length, 0, 1)
    near = (rows - (r0 + t * dr)) ** 2 + (columns - (c0 + t * dc)) ** 2 <= (width / 2) ** 2
    page[near] = INK


def _dab(page: np.ndarray, row: float, column: float, *, hollow: bool = False) -> None:
    """A head as a pen draws it: an ellipse leaning thirty degrees."""
    rows, columns = np.mgrid[0:page.shape[0], 0:page.shape[1]]
    angle = np.radians(-30)
    y, x = rows - row, columns - column
    u = x * np.cos(angle) + y * np.sin(angle)
    v = -x * np.sin(angle) + y * np.cos(angle)
    radius = (u / (0.6 * SPACING)) ** 2 + (v / (0.36 * SPACING)) ** 2
    shape = radius <= 1.0
    if hollow:
        shape &= ((u / (0.6 * SPACING - PEN)) ** 2 + (v / (0.36 * SPACING - PEN)) ** 2) > 1.0
    page[shape] = INK


def _note(page: np.ndarray, staff: Staff, step: int, column: float, *, up: bool,
          flag: bool = False, hollow: bool = False, gap: float = 1.2) -> None:
    row = staff.row(step)
    _dab(page, row, column, hollow=hollow)
    stem = column + (0.55 if up else -0.55) * SPACING
    if up:
        start, end = row - gap * SPACING, row - (gap + 3) * SPACING
    else:
        start, end = row + gap * SPACING, row + (gap + 3) * SPACING
    _stroke(page, (start, stem), (end, stem))
    if flag:
        bend = end + (0.9 if up else -0.9) * SPACING
        _stroke(page, (end, stem), (bend, stem + 0.7 * SPACING))
        _stroke(page, (bend, stem + 0.7 * SPACING), (bend + (0.6 if up else -0.6) * SPACING,
                                                     stem + 0.5 * SPACING))
        # the pen pools ink where the flag leaves the stem
        tip = int(end)
        page[min(tip, tip + (6 if up else -6)):max(tip, tip + (6 if up else -6)),
             int(stem):int(stem) + 6] = INK


@pytest.fixture(scope="module")
def drawn() -> tuple[np.ndarray, Staff]:
    page, staff = _page()
    _note(page, staff, 6, 120, up=True, flag=True)          # G4, eighth, stem up
    _note(page, staff, 3, 260, up=False, flag=True)         # C5, eighth, stem down
    _note(page, staff, 5, 420, up=True, hollow=True)        # A4, half note
    # a quarter rest of three strokes, and a half rest as a thick dash
    _stroke(page, (staff.row(1), 560), (staff.row(3), 580))
    _stroke(page, (staff.row(3), 580), (staff.row(5), 562))
    _stroke(page, (staff.row(5), 562), (staff.row(7), 582))
    page[int(staff.row(4)) - 4:int(staff.row(4)) + 4, 680:705] = INK
    _note(page, staff, 8, 800, up=True, gap=2.0)            # E4, stem far from the head
    return page, staff


def test_the_pen_is_measured_from_its_upright_strokes(drawn) -> None:
    page, staff = drawn
    assert pen_width(page < 128, staff.spacing) == pytest.approx(PEN, abs=1.5)


def test_every_head_is_found_at_its_step_with_its_stem(drawn) -> None:
    page, staff = drawn
    found = candidates(page, staff)
    heads = [(round(candidate.column / 10) * 10, candidate.step, candidate.stem)
             for candidate in found if candidate.stem]
    assert [(step, stem) for _, step, stem in heads] == \
        [(6, "up"), (3, "down"), (5, "up"), (8, "up")]


def test_flags_rests_and_dashes_are_not_heads(drawn) -> None:
    page, staff = drawn
    columns = [candidate.column for candidate in candidates(page, staff)]
    assert not [column for column in columns if 540 <= column <= 720], "a rest read as a head"
    assert len(columns) == 4, columns


def test_a_hollow_head_says_so(drawn) -> None:
    page, staff = drawn
    (half,) = [candidate for candidate in candidates(page, staff)
               if abs(candidate.column - 420) < SPACING]
    assert half.hollow
    assert [candidate.hollow for candidate in candidates(page, staff)].count(True) == 1


def test_the_tool_lists_the_candidates_on_a_page(drawn, settings) -> None:
    from src.tools import omr_available, setup_omr_tools

    ready, reason = omr_available()
    if not ready:
        pytest.skip(f"page measurement unavailable: {reason}")

    class Registry:
        def __init__(self) -> None:
            self.tools: dict = {}

        def tool(self, *args, **kwargs):
            def decorator(func):
                self.tools[func.__name__] = func
                return func
            return decorator

    page, _ = drawn
    tall = np.full((1200, page.shape[1]), 255, dtype=np.uint8)
    tall[400:700] = page
    path = settings.workspace_dir / "pages" / "handwritten.pgm"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"P5\n%d %d\n255\n" % (tall.shape[1], tall.shape[0]) + tall.tobytes())
    registry = Registry()
    setup_omr_tools(registry, settings)
    result = registry.tools["read_score_staff"](
        source=str(path), page=1, staff_index=0, clef="treble", from_x=0.0, to_x=1.0,
        read_dpi=300, include_grace=False, handwritten=True)
    stemmed = [(head["pitch"], head["stem"]) for head in result["handwritten_candidates"]
               if head["stem"]]
    assert stemmed == [("G4", "up"), ("C5", "down"), ("A4", "up"), ("E4", "up")]
    rendered = registry.tools["render_score_staff"](
        source=str(path), page=1, staff_index=0, clef="treble", from_x=0.0, to_x=1.0,
        render_dpi=300, handwritten=True)
    assert rendered["labelled_onsets"] == 4


@pytest.mark.parametrize("steps", [(6, 4), (5, 3), (8, 4, 2)])
@pytest.mark.parametrize("up", [True, False])
def test_every_head_of_a_chord_on_one_stem_is_kept(steps, up) -> None:
    """A stem keeps the heads at one end; only what pools at the other end is
    a flag. A chord whose stem stops short of its heads keeps every head."""
    page, staff = _page()
    for step in steps:
        _dab(page, staff.row(step), 400)
    stem = 400 + (0.55 if up else -0.55) * SPACING
    low, high = max(steps), min(steps)
    if up:
        _stroke(page, (staff.row(low) - 1.0 * SPACING, stem), (staff.row(high) - 3 * SPACING, stem))
    else:
        _stroke(page, (staff.row(high) + 1.0 * SPACING, stem), (staff.row(low) + 3 * SPACING, stem))
    found = sorted(candidate.step for candidate in candidates(page, staff))
    assert found == sorted(steps)


def test_a_flag_at_the_stems_free_end_is_reported(drawn) -> None:
    """Two eighths with their flags, then a half note and a quarter with none."""
    page, staff = drawn
    flags = [candidate.flag for candidate in candidates(page, staff) if candidate.stem]
    assert flags == [True, True, False, False]


# -- ledger strokes drawn by hand ---------------------------------------------------
def _tall_page() -> tuple[np.ndarray, Staff]:
    """A staff with room for four ledger lines above and below."""
    page = np.full((420, 600), 255, dtype=np.uint8)
    top = 160.0
    for index in range(5):
        row = int(round(top + index * SPACING))
        page[row - 1:row + 2, 10:590] = INK
    return page, Staff(top=top, spacing=SPACING)


def _ledgered(page: np.ndarray, column: float, strokes: list[float], head: float, *,
              up: bool) -> None:
    """A copyist's ledger note: strokes at ``strokes`` (rows), the head at ``head``."""
    for row in strokes:
        _stroke(page, (row, column - 0.95 * SPACING), (row, column + 0.95 * SPACING))
    _dab(page, head, column)
    stem = column + (0.55 if up else -0.55) * SPACING
    end = head + (-3.2 if up else 3.2) * SPACING
    _stroke(page, (head + (-0.3 if up else 0.3) * SPACING, stem), (end, stem))


def test_a_head_above_the_staff_is_read_by_its_ledger_strokes() -> None:
    """Three strokes packed close and low with the head through the last: E6,
    where the head's centre measures D6."""
    page, staff = _tall_page()
    top = staff.top
    strokes = [top - 0.85 * SPACING, top - 1.6 * SPACING, top - 2.35 * SPACING]
    _ledgered(page, 300, strokes, strokes[-1], up=True)
    (head,) = candidates(page, staff)
    assert head.ledgers == 3
    assert head.counted == head.step == -6
    assert head.measured == -5


def test_a_head_resting_on_its_last_stroke_is_in_the_space_beyond() -> None:
    """Two strokes with the head sitting on the second: D6, measured as C6."""
    page, staff = _tall_page()
    top = staff.top
    strokes = [top - 0.85 * SPACING, top - 1.55 * SPACING]
    _ledgered(page, 300, strokes, strokes[-1] - 0.55 * SPACING, up=True)
    (head,) = candidates(page, staff)
    assert (head.ledgers, head.step) == (2, -5)
    assert head.measured == -4


def test_a_head_below_the_staff_counts_downwards() -> None:
    """One stroke through the head under a treble staff: C4."""
    page, staff = _tall_page()
    bottom = staff.top + 4 * SPACING
    row = bottom + 0.9 * SPACING
    _ledgered(page, 300, [row], row, up=True)
    (head,) = candidates(page, staff)
    assert (head.ledgers, head.step) == (1, 10)


def test_no_stroke_is_the_space_next_to_the_staff_and_a_staff_note_has_no_count() -> None:
    page, staff = _tall_page()
    _ledgered(page, 200, [], staff.top - 0.5 * SPACING, up=False)   # G5
    _note(page, staff, 3, 420, up=True)                              # C5, on the staff
    above, inside = candidates(page, staff)
    assert (above.ledgers, above.step) == (0, -1)
    assert inside.ledgers is None and inside.step == 3


def _accidental(page: np.ndarray, staff: Staff, step: int, column: float, *,
                natural: bool = False) -> None:
    """A sharp as a pen writes it - two uprights crossed by two thick rising
    bars - or a natural, whose left upright runs up and right one down."""
    row, gap = staff.row(step), 0.55 * SPACING
    for left, (up, down) in ((True, (1.55, 0.3 if natural else 1.25)),
                             (False, (0.3 if natural else 1.55, 1.25))):
        x = column + (0 if left else gap)
        _stroke(page, (row - up * SPACING, x), (row + down * SPACING, x))
    for dy in (-0.25, 0.25):
        r = row + dy * SPACING
        _stroke(page, (r + 0.12 * SPACING, column - 0.25 * SPACING),
                (r - 0.12 * SPACING, column + gap + 0.25 * SPACING), width=1.3 * PEN)


@pytest.mark.parametrize("natural", [False, True])
def test_the_square_an_accidentals_strokes_close_is_not_a_hollow_head(natural) -> None:
    page, staff = _page()
    _accidental(page, staff, 4, 300, natural=natural)
    _note(page, staff, 5, 500, up=True, hollow=True)
    assert [round(candidate.column, -1) for candidate in candidates(page, staff)] == [500]


def test_a_hollow_head_beside_a_bar_line_is_kept() -> None:
    """A bar line runs past a head both ways, as a sharp's upright does, but it
    crosses the whole staff."""
    page, staff = _page()
    _note(page, staff, 5, 500, up=True, hollow=True)
    page[int(staff.top) - 1:int(staff.top + 4 * SPACING) + 2, 475:479] = INK
    [half] = candidates(page, staff)
    assert half.hollow and half.step == 5
