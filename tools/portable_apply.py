"""Digest-bound executor for an authorized portable plan (issue #167). Inert: nothing imports or runs it.

`apply_authorized` is a library function. No workflow or command line calls it, so merging it enables no Drive write.
It takes an injected backend (the guarded `WriteRestBackend` in production, a fake in tests), an exclusive-writer lock
and an `Authorization` that names the exact source commit, plan digest and target snapshot digest the Owner approved.

Order of operations, each covered by a test:
  1. the authorization must be well formed and the writer lock must be held for the whole run;
  2. a fresh capture of canonical main and live Drive must reproduce the authorized digests exactly, otherwise nothing is written;
  3. the whole plan is resolved to concrete steps before the first write (identities, parents, archive folder, archive names);
  4. folders are created first; then for every UPDATE or REMOVE that requires an archive copy, the live outgoing bytes are
     checked against the plan's SHA-256, copied into the existing `99_Archive/` with a collision-safe name and verified,
     and only then is the active file updated in place (identity preserved) or moved to Drive trash;
  5. the first refusal or unproven write stops the run; nothing is retried and the result records what happened;
  6. after a complete run a fresh capture must show zero remaining actions, otherwise the result is not `verified`.

The result is the raw material for a publication receipt (a separate change); it carries repository paths, kinds and
hashes, never Drive IDs, tokens or Drive error text. An authorization is the Owner's act and is never created here.
"""
from __future__ import annotations

import re
import tempfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import drive_readonly as dr
import drive_rest_write as dw
import portable_drive_plan as pp
import publish_drive as pd

HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")


class ApplyError(RuntimeError):
    """A refusal before any write. Messages are fixed text."""


@dataclass(frozen=True)
class Authorization:
    """What the Repository Owner approved: one source commit, one plan digest and one target snapshot digest."""

    source_commit: str
    plan_sha256: str
    target_snapshot_sha256: str
    reference: str  # where the quoted Owner Authorization can be read (issue or PR comment URL)

    def validate(self) -> None:
        if not HEX40.fullmatch(self.source_commit) or not HEX64.fullmatch(self.plan_sha256) or not HEX64.fullmatch(self.target_snapshot_sha256):
            raise ApplyError("authorization digests are malformed")
        if not self.reference.startswith("https://github.com/Irvantri-Standards/standards-design/"):
            raise ApplyError("authorization must reference a quoted Owner Authorization in this repository")


@dataclass
class Outcome:
    kind: str
    path: str
    status: str  # applied, failed, not-attempted
    archived_as: str | None = None
    reason: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    archive_status: str = "not-required"
    archive_sha256: str | None = None
    active_status: str = "not-attempted"


@dataclass
class ApplyResult:
    plan_sha256: str
    source_commit: str
    outcomes: list[Outcome] = field(default_factory=list)
    halted: bool = False
    remaining_actions: int | None = None
    target_snapshot_sha256: str = ""
    authorization_reference: str = ""
    archive_date: str = ""
    final_snapshot_sha256: str | None = None
    final_source_commit: str | None = None
    identities_verified: bool = False
    archive_inventory_verified: bool = False
    appended_bytes_verified: bool = False
    verification: str = "not-attempted"
    # Restricted: never serialize the entire dataclass to a public destination.
    private_evidence: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def complete(self) -> bool:
        return all(o.status == "applied" for o in self.outcomes)

    @property
    def verified(self) -> bool:
        return self.complete and not self.halted and self.remaining_actions == 0 and self.verification == "verified"


@dataclass
class _Step:
    action: dict[str, Any]
    kind: str
    path: str
    file_id: str | None = None
    parent: str = ""
    archive_name: str | None = None


def _parent(rel: str) -> str:
    p = Path(rel).parent.as_posix()
    return "" if p == "." else p


def _resolve(cap: pp.Capture, today: str) -> tuple[list[_Step], str | None]:
    """Turn the authorized plan into concrete steps, refusing anything unresolved before the first write."""
    frozen, steps = cap.frozen, []
    archive_id = frozen.dirs.get("99_Archive")
    taken = {row["name"] for row in frozen.pages.get(archive_id or "", [])}
    actions = cap.envelope["actions"]
    needs_archive = any(a["archive"]["required"] for a in actions)
    if needs_archive and not archive_id:
        raise ApplyError("the archive folder does not exist; refusing to create it during apply")
    new_dirs = {a["path"] for a in actions if a["kind"] == "MKDIR"}
    for a in actions:
        step = _Step(a, a["kind"], a["path"], parent=_parent(a["path"]))
        if a["kind"] in ("UPLOAD", "MKDIR") and step.parent and step.parent not in frozen.dirs and step.parent not in new_dirs:
            raise ApplyError("an action's parent folder is unresolved")
        if a["kind"] in ("UPDATE", "REMOVE"):
            entry = frozen.files.get(a["path"])
            if not entry or entry["sha256"] != a["before"]["sha256"]:
                raise ApplyError("an action's target is unresolved or changed")
            step.file_id = entry["id"]
            if a["archive"]["required"]:
                step.archive_name = pd.archive_name_for(a["path"], frozen.bytes_by_id[entry["id"]], taken, today)
        steps.append(step)
    # Folders first, shallow before deep; then the rest in plan order.
    steps.sort(key=lambda s: (s.kind != "MKDIR", s.path.count("/") if s.kind == "MKDIR" else 0))
    return steps, archive_id


def _folder(be: dw.WriteRestBackend, dirs: dict[str, str], path: str) -> None:
    """Re-prove the entire expected relative ancestry, including sibling uniqueness."""
    parts = path.split("/") if path else []
    current = ""
    for part in ["", *parts]:
        parent = current
        if part:
            current = f"{current}/{part}" if current else part
        fid = dirs.get(current)
        if not fid:
            raise ApplyError("destination ancestry is unresolved")
        meta = be.metadata(fid)
        if meta.get("id") != fid or meta.get("mimeType") != pd.FOLDER_MIME or meta.get("trashed") is not False:
            raise ApplyError("destination folder identity or state changed")
        if part:
            if meta.get("name") != part or meta.get("parents") != [dirs[parent]]:
                raise ApplyError("destination ancestry changed")
            _unique_child(be, dirs[parent], part, fid)


def _unique_child(be: dw.WriteRestBackend, parent: str, name: str, fid: str) -> None:
    rows = be.list(parent)
    if any(not isinstance(r.get("name"), str) or not r.get("id") or not r.get("mimeType") for r in rows):
        raise ApplyError("live folder listing is malformed")
    matches = [r for r in rows if r["name"] == name]
    if len(matches) != 1 or matches[0]["id"] != fid:
        raise ApplyError("live path is no longer unique at its expected identity")


def _download_bytes(be: dw.WriteRestBackend, fid: str) -> bytes:
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "raw"
        be.download(fid, path)
        return path.read_bytes()


def _current(be: dw.WriteRestBackend, step: _Step, dirs: dict[str, str]) -> bytes:
    assert step.file_id is not None
    _folder(be, dirs, step.parent)
    name, parent = Path(step.path).name, dirs[step.parent]
    _unique_child(be, parent, name, step.file_id)
    meta = be.metadata(step.file_id)
    if (meta.get("id") != step.file_id or meta.get("name") != name
            or meta.get("parents") != [parent] or meta.get("trashed") is not False
            or not dw._raw(meta.get("mimeType"))):
        raise ApplyError("live file identity or location changed")
    data = _download_bytes(be, step.file_id)
    if pp.fingerprint(data) != step.action["before"]:
        raise ApplyError("live outgoing bytes changed since authorization")
    return data


def _incoming(cap: pp.Capture, step: _Step) -> bytes:
    data = (cap.source_dir / step.path).read_bytes()
    if pp.fingerprint(data) != step.action["after"]:
        raise ApplyError("staged incoming bytes differ from the authorized plan")
    return data


def _final_verify(be: dw.WriteRestBackend, after: pp.Capture, result: ApplyResult) -> None:
    env = after.envelope
    result.final_source_commit = env["source"]["commit"]
    result.final_snapshot_sha256 = env["target"]["snapshot_sha256"]
    result.remaining_actions = len(env["actions"])
    evidence = result.private_evidence
    result.identities_verified = (
        after.frozen.dirs == evidence["expected_dirs"]
        and {p: v["id"] for p, v in after.frozen.files.items()} == evidence["expected_files"]
    )
    previous = {r["id"]: r for r in evidence["archive_before"]}
    current = {r["id"]: r for r in after.frozen.archive_inventory()}
    added = evidence["archive_added"]
    result.archive_inventory_verified = (
        set(current) == set(previous) | set(added)
        and all(current.get(fid) == row for fid, row in previous.items())
        and all(fid in current and current[fid]["name"] == row["name"]
                and current[fid]["parent_id"] == row["parent_id"]
                and current[fid]["path"] == "99_Archive"
                and dw._raw(current[fid]["mimeType"]) for fid, row in added.items())
    )
    result.appended_bytes_verified = result.archive_inventory_verified and all(
        pp.fingerprint(_download_bytes(be, fid)) == row["fingerprint"] for fid, row in added.items()
    )
    if (result.final_source_commit == result.source_commit and result.remaining_actions == 0
            and result.identities_verified and result.archive_inventory_verified and result.appended_bytes_verified):
        result.verification = "verified"
    else:
        result.verification = "unverified"


def apply_authorized(
    backend: dw.WriteRestBackend,
    root_id: str,
    repo_root: Path,
    authorization: Authorization,
    *,
    writer_lock: AbstractContextManager[Any],
    today: str,
    verify_root: Callable[[], None] | None = None,
) -> ApplyResult:
    authorization.validate()
    try:
        if date.fromisoformat(today).isoformat() != today:
            raise ValueError
    except ValueError:
        raise ApplyError("archive date must be an ISO calendar date") from None

    def verify_access() -> None:
        try:
            dr.verify_access(backend, root_id)
            if verify_root is not None:
                verify_root()
        except dr.AccessCheckError:
            raise ApplyError("configured mirror access is not verified") from None

    result: ApplyResult | None = None
    try:
        with writer_lock:
            with pp.capture_plan(backend, root_id, repo_root, verify_access) as cap:
                env = cap.envelope
                if (env["plan_sha256"] != authorization.plan_sha256 or env["source"]["commit"] != authorization.source_commit
                        or env["target"]["snapshot_sha256"] != authorization.target_snapshot_sha256):
                    raise ApplyError("the fresh plan does not match the authorized digests; nothing was written")
                steps, archive_id = _resolve(cap, today)
                result = ApplyResult(
                    env["plan_sha256"], env["source"]["commit"],
                    [Outcome(s.kind, s.path, "not-attempted", before=s.action["before"], after=s.action["after"],
                             archive_status="not-attempted" if s.archive_name else "not-required") for s in steps],
                    target_snapshot_sha256=authorization.target_snapshot_sha256,
                    authorization_reference=authorization.reference, archive_date=today,
                    private_evidence={
                        "root_id": root_id,
                        "initial_dirs": dict(cap.frozen.dirs),
                        "initial_files": {p: v["id"] for p, v in cap.frozen.files.items()},
                        "expected_dirs": dict(cap.frozen.dirs),
                        "expected_files": {p: v["id"] for p, v in cap.frozen.files.items()},
                        "archive_before": cap.frozen.archive_inventory(),
                        "archive_added": {},
                    },
                )
                _execute(backend, cap, steps, archive_id, result, repo_root)
            if result.complete and not result.halted:
                try:
                    with pp.capture_plan(backend, root_id, repo_root, verify_access) as after:
                        _final_verify(backend, after, result)
                except Exception:  # noqa: BLE001 - preserve completed outcomes; no raw failure details
                    result.verification = "unverified"
                    result.halted = True
    except Exception:
        if result is None:
            raise
        result.halted = True
        result.verification = "unverified"
    assert result is not None
    return result


def _execute(backend: dw.WriteRestBackend, cap: pp.Capture, steps: list[_Step], archive_id: str | None,
             result: ApplyResult, repo_root: Path) -> None:
    for step, outcome in zip(steps, result.outcomes, strict=True):
        try:
            if pp.check_main(repo_root) != result.source_commit:
                raise ApplyError("canonical main changed during execution")
            _one(backend, cap, step, outcome, result, archive_id)
            outcome.status = "applied"
        except dw.DriveWriteUncertain:
            outcome.status, outcome.reason, result.halted = "failed", "unproven write; reconcile before any retry", True
            return
        except Exception:  # noqa: BLE001 - conservatively retain sub-operation state on unexpected failures
            if outcome.archive_status == "not-attempted":
                outcome.archive_status = "refused"
            elif outcome.active_status == "not-attempted" and outcome.archive_status != "uncertain":
                outcome.active_status = "refused"
            outcome.status, outcome.reason, result.halted = "failed", "operation stopped; reconcile completed or uncertain effects", True
            return


def _one(be: dw.WriteRestBackend, cap: pp.Capture, step: _Step, outcome: Outcome,
         result: ApplyResult, archive_id: str | None) -> None:
    evidence = result.private_evidence
    dirs: dict[str, str] = evidence["expected_dirs"]
    files: dict[str, str] = evidence["expected_files"]
    name = Path(step.path).name
    _folder(be, dirs, step.parent)
    if step.kind in ("UPDATE", "REMOVE"):
        assert step.file_id is not None
        live = _current(be, step, dirs)
        if step.archive_name:
            assert archive_id is not None
            _folder(be, dirs, "99_Archive")
            outcome.archived_as = step.archive_name
            outcome.archive_sha256 = pp.fingerprint(live)["sha256"]
            outcome.archive_status = "uncertain"
            try:
                archived_id = be.upload_bytes(live, archive_id, step.archive_name)
            except dw.DriveWriteUncertain:
                raise
            except dw.DriveWriteError:
                outcome.archive_status = "refused"
                raise
            evidence["archive_added"][archived_id] = {
                "name": step.archive_name, "parent_id": archive_id, "fingerprint": pp.fingerprint(live),
            }
            outcome.archive_status = "verified"
        # Recheck both ancestry and actual outgoing bytes after the archive write.
        live = _current(be, step, dirs)
        be.expect(step.file_id, dw.md5_bytes(live), dirs[step.parent], name)
    data = _incoming(cap, step) if step.kind in ("UPLOAD", "UPDATE") else None
    outcome.active_status = "uncertain"
    try:
        if step.kind == "MKDIR":
            dirs[step.path] = be.mkdir(name, dirs[step.parent])
        elif step.kind == "UPLOAD":
            assert data is not None
            files[step.path] = be.upload_bytes(data, dirs[step.parent], name)
        elif step.kind == "UPDATE":
            assert step.file_id is not None and data is not None
            be.update_bytes(step.file_id, data)
        elif step.kind == "REMOVE":
            assert step.file_id is not None
            be.trash(step.file_id)
            del files[step.path]
        else:
            raise ApplyError("unsupported action")
    except dw.DriveWriteUncertain:
        raise
    except dw.DriveWriteError:
        outcome.active_status = "refused"
        raise
    outcome.active_status = "verified"


def publication_receipt(result: ApplyResult) -> dict[str, Any]:
    """Public-safe observation receipt. No credentials, Drive IDs or raw error strings."""
    body = {
        "schema_version": "1.0.0",
        "authorization_reference": result.authorization_reference,
        "source_commit": result.source_commit,
        "plan_sha256": result.plan_sha256,
        "target_snapshot_sha256": result.target_snapshot_sha256,
        "archive_date": result.archive_date,
        "outcomes": [asdict(o) for o in result.outcomes],
        "halted": result.halted,
        "remaining_actions": result.remaining_actions,
        "final_source_commit": result.final_source_commit,
        "final_snapshot_sha256": result.final_snapshot_sha256,
        "identities_verified": result.identities_verified,
        "archive_inventory_verified": result.archive_inventory_verified,
        "appended_bytes_verified": result.appended_bytes_verified,
        "verified": result.verified,
        "verification": result.verification,
        "private_evidence_sha256": pp.digest(result.private_evidence),
    }
    return {**body, "receipt_sha256": pp.digest(body)}


def write_private_receipt(path: Path, repo_root: Path, result: ApplyResult) -> None:
    """Exclusive private file; use an authorized directory, never a public artifact."""
    receipt = publication_receipt(result)
    pp.write_plan(path, repo_root, {"receipt": receipt, "private_evidence": result.private_evidence})
