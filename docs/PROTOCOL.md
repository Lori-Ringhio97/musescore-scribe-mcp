# MuseScore Bridge Protocol 1.0

The QML plugin exposes a localhost WebSocket request/response protocol. It is an internal transport for the Python MCP server, not an MCP transport itself.

## Request

```json
{
  "protocolVersion": "1.0",
  "requestId": "uuid",
  "idempotencyKey": "uuid-for-writes",
  "action": "getStatus",
  "params": {}
}
```

`requestId` is mandatory. `idempotencyKey` is mandatory for actions classified as writes.

## Success response

```json
{
  "protocolVersion": "1.0",
  "requestId": "uuid",
  "status": "success",
  "result": {}
}
```

## Error response

```json
{
  "protocolVersion": "1.0",
  "requestId": "uuid",
  "status": "error",
  "error": {
    "code": "NO_SCORE",
    "message": "No score is currently open in MuseScore",
    "details": null
  }
}
```

## Reliability

The Python client serializes send/receive pairs. Reads and idempotent writes may
be retried once after reconnecting. The same request and idempotency key are
retained for a retry.

The bridge caches a bounded set of write *results* by idempotency key. A repeated
write returns that result without reapplying the mutation - re-stamped with the
retry's own `requestId`, because a client correlates replies by request id and
would otherwise reject its own retry. A replayed answer carries
`"replayed": true`.

An idempotency key presented again with different parameters is refused with
`IDEMPOTENCY_KEY_REUSED`: that is a caller mistake, and replaying the earlier
result would silently discard the new request.

Live chunks are deduplicated the same way, by `chunkId`. The id includes a
fingerprint of the chunk's contents, so rewriting the same measures produces a
different id; a reused id carrying different content is refused with
`CHUNK_ID_REUSED`.

There is no WebSocket keepalive. The bridge runs on MuseScore's main thread, and
a legitimate operation - saving or exporting a large score - blocks that thread
for longer than any ping timeout. A keepalive would close the connection while
the command was still running, and MuseScore terminates on an internal assertion
if a plugin then replies to a client that has gone away. Liveness is enforced by
the per-command timeout instead.

## Operations MuseScore completes asynchronously

Opening a score, closing one, undo, and redo are carried out on MuseScore's own
event loop, which only runs after the plugin's command handler has returned. A
reply therefore states what was *requested*, never that it has happened:

| Action | Reply field | How the result is confirmed |
|---|---|---|
| `openScore` | `becameCurrent` | The server polls `getStatus` until the opened score is current, and raises `PostconditionError` if it never becomes current |
| `closeCurrentScore` | `closeRequested`, `closed` | The server polls until the score is gone. On MuseScore 4.7.4 and 4.7.6 to 4.7.8 it never is - see COMPATIBILITY.md |
| `undo` | `undoRequested` | Read the score again |
| `redo` | `redoRequested` | Read the score again |

A plugin cannot wait for these itself: blocking its handler stops the very event
loop that performs the operation.

## Main actions

Read actions include:

- `ping`;
- `getStatus`;
- `getCapabilities`;
- `listOpenScores`;
- `getScoreMetadata`;
- `getScoreRange`;
- `getLiveSession`;
- `getSelection`;
- `selectMeasure`.

Write actions include:

- `openScore`;
- `saveScore`;
- `saveScoreAs`;
- `exportScore`;
- `closeCurrentScore`;
- `undo`;
- `redo`;
- `beginLiveSession`;
- `applyLiveChunk`;
- `endLiveSession`;
- `replaceInstrument`;
- `setScoreMetadata`;
- `setConcertPitch`;
- low-level absolute note/rest insertion and measure append.

Call `getCapabilities` rather than assuming every action is available in every MuseScore build.
