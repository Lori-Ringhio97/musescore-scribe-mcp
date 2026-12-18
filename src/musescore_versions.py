"""Which MuseScore the plugin runs, and whether that version has been checked.

The plugin drives MuseScore in two ways: the QML bridge runs *inside* the
MuseScore the user has open, and the exports and conversions run a MuseScore
*command line*. The second one is found on this machine, and finding it by one
fixed name goes wrong after an update: on Linux the name is usually a link to a
single AppImage **by file name**, so a new version installed beside the old one
is never used, and deleting the old one breaks every export.

So the command line is chosen rather than named. Every installation that can be
found is listed - the names on the ``PATH``, and the places MuseScore is put by
its installers on each platform - each one is asked its version, and the newest
MuseScore 4 that meets the bridge's minimum is used. ``MUSESCORE_EXECUTABLE``
still overrides the choice. Asking a version starts MuseScore, which takes a
second or two, so the answers are cached by path, size and modification time:
an update changes at least one of the three.

Whether a version works with the plugin is not assumed from its number. A
version is **verified** when the whole suite has passed against it -
``VERIFIED`` lists the ones the project has checked, and
``scripts/check_musescore_update.py`` records a version as verified on this
machine when it passes there. Anything else is reported as untested, with the
command that would test it.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

#: Versions the project's whole test suite has passed against.
VERIFIED: tuple[str, ...] = ("4.7.4", "4.7.5", "4.7.6", "4.7.7", "4.7.8")

#: The oldest MuseScore the bridge runs on; see ``minimumMuseScoreVersion`` in
#: ``musescore-mcp-websocket.qml``.
MINIMUM = "4.4.0"

#: The check to run on a version not verified yet, in this platform's spelling:
#: the virtual environment keeps its Python in Scripts on Windows, bin elsewhere.
CHECK_COMMAND = (r".venv\Scripts\python.exe scripts\check_musescore_update.py"
                 if os.name == "nt" else ".venv/bin/python scripts/check_musescore_update.py")

#: Where MuseScore's installers put it, beyond the names on the PATH.
LOCATIONS = {
    "linux": ("/opt/musescore/*.AppImage", "/opt/*/MuseScore*.AppImage",
              "~/.local/bin/MuseScore*.AppImage",
              "/opt/MuseScore*/*.AppImage", "~/Applications/MuseScore*.AppImage",
              "~/Applications/*/MuseScore*.AppImage", "~/Downloads/MuseScore*.AppImage",
              "/usr/bin/mscore*", "/usr/local/bin/mscore*"),
    "darwin": ("/Applications/MuseScore*.app/Contents/MacOS/mscore",
               "~/Applications/MuseScore*.app/Contents/MacOS/mscore"),
    "win32": (r"C:\Program Files\MuseScore*\bin\MuseScore*.exe",
              r"C:\Program Files (x86)\MuseScore*\bin\MuseScore*.exe"),
}

#: Where an AppImage is unpacked when it cannot be mounted; see ``launcher``.
EXTRACTED = Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() \
    / "musescore-mcp" / "appimages"


def is_appimage(path: str | Path) -> bool:
    """Whether ``path`` is an AppImage: an ELF file marked ``AI`` at byte 8."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(11)
    except OSError:
        return False
    return head[:4] == b"\x7fELF" and head[8:10] == b"AI"


def fuse_can_mount() -> bool:
    """Whether an AppImage can mount itself here.

    An AppImage runs by mounting itself through ``fusermount``, a setuid
    program. A process started with *no new privileges* - as some desktop apps
    and sandboxes start everything they launch - cannot gain setuid rights, so
    the mount fails ("fusermount: mount failed: Operation not permitted") and
    MuseScore exits with 127 before it reads a single file.
    """
    if not Path("/dev/fuse").exists():
        return False
    try:
        status_text = Path("/proc/self/status").read_text(encoding="utf-8")
    except OSError:
        return True
    found = re.search(r"^NoNewPrivs:\s*(\d)", status_text, re.MULTILINE)
    return not (found and found.group(1) == "1")


def launcher(path: str, *, folder: Path | None = None) -> str:
    """The program to run for the MuseScore at ``path``.

    That is ``path`` itself, unless it is an AppImage that cannot be mounted
    here: then its contents are unpacked once - ``--appimage-extract`` needs no
    FUSE, and takes about a second - into ``folder``, and the unpacked
    ``AppRun`` is run instead. ``APPIMAGE_EXTRACT_AND_RUN`` set by the user is
    left to the AppImage to honour.

    An unpacked MuseScore takes over half a gigabyte, so it is kept by file
    name and size: the same build installed in two places is unpacked once,
    and an update that keeps the name - ``MuseScore.AppImage`` replaced in
    place - unpacks afresh and removes the copy of the build it replaced.
    """
    real = Path(path).resolve()
    if (os.environ.get("APPIMAGE_EXTRACT_AND_RUN") or not is_appimage(real)
            or fuse_can_mount()):
        return str(real)
    folder = folder or EXTRACTED
    size = real.stat().st_size
    target = folder / f"{real.stem}-{size}"
    program = target / "AppRun"
    if program.is_file():
        return str(program)
    folder.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=".unpacking-", dir=folder))
    try:
        try:
            done = subprocess.run([str(real), "--appimage-extract"], cwd=scratch,
                                  capture_output=True, timeout=600, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return str(real)
        unpacked = scratch / "squashfs-root"
        if done.returncode != 0 or not (unpacked / "AppRun").is_file():
            return str(real)       # running it as it is reports the real error
        try:
            unpacked.rename(target)
        except OSError:
            if not program.is_file():    # not another process unpacking it too
                raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    for older in folder.iterdir():
        name, _, built = older.name.rpartition("-")
        if name == real.stem and built.isdigit() and older != target:
            shutil.rmtree(older, ignore_errors=True)
    return str(program)


NAMES = ("mscore4portable", "musescore4portable", "mscore", "musescore4",
         "musescore", "MuseScore4", "MuseScore4.exe", "mscore.exe")


@dataclass(frozen=True)
class Installation:
    path: str
    version: str | None

    @property
    def key(self) -> tuple[int, ...]:
        return version_key(self.version)


def version_key(version: str | None) -> tuple[int, ...]:
    if not version:
        return ()
    return tuple(int(part) for part in re.findall(r"\d+", version)[:3])


def status(version: str | None, *, verified_here: tuple[str, ...] = ()) -> dict[str, str]:
    """What is known about running the plugin on ``version``."""
    if not version:
        return {"status": "unknown",
                "message": "The MuseScore version could not be read."}
    if version_key(version) < version_key(MINIMUM):
        return {"status": "too_old",
                "message": f"MuseScore {version} is older than {MINIMUM}, the oldest "
                           "the bridge supports."}
    if version in VERIFIED:
        return {"status": "verified",
                "message": f"MuseScore {version} has passed the plugin's whole test suite."}
    if version in verified_here:
        return {"status": "verified_here",
                "message": f"MuseScore {version} passed the check on this machine."}
    return {"status": "untested",
            "message": f"MuseScore {version} has not been checked with the plugin yet. "
                       f"Run: {CHECK_COMMAND}"}


class Versions:
    """The MuseScore installations on this machine, with a cache of their versions."""

    def __init__(self, workspace: Path | None = None, *, platform: str | None = None,
                 locations: tuple[str, ...] | None = None,
                 names: tuple[str, ...] = NAMES, search_path: bool = True) -> None:
        self.cache_path = (workspace / "musescore-versions.json") if workspace else None
        self.platform = platform or ("win32" if os.name == "nt" else sys.platform)
        self.locations = LOCATIONS.get(self.platform, ()) if locations is None else locations
        self.names = names
        self.search_path = search_path
        self._cache = self._load()

    # -- the cache -------------------------------------------------------------
    def _load(self) -> dict:
        if self.cache_path and self.cache_path.is_file():
            try:
                data = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("versions", {})
                    data.setdefault("verified_here", [])
                    return data
            except (OSError, ValueError):
                pass
        return {"versions": {}, "verified_here": []}

    def _save(self) -> None:
        if not self.cache_path:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self._cache, indent=2), encoding="utf-8")
        except OSError:
            pass

    @property
    def verified_here(self) -> tuple[str, ...]:
        return tuple(self._cache.get("verified_here", ()))

    def mark_verified(self, version: str) -> None:
        here = list(self.verified_here)
        if version not in here:
            here.append(version)
            self._cache["verified_here"] = here
            self._save()

    # -- asking a program its version ------------------------------------------
    def version_of(self, path: str, *, timeout: float = 180.0) -> str | None:
        real = Path(path).resolve()
        try:
            info = real.stat()
        except OSError:
            return None
        stamp = f"{info.st_size}:{int(info.st_mtime)}"
        cached = self._cache["versions"].get(str(real))
        # an answer is kept; a failure is asked again, since what made it fail -
        # a copy still being written, a FUSE that would not mount - can pass
        if cached and cached.get("stamp") == stamp and cached.get("version"):
            return cached.get("version")
        environment = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        try:
            done = subprocess.run([launcher(str(real)), "--version"], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=timeout, env=environment, check=False)
            found = re.search(r"\b(\d+\.\d+(?:\.\d+)?)\b", done.stdout + done.stderr)
            version = found.group(1) if found else None
        except (OSError, subprocess.TimeoutExpired):
            version = None
        self._cache["versions"][str(real)] = {"stamp": stamp, "version": version}
        self._save()
        return version

    # -- finding and choosing --------------------------------------------------
    def candidates(self) -> list[str]:
        """Every MuseScore program on this machine, each once, by real path."""
        found: list[str] = []
        for name in self.names:
            located = shutil.which(name)
            if located:
                found.append(located)
        for pattern in self.locations:
            found.extend(glob.glob(os.path.expanduser(pattern)))
        # A MuseScore put on the PATH under its own file name - an AppImage
        # dropped in ~/.local/bin, say - is found by its name, not by a link
        if self.search_path:
            for folder in os.environ.get("PATH", "").split(os.pathsep):
                for pattern in ("MuseScore*", "mscore*", "musescore*"):
                    found.extend(glob.glob(os.path.join(os.path.expanduser(folder), pattern)))
        unique: dict[str, str] = {}
        for path in found:
            real = Path(path).resolve()
            if real.is_file() and os.access(real, os.X_OK):
                unique.setdefault(str(real), path)
        return list(unique)

    def installations(self) -> list[Installation]:
        return sorted((Installation(path, self.version_of(path)) for path in self.candidates()),
                      key=lambda item: item.key, reverse=True)

    def choose(self, explicit: str | None = None) -> Installation | None:
        """``explicit`` if given; otherwise the newest MuseScore 4 the bridge supports."""
        if explicit:
            path = Path(explicit).expanduser()
            located = str(path.resolve()) if path.is_file() else shutil.which(explicit)
            return Installation(located, self.version_of(located)) if located else None
        usable = [item for item in self.installations()
                  if item.key and item.key[0] == 4 and item.key >= version_key(MINIMUM)]
        return usable[0] if usable else None

    def report(self, explicit: str | None = None) -> dict:
        chosen = self.choose(explicit)
        everything = self.installations()
        return {
            "used": asdict(chosen) if chosen else None,
            "chosen_by": "MUSESCORE_EXECUTABLE" if explicit else "newest installed",
            **(status(chosen.version, verified_here=self.verified_here) if chosen
               else {"status": "missing", "message": "No MuseScore command line was found."}),
            "installed": [asdict(item) for item in everything],
            "verified_versions": list(VERIFIED),
            "verified_on_this_machine": list(self.verified_here),
        }
