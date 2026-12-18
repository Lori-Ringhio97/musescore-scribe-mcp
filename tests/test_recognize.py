"""The recognisers' first draft: finding them, running them, checking their bars.

Neither Audiveris nor copisteria is needed to run these: a stand-in program
takes its place and writes the MusicXML a test prepared, recording the
arguments it was given. The one test that measures a real page prints it with
MuseScore.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.models import MeasureSpec, PartSpec, ScoreSpec
from src.omr.recognizers import (
    CopistaInstall,
    RecognizerError,
    compare_bar_counts,
    compare_page_bars,
    find_audiveris,
    find_copista,
    join_pages,
    printed_bars,
    run_audiveris,
    run_copista,
)
from src.score.musicxml import score_to_musicxml
from src.score.musicxml_import import write_mxl
from src.score.notation import measure_events
from tests.conftest import real_musescore

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-in is a script")


@pytest.fixture(autouse=True)
def _no_copisteria_unless_asked(tmp_path: Path, monkeypatch) -> None:
    """A copisteria installed on this machine must not stand in for Audiveris."""
    monkeypatch.setenv("COPISTERIA_HOME", str(tmp_path / "no-copisteria"))
    monkeypatch.delenv("COPISTERIA_PYTHON", raising=False)


def _score(bars: list[str], *, breaks: tuple[int, ...] = (), document_id: str = "draft"
           ) -> ScoreSpec:
    return ScoreSpec(document_id=document_id, title="draft", parts=[PartSpec(
        id="P1", name="Flute", measures=[
            MeasureSpec(number=n, events=measure_events(line, f"m{n}"),
                        print_new_system=n in breaks)
            for n, line in enumerate(bars, 1)])])


def _prepared(path: Path, score: ScoreSpec) -> Path:
    """The compressed MusicXML Audiveris writes."""
    return write_mxl(score_to_musicxml(score), path)


def _fake_audiveris(folder: Path, *, writes: Path | None, code: int = 0,
                    message: str = "", sleep: float = 0.0,
                    movements: tuple[int, ...] = ()) -> Path:
    """A program that answers to Audiveris's command line.

    With ``movements``, it writes ``BOOK.mvtN.mxl`` for each, as Audiveris
    does for a score it finds several movements in.
    """
    script = folder / "Audiveris"
    script.write_text(f"""#!{sys.executable}
import json, shutil, sys, time
from pathlib import Path
arguments = sys.argv[1:]
Path({str(folder / "arguments.json")!r}).write_text(json.dumps(arguments))
time.sleep({sleep})
output = Path(arguments[arguments.index("-output") + 1])
source = Path(arguments[-1])
draft = {str(writes) if writes else None!r}
if draft:
    for number in {list(movements)!r} or [None]:
        name = source.stem + (f".mvt{{number}}" if number else "") + ".mxl"
        shutil.copyfile(draft, output / name)
sys.stderr.write({message!r})
sys.exit({code})
""")
    script.chmod(0o755)
    return script


# -- finding it ------------------------------------------------------------------------------
def test_the_named_program_is_used(tmp_path: Path, monkeypatch) -> None:
    script = _fake_audiveris(tmp_path, writes=None)
    monkeypatch.setenv("AUDIVERIS_EXECUTABLE", str(script))
    assert find_audiveris() == [str(script)]


def test_a_named_program_that_is_not_there_is_not_replaced(monkeypatch) -> None:
    monkeypatch.setenv("AUDIVERIS_EXECUTABLE", "/nowhere/Audiveris")
    assert find_audiveris() is None


def test_a_flatpak_that_does_not_answer_is_not_audiveris(monkeypatch) -> None:
    """The setup report asks for Audiveris; a hung ``flatpak info`` must not hang it."""
    import src.omr.recognizers as recognizers

    def hangs(command, **kwargs):
        assert kwargs["timeout"] == recognizers.FLATPAK_TIMEOUT
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.delenv("AUDIVERIS_EXECUTABLE", raising=False)
    monkeypatch.setattr(recognizers.shutil, "which",
                        lambda name: "/usr/bin/flatpak" if name == "flatpak" else None)
    monkeypatch.setattr(recognizers, "AUDIVERIS_LOCATIONS", {})
    monkeypatch.setattr(recognizers.subprocess, "run", hangs)
    assert find_audiveris() is None


def test_a_pdf_whose_pages_cannot_be_counted_in_time_says_so(tmp_path: Path,
                                                            monkeypatch) -> None:
    import src.tools.recognize as tool

    def hangs(command, **kwargs):
        assert kwargs["timeout"] == tool.PAGE_COUNT_TIMEOUT
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(tool.shutil, "which", lambda name: "/usr/bin/pdfinfo")
    monkeypatch.setattr(tool.subprocess, "run", hangs)
    with pytest.raises(RecognizerError, match="name the pages"):
        tool._page_count(tmp_path / "page.pdf")


# -- running it ------------------------------------------------------------------------------
def test_the_draft_is_collected_and_the_pages_are_passed(tmp_path: Path) -> None:
    draft = _prepared(tmp_path / "prepared.mxl", _score(["c5:1/1"]))
    script = _fake_audiveris(tmp_path, writes=draft)
    written = run_audiveris([str(script)], tmp_path / "page.pdf", tmp_path / "out",
                            pages=[1, 3])
    assert [path.name for path in written] == ["page.mxl"]
    arguments = json.loads((tmp_path / "arguments.json").read_text())
    assert arguments[:3] == ["-batch", "-transcribe", "-export"]
    assert arguments[arguments.index("-sheets") + 1] == "1 3"
    assert arguments[-2:] == ["--", str(tmp_path / "page.pdf")]


def test_a_run_that_writes_nothing_says_what_audiveris_said(tmp_path: Path) -> None:
    script = _fake_audiveris(tmp_path, writes=None, code=1, message="no staff found")
    with pytest.raises(RecognizerError, match="exit code 1.*no staff found"):
        run_audiveris([str(script)], tmp_path / "page.pdf", tmp_path / "out")


def test_a_run_that_does_not_finish_is_stopped(tmp_path: Path) -> None:
    script = _fake_audiveris(tmp_path, writes=None, sleep=10)
    with pytest.raises(RecognizerError, match="did not finish"):
        run_audiveris([str(script)], tmp_path / "page.pdf", tmp_path / "out", timeout=0.5)


# -- the bars it prints, against the page ----------------------------------------------------
def test_bars_are_counted_per_system_and_a_multi_bar_rest_is_one() -> None:
    score = _score(["c5:1/1"] * 6, breaks=(4,))
    score.parts[0].measures[1].multiple_rest = 2
    score.parts[0].measures[5].print_new_page = True
    assert printed_bars(score) == [[2, 2], [1]]


def test_counts_that_agree_and_counts_that_do_not() -> None:
    assert compare_bar_counts([5, 6], [5, 6])["agrees"]
    disagreeing = compare_bar_counts([5, 6], [5, 5])
    assert not disagreeing["agrees"]
    assert [system["agrees"] for system in disagreeing["systems"]] == [True, False]
    missing = compare_bar_counts([5, 6, 4], [5, 6])
    assert not missing["agrees"] and "system" in missing["note"]


def test_a_system_of_several_staves_opens_with_a_line() -> None:
    assert compare_bar_counts([4], [5, 5], staves_per_system=2)["agrees"]
    assert compare_bar_counts([4], [4, 4], staves_per_system=2)["agrees"]
    assert not compare_bar_counts([4], [6, 6], staves_per_system=2)["agrees"]


# -- the tool --------------------------------------------------------------------------------
class _Registry:
    def __init__(self) -> None:
        self.tools: dict = {}

    def tool(self, *args, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            return func
        return decorator


@pytest.fixture
def recognize(settings, workspace):
    from src.tools.recognize import setup_recognition_tools

    registry = _Registry()
    setup_recognition_tools(registry, workspace, settings)
    tool = registry.tools["recognize_score_pages"]

    def call(**kwargs):
        import asyncio
        return asyncio.run(tool(**kwargs))
    return call


def test_the_draft_becomes_a_document(tmp_path: Path, settings, workspace, recognize,
                                      monkeypatch) -> None:
    page = settings.workspace_dir / "pages" / "Overture.pdf"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_bytes(b"%PDF-1.4\n")
    draft = _prepared(tmp_path / "prepared.mxl", _score(["c5:1/2 d5:1/2", "e5:1/1"]))
    monkeypatch.setenv("AUDIVERIS_EXECUTABLE",
                       str(_fake_audiveris(tmp_path, writes=draft)))
    result = recognize(source=str(page), check_bars=False)
    (document,) = result["documents"]
    assert document["score"]["document_id"] == "Overture"
    assert Path(document["draft_path"]).is_file()
    assert workspace.load("Overture").parts[0].measures[1].events[0].pitches[0].step == "E"
    with pytest.raises(ValueError, match="replace_existing"):
        recognize(source=str(page), check_bars=False)
    assert recognize(source=str(page), check_bars=False, replace_existing=True)["documents"]


def test_movements_come_back_in_order(tmp_path: Path) -> None:
    draft = _prepared(tmp_path / "prepared.mxl", _score(["c5:1/1"]))
    script = _fake_audiveris(tmp_path, writes=draft, movements=(10, 2, 1))
    written = run_audiveris([str(script)], tmp_path / "Book.pdf", tmp_path / "out")
    assert [path.name for path in written] == ["Book.mvt1.mxl", "Book.mvt2.mxl",
                                               "Book.mvt10.mxl"]


def test_movements_never_overwrite_a_document_unasked(tmp_path: Path, settings, workspace,
                                                      recognize, monkeypatch) -> None:
    page = settings.workspace_dir / "pages" / "Suite.pdf"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_bytes(b"%PDF-1.4\n")
    draft = _prepared(tmp_path / "prepared.mxl", _score(["c5:1/1"]))
    monkeypatch.setenv("AUDIVERIS_EXECUTABLE",
                       str(_fake_audiveris(tmp_path, writes=draft, movements=(1, 2))))
    first = recognize(source=str(page), check_bars=False)
    assert [d["score"]["document_id"] for d in first["documents"]] == ["Suite-1", "Suite-2"]
    with pytest.raises(ValueError, match="Suite-1, Suite-2"):
        recognize(source=str(page), check_bars=False)
    assert workspace.load("Suite-2").revision == first["documents"][1]["score"]["revision"]


def test_without_audiveris_the_tool_says_how_to_get_it(settings, recognize,
                                                      monkeypatch) -> None:
    page = settings.workspace_dir / "page.pdf"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setenv("AUDIVERIS_EXECUTABLE", "/nowhere/Audiveris")
    with pytest.raises(RecognizerError, match="releases"):
        recognize(source=str(page))


MUSESCORE = real_musescore()


@pytest.mark.musescore
@pytest.mark.skipif(MUSESCORE is None, reason="no MuseScore command line available")
def test_a_draft_missing_a_bar_is_caught_on_the_page(tmp_path: Path, settings, recognize,
                                                    monkeypatch) -> None:
    """The page printed from twelve bars; one draft has them all, one drops a bar."""
    pytest.importorskip("numpy")
    from src.omr.raster import available
    if not available()["pdftoppm"]:
        pytest.skip("pdftoppm is not installed")
    bars = ["c5:1/4 d5:1/4 e5:1/4 f5:1/4", "g5:1/2 e5:1/2", "c5:1/1"] * 4
    printed = _score(bars, breaks=(7,))
    source = _prepared(tmp_path / "printed.mxl", printed)
    page = settings.workspace_dir / "pages" / "printed.pdf"
    page.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([MUSESCORE, "-o", str(page), str(source)],
                   env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                   capture_output=True, timeout=300, check=False)
    assert page.exists(), "MuseScore did not print the score"

    monkeypatch.setenv("AUDIVERIS_EXECUTABLE",
                       str(_fake_audiveris(tmp_path, writes=source)))
    good = recognize(source=str(page))["documents"][0]["bar_check"]
    assert good["checked"] and good["agrees"], good

    short = _prepared(tmp_path / "short.mxl", _score(bars[:-1], breaks=(7,)))
    monkeypatch.setenv("AUDIVERIS_EXECUTABLE",
                       str(_fake_audiveris(tmp_path, writes=short)))
    bad = recognize(source=str(page), document_id="short")["documents"][0]["bar_check"]
    assert not bad["agrees"]
    assert [system["agrees"] for system in bad["pages"][0]["systems"]] == [True, False]


# -- copisteria ------------------------------------------------------------------------------
def _fake_copista(folder: Path, *, writes: Path | None, code: int = 0) -> CopistaInstall:
    """A copisteria install whose Python answers to the runner's command line.

    It records its arguments and the folder it was run in, and writes the
    prepared MusicXML as ``<page>.musicxml`` for every page it is given.
    """
    home = folder / "copisteria"
    (home / "models").mkdir(parents=True)
    (home / "models" / "evidence-2m.pt").write_bytes(b"")
    (home / "src" / "copisteria").mkdir(parents=True)
    (home / "src" / "copisteria" / "pipeline.py").write_text("")
    python = home / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f"""#!{sys.executable}
import json, os, shutil, sys
from pathlib import Path
arguments = sys.argv[1:]
Path({str(folder / "copista.json")!r}).write_text(json.dumps(
    {{"arguments": arguments, "cwd": os.getcwd()}}))
output = Path(arguments[arguments.index("--out") + 1])
output.mkdir(parents=True, exist_ok=True)
draft = {str(writes) if writes else None!r}
if draft:
    for page in [a for a in arguments if a.endswith((".png", ".jpg"))]:
        shutil.copyfile(draft, output / (Path(page).stem + ".musicxml"))
sys.exit({code})
""")
    python.chmod(0o755)
    return CopistaInstall(home, python)


def _plain(path: Path, score: ScoreSpec) -> Path:
    path.write_text(score_to_musicxml(score), encoding="utf-8")
    return path


def test_copisteria_is_found_with_its_models_and_its_python(tmp_path: Path,
                                                            monkeypatch) -> None:
    install = _fake_copista(tmp_path, writes=None)
    monkeypatch.setenv("COPISTERIA_HOME", str(install.home))
    assert find_copista() == CopistaInstall(install.home.resolve(), install.python)
    monkeypatch.setenv("COPISTERIA_PYTHON", "/nowhere/python")
    assert find_copista() is None
    (install.home / "models" / "evidence-2m.pt").unlink()
    monkeypatch.delenv("COPISTERIA_PYTHON")
    assert find_copista() is None


def test_copisteria_is_run_from_its_home_in_part_mode(tmp_path: Path) -> None:
    draft = _plain(tmp_path / "draft.musicxml", _score(["c5:1/1"]))
    install = _fake_copista(tmp_path, writes=draft)
    image = tmp_path / "page-1.png"
    image.write_bytes(b"")
    written, warnings = run_copista(install, [image], tmp_path / "out", part=True)
    assert [path.name for path in written] == ["page-1.musicxml"] and warnings == []
    recorded = json.loads((tmp_path / "copista.json").read_text())
    assert recorded["arguments"][:2] == ["-I", "-B"]
    assert recorded["arguments"][2].endswith("copista_runner.py")
    assert "--part" in recorded["arguments"]
    assert Path(recorded["cwd"]).resolve() == install.home.resolve()


def test_a_copisteria_run_that_writes_nothing_says_so(tmp_path: Path) -> None:
    install = _fake_copista(tmp_path, writes=None, code=2)
    image = tmp_path / "page-1.png"
    image.write_bytes(b"")
    with pytest.raises(RecognizerError, match="page-1.musicxml.*exit code 2"):
        run_copista(install, [image], tmp_path / "out")


def test_pages_are_joined_into_one_piece() -> None:
    first, second = _score(["c5:1/1", "d5:1/1"]), _score(["e5:1/1"])
    joined = join_pages([first, second], document_id="piece")
    measures = joined.parts[0].measures
    assert [m.number for m in measures] == [1, 2, 3]
    assert [m.print_new_page for m in measures] == [False, False, True]
    assert joined.document_id == "piece"
    two_parts = _score(["c5:1/1"])
    two_parts.parts.append(two_parts.parts[0].model_copy(update={"id": "P2"}))
    with pytest.raises(RecognizerError, match="different numbers of parts"):
        join_pages([first, two_parts], document_id="piece")


def test_a_page_is_compared_as_a_whole() -> None:
    assert compare_page_bars(12, [6, 6])["agrees"]
    assert not compare_page_bars(11, [6, 6])["agrees"]


def test_the_runner_switches_off_the_grouping_and_says_what_it_could_not(monkeypatch
                                                                         ) -> None:
    import types

    from src.omr import copista_runner

    front = types.ModuleType("copisteria.front")
    front._braced = lambda *a: True          # type: ignore[attr-defined]
    front._aligned = lambda *a: True         # type: ignore[attr-defined]
    links = types.ModuleType("copisteria.links")
    links.load = lambda *a: "model"          # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "copisteria", types.ModuleType("copisteria"))
    monkeypatch.setitem(sys.modules, "copisteria.front", front)
    monkeypatch.setitem(sys.modules, "copisteria.links", links)
    missing = copista_runner.one_staff_per_system()
    assert missing == ["copisteria.front._ink_links"]
    assert front._braced() is False and links.load() is None

    pipeline = types.ModuleType("copisteria.pipeline")
    seen: list = []
    pipeline.main = lambda argv: seen.append(argv)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "copisteria.pipeline", pipeline)
    assert copista_runner.main(["--part", "page.png", "--out", "out"]) == 0
    assert seen == [["page.png", "--out", "out"]]


def test_the_tool_reads_a_part_with_copisteria(tmp_path: Path, settings, workspace,
                                               recognize, monkeypatch) -> None:
    page = settings.workspace_dir / "pages" / "Waltz.png"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_bytes(b"not really a png")
    draft = _plain(tmp_path / "draft.musicxml", _score(["c5:1/2 d5:1/2", "e5:1/1"]))
    install = _fake_copista(tmp_path, writes=draft)
    monkeypatch.setenv("COPISTERIA_HOME", str(install.home))
    result = recognize(source=str(page), part=True, check_bars=False)
    assert result["recognizer"] == "copisteria" and result["part"] is True
    (document,) = result["documents"]
    assert document["score"]["document_id"] == "Waltz"
    assert Path(document["draft_path"]).name == "Waltz.copista.musicxml"
    assert workspace.load("Waltz").parts[0].measures[1].events[0].pitches[0].step == "E"
    unchecked = recognize(source=str(page), document_id="again")["documents"][0]
    assert unchecked["bar_check"]["checked"] is False
    assert "part=true" in unchecked["bar_check"]["reason"]


def test_asking_for_copisteria_when_it_is_missing_says_how_to_get_it(settings, recognize
                                                                     ) -> None:
    page = settings.workspace_dir / "page.png"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_bytes(b"")
    with pytest.raises(RecognizerError, match="kobimusic/copisteria"):
        recognize(source=str(page), recognizer="copista")
    with pytest.raises(ValueError, match="recognizer is one of"):
        recognize(source=str(page), recognizer="tesseract")


# -- repairing the draft's bars --------------------------------------------------------------
def test_a_bar_that_does_not_add_up_is_repaired_into_a_document(tmp_path: Path, settings,
                                                                 workspace, recognize,
                                                                 monkeypatch) -> None:
    page = settings.workspace_dir / "pages" / "Gavotte.png"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_bytes(b"not really a png")
    draft = _plain(tmp_path / "draft.musicxml",
                   _score(["c5:1/1", "c5:1/2 r:1/8 d5:1/2", "e5:1/1"]))
    monkeypatch.setenv("COPISTERIA_HOME", str(_fake_copista(tmp_path, writes=draft).home))
    (document,) = recognize(source=str(page), part=True, check_bars=False)["documents"]
    assert document["score"]["document_id"] == "Gavotte"
    repair = document["bar_repair"]
    assert (repair["repaired"], repair["rebarred"], repair["still_wrong"]) == (1, 0, 0)
    (doubt,) = repair["doubts"]
    assert (doubt["bar"], doubt["voice"], doubt["kind"]) == (2, 1, "drop_rest")
    assert Path(repair["report_path"]).is_file()
    assert Path(repair["repaired_draft_path"]).is_file()
    assert [event.kind for event in workspace.load("Gavotte").parts[0].measures[1].events] \
        == ["note", "note"]

    unrepaired = recognize(source=str(page), part=True, check_bars=False, repair_bars=False,
                           document_id="as-read")["documents"][0]
    assert unrepaired["created"] is False and unrepaired["bars_to_correct"] == [2]
    assert "bar_repair" not in unrepaired and Path(unrepaired["draft_path"]).is_file()


def test_an_audiveris_draft_left_wrong_is_kept_and_its_bars_listed(tmp_path: Path, settings,
                                                                   recognize,
                                                                   monkeypatch) -> None:
    page = settings.workspace_dir / "pages" / "Minuet.pdf"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_bytes(b"%PDF-1.4\n")
    draft = _prepared(tmp_path / "prepared.mxl",
                      _score(["c5:1/1", "c5:1/2 d5:1/2 e5:1/4", "e5:1/1"]))
    monkeypatch.setenv("AUDIVERIS_EXECUTABLE", str(_fake_audiveris(tmp_path, writes=draft)))
    (document,) = recognize(source=str(page), check_bars=False)["documents"]
    assert document["created"] is False and document["bars_to_correct"] == [2]
    assert document["bar_repair"]["still_wrong"] == 1
    assert "2 readings" in document["bar_repair"]["bars_still_wrong"][0]["reason"]
    assert Path(document["draft_path"]).is_file()


# -- HanNoReE, and a second opinion ----------------------------------------------------------
def _fake_hannoree(folder: Path, monkeypatch, draft: ScoreSpec, bars: tuple[int, ...]) -> list:
    """A HanNoReE install whose reading of every page is ``draft``, with ``bars`` counted."""
    import src.tools.omr as omr_tools
    import src.tools.recognize as recognize_module
    from src.omr.hannoree import HannoreePage

    home = folder / "hannoree"
    (home / "weights").mkdir(parents=True)
    (home / "weights" / "hannoree.pt").write_bytes(b"")
    python = home / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    monkeypatch.setenv("HANNOREE_HOME", str(home))
    monkeypatch.delenv("HANNOREE_PYTHON", raising=False)
    monkeypatch.delenv("HANNOREE_WEIGHTS", raising=False)
    monkeypatch.setattr(omr_tools, "omr_available", lambda: (True, ""))
    calls: list = []

    def read(install, images, output, *, timeout=0.0, count_bars=False):
        output.mkdir(parents=True, exist_ok=True)
        calls.append({"images": list(images), "count_bars": count_bars})
        pages = []
        for image in images:
            target = _plain(output / f"{image.stem}.musicxml", draft)
            pages.append(HannoreePage(image, target, tuple(range(len(bars))),
                                      bars if count_bars else None))
        return pages, ['{"warning": "empty staves left out", "staves": 2}']

    monkeypatch.setattr(recognize_module, "read_with_hannoree_pages", read)
    return calls


def _page(settings, name: str) -> Path:
    page = settings.workspace_dir / "pages" / name
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_bytes(b"not really a png")
    return page


def test_hannoree_drafts_a_part_and_its_bars_are_checked_staff_by_staff(
        tmp_path: Path, settings, workspace, recognize, monkeypatch) -> None:
    page = _page(settings, "Minuet.png")
    calls = _fake_hannoree(tmp_path, monkeypatch,
                           _score(["c5:1/1", "d5:1/1", "e5:1/1"], breaks=(3,)), (2, 1))
    result = recognize(source=str(page), recognizer="hannoree")
    assert result["recognizer"] == "HanNoReE" and "non-commercial" in result["licence"]
    assert calls[0]["count_bars"] is True
    (document,) = result["documents"]
    assert Path(document["draft_path"]).name == "Minuet.hannoree.musicxml"
    assert workspace.load("Minuet").parts[0].measures[2].events[0].pitches[0].step == "E"
    check = document["bar_check"]
    assert check["checked"] is True and check["agrees"] is True
    assert [system["bars_in_draft"] for system in check["pages"][0]["systems"]] == [2, 1]
    assert result["warnings"]

    # a staff the page reader finds a bar short on is named, not trusted blindly
    _fake_hannoree(tmp_path / "again", monkeypatch,
                   _score(["c5:1/1", "d5:1/1", "e5:1/1"], breaks=(3,)), (1, 1))
    short = recognize(source=str(page), recognizer="hannoree", document_id="short")
    assert short["documents"][0]["bar_check"]["agrees"] is False


def test_a_second_opinion_names_the_bars_the_recognisers_read_differently(
        tmp_path: Path, settings, workspace, recognize, monkeypatch) -> None:
    page = _page(settings, "Bourree.png")
    _fake_hannoree(tmp_path, monkeypatch,
                   _score(["c5:1/2 d5:1/2", "e5:1/1", "f5:1/1"]), (3,))
    other = _plain(tmp_path / "copista.musicxml",
                   _score(["c5:1/2 d5:1/2", "e5:1/2 g5:1/2", "f5:1/1"]))
    monkeypatch.setenv("COPISTERIA_HOME", str(_fake_copista(tmp_path, writes=other).home))

    result = recognize(source=str(page), recognizer="hannoree", second_opinion="copista",
                       check_bars=False)
    opinion = result["second_opinion"]
    assert opinion["recognizer"] == "copisteria"
    assert (opinion["bars"], opinion["agreed"], opinion["read_again"]) == (3, 2, ["2"])
    assert opinion["only_in_this_draft"] == [] and opinion["only_in_the_second"] == 0
    assert Path(opinion["draft_path"]).is_file()

    # the other way round: copisteria drafts, HanNoReE gives the second opinion
    turned = recognize(source=str(page), recognizer="copista", part=True,
                       second_opinion="hannoree", check_bars=False, document_id="turned")
    assert turned["recognizer"] == "copisteria"
    assert turned["second_opinion"]["recognizer"] == "HanNoReE"
    assert turned["second_opinion"]["read_again"] == ["2"]


def test_a_second_opinion_must_come_from_the_other_recogniser(
        tmp_path: Path, settings, recognize, monkeypatch) -> None:
    page = _page(settings, "Air.png")
    _fake_hannoree(tmp_path, monkeypatch, _score(["c5:1/1"]), (1,))
    with pytest.raises(ValueError, match="the other recogniser"):
        recognize(source=str(page), recognizer="hannoree", second_opinion="hannoree")
    with pytest.raises(ValueError, match="second_opinion is one of"):
        recognize(source=str(page), recognizer="hannoree", second_opinion="audiveris")
    monkeypatch.setenv("COPISTERIA_HOME", str(tmp_path / "no-copisteria"))
    with pytest.raises(RecognizerError, match="kobimusic/copisteria"):
        recognize(source=str(page), recognizer="hannoree", second_opinion="copista")
    monkeypatch.setenv("AUDIVERIS_EXECUTABLE", str(tmp_path / "audiveris"))
    with pytest.raises(ValueError, match="Audiveris drafts alone"):
        recognize(source=str(page), recognizer="audiveris", second_opinion="copista")
    monkeypatch.setenv("HANNOREE_HOME", str(tmp_path / "no-hannoree"))
    with pytest.raises(RecognizerError, match="HanNoReE is not installed"):
        recognize(source=str(page), recognizer="hannoree")
