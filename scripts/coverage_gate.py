#!/usr/bin/env python3
"""Measure test coverage and enforce the release thresholds.

Three separate rules, because one overall number hides the interesting cases:

* overall statement coverage at or above ``--minimum`` (default 85%),
* every module listed in :data:`CRITICAL_MODULES` at or above
  ``--critical-minimum`` (default 90%), because those are the ones that decide
  whether a score is written correctly, durably, and safely,
* no module at 0%, which is what an unreachable or untested file looks like.

The run itself is the project's own test suite. Tests that need a real MuseScore
skip themselves when none is installed, so the number is reproducible on a
machine without MuseScore - and higher on one with it.

Usage:

    python scripts/coverage_gate.py
    python scripts/coverage_gate.py --json coverage-report.json --html
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# The modules whose failure would corrupt a score, lose work, or weaken the
# local security boundary. They are held to a higher bar than the average.
CRITICAL_MODULES = (
    "src/config.py",
    "src/instruments.py",
    "src/locking.py",
    "src/percussion.py",
    "src/models/patch.py",
    "src/models/score.py",
    "src/score/live.py",
    "src/score/musicxml.py",
    "src/score/musicxml_import.py",
    "src/score/normalize.py",
    "src/score/transposition.py",
    "src/score/workspace.py",
    "src/score/xml_security.py",
)


def run_tests(extra: list[str]) -> int:
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "--cov=src",
        # The module name, not "server.py". Passing the path makes coverage
        # import the file a second time under a different name, and the MCP SDK's
        # request-state module then fails to construct its key derivation
        # ("Expected instance of hashes.HashAlgorithm") because two copies of its
        # own module are live at once.
        "--cov=server",
        "--cov-report=xml:coverage.xml",
        "--cov-report=term-missing:skip-covered",
        *extra,
    ]
    completed = subprocess.run(command, cwd=ROOT, check=False)
    return completed.returncode


def parse_coverage(path: Path) -> tuple[float, dict[str, dict[str, Any]]]:
    root = ET.parse(path).getroot()
    modules: dict[str, dict[str, Any]] = {}
    for class_element in root.iter("class"):
        filename = class_element.get("filename")
        if not filename:
            continue
        lines = class_element.find("lines")
        statements = 0
        covered = 0
        if lines is not None:
            for line in lines.findall("line"):
                statements += 1
                if int(line.get("hits", "0")) > 0:
                    covered += 1
        percent = (covered / statements * 100.0) if statements else 100.0
        modules[filename.replace("\\", "/")] = {
            "statements": statements,
            "covered": covered,
            "percent": round(percent, 2),
        }
    total = float(root.get("line-rate", "0")) * 100.0
    return round(total, 2), modules


def _match_module(
    modules: dict[str, dict[str, Any]], wanted: str
) -> dict[str, Any] | None:
    """Find a measured module by path suffix.

    Coverage names files relative to whichever source root it was given, so
    ``src/config.py`` can appear as ``config.py``. Matching on the suffix keeps
    the critical list readable as repository paths while still resolving. A
    suffix that matches more than one measured file is treated as no match, so
    the gate can never quietly check the wrong file.
    """
    suffix = wanted.removeprefix("src/")
    exact = modules.get(suffix)
    if exact is not None:
        # "instruments.py" must resolve to src/instruments.py, not to the
        # equally-named src/tools/instruments.py.
        return exact
    matches = [
        data for name, data in modules.items() if name.endswith("/" + suffix)
    ]
    return matches[0] if len(matches) == 1 else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minimum", type=float, default=85.0)
    parser.add_argument("--critical-minimum", type=float, default=90.0)
    parser.add_argument("--json", default=None)
    parser.add_argument("--html", action="store_true", help="also write htmlcov/")
    parser.add_argument(
        "--no-run", action="store_true", help="use an existing coverage.xml"
    )
    args = parser.parse_args()

    coverage_xml = ROOT / "coverage.xml"
    if not args.no_run:
        extra = ["--cov-report=html:htmlcov"] if args.html else []
        code = run_tests(extra)
        if code != 0:
            print("the test suite failed; coverage is not evaluated", file=sys.stderr)
            return code
    if not coverage_xml.exists():
        raise SystemExit("coverage.xml was not produced")

    total, modules = parse_coverage(coverage_xml)

    failures: list[str] = []
    if total < args.minimum:
        failures.append(f"overall coverage {total:.2f}% is below {args.minimum:.0f}%")

    empty = sorted(
        name
        for name, data in modules.items()
        if data["statements"] and data["percent"] == 0.0
    )
    for name in empty:
        failures.append(f"{name} has no coverage at all")

    critical_report: dict[str, Any] = {}
    for name in CRITICAL_MODULES:
        data = modules.get(name) or _match_module(modules, name)
        if data is None:
            failures.append(f"{name} is listed as critical but was not measured")
            continue
        critical_report[name] = data
        if data["percent"] < args.critical_minimum:
            failures.append(
                f"{name} is at {data['percent']:.2f}%, below the critical "
                f"minimum of {args.critical_minimum:.0f}%"
            )

    report = {
        "overall_percent": total,
        "minimum": args.minimum,
        "critical_minimum": args.critical_minimum,
        "modules": modules,
        "critical_modules": critical_report,
        "modules_without_coverage": empty,
        "failures": failures,
        "passed": not failures,
    }
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"overall statement coverage: {total:.2f}% (minimum {args.minimum:.0f}%)")
    lowest = sorted(
        (data["percent"], name) for name, data in critical_report.items()
    )[:5]
    for percent, name in lowest:
        print(f"  critical {name}: {percent:.2f}%")
    if failures:
        print("\ncoverage gate failed:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print(f"all {len(critical_report)} critical modules at or above "
          f"{args.critical_minimum:.0f}%, no module at 0%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
