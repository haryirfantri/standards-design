# Platform-independent Drive publication: research and decision proposal

Issue [#124](https://github.com/Irvantri-Standards/standards-design/issues/124). **Research, a decision proposal and a non-mutating prototype only.** No Google Cloud, GitHub or Drive setting, credential, permission, archive or published file was created or changed, and no publication was run. Implementing any option needs a separate Owner-approved scope.

## 0. Evidence status (read first)

The official documentation hosts needed for this research (`docs.github.com`, `developers.google.com`, `docs.cloud.google.com`) were refused by this session's network policy, so **no claim below was checked against current official documentation**. Everything marked *Unverified* is from general knowledge and must be confirmed from the named official page, or by the sandbox test in section 6, before any decision relies on it. Facts about this repository (the publish contract, the backend interface, the current workflows) were read from the code and are not marked.

## 1. The contract to preserve (from `tools/publish_drive.py`, `A01 §5.9.3`)

| Property | Where it lives today |
| :--- | :--- |
| One-way `main` to Drive; Drive is a read-only mirror plus append-only `99_Archive/` | module docstring; `build_plan` never plans work for `99_Archive/` except snapshots |
| Stable Drive file IDs: existing files are **updated in place**, not replaced | `DriveBackend.update` |
| Archive never deleted; snapshots by `--archive-policy` | `should_archive`, `apply_plan` |
| Dry-run by default; `--apply` explicit; `--dry-run --fail-on-drift` exits 2 | `main` |
| No long-lived Drive credential in GitHub; the Owner's or an agent's existing `gdrive` sign-in is used | docstring, `AGENTS.md §4`, `REC-A04-037` |
| Owner authority over publication | `AGENTS.md §2`, `§4` |

The backend interface is already a seam: `DriveBackend` has six methods (`list`, `download`, `update`, `upload`, `mkdir`, `trash`), so a different credential path needs a new backend, not a new publisher.

## 2. Options

| | Option | Credential lifetime | Verdict |
| :--- | :--- | :--- | :--- |
| A | **Status quo**: signed-in `gdrive` CLI on the Owner's or an agent's machine | The Owner's existing session | Works; ties apply and drift checks to a person or agent with a sign-in |
| B | **GitHub OIDC to Google Workload Identity Federation (WIF) to a service account** | Minutes (OIDC token), then about an hour (Google access token); *Unverified* | Best candidate for a short-lived, no-stored-secret path; blockers in section 4 |
| C | A service-account key or OAuth refresh token stored as a GitHub secret | Long-lived | **Rejected**: contradicts the documented design; a leak is full Drive write |
| D | Self-hosted runner holding a signed-in session | Long-lived session on a host | **Not recommended** for a public repository: a self-hosted runner may execute code from untrusted workflow runs; needs a dedicated, isolated host and a private-only trigger |
| E | **Hybrid**: B with a *read-only* grant for dry-run and drift detection in CI; `--apply` stays with the Owner or an authorized agent using A | Minutes | **Recommended first stage**: removes the platform dependency for detection with no write capability to protect |

## 3. Option B in outline (*Unverified until checked against the official pages*)

1. GitHub issues each job an OIDC token (needs `id-token: write` in that job only) with claims such as `repository`, `ref`, `environment` and `workflow`.
2. A Google WIF pool and provider trust GitHub's issuer; an **attribute condition** admits only `repository == Irvantri-Standards/standards-design`, `ref == refs/heads/main` and, for write, `environment == drive-publish`.
3. The federated principal impersonates one service account (`roles/iam.workloadIdentityUser` on that account only); the access token is requested with the narrowest Drive scope that works.
4. The service account is shared **only** on the mirror folder `17-hTsw-2MIT-SzA6pRgzocpKTy1vwYin`: Viewer for stage 1, Editor only if stage 2 is approved. Domain-wide delegation is not used (it would grant account-wide reach).
5. A GitHub Environment `drive-publish` with the Owner as required reviewer gates any write job, so each apply is an explicit Owner action and shows in the audit trail.

Identity: the service account is a distinct, non-human identity; this changes the `single-identity model` and `Credentials: existing sign-ins` entries of `REC-A04-037`, so adopting it needs a new Owner decision record.

## 4. Feasibility findings and blockers

| # | Finding | Status |
| :--- | :--- | :--- |
| 1 | **Read path is feasible and low-risk.** A Viewer service account with the `drive.readonly` scope can list and download the mirror; the prototype (section 7) implements the dry-run half against exactly that interface | Unverified against a live Drive; unit-tested against a fake |
| 2 | **Scope breadth.** The narrow per-app Drive scope generally covers only files the app created or opened, so updating existing files (needed to keep file IDs) would require the full Drive scope. Exposure is bounded by sharing only one folder, not by the scope | Unverified |
| 3 | **Consumer account quota.** For a personal Google account (no Workspace), files *created* by a service account may count against the service account's own storage, which is typically unusable for consumer Drive. Updating files the Owner already owns would still work, but `99_Archive/` snapshots are new files, so the archive step may fail or leave files owned by the service account | Unverified; the largest feasibility risk; decides whether stage 2 is possible without a Workspace or Shared Drive |
| 4 | **Append-only archive is not enforceable by permission.** An Editor can trash anything in the folder, including `99_Archive/`. Append-only stays a code guarantee (`should_archive`, no trash path for archive) plus Drive version history and Git, not a permission | Follows from the roles model; *Unverified* for the exact roles |
| 5 | **File IDs.** In-place `update` keeps IDs; `trash` plus `upload` would not. The write backend must map `update` to a media update of the same ID and must refuse any delete-then-create path | Contract; testable in the sandbox |
| 6 | **The runner sees the Drive token.** Any code in the job (the checked-out repository, installed packages) can use it during the run; the existing `regenerate.yml` model (trusted driver from `main`, subject checkout) applies, and a write job must run only from `main` after review | Design rule |

## 5. Threat model (stage 2 write path; stage 1 is the same minus write)

| Threat | Control | Residual |
| :--- | :--- | :--- |
| A pull request or branch workflow reaches the credential | WIF attribute condition on `ref == refs/heads/main` and environment; `pull_request` never triggers the job; workflow file is an R2 path under `CODEOWNERS` | A merged malicious workflow change; Owner review is the control |
| Stolen OIDC or Google token | Lifetimes of minutes to an hour; scope limited to one shared folder | A token is usable inside its lifetime |
| Over-broad service account | One account, one folder, no domain-wide delegation, no keys created | Full Drive scope inside that folder |
| Wrong or surprise publication | Dry-run plan produced first and uploaded as an artifact; apply bound to the plan digest; Environment approval by the Owner | Owner approving without reading the plan |
| Archive tampering or deletion | Code never trashes in `99_Archive/`; Drive version history; Git history; periodic `--fail-on-drift` | A compromised Editor could still delete (finding 4) |
| Credential persistence | No stored secret; no keys; WIF provider and service account can be disabled in one step | None stored |
| Supply chain in the job | Pinned actions by SHA, hashed Python lockfiles (`H01 §5.4.2`) | As today |

## 6. Cost and effort

| Item | Estimate |
| :--- | :--- |
| Google Cloud project, WIF, IAM, Drive API | No charge at this volume (*Unverified*; confirm current pricing). Needs a billing-enabled project only if an API used requires it |
| GitHub Actions minutes | A dry run is a few minutes per run on a hosted runner; negligible for this repository |
| Owner time | One-time setup (project, pool, provider, service account, folder share, Environment) and a review per apply |
| Engineering | Stage 1: about the size of the prototype plus a workflow and a record. Stage 2: a write backend, a sandbox test and a decision record |
| Ongoing | Key-free, so no rotation; provider and condition reviews with the registry cadence |

## 7. Rollback and failure handling

* **Disable access:** remove the service account's share on the folder (Drive), disable the WIF provider or delete the service account (Google), or delete the `drive-publish` Environment (GitHub). Each is independent and takes effect immediately for new tokens.
* **Bad publication:** Drive version history for in-place updates (*Unverified* retention), `99_Archive/` snapshots for versioned changes, and Git plus the `register-vX.Y.Z` tags to re-publish a known-good commit.
* **Partial apply:** the plan is recomputed from Drive and Git on every run and in-place updates are idempotent, so a re-run converges; a run that stops mid-way is reported by `--fail-on-drift` on the next dry run.
* **Auth failure:** the job fails before any mutation; nothing falls back to a stored credential.

## 8. Recommendation and decisions needed

**Recommendation: adopt option E in two stages, each its own approved scope.**

1. **Stage 1, read-only drift detection in CI.** Create the Google-side WIF pool, a Viewer service account and a read-only scheduled or dispatched workflow that runs `tools/drive_readonly.py --fail-on-drift`. No write capability exists, so Drive cannot be changed by this path. `--apply` stays as today.
2. **Stage 2, decide after a sandbox test.** In a *separate sandbox folder* (never the mirror), test findings 2, 3 and 5 for a write path: in-place update by ID, creation of an archive snapshot, and the consumer-account quota behavior. Only if they pass, propose a write backend behind the `drive-publish` Environment with Owner approval per apply.

Decisions needed from the Repository Owner (none is made here):

1. Approve stage 1 as a new scope (Google Cloud project, WIF pool and provider, one Viewer service account, one folder share, one workflow)? This changes `REC-A04-037`'s credential statement and needs a new record.
2. Allow the three official-documentation hosts for this session, or confirm the *Unverified* items yourself, so the decision rests on current documentation.
3. Approve a sandbox Drive folder for the stage 2 test, or decide that publication stays with the signed-in session (option A).

## 9. Non-mutating prototype

`tools/drive_readonly.py` (tests: `tools/tests/test_drive_readonly.py`) is a `DriveBackend` that reads Drive through the REST API with a short-lived token from an environment variable, and a dry-run entry point that reuses `publish_drive.build_plan` unchanged. Only `GET` requests are built; `update`, `upload`, `mkdir` and `trash` raise; the token is never printed or put in a URL. No workflow calls it, it holds no credential, and `publish_drive.py` is unchanged. It has not been run against a live Drive because no token exists and none was requested.

## 10. Manual read-only federation pilot (issue #167)

The Owner reports that the Drive API, supporting IAM APIs, dedicated Workload Identity pool and provider, Service Account impersonation and Viewer share are configured. The Owner also reports applying the stricter repository ID, owner ID, main ref, workflow ref and manual-dispatch condition from the #167 WIF checkpoint. These are reported configuration facts, not proof of successful authentication.

The candidate `.github/workflows/drive-drift.yml` runs only on manual dispatch from `main`. It checks out the exact triggering commit with no persistent GitHub credential, uses the existing pinned Python toolchain and a SHA-pinned authentication action, requests a short-lived `drive.readonly` access token, and calls the existing read-only prototype. No new long-lived secret or service account key is required. No production publish job is added. The prior research and prototype history above remain historical; Section 9 describes the original prototype at #139.

Interpret the first run by its exact SHA, workflow run URL and sanitized summary:
- Exit 0: prototype reports no drift (not full exact-byte verification; checksum-less size-matching binaries can be skipped).
- Exit 2: prototype reports drift; successful authentication/read probe, not synchronization success.
- Exit 5, 6 or 7: the token could not be shown to read the intended mirror (root not a listable folder, `Library-Index.md` not readable as raw bytes with the reported size, or an incomplete listing). Drift is only reported after these access checks pass, so an empty or unshared result is never a drift verdict.
- Other exit or authentication error: probe failed, not a drift verdict. If an unexpected exit 2 is possible from argument parsing, distinguish it from the explicit drift exit by checking the command contract during review.

No raw plan, file IDs, tokens or unfiltered diagnostics are published. A successful pilot is not a release gate or permission to publish. Keep the account as Viewer; the signed-in CLI remains the production write path, subject to the existing publication hold. Disable the dedicated provider or remove its impersonation binding/Viewer share to stop future access if needed. Existing GitHub agent sign-ins and merge authority in REC-A04-037 are unchanged. The separate read-only automation decision is recorded in `REC-A04-070`; the older records are not edited in place.

Future changes (including a schedule, a second workflow, write access, or production apply) need separately scoped review. Do not change the provider condition merely to make an untrusted branch run authenticate.

## 11. Portable read-only plan candidate (issue #167)

Use `python3 tools/drive_readonly.py --portable-plan /authorized/private/plan.json --fail-on-drift` from a clean checkout of current canonical main with a short-lived read-only token. This option is separate from legacy `--plan-json`; it never executes mutations. Full plans may reveal restricted paths and content fingerprints; do not commit or upload them to public CI. The destination must be outside the repository, must not exist (checked, together with the configured-root restriction, before any Drive request) and is created exclusively with mode 0600. Exit 8 means the portable plan was refused (unsafe or unverifiable input); exits 5 to 7 are access failures as above, and a repeated or malformed page token counts as exit 7. Only the digest and action count are printed by this path. The manual WIF workflow was not changed by this candidate; section 11.1 records its later extension.

The candidate uses Git blobs, exact current main, SHA-256 of every raw active file, a frozen backend observation, stable Drive identities, archive collision state and the existing planner. It refuses ambiguous inputs and verifies planner actions against exact SHA-256 differences. The root and the known `Library-Index.md` anchor are re-verified immediately before and after the capture, and an empty or index-less frozen mirror is refused. A second metadata listing detects observed changes but is not an atomic snapshot or protection against all concurrent writes. Exclusive creation with mode 0600 and no symlink following protects only the final path component: use an Owner-controlled private directory, because replacement of a parent directory and Windows ACLs are not defended. No write backend, apply approval, or receipt is implemented. Plan digests are integrity references, not authority. A later executor must revalidate source and target, preserve IDs, verify archives before mutation, enforce single-writer/conditional checks and record actual outcomes. No production publication is authorized.

### 11.1 First live run through the manual workflow

`Drive drift (read-only)` has a `portable_plan` input (default `false`, main only). When `true`, the job runs the portable export on the runner with the keyless Viewer-only token, keeps the plan and log in a private temporary directory removed by an exit trap on every outcome, validates the plan with `tools/portable_plan_summary.py`, and records only the source SHA, the action count by kind and the plan digest in the job summary. Failures print fixed messages and never relay log text. The plan file is never uploaded or printed, so it is not recoverable from CI. The digest binds Drive identities and so cannot be recomputed from public data; it is an observation reference, not an authorization, and it does not prove that the mirror matches the source.

### 11.2 Archive-aware duplicate-name policy

The first live runs showed that the production `99_Archive/` holds names that repeat under distinct Drive IDs and a few historical subfolders. The portable export keeps strict rejection of duplicate names, missing identities and non-raw files in the root and the active tree, and now inventories the archive instead of refusing it: every archive entry, including subfolders and their contents, is recorded by path, name and Drive ID (ordered by path, name and ID), repeated names are recorded as collision state with their sorted IDs, and both are bound into the target snapshot digest. Archive content is never downloaded, renamed, consolidated or changed, and a duplicate or missing Drive identity, a non-raw file, or an oversized or too deeply nested archive still refuses the plan. Future archive names keep the planner's existing collision-safe suffixing, which works from the set of existing names. Refusal messages now name the place: `duplicate name in root`, `duplicate name in active folder`, `missing file identity in root`, `missing file identity in active folder` or `missing file identity in archive`.

### 11.3 Recoverable, reviewable private plan

A plan is recoverable only as a private file the Owner keeps; the manual workflow deliberately discards it. `python3 tools/drive_readonly.py --portable-plan` produces that file on an Owner-controlled machine with a short-lived read-only token, and `python3 tools/portable_plan_review.py PLAN_JSON [--verify-source] [--current-main]` then reviews it offline. The reviewer validates the schema, digest, action kinds, repository paths (limited to the active mirror) and fingerprint shapes, and that every update or removal requires its outgoing bytes to be archived first. With `--verify-source` it checks each `after` hash against the Git blob at the plan's source commit in the local repository, and with `--current-main` it asks the canonical remote whether that commit is still main (exit 3 when not). It prints a Markdown report of repository paths and SHA-256 values only, with no Drive IDs, tokens or file contents, so the Owner may post it on the issue as retrievable review evidence. It touches neither Drive nor the network except the optional `ls-remote`. A report is review evidence, not an Owner Authorization and not proof of Drive state, and a later executor must still revalidate source and target before any write.

### 11.4 Public-safe plan report from the workflow

Owner decision: the recoverable plan form is public-safe and lives in the repository and issue record, not in private storage or Drive. With `plan_report` set (it needs `portable_plan`; default `false`), the manual workflow also runs `tools/portable_plan_review.py --verify-source --current-main` on the runner's plan and appends its Markdown report to the job summary: repository paths, action kinds, before/after SHA-256 values, the source commit and the digest. Drive IDs, tokens, file contents and raw diagnostics are never printed; the plan file is still discarded on every outcome. The Owner or agent copies the report to issue #167 as retrievable review evidence. If validation or source verification fails the step prints a fixed message and exits 10. The report lists which mirror files differ by path and hash, which is visible on this public repository, and it is not an Owner Authorization. The target digest binds Drive IDs, so a later apply must re-read Drive, rebuild the plan and refuse to proceed unless the digest equals the one the Owner authorized.

### 11.5 Guarded write backend (inert)

`tools/drive_rest_write.py` is a `DriveBackend` that can write through the Drive REST API, and no workflow, command line or default path runs it; only the equally inert executor of 11.6 imports it, and tests enforce both. It is the transport half only. The receipt is a separate R2 change, and an apply needs an Owner Authorization bound to the exact source commit and plan digest. The Owner would also have to issue a write-capable keyless credential, which is a settings change this repository does not make and no agent requests.

What the transport does: it builds only fixed request shapes (explicit method, path and ID pattern; never DELETE, permissions, copy, emptyTrash, watch or sharing). `update` and `trash` need an expectation registered from the authorized plan with an explicit MD5, parent folder and name, and refuse a target whose ID, explicit non-trashed state, raw type, name, parent or MD5 differs. An expectation is consumed by one operation, so a second write needs a newly registered observation. `upload` and `mkdir` first read the destination folder's metadata (exact ID, folder type, not trashed, can add and list children), check a safe name, and refuse an existing name or a malformed listing. After every mutation an independent metadata read validates ID, name, type, parent and trashed state, and file bytes are downloaded and compared by SHA-256. If a request was sent and its result cannot be proven (lost response, failed read-back), the backend raises `DriveWriteUncertain` and refuses all further writes: state may have changed, so stop and reconcile instead of retrying. Errors carry fixed text and an HTTP status, never a body, ID or path.

What it does not do: root containment, immutable `99_Archive/` exclusion, archive-before-update ordering, single-writer exclusion and plan freshness belong to the executor. Drive has no atomic compare-and-swap, so check-then-write (including list-then-create) narrows the race but cannot close it, and refusing a duplicate name is not idempotency.

### 11.6 Digest-bound executor (inert)

`tools/portable_apply.py` holds `apply_authorized`, a library function that no workflow or command calls, so merging it enables no Drive write. It takes a backend, an exclusive-writer lock held for the whole run, and an `Authorization` naming the exact source commit, plan digest and target snapshot digest the Owner approved, with a reference to the quoted authorization. It captures canonical main and live Drive afresh and refuses unless all three digests reproduce, so a change to main, to Drive or to the plan writes nothing. It resolves every step first (identities, parents, the existing `99_Archive/` folder, collision-safe archive names) and refuses to create the archive folder. Folders are created first; for each update or removal that requires an archive copy it downloads the live outgoing bytes, checks them against the plan's SHA-256, uploads them to the archive and has the backend verify that upload, and only then updates the active file in place (identity preserved) or moves it to Drive trash. The first refusal or unproven write stops the run, nothing is retried, and the result lists each action as applied, failed or not attempted with repository paths and hashes only. After a complete run a fresh capture must show zero remaining actions or the result is not verified. It does not create authorizations, does not hold the lock itself (the later workflow must provide a concurrency group or equivalent), and does not write the receipt. Production enablement still needs an Owner Authorization bound to a plan digest and a write-capable credential that only the Owner can issue.


### 11.7 Executor hardening and receipt (candidate, inert)

The executor revalidates folder ancestry and sibling identity before mutations, compares live outgoing bytes and staged incoming bytes to the authorized SHA-256 and size, and passes the verified immutable byte objects to the transport. The source must remain current main at each action boundary. Archive and active effects are recorded separately; an uncertain effect stops all remaining actions. The receipt binds source, target and plan digests, the authorization reference, archive date, before/after fingerprints, per-phase outcomes and final verification. Public receipt output excludes Drive IDs; private identity evidence is bound by a digest and can be written exclusively outside the repository to an Owner-controlled directory. Do not serialize the whole ApplyResult to a public destination. Final verification requires the approved source, zero drift, expected active identities, preservation of historical archive inventory metadata (not an independent raw-byte audit of every historical file), and raw SHA-256 verification of newly appended archive files. Archive inventory now also binds actual parent IDs, so prior plan digests must be regenerated. Non-atomic Drive reads/writes, lock effectiveness, real Owner approval validation, one-use enforcement, interruption-safe receipt persistence, trusted date policy and actual write credential feasibility remain activation requirements. No CLI, workflow, permission or production write is enabled.
