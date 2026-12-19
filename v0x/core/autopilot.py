"""One-command autonomous V0-to-Vn convergence orchestrator (`v0x run` / `v0x "<goal>"`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from v0x.core.schemas import (
    AutopilotSummary,
    HumanDecisionPayload,
    SessionState,
    V0_REQUIRED_READINESS_SCORE,
)
from v0x.core.state_machine import V0xStateMachine
from v0x.drivers.auto_driver import BaseSubAgentDriver, resolve_driver

InteractivePromptFn = Callable[[str], str]


def validate_max_steps(max_steps: int) -> int:
    """Validate that autopilot step budget is strictly positive (> 0), raising ValueError otherwise."""
    if max_steps <= 0:
        raise ValueError(f"max_steps must be positive, got {max_steps}")
    return max_steps


def run_autopilot(
    project_root: Path,
    goal: str | None = None,
    *,
    mode: str = "auto",
    driver: BaseSubAgentDriver | str = "auto",
    auto_approve: bool = True,
    interactive_prompt_fn: InteractivePromptFn | None = None,
    target_languages: list[str] | None = None,
    max_steps: int = 600,
    max_interactive_refinements: int = 5,
) -> AutopilotSummary:
    """Run end-to-end autonomous V0 -> V1 -> ... -> Vn convergence to COMPLETED."""
    max_steps = validate_max_steps(max_steps)
    resolved_root = Path(project_root).resolve(strict=False)
    resolved_root.mkdir(parents=True, exist_ok=True)
    drv = driver if isinstance(driver, BaseSubAgentDriver) else resolve_driver(driver)

    sm = V0xStateMachine(resolved_root)
    res = sm.init_session(
        mode=mode,
        raw_goal_or_change_request=goal,
        target_languages=target_languages,
        allow_auto_git_init=True,
    )
    sid = res.session_id
    status = sm.get_session_status(sid)
    resolved_mode = status.mode
    steps = 0
    refinement_prompts = 0
    notes: list[str] = []

    while steps < max_steps:
        status = sm.get_session_status(sid)
        cur_state = status.current_state

        if cur_state in (SessionState.COMPLETED, SessionState.ABORTED):
            break

        if cur_state == SessionState.AWAITING_HUMAN_REFINEMENT:
            sess_row = sm.ledger.get_session(sid)
            payload = sess_row["payload"] if sess_row else {}
            score = int(payload.get("latest_readiness_score", 0))
            blind_spots = payload.get("latest_blind_spots", [])

            # Strict 100% V0 Alignment Gate: NEVER lock v0 unless score == 100 AND blind_spots == []
            if score < V0_REQUIRED_READINESS_SCORE or blind_spots:
                if (
                    not auto_approve
                    and interactive_prompt_fn is not None
                    and blind_spots
                    and refinement_prompts < max_interactive_refinements
                ):
                    refinement_prompts += 1
                    answers: dict[str, str] = {}
                    for q in blind_spots[:6]:
                        qid = str(q["question_id"])
                        opts = q.get("suggested_options", [])
                        prompt_msg = f"[{qid}] {q['question']}" + (f" Options: {opts}" if opts else "")
                        answers[qid] = interactive_prompt_fn(prompt_msg)
                    dec = HumanDecisionPayload(
                        action="continue_refining",
                        expected_state_seq=status.state_seq,
                        question_answers=answers,
                        confirm_lock_after_distill=False,
                    )
                    res = sm.submit_human_decision(sid, dec.model_dump_json())
                    steps += 1
                    continue
                notes.append(
                    f"Stopped at AWAITING_HUMAN_REFINEMENT: PRD v0 alignment is {score}/100 with "
                    f"{len(blind_spots)} unresolved blind spot(s); 100% alignment required before lock_v0."
                )
                break

            dec_lock = HumanDecisionPayload(
                action="lock_v0",
                expected_state_seq=status.state_seq,
            )
            res = sm.submit_human_decision(sid, dec_lock.model_dump_json())
            steps += 1
            continue

        if cur_state == SessionState.PAUSED_FOR_HUMAN:
            if not auto_approve and interactive_prompt_fn is not None:
                user_reply = interactive_prompt_fn(
                    f"Session {sid} paused at {status.paused_from_state}. Enter override instructions or 'abort':"
                ).strip()
                if user_reply.lower() == "abort":
                    res = sm.submit_human_decision(
                        sid,
                        HumanDecisionPayload(
                            action="abort",
                            expected_state_seq=status.state_seq,
                        ).model_dump_json(),
                    )
                else:
                    res = sm.submit_human_decision(
                        sid,
                        HumanDecisionPayload(
                            action="resume",
                            expected_state_seq=status.state_seq,
                            override_instructions=user_reply or None,
                        ).model_dump_json(),
                    )
                steps += 1
                continue
            notes.append(f"Stopped at PAUSED_FOR_HUMAN (paused_from={status.paused_from_state}).")
            break

        pending = sm.get_next_dispatches(sid)
        if not pending:
            notes.append(f"No pending dispatches in state {cur_state.value}.")
            break

        for pkt in pending:
            artifact_json = drv.execute_dispatch(
                pkt,
                project_root=resolved_root,
                run_sandbox_fn=sm.run_sandbox_command,
            )
            res = sm.submit_artifact(sid, pkt.dispatch_id, artifact_json)
            steps += 1
            if res.current_state != cur_state or steps >= max_steps:
                break

    final_status = sm.get_session_status(sid)
    sess_row = sm.ledger.get_session(sid)
    final_payload = sess_row["payload"] if sess_row else {}
    return AutopilotSummary(
        session_id=sid,
        mode=resolved_mode,
        driver_name=drv.driver_name,
        final_state=final_status.current_state,
        total_steps=steps,
        total_rounds=final_status.round_num,
        converged=(final_status.current_state == SessionState.COMPLETED),
        visual_report_relpath=final_payload.get("latest_visual_report_relpath"),
        mindmap_relpath=final_payload.get("final_mindmap_relpath"),
        notes=notes,
    )
