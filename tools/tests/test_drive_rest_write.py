"""Tests for tools/drive_rest_write.py (issue #167). No network: every request goes to an in-memory fake Drive."""
from __future__ import annotations

import http.client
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


class Truncated(Resp):
    def read(self, *a: object) -> bytes:
        raise http.client.IncompleteRead(b"partial /secret/path", 10)


class FakeDrive:
    """Just enough Drive: files with parents and bytes; records every request. Flags make it misbehave."""

    def __init__(self) -> None:
        self.files: dict[str, dict] = {
            "root": {"name": "mirror", "mime": pd.FOLDER_MIME, "parents": [], "data": b"", "caps": True},
            "doc": {"name": "a.md", "mime": "text/markdown", "parents": ["root"], "data": b"old"},
        }
        self.reqs: list[urllib.request.Request] = []
        self.next_id = 0
        self.corrupt_writes = False  # stored bytes differ from what was sent (md5 and download both differ)
        self.stale_download = False  # metadata md5 matches the upload but the downloaded bytes differ
        self.ignore_trash = False
        self.fail_with: int | None = None
        self.fail_after_write = False  # the mutation is applied, then the response is lost
        self.lie_name: str | None = None  # a created entry is stored under another name
        self.lie_id: str | None = None  # a create response claims another identity
        self.bad_listing = False
        self.truncate_after_write = False  # the mutation is applied, then reading the response fails mid-body
        self.truncate_download = False
        self.listing_body: bytes | None = None

    def meta(self, fid: str) -> dict:
        f = self.files[fid]
        out = {"id": fid, "name": f["name"], "mimeType": f["mime"], "parents": f["parents"], "trashed": f.get("trashed", False)}
        if f["mime"] != pd.FOLDER_MIME:
            out |= {"md5Checksum": dw.md5_bytes(f["data"]), "size": str(len(f["data"]))}
        if "caps" in f:
            out["capabilities"] = {"canAddChildren": f["caps"], "canListChildren": f["caps"]}
        return out

    def new(self, name: str, mime: str, parents: list[str], data: bytes) -> str:
        self.next_id += 1
        fid = f"n{self.next_id}"
        self.files[fid] = {"name": self.lie_name or name, "mime": mime, "parents": parents,
                           "data": b"corrupt" if self.corrupt_writes else data}
        if mime == pd.FOLDER_MIME:
            self.files[fid]["caps"] = True
        return fid

    def __call__(self, req: urllib.request.Request) -> Resp:
        self.reqs.append(req)
        if self.fail_with:
            raise urllib.error.HTTPError(req.full_url, self.fail_with, "x", {}, io.BytesIO(b"body mentions /secret/path id=ABC"))  # type: ignore[arg-type]
        if self.truncate_download and "alt=media" in req.full_url:
            return Truncated(b"x")
        resp = self.route(req)
        if self.fail_after_write and req.method != "GET":
            raise urllib.error.URLError("connection reset /secret/path")
        if self.truncate_after_write and req.method != "GET":
            return Truncated(b"x")
        return resp

    def route(self, req: urllib.request.Request) -> Resp:
        url = urllib.parse.urlsplit(req.full_url)
        q = urllib.parse.parse_qs(url.query)
        m = re.fullmatch(r"/(?:upload/)?drive/v3/files(?:/(.+))?", url.path)
        assert m, url.path
        fid = m.group(1)
        if req.method == "GET" and fid is None:
            if self.listing_body is not None:
                return Resp(self.listing_body)
            if self.bad_listing:
                return Resp(json.dumps({"files": [{"id": "x"}]}).encode())
            parent = re.search(r"'([^']+)' in parents", q["q"][0]).group(1)  # type: ignore[union-attr]
            rows = [self.meta(i) for i, f in self.files.items() if parent in f["parents"] and not f.get("trashed")]
            return Resp(json.dumps({"files": rows}).encode())
        if req.method == "GET" and q.get("alt") == ["media"]:
            data = self.files[fid]["data"]
            return Resp(b"different" if self.stale_download else data)
        if req.method == "GET":
            if fid not in self.files:
                raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b""))  # type: ignore[arg-type]
            return Resp(json.dumps(self.meta(fid)).encode())
        if req.method == "PATCH" and q.get("uploadType") == ["media"]:
            self.files[fid]["data"] = b"corrupt" if self.corrupt_writes else body(req)
            return Resp(json.dumps(self.meta(fid)).encode())
        if req.method == "PATCH":
            if not self.ignore_trash:
                self.files[fid]["trashed"] = json.loads(body(req))["trashed"]
            return Resp(json.dumps({**self.meta(fid), "trashed": True}).encode())
        if req.method == "POST" and q.get("uploadType") == ["multipart"]:
            raw = body(req)
            meta = json.loads(raw.split(b"\r\n\r\n", 2)[1].split(b"\r\n--")[0])
            data = raw.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--", 1)[0]
            made = self.new(meta["name"], "text/markdown", meta["parents"], data)
            return Resp(json.dumps({**self.meta(made), "id": self.lie_id or made}).encode())
        if req.method == "POST":
            meta = json.loads(body(req))
            made = self.new(meta["name"], meta["mimeType"], meta["parents"], b"")
            return Resp(json.dumps({**self.meta(made), "id": self.lie_id or made}).encode())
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

    def expect_doc(self, md5: str | None = None, parent: str = "root", name: str = "a.md") -> None:
        self.be.expect("doc", md5 or dw.md5_bytes(b"old"), parent, name)

    def mutate(self, **changes: object) -> None:
        self.expect_doc()
        self.drive.files["doc"].update(changes)


class EndpointTests(Base):
    def test_only_fixed_request_shapes(self) -> None:
        good = f"{dr.API}/doc?fields=id"
        for method, url in [("DELETE", good), ("PUT", good), ("POST", f"{dr.API}/doc/permissions"),
                            ("GET", f"{dr.API}/doc/permissions/p1"), ("POST", f"{dr.API}/doc/copy"),
                            ("GET", f"{dr.API}/trash"), ("PATCH", f"{dr.API}/doc/watch"),
                            ("POST", f"{dr.API}/doc?x=1"), ("PATCH", f"{dw.UPLOAD_API}/doc?uploadType=resumable"),
                            ("GET", f"{dw.UPLOAD_API}/doc?uploadType=media"),
                            ("GET", "https://example.com/drive/v3/files/doc?x=1"),
                            ("GET", "http://www.googleapis.com/drive/v3/files/doc?x=1"),
                            ("GET", f"{dr.API}/a/../doc?x=1"), ("GET", f"{dr.API}/doc#frag")]:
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
    def test_conditional_update_verifies_and_consumes_expectation(self) -> None:
        self.expect_doc()
        self.be.update("doc", self.src(b"new"))
        self.assertEqual(self.drive.files["doc"]["data"], b"new")
        n = len(self.drive.writes())
        with self.assertRaises(dw.DriveWriteError):  # expectation consumed: no second write without a new observation
            self.be.update("doc", self.src(b"newer"))
        self.assertEqual(len(self.drive.writes()), n)
        self.be.expect("doc", dw.md5_bytes(b"new"), "root", "a.md")
        self.be.update("doc", self.src(b"newer"))
        self.assertEqual(self.drive.files["doc"]["data"], b"newer")
        self.assertTrue(any("alt=media" in r.full_url for r in self.drive.reqs), "bytes are downloaded and compared")

    def test_refusals_send_no_write(self) -> None:
        cases = {
            "unregistered": lambda: None,
            "stale md5": lambda: self.expect_doc(dw.md5_bytes(b"other")),
            "wrong parent": lambda: self.expect_doc(parent="elsewhere"),
            "renamed target": lambda: self.expect_doc(name="b.md"),
            "trashed": lambda: self.mutate(trashed=True),
            "missing trashed state": lambda: self.mutate(trashed=None),
            "missing mime": lambda: self.mutate(mime=""),
            "google doc": lambda: self.mutate(mime="application/vnd.google-apps.document"),
            "two parents": lambda: self.mutate(parents=["root", "other"]),
            "folder": lambda: self.be.expect("root", dw.md5_bytes(b"x"), "p", "mirror"),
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
        for args in (("doc", "", "root", "a.md"), ("doc", "xyz", "root", "a.md"), ("doc", "A" * 32, "root", "a.md"),
                     ("doc", "a" * 32, "", "a.md"), ("doc", "a" * 32, "root", ""), ("doc", "a" * 32, "root", "../x"),
                     ("a/b", "a" * 32, "root", "a.md")):
            with self.subTest(args=args), self.assertRaises(dw.DriveWriteError):
                self.be.expect(*args)

    def test_unreadable_source_is_sanitized_and_consumes_nothing(self) -> None:
        self.expect_doc()
        with self.assertRaises(dw.DriveWriteError) as ctx:
            self.be.update("doc", Path(self.tmp.name) / "missing-SECRET.md")
        self.assertNotIn("SECRET", str(ctx.exception))
        self.assertEqual(self.drive.writes(), [])
        self.be.update("doc", self.src(b"new"))  # expectation was kept

    def test_failed_read_back_halts_the_backend(self) -> None:
        for flag in ("corrupt_writes", "stale_download"):
            with self.subTest(flag):
                self.setUp()
                self.expect_doc()
                setattr(self.drive, flag, True)
                with self.assertRaises(dw.DriveWriteUncertain):
                    self.be.update("doc", self.src(b"new"))
                n = len(self.drive.reqs)
                with self.assertRaises(dw.DriveWriteError):
                    self.be.upload(self.src(b"x"), "root", "x.md")
                self.assertEqual(len(self.drive.reqs), n, "no request after a halt")

    def test_lost_response_is_uncertain_and_halts(self) -> None:
        self.expect_doc()
        self.drive.fail_after_write = True
        with self.assertRaises(dw.DriveWriteUncertain) as ctx:
            self.be.update("doc", self.src(b"new"))
        self.assertNotIn("secret", str(ctx.exception))
        self.assertEqual(self.drive.files["doc"]["data"], b"new", "state did change, as the halt warns")
        with self.assertRaises(dw.DriveWriteError):
            self.be.trash("doc")


class TransportBoundaryTests(Base):
    def assert_halted(self, calls_before: int) -> None:
        n = len(self.drive.reqs)
        self.assertGreaterEqual(n, calls_before)
        with self.assertRaises(dw.DriveWriteError):
            self.be.mkdir("again", "root")
        self.assertEqual(len(self.drive.reqs), n, "no request after a halt")

    def test_truncated_mutation_response_is_uncertain_and_halts(self) -> None:
        self.drive.truncate_after_write = True
        for call in (lambda: self.be.mkdir("d", "root"), lambda: self.be.upload(self.src(b"x"), "root", "x.md")):
            self.setUp()
            self.drive.truncate_after_write = True
            with self.assertRaises(dw.DriveWriteUncertain) as ctx:
                call()
            self.assertNotIn("secret", str(ctx.exception))
            self.assert_halted(1)
        self.setUp()
        self.expect_doc()
        self.drive.truncate_after_write = True
        with self.assertRaises(dw.DriveWriteUncertain):
            self.be.update("doc", self.src(b"new"))
        self.assertEqual(self.drive.files["doc"]["data"], b"new")
        self.assert_halted(1)

    def test_truncated_byte_readback_is_uncertain_and_halts(self) -> None:
        self.expect_doc()
        self.drive.truncate_download = True
        with self.assertRaises(dw.DriveWriteUncertain):
            self.be.update("doc", self.src(b"new"))
        self.assert_halted(1)

    def test_reads_are_sanitized(self) -> None:
        self.drive.truncate_download = True
        with self.assertRaises(dw.DriveWriteError) as ctx:
            self.be.download("doc", Path(self.tmp.name) / "o")
        self.assertNotIn("secret", str(ctx.exception))
        for body_ in (b"[]", b'"x"', b"123", b"{"):
            self.drive.listing_body = body_
            with self.assertRaises(dw.DriveWriteError):
                self.be.list("root")
        with self.assertRaises(dw.DriveWriteError):
            self.be.root_info("a/b")

    def test_listing_rows_must_have_identity_name_and_type(self) -> None:
        for row in ({"name": "x"}, {"id": "i", "name": "x"}, {"id": "i", "mimeType": "t"}, {"id": 1, "name": "x", "mimeType": "t"}, "x"):
            self.drive.listing_body = json.dumps({"files": [row]}).encode()
            with self.assertRaises(dw.DriveWriteError):
                self.be.mkdir("d", "root")
        self.assertEqual(self.drive.writes(), [])

    def test_trash_verification_uses_the_raw_type_predicate(self) -> None:
        for mime in ("", "application/vnd.google-apps.document"):
            self.setUp()
            self.expect_doc()
            original = self.drive.meta

            def lying(fid: str, mime: str = mime, original=original) -> dict:
                return {**original(fid), "mimeType": mime} if self.drive.files[fid].get("trashed") else original(fid)

            self.drive.meta = lying  # type: ignore[method-assign]
            with self.assertRaises(dw.DriveWriteUncertain):
                self.be.trash("doc")


class CreateTests(Base):
    def test_upload_checks_destination_name_and_reads_back(self) -> None:
        fid = self.be.upload(self.src(b"hello", "h.md"), "root", "renamed.md")
        self.assertEqual(self.drive.files[fid]["name"], "renamed.md")
        self.assertEqual(self.drive.files[fid]["parents"], ["root"])
        self.assertIn(b'"parents": ["root"]', body(self.drive.writes()[0]))
        before = len(self.drive.writes())
        with self.assertRaises(dw.DriveWriteError):
            self.be.upload(self.src(b"again", "h.md"), "root", "renamed.md")
        self.assertEqual(len(self.drive.writes()), before)

    def test_destination_and_name_refusals_send_no_write(self) -> None:
        self.drive.files["file"] = {"name": "f", "mime": "text/markdown", "parents": ["root"], "data": b"", "caps": True}
        self.drive.files["noadd"] = {"name": "n", "mime": pd.FOLDER_MIME, "parents": ["root"], "data": b"", "caps": False}
        self.drive.files["gone"] = {"name": "g", "mime": pd.FOLDER_MIME, "parents": ["root"], "data": b"", "caps": True, "trashed": True}
        for parent in ("file", "noadd", "gone", "absent"):
            with self.subTest(parent=parent):
                for call in (lambda p=parent: self.be.upload(self.src(b"x"), p, "x.md"), lambda p=parent: self.be.mkdir("d", p)):
                    with self.assertRaises(dw.DriveWriteError):
                        call()
        for bad in ("", "..", "a/b", "a\x00b", "a\nb"):
            with self.subTest(name=bad), self.assertRaises(dw.DriveWriteError):
                self.be.mkdir(bad, "root")
        with self.assertRaises(dw.DriveWriteError):
            self.be.upload(self.src(b"x"), "root", "../x")
        self.assertEqual(self.drive.writes(), [])

    def test_malformed_listing_refuses_create(self) -> None:
        self.drive.bad_listing = True
        with self.assertRaises(dw.DriveWriteError):
            self.be.mkdir("d", "root")
        self.assertEqual(self.drive.writes(), [])

    def test_misleading_responses_are_caught_by_independent_read(self) -> None:
        for flag, value, call in [
            ("corrupt_writes", True, lambda: self.be.upload(self.src(b"hello"), "root", "n.md")),
            ("lie_name", "other.md", lambda: self.be.upload(self.src(b"hello"), "root", "n.md")),
            ("lie_id", "doc", lambda: self.be.mkdir("d", "root")),
            ("lie_name", "other", lambda: self.be.mkdir("d", "root")),
        ]:
            with self.subTest(flag=flag):
                self.setUp()
                setattr(self.drive, flag, value)
                with self.assertRaises(dw.DriveWriteUncertain):
                    call()

    def test_mkdir_refuses_duplicate_and_creates_verified_folder(self) -> None:
        fid = self.be.mkdir("01_Standards", "root")
        self.assertEqual(self.drive.files[fid]["mime"], pd.FOLDER_MIME)
        before = len(self.drive.writes())
        with self.assertRaises(dw.DriveWriteError):
            self.be.mkdir("01_Standards", "root")
        self.assertEqual(len(self.drive.writes()), before)


class TrashTests(Base):
    def test_trash_is_conditional_verified_and_consumes(self) -> None:
        self.expect_doc(dw.md5_bytes(b"stale"))
        with self.assertRaises(dw.DriveWriteError):
            self.be.trash("doc")
        self.assertEqual(self.drive.writes(), [])
        self.expect_doc()
        self.be.trash("doc")
        self.assertTrue(self.drive.files["doc"]["trashed"])
        self.assertTrue(all(r.method != "DELETE" for r in self.drive.reqs))
        with self.assertRaises(dw.DriveWriteError):
            self.be.trash("doc")

    def test_misleading_trash_response_is_caught(self) -> None:
        self.expect_doc()
        self.drive.ignore_trash = True  # response claims trashed, the independent GET shows it is not
        with self.assertRaises(dw.DriveWriteUncertain):
            self.be.trash("doc")


class HygieneTests(Base):
    def test_errors_carry_status_only(self) -> None:
        self.drive.fail_with = 403
        for call in (lambda: self.be.mkdir("x", "root"), lambda: self.be.list("root"),
                     lambda: self.be.download("doc", Path(self.tmp.name) / "o")):
            with self.assertRaises(dw.DriveWriteError) as ctx:
                call()
            self.assertEqual(str(ctx.exception), "Drive request failed (HTTP 403)")

    def test_module_is_inert(self) -> None:
        for path in [*(ROOT / "tools").glob("*.py"), *(ROOT / ".github").rglob("*.yml")]:
            if path.name not in {"drive_rest_write.py", "portable_apply.py"}:  # the executor is itself inert (see its test)
                self.assertNotIn("drive_rest_write", path.read_text(encoding="utf-8"), path.name)
        src = (ROOT / "tools" / "drive_rest_write.py").read_text(encoding="utf-8")
        self.assertNotIn('"DELETE"', src.replace('("DELETE"', "").split("SHAPES", 1)[1])


if __name__ == "__main__":
    unittest.main()
