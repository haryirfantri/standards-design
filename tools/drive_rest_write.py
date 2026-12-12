"""Guarded Drive write backend for the future publication executor (issue #167). Inert: nothing imports or runs it.

A `DriveBackend` that writes through the Drive REST API with a short-lived access token from an
environment variable. No workflow, command line or default path uses it; a later executor must be bound
to an Owner Authorization (exact source commit and plan digest) before it may call anything here.
The Owner must also issue a write-capable keyless credential, which is a separate settings change.

Guarantees, each covered by a test:
  * only GET, POST and PATCH to the Drive `files` and upload endpoints are built; never DELETE,
    `/permissions`, `/copy`, emptyTrash, or any sharing or settings endpoint;
  * `update` and `trash` refuse unless the file's current MD5 matches an expectation registered from the
    authorized plan (stale-write protection), the file is a non-trashed regular file, and it sits where the plan says;
  * `upload` and `mkdir` refuse when the parent already holds an entry with that name, so a retry or a
    concurrent writer cannot create a duplicate or silently overwrite;
  * `trash` moves a file to Drive trash (reversible); nothing is ever permanently deleted;
  * every write is read back: the returned MD5 must equal the local bytes, or the call raises;
  * the token is never printed or put in a URL; errors carry a fixed message and the HTTP status only,
    never a response body, a Drive ID or a path.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import drive_readonly as dr
import publish_drive as pd

UPLOAD_API = "https://www.googleapis.com/upload/drive/v3/files"
META_FIELDS = "id,name,mimeType,trashed,parents,md5Checksum,size"
ALLOWED_METHODS = frozenset({"GET", "POST", "PATCH"})
Opener = Callable[[urllib.request.Request], Any]


class DriveWriteError(RuntimeError):
    """A refused or failed write. Messages are fixed text; never a Drive response body, ID or path."""


def md5_bytes(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


class WriteRestBackend(dr.ReadOnlyRestBackend):
    def __init__(self, token: str, opener: Opener | None = None) -> None:
        super().__init__(token, opener)
        self._expected: dict[str, tuple[str, str | None]] = {}

    # ----------------------------------------------------------------- plumbing

    def _send(self, method: str, url: str, headers: dict[str, str] | None = None, body: bytes | None = None) -> dict[str, Any]:
        if method not in ALLOWED_METHODS:
            raise DriveWriteError("HTTP method is not allowed")
        parsed = urllib.parse.urlsplit(url)
        path = parsed.path
        ok = url.startswith((dr.API + "/", dr.API + "?", UPLOAD_API + "/", UPLOAD_API + "?")) or url in (dr.API, UPLOAD_API)
        if not ok or "/permissions" in path or path.endswith(("/copy", "/emptyTrash", "/watch")):
            raise DriveWriteError("URL is outside the allowed Drive file endpoints")
        req = urllib.request.Request(url, method=method, data=body, headers={
            "Authorization": f"Bearer {self._token}", "Accept": "application/json", **(headers or {})})
        try:
            with self._open(req) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise DriveWriteError(f"Drive request failed (HTTP {exc.code})") from None
        except OSError:
            raise DriveWriteError("Drive request failed (network error)") from None
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise DriveWriteError("Drive returned a malformed response") from None
        if not isinstance(data, dict):
            raise DriveWriteError("Drive returned a malformed response")
        return data

    def metadata(self, file_id: str) -> dict[str, Any]:
        q = urllib.parse.urlencode({"fields": META_FIELDS, "supportsAllDrives": "true"})
        return self._send("GET", f"{dr.API}/{urllib.parse.quote(file_id, safe='')}?{q}")

    def _names(self, parent_id: str) -> set[str]:
        try:
            return {str(i.get("name")) for i in self.list(parent_id)}
        except (dr.AccessCheckError, ValueError):
            raise DriveWriteError("Drive listing was incomplete or malformed") from None
        except urllib.error.HTTPError as exc:
            raise DriveWriteError(f"Drive request failed (HTTP {exc.code})") from None
        except OSError:
            raise DriveWriteError("Drive request failed (network error)") from None

    # ----------------------------------------------------------------- expectations

    def expect(self, file_id: str, md5: str, parent_id: str | None = None) -> None:
        """Register what the authorized plan observed for an existing file; writes against it are conditional on it."""
        if not md5 or len(md5) != 32 or any(c not in "0123456789abcdef" for c in md5):
            raise DriveWriteError("an expected MD5 is required")
        self._expected[file_id] = (md5, parent_id)

    def _check_current(self, file_id: str) -> dict[str, Any]:
        if file_id not in self._expected:
            raise DriveWriteError("no plan expectation is registered for this file")
        want_md5, want_parent = self._expected[file_id]
        meta = self.metadata(file_id)
        if meta.get("id") != file_id or meta.get("trashed") or meta.get("mimeType") == pd.FOLDER_MIME:
            raise DriveWriteError("target is missing, trashed or not a regular file")
        if str(meta.get("mimeType", "")).startswith("application/vnd.google-apps."):
            raise DriveWriteError("target is not a raw file")
        if meta.get("md5Checksum") != want_md5:
            raise DriveWriteError("target changed since the authorized plan (stale write refused)")
        parents = meta.get("parents")
        if want_parent is not None and (not isinstance(parents, list) or parents != [want_parent]):
            raise DriveWriteError("target is not in the folder the plan expects")
        return meta

    def _read_back(self, file_id: str, data: bytes, parent_id: str | None) -> None:
        meta = self.metadata(file_id)
        parents = meta.get("parents")
        if meta.get("md5Checksum") != md5_bytes(data) or str(meta.get("size")) != str(len(data)) or meta.get("trashed"):
            raise DriveWriteError("written bytes do not match after read-back")
        if parent_id is not None and parents != [parent_id]:
            raise DriveWriteError("written file is not in the expected folder after read-back")

    # ----------------------------------------------------------------- writes

    def update(self, file_id: str, src: Path) -> None:
        self._check_current(file_id)
        data = src.read_bytes()
        q = urllib.parse.urlencode({"uploadType": "media", "supportsAllDrives": "true", "fields": META_FIELDS})
        self._send("PATCH", f"{UPLOAD_API}/{urllib.parse.quote(file_id, safe='')}?{q}",
                   {"Content-Type": "application/octet-stream"}, data)
        _, parent = self._expected[file_id]
        self._read_back(file_id, data, parent)
        self._expected[file_id] = (md5_bytes(data), parent)

    def upload(self, src: Path, parent_id: str, name: str | None = None) -> str:
        final = name or src.name
        if final in self._names(parent_id):
            raise DriveWriteError("an entry with that name already exists in the target folder")
        data = src.read_bytes()
        mime = mimetypes.guess_type(final)[0] or "application/octet-stream"
        boundary = uuid.uuid4().hex
        meta = json.dumps({"name": final, "parents": [parent_id]}).encode("utf-8")
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + meta
                + f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode() + data + f"\r\n--{boundary}--".encode())
        q = urllib.parse.urlencode({"uploadType": "multipart", "supportsAllDrives": "true", "fields": META_FIELDS})
        made = self._send("POST", f"{UPLOAD_API}?{q}", {"Content-Type": f"multipart/related; boundary={boundary}"}, body)
        new_id = made.get("id")
        if not isinstance(new_id, str) or not new_id:
            raise DriveWriteError("Drive returned no file identity")
        self._read_back(new_id, data, parent_id)
        self._expected[new_id] = (md5_bytes(data), parent_id)
        return new_id

    def mkdir(self, name: str, parent_id: str) -> str:
        if name in self._names(parent_id):
            raise DriveWriteError("an entry with that name already exists in the target folder")
        q = urllib.parse.urlencode({"supportsAllDrives": "true", "fields": META_FIELDS})
        made = self._send("POST", f"{dr.API}?{q}", {"Content-Type": "application/json; charset=UTF-8"},
                          json.dumps({"name": name, "mimeType": pd.FOLDER_MIME, "parents": [parent_id]}).encode("utf-8"))
        new_id = made.get("id")
        if not isinstance(new_id, str) or not new_id or made.get("mimeType") != pd.FOLDER_MIME or made.get("parents") != [parent_id]:
            raise DriveWriteError("Drive did not create the expected folder")
        return new_id

    def trash(self, file_id: str) -> None:
        self._check_current(file_id)
        q = urllib.parse.urlencode({"supportsAllDrives": "true", "fields": META_FIELDS})
        done = self._send("PATCH", f"{dr.API}/{urllib.parse.quote(file_id, safe='')}?{q}",
                          {"Content-Type": "application/json; charset=UTF-8"}, json.dumps({"trashed": True}).encode("utf-8"))
        if done.get("trashed") is not True:
            raise DriveWriteError("Drive did not confirm the file was moved to trash")
