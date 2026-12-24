---
name: v0x
description: Deterministic V0-to-Vn convergence harness. Automatically turns any natural-language goal (empty greenfield directory or existing brownfield codebase) into verified, tested, documented code with interactive visual mindmaps.
---

# V0x Autopilot Skill Protocol

When the user asks to build a project from scratch or optimize/refactor an existing codebase using V0x, **hide all low-level state-machine and MCP mechanics** and execute the closed-loop workflow below automatically.

## 1. Session Kickoff (Two-Mode Routing)

1. **Interactive Hyperparameter Prompt**: Before calling `v0x_init_session`, unless the user already specified them or explicitly asked to use defaults hands-off, ask the user for convergence hyperparameters (`alignment_threshold` recommended `95-98%` or `100%` strict, `max_rounds` default `6`, `stagnation_limit` default `2`, `freeze_consecutive_rounds` default `2`).
2. Call `v0x_init_session` with `mode="auto"` and the chosen hyperparameters. Auto-initializes Git cleanly for non-Git directories without touching dirty existing Git repos:
   - **Mode 1 (Prompt provided -> Greenfield 0-to-1)**: pass `raw_goal_or_change_request` set to the user's requirement prompt.
   - **Mode 2 (No prompt -> Brownfield reverse-engineer to `v0`)**: omit `raw_goal_or_change_request` (or pass `null`) so V0x strips the existing repository to pure code, reverse-engineers `baseline` via Agent 1C, and refines the first `v0` baseline via Agent 1A.
2. If resuming an existing session, inspect state via `v0x_session_status` first and fetch pending work via `v0x_next_dispatches`.

## 2. Upper Half — Smart V0 Boundary Gate (`REFINING_*` & `AWAITING_HUMAN_REFINEMENT`)

1. For every `SubAgentDispatchPacket` returned (`AGENT_1C_BROWNFIELD_REVERSE`, `AGENT_1A_DECOMPOSER`, `AGENT_1B_DISTILLER`):
   - Execute it in a **clean, isolated subagent context** following its exact `system_prompt`, `user_prompt`, and `expected_json_schema`.
   - Submit pure JSON via `v0x_submit_artifact(session_id, dispatch_id, artifact_json)`.
2. When the state reaches `AWAITING_HUMAN_REFINEMENT`:
   - Inspect `readiness_score` and `blind_spots` reported in `human_decision_prompt`.
   - **Strict 100% V0 Alignment Gate** (enforced physically by the state machine):
     - If `readiness_score < 100` OR `blind_spots` is non-empty: **NEVER skip or auto-answer on the user's behalf** (even during `brownfield` or `self_bootstrap` runs, unless the user explicitly requested autonomous answers in advance). Pause the workflow, present every `ClarifyingQuestion` in `blind_spots` with its structured options and `recommended_option` highlighted, wait for the user's reply, then call `v0x_submit_human_decision` with `action="continue_refining"` and `question_answers` (Agent 1B distills and loops back to Agent 1A for re-scoring). Repeat until `readiness_score == 100` and `blind_spots` is empty.
     - ONLY when `readiness_score == 100` AND `blind_spots` is empty: present the rendered `v0_prd_mindmap.html` preview path for user confirmation, then call `v0x_submit_human_decision` with `action="lock_v0"` to lock the golden `v0` baseline.

## 3. Lower Half — 100% Code Baseline Autonomous Convergence (`V0 -> V1 -> V2 -> ... -> Vn -> COMPLETED`)

Once `v0` is locked at 100%, **run silently without interrupting the user** until 100% structural, tiered-test (T1–T5), semantic/signature/boundary, and AST integrity convergence reaches `current_state == "COMPLETED"` (or `PAUSED_FOR_HUMAN` if a circuit breaker triggers):

1. Loop over `next_dispatches` (or `v0x_next_dispatches(session_id)`):
   - Launch a clean subagent per packet respecting `write_mode`:
     - `read_only` packets in the same `batch_id` may run concurrently.
     - `scoped_paths` / `workspace_all` packets MUST run serially (single-writer invariant).
   - For `AGENT_3_TIERED_TESTER`: execute real verification commands inside the isolated external sandbox via `v0x_run_sandbox_command(session_id, dispatch_id, command, ephemeral_test_files=..., build_command=...)` before submitting `TierTestReport` via `v0x_submit_artifact`. Never fabricate output or skip tests.
   - For `AGENT_2_PRIMARY_BUILDER`, `AGENT_6_FREEZE_AWARE_PATCHER`, `AGENT_7_FINAL_ASSEMBLER`: edit ONLY within `execution_workspace_relpath` and the allowed write/delete lists; NEVER run `git commit` or `git push`; submit pure JSON via `v0x_submit_artifact`.
   - If `accepted == false`, immediately retry the newly issued dispatch packet using its `previous_validation_errors`.
2. If `current_state == "PAUSED_FOR_HUMAN"`:
   - Summarize the blocker concisely to the user, ask for direction, and submit `v0x_submit_human_decision` with `action="resume"` (with `override_instructions`) or `action="abort"`.

## 4. Final Delivery Report

When `current_state == "COMPLETED"`, present a concise summary containing:
- Final code file paths & generated `README.md` / `API_DOCS.md`
- Convergence rounds completed and verification highlights
- Interactive mindmap & visual diff report relative paths
- Never emit raw host paths, credentials, or PII in any output.
