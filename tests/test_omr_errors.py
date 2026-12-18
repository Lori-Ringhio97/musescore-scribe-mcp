"""What the page readers tell a caller when they cannot do what was asked.

The tools hand an error's message to the client only when it is one of the
plugin's own or a ValueError (``src/tools/common.DELIBERATE``); anything else
reaches the client as a bare "Error executing tool". So a page that is not
there, a staff that is not there or a program that ran too long has to raise
one of those, and the render it made on the way must not be left on disk.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.omr import engraved, raster, recognizers
from src.omr.raster import PageSource, RasterError
from src.tools.common import DELIBERATE


def tiny_pdf(path: Path, pages: int = 1) -> Path:
    """A PDF of ``pages`` blank pages, an inch square, written by hand."""
    kids = " ".join(f"{3 + n} 0 R" for n in range(pages))
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>",
               *["<< /Type /Page /Parent 2 0 R /MediaBox [0 0 72 72] >>"] * pages]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    table = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{table}\n%%EOF\n").encode()
    path.write_bytes(out)
    return path


needs_poppler = pytest.mark.skipif(shutil.which("pdftoppm") is None,
                                   reason="poppler's pdftoppm is not installed")


def test_the_readers_errors_reach_the_client() -> None:
    assert isinstance(RasterError("page 9 is not in the file"), DELIBERATE)
    assert isinstance(engraved.EngravedError("mutool is missing"), DELIBERATE)
    assert isinstance(recognizers.RecognizerError("Audiveris is missing"), DELIBERATE)


@needs_poppler
def test_a_pdf_with_brackets_in_its_name_is_read_and_leaves_no_render_behind(
        tmp_path: Path) -> None:
    source = tiny_pdf(tmp_path / "Concerto [Bb] draft.pdf")
    cache = tmp_path / "cache"
    pages = PageSource(source, cache_dir=cache)
    whole = pages.whole(1, dpi=72)
    assert whole.pixels.shape == (72, 72)
    crop = pages.crop(1, (0.25, 0.25, 0.75, 0.75), dpi=144)
    assert crop.pixels.shape[0] > 0
    # the pixels are in memory; a render left in the workspace only fills its quota
    assert list(cache.iterdir()) == []


@needs_poppler
def test_a_page_that_is_not_in_the_file_says_so(tmp_path: Path) -> None:
    pages = PageSource(tiny_pdf(tmp_path / "part.pdf"), cache_dir=tmp_path / "cache")
    with pytest.raises(RasterError, match="pdftoppm"):
        pages.whole(5, dpi=72)
    assert list((tmp_path / "cache").iterdir()) == []


def test_windows_convert_is_not_taken_for_imagemagick(monkeypatch) -> None:
    """On Windows the convert.exe on the path converts disks, not images."""
    found = {"magick": None, "convert": r"C:\Windows\System32\convert.exe"}
    monkeypatch.setattr(raster.shutil, "which", lambda name: found.get(name))
    monkeypatch.setattr(raster, "os", SimpleNamespace(name="nt"))
    assert raster.imagemagick() is None
    monkeypatch.setattr(raster, "os", SimpleNamespace(name="posix"))
    assert raster.imagemagick() == found["convert"]


def test_mutool_running_too_long_is_one_of_the_plugins_errors(tmp_path, monkeypatch) -> None:
    def too_long(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("mutool", engraved.TRACE_TIMEOUT)

    monkeypatch.setattr(engraved, "available", lambda: True)
    monkeypatch.setattr(engraved.subprocess, "run", too_long)
    with pytest.raises(engraved.EngravedError, match="did not list"):
        engraved.read_drawings(tmp_path / "score.pdf")


def test_an_image_is_one_page(tmp_path: Path) -> None:
    image = tmp_path / "part.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert recognizers.page_images(image, [1], tmp_path / "pages")[0].name == "page-1.png"
    with pytest.raises(recognizers.RecognizerError, match="one page"):
        recognizers.page_images(image, [1, 2], tmp_path / "pages")
