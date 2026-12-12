<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="02_Assets/AST-B01-04_Parent-Lockup-White.svg" />
    <source media="(prefers-color-scheme: light)" srcset="02_Assets/AST-B01-03_Parent-Lockup.svg" />
    <img src="02_Assets/AST-B01-03_Parent-Lockup.svg" alt="Irvantri Standards — A member of Irvantri Group" width="320" />
  </picture>
</p>

# Standards Design

The authoritative standards library and design system of **Irvantri Standards** (`Irvantri Standards Pte. Ltd.`). Turns organizational requirements into controlled normative standards, single-source design tokens, executable authoring templates, and verifiable governance records.

[![Library checks](https://github.com/Irvantri-Standards/standards-design/actions/workflows/library-checks.yml/badge.svg)](https://github.com/Irvantri-Standards/standards-design/actions/workflows/library-checks.yml)

[Start here](#start-here) · [Library inventory](#library-inventory) · [Standards architecture](#standards-architecture) · [Repository layout](#repository-layout) · [Workflow & governance](#workflow--governance) · [Tooling & verification](#tooling--verification) · [Authority & precedence](#authority--precedence)

---

<!-- BEGIN:README-STATUS -->
> **Status:** Approved · **Register:** `v2.5.25` · **Last updated:** 2026-12-12
<!-- END:README-STATUS -->

## Start here

Select the entry point that matches the task:

| Task | Primary entry points |
| :--- | :--- |
| **Browse the full controlled catalog** | [Library Index (`Library-Index.md`)](Library-Index.md) — active versions, statuses, owners, review dates, and artifact pins |
| **Author a formal document, cover, or `16:9` deck** | [**Standards Pageworks**](https://github.com/Irvantri-Standards/standards-pageworks) (`REC-A03-001`) · [Quick-Start Guide (`PUB-04`)](04_Publications/PUB-04_Document-Master-Quick-Start.md) · [Official Letterheads (`TPL-E04-01`/`03`)](03_Templates/) |
| **Build a web interface or product** | [Brand & Design System Guide (`PUB-01`)](04_Publications/PUB-01_Brand-and-Design-System-Guide.html) · [Tokens `JSON`](02_Assets/AST-D01-01_Design-Tokens.json) & [`CSS`](02_Assets/AST-D01-02_Design-Tokens.css) · [Component Kit](02_Assets/AST-D03-01_Component-Kit.css) & [Gallery](02_Assets/AST-D03-02_Component-Gallery.html) |
| **Configure an AI coding assistant** | [AI Design System Context (`PUB-03` / `DESIGN.md`)](04_Publications/PUB-03_AI-Design-System-Context.md) |
| **Read the institutional overview** | [Company Overview (`PUB-02`)](04_Publications/PUB-02_Company-Overview.md) |
| **Contribute or release a change** | [Agent & Contributor Playbook (`AGENTS.md`)](AGENTS.md) · [Tooling Reference (`tools/README.md`)](tools/README.md) |

---

## Library inventory

Counts and register metadata below are synchronized directly from [Library-Index.md](Library-Index.md) via `tools/build_readme.py` and verified on every pull request.

<!-- BEGIN:README-COUNTS -->
| Resource | Count | Purpose |
| --- | ---: | --- |
| Normative standards | 28 | Binding rules across active Series A–H (`A01`–`H02`) |
| Master assets | 28 | Canonical marks, favicons/app icons, design tokens (`JSON` + `CSS`), component kit, and gallery |
| Executable templates | 19 active | Official print and digital letterheads (`TPL-E04-01`/`03`) and Series G/H workflow, inspection, and CI templates (`TPL-G01`–`TPL-H01`); interactive documents, covers, and decks authored in **Standards Pageworks** |
| Compiled publications | 5 | Human-facing and AI-facing reference documents (`PUB-01`–`PUB-05`) |
| Governance records | 68 | Reviews, audits, inspections, and measured Pre-Release Gates (`REC-A03-001`, `REC-A04-001`–`070`, `REC-G03-001`) |
<!-- END:README-COUNTS -->

---

## Standards architecture

Normative rules are organized into coded series (`A02`). Series **A–E**, **G** and **H** are active and binding; Series **F** is reserved for future activation.

| Series | Domain | Scope | Active codes |
| :---: | :--- | :--- | :---: |
| [**A**](01_Standards/A_Governance/) | **Governance & Traceability** | Document control, taxonomy & naming, entity architecture, compliance & exceptions | `A01`–`A04` |
| [**B**](01_Standards/B_Visual-Foundations/) | **Visual Foundations** | Marks & lockups, color system, typography, grids & graphic devices, iconography | `B01`–`B05` |
| [**C**](01_Standards/C_Information-and-Verbal/) | **Information & Verbal** | Voice & plain language, terminology, technical & UX writing, data, dates & citations | `C01`–`C04` |
| [**D**](01_Standards/D_Digital-Systems/) | **Digital Systems** | Design tokens, responsive shells, interface components, accessibility, generated exports | `D01`–`D05` |
| [**E**](01_Standards/E_Documents-and-Print/) | **Documents & Print** | Formal layout, versioning & draft marking, print specs, correspondence, body elements | `E01`–`E05` |
| **F** | **Systems & Engineering** | Reserved for future activation | *Reserved* |
| **G** | **Processes & Delivery** | Development workflow, agent-assisted delivery, quality inspections | `G01`–`G03` |
| **H** | **Quality, Security & Information Integrity** | Quality gates, security, information integrity | `H01`–`H02` |

---

## Repository layout

Since `REC-A04-040` (2026-12-06), every controlled item lives at the repository root — there is no `Standards Design/` folder on GitHub. Only the seven paths on the left below are published to Google Drive; everything on the right is GitHub-only tooling and never leaves this repository.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/readme/repository-structure-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/readme/repository-structure.svg" />
    <img src=".github/assets/readme/repository-structure.svg" alt="Repository tree: Library-Index.md, 01_Standards through 06_Dependencies mirror one-way to Google Drive; tools/, .github/, AGENTS.md, CLAUDE.md, GEMINI.md and Makefile stay GitHub-only" width="520" />
  </picture>
</p>

- **Mirrors to Google Drive** — `Library-Index.md`, `01_Standards/`, `02_Assets/`, `03_Templates/`, `04_Publications/`, `05_Records/`, `06_Dependencies/`. The Drive folder these publish to is itself named **`Standards Design`** (`A01 §5.9.3`) — that name identifies the Drive folder and the Tier 2 offering (`C02 §5.3.2`), not a path in this repository.
- **GitHub-only** — `tools/`, `.github/`, `Makefile`, `AGENTS.md`, `CLAUDE.md` / `GEMINI.md`. These never publish to Drive.

See [Dependencies-Manifest.md](06_Dependencies/Dependencies-Manifest.md) for the third-party checksums and licenses tracked in `06_Dependencies/`.

---

## Workflow & governance

Per [A01 §5.9](01_Standards/A_Governance/A01_Document-Control.md), **Standards Design** separates controlled authoring from stakeholder distribution: every change is authored on GitHub, verified by CI, and only then published one-way to Google Drive.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/readme/github-drive-governance-flow-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/readme/github-drive-governance-flow.svg" />
    <img src=".github/assets/readme/github-drive-governance-flow.svg" alt="Governance flow: feature branch to pull request to library-checks.yml to GitHub main, then an annotated tag and a one-way publish to the Google Drive Distribution Mirror and its Cold Archive" width="900" />
  </picture>
</p>

- **GitHub (`main`) — Authoring Repository of Record (`A01 §5.9.1`–`§5.9.2`):** All revisions are authored on feature branches, validated by `library-checks.yml`, and squash-merged to protected `main`. Annotated release tags (`register-vX.Y.Z`) are created automatically by [tag-release.yml](.github/workflows/tag-release.yml).
- **Google Drive (folder `Standards Design`) — Distribution Mirror & Cold Archive (`A01 §5.9.3`):** Published strictly one-way from `main` via `tools/publish_drive.py`. Active files update in place to preserve file IDs and shared links; outgoing `MAJOR`/`MINOR` snapshots and retired files are preserved immutably in `99_Archive/`, which exists only on Drive, never in this working tree.
- **Measured Pre-Release Gates (`A04 §5.1.5`–`§5.1.7`):** Controlled releases record objective, reproducible measurements and cite the verifying CI run in `05_Records/REC-A04-0xx`.

---

## Tooling & verification

Generated artifacts (`AST-D01-02_Design-Tokens.css` and the status/count blocks in `README.md`) are built from source and verified for zero drift in CI. Never edit generated outputs by hand.

| Command | Purpose |
| :--- | :--- |
| `make setup` | Create `.venv` and install `pypdf` (`tools/requirements.txt`) for PDF preflight and press export |
| `make check` | Run lint (`ruff` + `mypy`), all unit tests, drift checks (`build_* --check`), and all 15 library checks |
| `python3 tools/bump.py <CODE\|INDEX> <major\|minor\|errata> --note "..."` | Bump versions across headers, Revision History, `Library-Index.md`, `Sync Required` pins, and `README.md` |
| `python3 tools/new_rec.py --title "..." --report check-report/check-report.json --register` | Scaffold the next `REC-A04-NNN` with measured CI evidence and register it in `Library-Index.md` |
| `python3 tools/governance_watch.py` | Check upcoming standard reviews, Scheduled Consistency Review (`Audit`) cadence, `tools/product-inspections.json` inspection cadences, and waiver/known-issue expiries |
| `make build` / `make build-check` | Regenerate or drift-check `AST-D01-02`, `PUB-01` embedded tokens, and `README.md` stats |
| `make build-dist` | Build downstream `@irvantri/design-system` bundle (`tokens.css`, `components.css`, `tokens.ts`, Tailwind v3/v4) in `dist/` |
| `make publish-dry` / `make publish` | Preview or execute one-way publish from `main` to the Google Drive Distribution Mirror |
| `node tools/e2e/verify_component_gallery.mjs` | Run Chromium E2E, `320`/`768`/`1280 px` reflow, and `axe-core` WCAG 2.2 AA verification on `AST-D03-02` |
| `python3 tools/press_export.py <file.pdf>` / `tools/pdf_finish.py <file.pdf>` | Convert press layout exports to `PDF/X-4` (`FOGRA39`) or finalize digital A4 PDF bookmarks/metadata |

See [tools/README.md](tools/README.md) for detailed check coverage.

Before opening a PR, follow the [contributor playbook](AGENTS.md) and use the [Agent Response form](03_Templates/TPL-G01-08_Agent-Response.md). The separate [PR body check](.github/workflows/pr-body-check.yml) checks attribution, status and recorded self-review. When governance changes, compare the playbook’s Conformance table with the [Library Index](Library-Index.md) and identify affected downstream repositories.

---

## Authority & precedence

Where two controlled items conflict, precedence resolves strictly from top to bottom (`A01 §5.1.4`):

1. Statutory, regulatory, and contractual obligations
2. Series A governance and traceability (`A01`–`A04`)
3. Active normative standards (`B01`–`H02`)
4. Master assets (`AST-`) and executable templates (`TPL-`)
5. Compiled publications (`PUB-`)
6. Project and product specifications

Compiled publications are informative and do not override underlying normative standards. Where the Google Drive Distribution Mirror differs from GitHub `main`, GitHub `main` prevails (`A01 §5.9.3`).

---

**Irvantri Standards** (`Irvantri Standards Pte. Ltd.`) — *A member of Irvantri Group*  
Maintained by the Irvantri Standards Owner and Approver. Canonical changes are recorded in [Library-Index.md](Library-Index.md) and Git history.
