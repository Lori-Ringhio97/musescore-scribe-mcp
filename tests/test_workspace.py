"""Workspace durability: locking, atomic commits, recovery, checkpoints, quotas."""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from src.errors import (
    DocumentNotFoundError,
    RevisionConflictError,
    ScoreValidationError,
    WorkspaceQuotaError,
)
from src.locking import InterProcessLock, LockTimeout, write_text_durably
from src.models import ScorePatch
from src.score.workspace import ScoreWorkspace
from tests.conftest import build_score, note

ROOT = Path(__file__).resolve().parents[1]


def _create(workspace: ScoreWorkspace, document_id: str = "doc", measures: int = 2):
    return workspace.create_from_spec(
        build_score(instruments=["flute", "piano"], measures=measures, document_id=document_id)
    )


# ------------------------------------------------------------------- locking
def test_interprocess_lock_is_reentrant(tmp_path: Path) -> None:
    lock = InterProcessLock(tmp_path / "l.lock", timeout=1)
    with lock:
        assert lock.held
        with lock:
            assert lock.held
        assert lock.held
    assert not lock.held


def test_interprocess_lock_blocks_another_process(tmp_path: Path) -> None:
    lock_path = tmp_path / "l.lock"
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            textwrap.dedent(
                f"""
                import sys, time
                sys.path.insert(0, {str(ROOT)!r})
                from src.locking import InterProcessLock
                lock = InterProcessLock({str(lock_path)!r}, timeout=5)
                lock.acquire()
                print("held", flush=True)
                time.sleep(5)
                """
            ),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        contender = InterProcessLock(lock_path, timeout=0.4)
        with pytest.raises(LockTimeout):
            contender.acquire()
    finally:
        holder.kill()
        holder.wait(timeout=10)
    # The operating system releases the lock when the holder dies, so a stale
    # lock file never needs manual cleanup.
    recovered = InterProcessLock(lock_path, timeout=5)
    recovered.acquire()
    recovered.release()


def test_durable_write_replaces_atomically(tmp_path: Path) -> None:
    target = tmp_path / "out.json"
    write_text_durably(target, '{"a": 1}')
    assert json.loads(target.read_text()) == {"a": 1}
    write_text_durably(target, '{"a": 2}')
    assert json.loads(target.read_text()) == {"a": 2}
    assert not list(tmp_path.glob(".*tmp"))


# --------------------------------------------------------------- commit basics
def test_create_writes_document_musicxml_and_digest(workspace: ScoreWorkspace) -> None:
    created = _create(workspace)
    assert workspace.json_path(created.document_id).exists()
    assert workspace.musicxml_path(created.document_id).exists()
    digest = workspace.documents_dir / f"{created.document_id}.sha256"
    assert digest.exists()
    payload = json.loads(digest.read_text())
    assert payload["algorithm"] == "sha256"
    assert payload["revision"] == 1


def test_commit_leaves_no_temporary_files(workspace: ScoreWorkspace) -> None:
    created = _create(workspace)
    patch = ScorePatch.model_validate(
        {
            "expected_revision": created.revision,
            "operations": [
                {
                    "op": "upsert_event",
                    "part_id": created.parts[0].id,
                    "measure_number": 1,
                    "event": note("n1", "C", 5).model_dump(mode="json"),
                }
            ],
        }
    )
    workspace.apply_patch(created.document_id, patch)
    leftovers = [
        path.name
        for path in workspace.root.rglob(".*")
        if path.is_file() and (path.name.endswith(".tmp") or path.name.endswith(".bak"))
    ]
    assert leftovers == []


def test_corruption_is_detected_on_load(workspace: ScoreWorkspace) -> None:
    created = _create(workspace)
    path = workspace.json_path(created.document_id)
    payload = json.loads(path.read_text())
    payload["title"] = "Tampered"
    path.write_text(json.dumps(payload))
    with pytest.raises(ScoreValidationError, match="integrity check"):
        workspace.load(created.document_id)
    report = workspace.integrity_report()
    entry = next(item for item in report["documents"] if item["document_id"] == created.document_id)
    assert entry["matches"] is False


def test_integrity_report_is_clean_for_untouched_documents(workspace: ScoreWorkspace) -> None:
    _create(workspace, "clean")
    report = workspace.integrity_report()
    assert report["documents"]
    assert all(item["matches"] for item in report["documents"])


# ------------------------------------------------------------ revision safety
def test_committing_patch_requires_expected_revision(workspace: ScoreWorkspace) -> None:
    created = _create(workspace)
    patch = ScorePatch.model_validate(
        {
            "operations": [
                {
                    "op": "upsert_event",
                    "part_id": created.parts[0].id,
                    "measure_number": 1,
                    "event": note("n1", "C", 5).model_dump(mode="json"),
                }
            ]
        }
    )
    with pytest.raises(RevisionConflictError, match="expected_revision is required"):
        workspace.apply_patch(created.document_id, patch)
    # force is the deliberate escape hatch.
    _, _, committed = workspace.apply_patch(created.document_id, patch, force=True)
    assert committed


def test_dry_run_patch_needs_no_expected_revision(workspace: ScoreWorkspace) -> None:
    created = _create(workspace)
    patch = ScorePatch.model_validate(
        {
            "dry_run": True,
            "operations": [
                {
                    "op": "upsert_event",
                    "part_id": created.parts[0].id,
                    "measure_number": 1,
                    "event": note("n1", "C", 5).model_dump(mode="json"),
                }
            ],
        }
    )
    _, _, committed = workspace.apply_patch(created.document_id, patch)
    assert committed is False
    assert workspace.load(created.document_id).revision == 1


def test_replace_requires_expected_revision(workspace: ScoreWorkspace) -> None:
    created = _create(workspace)
    created.title = "Renamed"
    with pytest.raises(RevisionConflictError, match="expected_revision is required"):
        workspace.replace(created)
    updated, _ = workspace.replace(created, expected_revision=1)
    assert updated.revision == 2
    with pytest.raises(RevisionConflictError, match="Expected revision"):
        workspace.replace(created, expected_revision=1)
    forced, _ = workspace.replace(created, force=True)
    assert forced.revision == 3


def test_failed_patch_commits_nothing(workspace: ScoreWorkspace) -> None:
    created = _create(workspace)
    patch = ScorePatch.model_validate(
        {
            "expected_revision": created.revision,
            "operations": [
                {
                    "op": "upsert_event",
                    "part_id": created.parts[0].id,
                    "measure_number": 1,
                    "event": note("good", "C", 5).model_dump(mode="json"),
                },
                {"op": "delete_event", "part_id": created.parts[0].id,
                 "measure_number": 1, "event_id": "missing"},
            ],
        }
    )
    with pytest.raises(ScoreValidationError):
        workspace.apply_patch(created.document_id, patch)
    reloaded = workspace.load(created.document_id)
    assert reloaded.revision == 1
    assert reloaded.parts[0].measures[0].events == []


# ------------------------------------------------------------------ recovery
def test_recovery_restores_an_interrupted_commit(settings) -> None:
    workspace = ScoreWorkspace(settings)
    created = _create(workspace, "recover")
    path = workspace.json_path(created.document_id)
    good = path.read_text()
    # Simulate a crash between "move target to backup" and "move stage to target".
    backup = path.with_name(f".{path.name}.deadbeef.bak")
    os.replace(path, backup)
    assert not path.exists()
    # Recovery runs at start-up, so constructing the workspace repairs it.
    reopened = ScoreWorkspace(settings)
    assert str(path) in reopened.recovery_report["restored"]
    assert path.read_text() == good
    assert reopened.load("recover").revision == 1


def test_recovery_discards_partial_temporary_files(settings) -> None:
    workspace = ScoreWorkspace(settings)
    created = _create(workspace, "partial")
    path = workspace.json_path(created.document_id)
    stage = path.with_name(f".{path.name}.abc123.tmp")
    stage.write_text("half-written")
    reopened = ScoreWorkspace(settings)
    assert str(stage) in reopened.recovery_report["discarded"]
    assert not stage.exists()
    assert reopened.load("partial").revision == 1


def test_recovery_report_is_exposed_at_startup(settings) -> None:
    workspace = ScoreWorkspace(settings)
    _create(workspace, "startup")
    stage = workspace.documents_dir / ".startup.json.zzz.tmp"
    stage.write_text("junk")
    fresh = ScoreWorkspace(settings)
    assert str(stage) in fresh.recovery_report["discarded"]


def _writer(root: str, document_id: str, marker: str) -> None:
    sys.path.insert(0, str(ROOT))
    from src.config import Settings
    from src.models import ScorePatch
    from src.score.workspace import ScoreWorkspace as WS

    settings = Settings(
        websocket_host="127.0.0.1",
        websocket_port=8765,
        connect_timeout_seconds=1,
        command_timeout_seconds=1,
        max_websocket_payload_bytes=1024 * 1024,
        workspace_dir=Path(root),
        allowed_roots=(Path(root),),
        musescore_executable=None,
        musescore_candidates=(),
        export_timeout_seconds=5,
        live_chunk_measures=2,
        live_max_events_per_chunk=1000,
        log_level="WARNING",
        session_token="token-token-token-token",
        workspace_max_bytes=0,
        workspace_lock_timeout_seconds=30.0,
    )
    workspace = WS(settings, recover=False)
    for attempt in range(40):
        current = workspace.load(document_id)
        patch = ScorePatch.model_validate(
            {
                "expected_revision": current.revision,
                "operations": [
                    {
                        "op": "set_metadata",
                        "fields": {f"writer_{marker}_{attempt}": attempt},
                    }
                ],
            }
        )
        try:
            workspace.apply_patch(document_id, patch)
            return
        except Exception:
            continue
    raise SystemExit(f"writer {marker} never committed")


def test_concurrent_writers_serialize_without_corruption(settings) -> None:
    workspace = ScoreWorkspace(settings)
    _create(workspace, "concurrent")
    context = mp.get_context("spawn")
    processes = [
        context.Process(target=_writer, args=(str(settings.workspace_dir), "concurrent", str(index)))
        for index in range(4)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=120)
    assert all(process.exitcode == 0 for process in processes), [
        process.exitcode for process in processes
    ]
    final = workspace.load("concurrent")
    # Optimistic revisions mean every writer that committed advanced the
    # revision exactly once, and the stored document is still valid.
    assert final.revision == 1 + len(processes)
    writer_keys = {key for key in final.metadata if key.startswith("writer_")}
    assert len(writer_keys) == len(processes)
    assert all(item["matches"] for item in workspace.integrity_report()["documents"])


# ---------------------------------------------------------------- checkpoints
def test_checkpoint_names_never_collide(workspace: ScoreWorkspace) -> None:
    created = _create(workspace, "cp")
    names = {
        workspace.create_checkpoint(created.document_id, label="same")["name"]
        for _ in range(12)
    }
    # Same revision, same label, same second: the identifiers must still differ.
    assert len(names) == 12
    listed = workspace.list_checkpoints(created.document_id)
    assert len(listed) == 12
    assert all(item["valid"] for item in listed)
    assert all(item["sha256"] for item in listed)


def test_checkpoint_ids_are_collision_resistant(workspace: ScoreWorkspace) -> None:
    created = _create(workspace, "cpid")
    first = workspace.create_checkpoint(created.document_id, label="x")
    second = workspace.create_checkpoint(created.document_id, label="x")
    assert first["checkpoint_id"] != second["checkpoint_id"]
    assert len(first["checkpoint_id"]) >= 8


def test_checkpoint_restore_round_trip(workspace: ScoreWorkspace) -> None:
    created = _create(workspace, "cpr")
    checkpoint = workspace.create_checkpoint(created.document_id, label="before")
    patch = ScorePatch.model_validate(
        {
            "expected_revision": created.revision,
            "operations": [
                {
                    "op": "upsert_event",
                    "part_id": created.parts[0].id,
                    "measure_number": 1,
                    "event": note("n1", "C", 5).model_dump(mode="json"),
                }
            ],
        }
    )
    workspace.apply_patch(created.document_id, patch)
    assert workspace.load("cpr").parts[0].measures[0].events
    restored, report = workspace.restore_checkpoint(
        checkpoint["name"], created.document_id, expected_revision=2
    )
    assert report.valid
    assert restored.parts[0].measures[0].events == []
    assert restored.revision == 3


def test_checkpoint_name_must_be_a_plain_file_name(workspace: ScoreWorkspace) -> None:
    created = _create(workspace, "cpt")
    with pytest.raises(ValueError, match="file name"):
        workspace.restore_checkpoint("../escape.json", created.document_id)
    with pytest.raises(DocumentNotFoundError):
        workspace.restore_checkpoint("missing.json", created.document_id)


def test_history_journal_records_every_commit(workspace: ScoreWorkspace) -> None:
    created = _create(workspace, "hist")
    workspace.create_checkpoint(created.document_id, label="mark")
    history = workspace.history(created.document_id)
    actions = [item["action"] for item in history]
    assert "checkpoint" in actions
    assert "commit" in actions
    assert all("process_id" in item for item in history)


# --------------------------------------------------------------------- quotas
def test_quota_is_enforced(make_settings) -> None:
    settings = make_settings(workspace_max_bytes=2048)
    workspace = ScoreWorkspace(settings)
    with pytest.raises(WorkspaceQuotaError, match="quota"):
        workspace.create_from_spec(
            build_score(instruments=["flute"] * 8, measures=40, document_id="big")
        )


def test_quota_disabled_when_zero(make_settings) -> None:
    settings = make_settings(workspace_max_bytes=0)
    workspace = ScoreWorkspace(settings)
    created = workspace.create_from_spec(
        build_score(instruments=["flute"], measures=4, document_id="unbounded")
    )
    assert created.revision == 1


# ------------------------------------------------------------ document ids
@pytest.mark.parametrize(
    "document_id",
    ["", "..", ".hidden", "with space", "a/b", "a\\b", "x" * 200, "nul\x00l"],
)
def test_invalid_document_ids_are_rejected(workspace: ScoreWorkspace, document_id: str) -> None:
    with pytest.raises(ValueError, match="Invalid document id"):
        workspace.json_path(document_id)


def test_delete_removes_every_artifact(workspace: ScoreWorkspace) -> None:
    created = _create(workspace, "gone")
    workspace.create_checkpoint(created.document_id)
    result = workspace.delete(created.document_id)
    assert result["removed"]
    assert not workspace.json_path("gone").exists()
    assert not (workspace.documents_dir / "gone.sha256").exists()
    with pytest.raises(DocumentNotFoundError):
        workspace.delete("gone")


def test_append_measures_must_stay_contiguous(workspace: ScoreWorkspace) -> None:
    created = _create(workspace, "append")
    patch = ScorePatch.model_validate(
        {
            "expected_revision": created.revision,
            "operations": [
                {
                    "op": "append_measures",
                    "measures_by_part": {
                        created.parts[0].id: [{"number": 9}],
                        created.parts[1].id: [{"number": 9}],
                    },
                }
            ],
        }
    )
    with pytest.raises(ScoreValidationError, match="strictly contiguous"):
        workspace.apply_patch(created.document_id, patch)


def test_append_measures_needs_every_part(workspace: ScoreWorkspace) -> None:
    created = _create(workspace, "append2")
    patch = ScorePatch.model_validate(
        {
            "expected_revision": created.revision,
            "operations": [
                {
                    "op": "append_measures",
                    "measures_by_part": {created.parts[0].id: [{"number": 3}]},
                }
            ],
        }
    )
    with pytest.raises(ScoreValidationError, match="every part"):
        workspace.apply_patch(created.document_id, patch)


def test_list_documents_reports_summaries(workspace: ScoreWorkspace) -> None:
    _create(workspace, "one")
    _create(workspace, "two")
    documents = workspace.list_documents()
    assert {item["document_id"] for item in documents} == {"one", "two"}
    assert all(item["valid"] for item in documents)
    assert all(item["bytes"] for item in documents)


def test_active_document_tracking(workspace: ScoreWorkspace) -> None:
    _create(workspace, "first")
    created = _create(workspace, "second")
    assert workspace.active_document_id() == created.document_id
    workspace.set_active("first")
    assert workspace.active_document_id() == "first"
    assert workspace.load().document_id == "first"
    with pytest.raises(DocumentNotFoundError):
        workspace.set_active("missing")


class _Crash(BaseException):
    """A process dying at one step of a commit: nothing after it runs."""


@pytest.mark.parametrize("crash_at", range(1, 16))
def test_a_commit_stopped_at_any_step_leaves_one_whole_revision(
        settings, monkeypatch, crash_at: int) -> None:
    import src.score.workspace as module

    workspace = ScoreWorkspace(settings)
    created = _create(workspace, "crash")
    second = created.model_copy(deep=True)
    second.title = "Second"
    calls = {"count": 0}
    real_replace, real_fsync = os.replace, module.fsync_directory

    def step() -> None:
        calls["count"] += 1
        if calls["count"] == crash_at:
            raise _Crash

    def replace(source, target):  # type: ignore[no-untyped-def]
        step()
        return real_replace(source, target)

    def fsync(directory):  # type: ignore[no-untyped-def]
        step()
        return real_fsync(directory)

    finished = True
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", replace)
        patch.setattr(module, "fsync_directory", fsync)
        try:
            workspace.replace(second, expected_revision=created.revision)
        except _Crash:
            finished = False
    reopened = ScoreWorkspace(settings)
    score = reopened.load("crash")  # the digest agrees with the document
    assert score.revision in (1, 2)
    assert score.title == ("Second" if score.revision == 2 else created.title)
    xml = reopened.musicxml_path("crash").read_text(encoding="utf-8")
    assert f'name="musescore-mcp-revision">{score.revision}<' in xml
    if finished:
        assert score.revision == 2
    assert not list(reopened.root.rglob("*.bak"))
    assert not list(reopened.root.glob(".commit.*"))


def test_an_unfinished_first_commit_leaves_no_half_document(settings, monkeypatch) -> None:
    import src.score.workspace as module

    workspace = ScoreWorkspace(settings)
    real_fsync = module.fsync_directory
    calls = {"count": 0}

    def fsync(directory):  # type: ignore[no-untyped-def]
        calls["count"] += 1
        if calls["count"] == 1:  # every file in place, the intent not yet gone
            raise _Crash
        return real_fsync(directory)

    with monkeypatch.context() as patch:
        patch.setattr(module, "fsync_directory", fsync)
        with pytest.raises(_Crash):
            _create(workspace, "fresh")
    reopened = ScoreWorkspace(settings)
    assert not reopened.json_path("fresh").exists()
    assert not reopened.musicxml_path("fresh").exists()


# ----------------------------------------------------------- deleting a bar
def test_deleting_a_bar_keeps_what_it_changed_for_the_bars_after_it(
        workspace: ScoreWorkspace) -> None:
    """Bar 2 turns to 3/4, two sharps, the bass clef and the piccolo; it is deleted.

    Bars 3 and 4 were in 3/4, and still are: dropped with bar 2, the change of
    metre left them in 4/4 and neither added up any more. A bar that makes its
    own change keeps it, and nothing is repeated where it changes nothing.
    """
    from src.models import (
        ClefSpec,
        EventSpec,
        InstrumentChangeSpec,
        KeySignatureSpec,
        PitchSpec,
        TimeSignatureSpec,
    )

    score = build_score(instruments=["flute", "piano"], measures=4, document_id="carry")
    flute, piano = score.parts
    for part in score.parts:
        part.measures[1].time = TimeSignatureSpec(beats="3", beat_type=4)
        part.measures[1].key = KeySignatureSpec(fifths=2)
        for measure in part.measures[1:]:
            measure.events = [EventSpec(id=f"{part.id}-{measure.number}-{staff}", kind="note",
                                        duration="3/4", notated_duration="1/2", dots=1,
                                        staff=staff, pitches=[PitchSpec(step="D", octave=4)])
                              for staff in range(1, part.staves + 1)]
    flute.measures[1].clefs = [ClefSpec(sign="F", line=4)]
    flute.measures[1].instrument_changes = [InstrumentChangeSpec(
        id="picc", offset="1/4", instrument_id="piccolo", instrument_name="Piccolo")]
    piano.measures[1].clefs = [ClefSpec(sign="G", line=2, staff=2, offset="1/4")]
    piano.measures[2].key = KeySignatureSpec(fifths=-1)
    workspace.create_from_spec(score)

    current = workspace.load("carry")
    patch = ScorePatch.model_validate({"expected_revision": current.revision, "operations": [
        {"op": "delete_measure", "measure_number": 2}]})
    updated, report, _ = workspace.apply_patch("carry", patch)

    assert report.valid, [item.message for item in report.errors]
    flute, piano = updated.parts
    for part in (flute, piano):
        assert part.measures[1].time == TimeSignatureSpec(beats="3", beat_type=4)
        assert part.measures[2].time is None
    assert flute.measures[1].key == KeySignatureSpec(fifths=2)
    assert piano.measures[1].key == KeySignatureSpec(fifths=-1)   # its own
    assert [(clef.sign, clef.staff, clef.offset) for clef in flute.measures[1].clefs] == [
        ("F", 1, None)]
    # the left hand's clef changed inside the deleted bar: the next bar opens in it
    assert [(clef.sign, clef.staff, clef.offset) for clef in piano.measures[1].clefs] == [
        ("G", 2, None)]
    assert [(change.instrument_id, change.offset)
            for change in flute.measures[1].instrument_changes] == [("piccolo", "0/1")]
    assert piano.measures[1].instrument_changes == []
