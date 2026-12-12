"""Execute the portable-plan workflow step under `bash -eo pipefail` with a stubbed CLI (issue #167)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import portable_drive_plan as pp

ROOT = Path(__file__).resolve().parents[2]
SECRET = "SECRET-PATH-SHOULD-NEVER-APPEAR"


def step_script() -> str:
    src = (ROOT / ".github" / "workflows" / "drive-drift.yml").read_text()
    step = src.split("      - name: Read-only portable plan", 1)[1]
    body = step.split("        run: |\n", 1)[1]
    return textwrap.dedent(body)


def good_plan() -> dict:
    body = {"schema_version": pp.SCHEMA, "actions": [{"kind": "UPDATE", "path": SECRET}, {"kind": "UPLOAD", "path": SECRET}]}
    return {**body, "plan_sha256": pp.digest(body)}


SHIM = """#!/bin/bash
if [ "$1" = "tools/drive_readonly.py" ]; then
  while [ $# -gt 0 ]; do [ "$1" = "--portable-plan" ] && out="$2"; shift; done
  printf "%s\\n" "$FAKE_LOG"
  [ -n "$FAKE_PLAN" ] && printf '%s' "$FAKE_PLAN" > "$out"
  exit "$FAKE_STATUS"
fi
if [ "$1" = "tools/portable_plan_review.py" ]; then
  printf "%s\\n" "$FAKE_REPORT"
  exit "${FAKE_REVIEW_STATUS:-0}"
fi
exec "$REAL_PY" "$@"
"""


class StepTests(unittest.TestCase):
    def run_step(self, status: int, plan: object | None, log: str | None = None, extra: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess[str], Path, str]:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "bin").mkdir()
        shim = tmp / "bin" / "python3"
        shim.write_text(SHIM)
        shim.chmod(0o755)
        (tmp / "runner").mkdir()
        summary = tmp / "summary.md"
        env = {**os.environ, "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}", "REAL_PY": sys.executable, "RUNNER_TEMP": str(tmp / "runner"),
               "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_SHA": "a" * 40, "FAKE_STATUS": str(status),
               "FAKE_LOG": log if log is not None else f"traceback {SECRET}", "FAKE_PLAN": "" if plan is None else (plan if isinstance(plan, str) else json.dumps(plan)),
               "PYTHONPATH": str(ROOT / "tools"), "DRIVE_ACCESS_TOKEN": "t", **(extra or {})}
        proc = subprocess.run(["bash", "-eo", "pipefail", "-c", step_script()], check=False, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        text = summary.read_text() if summary.exists() else ""
        self.assertEqual(list((tmp / "runner").iterdir()), [], "plan and log must be removed on every outcome")
        self.assertNotIn(SECRET, proc.stdout + proc.stderr + text)
        return proc, summary, text

    def test_success_and_drift_record_only_counts_and_digest(self) -> None:
        plan = good_plan()
        for status in (0, 2):
            proc, _, text = self.run_step(status, plan)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(f"Portable plan: 2 actions (UPLOAD 1, UPDATE 1); digest {plan['plan_sha256']}", text)
            self.assertIn("Source commit: " + "a" * 40, text)

    def test_failure_codes_map_to_fixed_messages_and_cleanup(self) -> None:
        for status in (5, 6, 7, 8, 1, 3):
            proc, _, text = self.run_step(status, None)
            self.assertEqual(proc.returncode, status)
            self.assertEqual(text, "")
            self.assertTrue(re.search(r"(exit \d\)|failed)", proc.stdout))

    def test_missing_or_malformed_plan_is_refused(self) -> None:
        bad_digest = {**good_plan(), "plan_sha256": "0" * 64}
        unknown_kind = {"schema_version": pp.SCHEMA, "actions": [{"kind": "EVIL; echo hi", "path": "x"}]}
        unknown_kind["plan_sha256"] = pp.digest({k: v for k, v in unknown_kind.items()})
        for plan in (None, "not json", bad_digest, unknown_kind):
            proc, _, text = self.run_step(0, plan)
            self.assertEqual(proc.returncode, 9)
            self.assertEqual(text, "")
            self.assertIn("summary refused", proc.stdout)


class PlanReportTests(StepTests):
    def test_report_is_opt_in_and_goes_to_the_summary(self) -> None:
        extra = {"FAKE_REPORT": "REPORT-BODY"}
        proc, _, text = self.run_step(0, good_plan(), extra=extra)
        self.assertNotIn("REPORT-BODY", proc.stdout + text)
        proc, _, text = self.run_step(0, good_plan(), extra={**extra, "PLAN_REPORT": "true"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("REPORT-BODY", text)
        self.assertNotIn("REPORT-BODY", proc.stdout)
        self.assertIn("Public-safe review report recorded", proc.stdout)

    def test_failed_review_is_fixed_message_and_not_in_summary(self) -> None:
        extra = {"PLAN_REPORT": "true", "FAKE_REPORT": f"leak {SECRET}", "FAKE_REVIEW_STATUS": "3"}
        proc, _, text = self.run_step(0, good_plan(), extra=extra)
        self.assertEqual(proc.returncode, 10)
        self.assertIn("Portable plan review refused", proc.stdout)
        self.assertNotIn("leak", text)


class RefusalReasonTests(StepTests):
    def test_allowlisted_reason_is_relayed_and_anything_else_is_not(self) -> None:
        proc, _, _ = self.run_step(8, None, "Portable plan refused: unexpected mirror root entry")
        self.assertIn("Portable plan refused: unexpected mirror root entry (exit 8).", proc.stdout)
        proc, _, _ = self.run_step(8, None, f"Portable plan refused: path '{SECRET}' (id=abc)")
        self.assertIn("unsafe or unverifiable input (exit 8)", proc.stdout)
        proc, _, _ = self.run_step(8, None, f"Traceback\nPortable plan refused: ok\n{SECRET}")
        self.assertNotIn(SECRET, proc.stdout)


class HelperTests(unittest.TestCase):
    def test_summary_line_rejects_bad_plans_without_echoing(self) -> None:
        for bad in ({}, {"schema_version": "9", "actions": [], "plan_sha256": "0" * 64}, {**good_plan(), "plan_sha256": "A" * 64}):
            with self.assertRaises(pp.PortablePlanError):
                pp.summary_line(bad)

    def test_empty_plan_summary(self) -> None:
        body = {"schema_version": pp.SCHEMA, "actions": []}
        self.assertEqual(pp.summary_line({**body, "plan_sha256": pp.digest(body)}), f"Portable plan: 0 actions (none); digest {pp.digest(body)}")


if __name__ == "__main__":
    unittest.main()
