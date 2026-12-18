"""Locking, durable writes, initializer guards, and format normalization."""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

import pytest

from src.instruments import PartTemplate
from src.locking import InterProcessLock, LockTimeout, fsync_directory, write_text_durably
from src.models import PartGroupSpec
from src.score.formats import output_format_for_path
from src.score.initializer import (
    build_initialized_score,
    midi_channel,
    parse_time_signature,
    safe_part_id,
)
from src.score.workspace import ScoreWorkspace
from tests.conftest import build_score


# ------------------------------------------------------------------- locking
def test_release_without_acquire_is_an_error(tmp_path: Path) -> None:
    lock = InterProcessLock(tmp_path / "l.lock")
    with pytest.raises(RuntimeError, match="unheld lock"):
        lock.release()


def test_lock_context_manager_form_accepts_a_timeout(tmp_path: Path) -> None:
    lock = InterProcessLock(tmp_path / "l.lock", timeout=5)
    with lock(timeout=2) as held:
        assert held.held is True
    assert lock.held is False


def test_lock_serializes_threads(tmp_path: Path) -> None:
    lock = InterProcessLock(tmp_path / "l.lock", timeout=10)
    order: list[str] = []
    started = threading.Event()

    def worker() -> None:
        started.set()
        with lock:
            order.append("worker")

    lock.acquire()
    thread = threading.Thread(target=worker)
    thread.start()
    started.wait(timeout=5)
    order.append("main")
    lock.release()
    thread.join(timeout=10)
    assert order == ["main", "worker"]


def test_lock_creates_its_parent_directory(tmp_path: Path) -> None:
    lock = InterProcessLock(tmp_path / "nested" / "deeper" / "l.lock", timeout=2)
    with lock:
        assert (tmp_path / "nested" / "deeper").is_dir()


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows refuses to read a byte range another handle has locked")
def test_lock_file_records_the_owning_process(tmp_path: Path) -> None:
    path = tmp_path / "l.lock"
    lock = InterProcessLock(path, timeout=2)
    with lock:
        assert path.read_text().strip() == str(os.getpid())


def test_fsync_directory_tolerates_a_missing_path(tmp_path: Path) -> None:
    # Must not raise; durability is best-effort where the platform allows it.
    fsync_directory(tmp_path / "absent")


def test_durable_write_creates_parents_and_removes_temporaries(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "file.json"
    write_text_durably(target, json.dumps({"ok": True}))
    assert json.loads(target.read_text()) == {"ok": True}
    assert [item.name for item in target.parent.iterdir()] == ["file.json"]


def test_lock_timeout_message_names_the_path(tmp_path: Path) -> None:
    path = tmp_path / "busy.lock"
    holder = InterProcessLock(path, timeout=5)
    holder.acquire()
    try:
        # A second lock object in the same process contends on the same file.
        other = InterProcessLock(path, timeout=0.2)
        with pytest.raises(LockTimeout, match=str(path.name)):
            other.acquire()
    finally:
        holder.release()


# ---------------------------------------------------------------- initializer
def test_parse_time_signature_accepts_additive_meters() -> None:
    meter = parse_time_signature("3+2/8")
    assert meter.beats == "3+2"
    assert meter.beat_type == 8


@pytest.mark.parametrize("value", ["", "4", "4/", "/4", "four/four", "4/x"])
def test_parse_time_signature_rejects_malformed_input(value: str) -> None:
    with pytest.raises(ValueError, match="time_signature"):
        parse_time_signature(value)


def test_safe_part_id_sanitizes_and_prefixes() -> None:
    assert safe_part_id("Flute 1", 1) == "Flute-1"
    assert safe_part_id("2nd Violin", 3).startswith("P3-")
    assert safe_part_id("", 4) == "P4"
    assert safe_part_id("!!!", 5).startswith("P5")


def test_midi_channel_reserves_channel_ten_for_percussion() -> None:
    assert midi_channel(1, True) == 10
    assert midi_channel(5, True) == 10
    assert midi_channel(1, False) == 1
    assert midi_channel(9, False) == 9
    assert midi_channel(10, False) == 11
    # Channels wrap without ever returning 10 for a pitched part.
    assert all(midi_channel(index, False) != 10 for index in range(1, 60))


def test_initializer_rejects_impossible_requests() -> None:
    with pytest.raises(ValueError, match="At least one part"):
        build_initialized_score(title="x", measures=1, parts=[])
    with pytest.raises(ValueError, match="measures must be"):
        build_initialized_score(
            title="x", measures=0, parts=[PartTemplate(instrument="flute")]
        )
    with pytest.raises(ValueError, match="measures must be"):
        build_initialized_score(
            title="x", measures=99999, parts=[PartTemplate(instrument="flute")]
        )
    with pytest.raises(ValueError, match="first_measure_number"):
        build_initialized_score(
            title="x",
            measures=1,
            first_measure_number=0,
            parts=[PartTemplate(instrument="flute")],
        )
    with pytest.raises(ValueError, match="must not exceed"):
        build_initialized_score(
            title="x",
            measures=10,
            first_measure_number=99999,
            parts=[PartTemplate(instrument="flute")],
        )


def test_initializer_numbers_duplicates_and_keeps_order() -> None:
    score = build_initialized_score(
        title="Duplicates",
        measures=1,
        parts=[
            PartTemplate(instrument="flute"),
            PartTemplate(instrument="flute"),
            PartTemplate(instrument="oboe"),
        ],
    )
    assert [part.name for part in score.parts] == ["Flute 1", "Flute 2", "Oboe"]
    assert [part.abbreviation for part in score.parts] == ["Fl. 1", "Fl. 2", "Ob."]
    assert [part.score_order for part in score.parts] == [0, 1, 2]


def test_initializer_honours_template_overrides() -> None:
    score = build_initialized_score(
        title="Overrides",
        measures=1,
        parts=[
            PartTemplate(
                instrument="horn",
                id="HN1",
                name="Corno I",
                abbreviation="Cor. I",
                soloist=True,
                visible=False,
            )
        ],
    )
    part = score.parts[0]
    assert part.id == "HN1"
    assert part.name == "Corno I"
    assert part.abbreviation == "Cor. I"
    assert part.soloist is True
    assert part.visible is False


def test_initializer_carries_percussion_playback_metadata() -> None:
    score = build_initialized_score(
        title="Percussion",
        measures=1,
        parts=[PartTemplate(instrument="snare-drum")],
    )
    part = score.parts[0]
    assert part.midi_channel == 10
    assert part.midi_unpitched is not None
    assert part.percussion is True


def test_initializer_accepts_part_groups_and_concert_pitch() -> None:
    score = build_initialized_score(
        title="Groups",
        measures=1,
        concert_pitch=True,
        parts=[PartTemplate(instrument="violin", id="V1"), PartTemplate(instrument="viola", id="V2")],
        part_groups=[PartGroupSpec(id="g1", name="Strings", part_ids=["V1", "V2"])],
    )
    assert score.concert_pitch is True
    assert score.part_groups[0].part_ids == ["V1", "V2"]


def test_initializer_records_the_source_measure_range() -> None:
    score = build_initialized_score(
        title="Range",
        measures=3,
        first_measure_number=5,
        parts=[PartTemplate(instrument="flute")],
    )
    assert score.metadata["source_first_measure"] == 5
    assert score.metadata["source_last_measure"] == 7
    assert [m.number for m in score.measure_grid()] == [5, 6, 7]


# -------------------------------------------------------------------- formats
def test_output_format_from_the_extension() -> None:
    assert output_format_for_path(Path("a.pdf")) == "pdf"
    assert output_format_for_path(Path("a.MSCZ")) == "mscz"


def test_output_format_accepts_a_matching_request() -> None:
    assert output_format_for_path(Path("a.pdf"), "pdf") == "pdf"
    assert output_format_for_path(Path("a.pdf"), ".PDF") == "pdf"


def test_output_format_treats_xml_and_musicxml_as_equivalent() -> None:
    assert output_format_for_path(Path("a.xml"), "musicxml") == "xml"
    assert output_format_for_path(Path("a.musicxml"), "xml") == "musicxml"


def test_output_format_rejects_a_mismatch_or_missing_extension() -> None:
    with pytest.raises(ValueError, match="does not match format"):
        output_format_for_path(Path("a.pdf"), "mscz")
    with pytest.raises(ValueError, match="requires a file extension"):
        output_format_for_path(Path("a"))
    with pytest.raises(ValueError, match="cannot be empty"):
        output_format_for_path(Path("a"), ".")


def test_format_without_an_extension_uses_the_request() -> None:
    assert output_format_for_path(Path("a"), "pdf") == "pdf"


# ------------------------------------------------------------------ workspace
def test_workspace_directories_are_created(settings) -> None:
    workspace = ScoreWorkspace(settings)
    for directory in (
        workspace.documents_dir,
        workspace.generated_dir,
        workspace.renders_dir,
        workspace.checkpoints_dir,
        workspace.journal_dir,
    ):
        assert directory.is_dir()


def test_workspace_can_skip_startup_recovery(settings) -> None:
    workspace = ScoreWorkspace(settings, recover=False)
    assert workspace.recovery_report == {"restored": [], "discarded": []}


def test_resolve_document_id_without_an_active_document(settings) -> None:
    from src.errors import DocumentNotFoundError

    workspace = ScoreWorkspace(settings)
    with pytest.raises(DocumentNotFoundError, match="no active document"):
        workspace.resolve_document_id(None)


def test_loading_a_missing_document_reports_clearly(workspace) -> None:
    from src.errors import DocumentNotFoundError

    with pytest.raises(DocumentNotFoundError, match="not found"):
        workspace.load("absent")


def test_load_can_skip_digest_verification(workspace) -> None:
    workspace.create_from_spec(build_score(instruments=["flute"], measures=1, document_id="nd"))
    path = workspace.json_path("nd")
    payload = json.loads(path.read_text())
    payload["subtitle"] = "edited outside the workspace"
    path.write_text(json.dumps(payload))
    score = workspace.load("nd", verify_digest=False)
    assert score.subtitle == "edited outside the workspace"


def test_list_documents_reports_an_unreadable_document(workspace) -> None:
    workspace.create_from_spec(build_score(instruments=["flute"], measures=1, document_id="ok"))
    (workspace.documents_dir / "broken.json").write_text("{ not json")
    documents = {item["document_id"]: item for item in workspace.list_documents()}
    assert documents["ok"]["valid"] is True
    assert documents["broken"]["valid"] is False
    assert "error" in documents["broken"]


def test_checkpoint_listing_reports_a_corrupt_snapshot(workspace) -> None:
    workspace.create_from_spec(build_score(instruments=["flute"], measures=1, document_id="cp"))
    workspace.create_checkpoint("cp", label="good")
    directory = workspace.checkpoints_dir / "cp"
    (directory / "r000001-broken.json").write_text("{ not json")
    listed = {item["name"]: item for item in workspace.list_checkpoints("cp")}
    assert any(item["valid"] for item in listed.values())
    assert listed["r000001-broken.json"]["valid"] is False


def test_checkpoint_listing_is_empty_for_a_fresh_document(workspace) -> None:
    workspace.create_from_spec(build_score(instruments=["flute"], measures=1, document_id="fresh"))
    assert workspace.list_checkpoints("fresh") == []


def test_history_is_empty_without_a_journal(workspace) -> None:
    workspace.create_from_spec(build_score(instruments=["flute"], measures=1, document_id="h"))
    workspace._journal_path("h").unlink()
    assert workspace.history("h") == []


def test_history_skips_corrupt_journal_lines(workspace) -> None:
    workspace.create_from_spec(build_score(instruments=["flute"], measures=1, document_id="hj"))
    path = workspace._journal_path("hj")
    with path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
    assert workspace.history("hj")


def test_checkpoint_label_is_sanitized(workspace) -> None:
    workspace.create_from_spec(build_score(instruments=["flute"], measures=1, document_id="lbl"))
    result = workspace.create_checkpoint("lbl", label="../weird name/!!")
    assert "/" not in result["name"]
    assert ".." not in result["name"]
    empty = workspace.create_checkpoint("lbl", label="   ")
    assert "checkpoint" in empty["name"]


def test_active_document_file_tolerates_corruption(workspace) -> None:
    workspace.create_from_spec(build_score(instruments=["flute"], measures=1, document_id="a"))
    workspace._active_path.write_text("{ not json")
    assert workspace.active_document_id() is None


def test_integrity_report_flags_a_missing_digest(workspace) -> None:
    workspace.create_from_spec(build_score(instruments=["flute"], measures=1, document_id="nodig"))
    (workspace.documents_dir / "nodig.sha256").unlink()
    entry = next(
        item
        for item in workspace.integrity_report()["documents"]
        if item["document_id"] == "nodig"
    )
    assert entry["has_digest"] is False
    assert entry["matches"] is True


def test_json_path_alias_is_stable(workspace) -> None:
    assert workspace._json_path("x") == workspace.json_path("x")
