# Phase 0: Live Runtime Baseline & Pure-Baseline Worktree Init (Entry B `brownfield` / `audit`)

Static pure-code stripping alone cannot catch missing optional dependencies, deprecated external models/APIs, proxy/network failures, or OS permission checks. Run Phase 0 **before** blind pure-code reverse engineering so real runtime defects surface first, while anchoring the isolated `pure-baseline` Git worktree.

## Procedure

1. **Strip code into `.v0x/pure`, initialize isolated `pure-baseline` Git worktree, and archive legacy tests**:
   ```bash
   v0x strip --project-root . \
     --output-dir .v0x/pure \
     --worktree \
     --archive-tests-dir .v0x/tests-sandbox/legacy \
     --commit-message "chore(v0x): pure-baseline r0" \
     --json
   ```
   - Automatically bootstraps Git if the directory is not yet a Git repository and records `.v0x/initial_pure_files.json` for Stage 3 three-set sync.
   - Verify `ok: true` (Hook 1 passed), `worktree_relpath == ".v0x/worktrees/cli/pure-baseline"`, and check `infra_manifest_files` retained `config.yaml`, `pytest.ini`, `requirements*.txt` / `pyproject.toml`, `.env.example`, and entry scripts.

2. **Run archived legacy tests in a fresh dependency venv with live host env**:
   ```bash
   v0x sandbox --project-root . \
     --pure-dir .v0x/pure \
     --overlay-dir .v0x/tests-sandbox/legacy \
     --profile live-e2e \
     --command "python -m pytest -q" \
     --json
   ```
   - `live-e2e` creates a fresh venv from `pyproject.toml` or `requirements*.txt` (exposing missing packages immediately), while preserving host proxy variables (`ALL_PROXY`, `HTTP_PROXY`, `HTTPS_PROXY`), `PATH`, and `HOME` for real external CLIs and API probes.
   - Check `exit_code`, `anti_fabrication_passed`, `stdout_excerpt`, and `stderr_excerpt`.

3. **Run targeted live probes for external integrations**:
   - Dependency / optional-extra imports, real CLI / API smoke checks, and write-permission diagnostics.

4. **Triage & fix confirmed runtime failures first**:
   - Fix confirmed dependency declarations and broken runtime baseline bugs before starting Entry B reverse engineering.
   - Re-run Step 1 (`v0x strip --project-root . --output-dir .v0x/pure --worktree --commit-message "chore(v0x): pure-baseline r0-fixed" --json`) and re-verify Step 2 so both `.v0x/pure` and `.v0x/worktrees/cli/pure-baseline` reflect the clean working baseline.
