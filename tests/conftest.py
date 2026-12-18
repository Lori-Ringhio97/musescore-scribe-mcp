from __future__ import annotations

import os
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import Settings  # noqa: E402
from src.instruments import PartTemplate  # noqa: E402
from src.models import (  # noqa: E402
    ClefSpec,
    DirectionSpec,
    EventSpec,
    MeasureSpec,
    PartSpec,
    PitchSpec,
    ScoreSpec,
    UnpitchedSpec,
    normalize_measure_identity,
)
from src.score.initializer import build_initialized_score  # noqa: E402
from src.score.workspace import ScoreWorkspace  # noqa: E402

#: A test that stands in for MuseScore (or another program) with a POSIX shell
#: script, or relies on a POSIX file permission, cannot run on Windows.
posix_only = pytest.mark.skipif(
    sys.platform == "win32",
    reason="stands in for a program with a POSIX shell script or permission bits",
)


def real_musescore() -> str | None:
    """The MuseScore the real-MuseScore tests run: the one the plugin would use.

    ``MUSESCORE_EXECUTABLE`` names one; otherwise the newest MuseScore 4 found,
    as the server chooses it, so that the tests and the plugin never disagree
    about which version they are testing.
    """
    from src.musescore_versions import Versions, launcher

    # run the way the renderer runs it: an AppImage that cannot mount itself
    # here is run from its unpacked copy
    explicit = os.environ.get("MUSESCORE_EXECUTABLE")
    if explicit and Path(explicit).exists():
        return launcher(explicit)
    chosen = Versions().choose()
    return launcher(chosen.path) if chosen else None


@pytest.fixture(scope="session")
def closed_bridge_port() -> Iterator[int]:
    """A TCP port that is guaranteed to refuse connections, for the whole run.

    The unit tests must behave identically whether or not MuseScore is running
    on this machine. Defaulting to the real bridge port 8765 made them connect
    to a live MuseScore when one happened to be open, edit the score a person
    had on screen, and fail with a token error instead of exercising the
    intended code path.

    A socket that is bound but never set to listen answers with a reset, so the
    port stays closed for as long as the socket is held - unlike bind-then-close,
    which frees the port again immediately.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserved:
        reserved.bind(("127.0.0.1", 0))
        yield reserved.getsockname()[1]


@pytest.fixture
def make_settings(tmp_path: Path, closed_bridge_port: int) -> Callable[..., Settings]:
    def factory(**overrides: object) -> Settings:
        base = {
            "websocket_host": "127.0.0.1",
            "websocket_port": closed_bridge_port,
            "connect_timeout_seconds": 1,
            "command_timeout_seconds": 1,
            "max_websocket_payload_bytes": 1024 * 1024,
            "workspace_dir": tmp_path / "workspace",
            "allowed_roots": (tmp_path,),
            "musescore_executable": None,
            "musescore_candidates": (),
            "export_timeout_seconds": 5,
            "live_chunk_measures": 2,
            "live_max_events_per_chunk": 1000,
            "log_level": "WARNING",
            "session_token": "test-token-0123456789abcdef",
            "workspace_max_bytes": 0,
            "workspace_lock_timeout_seconds": 5.0,
        }
        base.update(overrides)
        return Settings(**base)  # type: ignore[arg-type]

    return factory


@pytest.fixture
def settings(make_settings: Callable[..., Settings]) -> Settings:
    return make_settings()


@pytest.fixture
def workspace(settings: Settings) -> ScoreWorkspace:
    return ScoreWorkspace(settings)


def build_score(
    *,
    instruments: list[str],
    measures: int = 2,
    title: str = "Test score",
    document_id: str = "test-score",
    time_signature: str = "4/4",
) -> ScoreSpec:
    """Build a normalized empty score from catalog instruments."""
    score = build_initialized_score(
        title=title,
        measures=measures,
        time_signature=time_signature,
        document_id=document_id,
        parts=[PartTemplate(instrument=name) for name in instruments],
    )
    return normalize_measure_identity(score)


@pytest.fixture
def score_factory() -> Callable[..., ScoreSpec]:
    return build_score


def note(
    event_id: str,
    step: str,
    octave: int,
    *,
    offset: str = "0/1",
    duration: str = "1/4",
    alter: int = 0,
    voice: int = 1,
    staff: int = 1,
) -> EventSpec:
    return EventSpec(
        id=event_id,
        kind="note",
        offset=offset,
        duration=duration,
        voice=voice,
        staff=staff,
        pitches=[PitchSpec(step=step, alter=alter, octave=octave)],  # type: ignore[arg-type]
    )


def rest(
    event_id: str,
    *,
    offset: str = "0/1",
    duration: str = "1/4",
    voice: int = 1,
    staff: int = 1,
) -> EventSpec:
    return EventSpec(
        id=event_id, kind="rest", offset=offset, duration=duration, voice=voice, staff=staff
    )


def unpitched(
    event_id: str,
    sound_id: str,
    *,
    offset: str = "0/1",
    duration: str = "1/4",
    voice: int = 1,
    staff: int = 1,
) -> EventSpec:
    return EventSpec(
        id=event_id,
        kind="unpitched",
        offset=offset,
        duration=duration,
        voice=voice,
        staff=staff,
        unpitched=UnpitchedSpec(sound_id=sound_id),
    )


def tempo(direction_id: str, bpm: float, beat_unit: str = "quarter", dots: int = 0) -> DirectionSpec:
    return DirectionSpec(
        id=direction_id,
        kind="tempo",
        offset="0/1",
        bpm=bpm,
        beat_unit=beat_unit,
        beat_unit_dots=dots,
    )


__all__ = [
    "ClefSpec",
    "MeasureSpec",
    "PartSpec",
    "ScoreSpec",
    "build_score",
    "note",
    "rest",
    "tempo",
    "unpitched",
]
