# Stage 3: Pure-Code Freeze, Doc Hydration & Release Gates

## 1. Lock Final Pure Code (Code Freeze)

```bash
v0x freeze lock \
  --pure-dir .v0x/pure \
  --lock-file .v0x/freeze_lock.json \
  --json
```
From this point forward, **no executable logic change is permitted**.

## 2. Engineering Documentation Hydration

Spawn a **fresh isolated Agent 6 (Doc Hydrator)** sub-agent with ONLY the locked pure code, `.v0x/prd_v0.json`, and `.v0x/prd_vN.json`:
- **Greenfield**: Generate complete `README.md`, `API_DOCS.md`, architecture/deployment docs, docstrings, and license files grounded strictly in the real verified code.
- **Brownfield / Audit**: **DO NOT blindly overwrite rich existing human-written READMEs or deployment guides.** Perform targeted factual updates only where docs drift from verified implementation.

## 3. Hook 4 — Zero-Logic-Drift AST Verification

```bash
v0x freeze verify \
  --target-dir . \
  --lock-file .v0x/freeze_lock.json \
  --json
```
Must return `ok: true` and exit code `0`. Any executable AST drift or static-asset hash mismatch exits `1` and must be reverted before proceeding. Note: `freeze verify` re-strips comments/docs without `--prune-dead`, so if Stage 2 pruned dead private functions in `.v0x/pure`, ensure those deletions are already synced back to the target repo before locking and verifying.

## 4. Archive Final Verified 5-Tier Test Suite

Before final release gating, archive the passing 5-tier tests from `.v0x/tests-sandbox/` into a dedicated deliverable test directory (e.g., `tests_v0x/` or the repository's standard test suite) without copying them into `.v0x/pure` (`pure-baseline`).

## 5. Hook 5 — Privacy, Credential & Path Gate

```bash
v0x privacy --project-root . --json
```
- `error`-level violations (real secrets, local absolute paths, production PII, private IPs, unsafe symlinks) MUST be fixed — the command exits `1`.
- Synthetic test fixtures inside `tests/` (e.g., `example.local`, mock PEM header assertions) are reported as `warning` and do not block release unless `--strict-all` is passed.

## 6. Final Traceability Mindmap & Regression Check

1. Render the full code traceability HTML tree (`PRD v0` → submodule → module → type → function → globals/locals):
   ```bash
   v0x prd mindmap \
     --v0 .v0x/prd_v0.json \
     --source-dir . \
     --html-out .v0x/mindmap.html \
     --json
   ```
2. Re-run the full verification test suite via `v0x sandbox --profile live-e2e` (or project pytest) to confirm zero regressions.
3. Summarize exact files changed, tests verified, remaining warnings, and paths to `.v0x/dual_diff_*.html` and `.v0x/mindmap.html`. Never echo raw secrets or local absolute host paths.
