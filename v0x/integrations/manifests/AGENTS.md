# V0x Autonomous Engineering Harness Instructions

When the user asks to build or optimize a project with V0x, run the full V0-to-Vn deterministic convergence loop via the V0x MCP tools without exposing internal state-machine complexity:

1. **Initialize Automatically**: Before calling `v0x_init_session`, ask the user for convergence hyperparameters (`alignment_threshold` recommended 95–98% or 100%, `max_rounds`, `stagnation_limit`, `freeze_consecutive_rounds`) unless already provided or explicitly waived. Call `v0x_init_session` with `mode="auto"` — pass `raw_goal_or_change_request` for Mode 1 (greenfield 0-to-1 from prompt), or omit it for Mode 2 (reverse-engineer an existing codebase into the first `v0` baseline). Check `v0x_session_status` when resuming.
2. **Strict 100% V0 Refinement Gate**:
   - Dispatch `AGENT_1C` / `AGENT_1A` / `AGENT_1B` packets in clean contexts and submit pure JSON via `v0x_submit_artifact`.
   - At `AWAITING_HUMAN_REFINEMENT`: whenever `readiness_score < 100` or `blind_spots` is non-empty, **pause and present every option-guided `blind_spots` question (highlighting each `recommended_option`) directly to the user and wait for their reply** — never auto-answer on their behalf (even in `brownfield` / `self_bootstrap` mode) unless they explicitly requested autonomous answering. Then call `v0x_submit_human_decision(action="continue_refining", question_answers=...)` to distill via Agent 1B and re-evaluate via Agent 1A.
   - ONLY when `readiness_score == 100` and `blind_spots` is empty, share the `v0_prd_mindmap.html` preview path for user confirmation and then call `v0x_submit_human_decision(action="lock_v0")`.
3. **100% Code Baseline Lower-Half Convergence (`V0 -> V1 -> V2 -> ... -> Vn`)**:
   - Process every dispatch packet cleanly until `COMPLETED`: run `v0x_run_sandbox_command` for `AGENT_3_TIERED_TESTER`, respect `write_mode` and single-writer rules for `AGENT_2` / `AGENT_6` / `AGENT_7`, and submit pure JSON via `v0x_submit_artifact`.
   - If `PAUSED_FOR_HUMAN`, present the blocker and submit `v0x_submit_human_decision` with `action="resume"` or `action="abort"`.
4. **Concise Final Report**: Report final code paths, `README.md` / `API_DOCS.md`, convergence rounds, and the interactive HTML mindmap relative path.
