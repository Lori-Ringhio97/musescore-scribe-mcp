"""Draw a ruled, labelled crop of a staff for a reader to check against.

This is the artefact that makes a reading verifiable. Counting ledger lines by
eye is where pitch errors come from - a piccolo sits four ledger lines above its
staff - so the crop is ruled at every diatonic step with the pitch name written
at the left edge, and the heads the reader found are named where they sit.
Matching a notehead to a labelled guide is a judgement that is hard to get
wrong; counting lines is not.

The PNG is written without an imaging library: a page of music is a handful of
colours and zlib is in the standard library.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

from .pitch import position_pitch
from .printed import Followed
from .reader import Onset, StaffCrop

# A 5x7 pixel font, enough for note names, octave digits and a sharp or flat.
GLYPHS: dict[str, tuple[str, ...]] = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01110", "10001", "10000", "10111", "10001", "10001", "01110"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11111", "00010", "00100", "01110", "00001", "10001", "01110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
    "#": ("01010", "01010", "11111", "01010", "11111", "01010", "01010"),
    "-": ("00000", "00000", "00000", "01110", "00000", "00000", "00000"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    " ": ("00000",) * 7,
}

LINE_COLOUR = (0, 150, 255)      # one of the five printed lines
STEP_COLOUR = (255, 120, 120)    # a ledger-line position, above or below
SPACE_COLOUR = (200, 240, 200)   # a space
LABEL_COLOUR = (210, 0, 0)
BAR_COLOUR = (255, 60, 60)


def draw_text(canvas: np.ndarray, text: str, x: int, y: int,
              colour: tuple[int, int, int], *, scale: int = 2) -> None:
    for index, char in enumerate(text.upper()):
        glyph = GLYPHS.get(char, GLYPHS[" "])
        for row, bits in enumerate(glyph):
            for column, bit in enumerate(bits):
                if bit != "1":
                    continue
                x0 = x + (index * 6 + column) * scale
                y0 = y + row * scale
                if (0 <= y0 < canvas.shape[0] - scale
                        and 0 <= x0 < canvas.shape[1] - scale):
                    canvas[y0 : y0 + scale, x0 : x0 + scale] = colour


def write_png(path: Path | str, rgb: np.ndarray) -> Path:
    """Write an ``(h, w, 3)`` uint8 array as a PNG."""
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("write_png expects an (h, w, 3) array")
    height, width = rgb.shape[:2]
    raw = b"".join(b"\x00" + rgb[row].astype(np.uint8).tobytes()
                   for row in range(height))

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))

    header = struct.pack(">2I5B", width, height, 8, 2, 0, 0, 0)
    data = (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))
    target = Path(path)
    target.write_bytes(data)
    return target


def _rule_followed(canvas: np.ndarray, follow: Followed, clef: str, above: int,
                   below: int, label_every: int) -> None:
    height, width = canvas.shape[:2]
    columns = np.arange(width)
    every = max(200, int(12 * float(np.median(follow.spacings))))
    for step in range(-above, below + 1):
        rows = np.round(follow.tops + step * follow.spacings / 2).astype(int)
        inside = 0 <= step <= 8 and step % 2 == 0
        colour = (LINE_COLOUR if inside
                  else STEP_COLOUR if step % 2 == 0 else SPACE_COLOUR)
        keep = (rows >= 0) & (rows < height)
        if not inside:   # the printed lines are there already; do not cover them
            canvas[rows[keep], columns[keep]] = np.minimum(
                canvas[rows[keep], columns[keep]], np.array(colour))
        if step % label_every == 0:
            for column in range(0, width, every):
                row = int(rows[column])
                if 0 <= row < height:
                    draw_text(canvas, position_pitch(step, clef), column + 2,
                              max(0, row - 7), colour, scale=2)


def annotate(crop: StaffCrop, clef: str, *, above: int = 12, below: int = 12,
             onsets: list[Onset] | None = None,
             bars: dict[int, tuple[float, float]] | None = None,
             label_every: int = 2, follow: Followed | None = None) -> np.ndarray:
    """Rule the crop at every step, name the steps, and mark what was read.

    With ``follow`` the guides run through the lines printed in each column
    (:func:`~src.omr.printed.follow_lines`) instead of straight across, and the
    names are repeated along the staff so that every head has one near it.
    """
    grey = crop.raster.pixels
    canvas = np.repeat(grey[:, :, None], 3, axis=2).astype(np.uint8)
    height, width = grey.shape
    if follow is not None:
        _rule_followed(canvas, follow, clef, above, below, label_every)
    for step in ([] if follow is not None else range(-above, below + 1)):
        row = int(round(crop.staff.row(step)))
        if not 0 <= row < height:
            continue
        inside = 0 <= step <= 8 and step % 2 == 0
        colour = (LINE_COLOUR if inside
                  else STEP_COLOUR if step % 2 == 0 else SPACE_COLOUR)
        canvas[row] = np.minimum(canvas[row], np.array(colour))
        if step % label_every == 0:
            draw_text(canvas, position_pitch(step, clef), 2, max(0, row - 7),
                      colour, scale=2)
    for bar, (starts, _ends) in (bars or {}).items():
        column = int(round(crop.raster.x_column(starts)))
        if 0 <= column < width:
            canvas[:, column] = np.minimum(canvas[:, column],
                                           np.array(BAR_COLOUR))
            draw_text(canvas, str(bar), min(column + 6, width - 40), 2,
                      BAR_COLOUR, scale=3)
    for onset in onsets or []:
        column = int(round(crop.raster.x_column(onset.x)))
        for step, name in zip(onset.steps, onset.pitches, strict=False):
            row = int(round(follow.row(step, column) if follow is not None
                            else crop.staff.row(step)))
            draw_text(canvas, name, max(0, column - 4),
                      max(0, row - int(1.4 * crop.staff.spacing)),
                      LABEL_COLOUR, scale=2)
    return canvas
