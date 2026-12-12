"""Portable plan unit tests; synthetic source and backend only."""
from __future__ import annotations

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import portable_drive_plan as pp
import publish_drive as pd


class Fake(pd.DriveBackend):
    def __init__(self) -> None:
        self.items = {"root": [
            {"id": "index", "name": "Library-Index.md", "mimeType": "text/markdown", "size": "3"},
            {"id": "archive", "name": "99_Archive", "mimeType": pd.FOLDER_MIME},
        ], "archive": []}
        self.content = b"old"
        self.flip = False
        self.calls = 0

    def list(self, folder_id: str) -> list[dict]:
        self.calls += 1
        rows = [dict(x) for x in self.items[folder_id]]
        if self.flip and self.calls > 2 and folder_id == "root":
            rows[0]["id"] = "changed"
        return rows

    def download(self, file_id: str, out: Path) -> None:
        if file_id != "index":
            raise AssertionError("unexpected download")
        out.write_bytes(self.content)


def source(root: Path, dest: Path) -> dict:
    data = b"new"
    (dest / "Library-Index.md").write_bytes(data)
    return {"repository": pp.REPOSITORY, "ref": pp.MAIN, "commit": "a" * 40,
            "files": [{"path": "Library-Index.md", **pp.fingerprint(data)}]}


class PlanTests(unittest.TestCase):
    def export(self, fake: Fake) -> dict:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pp, "source_snapshot", source), \
                mock.patch.object(pp, "check_main", return_value="a" * 40):
            return pp.export_plan(fake, "root", Path(tmp))

    def test_deterministic_and_bound_to_bytes_and_id(self) -> None:
        first = self.export(Fake())
        second = self.export(Fake())
        self.assertEqual(first, second)
        self.assertEqual(first["plan_sha256"], pp.digest({k: v for k, v in first.items() if k != "plan_sha256"}))
        self.assertEqual(first["actions"][0]["kind"], "UPDATE")
        self.assertEqual(first["actions"][0]["before"], pp.fingerprint(b"old"))
        self.assertEqual(first["actions"][0]["after"], pp.fingerprint(b"new"))
        fake = Fake()
        fake.items["archive"].append({"id": "archive-new", "name": "old.md", "mimeType": "text/markdown", "size": "1"})
        self.assertNotEqual(first["plan_sha256"], self.export(fake)["plan_sha256"])

    def test_equal_bytes_have_no_drift(self) -> None:
        fake = Fake()
        fake.content = b"new"
        self.assertEqual(self.export(fake)["actions"], [])

    def test_duplicate_and_unsafe_paths_fail(self) -> None:
        fake = Fake()
        fake.items["root"].append(dict(fake.items["root"][0], id="other"))
        with self.assertRaises(pp.PortablePlanError):
            self.export(fake)
        fake = Fake()
        fake.items["root"][0]["name"] = "../escape"
        with self.assertRaises(pp.PortablePlanError):
            self.export(fake)

    def test_changed_bytes_and_observation_fail(self) -> None:
        fake = Fake()
        fake.content = b"wrong size"
        with self.assertRaises(pp.PortablePlanError):
            self.export(fake)
        fake = Fake()
        fake.flip = True
        with self.assertRaises(pp.PortablePlanError):
            self.export(fake)

    def test_existing_output_and_repo_output_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            path = Path(tmp) / "plan.json"
            pp.write_plan(path, root, {"test": True})
            self.assertEqual(path.read_bytes(), b'{"test":true}\n')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(pp.PortablePlanError):
                pp.write_plan(path, root, {})
            link = Path(tmp) / "link.json"
            link.symlink_to(Path(tmp) / "missing.json")
            with self.assertRaises(pp.PortablePlanError):
                pp.write_plan(link, root, {})
            with self.assertRaises(pp.PortablePlanError):
                pp.write_plan(Path(tmp) / "no-dir" / "plan.json", root, {})
            with self.assertRaises(pp.PortablePlanError):
                pp.write_plan(root / "plan.json", root, {})


def run_git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True)


class GitFixture(unittest.TestCase):
    """Real temporary Git repositories; the canonical remote is a local bare clone."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.repo, self.bare, self.dest = base / "repo", base / "bare.git", base / "dest"
        self.repo.mkdir()
        self.dest.mkdir()
        run_git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "Library-Index.md").write_text("index\n")
        for top in pd.ACTIVE_TOP[1:]:
            (self.repo / top).mkdir()
            (self.repo / top / "f.md").write_text(f"{top}\n")
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-q", "-m", "init")
        run_git(base, "clone", "-q", "--bare", str(self.repo), str(self.bare))
        patcher = mock.patch.object(pp, "REMOTE", str(self.bare))
        patcher.start()
        self.addCleanup(patcher.stop)

    def snap(self) -> dict:
        return pp.source_snapshot(self.repo, self.dest)

    def test_clean_main_snapshot_has_exact_bytes(self) -> None:
        s = self.snap()
        self.assertEqual(len(s["commit"]), 40)
        self.assertEqual({e["path"] for e in s["files"]}, {"Library-Index.md", *(f"{x}/f.md" for x in pd.ACTIVE_TOP[1:])})
        self.assertEqual((self.dest / "Library-Index.md").read_bytes(), b"index\n")

    def test_dirty_untracked_and_ignored_checkouts_fail(self) -> None:
        (self.repo / "Library-Index.md").write_text("changed\n")
        with self.assertRaises(pp.PortablePlanError):
            self.snap()
        run_git(self.repo, "checkout", "--", "Library-Index.md")
        (self.repo / "01_Standards" / "new.md").write_text("x")
        with self.assertRaises(pp.PortablePlanError):
            self.snap()
        (self.repo / "01_Standards" / "new.md").unlink()
        (self.repo / ".gitignore").write_text("secret.md\n")
        run_git(self.repo, "add", ".gitignore")
        run_git(self.repo, "commit", "-q", "-m", "ignore")
        run_git(self.repo, "push", "-q", str(self.bare), "main")
        (self.repo / "01_Standards" / "secret.md").write_text("ignored")
        with self.assertRaises(pp.PortablePlanError):
            self.snap()

    def test_head_not_equal_to_canonical_main_fails(self) -> None:
        (self.repo / "Library-Index.md").write_text("local only\n")
        run_git(self.repo, "commit", "-q", "-am", "unpushed")
        with self.assertRaises(pp.PortablePlanError):
            self.snap()
        run_git(self.repo, "reset", "-q", "--hard", "HEAD~1")
        clone = Path(self._tmp.name) / "other"
        run_git(Path(self._tmp.name), "clone", "-q", str(self.bare), str(clone))
        (clone / "Library-Index.md").write_text("moved on\n")
        run_git(clone, "commit", "-q", "-am", "advance")
        run_git(clone, "push", "-q", "origin", "main")
        with self.assertRaises(pp.PortablePlanError):
            self.snap()

    def _commit_push(self) -> None:
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-q", "-m", "x")
        run_git(self.repo, "push", "-q", str(self.bare), "main")

    def test_symlink_and_lfs_pointer_fail(self) -> None:
        (self.repo / "01_Standards" / "link.md").symlink_to("f.md")
        self._commit_push()
        with self.assertRaises(pp.PortablePlanError):
            self.snap()
        (self.repo / "01_Standards" / "link.md").unlink()
        (self.repo / "01_Standards" / "big.bin").write_bytes(b"version https://git-lfs.github.com/spec/v1\noid sha256:0\nsize 1\n")
        self._commit_push()
        with self.assertRaises(pp.PortablePlanError):
            self.snap()

    def test_missing_required_root_fails(self) -> None:
        run_git(self.repo, "rm", "-q", "-r", "02_Assets")
        self._commit_push()
        with self.assertRaises(pp.PortablePlanError):
            self.snap()


class FrozenTests(unittest.TestCase):
    def freeze(self, fake: Fake) -> pp.FrozenDrive:
        with tempfile.TemporaryDirectory() as tmp:
            return pp.FrozenDrive(fake, "root", Path(tmp))

    def test_unknown_root_entry_and_type_conflicts_fail(self) -> None:
        for mutate in (
            lambda f: f.items["root"].append({"id": "x", "name": "Unknown.md", "mimeType": "text/markdown", "size": "1"}),
            lambda f: f.items["root"].__setitem__(0, dict(f.items["root"][0], mimeType=pd.FOLDER_MIME)),
            lambda f: f.items["root"].append({"id": "x", "name": "01_Standards", "mimeType": "text/markdown", "size": "1"}),
            lambda f: f.items["root"].append({"id": "x", "name": "a", "mimeType": "application/vnd.google-apps.document"}),
        ):
            fake = Fake()
            mutate(fake)
            with self.assertRaises(pp.PortablePlanError):
                self.freeze(fake)

    def test_missing_size_and_checksum_mismatches_fail(self) -> None:
        for extra in ({"size": None}, {"md5Checksum": "0" * 32}, {"sha256Checksum": "0" * 64}):
            fake = Fake()
            fake.items["root"][0] = dict(fake.items["root"][0], **extra)
            with self.assertRaises(pp.PortablePlanError):
                self.freeze(fake)
        fake = Fake()
        fake.items["root"][0] = dict(fake.items["root"][0], size="3", sha256Checksum=hashlib.sha256(b"old").hexdigest())
        self.freeze(fake)

    def test_duplicate_identity_and_archive_folder_fail(self) -> None:
        fake = Fake()
        fake.items["archive"].append({"id": "index", "name": "dup.md", "mimeType": "text/markdown", "size": "1"})
        with self.assertRaises(pp.PortablePlanError):
            self.freeze(fake)
        fake = Fake()
        fake.items["archive"].append({"id": "sub", "name": "sub", "mimeType": pd.FOLDER_MIME})
        with self.assertRaises(pp.PortablePlanError):
            self.freeze(fake)

    def test_listing_changed_after_capture_fails(self) -> None:
        fake = Fake()
        frozen = self.freeze(fake)
        fake.items["archive"].append({"id": "late", "name": "late.md", "mimeType": "text/markdown", "size": "1"})
        with self.assertRaises(pp.PortablePlanError):
            frozen.validate_observation()

    def test_incomplete_later_listing_propagates(self) -> None:
        import drive_readonly as dr
        fake = Fake()
        frozen = self.freeze(fake)

        def boom(folder_id: str) -> list[dict]:
            raise dr.AccessCheckError(dr.EXIT_INCOMPLETE, "incomplete")

        fake.list = boom  # type: ignore[method-assign]
        with self.assertRaises(dr.AccessCheckError):
            frozen.validate_observation()


class AnchorTests(unittest.TestCase):
    def export(self, fake: Fake, verify: object = None) -> dict:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pp, "source_snapshot", source), \
                mock.patch.object(pp, "check_main", return_value="a" * 40):
            return pp.export_plan(fake, "root", Path(tmp), verify)  # type: ignore[arg-type]

    def test_empty_or_indexless_frozen_root_is_refused(self) -> None:
        fake = Fake()
        fake.items["root"] = [fake.items["root"][1]]
        with self.assertRaises(pp.PortablePlanError):
            self.export(fake)
        fake = Fake()
        fake.items["root"][0]["size"] = "0"
        fake.content = b""
        with self.assertRaises(pp.PortablePlanError):
            self.export(fake)

    def test_root_is_reverified_before_and_after_capture(self) -> None:
        calls: list[int] = []
        self.export(Fake(), lambda: calls.append(1))
        self.assertEqual(len(calls), 2)

        def lost() -> None:
            if calls:
                raise pp.PortablePlanError("root lost")
            calls.append(1)

        calls.clear()
        with self.assertRaises(pp.PortablePlanError):
            self.export(Fake(), lost)


class VersionTransitionTests(unittest.TestCase):
    HEADER = "| **Version** | `v1.0.0` |\n"

    def run_plan(self, old: bytes, new: bytes) -> dict:
        fake = Fake()
        fake.content = old
        fake.items["root"][0]["size"] = str(len(old))

        def src(root: Path, dest: Path) -> dict:
            (dest / "Library-Index.md").write_bytes(new)
            return {"repository": pp.REPOSITORY, "ref": pp.MAIN, "commit": "a" * 40,
                    "files": [{"path": "Library-Index.md", **pp.fingerprint(new)}]}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pp, "source_snapshot", src), \
                mock.patch.object(pp, "check_main", return_value="a" * 40):
            return pp.export_plan(fake, "root", Path(tmp))

    def test_update_requires_archive_and_binds_outgoing_hash(self) -> None:
        old = (self.HEADER + "old\n").encode()
        plan = self.run_plan(old, (self.HEADER.replace("1.0.0", "1.1.0") + "new\n").encode())
        action = plan["actions"][0]
        self.assertTrue(action["archive"]["required"])
        self.assertEqual(action["archive"]["outgoing_sha256"], hashlib.sha256(old).hexdigest())

    def test_version_header_appearing_or_vanishing_is_refused(self) -> None:
        with self.assertRaises(pp.PortablePlanError):
            self.run_plan(b"old\n", (self.HEADER + "new\n").encode())
        with self.assertRaises(pp.PortablePlanError):
            self.run_plan((self.HEADER + "old\n").encode(), b"new\n")


class ReasonHygieneTests(unittest.TestCase):
    def test_every_refusal_message_is_a_fixed_safe_literal(self) -> None:
        """The workflow may relay refusal reasons only because none can carry Drive or repository data."""
        import ast
        tree = ast.parse(Path(pp.__file__).read_text())
        raises = [n for n in ast.walk(tree) if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call)
                  and getattr(n.exc.func, "id", "") == "PortablePlanError"]
        self.assertGreater(len(raises), 10)
        for node in raises:
            call = node.exc
            assert isinstance(call, ast.Call)
            arg = call.args[0]
            assert isinstance(arg, ast.Constant), ast.dump(arg)
            self.assertRegex(str(arg.value), r"^[A-Za-z0-9 ./,-]{1,80}$")


if __name__ == "__main__":
    unittest.main()
