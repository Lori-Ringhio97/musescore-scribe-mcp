import QtQuick 2.9
import MuseScore 3.0

/*
 * MuseScore Scribe MCP Bridge
 *
 * A local WebSocket server that lets the MuseScore Scribe MCP Python
 * server read and edit the score that is open in this MuseScore window.
 *
 * Design notes that matter for correctness
 * ----------------------------------------
 *
 * Pitch transport
 *     MuseScore stores Note.pitch as the *sounding* pitch, Note.tpc1 as the
 *     concert spelling and Note.tpc2 as the written spelling. The payload
 *     carries all of them separately, so a B-flat, E-flat, F, or octave-
 *     transposing part reads correctly, plays correctly, and survives a
 *     Concert Pitch toggle without being respelled.
 *
 * Tempo
 *     A metronome mark is a beat unit plus a rate. The Python side converts
 *     the printed mark into quarter notes per second and sends it as
 *     museScoreTempo, so "eighth = 120" does not become "quarter = 120".
 *
 * Ownership
 *     Direct editing happens in a score a person may also be editing. The
 *     bridge records the tick ranges and annotations it wrote itself, and in
 *     the default "managed" ownership mode it only replaces those. A
 *     destructive whole-range replacement is a separate, explicit request and
 *     supports a dry run.
 *
 * Lifecycle
 *     Save, save-as, export, and close report the observable state before and
 *     after the command - path, dirty flag, score name - so the Python side
 *     can verify the postcondition instead of trusting that a command was
 *     issued.
 */
MuseScore {
    id: root
    // MuseScore 4.4 and newer build the Plugins menu entry from ``title``;
    // ``menuPath`` is kept for MuseScore 3 compatibility. Without a title the
    // plugin is discovered and listed under Manage plugins but has no usable
    // menu entry.
    title: "MuseScore Scribe MCP Bridge"
    menuPath: "Plugins.MuseScore Scribe MCP Bridge"
    description: "Local WebSocket bridge for live score transcription, inspection, export, and instrument replacement"
    categoryCode: "composing-arranging-tools"
    version: "1.0.0"
    requiresScore: false

    readonly property string protocolVersion: "1.0"
    readonly property var acceptedProtocolVersions: ["1.0"]
    // Field separator for the idempotency fingerprint. It must be a
    // character that cannot occur in an action name or in JSON, and it must
    // be written as an escape so this file stays plain text: an embedded NUL
    // byte makes every text tool treat the plugin as binary.
    readonly property string separator: "\u001f"

    // Formats writeScore actually produces, each verified by writing a file and
    // checking it is non-empty. MSCZ is listed as unsupported because MuseScore
    // 4.7.4's MSCZ writer refuses the request and raises a modal dialog, which
    // would block this bridge until a person dismissed it.
    readonly property var supportedWriteFormats: ({
        "musicxml": true,
        "xml": true,
        "mxl": true,
        "pdf": true,
        "png": true,
        "svg": true,
        "mid": true,
        "midi": true
    })
    readonly property var unsupportedWriteFormats: ({
        "mscz": true,
        "mscx": true
    })

    property int bridgePort: 8765
    property int minimumMuseScoreMajor: 4
    property int minimumMuseScoreMinor: 4
    property int minimumMuseScoreUpdate: 0
    property string minimumMuseScoreVersion: "4.4.0"
    // Matches DEFAULT_MAX_PAYLOAD_BYTES in src/config.py. Both sides must
    // agree or a large chunk fails asymmetrically.
    property int maximumMessageBytes: 8 * 1024 * 1024

    property var clients: []
    property var clientState: ({})
    property var idempotencyCache: ({})
    property var idempotencyOrder: []
    property int idempotencyLimit: 256

    property string expectedToken: ""
    property string tokenSource: "none"
    property bool readScoreAttempted: false
    property int readScoreCount: 0

    property string liveDocumentId: ""
    property int liveRevision: 0
    property var liveChunks: ({})
    // Ownership records: ownedRanges[staffIdx][voice] = [{start, end}]
    property var ownedRanges: ({})
    property var ownedAnnotations: []

    property int commandCount: 0
    property int rejectedCount: 0

    // ---------------------------------------------------------------------
    // Small helpers
    // ---------------------------------------------------------------------

    function errorResult(code, message, details) {
        return {
            "__mcpError": true,
            "code": code,
            "message": message,
            "details": details === undefined ? null : details
        };
    }

    function isError(value) {
        return Boolean(value && value.__mcpError);
    }

    function successEnvelope(requestId, result) {
        return {
            "protocolVersion": protocolVersion,
            "requestId": requestId || "",
            "status": "success",
            "result": result
        };
    }

    function errorEnvelope(requestId, code, message, details) {
        return {
            "protocolVersion": protocolVersion,
            "requestId": requestId || "",
            "status": "error",
            "error": {
                "code": code || "BRIDGE_ERROR",
                "message": message || "Unknown MuseScore bridge error",
                "details": details === undefined ? null : details
            }
        };
    }

    function sendEnvelope(clientId, envelope) {
        api.websocketserver.send(clientId, JSON.stringify(envelope));
    }

    function utf8Length(text) {
        // JSON payloads are ASCII-heavy but titles and lyrics are not, so the
        // limit is enforced on encoded bytes rather than on UTF-16 units.
        var value = String(text);
        var bytes = 0;
        for (var i = 0; i < value.length; i++) {
            var code = value.charCodeAt(i);
            if (code < 0x80) {
                bytes += 1;
            } else if (code < 0x800) {
                bytes += 2;
            } else if (code >= 0xD800 && code <= 0xDBFF) {
                bytes += 4;
                i++;
            } else {
                bytes += 3;
            }
        }
        return bytes;
    }

    function stableStringify(value) {
        if (value === null || value === undefined) {
            return "null";
        }
        if (typeof value !== "object") {
            return JSON.stringify(value);
        }
        if (Array.isArray(value)) {
            var items = [];
            for (var i = 0; i < value.length; i++) {
                items.push(stableStringify(value[i]));
            }
            return "[" + items.join(",") + "]";
        }
        var keys = Object.keys(value).sort();
        var parts = [];
        for (var k = 0; k < keys.length; k++) {
            parts.push(JSON.stringify(keys[k]) + ":" + stableStringify(value[keys[k]]));
        }
        return "{" + parts.join(",") + "}";
    }

    function fingerprint(text) {
        // FNV-1a over the canonical parameter text. It is a change detector,
        // not a security primitive: it binds an idempotency key to the exact
        // request it was issued for.
        var value = String(text);
        var hash = 0x811c9dc5;
        for (var i = 0; i < value.length; i++) {
            hash = hash ^ value.charCodeAt(i);
            hash = (hash * 0x01000193) >>> 0;
        }
        return hash.toString(16);
    }

    function safeValue(object, propertyName, fallback) {
        if (!object) {
            return fallback;
        }
        try {
            var value = object[propertyName];
            return value === undefined || value === null ? fallback : value;
        } catch (e) {
            return fallback;
        }
    }

    function safeText(object, propertyName) {
        var value = safeValue(object, propertyName, "");
        return value === undefined || value === null ? "" : String(value);
    }

    function safeMeta(score, tag) {
        if (!score) {
            return "";
        }
        try {
            return score.metaTag(tag) || "";
        } catch (e) {
            return "";
        }
    }

    // ---------------------------------------------------------------------
    // Authentication
    // ---------------------------------------------------------------------

    // The shared session token, written into this file by
    // scripts/install_plugin.py when it installs the plugin.
    //
    // It is provisioned at install time rather than read at run time because a
    // QML plugin cannot reliably read a file: Qt 6 refuses XMLHttpRequest
    // access to file:// URLs unless the host application opts in, and the
    // synchronous form of that request is a no-op - send() returns with the
    // request still in state OPENED and reading ``status`` throws. Substituting
    // the value on install needs no file access at all and behaves the same on
    // every platform.
    //
    // The installer replaces the whole line below and restricts the installed
    // file to the owner. An unsubstituted placeholder leaves the bridge in
    // trust-on-first-use mode, which is what a hand-copied plugin gets.
    property string provisionedToken: "@MCP_SESSION_TOKEN@"

    function applyToken(text) {
        var value = String(text || "").replace(/[\r\n\s]+$/, "").replace(/^[\r\n\s]+/, "");
        // The placeholder is deliberately shorter than a real token and is
        // rejected by the same length check.
        if (value.length >= 16 && value.indexOf("@MCP_SESSION") !== 0) {
            expectedToken = value;
            tokenSource = "provisioned";
            return;
        }
        expectedToken = "";
        tokenSource = "trust-on-first-use";
    }

    function authenticate(command, clientId) {
        var presented = command.token ? String(command.token) : "";
        if (tokenSource === "provisioned") {
            if (presented !== expectedToken) {
                return errorResult(
                    "AUTHENTICATION_FAILED",
                    "The command did not present the shared bridge session token."
                );
            }
            return null;
        }
        // The plugin was installed without a token being substituted into it.
        // The bridge still refuses to serve two different secrets in one
        // session: the first token seen is pinned, so another local process
        // cannot take over an established session.
        if (!expectedToken) {
            if (presented.length >= 16) {
                expectedToken = presented;
                tokenSource = "pinned";
            }
            return null;
        }
        if (presented !== expectedToken) {
            return errorResult(
                "AUTHENTICATION_FAILED",
                "Another session token is already bound to this bridge instance. "
                    + "Restart the plugin to bind a new one."
            );
        }
        return null;
    }

    // ---------------------------------------------------------------------
    // Idempotency
    // ---------------------------------------------------------------------

    // The cached entry holds the *result*, not a finished envelope. A retry
    // arrives with a new requestId, and a client that correlates replies by
    // requestId - as it must, to tell answers apart on one socket - rejects a
    // replay that still carries the first request's id.
    function cacheEnvelope(idempotencyKey, requestHash, result) {
        if (!idempotencyKey) {
            return;
        }
        if (idempotencyCache[idempotencyKey] === undefined) {
            idempotencyOrder.push(idempotencyKey);
        }
        idempotencyCache[idempotencyKey] = {
            "hash": requestHash,
            "result": result
        };
        while (idempotencyOrder.length > idempotencyLimit) {
            var oldKey = idempotencyOrder.shift();
            delete idempotencyCache[oldKey];
        }
    }

    function isWriteAction(action) {
        var writes = {
            "openScore": true,
            "saveScore": true,
            "saveScoreAs": true,
            "exportScore": true,
            "closeCurrentScore": true,
            "undo": true,
            "redo": true,
            "addNoteAt": true,
            "addRestAt": true,
            "appendMeasures": true,
            "beginLiveSession": true,
            "applyLiveChunk": true,
            "endLiveSession": true,
            "replaceInstrument": true,
            "setScoreMetadata": true,
            "setConcertPitch": true
        };
        return writes[action] === true;
    }

    // ---------------------------------------------------------------------
    // Protocol
    // ---------------------------------------------------------------------

    function trackClient(clientId) {
        if (clients.indexOf(clientId) < 0) {
            clients.push(clientId);
        }
        clientState[String(clientId)] = {"commands": 0};
    }

    function forgetClient(clientId) {
        var index = clients.indexOf(clientId);
        if (index >= 0) {
            clients.splice(index, 1);
        }
        delete clientState[String(clientId)];
    }

    function processMessage(message, clientId) {
        var requestId = "";
        var idempotencyKey = "";
        try {
            var size = utf8Length(message);
            if (size > maximumMessageBytes) {
                rejectedCount++;
                sendEnvelope(
                    clientId,
                    errorEnvelope("", "PAYLOAD_TOO_LARGE",
                        "WebSocket request is " + size + " bytes; the bridge limit is "
                            + maximumMessageBytes + " bytes.")
                );
                return;
            }

            var command = JSON.parse(message);
            if (!command || typeof command !== "object" || Array.isArray(command)) {
                rejectedCount++;
                sendEnvelope(clientId, errorEnvelope("", "INVALID_REQUEST", "Request must be a JSON object"));
                return;
            }
            requestId = command.requestId || "";
            idempotencyKey = command.idempotencyKey || "";

            if (acceptedProtocolVersions.indexOf(String(command.protocolVersion)) < 0) {
                rejectedCount++;
                sendEnvelope(
                    clientId,
                    errorEnvelope(requestId, "UNSUPPORTED_PROTOCOL",
                        "Expected protocolVersion " + protocolVersion,
                        {"accepted": acceptedProtocolVersions, "received": command.protocolVersion || null})
                );
                return;
            }
            if (!requestId) {
                rejectedCount++;
                sendEnvelope(clientId, errorEnvelope("", "INVALID_REQUEST", "Missing requestId"));
                return;
            }
            if (!command.action || typeof command.action !== "string") {
                rejectedCount++;
                sendEnvelope(clientId, errorEnvelope(requestId, "INVALID_REQUEST", "Missing action"));
                return;
            }
            if (command.params !== undefined
                    && (command.params === null || typeof command.params !== "object"
                        || Array.isArray(command.params))) {
                rejectedCount++;
                sendEnvelope(clientId, errorEnvelope(requestId, "INVALID_REQUEST", "params must be an object"));
                return;
            }

            var authFailure = authenticate(command, clientId);
            if (authFailure) {
                rejectedCount++;
                sendEnvelope(clientId, errorEnvelope(requestId, authFailure.code, authFailure.message));
                return;
            }

            var isWrite = isWriteAction(command.action);
            if (isWrite && !idempotencyKey) {
                rejectedCount++;
                sendEnvelope(
                    clientId,
                    errorEnvelope(requestId, "INVALID_REQUEST", "Write requests require idempotencyKey")
                );
                return;
            }

            var params = command.params || {};
            var requestHash = fingerprint(command.action + root.separator + stableStringify(params));
            if (isWrite && idempotencyCache[idempotencyKey] !== undefined) {
                var cached = idempotencyCache[idempotencyKey];
                if (cached.hash !== requestHash) {
                    rejectedCount++;
                    sendEnvelope(
                        clientId,
                        errorEnvelope(requestId, "IDEMPOTENCY_KEY_REUSED",
                            "This idempotency key was already used for a different "
                                + "command or different parameters.")
                    );
                    return;
                }
                // Answer the retry's own requestId, and say plainly that this
                // is a replay so a caller can distinguish it from a second
                // application of the command.
                var replay = successEnvelope(requestId, cached.result);
                replay.replayed = true;
                api.websocketserver.send(clientId, JSON.stringify(replay));
                return;
            }

            commandCount++;
            if (clientState[String(clientId)]) {
                clientState[String(clientId)].commands++;
            }

            var result = processCommand(command.action, params);
            var envelope;
            if (isError(result)) {
                envelope = errorEnvelope(requestId, result.code, result.message, result.details);
            } else {
                envelope = successEnvelope(requestId, result);
            }
            if (isWrite && !isError(result)) {
                cacheEnvelope(idempotencyKey, requestHash, result);
            }
            api.websocketserver.send(clientId, JSON.stringify(envelope));
        } catch (e) {
            sendEnvelope(
                clientId,
                errorEnvelope(requestId, "UNHANDLED_EXCEPTION", e.toString(), {"stack": e.stack || ""})
            );
        }
    }

    function processCommand(action, params) {
        switch (action) {
        case "ping": return {"pong": true, "protocolVersion": protocolVersion};
        case "getStatus": return getStatus();
        case "getCapabilities": return getCapabilities();
        case "listOpenScores": return listOpenScores();
        case "openScore": return openScoreCommand(params);
        case "saveScore": return saveScoreCommand(params);
        case "saveScoreAs": return saveScoreAsCommand(params);
        case "exportScore": return exportScoreCommand(params);
        case "closeCurrentScore": return closeCurrentScoreCommand(params);
        case "getScoreMetadata": return getScoreMetadata(curScore);
        case "getScoreRange": return getScoreRange(params);
        case "undo": return undoCommand();
        case "redo": return redoCommand();
        case "addNoteAt": return addNoteAt(params);
        case "addRestAt": return addRestAt(params);
        case "appendMeasures": return appendMeasures(params);
        case "selectMeasure": return selectMeasure(params);
        case "getSelection": return getSelection();
        case "getLiveSession": return getLiveSession();
        case "beginLiveSession": return beginLiveSession(params);
        case "applyLiveChunk": return applyLiveChunk(params);
        case "endLiveSession": return endLiveSession();
        case "replaceInstrument": return replaceInstrumentCommand(params);
        case "setScoreMetadata": return setScoreMetadataCommand(params);
        case "setConcertPitch": return setConcertPitchCommand(params);
        default:
            return errorResult("UNKNOWN_ACTION", "Unknown command: " + action);
        }
    }

    // ---------------------------------------------------------------------
    // Guards
    // ---------------------------------------------------------------------

    function requireScore() {
        if (!curScore) {
            return errorResult("NO_SCORE", "No score is currently open in MuseScore");
        }
        return null;
    }

    function requireParams(params, names) {
        var missing = [];
        for (var i = 0; i < names.length; i++) {
            if (params[names[i]] === undefined || params[names[i]] === null) {
                missing.push(names[i]);
            }
        }
        if (missing.length) {
            return errorResult("INVALID_PARAMS", "Missing required parameters: " + missing.join(", "));
        }
        return null;
    }

    // A named step shows in MuseScore's Edit menu - "Undo MCP: add note" - so
    // the person at the score can see which change an undo takes back. A build
    // whose startCmd takes no name falls back to an anonymous step.
    function startNamedCmd(name) {
        if (name) {
            try {
                curScore.startCmd(name);
                return;
            } catch (e) {
            }
        }
        curScore.startCmd();
    }

    function executeScoreWrite(operation, name) {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        startNamedCmd(name);
        try {
            var result = operation();
            if (isError(result)) {
                curScore.endCmd(true);
                return result;
            }
            curScore.endCmd();
            return result;
        } catch (e) {
            try {
                curScore.endCmd(true);
            } catch (ignored) {
            }
            return errorResult("WRITE_FAILED", e.toString(), {"stack": e.stack || ""});
        }
    }

    // ---------------------------------------------------------------------
    // Capabilities and status
    // ---------------------------------------------------------------------

    function museScoreVersionSupported() {
        var major = Number(safeValue(root, "mscoreMajorVersion", 0));
        var minor = Number(safeValue(root, "mscoreMinorVersion", 0));
        var update = Number(safeValue(root, "mscoreUpdateVersion", 0));
        if (major !== minimumMuseScoreMajor) {
            return major > minimumMuseScoreMajor;
        }
        if (minor !== minimumMuseScoreMinor) {
            return minor > minimumMuseScoreMinor;
        }
        return update >= minimumMuseScoreUpdate;
    }

    function hasNativeReplaceInstrument() {
        try {
            return Boolean(curScore && typeof curScore.replaceInstrument === "function");
        } catch (e) {
            return false;
        }
    }

    function getCapabilities() {
        return {
            "protocolVersion": protocolVersion,
            "acceptedProtocolVersions": acceptedProtocolVersions,
            "bridgeVersion": root.version,
            "minimumMuseScoreVersion": minimumMuseScoreVersion,
            "maximumMessageBytes": maximumMessageBytes,
            "authentication": {
                // "provisioned" means the installer substituted a token into
                // this plugin and only that token is accepted. "pinned" means no
                // token was provisioned and the bridge adopted the first one it
                // was offered; "trust-on-first-use" means it has not been
                // offered one yet.
                "mode": tokenSource,
                "tokenRequired": tokenSource === "provisioned",
                "tokenBound": Boolean(expectedToken)
            },
            "features": {
                "requestCorrelation": true,
                "idempotentWrites": true,
                "idempotencyBoundToParameters": true,
                "structuredScoreRanges": true,
                "fileLifecycle": true,
                "lifecyclePostconditionState": true,
                "scoreCreationViaMusicXML": true,
                "liveScoreEditing": true,
                "managedOwnershipReplacement": true,
                "destructiveRangeReplacement": true,
                "dryRunPreview": true,
                "beatUnitAwareTempo": true,
                "percussionNoteheads": true,
                "writtenAndSoundingPitch": true,
                "concertPitchToggle": true,
                "liveCoreNotation": [
                    "notes", "rests", "chords", "unpitched", "dynamics",
                    "staff-text", "rehearsal-marks", "tempo"
                ],
                "fidelityMusicXMLWorkflow": true,
                "nativeReplaceInstrument": hasNativeReplaceInstrument(),
                // What this MuseScore build actually permits, so a caller can
                // plan instead of discovering it through a failure.
                "writeFormats": Object.keys(supportedWriteFormats),
                "unsupportedWriteFormats": Object.keys(unsupportedWriteFormats),
                "canCloseScore": false,
                "canOpenWhileScoreIsOpen": false,
                "dirtyFlagReported": curScore ? scoreIsDirty(curScore) !== null : null,
                "singleScoreBridgeContext": true,
                "absoluteLowLevelInput": true,
                "selectionReading": true,
                "namedUndoSteps": true,
                "undoActionCode": editActionCode("undo")
            },
            "readActions": [
                "ping", "getStatus", "getCapabilities", "listOpenScores",
                "getScoreMetadata", "getScoreRange", "selectMeasure",
                "getSelection", "getLiveSession"
            ],
            "writeActions": [
                "openScore", "saveScore", "saveScoreAs", "exportScore",
                "closeCurrentScore", "undo", "redo", "addNoteAt", "addRestAt",
                "appendMeasures", "beginLiveSession", "applyLiveChunk",
                "endLiveSession", "replaceInstrument", "setScoreMetadata",
                "setConcertPitch"
            ]
        };
    }

    function getStatus() {
        return {
            "ready": museScoreVersionSupported(),
            "bridgeVersion": root.version,
            "protocolVersion": protocolVersion,
            "minimumMuseScoreVersion": minimumMuseScoreVersion,
            "supportedMuseScoreVersion": museScoreVersionSupported(),
            "port": bridgePort,
            "clientCount": clients.length,
            "commandCount": commandCount,
            "rejectedCount": rejectedCount,
            "authenticationMode": tokenSource,
            "museScoreVersion": {
                "encoded": safeValue(root, "mscoreVersion", 0),
                "major": safeValue(root, "mscoreMajorVersion", 0),
                "minor": safeValue(root, "mscoreMinorVersion", 0),
                "update": safeValue(root, "mscoreUpdateVersion", 0)
            },
            "division": safeValue(root, "division", 480),
            "hasCurrentScore": curScore !== null && curScore !== undefined,
            // Always true; the field is kept for protocol compatibility.
            // openScore itself refuses while a score is open (see
            // openScoreCommand).
            "readScoreAvailable": true,
            "readScoreAttempted": readScoreAttempted,
            "readScoreCount": readScoreCount,
            "liveSession": getLiveSession(),
            "currentScore": curScore ? getScoreMetadata(curScore) : null
        };
    }

    // ---------------------------------------------------------------------
    // Score inspection
    // ---------------------------------------------------------------------

    function getPartInfo(part, index) {
        var stavesCount = 0;
        try {
            stavesCount = part.staves ? part.staves.length : 0;
        } catch (e) {
            stavesCount = 0;
        }
        return {
            "index": index,
            "id": safeText(part, "id") || ("part-" + (index + 1)),
            "name": safeText(part, "longName") || safeText(part, "partName") || safeText(part, "instrumentId"),
            "shortName": safeText(part, "shortName"),
            "instrumentId": safeText(part, "instrumentId"),
            "staves": stavesCount
        };
    }

    function scoreDisplayTitle(score) {
        if (!score) {
            return "";
        }
        return safeMeta(score, "workTitle") || safeText(score, "title") || safeText(score, "scoreName");
    }

    function scorePath(score) {
        return safeText(score, "filePath") || safeText(score, "path") || "";
    }

    function getScoreMetadata(score) {
        if (!score) {
            return errorResult("NO_SCORE", "No score is currently open in MuseScore");
        }
        var partItems = [];
        try {
            var partCount = score.parts ? score.parts.length : 0;
            for (var i = 0; i < partCount; i++) {
                partItems.push(getPartInfo(score.parts[i], i));
            }
        } catch (e) {
            partItems = [];
        }
        return {
            "title": scoreDisplayTitle(score),
            "subtitle": safeMeta(score, "subtitle"),
            "composer": safeMeta(score, "composer"),
            "path": scorePath(score),
            "scoreName": safeText(score, "scoreName"),
            "measures": safeValue(score, "nmeasures", 0),
            "staves": safeValue(score, "nstaves", 0),
            "parts": partItems,
            "dirty": Boolean(safeValue(score, "dirty", false)),
            "durationSeconds": safeValue(score, "duration", 0),
            "concertPitch": concertPitchOf(score),
            "mcpDocumentId": safeMeta(score, "mcpDocumentId"),
            "mcpRevision": safeMeta(score, "mcpRevision")
        };
    }

    // A tonal pitch class as a name. MuseScore numbers spellings along the
    // circle of fifths, F double-flat at -1 up to B double-sharp at 33, so the
    // letter comes round every seven steps and each lap adds a sharp.
    function tpcName(tpc) {
        if (tpc < 0 || tpc > 34) {
            return "";
        }
        var alter = Math.floor((tpc + 1) / 7) - 2;
        var marks = "";
        for (var i = 0; i < Math.abs(alter); i++) {
            marks += alter < 0 ? "b" : "#";
        }
        return "FCGDAEB".charAt((tpc + 1) % 7) + marks;
    }

    function processLyrics(element) {
        var result = [];
        try {
            var lyrics = element.lyrics || [];
            for (var i = 0; i < lyrics.length; i++) {
                if (lyrics[i]) {
                    result.push({
                        "text": safeText(lyrics[i], "text"),
                        "verse": safeValue(lyrics[i], "verse", safeValue(lyrics[i], "no", 0)),
                        "syllabic": safeValue(lyrics[i], "syllabic", null)
                    });
                }
            }
        } catch (e) {
        }
        return result;
    }

    function processArticulations(element) {
        var result = [];
        try {
            var articulations = element.articulations || [];
            for (var i = 0; i < articulations.length; i++) {
                result.push({
                    "name": safeText(articulations[i], "name"),
                    "type": safeValue(articulations[i], "type", null),
                    "subtypeName": safeText(articulations[i], "subtypeName")
                });
            }
        } catch (e) {
        }
        return result;
    }

    function processChordRest(element, tick, measureStart, staff, voice) {
        if (!element) {
            return null;
        }
        var name = safeText(element, "name");
        if (name !== "Chord" && name !== "Rest") {
            return null;
        }
        var actualDuration = safeValue(element, "actualDuration", null);
        var writtenDuration = safeValue(element, "duration", null);
        var result = {
            "kind": name === "Chord" ? "chord" : "rest",
            "tick": tick,
            "offsetTicks": tick - measureStart,
            "durationTicks": actualDuration ? safeValue(actualDuration, "ticks", 0) : 0,
            "writtenDurationTicks": writtenDuration ? safeValue(writtenDuration, "ticks", 0) : 0,
            "staff": staff,
            "voice": voice,
            "track": staff * 4 + voice,
            "tuplet": safeValue(element, "tuplet", null) !== null,
            "lyrics": processLyrics(element),
            "articulations": processArticulations(element)
        };
        if (name === "Chord") {
            result.notes = [];
            result.stemDirection = safeValue(element, "stemDirection", null);
            try {
                var notes = element.notes || [];
                for (var i = 0; i < notes.length; i++) {
                    var note = notes[i];
                    result.notes.push({
                        // Note.pitch is the sounding pitch; tpc1 is the concert
                        // spelling and tpc2 the written spelling.
                        "soundingMidi": safeValue(note, "pitch", null),
                        "pitchMidi": safeValue(note, "pitch", null),
                        "tpc": safeValue(note, "tpc", null),
                        "tpcName": tpcName(safeValue(note, "tpc", -999)),
                        "tpc1": safeValue(note, "tpc1", null),
                        "tpc2": safeValue(note, "tpc2", null),
                        "tpcConcert": safeValue(note, "tpc1", null),
                        "concertName": tpcName(safeValue(note, "tpc1", -999)),
                        "writtenName": tpcName(safeValue(note, "tpc2", -999)),
                        "headGroup": safeValue(note, "headGroup", null),
                        "line": safeValue(note, "line", null),
                        "tieForward": safeValue(note, "tieForward", null) !== null,
                        "tieBack": safeValue(note, "tieBack", null) !== null,
                        "play": Boolean(safeValue(note, "play", true))
                    });
                }
            } catch (e) {
            }
        }
        return result;
    }

    function processAnnotation(annotation, tick, measureStart) {
        var track = Number(safeValue(annotation, "track", -1));
        var staff = track >= 0 ? Math.floor(track / 4) : safeValue(annotation, "staffIdx", null);
        return {
            "tick": tick,
            "offsetTicks": tick - measureStart,
            "track": track >= 0 ? track : null,
            "staff": staff,
            "name": safeText(annotation, "name"),
            "type": safeValue(annotation, "type", null),
            "subtype": safeValue(annotation, "subtype", null),
            "subtypeName": safeText(annotation, "subtypeName"),
            "text": safeText(annotation, "text") || safeText(annotation, "plainText"),
            "placement": safeValue(annotation, "placement", null),
            "tempo": safeValue(annotation, "tempo", null),
            "dynamicType": safeValue(annotation, "dynamicType", null)
        };
    }

    function numericTicks(value) {
        if (value === undefined || value === null) {
            return null;
        }
        if (typeof value === "number") {
            return Number(value);
        }
        var ticks = safeValue(value, "ticks", null);
        if (ticks !== null) {
            return Number(ticks);
        }
        var numerator = safeValue(value, "numerator", null);
        var denominator = safeValue(value, "denominator", null);
        if (numerator !== null && denominator !== null && Number(denominator) !== 0) {
            return Math.round(
                Number(numerator) * safeValue(root, "division", 480) * 4 / Number(denominator)
            );
        }
        return null;
    }

    function measureObjectStartTick(measure) {
        var firstSegment = safeValue(measure, "firstSegment", null);
        var tick = firstSegment ? numericTicks(safeValue(firstSegment, "tick", null)) : null;
        if (tick === null) {
            tick = numericTicks(safeValue(measure, "tick", null));
        }
        return tick;
    }

    function measureObjectLengthTicks(measure) {
        var length = numericTicks(safeValue(measure, "ticks", null));
        if (length === null || length <= 0) {
            length = numericTicks(safeValue(measure, "actualDuration", null));
        }
        if (length === null || length <= 0) {
            length = numericTicks(safeValue(measure, "timesigActual", null));
        }
        if (length === null || length <= 0) {
            length = numericTicks(safeValue(measure, "timesig", null));
        }
        return length;
    }

    function measureBoundaries(score) {
        var result = [];
        if (!score || score.nmeasures < 1) {
            return result;
        }

        var measure = safeValue(score, "firstMeasure", null);
        var lastMeasure = null;
        var guard = 0;
        while (measure && guard < score.nmeasures) {
            var startTick = measureObjectStartTick(measure);
            if (startTick === null || (result.length && startTick <= result[result.length - 1])) {
                result = [];
                break;
            }
            result.push(startTick);
            lastMeasure = measure;
            measure = safeValue(measure, "nextMeasure", null);
            guard++;
        }

        // Fallback for plugin builds where Measure navigation is unavailable.
        if (result.length !== score.nmeasures) {
            result = [];
            lastMeasure = null;
            var cursor = score.newCursor();
            cursor.rewind(0);
            for (var i = 0; i < score.nmeasures; i++) {
                result.push(Number(cursor.tick));
                lastMeasure = safeValue(cursor, "measure", lastMeasure);
                if (i < score.nmeasures - 1 && !cursor.nextMeasure()) {
                    return [];
                }
            }
        }

        var length = measureObjectLengthTicks(lastMeasure);
        if (length === null || length <= 0) {
            return [];
        }
        result.push(result[result.length - 1] + length);
        return result;
    }

    function collectAnnotations(startTick, endTick, startStaff, endStaff) {
        var annotations = [];
        var cursor = curScore.newCursor();
        cursor.rewindToTick(startTick);
        var segment = cursor.segment;
        while (segment && segment.tick < endTick) {
            try {
                var list = segment.annotations || [];
                for (var i = 0; i < list.length; i++) {
                    var item = processAnnotation(list[i], segment.tick, startTick);
                    if (item.staff === null || item.staff === undefined
                            || (item.staff >= startStaff && item.staff < endStaff)) {
                        annotations.push(item);
                    }
                }
            } catch (e) {
            }
            segment = segment.next;
        }
        return annotations;
    }

    function collectStream(startTick, endTick, measureStart, staff, voice) {
        var events = [];
        var cursor = curScore.newCursor();
        cursor.staffIdx = staff;
        cursor.voice = voice;
        cursor.rewindToTick(startTick);
        var guard = 0;
        while (cursor.segment && cursor.tick < endTick && guard < 100000) {
            guard++;
            var processed = processChordRest(cursor.element, cursor.tick, measureStart, staff, voice);
            if (processed) {
                events.push(processed);
            }
            if (!cursor.next()) {
                break;
            }
        }
        return events;
    }

    function getScoreRange(params) {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        var validation = requireParams(params, ["startMeasure", "endMeasure"]);
        if (validation) {
            return validation;
        }
        var startMeasure = Number(params.startMeasure);
        var endMeasure = Number(params.endMeasure);
        if (startMeasure < 1 || endMeasure < startMeasure || endMeasure > curScore.nmeasures) {
            return errorResult(
                "INVALID_RANGE",
                "Measure range must be within 1-" + curScore.nmeasures,
                {"startMeasure": startMeasure, "endMeasure": endMeasure}
            );
        }
        var startStaff = params.startStaff === undefined ? 0 : Number(params.startStaff);
        var endStaff = params.endStaff === undefined || params.endStaff === null
            ? curScore.nstaves : Number(params.endStaff);
        if (startStaff < 0 || endStaff <= startStaff || endStaff > curScore.nstaves) {
            return errorResult("INVALID_RANGE", "Invalid staff range");
        }

        var boundaries = measureBoundaries(curScore);
        if (boundaries.length !== curScore.nmeasures + 1) {
            return errorResult(
                "BOUNDARY_ERROR",
                "MuseScore did not expose exact measure boundaries; range read was aborted."
            );
        }
        var measures = [];
        for (var number = startMeasure; number <= endMeasure; number++) {
            var startTick = boundaries[number - 1];
            var endTick = boundaries[number];
            var measure = {
                "number": number,
                "physicalIndex": number,
                "startTick": startTick,
                "endTick": endTick,
                "durationTicks": endTick - startTick,
                "events": [],
                "annotations": []
            };
            for (var staff = startStaff; staff < endStaff; staff++) {
                for (var voice = 0; voice < 4; voice++) {
                    var stream = collectStream(startTick, endTick, startTick, staff, voice);
                    for (var i = 0; i < stream.length; i++) {
                        measure.events.push(stream[i]);
                    }
                }
            }
            if (params.includeAnnotations === undefined || Boolean(params.includeAnnotations)) {
                measure.annotations = collectAnnotations(startTick, endTick, startStaff, endStaff);
            }
            measures.push(measure);
        }
        return {
            "score": getScoreMetadata(curScore),
            "startMeasure": startMeasure,
            "endMeasure": endMeasure,
            "startStaff": startStaff,
            "endStaff": endStaff,
            "division": safeValue(root, "division", 480),
            "concertPitch": concertPitchOf(curScore),
            "measures": measures
        };
    }

    // ---------------------------------------------------------------------
    // File lifecycle
    // ---------------------------------------------------------------------

    function listOpenScores() {
        var result = [];
        var count = scores ? scores.length : 0;
        for (var i = 0; i < count; i++) {
            var score = scores[i];
            var item = getScoreMetadata(score);
            item.index = i;
            item.current = score === curScore;
            result.push(item);
        }
        return {"scores": result, "count": result.length};
    }

    function openScoreCommand(params) {
        var validation = requireParams(params, ["path"]);
        if (validation) {
            return validation;
        }
        // MuseScore 4's readScore only opens a file when no score is open. With
        // one already on screen it ignores the path and returns the score that
        // is current, so a bridge that carried on would silently edit the wrong
        // score - verified against MuseScore Studio 4.7.4. The bridge therefore
        // refuses, and says which score is in the way.
        //
        // A score the plugin itself opened can be closed with closeCurrentScore
        // first. A score the application opened - from the command line, or
        // through File > Open - can only be closed in MuseScore, because the
        // plugin API has no effect on it.
        var previous = lifecycleState();
        if (previous.hasScore) {
            return errorResult(
                "SCORE_ALREADY_OPEN",
                "MuseScore already has a score open, and its plugin API cannot "
                    + "open a file while one is. Close " + (previous.scoreName || "it")
                    + " first: use closeCurrentScore if the bridge opened it, "
                    + "otherwise close it in MuseScore.",
                {"open": previous}
            );
        }
        if (params.noninteractive === true) {
            return errorResult(
                "UNSUPPORTED_PARAM",
                "MuseScore does not implement a noninteractive readScore; omit the option."
            );
        }
        try {
            readScoreAttempted = true;
            readScoreCount++;
            resetLiveSessionState();
            var score = readScore(String(params.path), false);
            if (!score) {
                return errorResult(
                    "OPEN_SCORE_FAILED",
                    "MuseScore could not open the requested file.",
                    {"path": String(params.path), "readScoreCount": readScoreCount}
                );
            }
            // MuseScore switches the current score on its own event loop, so
            // curScore is still the previous one when this handler returns.
            // Report what was requested and what is observable now; the caller
            // confirms the postcondition by polling, which is the only place it
            // can be observed. Blocking here to wait for it would stop the very
            // event loop that performs the switch.
            return {
                "opened": true,
                "readScoreCount": readScoreCount,
                "previous": previous,
                "becameCurrent": curScore === score,
                "score": getScoreMetadata(score)
            };
        } catch (e) {
            return errorResult("OPEN_SCORE_FAILED", e.toString(),
                {"path": String(params.path), "readScoreCount": readScoreCount});
        }
    }

    function stillTheSameScore(before, after) {
        return Boolean(after.hasScore)
            && after.scoreName === before.scoreName
            && after.path === before.path
            && after.measures === before.measures
            && after.staves === before.staves;
    }

    // MuseScore 4.7 does not give a plugin a modified flag it can trust: on
    // 4.7.8 curScore.dirty is not there at all, and on 4.7.4 it read false
    // directly after the plugin had changed the score. Only "true" is
    // knowledge; reporting anything else as "clean" would let a caller close
    // the score believing there is nothing to lose. ``dirty`` is therefore null
    // unless the flag says the score is modified, and ``dirtyKnown`` says which.
    function scoreIsDirty(score) {
        var value = safeValue(score, "dirty", null);
        if (value === true) {
            return true;
        }
        return null;
    }

    function lifecycleState() {
        if (!curScore) {
            return {
                "hasScore": false,
                "path": "",
                "dirty": false,
                "dirtyKnown": true,
                "scoreName": ""
            };
        }
        var dirty = scoreIsDirty(curScore);
        return {
            "hasScore": true,
            "path": scorePath(curScore),
            "dirty": dirty,
            "dirtyKnown": dirty !== null,
            "scoreName": safeText(curScore, "scoreName"),
            "title": scoreDisplayTitle(curScore),
            "measures": safeValue(curScore, "nmeasures", 0),
            "staves": safeValue(curScore, "nstaves", 0)
        };
    }

    function saveScoreCommand(params) {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        var before = lifecycleState();
        if (!before.path) {
            // cmd("save") on an unsaved score opens a modal file dialog, which
            // would block the bridge until a person dismissed it.
            return errorResult(
                "SAVE_REQUIRES_PATH",
                "This score has no file path yet, and a plain Save would open a "
                    + "modal dialog. Use saveScoreAs with an explicit path.",
                {"before": before}
            );
        }
        try {
            cmd("save");
            var after = lifecycleState();
            return {
                "saved": true,
                "commandIssued": "save",
                "before": before,
                "after": after,
                "stillDirty": after.dirty,
                "score": getScoreMetadata(curScore)
            };
        } catch (e) {
            return errorResult("SAVE_SCORE_FAILED", e.toString(), {"before": before});
        }
    }

    function writeCurrentScore(params, operationName) {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        var validation = requireParams(params, ["path", "format"]);
        if (validation) {
            return validation;
        }
        var before = lifecycleState();
        var format = String(params.format).replace(/^\./, "");

        // MuseScore's writeScore cannot produce an MSCZ: its MSCZ writer reports
        // "MscNotationWriter::writeList | Not supported!!", leaves a zero-byte
        // file behind, and then MuseScore opens a modal error dialog. A modal
        // blocks MuseScore's main thread and with it this bridge, so the caller
        // times out, and replying to a client that has since disconnected
        // crashes MuseScore. Refusing is the only safe answer.
        // Verified against MuseScore Studio 4.7.4.
        if (unsupportedWriteFormats[format] === true) {
            return errorResult(
                "WRITE_FORMAT_UNSUPPORTED",
                "MuseScore cannot write " + format + " through its plugin API; "
                    + "attempting it opens a modal dialog and blocks the bridge. "
                    + "Export musicxml, mxl, pdf, png, svg, or mid instead, or "
                    + "save the score as " + format + " in MuseScore.",
                {
                    "path": String(params.path),
                    "format": format,
                    "supported": Object.keys(supportedWriteFormats),
                    "before": before
                }
            );
        }
        if (supportedWriteFormats[format] !== true) {
            return errorResult(
                "WRITE_FORMAT_UNKNOWN",
                "Unknown export format: " + format,
                {"format": format, "supported": Object.keys(supportedWriteFormats)}
            );
        }

        try {
            var ok = writeScore(curScore, String(params.path), format);
            var after = lifecycleState();
            if (!ok) {
                return errorResult(
                    operationName + "_FAILED",
                    "MuseScore writeScore returned false.",
                    {"path": String(params.path), "format": format, "before": before, "after": after}
                );
            }
            return {
                "success": true,
                "path": String(params.path),
                "format": format,
                "before": before,
                "after": after,
                "score": getScoreMetadata(curScore)
            };
        } catch (e) {
            return errorResult(operationName + "_FAILED", e.toString(),
                {"path": String(params.path), "format": format, "before": before});
        }
    }

    function saveScoreAsCommand(params) {
        return writeCurrentScore(params, "SAVE_AS");
    }

    function exportScoreCommand(params) {
        return writeCurrentScore(params, "EXPORT");
    }

    function closeCurrentScoreCommand(params) {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        var before = lifecycleState();
        // Close only with explicit permission whenever unsaved work might be
        // lost - which, on a build that cannot report the modified flag, is
        // *always*. Treating an unknown flag as "clean" would silently discard a
        // person's edits, so the unknown case demands the same confirmation as a
        // known-dirty score.
        var mightHaveUnsavedWork = before.dirty !== false;
        if (mightHaveUnsavedWork && params.discardUnsavedChanges !== true) {
            return errorResult(
                before.dirtyKnown ? "UNSAVED_CHANGES" : "UNSAVED_CHANGES_UNKNOWN",
                before.dirtyKnown
                    ? "The score has unsaved changes. Save it first, or pass "
                        + "discardUnsavedChanges=true to close it deliberately."
                    : "This MuseScore build does not report whether the score has "
                        + "unsaved changes, so the bridge cannot tell whether work "
                        + "would be lost. Pass discardUnsavedChanges=true to close "
                        + "it deliberately.",
                {"before": before}
            );
        }
        var score = curScore;
        var metadata = getScoreMetadata(score);
        var mechanism = "closeScore";
        try {
            closeScore(score);
        } catch (e) {
            return errorResult("CLOSE_SCORE_FAILED", e.toString(), {"before": before});
        }
        var after = lifecycleState();

        // Verify, do not assume. MuseScore 4's plugin closeScore can return
        // without doing anything and without raising, so fall back to the
        // application's own close action - but only when MuseScore has nothing
        // left to ask about. A modal prompt blocks MuseScore's main thread, and
        // with it this bridge, until a person dismisses it: the caller's request
        // times out, and replying to a client that has since disconnected
        // crashes MuseScore (ASSERT in WebSocketServerApi::send).
        if (stillTheSameScore(before, after)) {
            if (after.dirty !== false) {
                return errorResult(
                    "CLOSE_SCORE_NOT_APPLIED",
                    "MuseScore did not close the score, and it has unsaved "
                        + "changes, so the bridge will not use the application's "
                        + "close action - that would open a modal prompt and "
                        + "block the bridge. Save it with saveScoreAs first.",
                    {"before": before, "after": after, "score": metadata}
                );
            }
            // closeScore had no visible effect, which is expected: MuseScore
            // performs a project close on its event loop. Dispatch the
            // application's own close action as well - it is the one that works
            // for a score the application opened - and let the caller confirm.
            mechanism = "closeScore+file-close";
            try {
                cmd("file-close");
            } catch (closeError) {
                return errorResult("CLOSE_SCORE_FAILED", closeError.toString(),
                    {"before": before, "after": after, "mechanism": mechanism});
            }
            after = lifecycleState();
        }
        resetLiveSessionState();
        // "closeRequested" rather than "closed": whether the score is gone can
        // only be seen after MuseScore's event loop has run, so the caller polls
        // for it. Saying "closed" here would be a claim this handler cannot make.
        return {
            "closeRequested": true,
            "closed": !stillTheSameScore(before, after),
            "mechanism": mechanism,
            "before": before,
            "after": after,
            // Unknown when the build does not report the modified flag: the
            // caller allowed a discard, but whether there was anything to
            // discard cannot be told.
            "discardedUnsavedChanges": before.dirtyKnown ? Boolean(before.dirty) : null,
            "score": metadata
        };
    }

    function setScoreMetadataCommand(params) {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        return executeScoreWrite(function() {
            var applied = [];
            var tags = params.tags || {};
            var keys = Object.keys(tags);
            for (var i = 0; i < keys.length; i++) {
                try {
                    curScore.setMetaTag(String(keys[i]), String(tags[keys[i]]));
                    applied.push(keys[i]);
                } catch (ignored) {
                }
            }
            return {"applied": applied, "score": getScoreMetadata(curScore)};
        }, "MCP: score metadata");
    }

    // Concert pitch is a style of the score, "concertPitch". The plugin's
    // Score object has no property of that name, so it is read from the style.
    function concertPitchOf(score) {
        var style = safeValue(score, "style", null);
        if (style && typeof style.value === "function") {
            try {
                return Boolean(style.value("concertPitch"));
            } catch (ignored) {
            }
        }
        return Boolean(safeValue(score, "concertPitch", false));
    }

    // Only MuseScore's own "concert-pitch" action switches the display whole:
    // it respells the notes and transposes key signatures and chord symbols.
    // Setting the style alone respells the notes and leaves the key signature
    // and chord symbols written. The action runs on MuseScore's event loop,
    // after this handler has returned, so the reply states that the switch was
    // requested and the state as it was before; the caller reads it again.
    // MuseScore 4.7.5 to 4.7.8 do not run it for a plugin at all - they log
    // "no one can handle the action: concert-pitch", even with the score
    // clicked - so there the caller finds the state unchanged and says so.
    function setConcertPitchCommand(params) {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        var wanted = Boolean(params.concertPitch);
        var current = concertPitchOf(curScore);
        if (current === wanted) {
            return {"concertPitch": current, "changed": false, "requested": wanted};
        }
        try {
            cmd("concert-pitch");
            return {"concertPitch": current, "toggleRequested": true, "requested": wanted,
                    "effectVisibleAfterNextCommand": true};
        } catch (e) {
            return errorResult("CONCERT_PITCH_FAILED", e.toString());
        }
    }

    // ---------------------------------------------------------------------
    // Low-level editing
    // ---------------------------------------------------------------------

    function measureStartTick(measureNumber) {
        if (!curScore || measureNumber < 1 || measureNumber > curScore.nmeasures) {
            return -1;
        }
        var boundaries = measureBoundaries(curScore);
        if (boundaries.length !== curScore.nmeasures + 1) {
            return -1;
        }
        return boundaries[measureNumber - 1];
    }

    function fractionToTicks(value) {
        if (!value || Number(value.denominator) === 0) {
            return 0;
        }
        return Math.round(
            Number(value.numerator) * safeValue(root, "division", 480) * 4 / Number(value.denominator)
        );
    }

    function cursorAt(params) {
        var cursor = curScore.newCursor();
        cursor.staffIdx = params.staff === undefined ? 0 : Number(params.staff);
        cursor.voice = params.voice === undefined ? 0 : Number(params.voice);
        var startTick = measureStartTick(Number(params.measure));
        if (startTick < 0) {
            return null;
        }
        var targetTick = startTick + fractionToTicks(params.offset || {"numerator": 0, "denominator": 1});
        cursor.rewindToTick(targetTick);
        return cursor;
    }

    function addNoteAt(params) {
        var validation = requireParams(params, ["measure", "pitch", "duration"]);
        if (validation) {
            return validation;
        }
        return executeScoreWrite(function() {
            var cursor = cursorAt(params);
            if (!cursor) {
                return errorResult("INVALID_LOCATION", "Cannot locate measure " + params.measure);
            }
            cursor.setDuration(Number(params.duration.numerator), Number(params.duration.denominator));
            // addNote moves the cursor past the new note, so the tick it was
            // put at is read first.
            var tick = cursor.tick;
            cursor.addNote(Number(params.pitch), Boolean(params.addToChord));
            return {
                "inserted": "note",
                "measure": Number(params.measure),
                "tick": tick,
                "pitch": Number(params.pitch),
                "staff": cursor.staffIdx,
                "voice": cursor.voice
            };
        }, "MCP: add note");
    }

    function addRestAt(params) {
        var validation = requireParams(params, ["measure", "duration"]);
        if (validation) {
            return validation;
        }
        return executeScoreWrite(function() {
            var cursor = cursorAt(params);
            if (!cursor) {
                return errorResult("INVALID_LOCATION", "Cannot locate measure " + params.measure);
            }
            cursor.setDuration(Number(params.duration.numerator), Number(params.duration.denominator));
            var tick = cursor.tick;
            cursor.addRest();
            return {
                "inserted": "rest",
                "measure": Number(params.measure),
                "tick": tick,
                "staff": cursor.staffIdx,
                "voice": cursor.voice
            };
        }, "MCP: add rest");
    }

    function appendMeasures(params) {
        var count = params.count === undefined ? 1 : Number(params.count);
        if (count < 1 || count > 1000) {
            return errorResult("INVALID_PARAMS", "count must be between 1 and 1000");
        }
        return executeScoreWrite(function() {
            var before = curScore.nmeasures;
            // The score's own appendMeasures acts at once, inside the named
            // command. The "append-measure" action is only a fallback: from
            // MuseScore 4.7.6 a plugin's dispatch of it does nothing at all.
            if (typeof curScore.appendMeasures === "function") {
                curScore.appendMeasures(count);
            } else {
                for (var i = 0; i < count; i++) {
                    cmd("append-measure");
                }
            }
            var after = curScore.nmeasures;
            if (after !== before + count) {
                return errorResult(
                    "APPEND_MEASURES_INCOMPLETE",
                    "MuseScore appended " + (after - before) + " of " + count + " measures.",
                    {"before": before, "after": after}
                );
            }
            return {"appended": count, "measures": after};
        }, "MCP: append measures");
    }

    // MuseScore runs an action dispatched with cmd() on its event loop, which
    // only turns after this handler has returned. The reply therefore states
    // that the undo was requested, not that it has happened, and reports the
    // state as it was before. A caller that needs to see the result reads the
    // score again; by then the action has run.
    //
    // From 4.7 the score's own codes are "action://notation/undo" and
    // "action://notation/redo". The shortcut's "action://undo" is a router
    // that passes the action on to them; on 4.7.4 and 4.7.5 it did so for a
    // plugin too, but on 4.7.6 it logs "try call action: action://undo" and
    // stops there, so the bridge goes to the score's code directly. With
    // nothing left to undo MuseScore logs "no one can handle the action" and
    // does nothing. Plain "undo" is *not* registered on 4.7: dispatching it
    // logs "not a registered action: undo" and does nothing at all, with no
    // error reaching the caller. Before 4.7 the plain names are the registered
    // ones, and this bridge accepts MuseScore from 4.4, so the code follows the
    // version (editActionCode). Not yet exercised on 4.4-4.6.
    function editActionCode(kind) {
        var major = Number(safeValue(root, "mscoreMajorVersion", 0));
        var minor = Number(safeValue(root, "mscoreMinorVersion", 0));
        if (major === 4 && minor < 7) {
            return kind;
        }
        return "action://notation/" + kind;
    }

    function undoCommand() {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        try {
            var before = lifecycleState();
            var code = editActionCode("undo");
            cmd(code);
            return {
                "undoRequested": true,
                "actionCode": code,
                "effectVisibleAfterNextCommand": true,
                "before": before,
                "score": getScoreMetadata(curScore)
            };
        } catch (e) {
            return errorResult("UNDO_FAILED", e.toString());
        }
    }

    function redoCommand() {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        try {
            var before = lifecycleState();
            var code = editActionCode("redo");
            cmd(code);
            return {
                "redoRequested": true,
                "actionCode": code,
                "effectVisibleAfterNextCommand": true,
                "before": before,
                "score": getScoreMetadata(curScore)
            };
        } catch (e) {
            return errorResult("REDO_FAILED", e.toString());
        }
    }

    // Which measure a tick falls in, one-based, from the exact boundaries.
    function measureOfTick(boundaries, tick) {
        for (var index = 0; index < boundaries.length - 1; index++) {
            if (tick >= boundaries[index] && tick < boundaries[index + 1]) {
                return index + 1;
            }
        }
        return tick >= boundaries[boundaries.length - 1] ? boundaries.length - 1 : null;
    }

    // The tick of an element: its own segment's, found through its parents.
    function elementTick(element) {
        var node = element;
        for (var depth = 0; node && depth < 6; depth++) {
            if (node.type === Element.SEGMENT) {
                return node.tick;
            }
            node = node.parent;
        }
        return null;
    }

    // What the person at the score has selected, so "the bars I selected" can
    // be read and corrected. A range comes back as measures and staves; a list
    // selection - clicked notes - as the elements, up to a limit.
    function getSelection() {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        try {
            var selection = curScore.selection;
            var boundaries = measureBoundaries(curScore);
            var exact = boundaries.length === curScore.nmeasures + 1;
            var result = {"isRange": Boolean(selection.isRange), "elements": []};
            if (selection.isRange) {
                var startTick = selection.startSegment ? selection.startSegment.tick : 0;
                var endTick = selection.endSegment ? selection.endSegment.tick
                    : (exact ? boundaries[boundaries.length - 1] : null);
                result.startTick = startTick;
                result.endTick = endTick;
                result.startStaff = selection.startStaff;
                result.endStaff = selection.endStaff - 1;
                if (exact) {
                    result.startMeasure = measureOfTick(boundaries, startTick);
                    result.endMeasure = endTick === null ? null
                        : measureOfTick(boundaries, endTick - 1);
                }
                return result;
            }
            var elements = selection.elements || [];
            result.elementCount = elements.length;
            for (var i = 0; i < elements.length && i < 64; i++) {
                var element = elements[i];
                var tick = elementTick(element);
                var item = {
                    "type": safeValue(element, "name", String(element.type)),
                    "track": element.track,
                    "staff": Math.floor(element.track / 4),
                    "voice": element.track % 4,
                    "tick": tick
                };
                if (exact && tick !== null) {
                    item.measure = measureOfTick(boundaries, tick);
                }
                if (element.type === Element.NOTE) {
                    item.pitch = element.pitch;
                    item.tpc1 = element.tpc1;
                    item.tpc2 = element.tpc2;
                }
                result.elements.push(item);
            }
            return result;
        } catch (e) {
            return errorResult("SELECTION_READ_FAILED", e.toString());
        }
    }

    function selectMeasure(params) {
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        var validation = requireParams(params, ["measure"]);
        if (validation) {
            return validation;
        }
        var number = Number(params.measure);
        var boundaries = measureBoundaries(curScore);
        if (number < 1 || number > curScore.nmeasures) {
            return errorResult("INVALID_RANGE", "Measure must be within 1-" + curScore.nmeasures);
        }
        if (boundaries.length !== curScore.nmeasures + 1) {
            return errorResult("BOUNDARY_ERROR", "Exact measure boundaries are unavailable");
        }
        try {
            curScore.selection.clear();
            curScore.selection.selectRange(
                boundaries[number - 1], boundaries[number], 0, curScore.nstaves
            );
            return {
                "selected": true,
                "measure": number,
                "startTick": boundaries[number - 1],
                "endTick": boundaries[number]
            };
        } catch (e) {
            return errorResult("SELECTION_FAILED", e.toString());
        }
    }

    // ---------------------------------------------------------------------
    // Live session state and ownership
    // ---------------------------------------------------------------------

    function resetLiveSessionState() {
        liveDocumentId = "";
        liveRevision = 0;
        liveChunks = ({});
        ownedRanges = ({});
        ownedAnnotations = [];
    }

    function getLiveSession() {
        return {
            "active": Boolean(liveDocumentId),
            "documentId": liveDocumentId || null,
            "revision": liveRevision || null,
            "appliedChunks": Object.keys(liveChunks).length,
            "ownedStaffCount": Object.keys(ownedRanges).length,
            "ownedAnnotationCount": ownedAnnotations.length,
            "score": curScore ? getScoreMetadata(curScore) : null
        };
    }

    // A copy of the ownership records, taken before a chunk is applied. A
    // chunk that fails part-way is undone in the score by endCmd(true), and
    // the records it had already changed - intervals cleared, notes recorded,
    // annotations dropped - have to be put back with it, or they describe a
    // score that no longer exists.
    function snapshotOwnership() {
        return {
            "ranges": JSON.parse(JSON.stringify(ownedRanges)),
            "annotations": JSON.parse(JSON.stringify(ownedAnnotations))
        };
    }

    function restoreOwnership(snapshot) {
        ownedRanges = snapshot.ranges;
        ownedAnnotations = snapshot.annotations;
    }

    function ownedListFor(staff, voice, create) {
        var staffKey = String(staff);
        if (!ownedRanges[staffKey]) {
            if (!create) {
                return [];
            }
            ownedRanges[staffKey] = ({});
        }
        var voiceKey = String(voice);
        if (!ownedRanges[staffKey][voiceKey]) {
            if (!create) {
                return [];
            }
            ownedRanges[staffKey][voiceKey] = [];
        }
        return ownedRanges[staffKey][voiceKey];
    }

    function recordOwnership(staff, voice, startTick, endTick) {
        if (endTick <= startTick) {
            return;
        }
        var list = ownedListFor(staff, voice, true);
        list.push({"start": startTick, "end": endTick});
    }

    function mergeIntervals(intervals) {
        if (!intervals.length) {
            return [];
        }
        var sorted = intervals.slice().sort(function(a, b) { return a.start - b.start; });
        var merged = [{"start": sorted[0].start, "end": sorted[0].end}];
        for (var i = 1; i < sorted.length; i++) {
            var last = merged[merged.length - 1];
            if (sorted[i].start <= last.end) {
                last.end = Math.max(last.end, sorted[i].end);
            } else {
                merged.push({"start": sorted[i].start, "end": sorted[i].end});
            }
        }
        return merged;
    }

    function subtractIntervals(base, remove) {
        var result = base.slice();
        for (var r = 0; r < remove.length; r++) {
            var cut = remove[r];
            var next = [];
            for (var i = 0; i < result.length; i++) {
                var item = result[i];
                if (cut.end <= item.start || cut.start >= item.end) {
                    next.push(item);
                    continue;
                }
                if (cut.start > item.start) {
                    next.push({"start": item.start, "end": cut.start});
                }
                if (cut.end < item.end) {
                    next.push({"start": cut.end, "end": item.end});
                }
            }
            result = next;
        }
        return result;
    }

    function clipIntervals(intervals, start, end) {
        var result = [];
        for (var i = 0; i < intervals.length; i++) {
            var s = Math.max(intervals[i].start, start);
            var e = Math.min(intervals[i].end, end);
            if (e > s) {
                result.push({"start": s, "end": e});
            }
        }
        return result;
    }

    function eventCoverage(events, boundaries) {
        // Tick intervals the incoming payload will occupy, per staff and voice.
        var coverage = ({});
        for (var i = 0; i < events.length; i++) {
            var event = events[i];
            var measureIndex = Number(event.measure);
            if (measureIndex < 1 || measureIndex > boundaries.length - 1) {
                continue;
            }
            var start = boundaries[measureIndex - 1] + fractionToTicks(event.offset);
            var end = start + fractionToTicks(event.duration);
            var key = String(event.staff) + ":" + String(event.voice);
            if (!coverage[key]) {
                coverage[key] = [];
            }
            coverage[key].push({"start": start, "end": end});
        }
        return coverage;
    }

    function foreignElementsInRange(startTick, endTick, staffIndexes) {
        // Count chord/rest content and annotations that the bridge did not
        // write. Used by the dry-run preview and reported after a managed
        // replacement so the caller knows what was preserved.
        var chordRests = 0;
        var annotations = 0;
        for (var s = 0; s < staffIndexes.length; s++) {
            var staff = Number(staffIndexes[s]);
            for (var voice = 0; voice < 4; voice++) {
                var owned = mergeIntervals(clipIntervals(
                    ownedListFor(staff, voice, false), startTick, endTick));
                var stream = collectStream(startTick, endTick, startTick, staff, voice);
                for (var i = 0; i < stream.length; i++) {
                    if (stream[i].kind !== "chord") {
                        continue;
                    }
                    var tick = stream[i].tick;
                    var isOwned = false;
                    for (var o = 0; o < owned.length; o++) {
                        if (tick >= owned[o].start && tick < owned[o].end) {
                            isOwned = true;
                            break;
                        }
                    }
                    if (!isOwned) {
                        chordRests++;
                    }
                }
            }
        }
        var list = collectAnnotations(startTick, endTick, 0, curScore.nstaves);
        for (var a = 0; a < list.length; a++) {
            var item = list[a];
            if (staffIndexes.indexOf(item.staff) < 0 && staffIndexes.length) {
                continue;
            }
            var ownedAnnotation = false;
            for (var k = 0; k < ownedAnnotations.length; k++) {
                var record = ownedAnnotations[k];
                if (record.tick === item.tick && record.track === item.track
                        && record.text === item.text) {
                    ownedAnnotation = true;
                    break;
                }
            }
            if (!ownedAnnotation) {
                annotations++;
            }
        }
        return {"chords": chordRests, "annotations": annotations};
    }

    function clearIntervalToRests(staff, voice, startTick, endTick) {
        // Replacing content with rests in one voice is the only voice-precise
        // way to clear material; a range selection would take every voice.
        var cursor = curScore.newCursor();
        cursor.staffIdx = staff;
        cursor.voice = voice;
        cursor.rewindToTick(startTick);
        var guard = 0;
        var cleared = 0;
        while (cursor.segment && cursor.tick < endTick && guard < 100000) {
            guard++;
            var element = cursor.element;
            var name = element ? safeText(element, "name") : "";
            if (name === "Chord") {
                var duration = safeValue(element, "duration", null);
                var ticks = duration ? Number(safeValue(duration, "ticks", 0)) : 0;
                if (ticks > 0) {
                    var fractionTicks = safeValue(root, "division", 480) * 4;
                    cursor.setDuration(ticks, fractionTicks);
                }
                cursor.addRest();
                cleared++;
                cursor.rewindToTick(Math.min(endTick, cursor.tick));
                continue;
            }
            if (!cursor.next()) {
                break;
            }
        }
        return cleared;
    }

    function removeOwnedAnnotations(startTick, endTick, staffIndexes) {
        var removed = 0;
        if (typeof curScore.removeElement !== "function") {
            return removed;
        }
        var cursor = curScore.newCursor();
        cursor.rewindToTick(startTick);
        var segment = cursor.segment;
        var doomed = [];
        while (segment && segment.tick < endTick) {
            try {
                var list = segment.annotations || [];
                for (var i = 0; i < list.length; i++) {
                    var annotation = list[i];
                    var track = Number(safeValue(annotation, "track", -1));
                    var staff = track >= 0 ? Math.floor(track / 4) : -1;
                    if (staffIndexes.length && staffIndexes.indexOf(staff) < 0) {
                        continue;
                    }
                    var text = safeText(annotation, "text") || safeText(annotation, "plainText");
                    for (var k = 0; k < ownedAnnotations.length; k++) {
                        var record = ownedAnnotations[k];
                        if (record.tick === segment.tick && record.track === track
                                && record.text === text) {
                            doomed.push({"element": annotation, "index": k});
                            break;
                        }
                    }
                }
            } catch (e) {
            }
            segment = segment.next;
        }
        for (var d = doomed.length - 1; d >= 0; d--) {
            try {
                curScore.removeElement(doomed[d].element);
                ownedAnnotations.splice(doomed[d].index, 1);
                removed++;
            } catch (ignored) {
            }
        }
        return removed;
    }

    function prepareRange(params, boundaries) {
        var startMeasure = Number(params.startMeasure);
        var endMeasure = Number(params.endMeasure);
        if (startMeasure < 1 || endMeasure < startMeasure || endMeasure > curScore.nmeasures) {
            return errorResult("INVALID_RANGE", "Invalid live-sync measure range",
                {"startMeasure": startMeasure, "endMeasure": endMeasure,
                 "scoreMeasures": curScore.nmeasures});
        }
        var staffIndexes = [];
        var provided = params.staffIndexes || [];
        if (provided.length) {
            for (var i = 0; i < provided.length; i++) {
                var staff = Number(provided[i]);
                if (staff < 0 || staff >= curScore.nstaves) {
                    return errorResult("INVALID_RANGE", "Invalid staff index in live-sync payload",
                        {"staff": staff, "scoreStaves": curScore.nstaves});
                }
                staffIndexes.push(staff);
            }
        } else {
            for (var s = 0; s < curScore.nstaves; s++) {
                staffIndexes.push(s);
            }
        }
        return {
            "startTick": boundaries[startMeasure - 1],
            "endTick": boundaries[endMeasure],
            "staffIndexes": staffIndexes
        };
    }

    function replaceRangeDestructively(range) {
        var cleared = 0;
        for (var i = 0; i < range.staffIndexes.length; i++) {
            var staff = Number(range.staffIndexes[i]);
            curScore.selection.clear();
            curScore.selection.selectRange(range.startTick, range.endTick, staff, staff + 1);
            cmd("delete");
            cleared++;
        }
        curScore.selection.clear();
        return cleared;
    }

    function clearManagedMaterial(range, coverage) {
        var clearedIntervals = 0;
        for (var i = 0; i < range.staffIndexes.length; i++) {
            var staff = Number(range.staffIndexes[i]);
            for (var voice = 0; voice < 4; voice++) {
                var owned = mergeIntervals(clipIntervals(
                    ownedListFor(staff, voice, false), range.startTick, range.endTick));
                if (!owned.length) {
                    continue;
                }
                var key = String(staff) + ":" + String(voice);
                var keep = mergeIntervals(coverage[key] || []);
                var stale = subtractIntervals(owned, keep);
                for (var t = 0; t < stale.length; t++) {
                    clearIntervalToRests(staff, voice, stale[t].start, stale[t].end);
                    clearedIntervals++;
                }
                // Ownership for the cleared part is released.
                var remaining = subtractIntervals(owned, stale);
                ownedRanges[String(staff)][String(voice)] = remaining;
            }
        }
        return clearedIntervals;
    }

    // ---------------------------------------------------------------------
    // Live insertion
    // ---------------------------------------------------------------------

    // The payload names a notehead the way MusicXML does, and two MusicXML
    // names mean something else in MuseScore: MusicXML's "x" is MuseScore's
    // cross (HEAD_CROSS), and MusicXML's "cross" is MuseScore's plus
    // (HEAD_PLUS). The two-word names are accepted with a space, as MusicXML
    // spells them, or with a hyphen. A name with no MuseScore head ("square")
    // keeps the normal one.
    function noteHeadGroupFor(name) {
        if (!name || name === "normal") {
            return null;
        }
        try {
            var map = {
                "x": NoteHead.HEAD_CROSS,
                "cross": NoteHead.HEAD_PLUS,
                "circle-x": NoteHead.HEAD_XCIRCLE,
                "diamond": NoteHead.HEAD_DIAMOND,
                "triangle": NoteHead.HEAD_TRIANGLE_UP,
                "inverted triangle": NoteHead.HEAD_TRIANGLE_DOWN,
                "inverted-triangle": NoteHead.HEAD_TRIANGLE_DOWN,
                "slash": NoteHead.HEAD_SLASH,
                "slashed": NoteHead.HEAD_SLASHED1,
                "back slashed": NoteHead.HEAD_SLASHED2,
                "back-slashed": NoteHead.HEAD_SLASHED2,
                "circled": NoteHead.HEAD_CIRCLED,
                "do": NoteHead.HEAD_DO,
                "re": NoteHead.HEAD_RE,
                "mi": NoteHead.HEAD_MI,
                "fa": NoteHead.HEAD_FA,
                "so": NoteHead.HEAD_SOL,
                "la": NoteHead.HEAD_LA,
                "ti": NoteHead.HEAD_TI
            };
            var value = map[String(name)];
            return value === undefined ? null : value;
        } catch (e) {
            return null;
        }
    }

    function applyPitchDetails(cursor, pitchData) {
        if (!pitchData) {
            return;
        }
        try {
            var chord = cursor.element;
            if (!chord || !chord.notes || !chord.notes.length) {
                return;
            }
            var note = chord.notes[chord.notes.length - 1];
            // MuseScore stores Note.pitch at sounding pitch. tpc1 is the
            // concert spelling and tpc2 the transposed/written spelling.
            // Keeping the two distinct is required for B-flat/E-flat/F parts
            // and for toggling Concert Pitch without respelling the note.
            if (pitchData.tpc1 !== undefined && pitchData.tpc1 !== null) {
                note.tpc1 = Number(pitchData.tpc1);
            }
            if (pitchData.tpc2 !== undefined && pitchData.tpc2 !== null) {
                note.tpc2 = Number(pitchData.tpc2);
            } else if (pitchData.tpc !== undefined && pitchData.tpc !== null) {
                note.tpc2 = Number(pitchData.tpc);
            }
            var head = noteHeadGroupFor(pitchData.notehead);
            if (head !== null) {
                note.headGroup = head;
            }
            if (pitchData.stem === "up") {
                chord.stemDirection = 1;
            } else if (pitchData.stem === "down") {
                chord.stemDirection = 2;
            }
        } catch (ignored) {
        }
    }

    function insertLiveEvent(event, boundaries) {
        if (event.staff < 0 || event.staff >= curScore.nstaves) {
            return errorResult("INVALID_LOCATION", "Live event has an invalid staff",
                {"staff": event.staff, "scoreStaves": curScore.nstaves, "eventId": event.eventId});
        }
        if (event.voice < 0 || event.voice > 3) {
            return errorResult("INVALID_LOCATION", "Live event has an invalid voice",
                {"voice": event.voice, "eventId": event.eventId});
        }
        var measureIndex = Number(event.measure);
        if (measureIndex < 1 || measureIndex > curScore.nmeasures) {
            return errorResult("INVALID_LOCATION", "Live event addresses a measure outside the score",
                {"measure": measureIndex, "scoreMeasures": curScore.nmeasures,
                 "eventId": event.eventId});
        }
        var cursor = cursorAt({
            "measure": measureIndex,
            "offset": event.offset,
            "staff": Number(event.staff),
            "voice": Number(event.voice)
        });
        if (!cursor) {
            return errorResult("INVALID_LOCATION", "Cannot locate live event",
                {"eventId": event.eventId});
        }
        var startTick = boundaries[measureIndex - 1] + fractionToTicks(event.offset);
        var endTick = startTick + fractionToTicks(event.duration);
        cursor.setDuration(Number(event.duration.numerator), Number(event.duration.denominator));
        if (event.kind === "rest") {
            cursor.addRest();
            recordOwnership(Number(event.staff), Number(event.voice), startTick, endTick);
            return {"kind": "rest"};
        }
        var pitches = event.pitches || [];
        if (!pitches.length) {
            return errorResult("INVALID_EVENT", "A live note/chord requires at least one pitch",
                {"eventId": event.eventId});
        }
        for (var i = 0; i < pitches.length; i++) {
            var midiPitch = pitches[i].soundingMidi !== undefined
                ? Number(pitches[i].soundingMidi)
                : Number(pitches[i].midi);
            cursor.addNote(midiPitch, i > 0);
            applyPitchDetails(cursor, pitches[i]);
        }
        recordOwnership(Number(event.staff), Number(event.voice), startTick, endTick);
        return {"kind": event.kind, "pitches": pitches.length};
    }

    function directionElementType(kind) {
        if (kind === "dynamic") {
            return Element.DYNAMIC;
        }
        if (kind === "words") {
            return Element.STAFF_TEXT;
        }
        if (kind === "rehearsal") {
            return Element.REHEARSAL_MARK;
        }
        if (kind === "tempo") {
            return Element.TEMPO_TEXT;
        }
        return -1;
    }

    function tempoDisplayText(direction) {
        if (direction.value) {
            return String(direction.value);
        }
        var unit = direction.beatUnit ? String(direction.beatUnit) : "quarter";
        var dots = Number(direction.beatUnitDots || 0);
        var symbol = {"whole": "𝅝", "half": "𝅗𝅥",
                      "quarter": "𝅘𝅥", "eighth": "𝅘𝅥𝅮",
                      "16th": "𝅘𝅥𝅯", "32nd": "𝅘𝅥𝅰"}[unit];
        var label = symbol ? symbol : unit;
        for (var i = 0; i < dots; i++) {
            label += ".";
        }
        return label + " = " + String(direction.bpm);
    }

    function insertLiveDirection(direction, boundaries) {
        var type = directionElementType(direction.kind);
        if (type < 0) {
            return {"inserted": false, "warning": "Unsupported live direction: " + direction.kind};
        }
        try {
            var measureIndex = Number(direction.measure);
            var cursor = cursorAt({
                "measure": measureIndex,
                "offset": direction.offset,
                "staff": Number(direction.staff),
                "voice": Number(direction.voice || 0)
            });
            if (!cursor) {
                return {"inserted": false, "warning": "Cannot locate live direction"};
            }
            var element = newElement(type);
            if (!element) {
                return {"inserted": false, "warning": "MuseScore could not create direction element"};
            }
            var text = "";
            if (direction.kind === "dynamic") {
                text = String(direction.value || "mf");
                try {
                    element.dynamicType = text;
                } catch (ignoredDynamic) {
                    element.text = text;
                }
            } else if (direction.kind === "tempo") {
                text = tempoDisplayText(direction);
                element.text = text;
                // museScoreTempo is quarter notes per second, derived on the
                // Python side from the beat unit, its dots, and the printed
                // rate. followText is disabled so MuseScore keeps that value
                // instead of re-deriving one from the text.
                var tempoValue = direction.museScoreTempo;
                if (tempoValue === undefined || tempoValue === null) {
                    if (direction.quarterNotesPerMinute !== undefined
                            && direction.quarterNotesPerMinute !== null) {
                        tempoValue = Number(direction.quarterNotesPerMinute) / 60.0;
                    } else if (direction.bpm) {
                        tempoValue = Number(direction.bpm) / 60.0;
                    }
                }
                if (tempoValue !== undefined && tempoValue !== null) {
                    try {
                        element.followText = false;
                    } catch (ignoredFollow) {
                    }
                    try {
                        element.tempo = Number(tempoValue);
                    } catch (ignoredTempo) {
                    }
                }
            } else {
                text = String(direction.value || "");
                element.text = text;
            }
            cursor.add(element);
            var tick = boundaries[Math.max(0, measureIndex - 1)] + fractionToTicks(direction.offset);
            ownedAnnotations.push({
                "tick": tick,
                "track": Number(direction.staff) * 4 + Number(direction.voice || 0),
                "text": text
            });
            while (ownedAnnotations.length > 4096) {
                ownedAnnotations.shift();
            }
            return {"inserted": true};
        } catch (e) {
            return {"inserted": false, "warning": e.toString()};
        }
    }

    // ---------------------------------------------------------------------
    // Live session commands
    // ---------------------------------------------------------------------

    function beginLiveSession(params) {
        var validation = requireParams(params, ["documentId", "revision", "measureCount", "staffCount"]);
        if (validation) {
            return validation;
        }
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        var documentId = String(params.documentId);
        var revision = Number(params.revision);
        if (Number(params.measureCount) !== Number(curScore.nmeasures)) {
            return errorResult(
                "LIVE_STRUCTURE_MISMATCH",
                "The current MuseScore score has a different measure count.",
                {"expected": Number(params.measureCount), "actual": Number(curScore.nmeasures)}
            );
        }
        if (Number(params.staffCount) !== Number(curScore.nstaves)) {
            return errorResult(
                "LIVE_STRUCTURE_MISMATCH",
                "The current MuseScore score has a different staff count.",
                {"expected": Number(params.staffCount), "actual": Number(curScore.nstaves)}
            );
        }
        if (liveDocumentId && liveDocumentId !== documentId && params.allowRebind !== true) {
            return errorResult(
                "LIVE_SESSION_CONFLICT",
                "The current score is bound to another canonical document.",
                {"currentDocumentId": liveDocumentId, "requestedDocumentId": documentId}
            );
        }
        if (liveDocumentId === documentId && liveRevision !== revision
                && params.allowRevisionUpdate !== true) {
            return errorResult(
                "LIVE_REVISION_CONFLICT",
                "Set allowRevisionUpdate=true when binding a newer canonical revision.",
                {"currentRevision": liveRevision, "requestedRevision": revision}
            );
        }
        var rebinding = liveDocumentId !== documentId;
        liveDocumentId = documentId;
        liveRevision = revision;
        liveChunks = ({});
        if (rebinding) {
            ownedRanges = ({});
            ownedAnnotations = [];
        }
        try {
            curScore.setMetaTag("mcpDocumentId", liveDocumentId);
            curScore.setMetaTag("mcpRevision", String(liveRevision));
            if (params.title) {
                curScore.setMetaTag("workTitle", String(params.title));
            }
            if (params.composer) {
                curScore.setMetaTag("composer", String(params.composer));
            }
        } catch (ignored) {
        }
        return {
            "bound": true,
            "documentId": liveDocumentId,
            "revision": liveRevision,
            "rebound": rebinding,
            "score": getScoreMetadata(curScore)
        };
    }

    function endLiveSession() {
        var previous = getLiveSession();
        resetLiveSessionState();
        return {"ended": true, "previous": previous};
    }

    function applyLiveChunk(params) {
        var validation = requireParams(
            params,
            ["documentId", "revision", "chunkId", "startMeasure", "endMeasure", "events"]
        );
        if (validation) {
            return validation;
        }
        if (!liveDocumentId || liveDocumentId !== String(params.documentId)) {
            return errorResult(
                "LIVE_SESSION_REQUIRED",
                "Call beginLiveSession for this document before applying live chunks.",
                {"activeDocumentId": liveDocumentId || null}
            );
        }
        if (liveRevision !== Number(params.revision)) {
            return errorResult(
                "LIVE_REVISION_CONFLICT",
                "The live chunk revision does not match the bound canonical revision.",
                {"currentRevision": liveRevision, "chunkRevision": Number(params.revision)}
            );
        }
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        var ownership = params.ownership ? String(params.ownership) : "managed";
        if (ownership !== "managed" && ownership !== "range") {
            return errorResult("INVALID_PARAMS", "ownership must be 'managed' or 'range'");
        }
        if (ownership === "range" && params.replaceRange !== true) {
            return errorResult(
                "DESTRUCTIVE_REPLACEMENT_NOT_CONFIRMED",
                "ownership='range' deletes every element in the requested measure "
                    + "range on the selected staves. Pass replaceRange=true to confirm."
            );
        }

        var boundaries = measureBoundaries(curScore);
        if (boundaries.length !== curScore.nmeasures + 1) {
            return errorResult("BOUNDARY_ERROR", "Exact measure boundaries are unavailable");
        }
        var range = prepareRange(params, boundaries);
        if (isError(range)) {
            return range;
        }

        var events = params.events || [];
        var directions = params.directions || [];
        var coverage = eventCoverage(events, boundaries);
        var foreign = foreignElementsInRange(range.startTick, range.endTick, range.staffIndexes);

        if (params.dryRun === true) {
            var ownedPreview = 0;
            for (var s = 0; s < range.staffIndexes.length; s++) {
                for (var v = 0; v < 4; v++) {
                    ownedPreview += mergeIntervals(clipIntervals(
                        ownedListFor(range.staffIndexes[s], v, false),
                        range.startTick, range.endTick)).length;
                }
            }
            return {
                "applied": false,
                "dryRun": true,
                "chunkId": String(params.chunkId),
                "ownership": ownership,
                "range": {
                    "startMeasure": Number(params.startMeasure),
                    "endMeasure": Number(params.endMeasure),
                    "startTick": range.startTick,
                    "endTick": range.endTick
                },
                "staffIndexes": range.staffIndexes,
                "wouldInsertEvents": events.length,
                "wouldInsertDirections": directions.length,
                "ownedIntervalsInRange": ownedPreview,
                "foreignElementsInRange": foreign,
                "wouldDeleteForeignElements": ownership === "range" ? foreign : {"chords": 0, "annotations": 0}
            };
        }

        // A chunk is applied once. A retried delivery of the same chunk returns
        // the first result, but the same id carrying *different* content is a
        // caller mistake, not a retry: replaying the old result would silently
        // drop the new material. The content is fingerprinted so the two cases
        // can be told apart.
        var chunkId = String(params.chunkId);
        var chunkFingerprint = fingerprint(stableStringify({
            "events": events,
            "directions": directions,
            "ownership": ownership,
            "replaceRange": params.replaceRange === true,
            "staffIndexes": params.staffIndexes || []
        }));
        var cachedChunk = liveChunks[chunkId];
        if (cachedChunk !== undefined) {
            if (cachedChunk.fingerprint !== chunkFingerprint) {
                return errorResult(
                    "CHUNK_ID_REUSED",
                    "This chunkId was already applied with different content. "
                        + "Rebuild the chunk so its id reflects what it carries, "
                        + "or send it under a new id.",
                    {"chunkId": chunkId}
                );
            }
            return cachedChunk.result;
        }

        var ownershipBefore = snapshotOwnership();
        var written = executeScoreWrite(function() {
            var clearedDetail;
            if (ownership === "range") {
                clearedDetail = {
                    "mode": "range",
                    "staves": replaceRangeDestructively(range),
                    "deletedForeignElements": foreign
                };
            } else {
                var clearedIntervals = clearManagedMaterial(range, coverage);
                var removedAnnotations = removeOwnedAnnotations(
                    range.startTick, range.endTick, range.staffIndexes);
                clearedDetail = {
                    "mode": "managed",
                    "clearedIntervals": clearedIntervals,
                    "removedOwnedAnnotations": removedAnnotations,
                    "preservedForeignElements": foreign
                };
            }

            var insertedEvents = 0;
            var insertedDirections = 0;
            var warnings = [];
            for (var i = 0; i < events.length; i++) {
                var eventResult = insertLiveEvent(events[i], boundaries);
                if (isError(eventResult)) {
                    return eventResult;
                }
                insertedEvents++;
            }
            for (var d = 0; d < directions.length; d++) {
                var directionResult = insertLiveDirection(directions[d], boundaries);
                if (directionResult.inserted) {
                    insertedDirections++;
                } else if (directionResult.warning) {
                    warnings.push(directionResult.warning);
                }
            }
            try {
                curScore.doLayout();
            } catch (ignoredLayout) {
            }
            try {
                curScore.setMetaTag("mcpRevision", String(liveRevision));
            } catch (ignoredMeta) {
            }
            var result = {
                "applied": true,
                "chunkId": chunkId,
                "documentId": liveDocumentId,
                "revision": liveRevision,
                "ownership": ownership,
                "range": {
                    "startMeasure": Number(params.startMeasure),
                    "endMeasure": Number(params.endMeasure),
                    "startTick": range.startTick,
                    "endTick": range.endTick
                },
                "staffIndexes": range.staffIndexes,
                "cleared": clearedDetail,
                "insertedEvents": insertedEvents,
                "insertedDirections": insertedDirections,
                "warnings": warnings
            };
            liveChunks[chunkId] = {"fingerprint": chunkFingerprint, "result": result};
            return result;
        }, "MCP: live update");
        if (isError(written)) {
            restoreOwnership(ownershipBefore);
        }
        return written;
    }

    function replaceInstrumentCommand(params) {
        var validation = requireParams(params, ["partIndex", "targetInstrumentId"]);
        if (validation) {
            return validation;
        }
        var missing = requireScore();
        if (missing) {
            return missing;
        }
        var partIndex = Number(params.partIndex);
        if (!curScore.parts || partIndex < 0 || partIndex >= curScore.parts.length) {
            return errorResult("INVALID_PART", "partIndex is outside the current score",
                {"partIndex": partIndex, "parts": curScore.parts ? curScore.parts.length : 0});
        }
        if (typeof curScore.replaceInstrument !== "function") {
            return errorResult(
                "UNSUPPORTED_MUSESCORE_API",
                "This MuseScore build does not expose Score.replaceInstrument(part, instrumentId)."
            );
        }
        if (params.documentId && liveDocumentId && String(params.documentId) !== liveDocumentId) {
            return errorResult("LIVE_SESSION_CONFLICT",
                "Instrument replacement documentId does not match the live session",
                {"liveDocumentId": liveDocumentId, "requested": String(params.documentId)});
        }
        return executeScoreWrite(function() {
            var part = curScore.parts[partIndex];
            var before = getPartInfo(part, partIndex);
            var primary = String(params.targetInstrumentId);
            var fallback = params.fallbackInstrumentId ? String(params.fallbackInstrumentId) : "";
            var used = primary;
            try {
                curScore.replaceInstrument(part, primary);
            } catch (firstError) {
                if (!fallback || fallback === primary) {
                    return errorResult("REPLACE_INSTRUMENT_FAILED", firstError.toString(),
                        {"partIndex": partIndex, "instrumentId": primary});
                }
                try {
                    curScore.replaceInstrument(part, fallback);
                    used = fallback;
                } catch (secondError) {
                    return errorResult(
                        "REPLACE_INSTRUMENT_FAILED",
                        secondError.toString(),
                        {"primaryError": firstError.toString(), "partIndex": partIndex,
                         "instrumentId": primary, "fallbackInstrumentId": fallback}
                    );
                }
            }
            if (params.revision) {
                liveRevision = Number(params.revision);
            }
            try {
                curScore.doLayout();
            } catch (ignoredLayout) {
            }
            var after = getPartInfo(curScore.parts[partIndex], partIndex);
            if (after.instrumentId && after.instrumentId === before.instrumentId
                    && before.instrumentId !== used) {
                return errorResult(
                    "REPLACE_INSTRUMENT_NO_EFFECT",
                    "MuseScore accepted the call but the part instrument did not change; "
                        + "the instrument id is probably unknown to this MuseScore build.",
                    {"partIndex": partIndex, "requested": used, "before": before, "after": after}
                );
            }
            return {
                "replaced": true,
                "partIndex": partIndex,
                "instrumentId": used,
                "before": before,
                "part": after,
                "revision": liveRevision || null
            };
        }, "MCP: replace instrument");
    }

    // ---------------------------------------------------------------------
    // Startup
    // ---------------------------------------------------------------------

    function websocketServerMembers() {
        // Enumerated at startup because MuseScore's websocket API is not
        // documented for plugins, and whether it offers a disconnect signal
        // decides whether the bridge can avoid replying to a client that has
        // gone away - see the ASSERT in WebSocketServerApi::send.
        if (typeof api === "undefined" || !api.websocketserver) {
            return "n/a";
        }
        var names = [];
        try {
            for (var key in api.websocketserver) {
                names.push(key);
            }
        } catch (e) {
            return "not enumerable: " + e.toString();
        }
        return names.join(",");
    }

    function startupDiagnostics() {
        // Printed unconditionally so a failed start is diagnosable from
        // MuseScore's log without guessing. Run MuseScore with -d to see it.
        var apiPresent = typeof api !== "undefined";
        var members = "unavailable";
        if (apiPresent) {
            try {
                members = Object.keys(api).join(",");
            } catch (e) {
                members = "not enumerable: " + e.toString();
            }
        }
        return "MCPBRIDGE diagnostics"
            + " version=" + root.version
            + " api=" + apiPresent
            + " apiMembers=[" + members + "]"
            + " websocketserver=" + (apiPresent ? String(Boolean(api.websocketserver)) : "n/a")
            + " wsMembers=[" + websocketServerMembers() + "]"
            + " museScore=" + safeValue(root, "mscoreMajorVersion", "?")
            + "." + safeValue(root, "mscoreMinorVersion", "?")
            + "." + safeValue(root, "mscoreUpdateVersion", "?")
            + " versionSupported=" + museScoreVersionSupported()
            + " curScore=" + Boolean(curScore)
            + " tokenSource=" + root.tokenSource;
    }

    // Guards against listening twice if onRun is ever entered again.
    property bool listening: false

    function startListening() {
        if (listening) {
            return;
        }
        try {
            api.websocketserver.listen(bridgePort, function(clientId) {
                trackClient(clientId);
                console.log("MCPBRIDGE client connected: " + clientId);
                api.websocketserver.onMessage(clientId, function(message) {
                    processMessage(message, clientId);
                });
            });
        } catch (e) {
            console.log(
                "MCPBRIDGE ABORT: could not listen on port " + bridgePort + ": " + e.toString()
            );
            Qt.quit();
            return;
        }
        listening = true;
        console.log(
            "MCPBRIDGE READY " + root.version + " listening on port " + bridgePort
                + " (protocol " + protocolVersion + ", auth " + tokenSource + ")"
        );
    }

    onRun: {
        // Apply the provisioned token first, so the log states which
        // authentication mode the bridge actually ended up in.
        applyToken(provisionedToken);
        console.log(startupDiagnostics());
        if (typeof api === "undefined" || !api.websocketserver) {
            console.log(
                "MCPBRIDGE ABORT: this MuseScore build does not expose "
                    + "api.websocketserver to plugins. MuseScore Studio "
                    + minimumMuseScoreVersion + " or newer is required."
            );
            Qt.quit();
            return;
        }
        if (!museScoreVersionSupported()) {
            console.log(
                "MCPBRIDGE ABORT: MuseScore Studio " + minimumMuseScoreVersion
                    + " or newer is required for readScore/writeScore/closeScore."
            );
            Qt.quit();
            return;
        }
        startListening();
    }
}
