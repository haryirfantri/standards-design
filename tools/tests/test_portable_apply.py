"""Executor tests (issue #167): real temporary Git repositories and an in-memory fake Drive. No network."""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
import urllib.request
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Self
from unittest import mock

from test_drive_rest_write import FakeDrive, Resp

import drive_rest_write as dw
import portable_apply as pa
import portable_drive_plan as pp
import publish_drive as pd

ROOT = Path(__file__).resolve().parents[2]
AUTH_URL = "https://github.com/Irvantri-Standards/standards-design/issues/167#issuecomment-1"


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


class Lock(AbstractContextManager):
    def __init__(self, drive: FakeDrive) -> None:
        self.drive, self.held, self.writes_while_held, self.entered = drive, False, 0, 0

    def __enter__(self) -> Self:
        assert not self.held, "lock is not re-entrant"
        self.held, self.entered = True, self.entered + 1
        return self

    def __exit__(self, *a: object) -> None:
        self.writes_while_held = len(self.drive.writes())
        self.held = False


class Tamper(FakeDrive):
    """Changes a Drive file the moment the first write arrives (a concurrent writer)."""

    def __init__(self) -> None:
        super().__init__()
        self.tampered = False

    def __call__(self, req: urllib.request.Request) -> Resp:
        if req.method != "GET" and not self.tampered:
            self.tampered = True
            self.files["gone"]["data"] = b"changed by someone else"
        return super().__call__(req)


class Fixture(unittest.TestCase):
    drive_cls: type[FakeDrive] = FakeDrive

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.repo, self.bare = base / "repo", base / "bare.git"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "Library-Index.md").write_text("index\n")
        for top in pd.ACTIVE_TOP[1:]:
            (self.repo / top).mkdir()
            (self.repo / top / "f.md").write_text(f"{top}\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        git(base, "clone", "-q", "--bare", str(self.repo), str(self.bare))
        patch = mock.patch.object(pp, "REMOTE", str(self.bare))
        patch.start()
        self.addCleanup(patch.stop)
        self.drive = self.drive_cls()
        d = self.drive.files
        d["root"]["name"] = "mirror"
        d.pop("doc")
        d["idx"] = {"name": "Library-Index.md", "mime": "text/markdown", "parents": ["root"], "data": b"old index\n"}
        d["arch"] = {"name": "99_Archive", "mime": pd.FOLDER_MIME, "parents": ["root"], "data": b"", "caps": True}
        d["std"] = {"name": "01_Standards", "mime": pd.FOLDER_MIME, "parents": ["root"], "data": b"", "caps": True}
        d["same"] = {"name": "f.md", "mime": "text/markdown", "parents": ["std"], "data": b"01_Standards\n"}
        d["gone"] = {"name": "gone.md", "mime": "text/markdown", "parents": ["std"], "data": b"retired\n"}
        self.be = dw.WriteRestBackend("tok", self.drive)
        self.lock = Lock(self.drive)

    def auth(self) -> pa.Authorization:
        env = pp.export_plan(self.be, "root", self.repo)
        return pa.Authorization(env["source"]["commit"], env["plan_sha256"], env["target"]["snapshot_sha256"], AUTH_URL)

    def run_apply(self, auth: pa.Authorization | None = None) -> pa.ApplyResult:
        return pa.apply_authorized(self.be, "root", self.repo, auth or self.auth(), writer_lock=self.lock, today="2026-12-12")

    def names(self, parent: str) -> set[str]:
        return {f["name"] for f in self.drive.files.values() if parent in f["parents"] and not f.get("trashed")}


class ApplyTests(Fixture):
    def test_authorized_plan_applies_archives_first_and_verifies_zero_drift(self) -> None:
        result = self.run_apply()
        self.assertTrue(result.verified, [(o.kind, o.path, o.status, o.reason) for o in result.outcomes])
        self.assertEqual(result.remaining_actions, 0)
        kinds = {o.kind for o in result.outcomes}
        self.assertEqual(kinds, {"MKDIR", "UPLOAD", "UPDATE", "REMOVE"})
        self.assertEqual(self.drive.files["idx"]["data"], b"index\n", "updated in place, identity preserved")
        self.assertTrue(self.drive.files["gone"]["trashed"])
        archived = [f for f in self.drive.files.values() if "arch" in f["parents"]]
        self.assertEqual([(f["name"], f["data"]) for f in archived], [("gone_2026-12-12.md", b"retired\n")])
        self.assertEqual(self.names("root"), {"Library-Index.md", "99_Archive", *pd.ACTIVE_TOP[1:]})
        self.assertTrue(all(r.method != "DELETE" for r in self.drive.reqs))
        self.assertEqual(self.lock.entered, 1)
        self.assertEqual(self.lock.writes_while_held, len(self.drive.writes()), "every write happened under the lock")

    def test_archive_copy_precedes_the_change_to_the_active_file(self) -> None:
        self.run_apply()
        writes = self.drive.writes()
        archive = next(i for i, r in enumerate(writes) if r.method == "POST" and isinstance(r.data, bytes) and b"gone_2026" in r.data)
        trash = next(i for i, r in enumerate(writes) if r.method == "PATCH" and "uploadType" not in r.full_url)
        self.assertLess(archive, trash)

    def test_result_has_no_drive_identities(self) -> None:
        result = self.run_apply()
        blob = json.dumps([vars(o) for o in result.outcomes])
        for fid in self.drive.files:
            self.assertNotIn(f'"{fid}"', blob)
        self.assertNotIn("tok", blob)


class RefusalTests(Fixture):
    def assert_refused_without_writes(self, auth: pa.Authorization | None = None) -> None:
        before = len(self.drive.writes())
        with self.assertRaises(pa.ApplyError):
            self.run_apply(auth)
        self.assertEqual(len(self.drive.writes()), before)

    def test_digest_mismatches_write_nothing(self) -> None:
        good = self.auth()
        for field, value in (("plan_sha256", "0" * 64), ("source_commit", "1" * 40), ("target_snapshot_sha256", "2" * 64)):
            with self.subTest(field):
                bad = pa.Authorization(**{**vars(good), field: value})
                self.assert_refused_without_writes(bad)

    def test_drive_drift_after_authorization_writes_nothing(self) -> None:
        good = self.auth()
        self.drive.files["same"]["data"] = b"someone edited this\n"
        self.assert_refused_without_writes(good)

    def test_main_moving_after_authorization_writes_nothing(self) -> None:
        good = self.auth()
        (self.repo / "Library-Index.md").write_text("newer\n")
        git(self.repo, "commit", "-q", "-am", "later")
        git(self.repo, "push", "-q", str(self.bare), "main")
        with self.assertRaises((pa.ApplyError, pp.PortablePlanError)):
            self.run_apply(good)
        self.assertEqual(self.drive.writes(), [])

    def test_missing_archive_folder_is_not_created(self) -> None:
        self.drive.files["arch"]["trashed"] = True
        self.assert_refused_without_writes()

    def test_malformed_authorization_is_refused_first(self) -> None:
        for bad in (pa.Authorization("x", "0" * 64, "0" * 64, AUTH_URL), pa.Authorization("a" * 40, "g" * 64, "0" * 64, AUTH_URL),
                    pa.Authorization("a" * 40, "0" * 64, "0" * 64, "https://example.com/x"), pa.Authorization("a" * 40, "0" * 64, "0" * 64, "")):
            with self.assertRaises(pa.ApplyError):
                bad.validate()
        self.assertEqual(self.lock.entered, 0)
        self.assertEqual(self.drive.reqs, [])


class ConcurrentWriterTests(Fixture):
    drive_cls = Tamper

    def test_changed_outgoing_bytes_stop_before_archive_and_trash(self) -> None:
        result = self.run_apply()
        self.assertFalse(result.verified)
        failed = [o for o in result.outcomes if o.status == "failed"]
        self.assertEqual([(o.kind, o.path) for o in failed], [("REMOVE", "01_Standards/gone.md")])
        self.assertFalse(self.drive.files["gone"].get("trashed"))
        self.assertEqual([f for f in self.drive.files.values() if "arch" in f["parents"]], [])
        self.assertTrue(all(o.status == "not-attempted" for o in result.outcomes[result.outcomes.index(failed[0]) + 1:]))
        self.assertNotIn("changed by someone", json.dumps([vars(o) for o in result.outcomes]))


class UncertainWriteTests(Fixture):
    def test_unproven_write_halts_and_leaves_the_rest_unattempted(self) -> None:
        auth = self.auth()
        self.drive.truncate_after_write = True
        result = self.run_apply(auth)
        self.assertTrue(result.halted)
        self.assertFalse(result.verified)
        self.assertEqual(len(self.drive.writes()), 1, "no request after the unproven write")
        self.assertEqual([o.status for o in result.outcomes].count("failed"), 1)
        self.assertEqual([o.status for o in result.outcomes].count("applied"), 0)
        self.assertIsNone(result.remaining_actions)


class InertTests(unittest.TestCase):
    def test_nothing_imports_the_executor(self) -> None:
        for path in [*(ROOT / "tools").glob("*.py"), *(ROOT / ".github").rglob("*.yml")]:
            if path.name != "portable_apply.py":
                self.assertNotIn("portable_apply", path.read_text(encoding="utf-8"), path.name)


if __name__ == "__main__":
    unittest.main()
