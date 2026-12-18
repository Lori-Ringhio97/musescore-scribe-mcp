# Contributing

Contributions are welcome through issues and pull requests.

## Development setup

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest
python scripts/smoke_test.py
```

## Contribution requirements

- Keep source code, comments, tests, and documentation in English.
- Preserve the canonical score as the source of truth.
- Add Pydantic validation for new score fields.
- Add MusicXML tests for new notation features.
- Keep live actions deterministic and idempotent.
- Do not make read operations mutate MuseScore.
- Use absolute score addresses instead of GUI selection state.
- Document any feature that is fidelity-only rather than directly live.
- Include tests for transposing instruments when pitch semantics change.

## QML changes

MuseScore plugin APIs are release-sensitive. Keep the declared minimum version accurate, expose capability flags, and make unsupported behavior return structured errors rather than silently succeeding.

Every score write must run inside `executeScoreWrite` and be listed in `isWriteAction` so an idempotency key is required.

## Pull requests

Describe:

- the user-visible behavior;
- the canonical schema impact;
- the MusicXML impact;
- the live-mode impact;
- supported MuseScore versions;
- tests performed, including any real GUI test.
