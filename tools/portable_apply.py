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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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


@dataclass
class ApplyResult:
    plan_sha256: str
    source_commit: str
    outcomes: list[Outcome] = field(default_factory=list)
    halted: bool = False
    remaining_actions: int | None = None

    @property
    def complete(self) -> bool:
        return all(o.status == "applied" for o in self.outcomes)

    @property
    def verified(self) -> bool:
        return self.complete and not self.halted and self.remaining_actions == 0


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
    with writer_lock:
        with pp.capture_plan(backend, root_id, repo_root, verify_root) as cap:
            env = cap.envelope
            if (env["plan_sha256"] != authorization.plan_sha256 or env["source"]["commit"] != authorization.source_commit
                    or env["target"]["snapshot_sha256"] != authorization.target_snapshot_sha256):
                raise ApplyError("the fresh plan does not match the authorized digests; nothing was written")
            steps, archive_id = _resolve(cap, today)
            result = ApplyResult(env["plan_sha256"], env["source"]["commit"],
                                 [Outcome(s.kind, s.path, "not-attempted") for s in steps])
            _execute(backend, cap, steps, archive_id, result)
        if result.complete:
            try:
                with pp.capture_plan(backend, root_id, repo_root, verify_root) as after:
                    result.remaining_actions = len(after.envelope["actions"])
            except (pp.PortablePlanError, dw.DriveWriteError):
                result.remaining_actions = None  # unproven: the result stays unverified
    return result


def _execute(backend: dw.WriteRestBackend, cap: pp.Capture, steps: list[_Step], archive_id: str | None, result: ApplyResult) -> None:
    dirs = dict(cap.frozen.dirs)
    for step, outcome in zip(steps, result.outcomes, strict=True):
        try:
            _one(backend, cap, step, outcome, dirs, archive_id)
            outcome.status = "applied"
        except dw.DriveWriteUncertain:
            outcome.status, outcome.reason, result.halted = "failed", "unproven write; reconcile before any retry", True
            return
        except (dw.DriveWriteError, ApplyError, OSError, pp.PortablePlanError):
            outcome.status, outcome.reason = "failed", "refused before the write"
            return


def _one(be: dw.WriteRestBackend, cap: pp.Capture, step: _Step, outcome: Outcome, dirs: dict[str, str], archive_id: str | None) -> None:
    frozen, src = cap.frozen, cap.source_dir
    if step.kind == "MKDIR":
        dirs[step.path] = be.mkdir(Path(step.path).name, dirs[step.parent])
        return
    if step.kind == "UPLOAD":
        be.upload(src / step.path, dirs[step.parent], Path(step.path).name)
        return
    assert step.file_id is not None
    before = step.action["before"]
    if step.archive_name:
        assert archive_id is not None
        with tempfile.TemporaryDirectory() as scratch:
            live = Path(scratch) / "outgoing"
            be.download(step.file_id, live)  # live outgoing bytes, not the earlier capture
            if pp.fingerprint(live.read_bytes()) != before:
                raise ApplyError("outgoing bytes changed since the authorized plan")
            be.upload(live, archive_id, step.archive_name)  # verified by the backend before we continue
        outcome.archived_as = step.archive_name
    md5 = pd.md5_file(frozen.bytes_by_id[step.file_id])
    be.expect(step.file_id, md5, dirs[step.parent], Path(step.path).name)
    if step.kind == "UPDATE":
        be.update(step.file_id, src / step.path)
    else:
        be.trash(step.file_id)
