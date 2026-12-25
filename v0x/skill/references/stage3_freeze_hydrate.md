# Stage 3: Pure-Code Freeze Lock, Docs Hydration & Final Delivery

## 1. Lock Converged Pure Code `VN` & Sync Back to Target Workspace

```bash
v0x freeze lock \
  --pure-dir .v0x/pure \
  --lock-file .v0x/freeze_lock.json \
  --sync-to . \
  --json
```
- Captures canonical AST & static-asset hashes of final converged `VN` in `.v0x/freeze_lock.json`.
- `--sync-to .` applies Stage-3 three-set sync: copies converged pure files into `.` and deletes obsolete source files pruned during Stage 2 (using `.v0x/initial_pure_files.json`), while preserving untouched human-written docs (`README.md`, `docs/`, `LICENSE`, `tests/`).
- From this point forward, **no executable functional logic change is permitted**.

## 2. Engineering Documentation Hydration (Fresh Isolated Context)

Spawn a **fresh isolated Agent 6 (Doc Hydrator)** sub-agent with ONLY the locked pure code, `.v0x/prd_v0.json`, and `.v0x/prd_v<N>.json`:
- **Entry A (`greenfield`)**: Generate complete `README.md`, `API_DOCS.md`, architecture/deployment docs, docstrings/comments, and license files grounded strictly in verified code.
- **Entry B (`brownfield`)**: **DO NOT blindly overwrite rich existing human-written READMEs or guides.** Perform targeted factual updates where documentation drifted from verified `VN` code, and complete missing docstrings/API notes.

## 3. Hook 4 — Zero-Logic-Drift AST Verification

```bash
v0x freeze verify \
  --target-dir . \
  --lock-file .v0x/freeze_lock.json \
  --json
```
Must return `ok: true` and exit `0`. Any executable AST drift or static-asset hash mismatch exits `1` and must be reverted before proceeding.

## 4. Deliver Independent 5-Tier Test Suite & Hook 5 Privacy Gate

1. Copy verified 5-tier tests from `.v0x/tests-sandbox/five_tier/` (plus reconciled legacy tests from `.v0x/tests-sandbox/legacy/` if applicable) into the repository's deliverable test suite (`tests/` or `tests_v0x/`), keeping `.v0x/pure` untouched.
2. Run final full regression tests via `v0x sandbox --profile live-e2e --strict-tests` (or project `pytest`) and clean up temporary OS-temp sandbox directories (`v0x sandbox --cleanup --project-root . --json`).
3. Run Hook 5 privacy, credential, and absolute-path gate (must exit `0`):
   ```bash
   v0x privacy --project-root . --json
   ```
   Fix every `error`-level violation (real secrets, local absolute paths, production PII, private IPs, unsafe symlinks).

## 5. Final Read-Only Full-Chain Code Traceability Mindmap HTML

Render the complete traceability tree (**Root**: `PRD V0x` aligned with `PRD VN` → **Intermediate**: Submodules & Modules → **Leaves**: Classes/Types, Functions/Methods, Member Fields, Global Variables & Local Variables):

```bash
v0x prd mindmap \
  --v0 .v0x/prd_v0.json \
  --vn .v0x/prd_v<N>.json \
  --diff-report .v0x/dual_diff_r<N>.json \
  --source-dir . \
  --html-out .v0x/v0x_report.html \
  --json
```

Present the final delivery summary: verified runnable codebase, synced engineering docs, independent 5-tier test suite, and the unified single-HTML workbench `.v0x/v0x_report.html` (preserving Stage 1 PRD blueprint, all Stage 2 switchable round diffs, and Stage 3 traceability mindmap). Never echo raw secrets or local absolute host paths.
