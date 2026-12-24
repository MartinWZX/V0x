# Stage 1: Dual-Entry Clarification & `PRD v0` Lock

All PRD artifacts must conform to the unified canonical JSON Schema exported by:
```bash
v0x prd schema --output .v0x/prd_schema.json --json
```

## Entry A: Greenfield (0 → 1 New Project)

1. Read the user's goal / draft PRD.
2. Act as **Agent 1 (Requirement Clarifier)** in a Grill-me loop:
   - Identify ambiguous boundaries, error/retry semantics, concurrency invariants, and explicit **negative boundaries** (what must NOT be built).
   - Ask concise structured questions with explicit options and **one recommended option** per question.
   - Repeat until no critical blind spots remain.
3. Produce `.v0x/prd_v0.json` matching the unified schema (`version_tag: "v0"`, `source_mode: "greenfield"`, non-empty `boundaries.negative_boundaries`).

## Entry B: Brownfield (Existing Repository Takeover)

1. Complete [phase0_runtime_check.md](./phase0_runtime_check.md) first.
2. Inspect the module graph without dumping full source:
   ```bash
   v0x slice --pure-dir .v0x/pure --json
   ```
3. For each logical module group (batch small modules together; never repeat full repo trees across chunks):
   ```bash
   v0x slice --pure-dir .v0x/pure --modules <mod_a,mod_b> --with-1hop --output-file .v0x/slice_grp1.json --json
   ```
   Spawn a **fresh isolated Agent 3 (Reverse Analyst)** sub-agent with ONLY that slice file and `.v0x/prd_schema.json` to emit module specs (`version_tag: "baseline"`, `source_mode: "reverse_engineered"`).
4. Merge module specs into `.v0x/prd_baseline.json`, then run **Agent 1** clarification with the user to confirm true business intent and explicit `negative_boundaries`, producing `.v0x/prd_v0.json`.

## Lock & Visual Blueprint Confirmation

1. Validate deterministically (must exit `0`):
   ```bash
   v0x prd validate .v0x/prd_v0.json --json
   ```
2. Render the read-only HTML blueprint:
   ```bash
   v0x prd mindmap --v0 .v0x/prd_v0.json --html-out .v0x/v0_prd_mindmap.html --json
   ```
3. Present `.v0x/v0_prd_mindmap.html` to the user and obtain explicit confirmation before starting Stage 2 implementation.
