# Phase 0: Live Runtime Baseline Check (Mandatory for `audit` & `brownfield`)

Static pure-code stripping alone cannot catch missing optional dependencies (e.g., `httpx[socks]`, `qrcode[pil]`), deprecated external models/APIs, proxy/network failures, or OS permission checks. Run Phase 0 **before** blind pure-code auditing so every real runtime defect surfaces first.

## Procedure

1. **Strip code while preserving runtime contracts AND archiving legacy tests**:
   ```bash
   v0x strip --project-root . \
     --output-dir .v0x/pure \
     --archive-tests-dir .v0x/tests-sandbox/legacy \
     --json
   ```
   Verify `ok: true` (Hook 1 passed) and check `infra_manifest_files` retained `config.yaml`, `pytest.ini`, `requirements*.txt` / `pyproject.toml`, `.env.example`, and entry scripts.

2. **Run existing tests in a fresh dependency venv with live host env**:
   ```bash
   v0x sandbox --project-root . \
     --pure-dir .v0x/pure \
     --overlay-dir .v0x/tests-sandbox/legacy \
     --profile live-e2e \
     --command "python -m pytest -q" \
     --json
   ```
   - `live-e2e` creates a fresh venv from `pyproject.toml` or `requirements*.txt` (exposing missing packages immediately), while preserving host proxy variables (`ALL_PROXY`, `HTTP_PROXY`, `HTTPS_PROXY`), `PATH`, and `HOME` for real external CLIs and API probes.
   - Check `exit_code`, `stdout_excerpt`, and `stderr_excerpt` in the returned `SandboxExecutionReceipt`.

3. **Run targeted live probes for external integrations**:
   - Dependency / optional-extra imports (e.g., SOCKS proxy client, QR/PNG rendering libraries, database drivers).
   - Real CLI / API smoke checks (e.g., model list drift, webhook signature handshake, directory write-permission diagnostics).

4. **Triage & fix runtime failures first**:
   - Fix confirmed dependency declarations, broken live tests, and runtime bugs before starting pure-code blind review.
   - Re-run the `v0x sandbox --profile live-e2e` command to verify all baseline tests pass.
   - Remember: when you fix files in the repo, re-run `v0x strip` before Stage 2 / module blind auditing so `.v0x/pure` reflects the updated code.
