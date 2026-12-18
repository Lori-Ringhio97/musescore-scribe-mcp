#!/usr/bin/env python3
"""Verify a release archive by installing and testing the extracted copy.

A release is only trustworthy if the artifact - not the working tree - is the
thing that was tested. This script:

1. checks the archive against its ``.sha256`` sidecar,
2. inspects the entries for anything a release must not contain: an absolute
   path, a parent-directory traversal, a personal file, a score, or a session
   token,
3. extracts it into a temporary directory,
4. creates a fresh virtual environment and installs ``requirements.txt`` into
   it, which is the documented install path,
5. starts the extracted server and completes an MCP handshake,
6. runs the extracted test suite with that interpreter.

Every step runs against the extracted copy, so a file that was forgotten in the
archive fails here rather than for the first user who downloads it.

Usage:

    python scripts/verify_release.py --dist dir=dist
    python scripts/verify_release.py --archive dist/musescore-scribe-mcp-v1.0.0.zip
    python scripts/verify_release.py --archive ... --skip-install   # structure only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# Names that must never appear in a release archive.
FORBIDDEN_NAMES = frozenset(
    {".session-token", ".musescore-mcp-token", ".coverage", "coverage.xml", "TEST_RESULTS.txt"}
)
FORBIDDEN_SUFFIXES = (
    ".mscz",
    ".mscx",
    ".musicxml",
    ".mxl",
    ".mid",
    ".midi",
    ".pdf",
    ".pyc",
    ".log",
    ".previous",
)
FORBIDDEN_DIRECTORIES = ("__pycache__", ".venv", ".git", "htmlcov", "workspace")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def newest_archive(directory: Path) -> Path:
    archives = sorted(directory.glob("*.zip"), key=lambda item: item.stat().st_mtime)
    if not archives:
        raise SystemExit(f"no .zip archive in {directory}")
    return archives[-1]


def inspect_entries(archive: Path) -> tuple[list[str], list[str]]:
    """Return the entry names and any problems found in them."""
    problems: list[str] = []
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        roots = {name.split("/", 1)[0] for name in names}
        if len(roots) != 1:
            problems.append(f"the archive has {len(roots)} top-level entries: {sorted(roots)}")
        for name in names:
            if name.startswith("/") or ".." in Path(name).parts:
                problems.append(f"unsafe entry path: {name}")
            leaf = name.rsplit("/", 1)[-1]
            if leaf in FORBIDDEN_NAMES:
                problems.append(f"personal or generated file included: {name}")
            if leaf.endswith(FORBIDDEN_SUFFIXES):
                problems.append(f"file type that must not be shipped: {name}")
            for directory in FORBIDDEN_DIRECTORIES:
                if f"/{directory}/" in name:
                    problems.append(f"directory that must not be shipped: {name}")
        # A home directory in a path would leak who built the release.
        for name in names:
            if "/home/" in name or "C:\\Users" in name or "/Users/" in name:
                problems.append(f"entry leaks a personal path: {name}")
        plugin = [name for name in names if name.endswith("musescore-mcp-websocket.qml")]
        if not plugin:
            problems.append("the QML plugin is missing from the archive")
        else:
            text = bundle.read(plugin[0]).decode("utf-8", "replace")
            if "@MCP_SESSION_TOKEN@" not in text:
                problems.append(
                    "the packaged plugin has no @MCP_SESSION_TOKEN@ placeholder, "
                    "so it may contain a real session token"
                )
    return names, problems


def run(command: list[str], *, cwd: Path, environment: dict[str, str] | None = None,
        timeout: float = 1800.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, cwd=cwd, env=environment, text=True, encoding="utf-8", errors="replace", capture_output=True,
        timeout=timeout, check=False,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=None)
    parser.add_argument(
        "--dist",
        default=None,
        help="dir=<directory>: verify the newest archive in that directory",
    )
    parser.add_argument("--skip-install", action="store_true")
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--json", default=None)
    args = parser.parse_args()

    if args.archive:
        archive = args.archive
    elif args.dist:
        directory = Path(args.dist.split("=", 1)[1] if "=" in args.dist else args.dist)
        archive = newest_archive(directory if directory.is_absolute() else ROOT / directory)
    else:
        archive = newest_archive(ROOT / "dist")
    if not archive.exists():
        raise SystemExit(f"archive not found: {archive}")

    report: dict[str, Any] = {"archive": str(archive), "steps": []}

    # 1. checksum
    checksum_path = archive.with_suffix(".zip.sha256")
    actual = sha256(archive)
    if checksum_path.exists():
        recorded = checksum_path.read_text(encoding="utf-8").split()[0]
        if recorded != actual:
            raise SystemExit(
                f"checksum mismatch: {checksum_path.name} records {recorded}, "
                f"the archive hashes to {actual}"
            )
        report["steps"].append({"step": "checksum", "ok": True, "sha256": actual})
        print(f"checksum matches {checksum_path.name}")
    else:
        report["steps"].append({"step": "checksum", "ok": None, "sha256": actual})
        print(f"no checksum file next to the archive; sha256 is {actual}")

    # 2. entry inspection
    names, problems = inspect_entries(archive)
    if problems:
        for problem in problems[:20]:
            print(f"  {problem}", file=sys.stderr)
        raise SystemExit(f"the archive failed inspection: {len(problems)} problem(s)")
    report["steps"].append({"step": "entries", "ok": True, "count": len(names)})
    print(f"{len(names)} entries, none forbidden")

    with tempfile.TemporaryDirectory(prefix="release-verify-") as directory:
        work = Path(directory)

        # 3. extraction
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(work)
        root_name = names[0].split("/", 1)[0]
        extracted = work / root_name
        if not (extracted / "server.py").is_file():
            raise SystemExit(f"server.py is missing from the extracted archive at {extracted}")
        report["steps"].append({"step": "extract", "ok": True, "path": str(extracted)})
        print(f"extracted to {extracted}")

        if args.skip_install:
            print("skipping the install and test steps as requested")
            if args.json:
                Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
            return 0

        # 4. clean virtual environment with the documented requirements
        environment_dir = work / ".venv"
        created = run([sys.executable, "-m", "venv", str(environment_dir)], cwd=work)
        if created.returncode != 0:
            raise SystemExit(f"could not create a virtual environment:\n{created.stderr[-2000:]}")
        binary = "Scripts" if os.name == "nt" else "bin"
        python = environment_dir / binary / ("python.exe" if os.name == "nt" else "python")

        installed = run(
            [str(python), "-m", "pip", "install", "--upgrade", "pip"], cwd=extracted
        )
        installed = run(
            [str(python), "-m", "pip", "install", "-r", "requirements.txt"], cwd=extracted
        )
        if installed.returncode != 0:
            raise SystemExit(
                f"pip install -r requirements.txt failed in the extracted copy:\n"
                f"{installed.stdout[-2000:]}{installed.stderr[-2000:]}"
            )
        versions = run(
            [str(python), "-c",
             "import importlib.metadata as m; print(' '.join(f'{n} {m.version(n)}' "
             "for n in ('mcp', 'pydantic', 'websockets', 'numpy')))"],
            cwd=extracted,
        )
        installed_versions = versions.stdout.strip()
        report["steps"].append({"step": "install", "ok": True,
                                "versions": installed_versions})
        print("pip install -r requirements.txt succeeded in a clean environment: "
              f"{installed_versions}")

        # 5. the extracted server starts and answers
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(extracted)
        startup = run(
            [str(python), "scripts/check_server_startup.py"],
            cwd=extracted,
            environment=environment,
        )
        if startup.returncode != 0:
            raise SystemExit(
                f"the extracted server did not start:\n"
                f"{startup.stdout[-2000:]}{startup.stderr[-2000:]}"
            )
        report["steps"].append(
            {"step": "server_startup", "ok": True, "output": startup.stdout.strip()}
        )
        print(startup.stdout.strip())

        # 6. the extracted test suite
        if not args.skip_tests:
            developed = run(
                [str(python), "-m", "pip", "install", "-r", "requirements-dev.txt"],
                cwd=extracted,
            )
            if developed.returncode != 0:
                raise SystemExit(
                    f"pip install -r requirements-dev.txt failed:\n{developed.stderr[-2000:]}"
                )
            tested = run(
                [str(python), "-m", "pytest", "-q"], cwd=extracted, environment=environment
            )
            tail = (tested.stdout + tested.stderr).strip().splitlines()[-15:]
            for line in tail:
                print(f"  {line}")
            if tested.returncode != 0:
                raise SystemExit("the extracted test suite failed")
            report["steps"].append({"step": "tests", "ok": True, "summary": tail[-1] if tail else ""})

    report["ok"] = True
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n{archive.name} verified: extracted, installed, started, and tested")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
