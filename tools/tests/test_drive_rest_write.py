"""Tests for tools/drive_rest_write.py (issue #167). No network: every request goes to an in-memory fake Drive."""
from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Self

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import drive_readonly as dr
import drive_rest_write as dw
import publish_drive as pd

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "ya29.SECRET-TOKEN"


def body(req: urllib.request.Request) -> bytes:
    data = req.data
    assert isinstance(data, bytes)
    return data


class Resp(io.BytesIO):
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *a: object) -> None:
        self.close()


class FakeDrive:
    """Just enough Drive: files with parents and bytes; records every request."""

    def __init__(self) -> None:
        self.files: dict[str, dict] = {
            "root": {"name": "mirror", "mime": pd.FOLDER_MIME, "parents": [], "data": b""},
            "doc": {"name": "a.md", "mime": "text/markdown", "parents": ["root"], "data": b"old"},
        }
        self.reqs: list[urllib.request.Request] = []
        self.next_id = 0
        self.corrupt_writes = False
        self.ignore_trash = False
        self.fail_with: int | None = None

    def meta(self, fid: str) -> dict:
        f = self.files[fid]
        out = {"id": fid, "name": f["name"], "mimeType": f["mime"], "parents": f["parents"], "trashed": f.get("trashed", False)}
        if f["mime"] != pd.FOLDER_MIME:
            out |= {"md5Checksum": dw.md5_bytes(f["data"]), "size": str(len(f["data"]))}
        return out

    def new(self, name: str, mime: str, parents: list[str], data: bytes) -> str:
        self.next_id += 1
        fid = f"n{self.next_id}"
        self.files[fid] = {"name": name, "mime": mime, "parents": parents, "data": b"corrupt" if self.corrupt_writes else data}
        return fid

    def __call__(self, req: urllib.request.Request) -> Resp:
        self.reqs.append(req)
        if self.fail_with:
            raise urllib.error.HTTPError(req.full_url, self.fail_with, "x", {}, io.BytesIO(b"body mentions /secret/path id=ABC"))  # type: ignore[arg-type]
        url = urllib.parse.urlsplit(req.full_url)
        q = urllib.parse.parse_qs(url.query)
        m = re.fullmatch(r"/(?:upload/)?drive/v3/files(?:/(.+))?", url.path)
        assert m, url.path
        fid = m.group(1)
        if req.method == "GET" and fid is None:
            parent = re.search(r"'([^']+)' in parents", q["q"][0]).group(1)  # type: ignore[union-attr]
            rows = [self.meta(i) for i, f in self.files.items() if parent in f["parents"] and not f.get("trashed")]
            return Resp(json.dumps({"files": rows}).encode())
        if req.method == "GET":
            return Resp(json.dumps(self.meta(fid)).encode())
        if req.method == "PATCH" and q.get("uploadType") == ["media"]:
            self.files[fid]["data"] = b"corrupt" if self.corrupt_writes else body(req)
            return Resp(json.dumps(self.meta(fid)).encode())
        if req.method == "PATCH":
            if not self.ignore_trash:
                self.files[fid]["trashed"] = json.loads(body(req))["trashed"]
            return Resp(json.dumps(self.meta(fid)).encode())
        if req.method == "POST" and q.get("uploadType") == ["multipart"]:
            raw = body(req)
            meta = json.loads(raw.split(b"\r\n\r\n", 2)[1].split(b"\r\n--")[0])
            data = raw.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--", 1)[0]
            return Resp(json.dumps(self.meta(self.new(meta["name"], "text/markdown", meta["parents"], data))).encode())
        if req.method == "POST":
            meta = json.loads(body(req))
            return Resp(json.dumps(self.meta(self.new(meta["name"], meta["mimeType"], meta["parents"], b""))).encode())
        raise AssertionError(req.method)

    def writes(self) -> list[urllib.request.Request]:
        return [r for r in self.reqs if r.method != "GET"]


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.drive = FakeDrive()
        self.be = dw.WriteRestBackend(TOKEN, self.drive)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def src(self, data: bytes, name: str = "src.md") -> Path:
        p = Path(self.tmp.name) / name
        p.write_bytes(data)
        return p

    def mutate(self, **changes: object) -> None:
        self.expect_doc()
        self.drive.files["doc"].update(changes)

    def expect_doc(self, md5: str | None = None) -> None:
        self.be.expect("doc", md5 or dw.md5_bytes(b"old"), "root")


class EndpointTests(Base):
    def test_only_allowed_methods_and_urls(self) -> None:
        for method, url in [("DELETE", f"{dr.API}/doc"), ("PUT", f"{dr.API}/doc"),
                            ("POST", f"{dr.API}/doc/permissions"), ("GET", f"{dr.API}/doc/permissions/p1"),
                            ("POST", f"{dr.API}/doc/copy"), ("DELETE", f"{dr.API}/trash"),
                            ("GET", "https://example.com/drive/v3/files"), ("GET", "http://www.googleapis.com/drive/v3/files"),
                            ("GET", "https://www.googleapis.com/drive/v3/files.evil")]:
            with self.subTest(method=method, url=url), self.assertRaises(dw.DriveWriteError):
                self.be._send(method, url)
        self.assertEqual(self.drive.reqs, [])

    def test_token_only_in_header(self) -> None:
        self.expect_doc()
        self.be.update("doc", self.src(b"new"))
        self.be.upload(self.src(b"x", "x.md"), "root")
        for req in self.drive.reqs:
            self.assertNotIn(TOKEN, req.full_url)
            self.assertEqual(req.get_header("Authorization"), f"Bearer {TOKEN}")


class UpdateTests(Base):
    def test_conditional_update_with_read_back(self) -> None:
        self.expect_doc()
        self.be.update("doc", self.src(b"new"))
        self.assertEqual(self.drive.files["doc"]["data"], b"new")
        self.be.update("doc", self.src(b"newer"))  # expectation advances after a verified write
        self.assertEqual(self.drive.files["doc"]["data"], b"newer")

    def test_refusals_send_no_write(self) -> None:
        cases = {
            "unregistered": lambda: None,
            "stale md5": lambda: self.expect_doc(dw.md5_bytes(b"other")),
            "wrong parent": lambda: self.be.expect("doc", dw.md5_bytes(b"old"), "elsewhere"),
            "trashed": lambda: self.mutate(trashed=True),
            "google doc": lambda: self.mutate(mime="application/vnd.google-apps.document"),
            "folder": lambda: self.be.expect("root", dw.md5_bytes(b"x"), None),
        }
        for name, setup in cases.items():
            with self.subTest(name):
                self.setUp()
                setup()
                target = "root" if name == "folder" else "doc"
                with self.assertRaises(dw.DriveWriteError):
                    self.be.update(target, self.src(b"new"))
                self.assertEqual(self.drive.writes(), [])

    def test_bad_expectation_is_refused(self) -> None:
        for bad in ("", "xyz", "A" * 32):
            with self.assertRaises(dw.DriveWriteError):
                self.be.expect("doc", bad)

    def test_read_back_mismatch_raises(self) -> None:
        self.expect_doc()
        self.drive.corrupt_writes = True
        with self.assertRaises(dw.DriveWriteError):
            self.be.update("doc", self.src(b"new"))


class CreateTests(Base):
    def test_upload_checks_name_and_reads_back(self) -> None:
        fid = self.be.upload(self.src(b"hello", "h.md"), "root", "renamed.md")
        self.assertEqual(self.drive.files[fid]["name"], "renamed.md")
        self.assertEqual(self.drive.files[fid]["parents"], ["root"])
        post = self.drive.writes()[0]
        self.assertIn(b'"parents": ["root"]', body(post))
        before = len(self.drive.writes())
        with self.assertRaises(dw.DriveWriteError):
            self.be.upload(self.src(b"again", "h.md"), "root", "renamed.md")
        self.assertEqual(len(self.drive.writes()), before)

    def test_upload_corrupt_read_back_raises(self) -> None:
        self.drive.corrupt_writes = True
        with self.assertRaises(dw.DriveWriteError):
            self.be.upload(self.src(b"hello"), "root", "n.md")

    def test_mkdir_refuses_duplicate_and_checks_result(self) -> None:
        fid = self.be.mkdir("01_Standards", "root")
        self.assertEqual(self.drive.files[fid]["mime"], pd.FOLDER_MIME)
        before = len(self.drive.writes())
        with self.assertRaises(dw.DriveWriteError):
            self.be.mkdir("01_Standards", "root")
        self.assertEqual(len(self.drive.writes()), before)


class TrashTests(Base):
    def test_trash_is_conditional_and_confirmed(self) -> None:
        self.be.expect("doc", dw.md5_bytes(b"stale"), "root")
        with self.assertRaises(dw.DriveWriteError):
            self.be.trash("doc")
        self.assertEqual(self.drive.writes(), [])
        self.expect_doc()
        self.be.trash("doc")
        self.assertTrue(self.drive.files["doc"]["trashed"])
        self.assertTrue(all(r.method != "DELETE" for r in self.drive.reqs))

    def test_unconfirmed_trash_raises(self) -> None:
        self.expect_doc()
        self.drive.ignore_trash = True
        with self.assertRaises(dw.DriveWriteError):
            self.be.trash("doc")


class HygieneTests(Base):
    def test_error_has_status_only(self) -> None:
        self.drive.fail_with = 403
        with self.assertRaises(dw.DriveWriteError) as ctx:
            self.be.mkdir("x", "root")
        self.assertEqual(str(ctx.exception), "Drive request failed (HTTP 403)")
        self.assertNotIn("secret", str(ctx.exception))

    def test_module_is_inert(self) -> None:
        for path in [*(ROOT / "tools").glob("*.py"), *(ROOT / ".github").rglob("*.yml")]:
            if path.name != "drive_rest_write.py":
                self.assertNotIn("drive_rest_write", path.read_text(encoding="utf-8"), path.name)
        src = (ROOT / "tools" / "drive_rest_write.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r'"DELETE"|emptyTrash\b.*(POST|DELETE)|permissions"\s*[,)]')


if __name__ == "__main__":
    unittest.main()
