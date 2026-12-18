"""What this installation can and cannot do, and what to change.

One report for the person setting the plugin up, read by the MCP tool
``check_musescore_setup`` and by ``scripts/doctor.py``. Every check says whether
it passed, what it found, and - where it failed - what to do about it in plain
words, because the person reading it is usually a musician, not a developer.
Nothing here edits a score; the bridge is only pinged.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import os
import platform
import shutil
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .config import Settings

#: The tools that only exist when the page can be read.
PAGE_TOOLS = ("measure_score_page", "read_score_staff", "render_score_staff",
              "measure_score_hairpin", "render_score_band", "evaluate_score_reading")


def _version(distribution: str) -> str | None:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return None


def _check(name: str, ok: bool, found: Any = None, fix: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"check": name, "ok": ok}
    if found is not None:
        out["found"] = found
    if fix and not ok:
        out["fix"] = fix
    return out


def python_and_packages() -> list[dict[str, Any]]:
    checks = [_check("python", sys.version_info >= (3, 10), platform.python_version(),
                     "Install Python 3.10 or newer and run the setup script again.")]
    for module, distribution in (("mcp", "mcp"), ("pydantic", "pydantic"),
                                 ("websockets", "websockets")):
        try:
            importlib.import_module(module)
            checks.append(_check(module, True, _version(distribution)))
        except ImportError:
            checks.append(_check(module, False, None,
                                 "Run the setup script, or `pip install -r requirements.txt` "
                                 "in the plugin's virtual environment."))
    return checks


def page_reading() -> dict[str, Any]:
    from .tools.omr import omr_available

    ready, reason = omr_available()
    return _check("page_reading_tools", ready,
                  {"available": list(PAGE_TOOLS) if ready else [],
                   "missing": [] if ready else list(PAGE_TOOLS),
                   **({"reason": reason} if reason else {})},
                  f"The tools that read a PDF page are not available: {reason}. "
                  "Install numpy (`pip install numpy`) and poppler's pdftoppm "
                  "(`sudo apt install poppler-utils`, `brew install poppler`, or the "
                  "poppler build for Windows), then restart the MCP client.")


def audiveris() -> dict[str, Any]:
    """The optional recogniser behind recognize_score_pages. Missing is not an error."""
    from .omr.recognizers import find_audiveris

    command = find_audiveris()
    if command:
        return {"check": "audiveris", "ok": True, "optional": True,
                "found": {"command": " ".join(command)}}
    return {"check": "audiveris", "ok": True, "optional": True, "found": None,
            "note": "Only needed for recognize_score_pages, a first draft of a clean "
                    "printed score. Install Audiveris from "
                    "github.com/Audiveris/audiveris/releases, or set "
                    "AUDIVERIS_EXECUTABLE to the program."}


def mutool() -> dict[str, Any]:
    """The optional reader of PDFs written by a notation program. Missing is not an error."""
    command = shutil.which("mutool")
    if command:
        return {"check": "mutool", "ok": True, "optional": True, "found": {"command": command}}
    return {"check": "mutool", "ok": True, "optional": True, "found": None,
            "note": "Only needed for read_engraved_pdf, which reads the notes of a PDF "
                    "exported by a notation program. Install mupdf-tools "
                    "(`sudo apt install mupdf-tools`, `brew install mupdf-tools`)."}


def copista() -> dict[str, Any]:
    """The optional recogniser for handwritten parts. Missing is not an error."""
    from .omr.recognizers import find_copista

    install = find_copista()
    if install:
        return {"check": "copisteria", "ok": True, "optional": True,
                "found": install.as_dict()}
    return {"check": "copisteria", "ok": True, "optional": True, "found": None,
            "note": "Only needed for recognize_score_pages with recognizer=copista, a "
                    "first draft that reads handwritten parts as well as print. "
                    "Install copisteria (github.com/kobimusic/copisteria) with its "
                    "weights in the data folder's copisteria, or set COPISTERIA_HOME."}


def hannoree() -> dict[str, Any]:
    """The optional staff-by-staff recogniser of handwritten parts. Missing is not an error."""
    from .omr.hannoree import find_hannoree

    install = find_hannoree()
    if install:
        return {"check": "hannoree", "ok": True, "optional": True,
                "found": install.as_dict(),
                "note": "HanNoReE's model is licensed CC BY-NC-SA 4.0: non-commercial use only."}
    return {"check": "hannoree", "ok": True, "optional": True, "found": None,
            "note": "Only needed for recognize_score_pages with recognizer=hannoree, the "
                    "most accurate first draft of a handwritten part (non-commercial use "
                    "only). Install HanNoReE (github.com/OmniOMR/HanNoReE) with its weights "
                    "in the data folder's hannoree, or set HANNOREE_HOME; see docs/GUIDE.md."}


def _first_named(settings: Settings) -> str | None:
    """The first of the usual MuseScore names that is a program here.

    What the exports run when no MuseScore is named and none is discovered:
    the same search as ``Renderer.find_executable``.
    """
    for candidate in settings.musescore_candidates:
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        located = shutil.which(candidate)
        if located:
            return located
    return None


def musescore(settings: Settings) -> dict[str, Any]:
    """The MuseScore the exports will run, chosen the way the renderer chooses it."""
    from .musescore_versions import Versions

    versions = Versions(settings.workspace_dir)
    named = settings.musescore_executable
    chosen_by = None
    if not named and (not settings.discover_musescore or versions.choose() is None):
        # discovery is off, or found no MuseScore 4: the renderer then runs
        # the first of the usual names on the PATH
        named = _first_named(settings)
        chosen_by = ("first name found on the PATH" if settings.discover_musescore
                     else "first name found on the PATH (MUSESCORE_MCP_DISCOVER=0)")
    report = versions.report(named)
    used = report.get("used")
    ok = used is not None and report.get("status") != "too_old"
    found = {"path": used["path"] if used else None,
             "version": used["version"] if used else None,
             "status": report.get("status"),
             "chosen_by": chosen_by or report.get("chosen_by"),
             "other_installations": [item["path"] for item in report.get("installed", [])
                                     if not used or item["path"] != used["path"]]}
    return _check("musescore_command_line", ok, found,
                  "Exports, part extraction and the .mscz tools need MuseScore Studio 4.4 "
                  "or newer. Install it from musescore.org; if it is installed somewhere "
                  "unusual, set MUSESCORE_EXECUTABLE to the program.")


def workspace(settings: Settings) -> list[dict[str, Any]]:
    target = settings.workspace_dir
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".setup-check"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        writable = True
    except OSError:
        writable = False
    roots = [str(root) for root in settings.allowed_roots if root != target]
    return [
        _check("workspace_writable", writable, str(target),
               "The workspace folder cannot be written. Check its permissions, or set "
               "MUSESCORE_MCP_WORKSPACE to a folder you own."),
        _check("score_folders", bool(roots), roots or None,
               "Only the workspace is reachable, so the tools cannot open or write your "
               "own scores. Add your scores folder to MUSESCORE_MCP_ALLOWED_ROOTS in the "
               "MCP client's configuration (several folders separated by ':', or ';' on "
               "Windows)."),
        _check("session_token", bool(settings.session_token), "configured"
               if settings.session_token else None,
               "No session token is configured, so the bridge in MuseScore cannot "
               "authenticate this server. Run scripts/install_plugin.py, which sets "
               "one up on both sides."),
    ]


def smoke_test() -> dict[str, Any]:
    """One bar through the notation, the model, validation and MusicXML."""
    try:
        from .models import MeasureSpec, PartSpec, ScoreSpec
        from .score.musicxml import score_to_musicxml
        from .score.notation import measure_events
        from .score.validator import validate_score

        score = ScoreSpec(document_id="setup-check", title="setup check", parts=[
            PartSpec(id="P1", name="Flute", measures=[MeasureSpec(
                number=1, events=measure_events("c5:1/4 d5:1/4 e5:1/2", "m1"))])])
        report = validate_score(score)
        xml = score_to_musicxml(score)
        ok = report.valid and "<score-partwise" in xml
        return _check("smoke_test", ok, {"musicxml_bytes": len(xml)},
                      "The score pipeline failed on a one-bar score; reinstall the "
                      "plugin's dependencies and report the error.")
    except Exception as error:   # the report must come back even when this breaks
        return _check("smoke_test", False, f"{type(error).__name__}: {error}",
                      "The score pipeline failed on a one-bar score; reinstall the "
                      "plugin's dependencies and report the error.")


async def bridge(ping: Callable[[], Awaitable[Any]]) -> dict[str, Any]:
    """Whether the plugin inside MuseScore answers. Not running is not an error."""
    try:
        result = await ping()
        version = result.get("bridgeVersion") if isinstance(result, dict) else None
        return {"check": "musescore_bridge", "ok": True,
                "found": {"running": True, **({"bridge_version": version} if version else {})}}
    except Exception as error:
        return {"check": "musescore_bridge", "ok": True, "optional": True,
                "found": {"running": False, "reason": str(error)[:200]},
                "note": "Only needed to edit the score open in MuseScore. To use it: open "
                        "MuseScore, then Plugins > MuseScore Scribe MCP Bridge (or its "
                        "keyboard shortcut)."}


async def setup_report(settings: Settings,
                       ping: Callable[[], Awaitable[Any]] | None = None) -> dict[str, Any]:
    checks = [*python_and_packages(), page_reading(), musescore(settings), mutool(), audiveris(),
              copista(), hannoree(),
              *workspace(settings), smoke_test()]
    if ping is not None:
        checks.append(await bridge(ping))
    problems = [check for check in checks if not check["ok"]]
    return {
        "ready": not problems,
        "summary": ("Everything is in place." if not problems else
                    f"{len(problems)} thing(s) to fix: "
                    + "; ".join(check["check"] for check in problems)),
        "to_fix": [{"check": check["check"], "fix": check.get("fix")} for check in problems],
        "checks": checks,
    }
