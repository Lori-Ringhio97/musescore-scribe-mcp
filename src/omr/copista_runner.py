"""Run copisteria on page images; run by copisteria's own interpreter, not this plugin's.

    python -I -B copista_runner.py [--part] page.png [more pages ...] --out folder

This file imports nothing from the plugin: it is executed by the Python that
copisteria is installed in, as a separate program, so the plugin never loads
torch or copisteria's code into its own process. Everything after the plugin's
own flag goes to ``copisteria.pipeline``'s command line unchanged.

``--part`` reads a page as a *part*: one staff per system. copisteria groups
staves into systems by the ink between them at the left and by a learned link
model; on a handwritten part a clef or a slur drawn into the gap joins staves
that are separate, and the bars of the joined staves are then forced to agree.
With ``--part`` the grouping is switched off and every staff is its own system.
The switch reaches into copisteria's front end; if a later copisteria renames
what it reaches, the page is read with the grouping on and a line on stderr
says so, rather than failing.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any

#: What ``--part`` replaces in copisteria, and with what.
PART_MODE: dict[str, dict[str, Callable[..., Any]]] = {
    "copisteria.links": {"load": lambda *args, **kwargs: None},
    "copisteria.front": {
        "_braced": lambda *args, **kwargs: False,
        "_aligned": lambda *args, **kwargs: False,
        "_ink_links": lambda *args, **kwargs: (0.0, 0.0),
    },
}


def one_staff_per_system() -> list[str]:
    """Switch off copisteria's grouping of staves; the names it could not find."""
    import importlib

    missing = []
    for module_name, replacements in PART_MODE.items():
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            missing += [f"{module_name}.{name}" for name in replacements]
            continue
        for name, replacement in replacements.items():
            if hasattr(module, name):
                setattr(module, name, replacement)
            else:
                missing.append(f"{module_name}.{name}")
    return missing


def main(argv: list[str]) -> int:
    part = "--part" in argv
    arguments = [argument for argument in argv if argument != "--part"]
    if part:
        missing = one_staff_per_system()
        if missing:
            sys.stderr.write(json.dumps({"warning": "part mode unavailable",
                                         "missing": missing}) + "\n")
    from copisteria.pipeline import main as pipeline

    return pipeline(arguments) or 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
