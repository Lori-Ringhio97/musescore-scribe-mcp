"""Which pixels are ink, decided by their neighbourhood rather than one number.

A fixed threshold suits an engraved scan with black ink on white paper. A page
photographed under room light is grey, and lighter at one edge than the other;
pen ink on printed staff paper is greyer still. One number then either loses
the light ink or takes the shadow for ink. The answer used by document readers
for decades is to compare each pixel with the mean and spread of the pixels
around it, which costs two integral images.

Two rules are offered:

* **Sauvola** (Sauvola and Pietikäinen, 2000): ink where the pixel is below
  ``m * (1 + k * (s / r - 1))``. It is the standard for uneven lighting.
* **Mean and spread** (the rule Audiveris documents): ink where the pixel is
  at or below ``0.7 * m + 0.9 * s``. Simpler, and it keeps faint strokes.

Both need a window about two staff spaces wide: wide enough to hold paper as
well as ink, narrow enough for the lighting to be even inside it. A page whose
staff lines are printed very pale can lose them to either rule, so
:func:`ink_mask` also measures one global threshold and lets the caller choose
by what the result is for.

Before any of that, a page can be **levelled** (:func:`flatten`): its paper
brought to one white and its ink stretched against it. A page of handwriting is
often pencil or pale ink on staff paper printed grey, scanned or photographed
with a shadow across it and the next page's ink showing through. Its staff lines
may be only a sixth darker than the paper around them, which a threshold set
for the ink never sees. :func:`faint_ink` and :func:`ridge_ink` are two ways to
keep them, used where finding the staves needs them.

Also here: the page's **scale** from run lengths. The commonest vertical run of
ink is the thickness of a staff line, and the commonest pair of a white run and
the ink run beside it is the distance from one line to the next. Unlike an
autocorrelation of the row profile, this survives a tilted or curved page,
because every column measures its own lines.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


def _window_stats(pixels: np.ndarray, half: int) -> tuple[np.ndarray, np.ndarray]:
    """Mean and standard deviation over a (2*half+1)-pixel square around each pixel."""
    data = pixels.astype(np.float64)
    height, width = data.shape
    padded = np.pad(data, half + 1, mode="edge")
    total = padded.cumsum(axis=0).cumsum(axis=1)
    squares = (padded * padded).cumsum(axis=0).cumsum(axis=1)
    size = 2 * half + 1

    def window(table: np.ndarray) -> np.ndarray:
        # four shifted views of one table: no index arrays, no copies of it
        return (table[size:size + height, size:size + width]
                - table[:height, size:size + width]
                - table[size:size + height, :width]
                + table[:height, :width])

    count = float(size * size)
    mean = window(total) / count
    spread = np.sqrt(np.maximum(window(squares) / count - mean * mean, 0.0))
    return mean, spread


def otsu(pixels: np.ndarray) -> int:
    """The single threshold that best separates the two populations of grey."""
    histogram = np.bincount(pixels.astype(np.uint8).ravel(), minlength=256).astype(float)
    total = histogram.sum()
    if total == 0:
        return 128
    levels = np.arange(256, dtype=float)
    weight = np.cumsum(histogram)
    mean = np.cumsum(histogram * levels)
    overall = mean[-1]
    between = (overall * weight - mean * total) ** 2 / np.maximum(weight * (total - weight), 1)
    return int(np.argmax(between))


def sauvola(pixels: np.ndarray, window: int, *, k: float = 0.2, r: float = 128.0
            ) -> np.ndarray:
    mean, spread = _window_stats(pixels, max(1, window // 2))
    return pixels < mean * (1.0 + k * (spread / r - 1.0))


def mean_and_spread(pixels: np.ndarray, window: int, *, a: float = 0.7, b: float = 0.9
                    ) -> np.ndarray:
    mean, spread = _window_stats(pixels, max(1, window // 2))
    return pixels <= a * mean + b * spread


def ink_mask(pixels: np.ndarray, spacing: float | None = None, *,
             method: str = "sauvola") -> np.ndarray:
    """The ink of a page or a crop, decided locally.

    ``spacing`` sets the window (two spaces); without it the window is a
    fiftieth of the crop's height, at least 15 pixels. ``method`` is
    ``"sauvola"``, ``"mean"`` (mean and spread) or ``"global"`` (Otsu).
    """
    if method == "global":
        return pixels < otsu(pixels)
    window = int(round(2 * spacing)) if spacing else max(15, pixels.shape[0] // 50)
    window += 1 - window % 2
    if method == "mean":
        return mean_and_spread(pixels, window)
    if method == "sauvola":
        # Paper alone has almost no spread, and Sauvola then rules on noise:
        # require the pixel to be darker than the paper by a margin as well.
        return sauvola(pixels, window) & (pixels < otsu(pixels) + 40)
    raise ValueError(f"unknown method {method!r}; use sauvola, mean or global")


def paper_level(pixels: np.ndarray, *, block: int | None = None,
                quantile: float = 90.0) -> np.ndarray:
    """The grey of the paper under every pixel: the page with its ink taken away.

    The page is cut into blocks ``block`` pixels square (a fortieth of its
    shorter side by default, several staff spaces), and each block's paper is
    the grey that ``quantile`` per cent of its pixels are darker than - in a
    block that is mostly paper, the paper, however much ink crosses it. The
    blocks are smoothed with their neighbours and spread back over the pixels
    bilinearly, so a shadow or a yellowed edge becomes a gentle slope rather
    than steps.
    """
    data = np.asarray(pixels, dtype=np.float32)
    height, width = data.shape
    block = int(block or max(16, round(min(height, width) / 40)))
    rows, cols = max(1, -(-height // block)), max(1, -(-width // block))
    padded = np.pad(data, ((0, rows * block - height), (0, cols * block - width)),
                    mode="edge")
    tiles = padded.reshape(rows, block, cols, block).transpose(0, 2, 1, 3)
    grid = np.percentile(tiles.reshape(rows, cols, block * block), quantile,
                         axis=2).astype(np.float32)
    framed = np.pad(grid, 1, mode="edge")
    grid = np.add.reduce(
        [framed[a:a + rows, b:b + cols] for a in range(3) for b in range(3)]) / 9.0
    # each pixel between the centres of the four blocks around it
    y = np.clip((np.arange(height) + 0.5) / block - 0.5, 0, rows - 1)
    x = np.clip((np.arange(width) + 0.5) / block - 0.5, 0, cols - 1)
    y0, x0 = y.astype(int), x.astype(int)
    y1, x1 = np.minimum(y0 + 1, rows - 1), np.minimum(x0 + 1, cols - 1)
    wy = (y - y0).astype(np.float32)[:, None]
    wx = (x - x0).astype(np.float32)[None, :]
    upper = grid[y0][:, x0] * (1 - wx) + grid[y0][:, x1] * wx
    lower = grid[y1][:, x0] * (1 - wx) + grid[y1][:, x1] * wx
    return upper * (1 - wy) + lower * wy


def flatten(pixels: np.ndarray, *, block: int | None = None) -> np.ndarray:
    """The page levelled: every pixel as a share of the paper around it, 0 to 255.

    Dividing by the paper (:func:`paper_level`) takes out uneven light, a
    shadow at the spine and yellowed paper at once, and puts the paper at 255
    everywhere, so "a sixth darker than the paper" means the same thing at
    every corner of the page. A region of the page that holds no paper at all -
    the dark table around a scanned sheet - would come out as paper too, which
    is why the paper is never taken below half the page's typical paper.
    """
    paper = paper_level(pixels, block=block)
    paper = np.maximum(paper, max(1.0, 0.5 * float(np.median(paper))))
    return np.clip(np.asarray(pixels, dtype=np.float32) / paper * 255.0, 0.0, 255.0)


def smooth_rows(pixels: np.ndarray, width: int) -> np.ndarray:
    """Each pixel averaged with its neighbours along the row, ``width`` pixels in all.

    A staff line runs along the row, so averaging along it keeps the line and
    averages the paper's grain, a scan's speckle and a dithered grey away. A
    pale line printed as a dotted grey comes back as a line.
    """
    width = max(1, int(width))
    data = np.asarray(pixels, dtype=np.float32)
    padded = np.pad(data, ((0, 0), (width // 2 + 1, width - width // 2)), mode="edge")
    total = padded.cumsum(axis=1)
    return (total[:, width:width + data.shape[1]] - total[:, :data.shape[1]]) / width


#: :func:`faint_ink` takes a pixel this much darker than its paper for ink.
FAINT = 0.15


def faint_ink(pixels: np.ndarray, *, darker: float = FAINT,
              flat: np.ndarray | None = None) -> np.ndarray:
    """Ink as faint as a pale staff line: anything ``darker`` than the paper around it.

    The page is smoothed along its rows (a two-hundred-and-fiftieth of its
    width) and levelled (:func:`flatten`) first, so the paper is one white and
    the grain is gone; ``flat`` passes a page already treated so. Far too
    generous for reading notes - a shadow's edge or the next page's ink showing
    through passes too - and meant for finding long lines, where those do not
    line up five at a time.
    """
    if flat is None:
        flat = flatten(smooth_rows(pixels, max(3, pixels.shape[1] // 250)))
    return flat < 255.0 * (1.0 - darker)


def ridge_ink(flat: np.ndarray, depth: int, *, spread: float = 4.0,
              least: float = 4.0) -> np.ndarray:
    """Thin horizontal strokes: pixels darker than the paper above *and* below them.

    ``flat`` is a levelled page (:func:`flatten`). Each pixel is compared with
    the lightest pixel up to ``depth`` rows above it and the lightest up to
    ``depth`` rows below; it is a ridge by how much darker it is than the
    lighter of those two. A staff line - however pale - is a ridge along its
    whole length. A notehead, a beam or a block of text taller than twice
    ``depth`` is not, nor is a stem or a bar line, whose ink continues above
    and below. What counts as darker is measured on the page: ``spread`` times
    the typical deviation of the ridge values, which is noise on most of the
    page, and at least ``least`` grey levels.
    """
    data = np.asarray(flat, dtype=np.float32)
    above = data.copy()
    below = data.copy()
    for shift in range(1, max(1, int(depth)) + 1):
        above[shift:] = np.maximum(above[shift:], data[:-shift])
        below[:-shift] = np.maximum(below[:-shift], data[shift:])
    ridge = np.minimum(above, below) - data
    sample = ridge[::3, ::3]
    middle = float(np.median(sample))
    deviation = 1.4826 * float(np.median(np.abs(sample - middle)))
    return ridge >= max(middle + spread * deviation, least)


@dataclass(frozen=True)
class Scale:
    """The page's own unit lengths, in pixels."""

    thickness: float   # a staff line
    spacing: float     # one staff line to the next
    beam: float | None = None   # a beam, where the page has any

    def as_dict(self) -> dict:
        return {"line_thickness": round(self.thickness, 2),
                "spacing": round(self.spacing, 2),
                **({"beam_thickness": round(self.beam, 2)} if self.beam else {})}


def _mode(values: np.ndarray, upper: int) -> tuple[float, np.ndarray]:
    """The commonest value, refined to a fraction by its two neighbours.

    Values above ``upper`` are left out, not clipped to it: clipped, a page whose
    mask lost its staff lines - where most runs are long - piles them all on
    ``upper`` and reports a "spacing" a quarter of the page tall.
    """
    values = np.asarray(values)
    values = values[(values >= 0) & (values <= upper)]
    counts = np.bincount(values, minlength=upper + 1).astype(float)
    counts[0] = 0
    peak = int(np.argmax(counts))
    lo, hi = max(1, peak - 1), min(upper, peak + 1)
    window = counts[lo:hi + 1]
    refined = float((np.arange(lo, hi + 1) * window).sum() / max(window.sum(), 1))
    return refined, counts


def measure_scale(dark: np.ndarray, *, columns: int = 400) -> Scale | None:
    """Line thickness, line spacing and beam thickness from vertical run lengths.

    ``dark`` is an ink mask. ``columns`` evenly spaced columns are measured,
    which is plenty: every column of a staff crosses five lines. ``None`` when
    the mask holds no staff-like evidence at all.
    """
    height, width = dark.shape
    if height < 8 or width < 1:
        return None
    picks = np.unique(np.linspace(0, width - 1, min(columns, width)).astype(int))
    blacks: list[int] = []
    pairs: list[int] = []
    for x in picks:
        column = dark[:, x].astype(np.int8)
        change = np.flatnonzero(np.diff(np.concatenate(([0], column, [0]))))
        if change.size < 4:
            continue
        starts, ends = change[0::2], change[1::2]       # ink runs: [start, end)
        lengths = ends - starts
        blacks.extend(lengths.tolist())
        gaps = starts[1:] - ends[:-1]                    # the white between them
        pairs.extend((gaps + lengths[1:]).tolist())      # a gap and the ink after it
    if len(blacks) < 20 or len(pairs) < 20:
        return None
    upper = max(4, height // 4)
    thickness, black_counts = _mode(np.asarray(blacks), upper)
    spacing, _ = _mode(np.asarray(pairs), upper)
    if spacing <= 2 * thickness:
        return None
    # a second population of ink runs, clearly thicker than a line, is the beams
    beam = None
    start = int(round(thickness * 2.0))
    if start < len(black_counts):
        tail = black_counts[start:int(round(spacing))]
        if tail.size and tail.max() >= 0.05 * black_counts.max():
            beam = float(start + int(np.argmax(tail)))
    return Scale(thickness=thickness, spacing=spacing, beam=beam)
