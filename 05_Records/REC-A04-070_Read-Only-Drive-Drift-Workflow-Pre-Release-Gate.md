# REC-A04-070 — Read-Only Drive Drift Workflow Pre-Release Gate

| Field | Value |
| :--- | :--- |
| **Code** | `REC-A04-070` |
| **Record Type** | Pre-Release Gate |
| **Date** | `2026-12-12` |
| **Status** | `Open` |
| **Owner** | Hary Irfantri |
| **Approver** | Hary Irfantri |
| **Related Standards** | `A01 (v3.0.0)`, `A04 (v1.3.0)`, `G01 (v4.1.0)`, `H01 (v2.0.0)`, `H02 (v2.0.0)`, `Library-Index.md (v2.5.25)` |
| **Expiry Date** | `None` |

## 1. Review Scope & Trigger

This Governance Record (`REC-`) documents the Pre-Release Gate (`A04 (v1.3.0) §5.1.2`, `§5.1.5`) for the items below, released together with `Library-Index.md (v2.5.25)`:

| Item | Change | Version Gated |
| :--- | :--- | :--- |
| `drive-drift.yml` | New manual, main-only, read-only `Drive drift (read-only)` workflow that obtains a short-lived `drive.readonly` token through Workload Identity Federation and runs the existing `tools/drive_readonly.py` prototype | Candidate on `claude/project-thread-5fe83f` |
| `tools/drive-publication/README.md` | Section 10 documents the pilot, how to read its exit codes and how to stop access | Candidate |
| `tools/portable_drive_plan.py` and `--portable-plan` in `tools/drive_readonly.py` | Read-only exact-source portable plan export (issue #167). No apply, write backend or receipt | Candidate |
| `tools/tests/test_drive_readonly.py` | Workflow regression tests replace the blanket no-workflow guard | Candidate |

**Trigger.** Issue #167. The Owner directed "Proceed with the next step under #167" after reporting that the Google-side Workload Identity Federation (WIF) setup, including the narrowed provider attribute condition, is complete. This is not merge authorization and not publication authorization.

**Decision recorded (read-only automation).** A GitHub Actions workflow may authenticate to Google Cloud by keyless WIF, impersonating a Viewer-only service account with the `drive.readonly` scope, only to read the Drive mirror for a drift check. `REC-A04-037` covers agent GitHub identities and agent sign-ins, not third-party automation credentials, and is unchanged: there is still no permanent credential, no agent identity and no change to merge authority. This decision supersedes only the part of #140 (closed not planned) and `REC-A04-060` that held that no workflow may call the read-only prototype. It does not supersede the production publication hold, the signed-in CLI as the sole write path, or any Drive permission or mirror content.

**Owner-reported, not independently verified:** project, pool, provider and service account configuration; the Viewer share; the provider condition limiting access to this repository's `main` ref, this workflow and manual dispatch. Authentication is unverified until the first run.

## 2. Method

* **Automated check:** `python3 tools/library_checks.py --report-dir check-report` and `python3 -m unittest discover -s tools/tests -v`.
* **Additional measurements:** Review of workflow security, permissions and action provenance; static workflow assertions in `tools/tests/test_drive_readonly.py`. No live WIF exchange has been run.

## 3. Automated Library Check Evidence (`A04 (v1.3.0) §5.1.6`–`§5.1.7`)

| Check | Cites | Result | Measured Scope |
| :--- | :--- | :--- | :--- |
| `register-sync` | `A01 (header metadata)`, `A02-C3`, `A02-C5`, `A02-C9` | Pass | 28 standard headers compared; 147 registered paths resolved |
| `readme-sync` | `A01 §5.8.1` | Pass | README.md checked against Library-Index.md (v2.5.25) |
| `pin-sync` | `A01 §5.5.3`, `A01 §5.7.4`, `A02 §5.7.2` | Pass | 47 active AST-/TPL- pins verified against governing standards and Section 7 |
| `pub-manifest` | `A01-C10`, `A01 §5.7.5` | Pass | 5 publications checked (90 source standard references verified) |
| `revision-history` | `A01 §5.2`, `A01 §5.5.5` | Pass | 29 documents verified (header Version == newest Revision History row) |
| `review-due` | `A01 §5.6.5`, `A04 §5.1.3`, `A04 §5.4.9` | Pass | 28 standard review dates (0 due within 30d) and 67 governance records checked |
| `palette` | `B02-C1`, `B02-C2`, `D01-C2` | Pass | 61 files scanned, 1042 hex values against 73 palette entries |
| `token-parity` | `D01-C2`, `D01-C3`, `B02-C1` | Pass | 265 tokens (136 colour, 3 themes) compared with B02; embedded copies compared with master |
| `token-css` | `D01-C3`, `D03-C1` | Pass | AST-D01-02 & PUB-01 drift-free; AST-D03-01 hex-free; 94 --is-* references resolved across 2 files |
| `contrast` | `B02-C5`, `B02-C6`, `D01-C2`, `D04-C1`, `D04-C2` | Pass | 109 required pairings, 7 informative, 12 quoted ratios verified |
| `links` | `A02-C5`, `A02-C7`, `E01-C3` | Pass | 185 relative references resolved |
| `pdf-preflight` | `E03-C1`, `E03-C3`, `E03-C4`, `E01-C4` | Pass | structural preflight only; not a certified PDF/X validation |
| `press-export` | `E01-C3`, `E03-C1`, `E03-C3`, `E03-C4` | Pass | — |
| `html-master` | `E01-C5`, `E04-C4`, `D04-C3` | Pass | 0 HTML templates measured; 0 pinned to a profile version and enforced |
| `dependencies` | `B03-C2`, `A02-C10`, `E03-C4` | Pass | 20 checksummed files compared |

## 4. Section 6 Manual / Targeted Verification

| Item | Check ID | Status | Measured Evidence |
| :--- | :--- | :--- | :--- |
| Workflow trigger and permissions | H02 | Checked | `workflow_dispatch` only; job guarded by `github.ref == 'refs/heads/main'`; top-level `permissions: {}`; job has only `contents: read` and `id-token: write`; no `secrets.*`, no artifact upload, no write scope. |
| Action provenance | H02 §5.6 | Checked | `actions/checkout` and `actions/setup-python` use the SHA pins already in other workflows. `google-github-actions/auth` is pinned to `7c6bc770dae815cd3e89ee6cdf493a5fab2cc093`, which `git ls-remote` shows as the `v3` and `v3.0.0` tag target. |
| Credential and output hygiene | H02 | Checked | Token is passed only through the step environment, not written to a credentials file or the environment of other steps (`create_credentials_file: false`, `export_environment_variables: false`); the probe's log is deleted and only the exit status and the source commit reach the step summary. |
| Access verification | #167 review | Checked | Before planning, the prototype reads the configured root's metadata (exact ID, folder type, not trashed, `canListChildren`), reads `Library-Index.md` as raw bytes and compares its size, and fails closed on `incompleteSearch`. Distinct exits 5, 6 and 7; regression tests cover denied root, empty or inaccessible result, incomplete listing and a successful probe. |
| Portable plan export | #167 | Checked | Exact current-`main` Git blobs and clean tree are required; the planner runs on a frozen observation of the mirror with SHA-256 cross-check of every action; unsafe, duplicate, unknown or inconsistent inputs and listings that change during capture are refused (exit 8). Tests use real temporary Git repositories with a local canonical remote. A real source snapshot at `6ea3f50` produced 177 files. No live portable plan has been generated, so no plan digest exists yet. The export is read-only, is not an atomic snapshot and is not authorization to publish. |
| Live portable run (digest and counts only) | #167 | Checked | [Run 48985888218](https://github.com/Irvantri-Standards/standards-design/actions/runs/48985888218), main 00e527803307d7a1b89fdc8774254438b4e3347a, success: 52 actions (UPLOAD 32, UPDATE 20), digest 7717ee5ba210741c46fb0346119f1ac6526f9d7163a4e81b4ff87e3f4da3e3b6. Discarded plan; observation only. |
| Archive-aware duplicate-name policy | #167 | Checked | Owner-directed after run 48984959338 was refused (`duplicate name or missing file identity`). Duplicate names stay refused in the root and active tree; the archive, including subfolders, is inventoried with identity, type, size, checksums and collision state bound into the snapshot digest, and is never modified. Refusal reasons name root, active folder or archive. Regression tests cover distinct reasons, ordering, digest binding, subfolders and bounds. The live rerun succeeded in 48985888218. |
| Offline private-plan review | #167 | Checked | `tools/portable_plan_review.py` validates a private portable plan (schema, digest, kinds, active-mirror paths, archive-before-change requirement), can check source bytes against Git blobs and current main, and prints a paths-and-hashes Markdown report. Offline, read-only, no Drive access. Unit tests cover tampering, malformed shapes, blob mismatch and stale commit. The report is not an authorization. |
| Public-safe plan report in the workflow | #167 | Checked | Owner chose a public-safe plan in the repository record. The `plan_report` input (default false, needs `portable_plan`) appends the reviewer's paths-and-hashes report to the job summary and fails with a fixed message otherwise; Drive IDs, tokens and contents are never printed. Executable step tests cover opt-in, summary-only output and fixed refusal. Live run 48987359863 at 1dc15f5c78eb5001eb7320da993932a1c6d6c8ab succeeded; report remained in job summary, not retrieved in issue record. |
| Guarded write backend (inert) | #167 | Checked | `tools/drive_rest_write.py` is imported only by the inert executor; no workflow or command runs it (enforced by tests). Fake-Drive tests cover fixed request shapes, explicit target identity (ID, name, parent, type, state, MD5), consumed expectations, destination validation, duplicate-name refusal, trash-only removal, independent post-write reads with byte download, halt on unproven writes and error hygiene. Root containment, archive protection and single-writer exclusion are executor duties. No Drive write has been made and no write credential exists. |
| Digest-bound executor (inert) | #167 | Checked | `tools/portable_apply.py` is not imported by any workflow, command or module (enforced by a test). Tests on a real temporary Git repository and a fake Drive cover digest mismatch, drift and moved main writing nothing, no archive-folder creation, archive-before-change ordering with verified copies, in-place update preserving identity, trash-only removal, a concurrent writer changing outgoing bytes, an unproven write halting the run, writer lock held across all writes, results free of Drive identities, and a zero-drift verification pass. No Drive write has been made and no authorization or credential exists. The receipt candidate is below. |
| Executor hardening and receipt | #167 | Pending | Candidate adds live ancestry and exact-byte checks, distinct archive/active outcomes, a public-safe receipt with private identity evidence, and final identity/archive inventory checks. Pinned `make check` passes; independent review and sandbox validation remain; no activation. |
| Verdict interpretation | A04 | Checked | Exit 0 means the prototype found no drift, not exact-byte equality, and checksum-less size-matching files can be skipped. Exit 2 means drift after a successful read. Any other exit means the probe failed and is not a drift verdict. Authentication success is not proof of synchronization. |
| First run | #167 | Checked | [Run 48980641205](https://github.com/Irvantri-Standards/standards-design/actions/runs/48980641205), manual dispatch from `main`, commit `6ea3f50c7c826089153cb54ccc830cc45e48a7e5`, attempt 1, 2026-12-12, success. Auth and probe steps succeeded; job log confirms `Read-only probe succeeded; drift detected.` (exit 2). This proves read access, not synchronization. See issue #167 comment 7652549002. |

## 5. Non-Conformity Register (`A04 (v1.3.0) §5.2.2`)

None.

## 6. Closure Verification (`A04 (v1.3.0) §5.2.3`, `§5.1.7`)

* **Gate Verdict:** `Pending`.
* **Automated Check:** `python3 tools/library_checks.py` passed with zero failing findings. The continuous integration (`CI`) `library-checks` run [`48991260221`](https://github.com/Irvantri-Standards/standards-design/actions/runs/48991260221) on commit `32655aa` completed with `success` (`A04 §5.1.7`).
* **Approver Sign-Off:** Merging the release pull request records Approver sign-off (`A01 §5.9.2`).
* **Approver:** Hary Irfantri
