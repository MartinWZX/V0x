"""One-command autonomous V0-to-Vn convergence orchestrator (`v0x run` / `v0x "<goal>"`)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from v0x.core.schemas import (
    AutopilotSummary,
    DEFAULT_ALIGNMENT_THRESHOLD,
    HumanDecisionPayload,
    SessionHyperparams,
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


def _parse_float_or_default(raw: str, default: float, min_val: float, max_val: float) -> float:
    cleaned = raw.strip().rstrip("%")
    if not cleaned:
        return default
    try:
        val = float(cleaned)
        return max(min_val, min(max_val, val))
    except ValueError:
        return default


def _parse_int_or_default(raw: str, default: int, min_val: int, max_val: int) -> int:
    cleaned = raw.strip()
    if not cleaned:
        return default
    try:
        val = int(cleaned)
        return max(min_val, min(max_val, val))
    except ValueError:
        return default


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
    alignment_threshold: float | None = None,
    max_rounds: int | None = None,
    stagnation_limit: int | None = None,
    freeze_consecutive_rounds: int | None = None,
    prompt_hyperparams: bool = False,
    confirm_v0_html: bool = False,
) -> AutopilotSummary:
    """Run end-to-end autonomous V0 -> V1 -> ... -> Vn convergence to COMPLETED."""
    max_steps = validate_max_steps(max_steps)
    resolved_root = Path(project_root).resolve(strict=False)
    resolved_root.mkdir(parents=True, exist_ok=True)
    drv = driver if isinstance(driver, BaseSubAgentDriver) else resolve_driver(driver)

    eff_theta = alignment_threshold
    eff_max_rounds = max_rounds
    eff_stagnation = stagnation_limit
    if prompt_hyperparams and not auto_approve and interactive_prompt_fn is not None:
        if eff_theta is None:
            raw_t = interactive_prompt_fn(
                f"Alignment threshold theta % (recommended 95-98, or 100 for strict) [{DEFAULT_ALIGNMENT_THRESHOLD}]:"
            )
            eff_theta = _parse_float_or_default(raw_t, DEFAULT_ALIGNMENT_THRESHOLD, 0.0, 100.0)
        if eff_max_rounds is None:
            raw_m = interactive_prompt_fn("Max iteration rounds [6]:")
            eff_max_rounds = _parse_int_or_default(raw_m, 6, 1, 50)
        if eff_stagnation is None:
            raw_s = interactive_prompt_fn("Circuit-breaker stagnation limit (consecutive rounds) [2]:")
            eff_stagnation = _parse_int_or_default(raw_s, 2, 1, 20)

    hp_kwargs: dict[str, object] = {}
    if eff_theta is not None:
        hp_kwargs["alignment_threshold"] = eff_theta
    if eff_max_rounds is not None:
        hp_kwargs["max_rounds"] = eff_max_rounds
    if eff_stagnation is not None:
        hp_kwargs["stagnation_limit"] = eff_stagnation
    if freeze_consecutive_rounds is not None:
        hp_kwargs["freeze_consecutive_rounds"] = freeze_consecutive_rounds
    hp = SessionHyperparams.model_validate(hp_kwargs)

    sm = V0xStateMachine(resolved_root)
    res = sm.init_session(
        mode=mode,
        raw_goal_or_change_request=goal,
        target_languages=target_languages,
        allow_auto_git_init=True,
        hyperparams=hp,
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
                        rec = q.get("recommended_option")
                        prompt_msg = f"[{qid}] {q['question']}" + (f" Options: {opts}" if opts else "")
                        if rec:
                            prompt_msg += f" [Recommended: {rec}]"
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

            # PRD §4.3: When interactive HTML confirmation gate is enabled, require user approval after viewing PRD V0x HTML
            if confirm_v0_html and not auto_approve and interactive_prompt_fn is not None:
                v0_html = payload.get("v0_mindmap_relpath") or f".v0x/sessions/{sid}/v0_prd_mindmap.html"
                reply = interactive_prompt_fn(
                    f"PRD v0 ready (read-only HTML: {v0_html}). Confirm starting development? (y/abort/feedback):"
                ).strip()
                if reply.lower() in ("n", "no", "abort"):
                    res = sm.submit_human_decision(
                        sid,
                        HumanDecisionPayload(
                            action="abort",
                            expected_state_seq=status.state_seq,
                        ).model_dump_json(),
                    )
                    steps += 1
                    notes.append("Aborted by user at PRD v0 HTML confirmation gate.")
                    break
                if reply and reply.lower() not in ("y", "yes", "ok", "confirm"):
                    dec_fb = HumanDecisionPayload(
                        action="continue_refining",
                        expected_state_seq=status.state_seq,
                        question_answers={"v0_html_feedback": reply},
                        confirm_lock_after_distill=False,
                    )
                    res = sm.submit_human_decision(sid, dec_fb.model_dump_json())
                    steps += 1
                    continue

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
        alignment_threshold=hp.alignment_threshold,
        alignment_score=final_payload.get("latest_alignment_score"),
        archived_tests_relpath=final_payload.get("archived_tests_relpath"),
    )
