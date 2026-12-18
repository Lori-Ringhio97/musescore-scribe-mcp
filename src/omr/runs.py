"""Run lengths along a raster axis: the primitive every ink test is built on.

Telling one kind of mark from another on a page of music is almost always a
question of how far its ink runs. A staff line runs the width of the system; a
beam runs a few spaces and is thicker; a stem is thin across and long down; a
notehead is about one space each way. So the length of the run through each
pixel, measured in both directions, separates them without any shape matching.
"""

from __future__ import annotations

import numpy as np


def run_lengths(mask: np.ndarray, axis: int) -> np.ndarray:
    """For every set pixel, the length of the run it belongs to along ``axis``.

    Written without a loop over the pixels. The readers run this over whole
    pages at 900 dpi - five million pixels at a time, four times per crop - and
    walking those in Python costs about a second each. For every pixel the last
    clear place before it and the first clear place after it are found by a
    running maximum and minimum, which numpy does in one pass, and the run is
    what lies between them.
    """
    if mask.ndim != 2:
        raise ValueError("run_lengths expects a 2-D mask")
    work = mask if axis == 1 else mask.T
    length = work.shape[1]
    index = np.arange(length, dtype=np.int32)[None, :]
    before = np.maximum.accumulate(np.where(work, -1, index), axis=1)
    after = np.minimum.accumulate(np.where(work, length, index)[:, ::-1],
                                  axis=1)[:, ::-1]
    out = np.where(work, after - before - 1, 0).astype(np.int32)
    return out if axis == 1 else out.T
