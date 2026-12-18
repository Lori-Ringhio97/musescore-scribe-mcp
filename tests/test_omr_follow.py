"""A ruler that follows the staff lines a column at a time.

Written for a handwritten part photographed on staff paper: the staff slants
and bows, and the straight page fit is a step out at one end of the system.
"""

from __future__ import annotations

import numpy as np

from src.omr.annotate import STEP_COLOUR, annotate
from src.omr.printed import follow_lines
from src.omr.raster import Raster
from src.omr.reader import StaffCrop
from src.omr.staves import Staff

SPACING = 20.0
WIDTH = 1200


def slanting_staff(*, rise: float = 30.0, grey: int = 150, notes: bool = True) -> np.ndarray:
    """Five grey lines whose top runs from row 100 down to row 100 + rise."""
    page = np.full((300, WIDTH), 255, dtype=np.uint8)
    for column in range(WIDTH):
        top = 100 + rise * column / WIDTH
        for line in range(5):
            row = int(round(top + line * SPACING))
            page[row:row + 2, column] = grey
    if notes:
        # heads, stems and a beam: what a slice has to see past
        for column in range(150, WIDTH - 100, 160):
            top = 100 + rise * column / WIDTH
            page[int(top + 25):int(top + 37), column:column + 14] = 20
            page[int(top - 30):int(top + 30), column + 13:column + 15] = 20
        page[60:66, 300:700] = 20
    return page


def test_the_lines_are_followed_across_a_slanting_staff() -> None:
    fitted = Staff(top=115.0, spacing=SPACING)       # the page fit: right in the middle only
    followed = follow_lines(slanting_staff(), fitted)
    assert followed is not None and followed.columns >= 10
    assert abs(followed.tops[0] - 100) < 2.5
    assert abs(followed.tops[-1] - 130) < 2.5
    assert abs(float(np.median(followed.spacings)) - SPACING) < 1.0
    # at the right-hand end the lines are followed to within a pixel of where
    # they are drawn (the centre of a two-pixel line), where the fit is more
    # than a step out
    column = WIDTH - 1
    drawn = 100 + 30 * column / WIDTH + 0.5
    assert abs(followed.tops[column] - drawn) < 1.0
    assert (followed.row(2, column) - fitted.row(2)) / (SPACING / 2) > 1.0


def test_grey_staff_paper_is_found_without_a_fixed_threshold() -> None:
    followed = follow_lines(slanting_staff(grey=190), Staff(top=115.0, spacing=SPACING))
    assert followed is not None and followed.columns >= 10


def test_a_page_with_no_staff_is_not_ruled() -> None:
    blank = np.full((300, WIDTH), 255, dtype=np.uint8)
    blank[140:150, 200:260] = 0
    assert follow_lines(blank, Staff(top=115.0, spacing=SPACING)) is None


def test_the_followed_guides_slant_with_the_staff() -> None:
    pixels = slanting_staff(notes=False)
    staff = Staff(top=115.0, spacing=SPACING)
    followed = follow_lines(pixels, staff)
    crop = StaffCrop(raster=Raster(pixels=pixels, dpi=300, origin=(0, 0),
                                   page_pixels=(WIDTH, 300)), staff=staff)
    canvas = annotate(crop, "treble", above=4, below=4, follow=followed)
    # the first ledger position above the staff, at both ends
    for column in (40, WIDTH - 40):
        row = int(round(followed.row(-2, column)))
        assert tuple(canvas[row, column]) == STEP_COLOUR


def bowed_staff(*, amplitude: float = 30.0, climb: float = 50.0) -> np.ndarray:
    """A staff that bows like a photographed page and climbs like a skewed one."""
    page = np.full((400, WIDTH), 255, dtype=np.uint8)
    for column in range(WIDTH):
        top = (150 + amplitude * np.sin(np.pi * column / WIDTH)
               - climb * column / WIDTH)
        for line in range(5):
            row = int(round(top + line * SPACING))
            page[row:row + 2, column] = 60
    return page


def test_a_bowed_staff_is_followed_and_straightened() -> None:
    from src.omr.printed import straighten

    page = bowed_staff()
    followed = follow_lines(page, Staff(top=150.0, spacing=SPACING))
    assert followed is not None
    level, staff = straighten(page, followed)
    # every one of the five lines now lies along one row, the whole width across
    for line in range(5):
        row = int(round(staff.top + line * staff.spacing))
        band = level[row - 1:row + 3]
        assert (band < 128).any(axis=0).mean() > 0.97, line
    # and the space between them is paper, not a smeared line
    middle = int(round(staff.top + 0.5 * staff.spacing))
    assert (level[middle] < 128).mean() < 0.02
