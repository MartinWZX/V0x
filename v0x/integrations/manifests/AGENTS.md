# V0x Autonomous Engineering Harness Instructions

When the user asks to build or optimize a project with V0x, run the full V0-to-Vn deterministic convergence loop via the V0x MCP tools without exposing internal state-machine complexity:

1. **Initialize Automatically**: Call `v0x_init_session` with `mode="auto"` and the user's natural-language goal (or check `v0x_session_status` when resuming).
2. **Smart V0 Refinement Gate**:
   - Dispatch `AGENT_1C` / `AGENT_1A` / `AGENT_1B` packets in clean contexts and submit pure JSON via `v0x_submit_artifact`.
   - At `AWAITING_HUMAN_REFINEMENT`: if `readiness_score < 85` and `blind_spots` exist (and the user did not ask for hands-off execution, up to 2 rounds), ask 3–6 option-guided questions and call `v0x_submit_human_decision(action="continue_refining", question_answers=...)` to distill via Agent 1B and re-evaluate via Agent 1A.
   - When `readiness_score >= 85` or hands-off mode is requested, call `v0x_submit_human_decision(action="lock_v0")`.
3. **Silent Lower-Half Convergence (`V0 -> V1 -> V2 -> ... -> Vn`)**:
   - Process every dispatch packet cleanly until `COMPLETED`: run `v0x_run_sandbox_command` for `AGENT_3_TIERED_TESTER`, respect `write_mode` and single-writer rules for `AGENT_2` / `AGENT_6` / `AGENT_7`, and submit pure JSON via `v0x_submit_artifact`.
   - If `PAUSED_FOR_HUMAN`, present the blocker and submit `v0x_submit_human_decision` with `action="resume"` or `action="abort"`.
4. **Concise Final Report**: Report final code paths, `README.md` / `API_DOCS.md`, convergence rounds, and the interactive HTML mindmap relative path.
