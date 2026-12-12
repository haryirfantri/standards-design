"""Read-only Drive drift check without the signed-in `gdrive` CLI (issue #124, prototype).

A non-mutating `DriveBackend` that reads Drive through the REST API with a short-lived access
token taken from an environment variable, and a dry-run entry point that reuses
`publish_drive.build_plan` unchanged. It exists to show that the dry-run/drift half of the publish
contract can run on any runner; it cannot publish.

Guarantees, each covered by a test:
  * only HTTPS GET requests to `www.googleapis.com/drive/v3/files` are built;
  * `update`, `upload`, `mkdir` and `trash` raise and send nothing;
  * the token is read from the named variable, never printed, and never put in a URL;
  * nothing is written outside the scratch directory and the optional `--plan-json` file.

Exit codes: 0 no drift, 2 drift, 4 no token, 5 root not verified, 6 raw read of Library-Index.md not verified,
7 incomplete or malformed listing, 8 portable plan refused; anything else is a failure. Drift is only reported after the access checks pass.

Usage:
    DRIVE_ACCESS_TOKEN=... python3 tools/drive_readonly.py --fail-on-drift [--plan-json plan.json]
The token must be a `drive.readonly` token for a principal that can read the mirror folder. This
tool does not obtain it; how a token is issued is the open decision in tools/drive-publication/.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import portable_drive_plan as portable
import publish_drive as pd

API = "https://www.googleapis.com/drive/v3/files"
FIELDS = "nextPageToken,incompleteSearch,files(id,name,mimeType,size,md5Checksum,sha256Checksum,modifiedTime)"
ROOT_FIELDS = "id,name,mimeType,trashed,capabilities/canListChildren"
MAX_PAGES = 1000
PROBE_FILE = "Library-Index.md"
EXIT_ROOT, EXIT_RAW, EXIT_INCOMPLETE = 5, 6, 7
Opener = Callable[[urllib.request.Request], Any]


class AccessCheckError(RuntimeError):
    """The token cannot be shown to read the intended mirror; this is never a drift verdict."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code


def _default_opener(req: urllib.request.Request) -> Any:
    return urllib.request.urlopen(req, timeout=60)


class ReadOnlyRestBackend(pd.DriveBackend):
    def __init__(self, token: str, opener: Opener | None = None) -> None:
        if not token or any(c.isspace() for c in token):
            raise ValueError("a non-empty access token without whitespace is required")
        self._token = token
        self._open = opener or _default_opener

    def _get(self, url: str) -> Any:
        if not url.startswith(API):
            raise ValueError("refusing a URL outside the Drive files endpoint")
        req = urllib.request.Request(url, method="GET", headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"})
        return self._open(req)

    def root_info(self, folder_id: str) -> dict:
        q = {"fields": ROOT_FIELDS, "supportsAllDrives": "true"}
        with self._get(f"{API}/{urllib.parse.quote(folder_id, safe='')}?{urllib.parse.urlencode(q)}") as r:
            data = json.loads(r.read().decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def list(self, folder_id: str) -> list[dict]:
        out: list[dict] = []
        page: str | None = None
        seen: set[str] = set()
        while True:
            q = {"q": f"'{folder_id}' in parents and trashed = false", "fields": FIELDS, "pageSize": "1000",
                 "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
            if page:
                q["pageToken"] = page
            with self._get(f"{API}?{urllib.parse.urlencode(q)}") as r:
                data = json.loads(r.read().decode("utf-8"))
            if data.get("incompleteSearch"):
                raise AccessCheckError(EXIT_INCOMPLETE, "Drive reported an incomplete listing")
            rows = data.get("files", [])
            if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
                raise AccessCheckError(EXIT_INCOMPLETE, "Drive returned a malformed listing")
            out += rows
            page = data.get("nextPageToken")
            if not page:
                return out
            if not isinstance(page, str) or page in seen or len(seen) >= MAX_PAGES:
                raise AccessCheckError(EXIT_INCOMPLETE, "Drive pagination did not terminate cleanly")
            seen.add(page)

    def download(self, file_id: str, out: Path) -> None:
        with self._get(f"{API}/{urllib.parse.quote(file_id, safe='')}?alt=media&supportsAllDrives=true") as r:
            out.write_bytes(r.read())

    def update(self, file_id: str, src: Path) -> None:
        raise PermissionError("read-only backend: update is not allowed")

    def upload(self, src: Path, parent_id: str, name: str | None = None) -> str:
        raise PermissionError("read-only backend: upload is not allowed")

    def mkdir(self, name: str, parent_id: str) -> str:
        raise PermissionError("read-only backend: mkdir is not allowed")

    def trash(self, file_id: str) -> None:
        raise PermissionError("read-only backend: trash is not allowed")


def verify_access(be: ReadOnlyRestBackend, root_id: str) -> None:
    """Fail closed unless the configured root is a readable folder and a known file reads as raw bytes."""
    try:
        info = be.root_info(root_id)
    except Exception as exc:  # noqa: BLE001
        raise AccessCheckError(EXIT_ROOT, f"root metadata request failed ({type(exc).__name__})") from None
    if info.get("id") != root_id or info.get("mimeType") != pd.FOLDER_MIME or info.get("trashed") or not (info.get("capabilities") or {}).get("canListChildren"):
        raise AccessCheckError(EXIT_ROOT, "the configured root is missing, not a folder, trashed or not listable")
    probe = next((i for i in be.list(root_id) if i.get("name") == PROBE_FILE and i.get("mimeType") != pd.FOLDER_MIME), None)
    if probe is None:
        raise AccessCheckError(EXIT_RAW, f"expected file {PROBE_FILE} is not visible in the root")
    with tempfile.TemporaryDirectory() as scratch:
        out = Path(scratch) / "probe"
        try:
            be.download(probe["id"], out)
        except Exception as exc:  # noqa: BLE001
            raise AccessCheckError(EXIT_RAW, f"raw read of {PROBE_FILE} failed ({type(exc).__name__})") from None
        data = out.read_bytes()
    if not data or ("size" in probe and str(len(data)) != str(probe["size"])):
        raise AccessCheckError(EXIT_RAW, f"raw read of {PROBE_FILE} is empty or does not match its reported size")


def main(argv: list[str] | None = None, opener: Opener | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--drive-root-id", default=pd.DEFAULT_DRIVE_ROOT_ID)
    ap.add_argument("--token-env", default="DRIVE_ACCESS_TOKEN", help="name of the variable holding the short-lived token")
    exports = ap.add_mutually_exclusive_group()
    exports.add_argument("--plan-json", type=Path)
    exports.add_argument("--portable-plan", type=Path, help="Write exact-source read-only plan outside the repository")
    ap.add_argument("--fail-on-drift", action="store_true")
    a = ap.parse_args(argv)
    token = os.environ.get(a.token_env, "")
    if not token:
        print(f"drive_readonly: {a.token_env} is not set; nothing was contacted", file=sys.stderr)
        return 4
    be = ReadOnlyRestBackend(token, opener)
    try:
        if a.portable_plan:
            # Local preconditions first: nothing is read from Drive for an unusable request.
            if a.drive_root_id != pd.DEFAULT_DRIVE_ROOT_ID:
                raise portable.PortablePlanError("portable plan requires the configured mirror")
            portable.check_output(a.portable_plan, pd.LIB)
        verify_access(be, a.drive_root_id)
        if a.portable_plan:
            envelope = portable.export_plan(be, a.drive_root_id, pd.LIB, lambda: verify_access(be, a.drive_root_id))
            portable.write_plan(a.portable_plan, pd.LIB, envelope)
            kinds: dict[str, int] = {}
            for act in envelope["actions"]:
                kinds[act["kind"]] = kinds.get(act["kind"], 0) + 1
            by_kind = ", ".join(f"{k} {n}" for k, n in sorted(kinds.items())) or "none"
            print(f"Portable plan: {len(envelope['actions'])} actions ({by_kind}); digest {envelope['plan_sha256']}")
            return 2 if a.fail_on_drift and envelope["actions"] else 0
        with tempfile.TemporaryDirectory() as scratch:
            plan = pd.build_plan(be, a.drive_root_id, pd.LIB, "versioned", Path(scratch), verify_bytes=False, seed_dir=None, retire_drafts=False)
    except portable.PortablePlanError as exc:
        print(f"Portable plan refused: {exc}", file=sys.stderr)
        return 8
    except AccessCheckError as exc:
        print(f"drive_readonly: access check failed (exit {exc.code}): {exc}", file=sys.stderr)
        return exc.code
    print(f"=== Drive drift check (read-only) === planned actions: {len(plan.actions)}")
    for act in plan.actions:
        print(f"  [{act.kind:13s}] {act.target} - {act.detail}")
    if a.plan_json:
        a.plan_json.write_text(json.dumps([x.__dict__ for x in plan.actions], indent=2), encoding="utf-8")
    return 2 if a.fail_on_drift and plan.actions else 0


if __name__ == "__main__":
    sys.exit(main())
