"""Static analysis of the QML bridge.

These checks cannot replace a real MuseScore session - that is what
``tests/test_musescore_gui.py`` and ``docs/GUI_TEST_CHECKLIST.md`` are for - but
they do catch a broken build before it is ever installed: unbalanced braces, a
JavaScript syntax error, a protocol version drift, a missing command, or a
safety guard that was removed.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
QML_PATH = ROOT / "musescore-mcp-websocket.qml"
QML = QML_PATH.read_text(encoding="utf-8")


def strip_strings_and_comments(text: str) -> str:
    """Blank out string literals and comments in one pass.

    A single pass is required rather than a sequence of regular expressions:
    stripping comments first truncates a string that contains "//" - such as
    "action://undo" - and takes the rest of the line with it, while stripping
    strings first mangles a comment that contains an apostrophe. Only a scanner
    that tracks which construct it is inside gets both right.
    """
    out: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        following = text[index + 1] if index + 1 < length else ""
        if char == "/" and following == "/":
            while index < length and text[index] != "\n":
                index += 1
            continue
        if char == "/" and following == "*":
            index += 2
            while index < length and not (text[index] == "*" and text[index + 1 : index + 2] == "/"):
                if text[index] == "\n":
                    out.append("\n")
                index += 1
            index += 2
            continue
        if char in ('"', "'"):
            quote = char
            index += 1
            while index < length and text[index] != quote:
                if text[index] == "\\":
                    index += 1
                index += 1
            index += 1
            out.append(quote * 2)
            continue
        out.append(char)
        index += 1
    return "".join(out)


def run_node(source: str, *options: str) -> subprocess.CompletedProcess[str]:
    """Run ``source`` with Node.js from a file that is removed afterwards."""
    with tempfile.TemporaryDirectory(prefix="qml-static-") as folder:
        path = Path(folder) / "bridge.js"
        path.write_text(source, encoding="utf-8")
        return subprocess.run(["node", *options, str(path)], capture_output=True,
                              text=True, encoding="utf-8")


def extract_function(text: str, name: str) -> str:
    """Return the source of one QML function, brace-matched.

    Comments are skipped as well as strings: an apostrophe inside a comment
    would otherwise be read as the start of a string literal and swallow the
    closing brace.
    """
    start = text.index(f"function {name}(")
    brace = text.index("{", start)
    depth = 0
    in_string: str | None = None
    in_comment: str | None = None
    escaped = False
    index = brace
    while index < len(text):
        char = text[index]
        following = text[index + 1] if index + 1 < len(text) else ""
        if in_comment == "line":
            if char == "\n":
                in_comment = None
            index += 1
            continue
        if in_comment == "block":
            if char == "*" and following == "/":
                in_comment = None
                index += 2
                continue
            index += 1
            continue
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == in_string:
                in_string = None
            index += 1
            continue
        if char == "/" and following == "/":
            in_comment = "line"
            index += 2
            continue
        if char == "/" and following == "*":
            in_comment = "block"
            index += 2
            continue
        if char in ('"', "'"):
            in_string = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
        index += 1
    raise AssertionError(f"Unclosed QML function: {name}")


def function_names() -> list[str]:
    return re.findall(r"\bfunction\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(", QML)


# ------------------------------------------------------------------ structure
def test_braces_are_balanced() -> None:
    cleaned = strip_strings_and_comments(QML)
    assert cleaned.count("{") == cleaned.count("}")
    assert cleaned.count("(") == cleaned.count(")")
    assert cleaned.count("[") == cleaned.count("]")


def test_plugin_header_is_declared() -> None:
    # MuseScore 4.4+ builds the Plugins menu entry from ``title``; without it the
    # plugin is listed under Manage plugins but cannot be run from the menu.
    assert 'title: "MuseScore Scribe MCP Bridge"' in QML
    assert 'menuPath: "Plugins.MuseScore Scribe MCP Bridge"' in QML
    assert 'categoryCode: "composing-arranging-tools"' in QML
    assert re.search(r'version:\s*"1\.0\.0"', QML)
    assert "requiresScore: false" in QML
    assert "import MuseScore 3.0" in QML


def test_protocol_version_matches_the_python_client() -> None:
    from src.client.websocket_client import ACCEPTED_PROTOCOL_VERSIONS, PROTOCOL_VERSION

    assert f'readonly property string protocolVersion: "{PROTOCOL_VERSION}"' in QML
    declared = re.search(
        r"readonly property var acceptedProtocolVersions:\s*\[(.*?)\]", QML, re.S
    )
    assert declared is not None
    accepted = re.findall(r'"([^"]+)"', declared.group(1))
    assert tuple(accepted) == ACCEPTED_PROTOCOL_VERSIONS


def test_payload_limit_matches_the_python_default() -> None:
    from src.config import DEFAULT_MAX_PAYLOAD_BYTES

    match = re.search(r"property int maximumMessageBytes:\s*(\d+)\s*\*\s*(\d+)\s*\*\s*(\d+)", QML)
    assert match is not None
    value = int(match.group(1)) * int(match.group(2)) * int(match.group(3))
    assert value == DEFAULT_MAX_PAYLOAD_BYTES


def test_minimum_musescore_version_is_consistent() -> None:
    assert 'property string minimumMuseScoreVersion: "4.4.0"' in QML
    assert "property int minimumMuseScoreMajor: 4" in QML
    assert "property int minimumMuseScoreMinor: 4" in QML


# ------------------------------------------------------------------- commands
EXPECTED_COMMANDS = {
    "ping",
    "getStatus",
    "getCapabilities",
    "listOpenScores",
    "openScore",
    "saveScore",
    "saveScoreAs",
    "exportScore",
    "closeCurrentScore",
    "getScoreMetadata",
    "getScoreRange",
    "undo",
    "redo",
    "addNoteAt",
    "addRestAt",
    "appendMeasures",
    "selectMeasure",
    "getLiveSession",
    "beginLiveSession",
    "applyLiveChunk",
    "endLiveSession",
    "replaceInstrument",
    "setScoreMetadata",
    "setConcertPitch",
    "getSelection",
}


def test_every_expected_command_is_dispatched() -> None:
    dispatched = set(re.findall(r'case "([A-Za-z]+)":', QML))
    assert dispatched >= EXPECTED_COMMANDS


def test_write_actions_are_classified() -> None:
    body = extract_function(QML, "isWriteAction")
    writes = set(re.findall(r'"([A-Za-z]+)": true', body))
    expected_writes = {
        "openScore",
        "saveScore",
        "saveScoreAs",
        "exportScore",
        "closeCurrentScore",
        "undo",
        "redo",
        "addNoteAt",
        "addRestAt",
        "appendMeasures",
        "beginLiveSession",
        "applyLiveChunk",
        "endLiveSession",
        "replaceInstrument",
        "setScoreMetadata",
        "setConcertPitch",
    }
    assert writes == expected_writes
    # Read-only actions must not be in the write set, or every read would need
    # an idempotency key.
    assert not writes & {"ping", "getStatus", "getScoreRange", "getLiveSession"}


def test_every_score_write_names_its_undo_step() -> None:
    """MuseScore's Edit menu then says which change an undo takes back."""
    calls = QML.count("executeScoreWrite(function() {")
    assert calls == len(re.findall(r'\}, "MCP: [a-z ]+"\);', QML)) > 0


def test_the_selection_reader_maps_ticks_to_measures() -> None:
    body = extract_function(QML, "getSelection")
    assert "selection.isRange" in body and "measureOfTick" in body
    assert "SELECTION_READ_FAILED" in body


def test_capability_report_lists_the_bridge_actions() -> None:
    body = extract_function(QML, "getCapabilities")
    for action in ("openScore", "applyLiveChunk", "replaceInstrument"):
        assert action in body
    for feature in (
        "managedOwnershipReplacement",
        "destructiveRangeReplacement",
        "dryRunPreview",
        "beatUnitAwareTempo",
        "percussionNoteheads",
        "writtenAndSoundingPitch",
        "lifecyclePostconditionState",
        "idempotencyBoundToParameters",
    ):
        assert feature in body


# --------------------------------------------------------------- safety rules
def test_writes_require_an_idempotency_key() -> None:
    body = extract_function(QML, "processMessage")
    assert "Write requests require idempotencyKey" in body
    assert "IDEMPOTENCY_KEY_REUSED" in body


def test_requests_require_a_protocol_version_and_request_id() -> None:
    body = extract_function(QML, "processMessage")
    assert "UNSUPPORTED_PROTOCOL" in body
    assert "Missing requestId" in body
    assert "PAYLOAD_TOO_LARGE" in body


def test_authentication_is_enforced_before_dispatch() -> None:
    body = extract_function(QML, "processMessage")
    assert "authenticate(command, clientId)" in body
    dispatch_index = body.index("processCommand(command.action")
    auth_index = body.index("authenticate(command, clientId)")
    assert auth_index < dispatch_index
    auth = extract_function(QML, "authenticate")
    assert "AUTHENTICATION_FAILED" in auth
    # A provisioned token is the strict mode: only that token is accepted.
    assert 'tokenSource === "provisioned"' in auth
    # Without one, the first token seen is pinned so a second local process
    # cannot take over the session.
    assert 'tokenSource = "pinned"' in auth


def test_measures_are_appended_by_the_score_not_by_an_action() -> None:
    """From MuseScore 4.7.6 a plugin's ``cmd("append-measure")`` does nothing.

    MuseScore logs "no one can handle the action: append-measure" and the score
    keeps its length. The score's own ``appendMeasures`` acts at once, inside the
    bridge's named command, so one undo takes it back; the action is only the
    fallback for a MuseScore without it.
    """
    append = extract_function(QML, "appendMeasures")
    assert "curScore.appendMeasures(count)" in append
    assert append.index("curScore.appendMeasures(count)") < append.index('cmd("append-measure")')
    assert "executeScoreWrite" in append


def test_concert_pitch_is_switched_by_musescore_and_read_from_the_style() -> None:
    """Setting the ``concertPitch`` style alone respells the notes only.

    Exported after such a switch, a B-flat clarinet's written D showed as a
    concert C under the written key signature and chord symbol. Only
    MuseScore's own action switches all three, and it runs after the reply, so
    the reply states the request and the state as it was.
    """
    switch = extract_function(QML, "setConcertPitchCommand")
    assert 'cmd("concert-pitch")' in switch
    assert "setValue" not in strip_strings_and_comments(switch)
    assert '"toggleRequested": true' in switch and '"concertPitch": current' in switch
    reading = extract_function(QML, "concertPitchOf")
    assert 'style.value("concertPitch")' in reading
    assert '"concertPitch": concertPitchOf(score)' in extract_function(QML, "getScoreMetadata")


def test_undo_and_redo_use_musescore_registered_action_codes() -> None:
    """Plain "undo" is not a registered action in MuseScore 4.

    Dispatching it logs "not a registered action: undo" and does nothing, and
    nothing reaches the caller, so undo silently stopped working. The registered
    codes are the URI forms. The bridge dispatches the score's own
    "action://notation/undo": the shortcut's "action://undo" only passes the
    action on, and on 4.7.6 it stops there for a plugin.
    """
    undo = extract_function(QML, "undoCommand")
    redo = extract_function(QML, "redoCommand")
    assert 'editActionCode("undo")' in undo and "cmd(code)" in undo
    assert 'editActionCode("redo")' in redo and "cmd(code)" in redo
    # 4.7 takes the score's URI form; before 4.7 the plain name is the registered one
    code = extract_function(QML, "editActionCode")
    assert '"action://notation/" + kind' in code
    assert "minor < 7" in code
    # Neither may claim the operation finished: MuseScore runs it later.
    assert '"undoRequested"' in undo
    assert '"redoRequested"' in redo


def test_the_session_token_is_provisioned_not_read_at_runtime() -> None:
    """A QML plugin cannot read a file, so the installer substitutes the token.

    Qt 6 refuses XMLHttpRequest access to file:// URLs, and its synchronous form
    is a no-op, so any run-time read silently leaves the bridge unauthenticated.
    """
    assert 'property string provisionedToken: "@MCP_SESSION_TOKEN@"' in QML
    # No run-time file read of any kind, only the comment explaining why.
    assert "new XMLHttpRequest" not in QML
    assert "Qt.resolvedUrl" not in QML
    applied = extract_function(QML, "applyToken")
    assert 'tokenSource = "provisioned"' in applied
    assert 'tokenSource = "trust-on-first-use"' in applied
    # The placeholder must not be accepted as a token.
    assert '"@MCP_SESSION"' in applied


def test_the_token_is_never_logged() -> None:
    for match in re.finditer(r"console\.log\((.*?)\);", QML, re.S):
        assert "expectedToken" not in match.group(1)
        assert "command.token" not in match.group(1)
        assert "presented" not in match.group(1)


def test_destructive_replacement_requires_confirmation() -> None:
    body = extract_function(QML, "applyLiveChunk")
    assert "DESTRUCTIVE_REPLACEMENT_NOT_CONFIRMED" in body
    assert 'params.replaceRange !== true' in body
    assert 'ownership !== "managed"' in body
    assert "dryRun" in body


def test_managed_replacement_only_clears_owned_material() -> None:
    body = extract_function(QML, "clearManagedMaterial")
    # Ownership is intersected with the request range, and only the part not
    # covered by the incoming payload is cleared.
    assert "ownedListFor" in body
    assert "subtractIntervals" in body
    assert "clearIntervalToRests" in body
    # A destructive whole-range delete must not appear in the managed path.
    assert 'cmd("delete")' not in body


def test_destructive_path_is_separate_and_explicit() -> None:
    body = extract_function(QML, "replaceRangeDestructively")
    assert 'cmd("delete")' in body
    assert "selectRange" in body


def test_save_refuses_to_open_a_modal_dialog() -> None:
    body = extract_function(QML, "saveScoreCommand")
    assert "SAVE_REQUIRES_PATH" in body
    assert "modal" in body


def test_close_refuses_to_discard_unsaved_work_silently() -> None:
    body = extract_function(QML, "closeCurrentScoreCommand")
    assert "UNSAVED_CHANGES" in body
    assert "discardUnsavedChanges" in body


def test_lifecycle_commands_report_before_and_after_state() -> None:
    for name in ("saveScoreCommand", "writeCurrentScore", "closeCurrentScoreCommand"):
        body = extract_function(QML, name)
        assert '"before"' in body
        assert '"after"' in body or "lifecycleState()" in body


def test_score_writes_are_wrapped_in_an_undo_transaction() -> None:
    body = extract_function(QML, "executeScoreWrite")
    assert "startNamedCmd(name)" in body
    named = extract_function(QML, "startNamedCmd")
    assert "curScore.startCmd(name)" in named and "curScore.startCmd()" in named
    assert "curScore.endCmd()" in body
    assert "curScore.endCmd(true)" in body


def test_pitch_spelling_keeps_concert_and_written_separate() -> None:
    body = extract_function(QML, "applyPitchDetails")
    assert "note.tpc1" in body
    assert "note.tpc2" in body
    assert "pitchData.tpc1" in body
    assert "pitchData.tpc2" in body


def test_note_insertion_uses_the_sounding_pitch() -> None:
    body = extract_function(QML, "insertLiveEvent")
    assert "soundingMidi" in body
    assert "cursor.addNote" in body


def test_tempo_uses_the_derived_musescore_value() -> None:
    body = extract_function(QML, "insertLiveDirection")
    assert "direction.museScoreTempo" in body
    assert "quarterNotesPerMinute" in body
    assert "element.followText = false" in body


def test_percussion_noteheads_and_stems_are_applied() -> None:
    head = extract_function(QML, "noteHeadGroupFor")
    assert "HEAD_CROSS" in head
    assert "HEAD_XCIRCLE" in head
    assert "HEAD_DIAMOND" in head
    details = extract_function(QML, "applyPitchDetails")
    assert "note.headGroup" in details
    assert "chord.stemDirection" in details


def test_native_replace_instrument_is_verified() -> None:
    body = extract_function(QML, "replaceInstrumentCommand")
    assert "curScore.replaceInstrument" in body
    assert "UNSUPPORTED_MUSESCORE_API" in body
    assert "REPLACE_INSTRUMENT_NO_EFFECT" in body
    assert "fallbackInstrumentId" in body


def test_idempotency_cache_is_bounded() -> None:
    body = extract_function(QML, "cacheEnvelope")
    assert "idempotencyLimit" in body
    assert "idempotencyOrder.shift()" in body
    assert "property int idempotencyLimit: 256" in QML


def test_client_tracking_can_forget_a_client() -> None:
    assert "function forgetClient" in QML
    body = extract_function(QML, "forgetClient")
    assert "clients.splice" in body
    assert "delete clientState" in body


def test_measure_boundaries_have_a_cursor_fallback() -> None:
    body = extract_function(QML, "measureBoundaries")
    assert "nextMeasure" in body
    assert "newCursor()" in body


# --------------------------------------------------------------- JS execution
@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not available")
def test_extracted_javascript_parses() -> None:
    body = "\n".join(extract_function(QML, name) for name in function_names())
    prelude = """
    var api={websocketserver:{send:function(){},listen:function(){},onMessage:function(){}}};
    var curScore=null, scores=[], root={};
    var Element={DYNAMIC:1,STAFF_TEXT:2,REHEARSAL_MARK:3,TEMPO_TEXT:4};
    var NoteHead={HEAD_CROSS:1,HEAD_XCIRCLE:2,HEAD_DIAMOND:3,HEAD_TRIANGLE_UP:4,
                  HEAD_TRIANGLE_DOWN:5,HEAD_SLASH:6,HEAD_PLUS:7};
    var Qt={quit:function(){},resolvedUrl:function(x){return x;}};
    var XMLHttpRequest=function(){this.open=function(){};this.send=function(){};
                                  this.status=404;this.responseText="";};
    var clients=[], clientState={}, idempotencyCache={}, idempotencyOrder=[], idempotencyLimit=256;
    var expectedToken="", tokenSource="none", readScoreAttempted=false, readScoreCount=0;
    var liveDocumentId="", liveRevision=0, liveChunks={}, ownedRanges={}, ownedAnnotations=[];
    var commandCount=0, rejectedCount=0, bridgePort=8765, maximumMessageBytes=8388608;
    var protocolVersion="1.0", acceptedProtocolVersions=["1.0"];
    var minimumMuseScoreMajor=4, minimumMuseScoreMinor=4, minimumMuseScoreUpdate=0;
    var minimumMuseScoreVersion="4.4.0";
    function cmd(){} function readScore(){return null;} function writeScore(){return true;}
    function closeScore(){} function newElement(){return {};}
    """
    result = run_node(prelude + body, "--check")
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not available")
def test_interval_arithmetic_behaves_correctly() -> None:
    """Exercise the ownership interval helpers in a real JavaScript engine."""
    helpers = "\n".join(
        extract_function(QML, name)
        for name in ("mergeIntervals", "subtractIntervals", "clipIntervals")
    )
    script = (
        helpers
        + """
        var out = {
          merged: mergeIntervals([{start:0,end:10},{start:5,end:20},{start:30,end:40}]),
          subtracted: subtractIntervals([{start:0,end:20}], [{start:5,end:10}]),
          clipped: clipIntervals([{start:0,end:100}], 10, 20),
          empty: mergeIntervals([])
        };
        console.log(JSON.stringify(out));
        """
    )
    result = run_node(script)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["merged"] == [{"start": 0, "end": 20}, {"start": 30, "end": 40}]
    assert payload["subtracted"] == [{"start": 0, "end": 5}, {"start": 10, "end": 20}]
    assert payload["clipped"] == [{"start": 10, "end": 20}]
    assert payload["empty"] == []


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not available")
def test_parameter_fingerprint_binds_a_key_to_its_request() -> None:
    helpers = "\n".join(
        extract_function(QML, name) for name in ("stableStringify", "fingerprint", "utf8Length")
    )
    script = (
        helpers
        + """
        var a = fingerprint("saveScore " + stableStringify({path:"/a", format:"mscz"}));
        var b = fingerprint("saveScore " + stableStringify({format:"mscz", path:"/a"}));
        var c = fingerprint("saveScore " + stableStringify({path:"/b", format:"mscz"}));
        var d = fingerprint("exportScore " + stableStringify({path:"/a", format:"mscz"}));
        console.log(JSON.stringify({
          sameRegardlessOfKeyOrder: a === b,
          differentParams: a !== c,
          differentAction: a !== d,
          asciiBytes: utf8Length("abc"),
          accentBytes: utf8Length("\\u00e9"),
          cjkBytes: utf8Length("\\u97f3")
        }));
        """
    )
    result = run_node(script)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["sameRegardlessOfKeyOrder"] is True
    assert payload["differentParams"] is True
    assert payload["differentAction"] is True
    assert payload["asciiBytes"] == 3
    assert payload["accentBytes"] == 2
    assert payload["cjkBytes"] == 3


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not available")
def test_tempo_display_text_uses_the_beat_unit() -> None:
    script = extract_function(QML, "tempoDisplayText") + """
    console.log(JSON.stringify({
      plain: tempoDisplayText({bpm: 120, beatUnit: "quarter", beatUnitDots: 0}),
      dotted: tempoDisplayText({bpm: 72, beatUnit: "quarter", beatUnitDots: 1}),
      explicit: tempoDisplayText({bpm: 90, value: "Andante"})
    }));
    """
    result = run_node(script)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["plain"].endswith("= 120")
    assert ". = 72" in payload["dotted"]
    assert payload["explicit"] == "Andante"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not available")
def test_every_notehead_the_payload_names_gets_its_musescore_head() -> None:
    """The live payload names noteheads as MusicXML does (src/percussion.py).

    MusicXML's "x" is MuseScore's cross and MusicXML's "cross" is MuseScore's
    plus, so a map keyed by MuseScore's names would draw a plus as an X.
    """
    from src.percussion import MUSESCORE_TO_MUSICXML_NOTEHEAD

    # "withx" has no MusicXML name of its own and is written as "x".
    expected = {musicxml: "HEAD_" + musescore.upper().replace("-", "_")
                for musescore, musicxml in MUSESCORE_TO_MUSICXML_NOTEHEAD.items()
                if musescore not in ("normal", "withx")}
    expected |= {"inverted-triangle": "HEAD_TRIANGLE_DOWN",
                 "back-slashed": "HEAD_SLASHED2"}
    names = [*expected, "square", "normal"]
    script = (
        "var NoteHead = new Proxy({}, {get: function(target, name) { return name; }});\n"
        + extract_function(QML, "noteHeadGroupFor")
        + "\nvar names = " + json.dumps(names) + ";\n"
        + "var out = {}; names.forEach(function(name) { out[name] = noteHeadGroupFor(name); });\n"
        + "console.log(JSON.stringify(out));\n"
    )
    result = run_node(script)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert {name: payload[name] for name in expected} == expected
    assert payload["square"] is None
    assert payload["normal"] is None


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not available")
def test_a_failed_chunk_puts_the_ownership_records_back() -> None:
    script = (
        "var ownedRanges = {'0': {'0': [{start: 0, end: 480}]}};\n"
        "var ownedAnnotations = [{tick: 0, track: 0, text: 'p'}];\n"
        + extract_function(QML, "snapshotOwnership") + "\n"
        + extract_function(QML, "restoreOwnership") + "\n"
        + """
        var before = JSON.stringify({r: ownedRanges, a: ownedAnnotations});
        var saved = snapshotOwnership();
        ownedRanges['0']['0'] = [];
        ownedRanges['1'] = {'0': [{start: 0, end: 960}]};
        ownedAnnotations.splice(0, 1);
        restoreOwnership(saved);
        console.log(JSON.stringify({
          restored: JSON.stringify({r: ownedRanges, a: ownedAnnotations}) === before
        }));
        """
    )
    result = run_node(script)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"restored": True}

    body = extract_function(QML, "applyLiveChunk")
    snapshot = body.index("var ownershipBefore = snapshotOwnership();")
    write = body.index("executeScoreWrite(", snapshot)
    restore = body.index("restoreOwnership(ownershipBefore)", write)
    assert "isError(written)" in body[write:restore]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not available")
def test_an_inserted_note_or_rest_reports_the_tick_it_was_put_at() -> None:
    script = (
        """
        function requireParams() { return null; }
        function errorResult(code) { return {error: code}; }
        function executeScoreWrite(operation) { return operation(); }
        function cursorAt() {
          return {tick: 960, staffIdx: 0, voice: 0,
                  setDuration: function() {},
                  addNote: function() { this.tick += 480; },
                  addRest: function() { this.tick += 480; }};
        }
        """
        + extract_function(QML, "addNoteAt") + "\n"
        + extract_function(QML, "addRestAt") + "\n"
        + """
        var duration = {numerator: 1, denominator: 4};
        console.log(JSON.stringify({
          note: addNoteAt({measure: 2, pitch: 60, duration: duration}).tick,
          rest: addRestAt({measure: 2, duration: duration}).tick
        }));
        """
    )
    result = run_node(script)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"note": 960, "rest": 960}


def test_an_unknown_modified_flag_is_not_reported_as_nothing_discarded() -> None:
    body = extract_function(QML, "closeCurrentScoreCommand")
    assert '"discardedUnsavedChanges": before.dirtyKnown ? Boolean(before.dirty) : null' in body


def test_only_a_modified_flag_that_says_modified_is_trusted() -> None:
    """A missing or false flag is not "clean": closing would lose the edits."""
    source = (ROOT / "musescore-mcp-websocket.qml").read_text(encoding="utf-8")
    body = re.search(r"function scoreIsDirty\(score\) \{(.*?)\n    \}", source, re.S).group(1)
    assert "value === true" in body and "return null;" in body
    assert "Boolean(value)" not in body
