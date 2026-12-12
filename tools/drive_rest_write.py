"""Guarded Drive write backend for the future publication executor (issue #167). Inert: only the equally inert executor imports it; no workflow or command runs it.

A `DriveBackend` that writes through the Drive REST API with a short-lived access token from an
environment variable. No workflow, command line or default path uses it; a later executor must be bound
to an Owner Authorization (exact source commit and plan digest) before it may call anything here.
The Owner must also issue a write-capable keyless credential, which is a separate settings change.

What this transport does, each covered by a test:
  * builds only fixed request shapes (explicit method, path and ID pattern per operation); never DELETE,
    permissions, copy, emptyTrash, watch or any sharing or settings endpoint;
  * `update` and `trash` need an expectation registered from the authorized plan with an explicit file
    MD5, parent folder and name. They refuse a target whose ID, explicit non-trashed state, raw type, name,
    parent or MD5 differs. The expectation is consumed by one operation; another write needs a newly
    registered observation, never an automatically advanced one;
  * `upload` and `mkdir` first read the destination folder's metadata (exact ID, folder type, not trashed,
    can add and list children) and a safe name, then refuse an existing name; a malformed listing refuses;
  * `trash` moves a file to Drive trash (reversible); nothing is permanently deleted;
  * after every mutation an independent metadata GET validates the exact ID, name, type, parent and trashed
    state; for file bytes the content is also downloaded and its SHA-256 compared with the local bytes;
  * if a request was sent and its outcome cannot be proven, the backend raises `DriveWriteUncertain` and
    refuses all further writes: state may have changed, so stop and reconcile rather than retry;
  * the token is never printed or put in a URL; errors carry fixed text and the HTTP status only, never a
    response body, a Drive ID or a local or Drive path.

What it does not do: root containment, immutable `99_Archive/` exclusion, archive-before-update ordering,
single-writer exclusion and plan freshness belong to the executor. Drive has no atomic compare-and-swap, so
check-then-write (including list-then-create) narrows the race but cannot close it, and a refused duplicate
name is not idempotency.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import mimetypes
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import drive_readonly as dr
import portable_drive_plan as pp
import publish_drive as pd

UPLOAD_API = "https://www.googleapis.com/upload/drive/v3/files"
META_FIELDS = "id,name,mimeType,trashed,parents,md5Checksum,size"
DEST_FIELDS = "id,name,mimeType,trashed,capabilities/canAddChildren,capabilities/canListChildren"
ID = r"[A-Za-z0-9_-]{1,128}"
# (method, URL shape) pairs this backend may send; anything else is refused before a request is built.
SHAPES = (
    ("GET", re.compile(rf"{re.escape(dr.API)}/{ID}\?[^#]*")),
    ("PATCH", re.compile(rf"{re.escape(dr.API)}/{ID}\?[^#]*")),
    ("POST", re.compile(rf"{re.escape(dr.API)}\?[^#]*")),
    ("PATCH", re.compile(rf"{re.escape(UPLOAD_API)}/{ID}\?uploadType=media[^#]*")),
    ("POST", re.compile(rf"{re.escape(UPLOAD_API)}\?uploadType=multipart[^#]*")),
)
Opener = Callable[[urllib.request.Request], Any]


class DriveWriteError(RuntimeError):
    """A refused or failed write. Messages are fixed text; never a Drive response body, ID or path."""


class _NotSent(DriveWriteError):
    """Refused before any request was built; nothing reached Drive."""


class DriveWriteUncertain(DriveWriteError):
    """A write was sent and its effect is unproven. The backend halts; reconcile before any retry."""


def md5_bytes(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _raw(mime: Any) -> bool:
    """A regular byte file: a non-empty type that is neither a folder nor a native Google document."""
    return isinstance(mime, str) and bool(mime) and mime != pd.FOLDER_MIME and not mime.startswith("application/vnd.google-apps.")


def _id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(ID, value):
        raise DriveWriteError("a Drive file identity is malformed")
    return value


def _name(value: str) -> str:
    try:
        return pp.safe_name(value)
    except pp.PortablePlanError:
        raise DriveWriteError("a file or folder name is unsafe") from None


class WriteRestBackend(dr.ReadOnlyRestBackend):
    def __init__(self, token: str, opener: dr.Opener | None = None) -> None:
        super().__init__(token, opener)
        self._expected: dict[str, tuple[str, str, str]] = {}
        self._halted = False

    # ----------------------------------------------------------------- plumbing

    def _send(self, method: str, url: str, headers: dict[str, str] | None = None, body: bytes | None = None) -> dict[str, Any]:
        if not any(m == method and shape.fullmatch(url) for m, shape in SHAPES):
            raise _NotSent("request shape is not allowed")
        req = urllib.request.Request(url, method=method, data=body, headers={
            "Authorization": f"Bearer {self._token}", "Accept": "application/json", **(headers or {})})
        try:
            with self._open(req) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise DriveWriteError(f"Drive request failed (HTTP {exc.code})") from None
        except (OSError, http.client.HTTPException):
            raise DriveWriteError("Drive request failed (network error)") from None
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise DriveWriteError("Drive returned a malformed response") from None
        if not isinstance(data, dict):
            raise DriveWriteError("Drive returned a malformed response")
        return data

    def _mutate(self, method: str, url: str, headers: dict[str, str], body: bytes) -> dict[str, Any]:
        """Send a write; if it was sent and the outcome is unknown, halt the backend."""
        if self._halted:
            raise DriveWriteError("backend halted after an unproven write; reconcile first")
        try:
            return self._send(method, url, headers, body)
        except _NotSent:
            raise
        except DriveWriteError:
            self._halted = True
            raise DriveWriteUncertain("a write was sent and its result is unproven; stop and reconcile") from None

    def _guard(self) -> None:
        if self._halted:
            raise DriveWriteError("backend halted after an unproven write; reconcile first")

    def metadata(self, file_id: str, fields: str = META_FIELDS) -> dict[str, Any]:
        q = urllib.parse.urlencode({"fields": fields, "supportsAllDrives": "true"})
        return self._send("GET", f"{dr.API}/{_id(file_id)}?{q}")

    def list(self, folder_id: str) -> list[dict]:
        try:
            return super().list(_id(folder_id))
        except (dr.AccessCheckError, ValueError, AttributeError, TypeError, KeyError):
            raise DriveWriteError("Drive listing was incomplete or malformed") from None
        except urllib.error.HTTPError as exc:
            raise DriveWriteError(f"Drive request failed (HTTP {exc.code})") from None
        except (OSError, http.client.HTTPException):
            raise DriveWriteError("Drive request failed (network error)") from None

    def root_info(self, folder_id: str) -> dict:
        try:
            return super().root_info(_id(folder_id))
        except (ValueError, AttributeError, TypeError, KeyError):
            raise DriveWriteError("Drive returned a malformed response") from None
        except urllib.error.HTTPError as exc:
            raise DriveWriteError(f"Drive request failed (HTTP {exc.code})") from None
        except (OSError, http.client.HTTPException):
            raise DriveWriteError("Drive request failed (network error)") from None

    def download(self, file_id: str, out: Path) -> None:
        try:
            super().download(_id(file_id), out)
        except urllib.error.HTTPError as exc:
            raise DriveWriteError(f"Drive request failed (HTTP {exc.code})") from None
        except (OSError, http.client.HTTPException):
            raise DriveWriteError("Drive request failed (network error)") from None

    def _names(self, parent_id: str) -> set[str]:
        names: set[str] = set()
        for row in self.list(parent_id):
            if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k] for k in ("id", "name", "mimeType")):
                raise DriveWriteError("Drive listing was incomplete or malformed")
            names.add(row["name"])
        return names

    @staticmethod
    def _read_local(src: Path) -> bytes:
        try:
            return src.read_bytes()
        except OSError:
            raise DriveWriteError("the local source file could not be read") from None

    # ----------------------------------------------------------------- expectations

    def expect(self, file_id: str, md5: str, parent_id: str, name: str) -> None:
        """Register what the authorized plan observed for an existing file; one write may consume it."""
        if not isinstance(md5, str) or len(md5) != 32 or any(c not in "0123456789abcdef" for c in md5):
            raise DriveWriteError("an expected MD5 is required")
        self._expected[_id(file_id)] = (md5, _id(parent_id), _name(name))

    def _check_current(self, file_id: str) -> tuple[dict[str, Any], str, str]:
        if file_id not in self._expected:
            raise DriveWriteError("no plan expectation is registered for this file")
        want_md5, want_parent, want_name = self._expected[file_id]
        meta = self.metadata(file_id)
        if meta.get("id") != file_id or meta.get("trashed") is not False:
            raise DriveWriteError("target is missing, trashed or its state is not explicit")
        if not _raw(meta.get("mimeType")):
            raise DriveWriteError("target is not a raw file")
        if meta.get("name") != want_name:
            raise DriveWriteError("target name differs from the authorized plan")
        if meta.get("md5Checksum") != want_md5:
            raise DriveWriteError("target changed since the authorized plan (stale write refused)")
        if meta.get("parents") != [want_parent]:
            raise DriveWriteError("target is not in the folder the plan expects")
        return meta, want_parent, want_name

    def _check_destination(self, parent_id: str, name: str) -> str:
        final = _name(name)
        meta = self.metadata(parent_id, DEST_FIELDS)
        caps = meta.get("capabilities")
        if (meta.get("id") != parent_id or meta.get("mimeType") != pd.FOLDER_MIME or meta.get("trashed") is not False
                or not isinstance(caps, dict) or caps.get("canAddChildren") is not True or caps.get("canListChildren") is not True):
            raise DriveWriteError("destination is not a usable, non-trashed folder")
        if final in self._names(parent_id):
            raise DriveWriteError("an entry with that name already exists in the target folder")
        return final

    def _verify(self, file_id: str, *, name: str, parent: str, kind: str, data: bytes | None = None) -> None:
        """Independent post-write read: identity, name, type, parent, state, and for bytes an actual download."""
        try:
            meta = self.metadata(file_id)
            parents, mime = meta.get("parents"), meta.get("mimeType")
            good = meta.get("id") == file_id and meta.get("name") == name and parents == [parent]
            if kind == "folder":
                good = good and mime == pd.FOLDER_MIME and meta.get("trashed") is False
            elif kind == "trashed":
                good = good and meta.get("trashed") is True and _raw(mime)
            else:
                good = good and meta.get("trashed") is False and _raw(mime)
            if good and data is not None:
                good = meta.get("md5Checksum") == md5_bytes(data) and str(meta.get("size")) == str(len(data))
                with tempfile.TemporaryDirectory() as scratch:
                    out = Path(scratch) / "readback"
                    self.download(file_id, out)
                    good = good and sha256_bytes(out.read_bytes()) == sha256_bytes(data)
        except (DriveWriteError, OSError):
            good = False
        if not good:
            self._halted = True
            raise DriveWriteUncertain("post-write verification failed; stop and reconcile")

    # ----------------------------------------------------------------- writes

    def update(self, file_id: str, src: Path) -> None:
        self._guard()
        self.update_bytes(file_id, self._read_local(src))

    def update_bytes(self, file_id: str, data: bytes) -> None:
        """Use the same immutable bytes the executor fingerprinted, not a reopened path."""
        self._guard()
        _, parent, name = self._check_current(_id(file_id))
        self._expected.pop(file_id)  # consumed: another write needs a new authorized observation
        q = urllib.parse.urlencode({"supportsAllDrives": "true", "fields": META_FIELDS})
        self._mutate("PATCH", f"{UPLOAD_API}/{file_id}?uploadType=media&{q}", {"Content-Type": "application/octet-stream"}, data)
        self._verify(file_id, name=name, parent=parent, kind="file", data=data)

    def upload(self, src: Path, parent_id: str, name: str | None = None) -> str:
        self._guard()
        return self.upload_bytes(self._read_local(src), parent_id, src.name if name is None else name)

    def upload_bytes(self, data: bytes, parent_id: str, name: str) -> str:
        """Upload the exact immutable bytes verified by the executor."""
        self._guard()
        final = self._check_destination(_id(parent_id), name)
        mime = mimetypes.guess_type(final)[0] or "application/octet-stream"
        boundary = uuid.uuid4().hex
        meta = json.dumps({"name": final, "parents": [parent_id]}).encode("utf-8")
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + meta
                + f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode() + data + f"\r\n--{boundary}--".encode())
        q = urllib.parse.urlencode({"supportsAllDrives": "true", "fields": META_FIELDS})
        made = self._mutate("POST", f"{UPLOAD_API}?uploadType=multipart&{q}",
                            {"Content-Type": f"multipart/related; boundary={boundary}"}, body)
        new_id = made.get("id")
        if not isinstance(new_id, str) or not re.fullmatch(ID, new_id):
            self._halted = True
            raise DriveWriteUncertain("Drive returned no usable identity; stop and reconcile")
        self._verify(new_id, name=final, parent=parent_id, kind="file", data=data)
        return new_id

    def mkdir(self, name: str, parent_id: str) -> str:
        self._guard()
        final = self._check_destination(_id(parent_id), name)
        q = urllib.parse.urlencode({"supportsAllDrives": "true", "fields": META_FIELDS})
        made = self._mutate("POST", f"{dr.API}?{q}", {"Content-Type": "application/json; charset=UTF-8"},
                            json.dumps({"name": final, "mimeType": pd.FOLDER_MIME, "parents": [parent_id]}).encode("utf-8"))
        new_id = made.get("id")
        if not isinstance(new_id, str) or not re.fullmatch(ID, new_id):
            self._halted = True
            raise DriveWriteUncertain("Drive returned no usable identity; stop and reconcile")
        self._verify(new_id, name=final, parent=parent_id, kind="folder")
        return new_id

    def trash(self, file_id: str) -> None:
        self._guard()
        _, parent, name = self._check_current(_id(file_id))
        self._expected.pop(file_id)
        q = urllib.parse.urlencode({"supportsAllDrives": "true", "fields": META_FIELDS})
        self._mutate("PATCH", f"{dr.API}/{file_id}?{q}", {"Content-Type": "application/json; charset=UTF-8"},
                     json.dumps({"trashed": True}).encode("utf-8"))
        self._verify(file_id, name=name, parent=parent, kind="trashed")
