"""Persistent canonical score workspace and atomic patch engine.

Durability model
----------------

Every mutation runs inside an interprocess lock, so concurrent MCP clients
serialize instead of interleaving. A commit stages all files and flushes each
one to stable storage, records what it is about to replace in an intent file,
moves every old file aside as a ``.bak``, renames the staged files into place,
flushes the directories, and only then deletes the intent: that deletion is
the moment the new revision exists. :meth:`ScoreWorkspace.recover`, which runs
at start-up, rolls back every commit whose intent is still there - each old
file is put back and each file the commit created is removed - so a crash
leaves either the previous revision or the new one, never a mixture. Leftover
``.tmp`` files are removed, and a ``.bak`` with no intent belongs to a commit
that finished and is discarded.

Every committed document is accompanied by a ``.sha256`` sidecar so corruption
is detected on load rather than surfacing as a confusing schema error.
Checkpoints are named with a UUID, so two checkpoints created in the same
second with the same label can never collide.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..config import Settings
from ..errors import (
    DocumentNotFoundError,
    RevisionConflictError,
    ScoreValidationError,
    WorkspaceQuotaError,
)
from ..locking import InterProcessLock, fsync_directory, write_text_durably
from ..models import (
    ClefSpec,
    KeySignatureSpec,
    MeasureSpec,
    PartSpec,
    ScorePatch,
    ScoreSpec,
    TimeSignatureSpec,
    normalize_measure_identity,
    parse_fraction,
)
from ..models.patch import (
    STRUCTURAL_OPERATIONS,
    AddPartOperation,
    AppendMeasuresOperation,
    DeleteDirectionOperation,
    DeleteEventOperation,
    DeleteFiguredBassOperation,
    DeleteHarmonyOperation,
    DeleteInstrumentChangeOperation,
    DeleteMeasureOperation,
    DeletePartOperation,
    InsertMeasuresOperation,
    RenumberMeasuresOperation,
    ReplaceMeasureOperation,
    ReplacePartOperation,
    SetMeasureFieldsOperation,
    SetMetadataOperation,
    UpsertDirectionOperation,
    UpsertEventOperation,
    UpsertFiguredBassOperation,
    UpsertHarmonyOperation,
    UpsertInstrumentChangeOperation,
)
from .musicxml import score_to_musicxml, subset_score
from .normalize import normalize_score
from .validator import ValidationReport, validate_score

_ID_ALPHABET = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-"
)


def _digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class ScoreWorkspace:
    """Store canonical JSON and deterministic MusicXML with durable commits."""

    def __init__(self, settings: Settings | None = None, *, recover: bool = True) -> None:
        self.settings = settings or Settings.from_env()
        self.root = self.settings.workspace_dir
        self.documents_dir = self.root / "documents"
        self.generated_dir = self.root / "generated"
        self.renders_dir = self.root / "renders"
        self.checkpoints_dir = self.root / "checkpoints"
        self.journal_dir = self.root / "journal"
        for directory in (
            self.documents_dir,
            self.generated_dir,
            self.renders_dir,
            self.checkpoints_dir,
            self.journal_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self._active_path = self.root / "active.json"
        self._lock = InterProcessLock(
            self.root / ".workspace.lock",
            timeout=self.settings.workspace_lock_timeout_seconds,
        )
        self.recovery_report: dict[str, Any] = {"restored": [], "discarded": []}
        if recover:
            self.recovery_report = self.recover()

    # ------------------------------------------------------------- recovery
    def _intent_path(self, token: str) -> Path:
        return self.root / f".commit.{token}.intent"

    def _roll_back(self, intent: Path, restored: list[str], discarded: list[str]) -> None:
        """Undo the commit an intent file describes: the old files back, the new ones gone."""
        token = intent.name[len(".commit."):-len(".intent")]
        try:
            payload = json.loads(intent.read_text(encoding="utf-8"))
            targets = payload["targets"]
        except (OSError, ValueError, KeyError, TypeError):
            targets = []
        root = self.root.resolve()
        for item in targets:
            try:
                target = (self.root / str(item["path"])).resolve()
                existed = bool(item["existed"])
            except (KeyError, TypeError, OSError):
                continue
            if root not in target.parents:
                continue
            backup = target.with_name(f".{target.name}.{token}.bak")
            try:
                if backup.exists():
                    os.replace(backup, target)
                    restored.append(str(target))
                elif not existed and target.exists():
                    # made by the unfinished commit, so not part of the revision before it
                    target.unlink()
                    discarded.append(str(target))
                fsync_directory(target.parent)
            except OSError:
                pass
        try:
            intent.unlink()
            fsync_directory(intent.parent)
        except OSError:
            pass

    def recover(self) -> dict[str, Any]:
        """Repair a workspace left inconsistent by an interrupted commit.

        A commit whose intent file is still there did not finish, wherever it
        stopped: every file it replaced is put back from its ``.bak`` and every
        file it created is removed, which is the previous revision. A ``.bak``
        with no intent was left by a commit that finished and is discarded
        (or, from a commit made before intents were written, moved back if its
        target is missing). A ``.tmp`` file is always incomplete and is
        discarded.
        """
        restored: list[str] = []
        discarded: list[str] = []
        with self._lock():
            for intent in sorted(self.root.glob(".commit.*.intent")):
                self._roll_back(intent, restored, discarded)
            for directory in (self.root, self.documents_dir, self.generated_dir, self.checkpoints_dir):
                if not directory.exists():
                    continue
                for path in sorted(directory.rglob(".*")):
                    if not path.is_file():
                        continue
                    name = path.name
                    if name.endswith(".tmp"):
                        try:
                            path.unlink()
                            discarded.append(str(path))
                        except OSError:
                            pass
                    elif name.endswith(".bak"):
                        target = self._backup_target(path)
                        try:
                            if target is not None and not target.exists():
                                os.replace(path, target)
                                fsync_directory(target.parent)
                                restored.append(str(target))
                            else:
                                path.unlink()
                                discarded.append(str(path))
                        except OSError:
                            pass
        return {"restored": restored, "discarded": discarded}

    @staticmethod
    def _backup_target(path: Path) -> Path | None:
        # Backups are named ".<target-name>.<token>.bak".
        stem = path.name
        if not stem.startswith(".") or not stem.endswith(".bak"):
            return None
        middle = stem[1:-4]
        if "." not in middle:
            return None
        target_name = middle.rsplit(".", 1)[0]
        if not target_name:
            return None
        return path.with_name(target_name)

    # ---------------------------------------------------------- identifiers
    @staticmethod
    def _validate_document_id(document_id: str) -> str:
        if (
            not document_id
            or len(document_id) > 128
            or any(char not in _ID_ALPHABET for char in document_id)
            or document_id in {".", ".."}
            or document_id.startswith(".")
        ):
            raise ValueError(
                "Invalid document id; use letters, digits, '_', '.', or '-' "
                "and do not start with '.'"
            )
        return document_id

    def json_path(self, document_id: str) -> Path:
        return self.documents_dir / f"{self._validate_document_id(document_id)}.json"

    def _json_path(self, document_id: str) -> Path:
        """Alias of :meth:`json_path`."""
        return self.json_path(document_id)

    def _digest_path(self, document_id: str) -> Path:
        return self.documents_dir / f"{self._validate_document_id(document_id)}.sha256"

    def musicxml_path(self, document_id: str) -> Path:
        return self.generated_dir / f"{self._validate_document_id(document_id)}.musicxml"

    # ---------------------------------------------------------------- quotas
    def _enforce_quota(self, additional_bytes: int) -> None:
        limit = self.settings.workspace_max_bytes
        if limit <= 0:
            return
        total = 0
        for path in self.root.rglob("*"):
            if path.is_file():
                try:
                    total += path.stat().st_size
                except OSError:
                    continue
        if total + additional_bytes > limit:
            raise WorkspaceQuotaError(
                "The canonical workspace quota would be exceeded; raise "
                "MUSESCORE_MCP_WORKSPACE_MAX_BYTES or remove old documents.",
                details={
                    "workspace_bytes": total,
                    "requested_bytes": additional_bytes,
                    "limit_bytes": limit,
                },
            )

    # ---------------------------------------------------------- commit core
    def _atomic_text_commit(self, payloads: dict[Path, str]) -> None:
        """Replace several files as one rollback-capable durable transaction.

        The intent file is written before anything is moved and deleted once
        everything is in place; until then :meth:`recover` treats the commit as
        unfinished and rolls it back. Every old file is moved aside before the
        first new one goes in, so a commit stopped anywhere is undone whole.
        """
        token = uuid.uuid4().hex
        staged: dict[Path, Path] = {}
        backups: dict[Path, Path] = {}
        touched: list[Path] = []
        intent = self._intent_path(token)
        committed = False
        try:
            for target, content in payloads.items():
                target.parent.mkdir(parents=True, exist_ok=True)
                stage = target.with_name(f".{target.name}.{token}.tmp")
                with stage.open("w", encoding="utf-8", newline="") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                staged[target] = stage

            existed = {target: target.exists() for target in payloads}
            write_text_durably(intent, json.dumps({
                "token": token,
                "targets": [{"path": os.path.relpath(target, self.root),
                             "existed": existed[target]} for target in payloads],
            }) + "\n")
            for target in payloads:
                if existed[target]:
                    backup = target.with_name(f".{target.name}.{token}.bak")
                    os.replace(target, backup)
                    backups[target] = backup
            for target in payloads:
                touched.append(target)
                os.replace(staged[target], target)
            for directory in {target.parent for target in payloads}:
                fsync_directory(directory)
            # the commit point: with the intent gone, the new revision stands
            intent.unlink()
            fsync_directory(intent.parent)
            committed = True
        except Exception:
            for target in reversed(list(payloads)):
                if target in touched:
                    try:
                        if target.exists():
                            target.unlink()
                    except OSError:
                        pass
                recorded_backup = backups.get(target)
                if recorded_backup is not None and recorded_backup.exists():
                    try:
                        os.replace(recorded_backup, target)
                    except OSError:
                        pass
            try:
                if intent.exists():
                    intent.unlink()
            except OSError:
                pass
            raise
        finally:
            for stage in staged.values():
                try:
                    if stage.exists():
                        stage.unlink()
                except OSError:
                    pass
            if committed:
                for backup in backups.values():
                    try:
                        if backup.exists():
                            backup.unlink()
                    except OSError:
                        pass

    def _atomic_json_write(self, path: Path, payload: Any) -> None:
        self._atomic_text_commit(
            {path: json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"}
        )

    def _write_score(self, score: ScoreSpec) -> None:
        try:
            json_content = (
                json.dumps(
                    score.model_dump(mode="json"),
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=False,
                )
                + "\n"
            )
            musicxml_content = score_to_musicxml(score)
            active_content = (
                json.dumps({"document_id": score.document_id}, ensure_ascii=False, indent=2) + "\n"
            )
        except Exception as exc:
            raise ScoreValidationError(
                "Score cannot be serialized; no files were changed.",
                details=str(exc),
            ) from exc

        digest_content = (
            json.dumps(
                {
                    "algorithm": "sha256",
                    "document": _digest(json_content),
                    "musicxml": _digest(musicxml_content),
                    "revision": score.revision,
                    "written_at": datetime.now(timezone.utc).isoformat(),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        self._enforce_quota(
            len(json_content.encode()) + len(musicxml_content.encode()) + len(digest_content.encode())
        )
        self._atomic_text_commit(
            {
                self.json_path(score.document_id): json_content,
                self.musicxml_path(score.document_id): musicxml_content,
                self._digest_path(score.document_id): digest_content,
                self._active_path: active_content,
            }
        )
        self._append_journal(score, action="commit")

    # --------------------------------------------------------------- journal
    def _journal_path(self, document_id: str) -> Path:
        return self.journal_dir / f"{self._validate_document_id(document_id)}.jsonl"

    def _append_journal(
        self, score: ScoreSpec, *, action: str, details: dict[str, Any] | None = None
    ) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "document_id": score.document_id,
            "revision": score.revision,
            "action": action,
            "process_id": os.getpid(),
            "details": details or {},
        }
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
        path = self._journal_path(score.document_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Append-only writes are flushed so the journal survives a crash that
        # happens between two commits.
        with path.open("a", encoding="utf-8", newline="") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())

    # ----------------------------------------------------------- checkpoints
    @staticmethod
    def _safe_label(label: str | None) -> str:
        if not label:
            return "checkpoint"
        cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in label.strip())
        return cleaned[:64].strip("-.") or "checkpoint"

    def create_checkpoint(
        self, document_id: str | None = None, *, label: str | None = None
    ) -> dict[str, Any]:
        """Write an immutable snapshot named with a collision-resistant id."""
        with self._lock():
            score = self.load(document_id)
            directory = self.checkpoints_dir / self._validate_document_id(score.document_id)
            directory.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            # The UUID suffix is what makes two checkpoints created in the same
            # second, at the same revision, with the same label distinct.
            token = uuid.uuid4().hex[:12]
            name = f"r{score.revision:06d}-{stamp}-{self._safe_label(label)}-{token}.json"
            path = directory / name
            payload = score.model_dump(mode="json")
            content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            self._enforce_quota(len(content.encode()))
            write_text_durably(path, content)
            self._append_journal(
                score,
                action="checkpoint",
                details={"name": name, "label": label, "checkpoint_id": token},
            )
            return {
                "document_id": score.document_id,
                "revision": score.revision,
                "name": name,
                "checkpoint_id": token,
                "label": label,
                "path": str(path),
                "sha256": _digest(content),
            }

    def list_checkpoints(self, document_id: str | None = None) -> list[dict[str, Any]]:
        resolved = self.resolve_document_id(document_id)
        directory = self.checkpoints_dir / resolved
        if not directory.exists():
            return []
        result: list[dict[str, Any]] = []
        for path in sorted(directory.glob("*.json"), reverse=True):
            try:
                text = path.read_text(encoding="utf-8")
                score = ScoreSpec.model_validate_json(text)
                result.append(
                    {
                        "name": path.name,
                        "revision": score.revision,
                        "path": str(path),
                        "bytes": path.stat().st_size,
                        "sha256": _digest(text),
                        "valid": True,
                    }
                )
            except Exception as exc:
                result.append(
                    {"name": path.name, "path": str(path), "valid": False, "error": str(exc)}
                )
        return result

    def restore_checkpoint(
        self,
        checkpoint_name: str,
        document_id: str | None = None,
        *,
        expected_revision: int | None = None,
        strict_rhythm: bool = False,
        force: bool = False,
    ) -> tuple[ScoreSpec, ValidationReport]:
        with self._lock():
            resolved = self.resolve_document_id(document_id)
            if Path(checkpoint_name).name != checkpoint_name:
                raise ValueError(
                    "checkpoint_name must be a file name returned by list_checkpoints"
                )
            path = self.checkpoints_dir / resolved / checkpoint_name
            if not path.exists():
                raise DocumentNotFoundError(f"Checkpoint not found: {checkpoint_name}")
            snapshot = ScoreSpec.model_validate_json(path.read_text(encoding="utf-8"))
            snapshot.document_id = resolved
            restored, report = self.replace(
                snapshot,
                expected_revision=expected_revision,
                strict_rhythm=strict_rhythm,
                dry_run=False,
                force=force,
            )
            self._append_journal(
                restored, action="restore_checkpoint", details={"name": checkpoint_name}
            )
            return restored, report

    def history(self, document_id: str | None = None, *, limit: int = 100) -> list[dict[str, Any]]:
        resolved = self.resolve_document_id(document_id)
        path = self._journal_path(resolved)
        if not path.exists():
            return []
        entries: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries[-max(1, min(limit, 1000)) :][::-1]

    # ------------------------------------------------------------ active doc
    def set_active(self, document_id: str) -> None:
        resolved = self._validate_document_id(document_id)
        with self._lock():
            if not self.json_path(resolved).exists():
                raise DocumentNotFoundError(f"Score document not found: {resolved}")
            self._atomic_json_write(self._active_path, {"document_id": resolved})

    def active_document_id(self) -> str | None:
        if not self._active_path.exists():
            return None
        try:
            payload = json.loads(self._active_path.read_text(encoding="utf-8"))
            document_id = payload.get("document_id")
            return str(document_id) if document_id else None
        except (OSError, json.JSONDecodeError):
            return None

    def resolve_document_id(self, document_id: str | None) -> str:
        resolved = document_id or self.active_document_id()
        if not resolved:
            raise DocumentNotFoundError(
                "No score document was specified and the workspace has no active document."
            )
        return self._validate_document_id(resolved)

    # ------------------------------------------------------------- creation
    @staticmethod
    def _parse_time_signature(value: str) -> TimeSignatureSpec:
        try:
            beats, beat_type = value.split("/", 1)
            return TimeSignatureSpec(beats=beats, beat_type=int(beat_type))
        except (ValueError, ValidationError) as exc:
            raise ValueError("time_signature must look like '4/4' or '3+2/8'") from exc

    def create(
        self,
        *,
        title: str,
        measures: int,
        first_measure_number: int = 1,
        time_signature: str = "4/4",
        key_fifths: int = 0,
        key_mode: str = "major",
        part_name: str = "Instrument",
        part_abbreviation: str = "Inst.",
        musescore_instrument_id: str = "piano",
        musicxml_instrument_id: str | None = "keyboard.piano",
        instrument_sound: str | None = "keyboard.piano",
        midi_program: int | None = 1,
        divisions: int = 480,
        composer: str | None = None,
        document_id: str | None = None,
    ) -> ScoreSpec:
        """Create a generic one-part document."""
        if measures < 1 or measures > 10000:
            raise ValueError("measures must be between 1 and 10000")
        if first_measure_number < 0 or first_measure_number > 100000:
            raise ValueError("first_measure_number must be between 0 and 100000")
        last_measure_number = first_measure_number + measures - 1
        if last_measure_number > 100000:
            raise ValueError("the final measure number must not exceed 100000")

        score = ScoreSpec(
            document_id=document_id or f"score-{uuid.uuid4().hex[:12]}",
            title=title,
            composer=composer,
            divisions=divisions,
            default_time=self._parse_time_signature(time_signature),
            default_key=KeySignatureSpec(fifths=key_fifths, mode=key_mode),
            default_clefs=[ClefSpec(sign="G", line=2, staff=1)],
            parts=[
                PartSpec(
                    id="P1",
                    name=part_name,
                    abbreviation=part_abbreviation,
                    instrument_name=part_name,
                    instrument_sound=instrument_sound,
                    musescore_instrument_id=musescore_instrument_id,
                    musicxml_instrument_id=musicxml_instrument_id,
                    midi_channel=1,
                    midi_program=midi_program,
                    staves=1,
                    measures=[
                        MeasureSpec(number=index)
                        for index in range(first_measure_number, last_measure_number + 1)
                    ],
                )
            ],
            metadata={
                "status": "draft",
                "created_by": "musescore-scribe-mcp",
                "source_type": "score-transcription",
                "source_first_measure": first_measure_number,
                "source_last_measure": last_measure_number,
            },
        )
        return self.create_from_spec(score)

    def create_from_spec(self, score: ScoreSpec, *, strict_rhythm: bool = False) -> ScoreSpec:
        """Create a canonical part, chamber score, or full score from ``ScoreSpec``."""
        candidate = score.model_copy(deep=True)
        candidate.revision = 1
        normalize_measure_identity(candidate)
        normalize_score(candidate)
        report = validate_score(candidate, strict_rhythm=strict_rhythm)
        if report.errors:
            raise ScoreValidationError(
                "Score creation failed validation.", details=report.as_dict()
            )
        with self._lock():
            path = self.json_path(candidate.document_id)
            if path.exists():
                raise FileExistsError(f"Score document already exists: {candidate.document_id}")
            self._write_score(candidate)
        return candidate

    # ---------------------------------------------------------------- loading
    def load(self, document_id: str | None = None, *, verify_digest: bool = True) -> ScoreSpec:
        resolved = self.resolve_document_id(document_id)
        path = self.json_path(resolved)
        if not path.exists():
            raise DocumentNotFoundError(f"Score document not found: {resolved}")
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ScoreValidationError(
                f"Stored score document cannot be read: {resolved}", details=str(exc)
            ) from exc
        if verify_digest:
            expected = self._expected_digest(resolved)
            if expected is not None and expected != _digest(text):
                raise ScoreValidationError(
                    f"Stored score document {resolved} failed its SHA-256 integrity "
                    "check. Restore a checkpoint with restore_score_checkpoint.",
                    details={
                        "document_id": resolved,
                        "path": str(path),
                        "expected_sha256": expected,
                        "actual_sha256": _digest(text),
                    },
                )
        try:
            score = ScoreSpec.model_validate_json(text)
        except ValidationError as exc:
            raise ScoreValidationError(
                f"Stored score document is invalid: {resolved}", details=str(exc)
            ) from exc
        return normalize_measure_identity(score)

    def _expected_digest(self, document_id: str) -> str | None:
        path = self._digest_path(document_id)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        value = payload.get("document")
        return str(value) if value else None

    def list_documents(self) -> list[dict[str, Any]]:
        active = self.active_document_id()
        documents: list[dict[str, Any]] = []
        paths = sorted(
            self.documents_dir.glob("*.json"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for path in paths:
            try:
                score = self.load(path.stem)
            except Exception as exc:
                documents.append(
                    {
                        "document_id": path.stem,
                        "path": str(path),
                        "valid": False,
                        "error": str(exc),
                        "active": path.stem == active,
                    }
                )
                continue
            item = score.summary()
            item.update(
                {
                    "valid": True,
                    "active": score.document_id == active,
                    "json_path": str(path),
                    "musicxml_path": str(self.musicxml_path(score.document_id)),
                    "bytes": path.stat().st_size,
                }
            )
            documents.append(item)
        return documents

    # -------------------------------------------------------------- replace
    def replace(
        self,
        score: ScoreSpec,
        *,
        expected_revision: int | None = None,
        strict_rhythm: bool = False,
        dry_run: bool = False,
        force: bool = False,
    ) -> tuple[ScoreSpec, ValidationReport]:
        """Replace a whole canonical score with optimistic revision checking.

        ``expected_revision`` is required for an existing document unless
        ``force`` is set, so a concurrent writer cannot be overwritten by
        accident.
        """
        with self._lock():
            path = self.json_path(score.document_id)
            if path.exists():
                current = self.load(score.document_id)
                if expected_revision is None and not force:
                    raise RevisionConflictError(
                        "expected_revision is required when replacing an existing "
                        "document. Pass the current revision, or force=true to "
                        "overwrite deliberately.",
                        details={
                            "document_id": score.document_id,
                            "current_revision": current.revision,
                        },
                    )
                if expected_revision is not None and current.revision != expected_revision:
                    raise RevisionConflictError(
                        f"Expected revision {expected_revision}, found {current.revision}.",
                        details={
                            "document_id": score.document_id,
                            "current_revision": current.revision,
                        },
                    )
                candidate = score.model_copy(deep=True)
                candidate.revision = current.revision + 1
            else:
                if expected_revision not in (None, 0, 1):
                    raise RevisionConflictError(
                        f"Cannot create a new document at expected revision {expected_revision}."
                    )
                candidate = score.model_copy(deep=True)
                candidate.revision = 1

            normalize_measure_identity(candidate)
            normalize_score(candidate)
            try:
                candidate = ScoreSpec.model_validate(candidate.model_dump(mode="python"))
            except ValidationError as exc:
                raise ScoreValidationError(
                    "Score replacement produced an invalid schema.", details=str(exc)
                ) from exc
            report = validate_score(candidate, strict_rhythm=strict_rhythm)
            if report.errors:
                raise ScoreValidationError(
                    "Score replacement failed validation.", details=report.as_dict()
                )
            if not dry_run:
                self._write_score(candidate)
            return candidate, report

    # ------------------------------------------------------------ operations
    @staticmethod
    def _find_part(score: ScoreSpec, part_id: str) -> PartSpec:
        for part in score.parts:
            if part.id == part_id:
                return part
        raise ScoreValidationError(f"Unknown part id: {part_id}")

    @staticmethod
    def _resolve_index(score: ScoreSpec, operation: Any) -> int:
        try:
            return operation.resolve_index(score)
        except (KeyError, ValueError) as exc:
            raise ScoreValidationError(str(exc), details=operation.describe()) from exc

    def _addressed_measure(self, score: ScoreSpec, operation: Any) -> tuple[PartSpec, MeasureSpec]:
        part = self._find_part(score, operation.part_id)
        index = self._resolve_index(score, operation)
        if index > len(part.measures):
            raise ScoreValidationError(
                f"Part {part.id} has no measure at physical index {index}",
                details=operation.describe(),
            )
        return part, part.measures[index - 1]

    @staticmethod
    def _aligned_part(score: ScoreSpec, part: PartSpec) -> PartSpec:
        replacement = part.model_copy(deep=True)
        grid = score.measure_grid()
        expected = [measure.identity_key() for measure in grid]
        if not replacement.measures:
            replacement.measures = [
                MeasureSpec(
                    stable_id=measure.stable_id,
                    number=measure.number,
                    display_number=measure.display_number,
                    logical_number=measure.logical_number,
                    implicit=measure.implicit,
                )
                for measure in grid
            ]
            return replacement
        if [measure.identity_key() for measure in replacement.measures] != expected:
            raise ScoreValidationError(
                "Added or replaced parts must contain the same measure numbers and "
                "labels as the score.",
                details={"expected_measures": [list(item) for item in expected]},
            )
        for measure, reference in zip(replacement.measures, grid, strict=True):
            measure.stable_id = reference.stable_id
        return replacement

    @staticmethod
    def _carry_changes_past(score: ScoreSpec, part: PartSpec, index: int) -> None:
        """Give the bar after the one at ``index`` what that bar changes.

        A bar can change the metre, the key, a clef or the instrument for every
        bar after it. Deleted with it, the change would be lost and the bars
        that followed read in what came before: a 3/4 passage whose first bar
        is deleted becomes 4/4, and no longer adds up. The next bar takes the
        change over, unless it makes one of its own or what stood before the
        deleted bar is the same anyway.
        """
        if index >= len(part.measures):
            return
        deleted, following = part.measures[index - 1], part.measures[index]

        def in_force(measures: list[MeasureSpec]) -> tuple[
                TimeSignatureSpec, KeySignatureSpec, dict[int, ClefSpec]]:
            time = score.default_time
            key = part.default_key or score.default_key
            clefs = {clef.staff: clef for clef in part.default_clefs or score.default_clefs}
            for measure in measures:
                time = measure.time or time
                key = measure.key or key
                for clef in sorted(measure.clefs,
                                   key=lambda item: parse_fraction(item.offset or "0/1")):
                    clefs[clef.staff] = clef
            return time, key, clefs

        def drawn(clef: ClefSpec | None) -> tuple[Any, ...] | None:
            return None if clef is None else (clef.sign, clef.line, clef.octave_change)

        before_time, before_key, before_clefs = in_force(part.measures[: index - 1])
        after_time, after_key, after_clefs = in_force(part.measures[:index])
        if following.time is None and after_time != before_time:
            following.time = after_time.model_copy(deep=True)
        if following.key is None and after_key != before_key:
            following.key = after_key.model_copy(deep=True)
        opening = {clef.staff for clef in following.clefs if clef.offset is None}
        for staff, clef in sorted(after_clefs.items()):
            if staff not in opening and drawn(clef) != drawn(before_clefs.get(staff)):
                following.clefs.insert(0, clef.model_copy(update={"offset": None}, deep=True))
        # the instrument the player last took up in the deleted bar, on each staff
        taken: dict[int, Any] = {}
        for change in sorted(deleted.instrument_changes,
                             key=lambda item: parse_fraction(item.offset)):
            taken[change.staff] = change
        starting = {change.staff for change in following.instrument_changes
                    if parse_fraction(change.offset) == 0}
        ids = {change.id for change in following.instrument_changes}
        for staff, change in sorted(taken.items()):
            if staff in starting:
                continue
            following.instrument_changes.insert(0, change.model_copy(deep=True, update={
                "offset": "0/1",
                "id": change.id if change.id not in ids else f"{change.id}-moved"}))

    @staticmethod
    def _clean_part_groups(score: ScoreSpec) -> None:
        """Drop deleted parts from groups, in place.

        A group that loses its only members is removed. A group left with a
        non-contiguous selection is also removed, because a bracket over
        non-adjacent staves is not representable.
        """
        known = [part.id for part in score.parts]
        positions = {part_id: index for index, part_id in enumerate(known)}
        survivors = []
        for group in score.part_groups:
            kept = [part_id for part_id in group.part_ids if part_id in positions]
            if not kept:
                continue
            ordered = sorted(positions[part_id] for part_id in kept)
            if ordered != list(range(ordered[0], ordered[-1] + 1)):
                continue
            group.part_ids.clear()
            group.part_ids.extend(kept)
            survivors.append(group)
        score.part_groups.clear()
        score.part_groups.extend(survivors)

    def _apply_operation(self, score: ScoreSpec, operation: Any) -> None:
        if isinstance(operation, SetMetadataOperation):
            protected = {"schema_version", "document_id", "revision", "parts", "part_groups"}
            invalid = protected.intersection(operation.fields)
            if invalid:
                raise ScoreValidationError(
                    f"set_metadata cannot modify protected fields: {sorted(invalid)}"
                )
            known_fields = set(ScoreSpec.model_fields)
            for key, value in operation.fields.items():
                if key in known_fields:
                    setattr(score, key, value)
                else:
                    score.metadata[key] = value
            return

        if isinstance(operation, AddPartOperation):
            if any(part.id == operation.part.id for part in score.parts):
                raise ScoreValidationError(f"Part already exists: {operation.part.id}")
            score.parts.append(self._aligned_part(score, operation.part))
            return

        if isinstance(operation, ReplacePartOperation):
            for index, part in enumerate(score.parts):
                if part.id == operation.part_id:
                    aligned_part = self._aligned_part(score, operation.part)
                    if aligned_part.id != operation.part_id:
                        raise ScoreValidationError("replace_part cannot change the part id")
                    score.parts[index] = aligned_part
                    return
            raise ScoreValidationError(f"Unknown part id: {operation.part_id}")

        if isinstance(operation, DeletePartOperation):
            remaining = [part for part in score.parts if part.id != operation.part_id]
            if len(remaining) == len(score.parts):
                raise ScoreValidationError(f"Unknown part id: {operation.part_id}")
            if not remaining:
                raise ScoreValidationError("A score must retain at least one part")
            # The lists are mutated in place. Re-assigning them would run the
            # score validator against an intermediate state in which a part
            # group still references the part being removed.
            index = next(
                position
                for position, part in enumerate(score.parts)
                if part.id == operation.part_id
            )
            del score.parts[index]
            self._clean_part_groups(score)
            return

        if isinstance(operation, AppendMeasuresOperation):
            score_part_ids = {part.id for part in score.parts}
            if set(operation.measures_by_part) != score_part_ids:
                raise ScoreValidationError(
                    "append_measures must provide measures for every part.",
                    details={
                        "expected_part_ids": sorted(score_part_ids),
                        "received_part_ids": sorted(operation.measures_by_part),
                    },
                )
            expected_keys: list[tuple[int, str]] | None = None
            for part in score.parts:
                additions = [
                    item.model_copy(deep=True) for item in operation.measures_by_part[part.id]
                ]
                if not additions:
                    raise ScoreValidationError("append_measures requires at least one measure")
                keys = [item.identity_key() for item in additions]
                if expected_keys is None:
                    expected_keys = keys
                elif keys != expected_keys:
                    raise ScoreValidationError(
                        "Appended measure numbers and labels must align across all parts"
                    )
                last_number = part.measures[-1].number if part.measures else -1
                numbers = [item.number for item in additions]
                # Numbering may legitimately repeat for a split label such as
                # "1a", so appended measures must be non-decreasing and must not
                # skip a number. A skipped number is almost always a mistake.
                previous = last_number
                for item in additions:
                    if item.number < previous:
                        raise ScoreValidationError(
                            "Appended measure numbers must not decrease.",
                            details={
                                "part_id": part.id,
                                "previous_number": previous,
                                "received_number": item.number,
                            },
                        )
                    if item.number > previous + 1:
                        raise ScoreValidationError(
                            "Appended measures must be strictly contiguous after the "
                            "current final measure; supply a display_number for a "
                            "split or suffixed label instead of skipping a number.",
                            details={
                                "part_id": part.id,
                                "expected_next_number": previous + 1,
                                "received_numbers": numbers,
                            },
                        )
                    previous = item.number
                part.measures.extend(additions)
            return

        if isinstance(operation, InsertMeasuresOperation):
            score_part_ids = {part.id for part in score.parts}
            if set(operation.measures_by_part) != score_part_ids:
                raise ScoreValidationError(
                    "insert_measures must provide measures for every part.",
                    details={
                        "expected_part_ids": sorted(score_part_ids),
                        "received_part_ids": sorted(operation.measures_by_part),
                    },
                )
            index = self._resolve_index(score, operation)
            expected_keys = None
            added = 0
            for part in score.parts:
                additions = [
                    item.model_copy(deep=True) for item in operation.measures_by_part[part.id]
                ]
                if not additions:
                    raise ScoreValidationError("insert_measures requires at least one measure")
                keys = [item.identity_key() for item in additions]
                if expected_keys is None:
                    expected_keys = keys
                    added = len(additions)
                elif keys != expected_keys:
                    raise ScoreValidationError(
                        "Inserted measure numbers and labels must align across all parts"
                    )
                part.measures[index - 1 : index - 1] = additions
            if operation.renumber_following:
                for part in score.parts:
                    for measure in part.measures[index - 1 + added :]:
                        measure.number += added
                        if measure.display_number is not None and measure.display_number.isdigit():
                            measure.display_number = str(measure.number)
            return

        if isinstance(operation, ReplaceMeasureOperation):
            part = self._find_part(score, operation.part_id)
            index = self._resolve_index(score, operation)
            reference = score.measure_grid()[index - 1]
            if operation.measure.identity_key() != reference.identity_key():
                raise ScoreValidationError(
                    "The replacement measure must keep the addressed measure's "
                    "number and printed label.",
                    details={
                        "addressed": list(reference.identity_key()),
                        "received": list(operation.measure.identity_key()),
                    },
                )
            replacement_measure = operation.measure.model_copy(deep=True)
            replacement_measure.stable_id = reference.stable_id
            part.measures[index - 1] = replacement_measure
            return

        if isinstance(operation, DeleteMeasureOperation):
            index = self._resolve_index(score, operation)
            for part in score.parts:
                if index > len(part.measures):
                    raise ScoreValidationError(
                        f"Part {part.id} has no measure at physical index {index}"
                    )
                self._carry_changes_past(score, part, index)
                del part.measures[index - 1]
                if operation.renumber_following:
                    for measure in part.measures[index - 1 :]:
                        measure.number -= 1
                        if (
                            measure.display_number is not None
                            and measure.display_number.isdigit()
                        ):
                            measure.display_number = str(measure.number)
            return

        if isinstance(operation, RenumberMeasuresOperation):
            grid = score.measure_grid()
            start = operation.start_index
            if start > len(grid):
                raise ScoreValidationError(
                    f"renumber_measures start_index {start} is beyond the score"
                )
            count = len(grid) - start + 1
            if operation.labels is not None and len(operation.labels) != count:
                raise ScoreValidationError(
                    "renumber_measures labels must cover every measure from "
                    "start_index to the end of the score.",
                    details={"expected": count, "received": len(operation.labels)},
                )
            for part in score.parts:
                for offset in range(count):
                    measure = part.measures[start - 1 + offset]
                    measure.number = operation.first_number + offset
                    if operation.labels is not None:
                        measure.display_number = operation.labels[offset]
                    elif measure.display_number is not None:
                        measure.display_number = str(measure.number)
            if operation.allow_restart:
                score.measure_numbering_restarts = True
            return

        if isinstance(operation, SetMeasureFieldsOperation):
            part, measure = self._addressed_measure(score, operation)
            protected = {
                "number",
                "stable_id",
                "display_number",
                "events",
                "directions",
                "harmonies",
                "figured_bass",
                "instrument_changes",
            }
            invalid = protected.intersection(operation.fields)
            if invalid:
                raise ScoreValidationError(
                    f"set_measure_fields cannot modify: {sorted(invalid)}. Use "
                    "replace_measure or renumber_measures instead."
                )
            merged = measure.model_dump(mode="python")
            merged.update(operation.fields)
            rebuilt_measure = MeasureSpec.model_validate(merged)
            index = part.measures.index(measure)
            part.measures[index] = rebuilt_measure
            return

        if isinstance(operation, UpsertEventOperation):
            _, measure = self._addressed_measure(score, operation)
            for index, event in enumerate(measure.events):
                if event.id == operation.event.id:
                    measure.events[index] = operation.event.model_copy(deep=True)
                    break
            else:
                measure.events.append(operation.event.model_copy(deep=True))
            measure.events.sort(
                key=lambda item: (item.staff, item.voice, parse_fraction(item.offset), item.id)
            )
            return

        if isinstance(operation, DeleteEventOperation):
            _, measure = self._addressed_measure(score, operation)
            before = len(measure.events)
            measure.events = [item for item in measure.events if item.id != operation.event_id]
            if len(measure.events) == before:
                raise ScoreValidationError(f"Unknown event id: {operation.event_id}")
            return

        if isinstance(operation, UpsertDirectionOperation):
            _, measure = self._addressed_measure(score, operation)
            for index, direction in enumerate(measure.directions):
                if direction.id == operation.direction.id:
                    measure.directions[index] = operation.direction.model_copy(deep=True)
                    break
            else:
                measure.directions.append(operation.direction.model_copy(deep=True))
            measure.directions.sort(
                key=lambda item: (item.staff, parse_fraction(item.offset), item.id)
            )
            return

        if isinstance(operation, DeleteDirectionOperation):
            _, measure = self._addressed_measure(score, operation)
            before = len(measure.directions)
            measure.directions = [
                item for item in measure.directions if item.id != operation.direction_id
            ]
            if len(measure.directions) == before:
                raise ScoreValidationError(f"Unknown direction id: {operation.direction_id}")
            return

        if isinstance(operation, UpsertHarmonyOperation):
            _, measure = self._addressed_measure(score, operation)
            for index, harmony in enumerate(measure.harmonies):
                if harmony.id == operation.harmony.id:
                    measure.harmonies[index] = operation.harmony.model_copy(deep=True)
                    break
            else:
                measure.harmonies.append(operation.harmony.model_copy(deep=True))
            measure.harmonies.sort(
                key=lambda item: (item.staff, parse_fraction(item.offset), item.id)
            )
            return

        if isinstance(operation, DeleteHarmonyOperation):
            _, measure = self._addressed_measure(score, operation)
            before = len(measure.harmonies)
            measure.harmonies = [
                item for item in measure.harmonies if item.id != operation.harmony_id
            ]
            if len(measure.harmonies) == before:
                raise ScoreValidationError(f"Unknown harmony id: {operation.harmony_id}")
            return

        if isinstance(operation, UpsertFiguredBassOperation):
            _, measure = self._addressed_measure(score, operation)
            for index, figure in enumerate(measure.figured_bass):
                if figure.id == operation.figured_bass.id:
                    measure.figured_bass[index] = operation.figured_bass.model_copy(deep=True)
                    break
            else:
                measure.figured_bass.append(operation.figured_bass.model_copy(deep=True))
            measure.figured_bass.sort(
                key=lambda item: (item.staff, parse_fraction(item.offset), item.id)
            )
            return

        if isinstance(operation, DeleteFiguredBassOperation):
            _, measure = self._addressed_measure(score, operation)
            before = len(measure.figured_bass)
            measure.figured_bass = [
                item for item in measure.figured_bass if item.id != operation.figured_bass_id
            ]
            if len(measure.figured_bass) == before:
                raise ScoreValidationError(
                    f"Unknown figured-bass id: {operation.figured_bass_id}"
                )
            return

        if isinstance(operation, UpsertInstrumentChangeOperation):
            _, measure = self._addressed_measure(score, operation)
            instrument_change = operation.instrument_change.model_copy(deep=True)
            for index, change in enumerate(measure.instrument_changes):
                if change.id == instrument_change.id:
                    measure.instrument_changes[index] = instrument_change
                    break
            else:
                measure.instrument_changes.append(instrument_change)
            measure.instrument_changes.sort(
                key=lambda value: (value.staff, parse_fraction(value.offset), value.id)
            )
            return

        if isinstance(operation, DeleteInstrumentChangeOperation):
            _, measure = self._addressed_measure(score, operation)
            before = len(measure.instrument_changes)
            measure.instrument_changes = [
                item
                for item in measure.instrument_changes
                if item.id != operation.instrument_change_id
            ]
            if len(measure.instrument_changes) == before:
                raise ScoreValidationError(
                    f"Unknown instrument change id: {operation.instrument_change_id}"
                )
            return

        raise ScoreValidationError(f"Unsupported patch operation: {type(operation).__name__}")

    # ----------------------------------------------------------------- patch
    def apply_patch(
        self,
        document_id: str | None,
        patch: ScorePatch,
        *,
        force: bool = False,
    ) -> tuple[ScoreSpec, ValidationReport, bool]:
        """Apply a patch to a deep copy, validate, and commit all-or-nothing."""
        resolved = self.resolve_document_id(document_id)
        with self._lock():
            current = self.load(resolved)
            expected = patch.expected_revision
            if expected is None and not (force or patch.dry_run):
                raise RevisionConflictError(
                    "expected_revision is required for a committing patch. Read the "
                    "current revision with get_score, or set force=true to skip the "
                    "check deliberately.",
                    details={"document_id": resolved, "current_revision": current.revision},
                )
            if expected is not None and current.revision != expected:
                raise RevisionConflictError(
                    f"Expected revision {expected}, found {current.revision}.",
                    details={"document_id": resolved, "current_revision": current.revision},
                )

            candidate = deepcopy(current)
            try:
                for operation in patch.operations:
                    self._apply_operation(candidate, operation)
                candidate.revision = current.revision + 1
                normalize_measure_identity(candidate)
                normalize_score(candidate)
                candidate = ScoreSpec.model_validate(candidate.model_dump(mode="python"))
            except ScoreValidationError:
                raise
            except (ValidationError, ValueError, TypeError, KeyError) as exc:
                raise ScoreValidationError(
                    "Patch produced an invalid score.", details=str(exc)
                ) from exc

            report = validate_score(candidate, strict_rhythm=patch.strict_rhythm)
            if report.errors:
                raise ScoreValidationError(
                    "Patch failed score validation; no changes were committed.",
                    details=report.as_dict(),
                )
            committed = not patch.dry_run
            if committed:
                self._write_score(candidate)
            return candidate, report, committed

    # ------------------------------------------------------------ read-only
    def validate(self, document_id: str | None, *, strict_rhythm: bool) -> ValidationReport:
        return validate_score(self.load(document_id), strict_rhythm=strict_rhythm)

    def subset(self, document_id: str | None, start_measure: int, end_measure: int) -> ScoreSpec:
        return subset_score(self.load(document_id), start_measure, end_measure)

    def delete(self, document_id: str) -> dict[str, Any]:
        resolved = self.resolve_document_id(document_id)
        removed: list[str] = []
        with self._lock():
            for path in (
                self.json_path(resolved),
                self._digest_path(resolved),
                self.musicxml_path(resolved),
                self._journal_path(resolved),
            ):
                if path.exists():
                    path.unlink()
                    removed.append(str(path))
            checkpoint_dir = self.checkpoints_dir / resolved
            if checkpoint_dir.exists():
                for item in checkpoint_dir.glob("*.json"):
                    item.unlink()
                    removed.append(str(item))
                checkpoint_dir.rmdir()
            if self.active_document_id() == resolved and self._active_path.exists():
                self._active_path.unlink()
        if not removed:
            raise DocumentNotFoundError(f"Score document not found: {resolved}")
        return {"document_id": resolved, "removed": removed}

    # ----------------------------------------------------------- diagnostics
    def integrity_report(self) -> dict[str, Any]:
        """Report checksum agreement for every stored document."""
        documents: list[dict[str, Any]] = []
        for path in sorted(self.documents_dir.glob("*.json")):
            expected = self._expected_digest(path.stem)
            try:
                actual = _digest(path.read_text(encoding="utf-8"))
            except OSError as exc:
                documents.append({"document_id": path.stem, "readable": False, "error": str(exc)})
                continue
            documents.append(
                {
                    "document_id": path.stem,
                    "readable": True,
                    "has_digest": expected is not None,
                    "matches": expected is None or expected == actual,
                    "sha256": actual,
                }
            )
        return {
            "workspace": str(self.root),
            "documents": documents,
            "recovery": self.recovery_report,
            "quota_bytes": self.settings.workspace_max_bytes,
        }


__all__ = ["STRUCTURAL_OPERATIONS", "ScoreWorkspace"]
