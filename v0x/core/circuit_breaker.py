"""Dual-signal monotonic stage_rank circuit breaker (oscillation, stagnation, round & retry caps)."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Literal, Sequence

from v0x.core.schemas import DiffItem

STAGE_PRECHECK = 0
STAGE_T1 = 1
STAGE_T2 = 2
STAGE_T3 = 3
STAGE_T4 = 4
STAGE_DIFF = 5
STAGE_T5 = 6
STAGE_CONVERGED = 7


def compute_progress_fingerprint(
    stage_rank: int,
    failed_entity_ids: Sequence[str],
    vertical_diffs: Sequence[DiffItem],
) -> str:
    """Deterministically hash (stage_rank, failed_entity_ids, vertical_diffs: Sequence[DiffItem])."""
    diff_keys = sorted(
        (d.entity_id, d.aspect, d.verdict.value, d.expected_spec, d.actual_spec)
        for d in vertical_diffs
    )
    payload = {
        "stage_rank": stage_rank,
        "failed_entity_ids": sorted(set(failed_entity_ids)),
        "vertical_diffs": diff_keys,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class CircuitBreakerDecision:
    """Result of evaluating a convergence round against dual signals and limits."""

    should_pause: bool
    reason: Literal[
        "CONTINUE",
        "OSCILLATION_DETECTED",
        "STAGNATION_DETECTED",
        "MAX_ROUNDS_REACHED",
        "MAX_RETRIES_EXCEEDED",
    ] = "CONTINUE"
    message: str = ""
    stagnant_steps: int = 0
    max_rank_seen: int = 0


@dataclass
class CircuitBreakerState:
    """Serializable circuit breaker state persisted inside session payload."""

    seen_tree_hashes: list[str] = field(default_factory=list)
    max_rank_seen: int = -1
    prev_rank: int | None = None
    prev_fingerprint: str | None = None
    stagnant_steps: int = 0
    max_rounds: int = 6
    max_retries: int = 3
    stagnation_limit: int = 2

    def to_dict(self) -> dict[str, object]:
        return {
            "seen_tree_hashes": list(self.seen_tree_hashes),
            "max_rank_seen": self.max_rank_seen,
            "prev_rank": self.prev_rank,
            "prev_fingerprint": self.prev_fingerprint,
            "stagnant_steps": self.stagnant_steps,
            "max_rounds": self.max_rounds,
            "max_retries": self.max_retries,
            "stagnation_limit": self.stagnation_limit,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "CircuitBreakerState":
        if not data:
            return cls()
        return cls(
            seen_tree_hashes=list(data.get("seen_tree_hashes", [])),  # type: ignore[arg-type]
            max_rank_seen=int(data.get("max_rank_seen", -1)),  # type: ignore[arg-type]
            prev_rank=int(data["prev_rank"]) if data.get("prev_rank") is not None else None,  # type: ignore[arg-type]
            prev_fingerprint=str(data["prev_fingerprint"]) if data.get("prev_fingerprint") is not None else None,
            stagnant_steps=int(data.get("stagnant_steps", 0)),  # type: ignore[arg-type]
            max_rounds=int(data.get("max_rounds", 6)),  # type: ignore[arg-type]
            max_retries=int(data.get("max_retries", 3)),  # type: ignore[arg-type]
            stagnation_limit=int(data.get("stagnation_limit", 2)),  # type: ignore[arg-type]
        )


class CircuitBreaker:
    """Dual-signal monotonic stage_rank circuit breaker."""

    def __init__(self, state: CircuitBreakerState | None = None) -> None:
        self.state = state or CircuitBreakerState()

    def check_retry_limit(self, retry_attempt: int) -> CircuitBreakerDecision:
        if retry_attempt >= self.state.max_retries:
            return CircuitBreakerDecision(
                should_pause=True,
                reason="MAX_RETRIES_EXCEEDED",
                message=f"Dispatch exhausted max_retries ({self.state.max_retries}).",
                stagnant_steps=self.state.stagnant_steps,
                max_rank_seen=max(0, self.state.max_rank_seen),
            )
        return CircuitBreakerDecision(
            should_pause=False,
            reason="CONTINUE",
            stagnant_steps=self.state.stagnant_steps,
            max_rank_seen=max(0, self.state.max_rank_seen),
        )

    def evaluate_round(
        self,
        *,
        round_num: int,
        pure_round_tree_hash: str | None,
        stage_rank: int,
        progress_fingerprint: str,
    ) -> CircuitBreakerDecision:
        """Evaluate round progress against tree-hash oscillation, monotonic rank stagnation, and round cap."""
        if stage_rank >= STAGE_CONVERGED:
            self.state.max_rank_seen = STAGE_CONVERGED
            self.state.prev_rank = STAGE_CONVERGED
            self.state.prev_fingerprint = progress_fingerprint
            self.state.stagnant_steps = 0
            return CircuitBreakerDecision(
                should_pause=False,
                reason="CONTINUE",
                message="Converged.",
                stagnant_steps=0,
                max_rank_seen=STAGE_CONVERGED,
            )

        # Signal 1: Exact tree-hash oscillation detection
        if pure_round_tree_hash:
            if pure_round_tree_hash in self.state.seen_tree_hashes:
                return CircuitBreakerDecision(
                    should_pause=True,
                    reason="OSCILLATION_DETECTED",
                    message=f"Pure source tree hash repeated at round {round_num}: {pure_round_tree_hash[:12]}.",
                    stagnant_steps=self.state.stagnant_steps,
                    max_rank_seen=max(0, self.state.max_rank_seen),
                )
            self.state.seen_tree_hashes.append(pure_round_tree_hash)

        # Signal 2: Monotonic stage_rank + progress_fingerprint stagnation predicate
        if self.state.prev_rank is None:
            self.state.max_rank_seen = stage_rank
            self.state.stagnant_steps = 0
        elif stage_rank > self.state.max_rank_seen:
            # Strict high-water mark advance -> reset stagnation
            self.state.max_rank_seen = stage_rank
            self.state.stagnant_steps = 0
        elif stage_rank < self.state.prev_rank:
            # Regression -> increment stagnation
            self.state.stagnant_steps += 1
        elif stage_rank == self.state.prev_rank:
            if progress_fingerprint == self.state.prev_fingerprint:
                # Same rank AND identical failure fingerprint -> increment stagnation
                self.state.stagnant_steps += 1
            else:
                # Same rank BUT fingerprint changed (making progress within tier) -> reset stagnation
                self.state.stagnant_steps = 0
        else:
            # stage_rank > prev_rank but <= max_rank_seen (partial recovery)
            if progress_fingerprint == self.state.prev_fingerprint:
                self.state.stagnant_steps += 1
            else:
                self.state.stagnant_steps = 0

        self.state.prev_rank = stage_rank
        self.state.prev_fingerprint = progress_fingerprint

        if self.state.stagnant_steps >= self.state.stagnation_limit:
            return CircuitBreakerDecision(
                should_pause=True,
                reason="STAGNATION_DETECTED",
                message=(
                    f"Convergence stagnated for {self.state.stagnant_steps} consecutive step(s) "
                    f"at stage_rank={stage_rank}."
                ),
                stagnant_steps=self.state.stagnant_steps,
                max_rank_seen=max(0, self.state.max_rank_seen),
            )

        if round_num >= self.state.max_rounds:
            return CircuitBreakerDecision(
                should_pause=True,
                reason="MAX_ROUNDS_REACHED",
                message=f"Reached max_rounds budget ({self.state.max_rounds}).",
                stagnant_steps=self.state.stagnant_steps,
                max_rank_seen=max(0, self.state.max_rank_seen),
            )

        return CircuitBreakerDecision(
            should_pause=False,
            reason="CONTINUE",
            stagnant_steps=self.state.stagnant_steps,
            max_rank_seen=max(0, self.state.max_rank_seen),
        )

    def grant_resume_budget(self, extra_rounds: int = 3) -> None:
        """Reset stagnation counter and extend max_rounds when human resumes from pause."""
        if extra_rounds <= 0:
            raise ValueError("extra_rounds must be positive")
        self.state.stagnant_steps = 0
        self.state.max_rounds += extra_rounds

    def summary_dict(self) -> dict[str, int]:
        """Return structured observability metrics for circuit breaker health."""
        return {
            "max_rank_seen": max(0, self.state.max_rank_seen),
            "stagnant_steps": self.state.stagnant_steps,
            "max_rounds": self.state.max_rounds,
            "seen_tree_hashes_count": len(self.state.seen_tree_hashes),
        }
