## V0x Skill-First Deterministic Protocol

Use the host agent for orchestration and isolated sub-agents, backed by the 7 deterministic atomic `v0x` CLI commands:

- `v0x strip --project-root . --archive-tests-dir .v0x/tests-sandbox/legacy --json` — Strip comments/docs into `.v0x/pure`, keep runtime contracts (`config.yaml`, `pytest.ini`, `run.sh`, `.env.example`), archive bundled tests, and run Hook 1 syntax validation.
- `v0x slice --pure-dir .v0x/pure --modules <a,b> --with-1hop --json` — Extract compact module-level pure code + 1-hop interface contracts (supports `--since <ref>` and `--output-file`).
- `v0x sandbox --command "<cmd>" --profile <isolated|live-e2e> --overlay-dir .v0x/tests-sandbox/legacy --json` — Execute tests in an external OS-temp sandbox (fresh venv for `pyproject.toml`/`requirements*.txt`).
- `v0x prd schema | validate | diff | mindmap` — Unified PRD Schema validation, key-level dual diff, and read-only HTML rendering.
- `v0x freeze check-modules | lock | verify` — Module two-round stability freeze and Hook 4 zero-logic-drift verification.
- `v0x privacy --project-root . --json` — Hook 3/5 privacy/secret/absolute-path gate (exits `1` on any `error`; test fixtures are `warning` unless `--strict-all`).

Core invariants:
1. Run Phase 0 real runtime/E2E checks on brownfield repos before pure-code blind review.
2. Execute Agent 2/3/4/5/6 roles in fresh isolated sub-agents (never reuse contaminated context).
3. Never leak comments, legacy docs, or `PRD v0` into pure-code blind review / reverse engineering.
