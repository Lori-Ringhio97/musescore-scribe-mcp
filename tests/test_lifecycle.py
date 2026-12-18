"""Save, save-as, export, and close postcondition verification.

These tests drive the lifecycle tools against a scripted bridge so that every
failure mode a real MuseScore can produce - a cancelled dialog, a write that
silently did nothing, a close that left the score open, a save that left the
score dirty - is exercised without needing a GUI.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from src.errors import PostconditionError
from src.tools.lifecycle import file_state, setup_lifecycle_tools, verify_written_file


class FakeBridge:
    """Minimal stand-in for MuseScoreClient with scripted responses."""

    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def send_command(self, action, params=None, *, read_only=False, **kwargs):
        self.calls.append((action, dict(params or {})))
        value = self.responses.get(action)
        if callable(value):
            return value(dict(params or {}))
        if value is None:
            raise AssertionError(f"unscripted bridge action: {action}")
        return value


class ToolRegistry:
    """Collects the tool callables the registration helper installs."""

    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}

    def tool(self, *args, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            return func

        return decorator


def build_tools(bridge: FakeBridge, settings) -> dict[str, Any]:
    registry = ToolRegistry()
    setup_lifecycle_tools(registry, bridge, settings)
    return registry.tools


def state(path: Path | None, *, dirty: bool = False) -> dict[str, Any]:
    return {
        "hasScore": True,
        "path": str(path) if path else "",
        "dirty": dirty,
        "scoreName": "Test",
        "title": "Test",
        "measures": 4,
        "staves": 1,
    }


# --------------------------------------------------------------- file helpers
def test_file_state_reports_absence_and_presence(tmp_path: Path) -> None:
    missing = tmp_path / "nope.mscz"
    assert file_state(missing)["exists"] is False
    missing.write_text("data")
    present = file_state(missing)
    assert present["exists"] is True
    assert present["bytes"] == 4
    assert present["modified"] is not None


def test_verify_written_file_accepts_a_new_file(tmp_path: Path) -> None:
    target = tmp_path / "out.pdf"
    before = file_state(target)
    target.write_text("x")
    after = verify_written_file(target, before=before, operation="op", bridge_result={})
    assert after["exists"] is True


def test_verify_written_file_rejects_a_missing_file(tmp_path: Path) -> None:
    target = tmp_path / "out.pdf"
    with pytest.raises(PostconditionError, match="no file was written"):
        verify_written_file(target, before=file_state(target), operation="op", bridge_result={})


def test_verify_written_file_rejects_an_empty_file(tmp_path: Path) -> None:
    target = tmp_path / "empty.pdf"
    before = file_state(target)
    target.write_bytes(b"")
    with pytest.raises(PostconditionError, match="empty file"):
        verify_written_file(target, before=before, operation="op", bridge_result={})


def test_verify_written_file_rejects_an_unchanged_file(tmp_path: Path) -> None:
    target = tmp_path / "same.pdf"
    target.write_text("original")
    before = file_state(target)
    with pytest.raises(PostconditionError, match="did not change"):
        verify_written_file(target, before=before, operation="op", bridge_result={})


# ------------------------------------------------------------------ save
def test_save_verifies_the_file_and_the_dirty_flag(tmp_path: Path, settings) -> None:
    target = tmp_path / "score.mscz"
    target.write_text("old")
    time.sleep(0.01)

    def save(_params):
        target.write_text("new content")
        return {"saved": True, "before": state(target, dirty=True), "after": state(target)}

    bridge = FakeBridge({"getScoreMetadata": {"path": str(target)}, "saveScore": save})
    tools = build_tools(bridge, settings)
    result = asyncio.run(tools["save_current_score"]())
    assert result["verified"] is True
    assert result["path_after"] == str(target)
    assert result["file_after"]["bytes"] == len("new content")


def test_save_fails_when_the_score_is_still_dirty(tmp_path: Path, settings) -> None:
    target = tmp_path / "score.mscz"
    target.write_text("old")
    bridge = FakeBridge(
        {
            "getScoreMetadata": {"path": str(target)},
            "saveScore": {
                "saved": True,
                "before": state(target, dirty=True),
                "after": state(target, dirty=True),
            },
        }
    )
    tools = build_tools(bridge, settings)
    with pytest.raises(PostconditionError, match="still reports unsaved changes"):
        asyncio.run(tools["save_current_score"]())


def test_save_fails_when_nothing_was_written(tmp_path: Path, settings) -> None:
    target = tmp_path / "score.mscz"
    target.write_text("unchanged")
    bridge = FakeBridge(
        {
            "getScoreMetadata": {"path": str(target)},
            "saveScore": {"saved": True, "before": state(target), "after": state(target)},
        }
    )
    tools = build_tools(bridge, settings)
    with pytest.raises(PostconditionError, match="did not change"):
        asyncio.run(tools["save_current_score"]())


# ------------------------------------------------------------------ save as
def test_save_as_verifies_the_new_file(tmp_path: Path, settings) -> None:
    target = tmp_path / "new.mscz"

    def write(params):
        Path(params["path"]).write_text("written")
        return {"success": True, "before": state(None), "after": state(target)}

    bridge = FakeBridge({"saveScoreAs": write})
    tools = build_tools(bridge, settings)
    result = asyncio.run(tools["save_current_score_as"](str(target)))
    assert result["verified"] is True
    assert result["format"] == "mscz"
    assert result["file_after"]["bytes"] == len("written")


def test_save_as_fails_when_the_dialog_was_cancelled(tmp_path: Path, settings) -> None:
    """A cancelled save-as writes nothing, which must not read as success."""
    bridge = FakeBridge(
        {"saveScoreAs": {"success": True, "before": state(None), "after": state(None)}}
    )
    tools = build_tools(bridge, settings)
    with pytest.raises(PostconditionError, match="no file was written"):
        asyncio.run(tools["save_current_score_as"](str(tmp_path / "cancelled.mscz")))


def test_save_as_rejects_a_path_outside_the_allow_list(tmp_path: Path, settings) -> None:
    from src.errors import PathNotAllowedError

    bridge = FakeBridge({"saveScoreAs": {"success": True}})
    tools = build_tools(bridge, settings)
    with pytest.raises(PathNotAllowedError):
        asyncio.run(tools["save_current_score_as"]("/etc/evil.mscz"))


def test_save_as_rejects_a_mismatched_format(tmp_path: Path, settings) -> None:
    bridge = FakeBridge({"saveScoreAs": {"success": True}})
    tools = build_tools(bridge, settings)
    with pytest.raises(ValueError, match="does not match format"):
        asyncio.run(tools["save_current_score_as"](str(tmp_path / "x.pdf"), "musicxml"))


# ------------------------------------------------------------------- export
@pytest.mark.parametrize(
    "name, requested",
    [("out.pdf", None), ("out.musicxml", None), ("out.mxl", "mxl"), ("out.mid", None)],
)
def test_export_verifies_each_format(tmp_path: Path, settings, name: str, requested) -> None:
    target = tmp_path / name

    def write(params):
        Path(params["path"]).write_text("exported")
        return {"success": True, "before": state(None), "after": state(None)}

    bridge = FakeBridge({"exportScore": write})
    tools = build_tools(bridge, settings)
    result = asyncio.run(tools["export_current_score"](str(target), requested))
    assert result["verified"] is True
    assert Path(result["requested_path"]) == target


def test_export_failure_is_surfaced(tmp_path: Path, settings) -> None:
    bridge = FakeBridge(
        {"exportScore": {"success": True, "before": state(None), "after": state(None)}}
    )
    tools = build_tools(bridge, settings)
    with pytest.raises(PostconditionError):
        asyncio.run(tools["export_current_score"](str(tmp_path / "gone.pdf")))


# -------------------------------------------------------------------- close
def test_close_verifies_the_score_is_gone(settings) -> None:
    bridge = FakeBridge(
        {
            "closeCurrentScore": {
                "closed": True,
                "before": state(Path("/tmp/x.mscz")),
                "after": {"hasScore": False},
            },
            "getStatus": {"hasCurrentScore": False},
        }
    )
    tools = build_tools(bridge, settings)
    result = asyncio.run(tools["close_current_score"]())
    assert result["still_has_score"] is False
    assert result["verified"] is True


def test_close_fails_when_the_same_score_is_still_open(settings) -> None:
    bridge = FakeBridge(
        {
            "closeCurrentScore": {
                "closed": True,
                "before": state(Path("/tmp/x.mscz")),
                "after": state(Path("/tmp/x.mscz")),
            },
            # The same score, reported in full, so nothing looks like a change.
            "getStatus": {
                "hasCurrentScore": True,
                "currentScore": {
                    "path": str(Path("/tmp/x.mscz")),   # as state() spells it
                    "scoreName": "Test",
                    "measures": 4,
                },
            },
        }
    )
    tools = build_tools(bridge, settings)
    with pytest.raises(PostconditionError, match="same active score"):
        asyncio.run(tools["close_current_score"]())


def test_close_passes_the_discard_flag_through(settings) -> None:
    bridge = FakeBridge(
        {
            "closeCurrentScore": {
                "closed": True,
                "before": state(Path("/tmp/x.mscz"), dirty=True),
                "after": {"hasScore": False},
            },
            "getStatus": {"hasCurrentScore": False},
        }
    )
    tools = build_tools(bridge, settings)
    asyncio.run(tools["close_current_score"](discard_unsaved_changes=True))
    action, params = bridge.calls[0]
    assert action == "closeCurrentScore"
    assert params == {"discardUnsavedChanges": True}


def test_close_defaults_to_not_discarding(settings) -> None:
    bridge = FakeBridge(
        {
            "closeCurrentScore": {"closed": True, "before": state(None), "after": {"hasScore": False}},
            "getStatus": {"hasCurrentScore": False},
        }
    )
    tools = build_tools(bridge, settings)
    asyncio.run(tools["close_current_score"]())
    assert bridge.calls[0][1] == {"discardUnsavedChanges": False}


# -------------------------------------------------------------------- open
def test_open_verifies_that_a_score_appeared(tmp_path: Path, settings) -> None:
    source = tmp_path / "in.musicxml"
    source.write_text("<score-partwise/>")
    bridge = FakeBridge(
        {
            "openScore": {
                "opened": True,
                "score": {"scoreName": "in.musicxml", "measures": 4, "staves": 1},
            },
            # MuseScore makes the file current on its event loop, so the tool
            # polls until the switch is observable.
            "getStatus": {
                "hasCurrentScore": True,
                "currentScore": {"scoreName": "in.musicxml", "measures": 4, "staves": 1},
            },
        }
    )
    tools = build_tools(bridge, settings)
    result = asyncio.run(tools["open_score_in_musescore"](str(source)))
    assert result["requested_path"] == str(source)
    assert result["became_current"] is True


def test_open_fails_when_the_file_never_becomes_the_current_score(
    tmp_path: Path, settings
) -> None:
    """Editing would go to the wrong score, so this must not be reported as success."""
    source = tmp_path / "in.musicxml"
    source.write_text("<score-partwise/>")
    bridge = FakeBridge(
        {
            "openScore": {
                "opened": True,
                "score": {"scoreName": "in.musicxml", "measures": 4, "staves": 1},
            },
            "getStatus": {
                "hasCurrentScore": True,
                "currentScore": {"scoreName": "something-else", "measures": 12, "staves": 3},
            },
        }
    )
    tools = build_tools(bridge, settings)
    with pytest.raises(PostconditionError, match="did not become the active"):
        asyncio.run(tools["open_score_in_musescore"](str(source)))


def test_open_fails_when_no_score_materialized(tmp_path: Path, settings) -> None:
    source = tmp_path / "in.musicxml"
    source.write_text("<score-partwise/>")
    bridge = FakeBridge({"openScore": {"opened": True, "score": {"measures": 0}}})
    tools = build_tools(bridge, settings)
    with pytest.raises(PostconditionError, match="no score is available"):
        asyncio.run(tools["open_score_in_musescore"](str(source)))


def test_open_requires_an_existing_file(settings) -> None:
    bridge = FakeBridge({"openScore": {}})
    tools = build_tools(bridge, settings)
    with pytest.raises(FileNotFoundError):
        asyncio.run(tools["open_score_in_musescore"](str(settings.workspace_dir / "absent.mscz")))


# ---------------------------------------------------------- concert pitch
def test_concert_pitch_toggle_is_verified(settings) -> None:
    bridge = FakeBridge({"setConcertPitch": {"concertPitch": True, "changed": True}})
    tools = build_tools(bridge, settings)
    result = asyncio.run(tools["set_musescore_concert_pitch"](True))
    assert result["concertPitch"] is True


def test_a_requested_switch_is_read_back_from_musescore(settings) -> None:
    # MuseScore runs the action after the bridge's reply, which therefore
    # carries the state as it was before; the tool reads the state again.
    bridge = FakeBridge({
        "setConcertPitch": {"concertPitch": False, "toggleRequested": True, "requested": True},
        "getStatus": {"hasCurrentScore": True, "currentScore": {"concertPitch": True}},
    })
    tools = build_tools(bridge, settings)
    result = asyncio.run(tools["set_musescore_concert_pitch"](True))
    assert result["concertPitch"] is True and result["verified"] is True


def test_a_switch_musescore_refuses_is_reported_not_claimed(settings, monkeypatch) -> None:
    # MuseScore 4.7.5 and 4.7.6 log "no one can handle the action:
    # concert-pitch" for a plugin and leave the display as it was.
    monkeypatch.setattr("src.tools.lifecycle._CONCERT_PITCH_TIMEOUT_SECONDS", 0.2)
    bridge = FakeBridge({
        "setConcertPitch": {"concertPitch": False, "toggleRequested": True, "requested": True},
        "getStatus": {"hasCurrentScore": True, "currentScore": {"concertPitch": False}},
    })
    tools = build_tools(bridge, settings)
    with pytest.raises(PostconditionError, match="Concert pitch button"):
        asyncio.run(tools["set_musescore_concert_pitch"](True))


def test_concert_pitch_mismatch_is_an_error(settings) -> None:
    bridge = FakeBridge({"setConcertPitch": {"concertPitch": False, "changed": False}})
    tools = build_tools(bridge, settings)
    with pytest.raises(PostconditionError, match="concert-pitch"):
        asyncio.run(tools["set_musescore_concert_pitch"](True))


def test_metadata_tool_requires_tags(settings) -> None:
    bridge = FakeBridge({"setScoreMetadata": {"applied": []}})
    tools = build_tools(bridge, settings)
    with pytest.raises(ValueError, match="at least one entry"):
        asyncio.run(tools["set_musescore_score_metadata"]({}))
