"""MuseScore command-line export and render support.

MuseScore's command line does not always write exactly the file it was given.
For paginated image formats it writes one file per page, named ``stem-1.png``,
``stem-2.png``, and so on, and leaves the requested ``stem.png`` absent. Any
export wrapper that only checks the requested path therefore reports a
successful PNG or SVG export as a failure. This module resolves the actual
outputs and reports every produced file.

"Produced" means written by *this* run. Rendering to the same path twice - the
loop of rendering a page, correcting it and rendering it again - leaves the
first run's files behind: a ``stem.png`` from before MuseScore switched to
``stem-1.png``, or pages 4 and 5 of a longer earlier version. Each candidate is
therefore recorded before MuseScore runs and reported only if it is new or
changed afterwards; files left from before are named separately, never deleted.

MuseScore's MusicXML import also drops how a tuplet is printed - the side its
number is on, its bracket, its number - and the frame round a word or a
rehearsal letter, so a MusicXML file that states any of them is converted to a
``.mscz`` first, given them back (:mod:`.tuplets`, :mod:`.frames`), and
exported from there.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ..config import Settings
from ..errors import MuseScoreExecutableNotFound, MuseScoreExportError
from ..musescore_versions import Versions, launcher
from . import credits, frames, marks, swings, tuplets, typography
from .mscore_file import ScoreFileError

#: MuseScore's own files, which an old version may have written.
MUSESCORE_FILES = frozenset({".mscz", ".mscx", ".mscs"})
MUSICXML_OUTPUTS = frozenset({".musicxml", ".xml", ".mxl"})

#: Formats MuseScore writes one file per page for.
PAGINATED_FORMATS = frozenset({"png", "svg"})
MAX_PAGE_PROBE = 512

#: Formats MuseScore synthesises rather than engraves. They take seconds rather
#: than milliseconds, and ``-b`` sets the bitrate of the first of them.
AUDIO_FORMATS = frozenset({"mp3", "wav", "ogg", "flac"})


def _state(path: Path) -> tuple[int, int, int]:
    """What changes when a file is written: its time, its size, its inode."""
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


class MuseScoreRenderer:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self._discovered: str | None = None

    def versions(self) -> Versions:
        return Versions(self.settings.workspace_dir)

    def find_executable(self) -> str:
        # The newest installed MuseScore, unless one is named. Found once per
        # process: an update while the server runs is picked up on restart.
        # An AppImage that cannot mount itself here is run from an unpacked copy.
        if self.settings.discover_musescore and not self.settings.musescore_executable:
            if self._discovered is None:
                chosen = self.versions().choose()
                self._discovered = launcher(chosen.path) if chosen else ""
            if self._discovered:
                return self._discovered
        candidates: list[str] = []
        if self.settings.musescore_executable:
            candidates.append(self.settings.musescore_executable)
        candidates.extend(self.settings.musescore_candidates)
        checked: list[str] = []
        for candidate in candidates:
            path = Path(candidate).expanduser()
            if path.is_file() and os.access(path, os.X_OK):
                return launcher(str(path))
            located = shutil.which(candidate)
            checked.append(candidate)
            if located:
                return launcher(located)
        raise MuseScoreExecutableNotFound(
            "MuseScore executable was not found. Set MUSESCORE_EXECUTABLE to the "
            "MuseScore command-line binary.",
            details={"checked": checked},
        )

    @staticmethod
    def paginated_outputs(output_path: Path) -> list[Path]:
        """Return ``stem-1.ext``-style page files MuseScore may have written."""
        suffix = output_path.suffix
        pages: list[Path] = []
        for page in range(1, MAX_PAGE_PROBE + 1):
            candidate = output_path.with_name(f"{output_path.stem}-{page}{suffix}")
            if not candidate.exists():
                break
            pages.append(candidate)
        return pages

    def resolve_outputs(self, output_path: Path,
                        before: dict[Path, tuple[int, int, int]] | None = None
                        ) -> list[Path]:
        """Every file the export actually produced, in page order.

        ``before`` is :meth:`file_states` taken before MuseScore ran; a file
        whose state is unchanged since then was not written by this run.
        """
        def written(path: Path) -> bool:
            if not path.exists() or not path.stat().st_size:
                return False
            return before is None or before.get(path) != _state(path)

        if written(output_path):
            return [output_path]
        return [page for page in self.paginated_outputs(output_path) if written(page)]

    def file_states(self, output_path: Path) -> dict[Path, tuple[int, int, int]]:
        """The files an export to ``output_path`` could write, as they are now."""
        candidates = [output_path, *self.paginated_outputs(output_path)]
        return {path: _state(path) for path in candidates if path.exists()}

    def _run(self, arguments: list[str], *, what: str) -> subprocess.CompletedProcess:
        """Run MuseScore headless and hand back the finished process."""
        executable = self.find_executable()
        command = [executable, *arguments]
        environment = dict(os.environ)
        # MuseScore needs a Qt platform plugin even for a headless conversion.
        environment.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=False,
                timeout=self.settings.export_timeout_seconds,
                check=False,
                env=environment,
            )
        except subprocess.TimeoutExpired as exc:
            raise MuseScoreExportError(
                f"MuseScore {what} timed out after "
                f"{self.settings.export_timeout_seconds:g} seconds.",
                details={"command": command},
            ) from exc
        except OSError as exc:
            raise MuseScoreExportError(
                f"Failed to launch MuseScore for {what}.",
                details={"command": command, "error": str(exc)},
            ) from exc

    def _score_parts_sync(self, input_path: Path) -> dict[str, Any]:
        """Ask MuseScore for the score's instrument parts.

        ``--score-parts`` builds one part per instrument - MuseScore's own
        excerpts, carrying the score's style sheet and the part page layout -
        and prints them as JSON on stdout, each part a base64 MuseScore file.
        The startup banner is printed first, so the JSON is found rather than
        assumed to start at byte zero.
        """
        completed = self._run(["--score-parts", str(input_path)], what="part extraction")
        text = completed.stdout.decode("utf-8", "replace")
        start = text.find('{"parts"')
        if completed.returncode != 0 or start < 0:
            raise MuseScoreExportError(
                "MuseScore did not return the score's parts.",
                details={
                    "returncode": completed.returncode,
                    "stderr": completed.stderr.decode("utf-8", "replace")[-4000:],
                    "input_path": str(input_path),
                },
            )
        try:
            data = json.loads(text[start:])
        except json.JSONDecodeError as exc:
            raise MuseScoreExportError(
                "MuseScore returned parts that could not be read as JSON.",
                details={"input_path": str(input_path), "error": str(exc)},
            ) from exc
        return data

    async def score_parts(self, input_path: Path) -> dict[str, Any]:
        return await asyncio.to_thread(self._score_parts_sync, input_path)

    def _export_sync(self, input_path: Path, output_path: Path, *,
                     bitrate: int | None = None) -> dict[str, Any]:
        input_path = Path(input_path)
        if input_path.suffix.lower() == ".mscz" \
                and Path(output_path).suffix.lower() in MUSICXML_OUTPUTS:
            # a file saved at concert pitch exports sounding notes as if written
            with tempfile.TemporaryDirectory(prefix="musescore-written-") as scratch:
                written = Path(scratch) / input_path.name
                try:
                    shown = typography.written_pitch_copy(input_path, written)
                except ScoreFileError:
                    # a file only MuseScore itself can open (an old format, no
                    # style sheet): it is exported as it stands
                    shown = False
                if shown:
                    result = self._convert(written, Path(output_path), bitrate=bitrate)
                    return {**result, "input_path": str(input_path),
                            "concert_pitch_display": "turned off for the export"}
        displays: list[tuplets.TupletDisplay] = []
        boxes: list[frames.TextFrame] = []
        swung: list[swings.Swing] = []
        tempo_words = False
        one_part = False
        if tuplets.is_musicxml(input_path):
            displays = tuplets.read_display(input_path)
            boxes = frames.read_frames(input_path)
            swung = swings.read_swings(input_path)
            tempo_words = marks.tempo_words_in(input_path)
            # A player's part names its instrument once, at the top left; a
            # MusicXML written back out is for reading, and is left as it is.
            one_part = (credits.is_one_part_musicxml(input_path)
                        and Path(output_path).suffix.lower() not in MUSICXML_OUTPUTS)
        if not (displays or boxes or swung or tempo_words or one_part):
            return self._convert(input_path, output_path, bitrate=bitrate)
        # MuseScore's import drops a tuplet's side, bracket and number and a
        # text's frame, misreads a swing, and reads "rit." as staff text: put
        # them back in a .mscz of its own making, and the tempo words as its
        # palette has them, before writing what was asked for.
        with tempfile.TemporaryDirectory(prefix="musescore-restore-") as scratch:
            staged = Path(scratch) / f"{input_path.stem}.mscz"
            self._convert(input_path, staged)
            restored = tuplets.restore(staged, displays)
            framed = frames.restore_frames(staged, boxes)
            swing = swings.restore_swings(staged, swung)
            tempo = marks.palette_tempo_marks(staged) if tempo_words else {}
            # a player's part: named once at the top, long rests grouped
            heading = credits.name_the_part_at_the_top(staged) if one_part else {}
            result = self._convert(staged, output_path, bitrate=bitrate)
        return {**result, "input_path": str(input_path), "tuplets": restored,
                "frames": framed, "swing": swing,
                **({"tempo_marks": tempo} if tempo_words else {}),
                **({"part_heading": heading} if one_part else {})}

    def _convert(self, input_path: Path, output_path: Path, *,
                 bitrate: int | None = None, force: bool = False) -> dict[str, Any]:
        executable = self.find_executable()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        command = [executable, "-o", str(output_path)]
        if force:
            command.append("-f")
        if bitrate is not None:
            command += ["-b", str(bitrate)]
        command.append(str(input_path))
        environment = dict(os.environ)
        # MuseScore needs a Qt platform plugin even for a headless conversion.
        environment.setdefault("QT_QPA_PLATFORM", "offscreen")
        before = self.file_states(output_path)
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True, encoding="utf-8",
                # MuseScore's log is not always UTF-8 (a file name in another
                # encoding, a Qt message): a byte that is not must not turn a
                # failed export into an untyped decoding error
                errors="replace",
                timeout=self.settings.export_timeout_seconds,
                check=False,
                env=environment,
            )
        except subprocess.TimeoutExpired as exc:
            raise MuseScoreExportError(
                f"MuseScore export timed out after "
                f"{self.settings.export_timeout_seconds:g} seconds.",
                details={"command": command},
            ) from exc
        except OSError as exc:
            raise MuseScoreExportError(
                "Failed to launch MuseScore for export.",
                details={"command": command, "error": str(exc)},
            ) from exc

        outputs = self.resolve_outputs(output_path, before)
        if not outputs and not force and Path(input_path).suffix.lower() in MUSESCORE_FILES:
            # MuseScore 4 asks before opening a file from MuseScore 1 or 2, or one
            # it thinks damaged, and on the command line the answer is -f
            forced = self._convert(input_path, output_path, bitrate=bitrate, force=True)
            return {**forced, "forced": True,
                    "forced_note": "MuseScore would not open the file as it stands (made "
                                   "by an old MuseScore, or reported damaged) and opened it "
                                   "anyway, as 'Open anyway' does: check the result."}
        if not outputs:
            raise MuseScoreExportError(
                "MuseScore did not produce the requested output file.",
                details={
                    "returncode": completed.returncode,
                    "stdout": completed.stdout[-4000:],
                    "stderr": completed.stderr[-4000:],
                    "command": command,
                    "requested_output": str(output_path),
                    "paginated_candidates_checked": True,
                },
            )
        total_bytes = sum(item.stat().st_size for item in outputs)
        left = [str(path) for path in before
                if path not in outputs and path.exists() and before[path] == _state(path)]
        extra: dict[str, Any] = {}
        if left:
            extra["stale_paths"] = left
            extra["stale_note"] = ("files from an earlier export to the same path, "
                                   "not written by this one; they were left in place")
        if completed.returncode != 0:
            # MuseScore 4.7 can finish writing an export and then abort while
            # shutting down; the file is the evidence, the exit code is not.
            extra["warning"] = (f"MuseScore exited with code {completed.returncode} "
                                "after writing the output")
            extra["stderr"] = completed.stderr[-2000:]
        return {
            "success": True,
            "input_path": str(input_path),
            "output_path": str(outputs[0]),
            "requested_output_path": str(output_path),
            "output_paths": [str(item) for item in outputs],
            "pages": len(outputs),
            "paginated": outputs[0] != output_path,
            "format": output_path.suffix.lstrip(".").lower(),
            "bytes": total_bytes,
            "executable": executable,
            **extra,
        }

    async def export(self, input_path: Path, output_path: Path, *,
                     bitrate: int | None = None) -> dict[str, Any]:
        return await asyncio.to_thread(self._export_sync, input_path, output_path,
                                       bitrate=bitrate)
