# Sub-Agent Isolation Matrix (Roles 1–6)

Every role switch executes in a **fresh, isolated host sub-agent context**. Never pass prior debugging transcripts or unrelated files.

| Role | Phase | Context Strategy | Allowed Input Whitelist | Strictly Hidden Blind Spots | Output Artifact |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Agent 1: Clarifier (Grill-me)** | Stage 1 | Multi-turn CLI Q&A within Stage 1 only (incl. threshold $\theta$ & boundaries); discard afterwards | User prompt / draft docs (Entry A) or reverse `prd_baseline.json` fused with optional user prompt (Entry B) | Implementation & test chats | Validated `PRD V0x` (unified schema) + confirmed $\theta$ |
| **Agent 2: Builder / Pruner** | Stage 1 V1 build & Stage 2 patch | Fresh context per round | `.v0x/worktrees/cli/pure-baseline` + field-level diff work order + `frozen_module_ids` read-only list | Previous debug chat, dirty legacy comments/docs | Updated pure code inside `.v0x/worktrees/cli/pure-baseline` |
| **Agent 3: Blind Reverse Analyst** | Entry B & Stage 2 per round | **Strictest fresh context** every round | ONLY `v0x slice --with-1hop` pure-code bundle + `v0x prd schema` | **`PRD V0x`, `PRD V(n-1)`**, user's new change prompt, comments, docs, tests, dev chat | Validated `PRD Vn` / `prd_patch_rN` / `baseline` |
| **Agent 4: Dual-PRD Judge** | Stage 2 (only on semantic changed keys) | Fresh context per round | ONLY `v0x prd diff --judge-slice-out` key-level diff slice | Internal source implementation & dev chat | `SemanticJudgmentBatch` JSON fed into `v0x prd diff --judgments` |
| **Agent 5: 3-Window Test Engineers** | Stage 2 per round | 3 isolated fresh windows (`5A`, `5B`, `5C`) | `5A`: single non-frozen changed module; `5B`: subgraph + 1-hop contracts; `5C`: **ONLY `PRD V0x` acceptance + external entry contracts** | Builder thoughts (`5C` also hides ALL internal source code) | Persistent tests in `.v0x/tests-sandbox/five_tier/` + `--strict-tests` receipts |
| **Agent 6: Doc Hydrator** | Stage 3 (after `freeze lock --sync-to`) | Fresh read-code / write-docs context | Locked pure code + aligned `PRD V0x`/`PRD VN` (existing docs for Entry B incremental sync) | Historical draft noise & iteration logs | Complete docs verified by `v0x freeze verify` |
