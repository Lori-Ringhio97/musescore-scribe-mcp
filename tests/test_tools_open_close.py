"""Opening and closing scores in MuseScore from the document and range tools.

MuseScore opens and closes a score on its own event loop, after the plugin has
replied, so every tool that opens a file has to wait for it to become current
before its next command, and every close has to be confirmed by polling. A
close the bridge refuses, or that MuseScore does not carry out, is reported as
SCORE_ALREADY_OPEN, and a close after a finished export never turns that export
into an error.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.errors import MuseScoreBridgeError
from src.score.renderer import MuseScoreRenderer
from src.score.workspace import ScoreWorkspace
from src.tools import setup_document_tools, setup_inspection_tools
from tests.test_tools import Registry, ScriptedBridge, call, seed


@pytest.fixture
def toolset(settings, workspace: ScoreWorkspace, monkeypatch):
    monkeypatch.setattr("src.tools.lifecycle._POSTCONDITION_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr("src.tools.lifecycle._POSTCONDITION_POLL_SECONDS", 0.01)
    bridge = ScriptedBridge()
    registry = Registry()
    setup_inspection_tools(registry, bridge)
    setup_document_tools(registry, workspace, MuseScoreRenderer(settings), bridge, settings)
    return registry.tools, bridge


def actions(bridge: ScriptedBridge) -> list[str]:
    return [action for action, _ in bridge.calls]


class SlowToOpen(ScriptedBridge):
    """A bridge whose opened score becomes current only a few polls later."""

    def __init__(self, polls: int = 3) -> None:
        super().__init__()
        self.polls = polls
        self.waiting = 0

    def _default(self, action: str, params: dict[str, Any]) -> Any:
        if action == "openScore":
            self.waiting = self.polls
        if action == "getStatus" and self.waiting:
            self.waiting -= 1
            return {"hasCurrentScore": False, "currentScore": None,
                    "liveSession": self.live_session}
        return super()._default(action, params)


class KeepsTheScore(ScriptedBridge):
    """A MuseScore that accepts the close request and keeps the score open."""

    def _default(self, action: str, params: dict[str, Any]) -> Any:
        if action == "closeCurrentScore":
            return {"closeRequested": True, "closed": False,
                    "before": {"hasScore": True, **(self._current() or {})}}
        return super()._default(action, params)


# ------------------------------------------------------------- replace_current
@pytest.mark.parametrize("mode", ["fidelity", "direct"])
def test_replace_current_closes_with_permission_and_waits(toolset, mode) -> None:
    tools, bridge = toolset
    seed(tools)
    bridge.opened.append("/tmp/other.mscz")
    call(tools["sync_score_to_musescore"], document_id="doc", mode=mode,
         replace_current=True)
    closes = [params for action, params in bridge.calls if action == "closeCurrentScore"]
    assert closes == [{"discardUnsavedChanges": True}]
    sequence = actions(bridge)
    closed_at = sequence.index("closeCurrentScore")
    assert "getStatus" in sequence[closed_at + 1:sequence.index("openScore")]


@pytest.mark.parametrize("mode", ["fidelity", "direct"])
def test_a_score_musescore_keeps_open_is_refused(settings, workspace, monkeypatch,
                                                 mode) -> None:
    monkeypatch.setattr("src.tools.lifecycle._POSTCONDITION_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr("src.tools.lifecycle._POSTCONDITION_POLL_SECONDS", 0.01)
    bridge = KeepsTheScore()
    registry = Registry()
    setup_document_tools(registry, workspace, MuseScoreRenderer(settings), bridge, settings)
    tools = registry.tools
    seed(tools)
    bridge.opened.append("/tmp/other.mscz")
    with pytest.raises(MuseScoreBridgeError, match=r"File > Close") as raised:
        call(tools["sync_score_to_musescore"], document_id="doc", mode=mode,
             replace_current=True)
    assert raised.value.bridge_code == "SCORE_ALREADY_OPEN"
    assert "openScore" not in actions(bridge)


def test_a_close_the_bridge_refuses_is_refused_as_still_open(toolset) -> None:
    tools, bridge = toolset
    seed(tools)
    bridge.opened.append("/tmp/other.mscz")
    bridge.script["closeCurrentScore"] = MuseScoreBridgeError(
        "not closed", bridge_code="CLOSE_SCORE_NOT_APPLIED")
    with pytest.raises(MuseScoreBridgeError, match="restart MuseScore") as raised:
        call(tools["sync_score_to_musescore"], document_id="doc", mode="fidelity",
             replace_current=True)
    assert raised.value.bridge_code == "SCORE_ALREADY_OPEN"
    assert raised.value.details["close_refused"]["bridge_code"] == "CLOSE_SCORE_NOT_APPLIED"


# ------------------------------------------------------- waiting for the open
@pytest.mark.parametrize(("mode", "next_command"),
                         [("direct", "beginLiveSession"), ("fidelity", "setScoreMetadata")])
def test_sync_waits_for_the_opened_score(settings, workspace, monkeypatch, mode,
                                         next_command) -> None:
    monkeypatch.setattr("src.tools.lifecycle._POSTCONDITION_POLL_SECONDS", 0.01)
    bridge = SlowToOpen(polls=3)
    registry = Registry()
    setup_document_tools(registry, workspace, MuseScoreRenderer(settings), bridge, settings)
    tools = registry.tools
    seed(tools)
    call(tools["sync_score_to_musescore"], document_id="doc", mode=mode)
    sequence = actions(bridge)
    between = sequence[sequence.index("openScore") + 1:sequence.index(next_command)]
    # three polls that still show no score, then the one that shows it
    assert between.count("getStatus") == 4


def test_render_waits_for_the_opened_score(settings, workspace, monkeypatch) -> None:
    monkeypatch.setattr("src.tools.lifecycle._POSTCONDITION_POLL_SECONDS", 0.01)
    bridge = SlowToOpen(polls=2)
    registry = Registry()
    setup_document_tools(registry, workspace, MuseScoreRenderer(settings), bridge, settings)
    tools = registry.tools
    seed(tools)
    call(tools["render_score_document"], document_id="doc", format="pdf", method="bridge")
    sequence = actions(bridge)
    between = sequence[sequence.index("openScore") + 1:sequence.index("exportScore")]
    assert between.count("getStatus") == 3


# ------------------------------------------------- the close after a render
def test_a_refused_close_does_not_replace_a_finished_render(toolset) -> None:
    tools, bridge = toolset
    seed(tools)
    bridge.script["closeCurrentScore"] = MuseScoreBridgeError(
        "unknown", bridge_code="UNSAVED_CHANGES_UNKNOWN")
    result = call(tools["render_score_document"], document_id="doc", format="pdf",
                  method="bridge")
    assert result["exists"] is True
    assert result["bridge_file"]["closed"] is False
    assert result["bridge_file"]["close_error"]["bridge_code"] == "UNSAVED_CHANGES_UNKNOWN"
    closes = [params for action, params in bridge.calls if action == "closeCurrentScore"]
    assert closes == [{"discardUnsavedChanges": True}]


def test_a_render_reports_its_file_closed(toolset) -> None:
    tools, bridge = toolset
    seed(tools)
    result = call(tools["render_score_document"], document_id="doc", format="pdf",
                  method="bridge")
    assert result["bridge_file"] == {"closed": True}
    assert not bridge.opened


# ------------------------------------------------------------ the staff range
def test_end_staff_is_inclusive_and_sent_exclusive(toolset) -> None:
    tools, bridge = toolset
    call(tools["get_current_score_range"], start_measure=1, end_measure=1,
         start_staff=0, end_staff=0)
    assert bridge.calls[-1][1]["startStaff"] == 0
    assert bridge.calls[-1][1]["endStaff"] == 1
    call(tools["get_current_score_range"], start_measure=1, end_measure=1, start_staff=2)
    assert bridge.calls[-1][1]["endStaff"] is None


def test_an_inverted_staff_range_is_refused(toolset) -> None:
    tools, _ = toolset
    with pytest.raises(ValueError, match="staff range"):
        call(tools["get_current_score_range"], start_measure=1, end_measure=1,
             start_staff=3, end_staff=2)
    with pytest.raises(ValueError, match="staff range"):
        call(tools["get_current_score_range"], start_measure=1, end_measure=1,
             start_staff=-1)
