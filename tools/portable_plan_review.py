#!/usr/bin/env python3
"""Offline review of a private portable plan file (issue #167). Read-only: no Drive access, no writes.

Usage: python3 tools/portable_plan_review.py PLAN_JSON [--verify-source] [--current-main]

Validates the plan structure and digest, then prints a Markdown review report: source commit, digest,
counts, and one row per action (kind, repository path, before/after SHA-256). `--verify-source` also checks
every `after` hash against the Git blob at the plan's source commit, from the local repository.
`--current-main` additionally asks the canonical remote whether that commit is still main.
The report carries repository paths and hashes only (never Drive IDs, tokens or file contents). It is review
evidence, not an Owner Authorization, and it does not prove Drive state. On any problem it prints a fixed
message and exits 1 (malformed) or 3 (source mismatch or stale); it never echoes plan content.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import portable_drive_plan as pp
import publish_drive as pd

HEX64 = re.compile(r"[0-9a-f]{64}")
HEX40 = re.compile(r"[0-9a-f]{40}")
ACTION_KEYS = {"kind", "path", "before", "after", "archive"}


class SourceMismatchError(pp.PortablePlanError):
    """The plan is internally valid but does not match the repository source or current main."""


def _fingerprint(value: Any, *, required: bool) -> dict[str, Any] | None:
    if value is None:
        if required:
            raise pp.PortablePlanError("malformed action fingerprint")
        return None
    if not isinstance(value, dict) or set(value) != {"size", "sha256"}:
        raise pp.PortablePlanError("malformed action fingerprint")
    size, sha = value["size"], value["sha256"]
    if type(size) is not int or size < 0 or not isinstance(sha, str) or not HEX64.fullmatch(sha):
        raise pp.PortablePlanError("malformed action fingerprint")
    return value


def validate(plan: Any) -> dict[str, Any]:
    """Full structural validation; returns the plan. Raises PortablePlanError without echoing content."""
    pp.summary_line(plan)  # schema, digest and action kinds
    source, target = plan.get("source"), plan.get("target")
    if not isinstance(source, dict) or source.get("repository") != pp.REPOSITORY or source.get("ref") != pp.MAIN:
        raise pp.PortablePlanError("malformed plan source")
    commit = source.get("commit")
    if not isinstance(commit, str) or not HEX40.fullmatch(commit):
        raise pp.PortablePlanError("malformed plan source")
    if not isinstance(target, dict) or not isinstance(target.get("snapshot_sha256"), str) or not HEX64.fullmatch(
        target["snapshot_sha256"]
    ):
        raise pp.PortablePlanError("malformed plan target")
    seen: set[tuple[str, str]] = set()
    for act in plan["actions"]:
        if not isinstance(act, dict) or set(act) != ACTION_KEYS:
            raise pp.PortablePlanError("malformed action")
        path, kind = act["path"], act["kind"]
        if not isinstance(path, str):
            raise pp.PortablePlanError("malformed action path")
        for part in path.split("/"):
            pp.safe_name(part)
        if path.split("/")[0] not in pd.ACTIVE_TOP:
            raise pp.PortablePlanError("action outside the active mirror")
        if (kind, path) in seen:
            raise pp.PortablePlanError("duplicate action")
        seen.add((kind, path))
        before = _fingerprint(act["before"], required=kind in ("UPDATE", "REMOVE"))
        after = _fingerprint(act["after"], required=kind in ("UPLOAD", "UPDATE"))
        if kind == "MKDIR" and (before or after):
            raise pp.PortablePlanError("malformed action fingerprint")
        if kind == "UPLOAD" and before:
            raise pp.PortablePlanError("malformed action fingerprint")
        if kind == "REMOVE" and after:
            raise pp.PortablePlanError("malformed action fingerprint")
        arch = act["archive"]
        if not isinstance(arch, dict) or set(arch) != {"required", "outgoing_sha256", "reason"}:
            raise pp.PortablePlanError("malformed archive requirement")
        if kind in ("UPDATE", "REMOVE") and arch["required"] and (
            before is None or arch["outgoing_sha256"] != before["sha256"]
        ):
            raise pp.PortablePlanError("archive requirement does not match the outgoing bytes")
        if kind == "REMOVE" and not arch["required"]:
            raise pp.PortablePlanError("removal without archive")
        if kind in ("MKDIR", "UPLOAD") and (arch["required"] or arch["outgoing_sha256"] is not None):
            raise pp.PortablePlanError("malformed archive requirement")
    return plan


def verify_source(plan: dict[str, Any], root: Path, *, current_main: bool = False) -> None:
    """Check every `after` hash against the Git blob at the plan commit (local repository, read-only)."""
    commit = plan["source"]["commit"]
    try:
        for act in plan["actions"]:
            if act["after"] is None:
                continue
            data = pp.git(root, "cat-file", "blob", f"{commit}:{act['path']}")
            if pp.fingerprint(data) != act["after"]:
                raise SourceMismatchError("plan source bytes differ from the Git blob")
    except SourceMismatchError:
        raise
    except pp.PortablePlanError:
        raise SourceMismatchError("plan source commit or file is not available locally") from None
    if current_main:
        remote = pp.git(root, "ls-remote", "--exit-code", pp.REMOTE, pp.MAIN).decode("ascii").split()
        if len(remote) != 2 or remote[0] != commit:
            raise SourceMismatchError("plan source commit is no longer canonical main")


def report(plan: dict[str, Any], *, source_checked: bool, main_checked: bool) -> str:
    src = plan["source"]
    lines = [
        "# Portable plan review",
        "",
        f"- Summary: {pp.summary_line(plan)}",
        f"- Source commit: `{src['commit']}` ({len(src['files'])} files)",
        f"- Target snapshot digest: `{plan['target']['snapshot_sha256']}`",
        f"- Archive policy: `{plan['archive_policy']}`",
        f"- Source bytes checked against Git blobs: {'yes' if source_checked else 'no'}",
        f"- Source commit confirmed as current main: {'yes' if main_checked else 'no'}",
        "",
        "Review evidence only. Not an Owner Authorization, not proof of Drive state, not an apply.",
        "",
        "| Kind | Path | Before SHA-256 | After SHA-256 | Archive first |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for act in plan["actions"]:
        before = act["before"]["sha256"] if act["before"] else "-"
        after = act["after"]["sha256"] if act["after"] else "-"
        lines.append(
            f"| {act['kind']} | `{act['path']}` | `{before}` | `{after}` | {'yes' if act['archive']['required'] else 'no'} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("plan", type=Path)
    parser.add_argument("--verify-source", action="store_true")
    parser.add_argument("--current-main", action="store_true", help="also confirm the commit is canonical main (network)")
    args = parser.parse_args(argv)
    try:
        plan = validate(json.loads(args.plan.read_text(encoding="utf-8")))
    except (OSError, ValueError, AttributeError, TypeError, KeyError, pp.PortablePlanError):
        print("portable plan review refused: the plan is missing or malformed", file=sys.stderr)
        return 1
    check = args.verify_source or args.current_main
    try:
        if check:
            verify_source(plan, pd.LIB, current_main=args.current_main)
    except SourceMismatchError as exc:
        print(f"portable plan review refused: {exc}", file=sys.stderr)
        return 3
    except pp.PortablePlanError:
        print("portable plan review refused: source verification failed", file=sys.stderr)
        return 3
    sys.stdout.write(report(plan, source_checked=check, main_checked=args.current_main))
    return 0


if __name__ == "__main__":
    sys.exit(main())
