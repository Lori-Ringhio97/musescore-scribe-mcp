"""Turn a page of a PDF, or a page image, into a greyscale array.

Everything else in this package measures ink, so this is the only place that
knows about files, external tools and resolution. Two rules shape it:

* A crop is asked for in *page fractions*, never in pixels. A reader that works
  in fractions can raise the resolution for a doubtful note without recomputing
  anything, and two crops of the same music at different resolutions describe
  the same place.
* The resolution is a parameter and it matters. Below about 300 dpi a staff whose
  lines a dense bar covers stops being found at all; above about 1200 dpi the
  extra pixels buy nothing but time. The readers probe at 300 and read at 900.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..errors import MuseScoreMCPError

RENDER_TIMEOUT = 120
PROBE_DPI = 300
READ_DPI = 900


class RasterError(MuseScoreMCPError):
    """Raised when a page cannot be rendered or read.

    One of the plugin's own errors, so its message - the page that is not in
    the file, the program that is missing - reaches whoever called the tool.
    """

    code = "PAGE_RENDER_ERROR"


def imagemagick() -> str | None:
    """ImageMagick's command here, or ``None``.

    ``magick`` is ImageMagick 7's name everywhere. ``convert`` is ImageMagick
    6's, except on Windows, where the ``convert.exe`` on the path is the
    system's disk-conversion tool and not ImageMagick at all.
    """
    found = shutil.which("magick")
    if found or os.name == "nt":
        return found
    return shutil.which("convert")


@dataclass(frozen=True)
class Raster:
    """A greyscale crop of one page, with enough geometry to place it back.

    ``origin`` and ``page_pixels`` are in the pixels of this raster's own
    resolution, which is what makes the fraction conversions exact rather than
    approximate.
    """

    pixels: np.ndarray
    dpi: float
    origin: tuple[int, int]
    page_pixels: tuple[int, int]

    @property
    def height(self) -> int:
        return int(self.pixels.shape[0])

    @property
    def width(self) -> int:
        return int(self.pixels.shape[1])

    def x_fraction(self, column: float) -> float:
        """Where a column of this crop lies across the page, as a fraction."""
        return (self.origin[0] + column) / self.page_pixels[0]

    def x_column(self, fraction: float) -> float:
        """The column of this crop at a given fraction across the page."""
        return fraction * self.page_pixels[0] - self.origin[0]

    def y_fraction(self, row: float) -> float:
        return (self.origin[1] + row) / self.page_pixels[1]

    def y_row(self, fraction: float) -> float:
        return fraction * self.page_pixels[1] - self.origin[1]


def read_pgm(path: Path) -> np.ndarray:
    """Read a binary PGM (P5) as a 2-D array of 0-255 grey values."""
    data = Path(path).read_bytes()
    if not data.startswith(b"P5"):
        raise RasterError(f"{path} is not a binary PGM (P5)")
    fields: list[int] = []
    index = 2
    while len(fields) < 3:
        while index < len(data) and data[index : index + 1].isspace():
            index += 1
        if data[index : index + 1] == b"#":
            while data[index : index + 1] not in (b"\n", b""):
                index += 1
            continue
        start = index
        while index < len(data) and not data[index : index + 1].isspace():
            index += 1
        fields.append(int(data[start:index]))
    index += 1
    width, height, _maximum = fields
    pixels = np.frombuffer(data, dtype=np.uint8, count=width * height, offset=index)
    return pixels.reshape((height, width))


def available() -> dict[str, bool]:
    """Which external renderers are on the path."""
    return {
        "pdftoppm": shutil.which("pdftoppm") is not None,
        "magick": imagemagick() is not None,
    }


def _run(command: list[str]) -> None:
    try:
        subprocess.run(command, check=True, capture_output=True,
                       timeout=RENDER_TIMEOUT)
    except FileNotFoundError as exc:
        raise RasterError(f"{command[0]} is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise RasterError(f"{command[0]} timed out after {RENDER_TIMEOUT}s") from exc
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.decode("utf-8", "replace").strip() or "no output"
        raise RasterError(f"{command[0]} failed: {message}") from exc


class PageSource:
    """One document, rendered on demand and cached by page and resolution.

    A probe of the whole page is kept for every resolution that asks for one,
    because the staff geometry is measured on the whole page - a crop holds
    beams that look like staff lines and often clips a line under a chord, and a
    staff fitted inside one can anchor a third out with nothing to show for it.
    """

    def __init__(self, path: Path | str, *, cache_dir: Path | str | None = None) -> None:
        self.path = Path(path).expanduser()
        if not self.path.exists():
            raise RasterError(f"{self.path} does not exist")
        self.cache_dir = Path(cache_dir).expanduser() if cache_dir else None
        if self.cache_dir is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._pages: dict[tuple[int, int], Raster] = {}

    @property
    def is_pdf(self) -> bool:
        return self.path.suffix.lower() == ".pdf"

    def page_count(self) -> int:
        """How many pages the source holds: a page image is one."""
        if not self.is_pdf:
            return 1
        pdfinfo = shutil.which("pdfinfo")
        if pdfinfo:
            listed = subprocess.run([pdfinfo, str(self.path)], capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", check=False)
            found = re.search(r"^Pages:\s+(\d+)", listed.stdout, re.MULTILINE)
            if found:
                return int(found.group(1))
        count = 0
        while True:     # no pdfinfo: render page after page until one fails
            try:
                self.whole(count + 1, dpi=36)
            except RasterError:
                return max(1, count)
            count += 1

    def whole(self, page: int = 1, *, dpi: int = PROBE_DPI) -> Raster:
        """The whole page as a greyscale raster, rendered once per resolution."""
        key = (int(page), int(dpi))
        if key not in self._pages:
            self._pages[key] = self._render(page, dpi, None)
        return self._pages[key]

    def crop(self, page: int, box: tuple[float, float, float, float], *,
             dpi: int = READ_DPI) -> Raster:
        """A crop of one page, given as ``(left, top, right, bottom)`` fractions."""
        left, top, right, bottom = box
        if not 0.0 <= left < right <= 1.0 or not 0.0 <= top < bottom <= 1.0:
            raise RasterError(f"box {box} is not inside the page")
        return self._render(page, dpi, box)

    # ------------------------------------------------------------------ render
    def _render(self, page: int, dpi: int, box) -> Raster:
        if self.is_pdf:
            return self._render_pdf(page, dpi, box)
        return self._render_image(page, dpi, box)

    def _page_pixels(self, page: int, dpi: int) -> tuple[int, int]:
        probe = self.whole(page, dpi=dpi) if (page, dpi) in self._pages else None
        if probe is not None:
            return probe.page_pixels
        # Rendering the page once at a low resolution is cheaper than parsing
        # pdfinfo's output and works for image sources too.
        cheap = self.whole(page, dpi=72)
        scale = dpi / 72
        return (int(round(cheap.page_pixels[0] * scale)),
                int(round(cheap.page_pixels[1] * scale)))

    def _render_pdf(self, page: int, dpi: int, box) -> Raster:
        target = self._scratch(f"p{page}-{dpi}" + ("-crop" if box else ""))
        command = ["pdftoppm", "-r", str(int(dpi)), "-gray",
                   "-f", str(int(page)), "-l", str(int(page))]
        origin = (0, 0)
        page_pixels: tuple[int, int]
        if box is None:
            page_pixels = (0, 0)
        else:
            page_pixels = self._page_pixels(page, dpi)
            left, top, right, bottom = box
            x = int(page_pixels[0] * left)
            y = int(page_pixels[1] * top)
            width = max(1, int(page_pixels[0] * (right - left)))
            height = max(1, int(page_pixels[1] * (bottom - top)))
            origin = (x, y)
            command += ["-x", str(x), "-y", str(y),
                        "-W", str(width), "-H", str(height)]
        self._remove(target)
        try:
            _run([*command, str(self.path), str(target)])
            rendered = sorted(target.parent.glob(f"{target.name}-*.pgm"))
            if not rendered:
                raise RasterError(f"pdftoppm produced nothing for page {page}")
            pixels = read_pgm(rendered[0])
        finally:
            # the pixels are in memory now; a render left on disk is only
            # ever disk space, under the workspace's quota
            self._remove(target)
        if box is None:
            page_pixels = (int(pixels.shape[1]), int(pixels.shape[0]))
        return Raster(pixels=pixels, dpi=float(dpi), origin=origin,
                      page_pixels=page_pixels)

    def _render_image(self, page: int, dpi: int, box) -> Raster:
        """A page image, at the file's own resolution whatever ``dpi`` asks for.

        A photograph keeps the camera's pixels: ``dpi`` only labels the raster,
        and the reader takes the scale from the pixels returned
        (:meth:`~src.omr.reader.PageReader._scale_of`).
        """
        if self.path.suffix.lower() in {".pgm", ".pnm"}:
            pixels = read_pgm(self.path)
        else:
            magick = imagemagick()
            if magick is None:
                raise RasterError(
                    f"cannot read {self.path.suffix} without ImageMagick; "
                    "supply a PDF or a binary PGM"
                )
            target = self._scratch(f"image-{dpi}.pgm")
            try:
                _run([magick, str(self.path), "-colorspace", "Gray",
                      "-depth", "8", str(target)])
                pixels = read_pgm(target)
            finally:
                target.unlink(missing_ok=True)
        page_pixels = (int(pixels.shape[1]), int(pixels.shape[0]))
        if box is None:
            return Raster(pixels=pixels, dpi=float(dpi), origin=(0, 0),
                          page_pixels=page_pixels)
        left, top, right, bottom = box
        x = int(page_pixels[0] * left)
        y = int(page_pixels[1] * top)
        window = pixels[y : max(y + 1, int(page_pixels[1] * bottom)),
                        x : max(x + 1, int(page_pixels[0] * right))]
        return Raster(pixels=window, dpi=float(dpi), origin=(x, y),
                      page_pixels=page_pixels)

    def _scratch(self, name: str) -> Path:
        """Where one render is written, for as long as it takes to read it back.

        One name per process and thread: two renders running at once would
        overwrite each other's crop, and the loser would read the winner's page.
        The server runs its page tools in worker threads, so the process alone
        is not enough. The file's name is reduced to letters, digits, ``.``,
        ``_`` and ``-``: the render is found again by a pattern, in which a
        ``[`` or a ``*`` from the source's name would mean something else.
        """
        root = self.cache_dir or Path(tempfile.gettempdir()) / "musescore-omr"
        root.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^A-Za-z0-9_.-]", "_", self.path.stem)
        return root / f"{stem}-{os.getpid()}-{threading.get_ident()}-{name}"

    @staticmethod
    def _remove(target: Path) -> None:
        """Every page pdftoppm wrote under ``target``'s name."""
        for written in target.parent.glob(f"{target.name}-*"):
            written.unlink(missing_ok=True)
