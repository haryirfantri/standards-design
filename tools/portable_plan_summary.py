#!/usr/bin/env python3
"""Print the sanitized one-line summary of a private portable plan file (issue #167).

Usage: python3 tools/portable_plan_summary.py /private/plan.json
Prints only action counts by kind and the plan digest after validating the digest and action kinds.
On any problem it prints a fixed message and exits 1; it never echoes plan content.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import portable_drive_plan as pp


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: portable_plan_summary.py PLAN_JSON", file=sys.stderr)
        return 1
    try:
        print(pp.summary_line(json.loads(Path(args[0]).read_text(encoding="utf-8"))))
    except (OSError, ValueError, AttributeError, pp.PortablePlanError):
        print("portable plan summary refused: the plan is missing or malformed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
