"""Repeat signs at a bar line, on drawn staves: dots, and a copyist's wings."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from src.omr import barlines, repeats
from src.omr.binarize import ink_mask
from src.omr.evaluate import Evaluation, repeat_places
from src.omr.staves import Staff
from src.score import reading_risks as rr
from src.score.mscore_file import ScoreFile
from tests.test_reading_risks import bar, note, score

SPACING = 20
TOP = 100
STAFF = Staff(top=TOP, spacing=SPACING)


def blank(width: int = 900) -> np.ndarray:
    page = np.full((300, width), 255, dtype=np.uint8)
    for line in range(5):
        page[TOP + line * SPACING:TOP + line * SPACING + 2, :] = 0
    return page


def stroke(page: np.ndarray, start: tuple[float, float], end: tuple[float, float],
           width: int = 3) -> None:
    """A pen stroke from ``start`` to ``end``, as (row, column)."""
    (r0, c0), (r1, c1) = start, end
    steps = int(max(abs(r1 - r0), abs(c1 - c0))) + 1
    for t in np.linspace(0.0, 1.0, steps):
        row, column = int(round(r0 + t * (r1 - r0))), int(round(c0 + t * (c1 - c0)))
        page[row:row + width, column:column + width] = 0


def bar_line(page: np.ndarray, column: int) -> None:
    page[TOP:TOP + 4 * SPACING + 2, column:column + 3] = 0


def winged(page: np.ndarray, column: int, side: int, *, slant: float = 1.0) -> None:
    """A bar line whose ends bend away from the staff, to the right (``side`` 1)
    or the left (-1): a copyist's repeat with no dots."""
    bar_line(page, column)
    rise = 2.2 * SPACING
    stroke(page, (TOP, column), (TOP - rise, column + side * slant * rise))
    stroke(page, (TOP + 4 * SPACING, column),
           (TOP + 4 * SPACING + rise, column + side * slant * rise))


def dot(page: np.ndarray, row: float, column: float) -> None:
    page[int(row) - 2:int(row) + 3, int(column) - 2:int(column) + 3] = 0


def signs(page: np.ndarray, column: float) -> list[repeats.RepeatSign]:
    dark = ink_mask(page, SPACING)
    return repeats.signs_at(repeats.staff_line_free(dark, STAFF), STAFF, column)


def test_wings_bent_to_the_right_open_a_repeat() -> None:
    page = blank()
    winged(page, 400, 1)
    [sign] = signs(page, 401)
    assert sign.side == "start"
    assert sign.wings == ("top", "bottom")
    assert sign.confidence >= rr.REPEAT_SURE


def test_wings_bent_to_the_left_close_one() -> None:
    page = blank()
    winged(page, 400, -1, slant=0.5)
    [sign] = signs(page, 401)
    assert sign.side == "end" and sign.wings == ("top", "bottom")


def test_a_winged_line_is_graded_down_by_the_finder_and_forgiven() -> None:
    """The wings rise beside the line's ends, where a stem has its head: the
    finder takes the line for a stem, and only the wings say otherwise."""
    page = blank()
    winged(page, 400, 1)
    [line] = barlines.find(page, STAFF)
    assert line.grade < barlines.ACCEPT
    assert repeats.bar_like(line)
    [sign] = repeats.find_signs(repeats.staff_line_free(ink_mask(page, SPACING), STAFF),
                                STAFF, [line])
    assert sign.side == "start"


def test_two_dots_in_the_middle_spaces_are_a_doubt() -> None:
    """A copyist's dots are too easily a staccato or a digit's end to be sure of."""
    page = blank()
    bar_line(page, 400)
    dot(page, TOP + 1.5 * SPACING, 386)
    dot(page, TOP + 2.5 * SPACING, 386)
    [sign] = signs(page, 401)
    assert sign.side == "end" and sign.dots == 2 and not sign.wings
    assert repeats.CONFIDENCE["one_wing"] < sign.confidence < rr.REPEAT_SURE


def test_short_wings_are_a_doubt() -> None:
    """The end of a slur or a ring round a sign follows a ray for a space or so."""
    page = blank()
    bar_line(page, 400)
    rise = 1.2 * SPACING
    stroke(page, (TOP, 400), (TOP - rise, 400 + rise))
    stroke(page, (TOP + 4 * SPACING, 400), (TOP + 4 * SPACING + rise, 400 + rise))
    [sign] = signs(page, 401)
    assert sign.wings == ("top", "bottom") and sign.confidence < rr.REPEAT_SURE


def test_a_plain_bar_line_and_a_stem_carried_past_the_staff_are_not_repeats() -> None:
    page = blank()
    bar_line(page, 300)
    page[TOP - 2 * SPACING:TOP + 4 * SPACING + 2, 600:603] = 0      # runs on upright
    assert signs(page, 301) == []
    assert signs(page, 601) == []


def test_a_sharp_after_a_bar_line_is_not_a_repeat() -> None:
    """Two upright strokes reaching past the staff, as tall as a double bar,
    and two short rising crossbars."""
    page = blank()
    bar_line(page, 400)
    for column, lift in ((410, 0), (418, 8)):
        page[TOP - 15 - lift:TOP + 4 * SPACING + 15 - lift, column:column + 2] = 0
    for row in (TOP + 1.5 * SPACING, TOP + 2.5 * SPACING):
        stroke(page, (row + 3, 408), (row - 3, 426), width=2)
    assert [s for s in signs(page, 401) if s.confidence >= rr.REPEAT_SURE] == []


def test_one_bent_end_is_reported_as_such_and_not_as_a_repeat(tmp_path: Path) -> None:
    """A lone wing stood at a real repeat about one time in thirteen on corrected
    parts: the page reader lists it as a bent end, and a sure repeat as a repeat."""
    from src.omr.raster import PageSource
    from src.omr.reader import PageReader

    page = np.full((400, 1200), 255, dtype=np.uint8)
    for line in range(5):
        page[TOP + line * SPACING:TOP + line * SPACING + 2, 60:1140] = 0
    for column in (300, 900, 1137):
        bar_line(page, column)
    winged(page, 600, 1)                                        # a copyist's repeat
    stroke(page, (TOP + 4 * SPACING, 900),                      # the pen's tail
           (TOP + 4 * SPACING + 1.3 * SPACING, 900 + 0.6 * SPACING))
    path = tmp_path / "staff.pgm"
    path.write_bytes(b"P5\n%d %d\n255\n" % (page.shape[1], page.shape[0]) + page.tobytes())
    reader = PageReader(PageSource(path, cache_dir=tmp_path), 1, probe_dpi=300, read_dpi=300)
    lines = {round(line["x"] * 1200): line for line in reader.bar_lines(0)}
    sure = next(line for x, line in lines.items() if abs(x - 601) < 4)
    tail = next(line for x, line in lines.items() if abs(x - 901) < 4)
    assert sure["repeat"][0]["side"] == "start" and "bent_end" not in sure
    assert "repeat" not in tail and tail["bent_end"] == [{"side": "start", "end": "bottom"}]
    assert all(sign["confidence"] >= repeats.REPORTED
               for sign in reader.repeat_signs(0, least=repeats.REPORTED))


def test_an_opening_repeat_is_not_looked_for_at_the_end_of_the_staff() -> None:
    page = blank()
    winged(page, 880, 1)
    dark = ink_mask(page, SPACING)
    found = barlines.find(page, STAFF, dark=dark)
    free = repeats.staff_line_free(dark, STAFF)
    assert repeats.find_signs(free, STAFF, found, end=barlines.staff_end(dark, STAFF)) == []


# -- placing a sign at a bar of the file ---------------------------------------------
def evaluation(labels: list[tuple[int, int, int | None]]) -> Evaluation:
    result = Evaluation()
    result.labels = labels
    return result


def test_a_sign_on_a_staff_with_no_aligned_note_is_placed_by_its_neighbours() -> None:
    """Staff 0 holds bars 1-4, staff 1 bars 5-8 (all rests, nothing aligned),
    and the sign opens bar 7 there."""
    notes = [{"bar": b} for b in (1, 2, 3, 4)]
    heads = [[{"x": 0.1}, {"x": 0.3}, {"x": 0.5}, {"x": 0.7}], []]
    lines = {(1, 0): [0.2, 0.4, 0.6, 0.95], (1, 1): [0.2, 0.4, 0.6, 0.95]}
    signs_seen = {(1, 1): [{"x": 0.4, "side": "start", "confidence": 0.9,
                            "wings": ["top", "bottom"], "dots": 0}]}
    [placed] = repeat_places(evaluation([(0, h, h) for h in range(4)]), notes, heads,
                             [(1, 0), (1, 1)], signs_seen, lines)
    assert placed["bar"] == 7 and "rough" not in placed


def test_a_sign_after_a_multi_bar_rest_is_placed_by_the_notes_after_it() -> None:
    """Bars 1-4, then one bar of the page holding the rest of bars 5-12, then the
    repeat opening bar 13: the notes before the rest count it as one bar."""
    notes = [{"bar": b} for b in (1, 2, 3, 4, 13, 14, 15)]
    heads = [[{"x": 0.07}, {"x": 0.22}, {"x": 0.37}, {"x": 0.52}, {"x": 0.87}],
             [{"x": 0.1}, {"x": 0.3}]]
    lines = {(1, 0): [0.15, 0.3, 0.45, 0.6, 0.8, 0.95], (1, 1): [0.2, 0.4]}
    signs_seen = {(1, 0): [{"x": 0.8, "side": "start", "confidence": 0.9,
                            "wings": ["top", "bottom"], "dots": 0}]}
    labels = [(0, h, h) for h in range(5)] + [(1, 0, 5), (1, 1, 6)]
    [placed] = repeat_places(evaluation(labels), notes, heads, [(1, 0), (1, 1)],
                             signs_seen, lines)
    assert placed["bar"] == 13 and "rough" not in placed


def test_notes_aligned_to_another_statement_do_not_place_a_sign() -> None:
    """Notes that disagree with each other about the bars between them are
    the music's other statement: the sign is placed by counting bar lines."""
    notes = [{"bar": b} for b in (9, 3, 7, 1)]
    heads = [[{"x": 0.1}, {"x": 0.3}, {"x": 0.5}, {"x": 0.7}]]
    lines = {(1, 0): [0.2, 0.4, 0.6, 0.8, 0.95]}
    signs_seen = {(1, 0): [{"x": 0.6, "side": "end", "confidence": 0.9,
                            "wings": ["top", "bottom"], "dots": 0}]}
    [placed] = repeat_places(evaluation([(0, h, h) for h in range(4)]), notes, heads,
                             [(1, 0)], signs_seen, lines)
    assert placed["rough"] and placed["bar"] == 3


# -- held against the file -----------------------------------------------------------
def placed_sign(bar_number: int, side: str, *, confidence: float = 0.9,
                rough: bool = False) -> dict:
    return {"bar": bar_number, "side": side, "confidence": confidence,
            "wings": ["top", "bottom"], "dots": 0, "page": 1, "staff_index": 0,
            "x": 0.5, **({"rough": True} if rough else {})}


def repeat_score(tmp_path: Path, starts: set[int], ends: set[int]) -> Path:
    bars = []
    for number in range(1, 13):
        head = ("<startRepeat/>" if number in starts else "") + \
               ("<endRepeat>2</endRepeat>" if number in ends else "")
        bars.append(bar(*(note("C5") for _ in range(4)), measure=head))
    return score(tmp_path, bars)


def held(path: Path, placed: list[dict]) -> list[rr.Suspect]:
    with ScoreFile.open(path) as sf:
        return rr.repeat_suspects(sf, sf.staff("1"), placed)


def test_a_repeat_the_page_draws_and_the_file_lacks_is_a_suspect(tmp_path: Path) -> None:
    path = repeat_score(tmp_path, starts=set(), ends={8})
    [found] = held(path, [placed_sign(3, "start"), placed_sign(8, "end")])
    assert (found.bar, found.kinds) == (3, ["repeat_on_page"])
    assert found.measured["side"] == "start"


def test_signs_and_repeats_that_agree_are_not(tmp_path: Path) -> None:
    path = repeat_score(tmp_path, starts={3}, ends={8})
    assert held(path, [placed_sign(4, "start"), placed_sign(8, "end"),
                       placed_sign(6, "end", confidence=0.4)]) == []


def test_a_roughly_placed_sign_is_paired_further_off(tmp_path: Path) -> None:
    path = repeat_score(tmp_path, starts={3}, ends=set())
    assert held(path, [placed_sign(7, "start", rough=True)]) == []
    [found] = held(path, [placed_sign(7, "start")])
    assert found.bar == 7


def test_a_missing_repeat_does_not_take_the_next_ones_partner(tmp_path: Path) -> None:
    """Two openings on the page, the file has the second only: the first is the
    one reported, though it is within reach of the file's repeat as well."""
    path = repeat_score(tmp_path, starts={6}, ends=set())
    [found] = held(path, [placed_sign(4, "start"), placed_sign(6, "start")])
    assert found.bar == 4


def test_a_repeat_of_the_file_with_no_sign_near_it_is_not(tmp_path: Path) -> None:
    """The finder misses faint signs: a repeat it did not see is not a suspect."""
    path = repeat_score(tmp_path, starts=set(), ends={8})
    assert held(path, []) == []
