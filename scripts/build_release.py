#!/usr/bin/env python3
"""Build the release archive and its SHA-256 checksum.

The archive is meant to be self-contained and clean: it holds the server, the
plugin, the tests, the scripts and the documentation, and it deliberately holds
nothing else. Everything excluded is excluded for a reason:

* build and cache directories, which are reproducible and machine-specific,
* virtual environments, which are not portable at all,
* coverage and test output, which describes one run rather than the release,
* any score, MusicXML, MSCZ, PDF or MIDI file, so no one's music is shipped,
* the session token, log files, and workspace state, which are personal data.

Membership is decided by an allow-list of paths plus an explicit deny-list of
patterns, so a new stray file in the working tree cannot silently end up in a
release. The archive is written with fixed timestamps and sorted entries, which
makes two builds of the same source produce the same bytes.

Usage:

    python scripts/build_release.py
    python scripts/build_release.py --output-dir dist --version 1.0.0
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Top-level entries that belong in a release.
INCLUDE = (
    "server.py",
    "musescore-mcp-websocket.qml",
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    "README.md",
    "CHANGELOG.md",
    "LICENSE",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "GUI_TEST_RESULTS.md",
    "COMPATIBILITY.md",
    "setup.sh",
    "setup.ps1",
    "start_server.sh",
    "start_server.bat",
    ".gitignore",
    ".env.example",
    "src",
    "tests",
    "scripts",
    "docs",
    ".github",
)

# Never shipped, wherever they appear.
DENY_PATTERNS = (
    "*.pyc",
    "*.pyo",
    "*.so",
    "*.log",
    "*.mscz",
    "*.mscx",
    "*.mscz,",
    "*.musicxml",
    "*.mxl",
    "*.mid",
    "*.midi",
    "*.pdf",
    "*.png",
    "*.svg",
    "*.wav",
    "*.mp3",
    "*.ogg",
    "*.sqlite",
    "*.orig",
    "*.rej",
    "*.previous",
    ".session-token",
    ".musescore-mcp-token",
    "coverage.xml",
    ".coverage",
    "TEST_RESULTS.txt",
)

DENY_DIRECTORIES = frozenset(
    {
        "__pycache__",
        ".git",
        ".venv",
        "venv",
        ".runtime",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "htmlcov",
        "build",
        "dist",
        "node_modules",
        ".idea",
        ".vscode",
        "workspace",
        "scores",
    }
)

# A fixed timestamp, so the same source produces the same archive bytes.
FIXED_TIMESTAMP = (2026, 1, 1, 0, 0, 0)


def project_version() -> str:
    # a pattern rather than tomllib, which Python 3.10 does not have
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    found = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    if not found:
        raise SystemExit("pyproject.toml names no version")
    return found.group(1)


def denied(path: Path) -> str | None:
    """Return the reason ``path`` is excluded, or None when it is included."""
    relative = path.relative_to(ROOT)
    for part in relative.parts[:-1]:
        if part in DENY_DIRECTORIES:
            return f"inside {part}/"
    if relative.name in DENY_DIRECTORIES:
        return f"is {relative.name}/"
    for pattern in DENY_PATTERNS:
        if fnmatch.fnmatch(relative.name, pattern):
            return f"matches {pattern}"
    return None


def collect() -> tuple[list[Path], list[tuple[str, str]]]:
    files: list[Path] = []
    excluded: list[tuple[str, str]] = []
    for entry in INCLUDE:
        source = ROOT / entry
        if not source.exists():
            continue
        if source.is_file():
            reason = denied(source)
            if reason:
                excluded.append((entry, reason))
            else:
                files.append(source)
            continue
        for path in sorted(source.rglob("*")):
            if not path.is_file():
                continue
            reason = denied(path)
            if reason:
                excluded.append((str(path.relative_to(ROOT)), reason))
            else:
                files.append(path)
    return sorted(set(files)), excluded


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    parser.add_argument("--version", default=None)
    parser.add_argument("--name", default="musescore-scribe-mcp")
    parser.add_argument("--json", default=None)
    args = parser.parse_args()

    version = args.version or project_version()
    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{args.name}-v{version}"
    archive = output_dir / f"{stem}.zip"

    files, excluded = collect()
    if not files:
        raise SystemExit("nothing to package")

    # Refuse to ship a plugin that still holds someone's session token: the
    # installer substitutes it into the installed copy, never into the source.
    plugin = ROOT / "musescore-mcp-websocket.qml"
    if plugin.exists():
        text = plugin.read_text(encoding="utf-8")
        if "@MCP_SESSION_TOKEN@" not in text:
            raise SystemExit(
                "musescore-mcp-websocket.qml has no @MCP_SESSION_TOKEN@ "
                "placeholder; it looks like an installed copy with a real token "
                "substituted in and must not be released."
            )

    archive.unlink(missing_ok=True)
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for path in files:
            relative = path.relative_to(ROOT)
            info = zipfile.ZipInfo(f"{stem}/{relative.as_posix()}", date_time=FIXED_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            # Preserve only the execute bit, and normalise everything else.
            mode = 0o755 if path.stat().st_mode & 0o100 else 0o644
            info.external_attr = mode << 16
            bundle.writestr(info, path.read_bytes())

    checksum = sha256(archive)
    checksum_path = archive.with_suffix(".zip.sha256")
    checksum_path.write_text(f"{checksum}  {archive.name}\n", encoding="utf-8")

    report = {
        "archive": str(archive),
        "sha256": checksum,
        "sha256_file": str(checksum_path),
        "bytes": archive.stat().st_size,
        "file_count": len(files),
        "excluded_count": len(excluded),
        "excluded_sample": excluded[:20],
        "version": version,
    }
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"{archive}  ({archive.stat().st_size:,} bytes, {len(files)} files)")
    print(f"sha256  {checksum}")
    if excluded:
        print(f"excluded {len(excluded)} path(s) from the working tree")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
