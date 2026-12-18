"""A full optical music recogniser, run as a separate program, for a first draft.

The page tools here measure; they do not recognise. For a clean printed scan a
recogniser that does recognise saves a great deal of typing, provided its
result is then checked - which is what the rest of this plugin is for. The one
that suits is **Audiveris**: open source, actively maintained, it reads printed
scores from PDFs and images and writes MusicXML with parts, words and
dynamics. It does not read handwriting (its handbook says so), and it is weaker
on phone photographs, which it does not dewarp.

Audiveris is licensed under the AGPL, so it is never bundled with or imported
into this plugin: the user installs it, and it is run as a separate program,
exactly as MuseScore is.

The other is **copisteria** (KobiMusic's reader; its models are called
copista), Apache-2.0: a symbol detector and a learned evidence model that read
page images into MusicXML. It reads handwritten parts as well as print,
which is what Audiveris cannot do. It needs torch, so it too is run as a separate program, by the Python it is
installed in, through :mod:`src.omr.copista_runner`; its code and weights are
never copied into the plugin.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from ..errors import MuseScoreMCPError

#: Where Audiveris's installers put it, beyond the names on the PATH.
AUDIVERIS_LOCATIONS = {
    "linux": ("/opt/audiveris/bin/Audiveris", "/usr/bin/Audiveris",
              "/opt/Audiveris/bin/Audiveris"),
    "darwin": ("/Applications/Audiveris.app/Contents/MacOS/Audiveris",),
    "win32": (r"C:\Program Files\Audiveris\Audiveris.exe",
              r"C:\Program Files (x86)\Audiveris\Audiveris.exe"),
}
AUDIVERIS_NAMES = ("Audiveris", "audiveris")
FLATPAK_ID = "org.audiveris.audiveris"
#: Seconds ``flatpak info`` may take to say whether Audiveris is installed.
FLATPAK_TIMEOUT = 10


class RecognizerError(MuseScoreMCPError):
    """Raised when the recogniser is missing or fails."""

    code = "RECOGNIZER_ERROR"


def find_audiveris(explicit: str | None = None) -> list[str] | None:
    """The command that runs Audiveris here, or ``None``.

    ``AUDIVERIS_EXECUTABLE`` names it explicitly; otherwise the usual names on
    the PATH, the installers' locations, and a Flatpak install are tried.
    """
    named = explicit or os.environ.get("AUDIVERIS_EXECUTABLE")
    if named:
        path = Path(named).expanduser()
        if path.is_file():
            return [str(path)]
        located = shutil.which(named)
        return [located] if located else None
    for name in AUDIVERIS_NAMES:
        located = shutil.which(name)
        if located:
            return [located]
    platform = "win32" if os.name == "nt" else sys.platform
    for location in AUDIVERIS_LOCATIONS.get(platform, ()):
        if Path(location).is_file():
            return [location]
    flatpak = shutil.which("flatpak")
    if flatpak:
        try:
            listed = subprocess.run([flatpak, "info", FLATPAK_ID], capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", check=False, timeout=FLATPAK_TIMEOUT)
        except subprocess.TimeoutExpired:
            return None             # a Flatpak that does not answer is not one to run
        if listed.returncode == 0:
            return [flatpak, "run", FLATPAK_ID]
    return None


def _movement(path: Path) -> tuple[str, int]:
    """Sort key: Audiveris names movements ``BOOK.mvt1``, ``BOOK.mvt2`` ... ``BOOK.mvt10``."""
    found = re.search(r"\.mvt(\d+)$", path.stem)
    return (path.stem[:found.start()] if found else path.stem,
            int(found.group(1)) if found else 0)


def _sandboxed(command: list[str], source: Path, output: Path) -> list[str]:
    """Let a Flatpak Audiveris see the source and the output folder.

    A Flatpak sees only the folders it is granted, and never the host's
    temporary folder: without this it reads nothing and writes nowhere the
    plugin can look.
    """
    if len(command) >= 3 and command[1] == "run" and command[-1] == FLATPAK_ID:
        return [command[0], "run", "--die-with-parent",
                f"--filesystem={output}", f"--filesystem={source.parent}:ro", FLATPAK_ID]
    return command


def run_audiveris(command: list[str], source: Path, output: Path, *,
                  pages: list[int] | None = None, timeout: float = 900.0
                  ) -> list[Path]:
    """Transcribe ``source`` and export MusicXML into ``output``; the files written.

    Audiveris writes one ``.mxl`` per movement it finds (most scores have one);
    they come back in movement order. If it overruns ``timeout`` the whole
    process group is stopped - the Java process it starts as well.
    """
    output.mkdir(parents=True, exist_ok=True)
    arguments = [*_sandboxed(command, source, output), "-batch", "-transcribe", "-export",
                 "-output", str(output)]
    if pages:
        arguments += ["-sheets", " ".join(str(page) for page in pages)]
    arguments += ["--", str(source)]
    environment = dict(os.environ)
    environment.setdefault("JAVA_TOOL_OPTIONS", "-Djava.awt.headless=true")
    try:
        process = subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8", errors="replace", env=environment,
                                   start_new_session=os.name != "nt")
    except OSError as error:
        raise RecognizerError(f"Audiveris could not be started: {error}") from error
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        _stop(process)
        raise RecognizerError(f"Audiveris did not finish within {timeout:g} seconds") \
            from error
    except BaseException:
        _stop(process)
        raise
    completed = subprocess.CompletedProcess(arguments, process.returncode, stdout, stderr)
    written = sorted((path for pattern in ("*.mxl", "*.musicxml", "*.xml")
                      for path in output.rglob(pattern)), key=_movement)
    if not written:
        tail = (completed.stdout + completed.stderr)[-1500:]
        raise RecognizerError("Audiveris produced no MusicXML"
                              + (f" (exit code {completed.returncode})" if completed.returncode
                                 else "") + (f": {tail}" if tail.strip() else ""))
    return written


# -- copisteria ------------------------------------------------------------------------------
#: copisteria's repository, installed editable: the models live in its models/.
COPISTA_FILES = ("models/evidence-2m.pt", "src/copisteria/pipeline.py")
#: The interpreters of a virtual environment inside it, the usual places.
COPISTA_PYTHONS = (".venv/bin/python", "venv/bin/python",
                   ".venv/Scripts/python.exe", "venv/Scripts/python.exe")


@dataclass(frozen=True)
class CopistaInstall:
    """Where copisteria is: its repository and the Python that runs it."""

    home: Path
    python: Path

    def as_dict(self) -> dict[str, str]:
        return {"home": str(self.home), "python": str(self.python)}


def copista_locations() -> list[Path]:
    """Where an install is looked for when ``COPISTERIA_HOME`` does not say."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return [base / "copisteria", Path.home() / "copisteria"]


def find_copista(home: str | None = None, python: str | None = None) -> CopistaInstall | None:
    """copisteria's install here, or ``None``.

    ``COPISTERIA_HOME`` names the repository (the folder holding ``models/``),
    ``COPISTERIA_PYTHON`` the interpreter it is installed in; without them the
    data folder's ``copisteria`` and ``~/copisteria`` are tried, with a
    ``.venv`` or ``venv`` inside.
    """
    named = home or os.environ.get("COPISTERIA_HOME")
    candidates = [Path(named).expanduser()] if named else copista_locations()
    interpreter = python or os.environ.get("COPISTERIA_PYTHON")
    for candidate in candidates:
        if not all((candidate / name).is_file() for name in COPISTA_FILES):
            continue
        if interpreter:
            chosen = Path(interpreter).expanduser()
            located = chosen if chosen.is_file() else shutil.which(interpreter)
            if located:
                return CopistaInstall(candidate.resolve(), Path(located))
            return None
        for relative in COPISTA_PYTHONS:
            if (candidate / relative).is_file():
                return CopistaInstall(candidate.resolve(), candidate / relative)
    return None


def page_images(source: Path, pages: list[int], folder: Path, *, dpi: int = 300
                ) -> list[Path]:
    """The pages copisteria reads, as images in ``folder``, one per page.

    A PDF is rendered by poppler, which honours a page's rotation (copisteria's
    own PDF reading does not, and reads a scan stored sideways as an empty
    page); an image is copied as it is. An image is one page, so ``pages`` can
    only ask for page 1 of it.
    """
    folder.mkdir(parents=True, exist_ok=True)
    if source.suffix.lower() != ".pdf":
        if any(page != 1 for page in pages):
            raise RecognizerError(f"{source.name} is an image, which is one page: ask for "
                                  "page 1, or for no pages")
        target = folder / f"page-1{source.suffix.lower()}"
        shutil.copyfile(source, target)
        return [target]
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm is None:
        raise RecognizerError("poppler's pdftoppm is needed to read a PDF for copisteria")
    written = []
    for page in pages:
        prefix = folder / f"page-{page}"
        result = subprocess.run([pdftoppm, "-r", str(int(dpi)), "-f", str(page), "-l", str(page),
                                 "-png", "-singlefile", str(source), str(prefix)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        image = prefix.with_suffix(".png")
        if result.returncode or not image.is_file():
            raise RecognizerError(f"page {page} could not be rendered: "
                                  f"{(result.stderr or '').strip()[-300:]}")
        written.append(image)
    return written


def run_copista(install: CopistaInstall, images: list[Path], output: Path, *,
                part: bool = False, detector: str | None = None,
                timeout: float = 1800.0) -> tuple[list[Path], list[str]]:
    """Read ``images`` with copisteria into ``output``; the MusicXML per image, and warnings.

    ``part`` reads every staff as a system of its own (a part). copisteria is
    run from its repository, where it finds its models, by its own Python in
    isolated mode; overrunning ``timeout`` stops it and all it started.
    """
    output.mkdir(parents=True, exist_ok=True)
    runner = Path(__file__).with_name("copista_runner.py")
    arguments = [str(install.python), "-I", "-B", str(runner)]
    if part:
        arguments.append("--part")
    arguments += [*(str(image) for image in images), "--out", str(output)]
    if detector:
        arguments += ["--detector", detector]
    try:
        process = subprocess.Popen(arguments, cwd=install.home, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                   start_new_session=os.name != "nt")
    except OSError as error:
        raise RecognizerError(f"copisteria could not be started: {error}") from error
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        _stop(process)
        raise RecognizerError(f"copisteria did not finish within {timeout:g} seconds") \
            from error
    except BaseException:
        _stop(process)
        raise
    warnings = [line for line in stderr.splitlines() if '"warning"' in line]
    written = [output / f"{image.stem}.musicxml" for image in images]
    missing = [path.name for path in written if not path.is_file()]
    if process.returncode or missing:
        tail = (stdout + stderr)[-1500:]
        raise RecognizerError("copisteria produced no MusicXML for "
                              + (", ".join(missing) or "the pages")
                              + (f" (exit code {process.returncode})" if process.returncode
                                 else "") + (f": {tail}" if tail.strip() else ""))
    return written, warnings


def join_pages(scores: list, *, document_id: str):
    """One score from the scores of consecutive pages: each page's bars after the last's.

    copisteria writes a page at a time. The pages of one piece become one
    document, every page starting a new page; the bars are numbered again from
    1. Pages whose part counts differ are not the same piece read the same way
    and are refused.
    """
    if not scores:
        raise RecognizerError("there are no pages to join")
    counts = {len(score.parts) for score in scores}
    if len(counts) != 1:
        raise RecognizerError("the pages were read with different numbers of parts "
                              f"({sorted(counts)}); read them one at a time")
    first = scores[0]
    parts = []
    for index, part in enumerate(first.parts):
        measures: list = []
        for page, score in enumerate(scores):
            for position, measure in enumerate(score.parts[index].measures):
                measures.append(measure.model_copy(update={
                    "number": len(measures) + 1, "stable_id": None, "display_number": None,
                    "logical_number": None,
                    "print_new_page": (page > 0 and position == 0) or measure.print_new_page}))
        parts.append(part.model_copy(update={"measures": measures}))
    return first.model_copy(update={"document_id": document_id, "parts": parts})


def compare_page_bars(drafted: int, measured: list[int]) -> dict:
    """One page of a part as the draft has it against the bars counted on the page.

    copisteria does not say where its systems break, so a page is compared as a
    whole: the bars it read against the bars closed by the lines on every staff
    of the page, top to bottom.
    """
    found = sum(measured)
    return {"agrees": drafted == found, "bars_in_draft": drafted, "bars_on_page": found,
            "staves_on_page": len(measured)}


# -- checking the draft against the page ----------------------------------------------------
def printed_bars(score) -> list[list[int]]:
    """The bars the score prints, per page and per system, from its layout breaks.

    A recogniser writes where each system and page began; a multi-bar rest is
    one printed bar however many it stands for. The first part decides, since
    every part of a system breaks at the same bar.
    """
    pages: list[list[int]] = []
    if not score.parts:
        return pages
    absorbed = 0
    for index, measure in enumerate(score.parts[0].measures):
        if index == 0 or measure.print_new_page:
            pages.append([0])
        elif measure.print_new_system:
            pages[-1].append(0)
        if absorbed:
            absorbed -= 1
            continue
        pages[-1][-1] += 1
        if measure.multiple_rest:
            absorbed = measure.multiple_rest - 1
    return pages


def compare_bar_counts(expected: list[int], measured: list[int], *,
                       staves_per_system: int = 1) -> dict:
    """One page's bars as the draft has them against the bar lines on the page.

    ``expected`` is the bars of each system; ``measured`` the bar lines found
    on each staff of the page, top to bottom. A part has one staff per system
    and closes each bar with one line. A score with several staves per system
    also opens every system with a line, so one extra there is agreement.
    """
    if staves_per_system < 1 or len(measured) != len(expected) * staves_per_system:
        return {"agrees": False, "systems_in_draft": len(expected),
                "staves_on_page": len(measured),
                "note": "the page does not hold the systems the draft has; a system "
                        "was missed or invented, or a staff was not found"}
    systems = []
    for number, bars in enumerate(expected, 1):
        lines = measured[(number - 1) * staves_per_system:number * staves_per_system]
        found = max(lines)
        opening = 1 if staves_per_system > 1 else 0
        systems.append({"system": number, "bars_in_draft": bars,
                        "bar_lines_on_page": found,
                        "agrees": found in (bars, bars + opening)})
    return {"agrees": all(system["agrees"] for system in systems), "systems": systems}


def _stop(process: subprocess.Popen) -> None:
    """Stop a recogniser and everything it started."""
    try:
        if os.name != "nt":
            os.killpg(process.pid, signal.SIGKILL)
        else:  # pragma: no cover - platform specific
            process.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        process.communicate(timeout=10)
    except Exception:
        pass
