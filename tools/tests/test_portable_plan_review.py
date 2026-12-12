"""Portable plan review unit tests; synthetic plans and temporary Git repositories only."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import portable_drive_plan as pp
import portable_plan_review as rv

NEW, OLD = b"new\n", b"old\n"


def make_plan(commit: str = "a" * 40) -> dict:
    def act(kind: str, path: str, before: bytes | None, after: bytes | None, archive: bool = False) -> dict:
        return {"kind": kind, "path": path,
                "before": pp.fingerprint(before) if before is not None else None,
                "after": pp.fingerprint(after) if after is not None else None,
                "archive": {"required": archive, "outgoing_sha256": pp.fingerprint(before)["sha256"] if archive and before is not None else None,
                            "reason": "controlled-version" if archive else None}}
    actions = [act("MKDIR", "01_Standards/sub", None, None),
               act("UPDATE", "Library-Index.md", OLD, NEW, True),
               act("UPLOAD", "01_Standards/new.md", None, NEW),
               act("REMOVE", "01_Standards/gone.md", OLD, None, True)]
    body = {"schema_version": pp.SCHEMA,
            "source": {"repository": pp.REPOSITORY, "ref": pp.MAIN, "commit": commit,
                       "files": [{"path": "Library-Index.md", **pp.fingerprint(NEW)}]},
            "target": {"configured_root": "standards-design-mirror", "snapshot_sha256": "b" * 64},
            "archive_policy": "versioned", "actions": actions}
    return {**body, "plan_sha256": pp.digest(body)}


def reseal(plan: dict) -> dict:
    body = {k: v for k, v in plan.items() if k != "plan_sha256"}
    return {**body, "plan_sha256": pp.digest(body)}


class ValidateTests(unittest.TestCase):
    def test_valid_plan_and_report(self) -> None:
        plan = rv.validate(make_plan())
        text = rv.report(plan, source_checked=False, main_checked=False)
        self.assertIn("Portable plan: 4 actions", text)
        self.assertIn("`01_Standards/new.md`", text)
        self.assertIn("Not an Owner Authorization", text)
        self.assertNotIn("configured_root", text)

    def test_rejects_tampering(self) -> None:
        plan = make_plan()
        plan["actions"][1]["after"]["size"] = 99
        with self.assertRaises(pp.PortablePlanError):
            rv.validate(plan)

    def test_rejects_malformed_shapes(self) -> None:
        def mutate(fn) -> dict:
            plan = copy.deepcopy(make_plan())
            fn(plan)
            return reseal(plan)
        cases = {
            "path": lambda p: p["actions"][2].update(path="../x"),
            "outside": lambda p: p["actions"][2].update(path="99_Archive/x"),
            "extra key": lambda p: p["actions"][2].update(extra=1),
            "bad sha": lambda p: p["actions"][1]["after"].update(sha256="Z" * 64),
            "bool size": lambda p: p["actions"][1]["after"].update(size=True),
            "upload with before": lambda p: p["actions"][2].update(before=pp.fingerprint(OLD)),
            "remove with after": lambda p: p["actions"][3].update(after=pp.fingerprint(NEW)),
            "remove without archive": lambda p: p["actions"][3]["archive"].update(required=False, outgoing_sha256=None),
            "archive hash mismatch": lambda p: p["actions"][1]["archive"].update(outgoing_sha256="c" * 64),
            "mkdir with bytes": lambda p: p["actions"][0].update(after=pp.fingerprint(NEW)),
            "bad commit": lambda p: p["source"].update(commit="main"),
            "other repository": lambda p: p["source"].update(repository="x/y"),
            "bad target": lambda p: p["target"].update(snapshot_sha256="short"),
            "duplicate": lambda p: p["actions"].append(copy.deepcopy(p["actions"][2])),
        }
        for name, fn in cases.items():
            with self.subTest(name), self.assertRaises(pp.PortablePlanError):
                rv.validate(mutate(fn))


def run_git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()


class SourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.repo, self.bare = base / "repo", base / "bare.git"
        self.repo.mkdir()
        run_git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "01_Standards").mkdir()
        (self.repo / "Library-Index.md").write_bytes(NEW)
        (self.repo / "01_Standards" / "new.md").write_bytes(NEW)
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-q", "-m", "init")
        self.commit = run_git(self.repo, "rev-parse", "HEAD")
        run_git(base, "clone", "-q", "--bare", str(self.repo), str(self.bare))
        patch = mock.patch.object(pp, "REMOTE", str(self.bare))
        patch.start()
        self.addCleanup(patch.stop)

    def test_matching_source_and_current_main(self) -> None:
        rv.verify_source(make_plan(self.commit), self.repo, current_main=True)

    def test_blob_mismatch_and_unknown_commit(self) -> None:
        plan = make_plan(self.commit)
        (self.repo / "01_Standards" / "new.md").write_bytes(b"other\n")
        run_git(self.repo, "commit", "-q", "-am", "change")
        plan2 = make_plan(run_git(self.repo, "rev-parse", "HEAD"))
        with self.assertRaises(rv.SourceMismatchError):
            rv.verify_source(plan2 | {}, self.repo)
        with self.assertRaises(rv.SourceMismatchError):
            rv.verify_source(make_plan("d" * 40), self.repo)
        rv.verify_source(plan, self.repo)

    def test_stale_commit_is_refused(self) -> None:
        (self.repo / "Library-Index.md").write_bytes(b"later\n")
        run_git(self.repo, "commit", "-q", "-am", "later")
        run_git(self.repo, "push", "-q", str(self.bare), "main")
        with self.assertRaises(rv.SourceMismatchError):
            rv.verify_source(make_plan(self.commit), self.repo, current_main=True)


class CliTests(unittest.TestCase):
    def run_main(self, plan_text: str, *flags: str) -> tuple[int, str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(plan_text)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = rv.main([str(path), *flags])
            return code, out.getvalue(), err.getvalue()

    def test_report_and_fixed_refusals(self) -> None:
        code, out, _ = self.run_main(json.dumps(make_plan()))
        self.assertEqual(code, 0)
        self.assertIn("Source bytes checked against Git blobs: no", out)
        for bad in ("not json", "[]", json.dumps({**make_plan(), "plan_sha256": "0" * 64})):
            code, out, err = self.run_main(bad)
            self.assertEqual((code, out), (1, ""))
            self.assertEqual(err.strip(), "portable plan review refused: the plan is missing or malformed")

    def test_source_refusal_exit_code(self) -> None:
        with mock.patch.object(rv, "verify_source", side_effect=rv.SourceMismatchError("plan source commit or file is not available locally")):
            code, out, err = self.run_main(json.dumps(make_plan()), "--verify-source")
        self.assertEqual((code, out), (3, ""))
        self.assertIn("not available locally", err)


if __name__ == "__main__":
    unittest.main()
