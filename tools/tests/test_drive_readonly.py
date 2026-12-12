"""Tests for tools/drive_readonly.py (issue #124). No network: every request goes to a fake opener."""
from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from typing import Self
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import drive_readonly as dr

ROOT = Path(__file__).resolve().parents[2]


class Resp(io.BytesIO):
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *a: object) -> None:
        self.close()


class Fake:
    def __init__(self, pages: list[dict] | None = None, body: bytes = b"data") -> None:
        self.reqs: list[urllib.request.Request] = []
        self.pages = pages or [{"files": []}]
        self.body = body

    def __call__(self, req: urllib.request.Request) -> Resp:
        self.reqs.append(req)
        if "alt=media" in req.full_url:
            return Resp(self.body)
        return Resp(json.dumps(self.pages.pop(0)).encode())


class Mirror(Fake):
    """Routes root metadata, listing and raw reads like Drive would for the configured root."""

    ID = dr.pd.DEFAULT_DRIVE_ROOT_ID

    def __init__(self, files: list[dict] | None = None, body: bytes = b"index-bytes", root_error: bool = False,
                 root: dict | None = None, root_extra: dict | None = None, incomplete: bool = False) -> None:
        super().__init__(body=body)
        self.files = [{"id": "f1", "name": dr.PROBE_FILE, "mimeType": "text/markdown", "size": "11"}] if files is None else files
        self.root_error = root_error
        self.root = root or {"id": self.ID, "mimeType": dr.pd.FOLDER_MIME, "trashed": False, "capabilities": {"canListChildren": True}, **(root_extra or {})}
        self.incomplete = incomplete

    def __call__(self, req: urllib.request.Request) -> Resp:
        self.reqs.append(req)
        url = req.full_url
        if "alt=media" in url:
            return Resp(self.body)
        if "?q=" in url or "&q=" in url:
            return Resp(json.dumps({"files": self.files, "incompleteSearch": self.incomplete}).encode())
        if self.root_error:
            raise OSError("404")
        return Resp(json.dumps(self.root).encode())


class BackendTests(unittest.TestCase):
    def test_list_paginates_and_sends_get_with_bearer_only_in_header(self) -> None:
        f = Fake([{"files": [{"id": "1", "name": "a"}], "nextPageToken": "p2"}, {"files": [{"id": "2", "name": "b"}]}])
        be = dr.ReadOnlyRestBackend("tok-123", f)
        self.assertEqual([i["id"] for i in be.list("folder")], ["1", "2"])
        self.assertEqual(len(f.reqs), 2)
        for r in f.reqs:
            self.assertEqual(r.get_method(), "GET")
            self.assertTrue(r.full_url.startswith(dr.API))
            self.assertNotIn("tok-123", r.full_url)
            self.assertEqual(r.get_header("Authorization"), "Bearer tok-123")
        self.assertIn("pageToken=p2", f.reqs[1].full_url)

    def test_incomplete_listing_is_refused_by_the_backend(self) -> None:
        be = dr.ReadOnlyRestBackend("t", Fake([{"files": [], "incompleteSearch": True}]))
        with self.assertRaises(dr.AccessCheckError):
            be.list("folder")

    def test_repeated_page_token_and_malformed_rows_are_refused(self) -> None:
        loop = {"files": [], "nextPageToken": "same"}
        with self.assertRaises(dr.AccessCheckError):
            dr.ReadOnlyRestBackend("t", Fake([dict(loop), dict(loop)])).list("folder")
        with self.assertRaises(dr.AccessCheckError):
            dr.ReadOnlyRestBackend("t", Fake([{"files": ["not-a-dict"]}])).list("folder")

    def test_download_writes_only_the_target(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "x"
            dr.ReadOnlyRestBackend("t", Fake(body=b"hello")).download("fid", out)
            self.assertEqual(out.read_bytes(), b"hello")

    def test_every_mutation_raises_and_sends_nothing(self) -> None:
        f = Fake()
        be = dr.ReadOnlyRestBackend("t", f)
        for call in (lambda: be.update("i", Path("x")), lambda: be.upload(Path("x"), "p"), lambda: be.mkdir("n", "p"), lambda: be.trash("i")):
            with self.assertRaises(PermissionError):
                call()
        self.assertEqual(f.reqs, [])

    def test_bad_tokens_and_foreign_urls_are_refused(self) -> None:
        for t in ("", "a b", "a\nb"):
            with self.assertRaises(ValueError):
                dr.ReadOnlyRestBackend(t)
        with self.assertRaises(ValueError):
            dr.ReadOnlyRestBackend("t", Fake())._get("https://example.com/drive/v3/files")

    def test_source_has_no_write_verbs(self) -> None:
        src = (ROOT / "tools" / "drive_readonly.py").read_text()
        self.assertNotRegex(src, r"method=\"(POST|PUT|PATCH|DELETE)\"")
        self.assertNotRegex(src, r"\b(upload/drive|uploadType|files/.*/trash|permissions)\b")


class MainTests(unittest.TestCase):
    def test_no_token_contacts_nothing(self) -> None:
        f = Fake()
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(dr.main([], f), 4)
        self.assertEqual(f.reqs, [])

    def _run(self, fake: Fake) -> int:
        with mock.patch.dict(os.environ, {"DRIVE_ACCESS_TOKEN": "t"}), mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            return dr.main(["--fail-on-drift"], fake)

    def test_verified_access_with_missing_files_reports_drift_exit_2(self) -> None:
        f = Mirror()
        self.assertEqual(self._run(f), 2)
        self.assertTrue(all(r.get_method() == "GET" for r in f.reqs))

    def test_empty_inaccessible_result_is_not_a_drift_verdict(self) -> None:
        self.assertEqual(self._run(Mirror(files=[])), dr.EXIT_RAW)

    def test_missing_or_denied_root_fails_distinctly(self) -> None:
        self.assertEqual(self._run(Mirror(root_error=True)), dr.EXIT_ROOT)
        self.assertEqual(self._run(Mirror(root={"id": "x", "mimeType": dr.pd.FOLDER_MIME, "capabilities": {"canListChildren": True}})), dr.EXIT_ROOT)
        self.assertEqual(self._run(Mirror(root_extra={"mimeType": "text/plain"})), dr.EXIT_ROOT)
        self.assertEqual(self._run(Mirror(root_extra={"trashed": True})), dr.EXIT_ROOT)
        self.assertEqual(self._run(Mirror(root_extra={"capabilities": {"canListChildren": False}})), dr.EXIT_ROOT)

    def test_unreadable_or_mismatched_probe_file_fails(self) -> None:
        self.assertEqual(self._run(Mirror(body=b"")), dr.EXIT_RAW)
        self.assertEqual(self._run(Mirror(body=b"short")), dr.EXIT_RAW)

    def test_portable_plan_refuses_existing_or_repo_output_before_planning(self) -> None:
        f = Mirror()
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "plan.json"
            out.write_text("x")
            with mock.patch.dict(os.environ, {"DRIVE_ACCESS_TOKEN": "t"}), mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(dr.main(["--portable-plan", str(out)], f), 8)
                self.assertEqual(dr.main(["--portable-plan", str(ROOT / "plan.json")], f), 8)
                self.assertEqual(dr.main(["--portable-plan", str(Path(d) / "new.json"), "--drive-root-id", "other"], f), 8)
            self.assertEqual(out.read_text(), "x")
        self.assertEqual(f.reqs, [])

    def test_access_lost_after_first_probe_does_not_yield_a_plan(self) -> None:
        class Vanishing(Mirror):
            lists = 0

            def __call__(self, req: urllib.request.Request) -> Resp:
                if "?q=" in req.full_url:
                    type(self).lists += 1
                    if self.lists > 1:
                        self.files = []
                return super().__call__(req)

        import portable_drive_plan as pp
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"DRIVE_ACCESS_TOKEN": "t"}), \
                mock.patch("sys.stderr", io.StringIO()), mock.patch("sys.stdout", io.StringIO()), \
                mock.patch.object(pp, "check_main", return_value="a" * 40), \
                mock.patch.object(pp, "source_snapshot", lambda root, dest: {"repository": pp.REPOSITORY, "ref": pp.MAIN, "commit": "a" * 40, "files": []}):
            out = Path(d) / "plan.json"
            self.assertEqual(dr.main(["--portable-plan", str(out)], Vanishing()), dr.EXIT_RAW)
            self.assertFalse(out.exists())

    def test_portable_plan_prints_only_digest_and_counts(self) -> None:
        import portable_drive_plan as pp
        import portable_drive_plan as pp2
        body = {"schema_version": pp2.SCHEMA, "actions": [{"kind": "UPDATE", "path": "secret/path.md"}, {"kind": "UPDATE", "path": "b"}, {"kind": "UPLOAD", "path": "c"}]}
        env = {**body, "plan_sha256": pp2.digest(body)}
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"DRIVE_ACCESS_TOKEN": "t"}), \
                mock.patch("sys.stdout", out), mock.patch.object(pp, "export_plan", return_value=env):
            code = dr.main(["--portable-plan", str(Path(d) / "p.json"), "--fail-on-drift"], Mirror())
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue().strip(), "Portable plan: 3 actions (UPLOAD 1, UPDATE 2); digest " + str(env["plan_sha256"]))
        self.assertNotIn("secret", out.getvalue())

    def test_portable_plan_and_plan_json_are_mutually_exclusive(self) -> None:
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            dr.main(["--portable-plan", "a", "--plan-json", "b"], Fake())

    def test_incomplete_listing_fails_closed(self) -> None:
        self.assertEqual(self._run(Mirror(incomplete=True)), dr.EXIT_INCOMPLETE)

    def test_token_is_never_printed(self) -> None:
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"DRIVE_ACCESS_TOKEN": "SECRET-TOKEN-VALUE"}), mock.patch("sys.stdout", out), mock.patch("sys.stderr", out):
            try:
                dr.main([], Fake([{"files": []}]))
            except Exception:  # noqa: BLE001, S110
                pass
        self.assertNotIn("SECRET-TOKEN-VALUE", out.getvalue())


class RepoFactsTests(unittest.TestCase):
    def test_publish_drive_is_unchanged_in_contract(self) -> None:
        src = (ROOT / "tools" / "publish_drive.py").read_text()
        self.assertIn("GdriveCliBackend()", src)
        self.assertIn("--fail-on-drift", src)
        self.assertTrue(re.search(r"Defaults to a dry run", src))

    def test_only_dedicated_workflow_calls_the_readonly_prototype(self) -> None:
        workflows = ROOT / ".github" / "workflows"
        dedicated = workflows / "drive-drift.yml"
        self.assertTrue(dedicated.is_file())
        for p in workflows.glob("*.yml"):
            t = p.read_text()
            if p != dedicated:
                self.assertNotIn("drive_readonly", t, p.name)
            self.assertNotIn("publish_drive", t, p.name)

    def test_drift_workflow_has_narrow_auth_and_manual_main_trigger(self) -> None:
        src = (ROOT / ".github" / "workflows" / "drive-drift.yml").read_text()
        self.assertRegex(src, r"(?m)^on:\n  workflow_dispatch:\n    inputs:\n      portable_plan:\n(?:        .*\n)+      plan_report:\n(?:        .*\n)+\npermissions: \{\}$")
        self.assertIn("default: false", src)
        self.assertIn("type: boolean", src)
        self.assertIn("if: github.ref == 'refs/heads/main'", src)
        self.assertIn("contents: read", src)
        self.assertEqual(src.count("id-token: write"), 1)
        self.assertIn("persist-credentials: false", src)
        self.assertRegex(src, r"google-github-actions/auth@[0-9a-f]{40}\b")
        self.assertIn("token_format: access_token", src)
        self.assertIn("access_token_scopes: https://www.googleapis.com/auth/drive.readonly", src)
        self.assertIn("create_credentials_file: false", src)
        self.assertIn("export_environment_variables: false", src)
        self.assertIn("python3 tools/drive_readonly.py --fail-on-drift", src)
        self.assertIn('python3 tools/drive_readonly.py --portable-plan "$work/plan.json" --fail-on-drift', src)
        self.assertIn("trap 'rm -rf \"$work\"' EXIT", src)
        self.assertIn("python3 tools/portable_plan_summary.py", src)
        self.assertNotRegex(src, r"cat\s+[^\n]*(plan|run\.log)")
        self.assertNotRegex(src, r"(?m)^\s*uses:\s*actions/(upload-artifact|cache)")
        self.assertNotIn("--apply", src)
        self.assertNotIn("secrets.", src)
        self.assertNotIn("upload-artifact", src)
        self.assertNotRegex(src, r"(?m)^\s*(pull_request(?:_target)?|push|schedule|workflow_call):")
        self.assertNotRegex(src, r"(?m)^\s*contents:\s*write\s*$")


if __name__ == "__main__":
    unittest.main()
