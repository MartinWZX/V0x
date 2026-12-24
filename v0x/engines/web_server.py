"""Zero-dependency read-only built-in Web Server & SSE live monitoring dashboard."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from v0x import __version__
from v0x.core.schemas import SessionState, _assert_safe_relpath
from v0x.infra.cache_ledger import CacheLedger

_LAYER1_STATES: frozenset[str] = frozenset(
    {
        SessionState.INIT.value,
        SessionState.BROWNFIELD_REVERSING.value,
        SessionState.REFINING_DECOMPOSING.value,
        SessionState.AWAITING_HUMAN_REFINEMENT.value,
        SessionState.REFINING_DISTILLING.value,
    }
)

_STATE_PROGRESS_MAP: dict[str, int] = {
    SessionState.INIT.value: 4,
    SessionState.BROWNFIELD_REVERSING.value: 10,
    SessionState.REFINING_DECOMPOSING.value: 18,
    SessionState.AWAITING_HUMAN_REFINEMENT.value: 26,
    SessionState.REFINING_DISTILLING.value: 22,
    SessionState.BUILDING_GREENFIELD.value: 38,
    SessionState.EVOLVING_BROWNFIELD.value: 38,
    SessionState.TESTING_T1_FUNCTION.value: 48,
    SessionState.TESTING_T2_TYPE.value: 56,
    SessionState.TESTING_T3_CROSS_MODULE.value: 64,
    SessionState.TESTING_T4_MODULE.value: 72,
    SessionState.REVERSING_VN.value: 80,
    SessionState.JUDGING_SEMANTICS.value: 86,
    SessionState.TESTING_T5_E2E.value: 92,
    SessionState.PATCHING.value: 52,
    SessionState.ASSEMBLING_FINAL.value: 96,
    SessionState.COMPLETED.value: 100,
    SessionState.ABORTED.value: 0,
}

_ALLOWED_ARTIFACT_PREFIXES: tuple[str, ...] = (
    ".v0x/sessions/",
    "docs/v0x_audit/",
    "docs/bootstrap_audit/",
)

_DRAFT_NUM_RE = re.compile(r"draft_(\d+)\.html$")
_ROUND_NUM_RE = re.compile(r"round_(\d+)\.html$")


def _load_dashboard_html() -> str:
    return resources.files("v0x").joinpath("templates", "live_dashboard.html").read_text(encoding="utf-8")


def validate_artifact_relpath(project_root: Path, relpath: str) -> Path | None:
    """Validate that relpath is a safe, non-symlink HTML file inside allowed audit/session directories."""
    try:
        _assert_safe_relpath(relpath, "relpath")
    except ValueError:
        return None
    if not relpath.endswith(".html"):
        return None
    if not any(relpath.startswith(prefix) for prefix in _ALLOWED_ARTIFACT_PREFIXES):
        return None
    resolved_root = project_root.resolve(strict=False)
    candidate = resolved_root / relpath
    if candidate.is_symlink():
        return None
    resolved_cand = candidate.resolve(strict=False)
    if not resolved_cand.is_relative_to(resolved_root):
        return None
    if not resolved_cand.is_file():
        return None
    return resolved_cand


def _first_existing_rel(project_root: Path, candidates: list[str]) -> str | None:
    for rel in candidates:
        if validate_artifact_relpath(project_root, rel) is not None:
            return rel
    return None


def _compute_progress_percent(
    current_state: str,
    paused_from_state: str | None,
    readiness_score: int,
    stage_rank: int,
) -> int:
    effective_state = paused_from_state if current_state == SessionState.PAUSED_FOR_HUMAN.value and paused_from_state else current_state
    if effective_state == SessionState.COMPLETED.value:
        return 100
    if effective_state == SessionState.ABORTED.value:
        return 0
    if effective_state in _LAYER1_STATES:
        # Map readiness 0..100 into Layer 1 slice (6%..34%)
        base = _STATE_PROGRESS_MAP.get(effective_state, 10)
        return max(base, min(34, 8 + int(readiness_score * 0.26)))
    # Lower half (36%..98%)
    base = _STATE_PROGRESS_MAP.get(effective_state, 40)
    rank_boost = min(94, 36 + int(stage_rank * 8))
    return max(base, rank_boost)


def _published_audit_belongs_to_session(
    project_root: Path,
    audit_subdir: str,
    sid: str,
    cur_state: str,
) -> bool:
    """Return True iff docs/<audit_subdir> belongs to this COMPLETED session (prevents cross-session leakage)."""
    if cur_state != SessionState.COMPLETED.value:
        return False
    idx_path = project_root / audit_subdir / "index.html"
    if idx_path.is_file():
        try:
            text = idx_path.read_text(encoding="utf-8", errors="replace")
            m = re.search(r'"session_id"\s*:\s*"([^"]+)"', text)
            if m and m.group(1) != sid:
                return False
        except OSError:
            pass
    return True


def _discover_layer1_iterations(
    project_root: Path,
    sid: str,
    mode: str,
    payload: dict[str, Any],
    *,
    include_published_audit: bool = False,
) -> list[dict[str, Any]]:
    audit_subdir = "docs/bootstrap_audit" if mode == "self_bootstrap" else "docs/v0x_audit"
    session_dir = project_root / ".v0x" / "sessions" / sid
    items: list[dict[str, Any]] = []

    # 1) Optional brownfield baseline mindmap
    base_mm = _first_existing_rel(
        project_root,
        [
            str(payload.get("baseline_mindmap_relpath") or ""),
            f".v0x/sessions/{sid}/mindmap_baseline.html",
        ],
    )
    if base_mm:
        items.append(
            {
                "id": "baseline",
                "kind": "baseline",
                "label": "Baseline (Agent 1C)",
                "version_tag": "baseline",
                "mindmap_relpath": base_mm,
                "diff_relpath": None,
                "readiness_score": None,
                "blind_spots_count": None,
                "vertical_diff_count": 0,
                "horizontal_diff_count": 0,
                "status": "done",
            }
        )

    # 2) Draft rounds (1..k) from metadata + filesystem scan
    meta_by_round: dict[int, dict[str, Any]] = {}
    for m in payload.get("draft_diff_meta", []):
        if isinstance(m, dict) and "draft_round" in m:
            meta_by_round[int(m["draft_round"])] = m

    draft_nums: set[int] = set(meta_by_round.keys())
    if session_dir.is_dir():
        for p in session_dir.glob("dual_diff_draft_*.html"):
            match = _DRAFT_NUM_RE.search(p.name)
            if match:
                draft_nums.add(int(match.group(1)))
        for p in session_dir.glob("mindmap_draft_*.html"):
            match = _DRAFT_NUM_RE.search(p.name)
            if match:
                draft_nums.add(int(match.group(1)))

    pub_draft_dir = project_root / audit_subdir / "draft_diffs"
    if include_published_audit and pub_draft_dir.is_dir():
        for p in pub_draft_dir.glob("dual_diff_draft_*.html"):
            match = _DRAFT_NUM_RE.search(p.name)
            if match:
                draft_nums.add(int(match.group(1)))

    for k in sorted(draft_nums):
        meta = meta_by_round.get(k, {})
        diff_candidates = [
            str(meta.get("session_relpath") or ""),
            f".v0x/sessions/{sid}/dual_diff_draft_{k}.html",
        ]
        mm_candidates = [
            str(meta.get("mindmap_relpath") or ""),
            f".v0x/sessions/{sid}/mindmap_draft_{k}.html",
        ]
        if include_published_audit:
            diff_candidates.append(f"{audit_subdir}/draft_diffs/dual_diff_draft_{k}.html")
            mm_candidates.append(f"{audit_subdir}/draft_diffs/mindmap_draft_{k}.html")
        diff_rel = _first_existing_rel(project_root, diff_candidates)
        mm_rel = _first_existing_rel(project_root, mm_candidates)
        score = meta.get("readiness_score")
        items.append(
            {
                "id": f"draft-{k}",
                "kind": "draft",
                "draft_round": k,
                "label": f"Draft #{k}",
                "version_tag": str(meta.get("version_tag") or f"draft-{k}"),
                "mindmap_relpath": mm_rel,
                "diff_relpath": diff_rel,
                "readiness_score": score,
                "blind_spots_count": meta.get("blind_spots_count"),
                "vertical_diff_count": int(meta.get("vertical_diff_count", 0)),
                "horizontal_diff_count": int(meta.get("horizontal_diff_count", 0)),
                "status": "aligned" if score == 100 else "refining",
            }
        )

    # 3) Locked PRD v0 Blueprint
    v0_candidates = [
        str(payload.get("v0_mindmap_relpath") or ""),
        f".v0x/sessions/{sid}/v0_prd_mindmap.html",
    ]
    if include_published_audit:
        v0_candidates.insert(0, f"{audit_subdir}/v0_prd_mindmap.html")
    v0_mm = _first_existing_rel(project_root, v0_candidates)
    if v0_mm or payload.get("v0_prd"):
        items.append(
            {
                "id": "v0",
                "kind": "v0",
                "label": "PRD v0 (100% Locked)",
                "version_tag": "v0",
                "mindmap_relpath": v0_mm,
                "diff_relpath": None,
                "readiness_score": 100,
                "blind_spots_count": 0,
                "vertical_diff_count": 0,
                "horizontal_diff_count": 0,
                "status": "locked",
            }
        )

    return items


def _discover_layer2_iterations(
    project_root: Path,
    sid: str,
    mode: str,
    payload: dict[str, Any],
    round_history: list[Any],
    *,
    include_published_audit: bool = False,
) -> tuple[list[dict[str, Any]], str | None, str | None, str | None]:
    audit_subdir = "docs/bootstrap_audit" if mode == "self_bootstrap" else "docs/v0x_audit"
    session_dir = project_root / ".v0x" / "sessions" / sid
    items: list[dict[str, Any]] = []

    hist_by_round: dict[int, Any] = {int(r.round_num): r for r in round_history}
    round_mm_map = payload.get("round_mindmaps") if isinstance(payload.get("round_mindmaps"), dict) else {}

    round_nums: set[int] = set(hist_by_round.keys())
    for k_str in round_mm_map.keys():
        if str(k_str).isdigit():
            round_nums.add(int(k_str))

    if session_dir.is_dir():
        for p in session_dir.glob("dual_diff_round_*.html"):
            match = _ROUND_NUM_RE.search(p.name)
            if match:
                round_nums.add(int(match.group(1)))
        for p in session_dir.glob("mindmap_round_*.html"):
            match = _ROUND_NUM_RE.search(p.name)
            if match:
                round_nums.add(int(match.group(1)))

    pub_rounds_dir = project_root / audit_subdir / "code_rounds"
    if include_published_audit and pub_rounds_dir.is_dir():
        for p in pub_rounds_dir.glob("dual_diff_round_*.html"):
            match = _ROUND_NUM_RE.search(p.name)
            if match:
                round_nums.add(int(match.group(1)))

    for rnum in sorted(round_nums):
        rep = hist_by_round.get(rnum)
        diff_candidates = [f".v0x/sessions/{sid}/dual_diff_round_{rnum}.html"]
        mm_candidates = [
            str(round_mm_map.get(str(rnum)) or ""),
            f".v0x/sessions/{sid}/mindmap_round_{rnum}.html",
        ]
        if include_published_audit:
            diff_candidates.append(f"{audit_subdir}/code_rounds/dual_diff_round_{rnum}.html")
            mm_candidates.append(f"{audit_subdir}/code_rounds/mindmap_round_{rnum}.html")
        diff_rel = _first_existing_rel(project_root, diff_candidates)
        mm_rel = _first_existing_rel(project_root, mm_candidates)
        stage_rank = int(rep.stage_rank) if rep is not None else 0
        is_conv = bool(rep.is_converged) if rep is not None else False
        fast_fail = bool(rep.fast_fail_triggered) if rep is not None else False
        failed_tier = rep.failed_tier.value if (rep is not None and rep.failed_tier is not None) else None
        v_cnt = len(rep.vertical_diff_vs_anchor) if rep is not None else 0
        h_cnt = len(rep.horizontal_diff_vs_prev) if rep is not None else 0
        status = "converged" if is_conv else ("fast_fail" if fast_fail else ("in_progress" if rep is None else "diff"))
        items.append(
            {
                "id": f"round-{rnum}",
                "kind": "round",
                "round_num": rnum,
                "label": f"Round v{rnum}",
                "version_tag": f"v{rnum}",
                "mindmap_relpath": mm_rel,
                "diff_relpath": diff_rel,
                "stage_rank": stage_rank,
                "is_converged": is_conv,
                "fast_fail_triggered": fast_fail,
                "failed_tier": failed_tier,
                "vertical_diff_count": v_cnt,
                "horizontal_diff_count": h_cnt,
                "status": status,
            }
        )

    final_diff_candidates = [f".v0x/sessions/{sid}/dual_diff_vn_final.html"]
    final_mm_candidates: list[str] = []
    if include_published_audit:
        final_diff_candidates.insert(0, f"{audit_subdir}/code_rounds/dual_diff_vn_final.html")
        final_mm_candidates.extend([str(payload.get("final_mindmap_relpath") or ""), f"{audit_subdir}/mindmap.html"])
    final_diff = _first_existing_rel(project_root, final_diff_candidates)
    final_mm = _first_existing_rel(project_root, final_mm_candidates)
    timeline_rel = _first_existing_rel(project_root, [f"{audit_subdir}/index.html"]) if include_published_audit else None

    if final_mm or final_diff:
        items.append(
            {
                "id": "final-vn",
                "kind": "final",
                "label": "Final vn (Converged)",
                "version_tag": "vn",
                "mindmap_relpath": final_mm,
                "diff_relpath": final_diff,
                "stage_rank": 7,
                "is_converged": True,
                "fast_fail_triggered": False,
                "failed_tier": None,
                "vertical_diff_count": 0,
                "horizontal_diff_count": 0,
                "status": "converged",
            }
        )

    return items, final_mm, final_diff, timeline_rel


def build_session_snapshot(project_root: Path, session_id: str | None = None) -> dict[str, Any]:
    """Build a strictly read-only, privacy-safe JSON snapshot of project & session state."""
    resolved_root = Path(project_root).resolve(strict=False)
    db_path = resolved_root / ".v0x" / "ledger.db"
    default_project_name = resolved_root.name or "v0x-project"

    if not db_path.is_file():
        return {
            "ok": True,
            "version": __version__,
            "read_only": True,
            "project_name": default_project_name,
            "has_session": False,
            "sessions": [],
            "cache_stats": {
                "sessions": 0,
                "dispatches": 0,
                "test_cache": 0,
                "sandbox_receipts": 0,
                "round_history": 0,
            },
            "session": None,
        }

    ledger = CacheLedger(db_path, read_only=True)
    all_rows = ledger.list_sessions(limit=50)
    cache_stats = ledger.get_cache_stats()

    session_summaries: list[dict[str, Any]] = []
    for r in all_rows:
        p = r.get("payload", {})
        prd_obj = p.get("v0_prd") or p.get("proposed_prd") or p.get("baseline_prd") or {}
        session_summaries.append(
            {
                "session_id": str(r["session_id"]),
                "mode": str(r["mode"]),
                "current_state": str(r["current_state"]),
                "round_num": int(r["round_num"]),
                "state_seq": int(r["state_seq"]),
                "updated_at": str(r["updated_at"]),
                "project_name": str(prd_obj.get("project_name") or default_project_name),
            }
        )

    if not all_rows:
        return {
            "ok": True,
            "version": __version__,
            "read_only": True,
            "project_name": default_project_name,
            "has_session": False,
            "sessions": [],
            "cache_stats": cache_stats,
            "session": None,
        }

    target_row: dict[str, Any] | None = None
    if session_id:
        for r in all_rows:
            if str(r["session_id"]) == session_id:
                target_row = r
                break
        if target_row is None:
            target_row = ledger.get_session(session_id)
    if target_row is None:
        target_row = all_rows[0]

    sid = str(target_row["session_id"])
    mode = str(target_row["mode"])
    cur_state = str(target_row["current_state"])
    paused_from = str(target_row["paused_from_state"]) if target_row.get("paused_from_state") else None
    round_num = int(target_row["round_num"])
    state_seq = int(target_row["state_seq"])
    payload = target_row.get("payload", {}) if isinstance(target_row.get("payload"), dict) else {}

    prd_obj = payload.get("v0_prd") or payload.get("proposed_prd") or payload.get("baseline_prd") or {}
    project_name = str(prd_obj.get("project_name") or default_project_name)
    readiness_score = int(payload.get("latest_readiness_score", 0))
    blind_spots = payload.get("latest_blind_spots", []) if isinstance(payload.get("latest_blind_spots"), list) else []

    round_history = ledger.list_round_history(sid)
    dispatches = ledger.list_dispatches_for_session(
        sid,
        limit=150,
        dispatch_meta=payload.get("dispatch_meta", {}) if isinstance(payload.get("dispatch_meta"), dict) else {},
    )
    receipts = ledger.list_receipts_for_session(sid, limit=150)

    cb_raw = payload.get("circuit_breaker") if isinstance(payload.get("circuit_breaker"), dict) else {}
    latest_stage_rank = 7 if cur_state == SessionState.COMPLETED.value else (
        int(round_history[-1].stage_rank) if round_history else int(cb_raw.get("max_rank_seen", 0))
    )

    audit_subdir = "docs/bootstrap_audit" if mode == "self_bootstrap" else "docs/v0x_audit"
    include_pub = _published_audit_belongs_to_session(resolved_root, audit_subdir, sid, cur_state)
    layer1_items = _discover_layer1_iterations(
        resolved_root, sid, mode, payload, include_published_audit=include_pub
    )
    layer2_items, final_mm, final_diff, timeline_rel = _discover_layer2_iterations(
        resolved_root, sid, mode, payload, round_history, include_published_audit=include_pub
    )

    # Pick latest mindmap & diff across both layers for auto-follow
    latest_mm: str | None = None
    latest_diff: str | None = None
    for item in reversed(layer2_items):
        if latest_mm is None and item.get("mindmap_relpath"):
            latest_mm = item["mindmap_relpath"]
        if latest_diff is None and item.get("diff_relpath"):
            latest_diff = item["diff_relpath"]
    for item in reversed(layer1_items):
        if latest_mm is None and item.get("mindmap_relpath"):
            latest_mm = item["mindmap_relpath"]
        if latest_diff is None and item.get("diff_relpath"):
            latest_diff = item["diff_relpath"]

    hits = int(payload.get("post_round_1_cache_hits", 0))
    checks = int(payload.get("post_round_1_total_checks", 0))
    cache_ratio = 0.0 if checks == 0 else round(hits / checks, 4)

    if cur_state == SessionState.COMPLETED.value:
        layer = "completed"
    elif cur_state == SessionState.ABORTED.value:
        layer = "aborted"
    elif cur_state in _LAYER1_STATES or (
        cur_state == SessionState.PAUSED_FOR_HUMAN.value and paused_from in _LAYER1_STATES
    ):
        layer = "layer1"
    else:
        layer = "layer2"

    progress_pct = _compute_progress_percent(cur_state, paused_from, readiness_score, latest_stage_rank)
    pending_count = sum(1 for d in dispatches if d.get("status") == "PENDING")

    hp_raw = payload.get("hyperparams") if isinstance(payload.get("hyperparams"), dict) else {}
    mod_stab = payload.get("module_stability") if isinstance(payload.get("module_stability"), dict) else {}
    freeze_status_list = [
        mod_stab[mid]
        for mid in sorted(mod_stab.keys())
        if isinstance(mod_stab[mid], dict)
    ]

    return {
        "ok": True,
        "version": __version__,
        "read_only": True,
        "project_name": project_name,
        "has_session": True,
        "sessions": session_summaries,
        "cache_stats": cache_stats,
        "session": {
            "session_id": sid,
            "mode": mode,
            "target_branch": str(target_row["target_branch"]),
            "current_state": cur_state,
            "sub_phase": target_row.get("sub_phase"),
            "paused_from_state": paused_from,
            "round_num": round_num,
            "state_seq": state_seq,
            "updated_at": str(target_row["updated_at"]),
            "raw_goal": str(payload.get("raw_goal") or ""),
            "target_languages": list(payload.get("target_languages") or []),
            "hyperparams": {
                "alignment_threshold": float(hp_raw.get("alignment_threshold", 98.0)),
                "max_rounds": int(hp_raw.get("max_rounds", 6)),
                "stagnation_limit": int(hp_raw.get("stagnation_limit", 2)),
                "freeze_consecutive_rounds": int(hp_raw.get("freeze_consecutive_rounds", 2)),
            },
            "alignment_score": float(payload.get("latest_alignment_score", 0.0)),
            "field_alignment_stats": payload.get("latest_field_alignment_stats"),
            "adjacent_steady_state": bool(payload.get("latest_adjacent_steady_state", False)),
            "frozen_module_ids": list(payload.get("frozen_module_ids") or []),
            "module_freeze_status": freeze_status_list,
            "frozen_pure_code_sha256": str(payload.get("frozen_pure_code_sha256") or ""),
            "archived_tests_relpath": payload.get("archived_tests_relpath"),
            "layer": layer,
            "progress_percent": progress_pct,
            "stage_rank": latest_stage_rank,
            "draft_round": int(payload.get("draft_round", 1)),
            "readiness_score": readiness_score,
            "blind_spots": blind_spots,
            "v0_locked": bool(payload.get("v0_prd")),
            "requires_human_decision": cur_state in (
                SessionState.AWAITING_HUMAN_REFINEMENT.value,
                SessionState.PAUSED_FOR_HUMAN.value,
            ),
            "paused_reason": payload.get("paused_reason"),
            "paused_failure_log": str(payload.get("paused_failure_log") or "")[:1000],
            "circuit_breaker": {
                "stagnant_steps": int(cb_raw.get("stagnant_steps", 0)),
                "max_rank_seen": int(cb_raw.get("max_rank_seen", 0)),
                "max_rounds": int(cb_raw.get("max_rounds", 6)),
                "stagnation_limit": int(cb_raw.get("stagnation_limit", 2)),
            },
            "post_round_1_cache_hits": hits,
            "post_round_1_total_checks": checks,
            "cache_hit_ratio": cache_ratio,
            "pending_dispatches_count": pending_count,
            "layer1_iterations": layer1_items,
            "layer2_iterations": layer2_items,
            "latest_mindmap_relpath": latest_mm,
            "latest_diff_relpath": latest_diff,
            "final_mindmap_relpath": final_mm,
            "final_diff_relpath": final_diff,
            "timeline_relpath": timeline_rel,
            "dispatches": dispatches,
            "sandbox_receipts": receipts,
        },
    }


class _V0xHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        project_root: Path,
        *,
        poll_interval: float = 0.5,
        default_lang: str = "en",
    ) -> None:
        self.project_root = Path(project_root).resolve(strict=False)
        self.poll_interval = max(0.1, float(poll_interval))
        self.default_lang = default_lang if default_lang in ("en", "zh") else "en"
        self.stop_event = threading.Event()
        super().__init__(server_address, _V0xDashboardRequestHandler)


class _V0xDashboardRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _V0xHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep stdout/stderr clean (especially important for CLI --json / MCP stdio)
        return

    def _send_bytes(
        self,
        body: bytes,
        *,
        status: int = HTTPStatus.OK,
        content_type: str = "application/json; charset=utf-8",
        head_only: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _send_json(self, obj: Any, *, status: int = HTTPStatus.OK, head_only: bool = False) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(raw, status=status, content_type="application/json; charset=utf-8", head_only=head_only)

    def _reject_write_method(self) -> None:
        self._send_json(
            {
                "ok": False,
                "code": "READ_ONLY_DASHBOARD",
                "message": "V0x web dashboard is strictly read-only; decisions must be submitted via AI chat/CLI.",
            },
            status=HTTPStatus.METHOD_NOT_ALLOWED,
        )

    def do_POST(self) -> None:
        self._reject_write_method()

    def do_PUT(self) -> None:
        self._reject_write_method()

    def do_DELETE(self) -> None:
        self._reject_write_method()

    def do_PATCH(self) -> None:
        self._reject_write_method()

    def do_HEAD(self) -> None:
        self._handle_read(head_only=True)

    def do_GET(self) -> None:
        self._handle_read(head_only=False)

    def _handle_read(self, *, head_only: bool) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            html = _load_dashboard_html().replace(
                "__V0X_DEFAULT_LANG__",
                self.server.default_lang,
            )
            self._send_bytes(
                html.encode("utf-8"),
                status=HTTPStatus.OK,
                content_type="text/html; charset=utf-8",
                head_only=head_only,
            )
            return

        if path == "/api/health":
            self._send_json(
                {
                    "ok": True,
                    "version": __version__,
                    "read_only": True,
                    "project_name": self.server.project_root.name or "v0x-project",
                },
                head_only=head_only,
            )
            return

        if path == "/api/sessions":
            snap = build_session_snapshot(self.server.project_root)
            self._send_json(
                {
                    "ok": True,
                    "project_name": snap["project_name"],
                    "sessions": snap["sessions"],
                    "cache_stats": snap["cache_stats"],
                    "latest_session_id": snap["sessions"][0]["session_id"] if snap["sessions"] else None,
                },
                head_only=head_only,
            )
            return

        if path == "/api/snapshot":
            sid = qs.get("session_id", [None])[0]
            snap = build_session_snapshot(self.server.project_root, session_id=sid)
            self._send_json(snap, head_only=head_only)
            return

        if path.startswith("/api/session/"):
            sid = path[len("/api/session/") :].strip("/")
            if not sid:
                self._send_json({"ok": False, "code": "MISSING_SESSION_ID"}, status=HTTPStatus.BAD_REQUEST, head_only=head_only)
                return
            snap = build_session_snapshot(self.server.project_root, session_id=sid)
            self._send_json(snap, head_only=head_only)
            return

        if path == "/api/artifact":
            rel = qs.get("relpath", [""])[0]
            if not rel:
                self._send_json({"ok": False, "code": "MISSING_RELPATH"}, status=HTTPStatus.BAD_REQUEST, head_only=head_only)
                return
            resolved = validate_artifact_relpath(self.server.project_root, rel)
            if resolved is None:
                # Distinguish unsafe path vs missing file cleanly
                try:
                    _assert_safe_relpath(rel, "relpath")
                    allowed_prefix = rel.endswith(".html") and any(
                        rel.startswith(p) for p in _ALLOWED_ARTIFACT_PREFIXES
                    )
                except ValueError:
                    allowed_prefix = False
                status = HTTPStatus.NOT_FOUND if allowed_prefix else HTTPStatus.FORBIDDEN
                self._send_json(
                    {"ok": False, "code": "ARTIFACT_NOT_FOUND" if allowed_prefix else "ARTIFACT_PATH_FORBIDDEN"},
                    status=status,
                    head_only=head_only,
                )
                return
            self._send_bytes(
                resolved.read_bytes(),
                status=HTTPStatus.OK,
                content_type="text/html; charset=utf-8",
                head_only=head_only,
            )
            return

        if path == "/api/events":
            if head_only:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
            sid = qs.get("session_id", [None])[0]
            self._serve_sse(session_id=sid)
            return

        self._send_json({"ok": False, "code": "NOT_FOUND"}, status=HTTPStatus.NOT_FOUND, head_only=head_only)

    def _serve_sse(self, *, session_id: str | None) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        last_hash = ""
        last_ping = time.monotonic()
        try:
            while not self.server.stop_event.is_set():
                snap = build_session_snapshot(self.server.project_root, session_id=session_id)
                payload_str = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
                digest = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()
                now = time.monotonic()
                if digest != last_hash:
                    msg = f"event: snapshot\ndata: {payload_str}\n\n".encode("utf-8")
                    self.wfile.write(msg)
                    self.wfile.flush()
                    last_hash = digest
                    last_ping = now
                elif now - last_ping >= 15.0:
                    self.wfile.write(b"event: heartbeat\ndata: {}\n\n")
                    self.wfile.flush()
                    last_ping = now
                self.server.stop_event.wait(timeout=self.server.poll_interval)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return


class V0xDashboardServer:
    """Lifecycle manager for the built-in read-only V0x live monitoring web server."""

    def __init__(
        self,
        project_root: Path,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
        poll_interval: float = 0.5,
        default_lang: str = "en",
    ) -> None:
        self.project_root = Path(project_root).resolve(strict=False)
        self.host = host
        self.requested_port = int(port)
        self.poll_interval = float(poll_interval)
        self.default_lang = default_lang if default_lang in ("en", "zh") else "en"
        self._httpd: _V0xHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._httpd is None:
            return self.requested_port
        return int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> str:
        """Start the HTTP/SSE server in a background daemon thread and return its base URL."""
        if self._httpd is not None:
            return self.url
        self._httpd = _V0xHTTPServer(
            (self.host, self.requested_port),
            self.project_root,
            poll_interval=self.poll_interval,
            default_lang=self.default_lang,
        )
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="v0x-dashboard-server",
            daemon=True,
        )
        self._thread.start()
        return self.url

    def serve_forever(self) -> None:
        """Run the server in the foreground until KeyboardInterrupt or stop()."""
        if self._httpd is None:
            self._httpd = _V0xHTTPServer(
                (self.host, self.requested_port),
                self.project_root,
                poll_interval=self.poll_interval,
                default_lang=self.default_lang,
            )
        try:
            self._httpd.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self) -> None:
        """Gracefully terminate active SSE streams and close the listening socket."""
        httpd = self._httpd
        if httpd is None:
            return
        self._httpd = None
        httpd.stop_event.set()
        try:
            httpd.shutdown()
        except Exception:
            pass
        try:
            httpd.server_close()
        except Exception:
            pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def __enter__(self) -> V0xDashboardServer:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()
