# Sub-Agent Isolation Matrix (Roles 1–6)

Every role switch executes in a **fresh, isolated host sub-agent context**. Never pass prior debugging transcripts or unrelated files.

| Role | Phase | Context Strategy | Allowed Input Whitelist | Strictly Hidden Blind Spots | Output Artifact |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Agent 1: Clarifier (Grill-me)** | Stage 1 | Multi-turn within Stage 1 only; discard afterwards | User prompt / draft PRD (or Entry B `prd_baseline.json`) | Implementation & test chats | Validated `PRD v0` (unified schema) |
| **Agent 2: Builder / Pruner** | Stage 1 build & Stage 2 patch | Fresh context per round | Current `.v0x/pure` + field-level diff work order + frozen module read-only list | Previous debug chat, dirty legacy comments | Updated code inside pure baseline |
| **Agent 3: Blind Reverse Analyst** | Entry B & Stage 2 per round | **Strictest fresh context** every round | ONLY `v0x slice --with-1hop` pure-code bundle + `v0x prd schema` | **`PRD v0`, `PRD v(n-1)`**, comments, docs, tests, dev chat | Validated `PRD vN` / `baseline` |
| **Agent 4: Dual-PRD Judge** | Stage 2 (only on changed keys) | Fresh context per round | Pre-aligned `v0x prd diff` key-level diff slice | Internal source implementation & dev chat | Semantic verdict on changed keys + patch work order |
| **Agent 5: 3-Window Test Engineers** | Stage 2 per round | 3 isolated fresh windows (`5A`, `5B`, `5C`) | `5A`: single changed module; `5B`: subgraph + 1-hop contracts; `5C`: **ONLY `PRD v0` acceptance + external entry contracts** | Builder thoughts (`5C` also hides ALL internal source code) | Real test scripts + `v0x sandbox` receipts |
| **Agent 6: Doc Hydrator** | Stage 3 (after `freeze lock`) | Fresh read-code / write-docs context | Locked pure code + aligned `PRD v0`/`PRD vN` (existing docs for brownfield incremental sync) | Historical draft noise & iteration logs | Updated docs verified by `v0x freeze verify` |
