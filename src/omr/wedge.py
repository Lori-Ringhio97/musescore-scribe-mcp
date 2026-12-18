"""Which way a hairpin opens, measured rather than judged.

At the size an orchestral score is printed, a crescendo and a diminuendo are two
thin lines a couple of millimetres apart and the eye reads one for the other
about as often as not - and unlike a wrong pitch or a wrong duration, a hairpin
pointing the wrong way passes every check a score can make on itself. Nothing
downstream will ever complain.

What separates them is not the shape, which is the same shape reversed, but
where the ink is *tall*: a hairpin's two lines diverge towards its open end, so
the vertical distance between the topmost and bottommost ink grows in that
direction. Measuring that across a few columns answers the question in one pass
and gives the numbers that justify the answer, which is what makes it checkable
later.

The same measurement reads a slur or a tie the same way and will call it a
hairpin, so the box handed in has to be a box the client already believes holds
one - below its own staff, between two bar lines. What the numbers guard against
is not "is this a hairpin" but "which way does it point".
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise

import numpy as np

# Ink darker than this counts.
INK = 170
# How much wider the open end has to be than the closed one before the answer is
# given. Below it the two ends are the same within the noise of a scan, which is
# what a bracket, a slur or a piece of a beam looks like.
MARGIN = 1.35


@dataclass(frozen=True)
class Wedge:
    """A hairpin's direction and the spreads that decided it."""

    kind: str
    spreads: tuple[float, ...]
    ratio: float

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "spreads": [round(value, 2) for value in self.spreads],
            "ratio": round(self.ratio, 2),
            "reads": ("the vertical spread of the ink in each column band, "
                      "left to right; a hairpin's spread grows towards its "
                      "open end"),
        }


def spreads(pixels: np.ndarray, *, bands: int = 3, ink: int = INK
            ) -> tuple[float, ...]:
    """The vertical spread of the ink in each of ``bands`` column bands.

    The spread of a band is the distance from its topmost inked row to its
    bottommost, averaged over the columns that have ink at all - not the count
    of inked pixels, which a thicker line or a darker scan would change without
    the hairpin having opened any wider.
    """
    if pixels.ndim != 2:
        raise ValueError("a page band is a two-dimensional array of grey")
    if bands < 2:
        raise ValueError("two bands is the fewest that can show a direction")
    dark = pixels < ink
    width = dark.shape[1]
    if width < bands:
        raise ValueError(f"a band {width} pixels wide cannot be cut into "
                         f"{bands} parts")
    edges = [round(width * n / bands) for n in range(bands + 1)]
    out: list[float] = []
    for start, stop in pairwise(edges):
        column_spread: list[float] = []
        for column in range(start, stop):
            rows = np.flatnonzero(dark[:, column])
            if rows.size:
                column_spread.append(float(rows[-1] - rows[0] + 1))
        out.append(float(np.mean(column_spread)) if column_spread else 0.0)
    return tuple(out)


def direction(pixels: np.ndarray, *, bands: int = 3, ink: int = INK,
              margin: float = MARGIN) -> Wedge:
    """Whether the ink in this band opens to the right, to the left, or neither.

    ``"crescendo"`` opens to the right, ``"diminuendo"`` to the left, and
    ``"unclear"`` is the honest answer when the two ends are within ``margin``
    of each other - which is what the box holds when it holds something that is
    not a hairpin at all.
    """
    measured = spreads(pixels, bands=bands, ink=ink)
    first, last = measured[0], measured[-1]
    if first <= 0.0 and last <= 0.0:
        return Wedge("unclear", measured, 1.0)
    if first <= 0.0:
        return Wedge("crescendo", measured, float("inf"))
    if last <= 0.0:
        return Wedge("diminuendo", measured, float("inf"))
    ratio = last / first
    if ratio >= margin:
        return Wedge("crescendo", measured, ratio)
    if ratio <= 1.0 / margin:
        return Wedge("diminuendo", measured, 1.0 / ratio)
    return Wedge("unclear", measured, max(ratio, 1.0 / ratio))
