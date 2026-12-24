"""Zero-LLM-SDK pluggable sub-agent drivers (stdlib urllib HTTP, local CLI, deterministic mock)."""

from __future__ import annotations

from abc import ABC, abstractmethod
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable, Sequence
import urllib.error
import urllib.request

from v0x.core.schemas import (
    BoundarySpec,
    BuildManifest,
    ClarifyingQuestion,
    FinalAssemblyOutput,
    FunctionSpec,
    MindmapNodeMeta,
    MockInspectionResult,
    ModuleReverseOutput,
    ModuleSpec,
    PRDSpec,
    PatchCommitReport,
    ReviewOutput,
    SandboxExecutionReceipt,
    SemanticJudgmentBatch,
    SemanticJudgmentItem,
    SemanticVerdict,
    SubAgentDispatchPacket,
    SubAgentRole,
    TestCaseExecution,
    TestTier,
    TierTestReport,
    _assert_safe_relpath,
)
from v0x.engines.test_runner import SandboxError
from v0x.infra.ast_indexer import index_repository_ast

SandboxExecutor = Callable[..., SandboxExecutionReceipt]
_MAX_SANDBOX_TURNS = 6


class DriverError(RuntimeError):
    """Structured error raised when a sub-agent driver cannot be resolved or invoked."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def _extract_balanced_json_after(text: str, marker: str) -> Any | None:
    """Parse nested JSON array/object after `marker` using balanced bracket counting (Invariant #26)."""
    idx = text.find(marker)
    if idx == -1:
        return None
    rest = text[idx + len(marker) :]
    start = -1
    open_ch = ""
    close_ch = ""
    for pos, ch in enumerate(rest):
        if ch in ("[", "{"):
            start = pos
            open_ch = ch
            close_ch = "]" if ch == "[" else "}"
            break
    if start == -1:
        return None

    depth = 0
    in_str = False
    escaped = False
    for pos in range(start, len(rest)):
        ch = rest[pos]
        if escaped:
            escaped = False
            continue
        if in_str:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                candidate = rest[start : pos + 1]
                try:
                    return json.loads(candidate)
                except json.JSONDecodeError:
                    return None
    return None


def _strip_code_fences(raw: str) -> str:
    txt = raw.strip()
    if txt.startswith("```"):
        lines = txt.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            return "\n".join(lines[1:-1]).strip()
    return txt


def _apply_jailed_file_ops(
    project_root: Path,
    workspace_relpath: str,
    file_writes: dict[str, str],
    file_deletes: Sequence[str] = (),
) -> None:
    """Apply driver-supplied file_writes and file_deletes strictly jailed within workspace_relpath."""
    ws_root = (project_root.resolve(strict=False) / workspace_relpath).resolve(strict=False)
    for rel, content in file_writes.items():
        try:
            _assert_safe_relpath(rel, "驱动写入文件")
        except ValueError as exc:
            raise DriverError("DRIVER_PATH_ESCAPE_BLOCKED", f"Blocked escaping file write: {rel!r} ({exc})") from exc
        if any(seg == ".git" for seg in rel.replace("\\", "/").split("/")):
            raise DriverError("DRIVER_PATH_ESCAPE_BLOCKED", f"Blocked write inside .git: {rel!r}")
        target = (ws_root / rel).resolve(strict=False)
        if not target.is_relative_to(ws_root):
            raise DriverError("DRIVER_PATH_ESCAPE_BLOCKED", f"Blocked escaping file write: {rel!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8", newline="\n")

    for rel in file_deletes:
        try:
            _assert_safe_relpath(rel, "驱动删除文件")
        except ValueError as exc:
            raise DriverError("DRIVER_PATH_ESCAPE_BLOCKED", f"Blocked escaping file delete: {rel!r} ({exc})") from exc
        if any(seg == ".git" for seg in rel.replace("\\", "/").split("/")):
            raise DriverError("DRIVER_PATH_ESCAPE_BLOCKED", f"Blocked delete inside .git: {rel!r}")
        candidate = ws_root / rel
        if candidate.is_symlink():
            raise DriverError("DRIVER_PATH_ESCAPE_BLOCKED", f"Blocked symlink delete: {rel!r}")
        target = candidate.resolve(strict=False)
        if not target.is_relative_to(ws_root):
            raise DriverError("DRIVER_PATH_ESCAPE_BLOCKED", f"Blocked escaping file delete: {rel!r}")
        if target.is_file():
            target.unlink()


def _apply_jailed_file_writes(
    project_root: Path,
    workspace_relpath: str,
    file_writes: dict[str, str],
) -> None:
    """Backward-compatible wrapper applying file_writes strictly jailed within workspace_relpath."""
    _apply_jailed_file_ops(project_root, workspace_relpath, file_writes)


def _build_driver_envelope_note(packet: SubAgentDispatchPacket) -> str:
    """Build envelope & compact expected JSON Schema instructions shared by HTTP and CLI drivers."""
    parts: list[str] = []
    if packet.write_mode != "read_only":
        parts.append(
            "\nIf you need to write or delete files inside the workspace, return a JSON object "
            '{"file_writes": {"relpath": "content"}, "file_deletes": ["relpath"], "artifact": <schema_json>}; '
            "otherwise return the schema JSON directly."
        )
    elif packet.agent_role == SubAgentRole.AGENT_3_TIERED_TESTER:
        parts.append(
            "\nTo run a verification command in the sandbox first, return "
            '{"sandbox_command": "<cmd>", "ephemeral_test_files": {...}, "build_command": null}; '
            "you will receive the receipt (or sandbox_error) and may run another command or output the final TierTestReport JSON."
        )
    if packet.expected_json_schema:
        compact_schema = json.dumps(
            packet.expected_json_schema,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        parts.append(f"\nExpected JSON Schema ({packet.expected_schema_name}):\n{compact_schema}")
    return "".join(parts)


class BaseSubAgentDriver(ABC):
    """Abstract zero-LLM-SDK sub-agent execution driver."""

    driver_name: str

    @abstractmethod
    def execute_dispatch(
        self,
        packet: SubAgentDispatchPacket,
        *,
        project_root: Path,
        run_sandbox_fn: SandboxExecutor,
    ) -> str:
        """Execute a cold-start SubAgentDispatchPacket and return JSON string for submit_artifact."""


class OpenAICompatHTTPDriver(BaseSubAgentDriver):
    """Stdlib urllib OpenAI-compatible HTTP driver with HTTP 400/422 response_format downgrade."""

    driver_name = "http"

    def __init__(
        self,
        *,
        api_base: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout_sec: int = 120,
    ) -> None:
        self.api_base = (api_base or os.environ.get("V0X_API_BASE") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("V0X_API_KEY", "")
        self.model = model or os.environ.get("V0X_MODEL") or "gpt-4o-mini"
        self.timeout_sec = timeout_sec

    def _post_chat(self, messages: list[dict[str, str]], *, use_json_format: bool) -> str:
        url = f"{self.api_base}/chat/completions"
        body: dict[str, Any] = {
            "model": self.model,
            "temperature": 0,
            "messages": messages,
        }
        if use_json_format:
            body["response_format"] = {"type": "json_object"}
        data = json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                resp_text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            status_code = exc.code
            exc.close()
            # Invariant #16: downgrade automatically on HTTP 400/422 when response_format is rejected
            if use_json_format and status_code in (400, 422):
                return self._post_chat(messages, use_json_format=False)
            raise DriverError("HTTP_DRIVER_ERROR", f"HTTP {status_code} from {url}") from exc
        except urllib.error.URLError as exc:
            raise DriverError("HTTP_DRIVER_UNREACHABLE", f"Failed to reach {url}: {exc.reason}") from exc

        try:
            parsed_resp = json.loads(resp_text)
            return str(parsed_resp["choices"][0]["message"]["content"])
        except (json.JSONDecodeError, KeyError, IndexError, TypeError):
            # Invariant #16: NEVER crash autopilot on malformed JSON; hand raw string to state machine for self-healing retry!
            return resp_text

    def execute_dispatch(
        self,
        packet: SubAgentDispatchPacket,
        *,
        project_root: Path,
        run_sandbox_fn: SandboxExecutor,
    ) -> str:
        extra_envelope_note = _build_driver_envelope_note(packet)
        retry_note = (
            f"\n\n[PREVIOUS VALIDATION ERRORS]\n{json.dumps(packet.previous_validation_errors, ensure_ascii=False)}"
            if packet.previous_validation_errors
            else ""
        )
        messages = [
            {"role": "system", "content": packet.system_prompt + extra_envelope_note},
            {"role": "user", "content": packet.user_prompt + retry_note},
        ]

        raw_content = _strip_code_fences(self._post_chat(messages, use_json_format=True))
        for _turn in range(_MAX_SANDBOX_TURNS + 1):
            try:
                obj = json.loads(raw_content)
            except json.JSONDecodeError:
                # Invariant #16: pass malformed JSON untouched to V0xStateMachine._reject_dispatch for self-healing retry
                return raw_content

            if not isinstance(obj, dict):
                return raw_content

            if packet.write_mode != "read_only" and (
                isinstance(obj.get("file_writes"), dict) or isinstance(obj.get("file_deletes"), list)
            ):
                file_writes = (
                    {str(k): str(v) for k, v in obj["file_writes"].items()}
                    if isinstance(obj.get("file_writes"), dict)
                    else {}
                )
                file_deletes = (
                    [str(p) for p in obj["file_deletes"]]
                    if isinstance(obj.get("file_deletes"), list)
                    else []
                )
                _apply_jailed_file_ops(
                    project_root,
                    packet.execution_workspace_relpath,
                    file_writes,
                    file_deletes,
                )
                if "artifact" in obj:
                    return json.dumps(obj["artifact"], ensure_ascii=False)
                return raw_content

            if (
                packet.agent_role == SubAgentRole.AGENT_3_TIERED_TESTER
                and isinstance(obj.get("sandbox_command"), str)
                and _turn < _MAX_SANDBOX_TURNS
            ):
                try:
                    rcpt = run_sandbox_fn(
                        session_id=packet.session_id,
                        dispatch_id=packet.dispatch_id,
                        command=obj["sandbox_command"],
                        ephemeral_test_files=obj.get("ephemeral_test_files"),
                        build_command=obj.get("build_command"),
                    )
                    feedback = (
                        "SandboxExecutionReceipt:\n"
                        + rcpt.model_dump_json(indent=2)
                        + "\nRun another sandbox command if needed, or output the final TierTestReport pure JSON."
                    )
                except SandboxError as exc:
                    feedback = (
                        "sandbox_error:\n"
                        + json.dumps(
                            {"sandbox_error": {"code": exc.code, "message": exc.message}},
                            ensure_ascii=False,
                        )
                        + "\nFix the command and retry, or output the final TierTestReport pure JSON."
                    )
                messages.append({"role": "assistant", "content": raw_content})
                messages.append({"role": "user", "content": feedback})
                raw_content = _strip_code_fences(self._post_chat(messages, use_json_format=True))
                continue

            return raw_content

        return raw_content


class LocalCLIDriver(BaseSubAgentDriver):
    """Shell-free stateless subprocess driver invoking `claude` or `codex` CLI with hard cwd/env isolation."""

    _BLACKBOX_ROLES: frozenset[SubAgentRole] = frozenset(
        {
            SubAgentRole.AGENT_1A_DECOMPOSER,
            SubAgentRole.AGENT_1B_DISTILLER,
            SubAgentRole.AGENT_5_SEMANTIC_JUDGE,
        }
    )
    _PURE_READ_ROLES: frozenset[SubAgentRole] = frozenset(
        {
            SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE,
            SubAgentRole.AGENT_4_PURE_CODE_REVERSE,
            SubAgentRole.AGENT_3_TIERED_TESTER,
        }
    )

    def __init__(self, cli_kind: str = "claude", *, timeout_sec: int = 180) -> None:
        self.cli_kind = cli_kind
        self.driver_name = f"{cli_kind}-cli"
        self.timeout_sec = timeout_sec

    def _resolve_jailed_cwd(
        self,
        packet: SubAgentDispatchPacket,
        project_root: Path,
    ) -> tuple[Path, Path | None]:
        """Physically lock subprocess cwd to the minimal authorized directory (never dirty project_root)."""
        is_blackbox_l5 = (
            packet.agent_role == SubAgentRole.AGENT_3_TIERED_TESTER
            and (
                packet.test_window == "5C_BLACKBOX_E2E"
                or "T5_PROJECT_E2E" in packet.system_prompt
            )
        )
        if packet.agent_role in self._BLACKBOX_ROLES or is_blackbox_l5:
            tmp_dir = Path(tempfile.mkdtemp(prefix="v0x-cli-jail-")).resolve(strict=False)
            return tmp_dir, tmp_dir

        ws_rel = packet.execution_workspace_relpath.replace("\\", "/")
        candidate = (project_root.resolve(strict=False) / ws_rel).resolve(strict=False)
        if packet.agent_role in self._PURE_READ_ROLES:
            if "/pure/" in f"/{ws_rel}" and candidate.is_dir():
                return candidate, None
            tmp_dir = Path(tempfile.mkdtemp(prefix="v0x-cli-jail-")).resolve(strict=False)
            return tmp_dir, tmp_dir

        # Write roles (Agent 2, 6, 7): strictly lock cwd to isolated worktree directory
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate, None

    def _build_isolated_env(self, cwd: Path) -> dict[str, str]:
        env = os.environ.copy()
        env["GIT_CEILING_DIRECTORIES"] = str(cwd.parent)
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        env["CODEX_DISABLE_PROJECT_DOC"] = "1"
        return env

    def _invoke_cli(self, prompt: str, *, project_root: Path | None = None, cwd: Path | None = None) -> str:
        exe = shutil.which(self.cli_kind)
        if not exe:
            raise DriverError("LOCAL_CLI_NOT_FOUND", f"Local CLI binary {self.cli_kind!r} not found in PATH.")
        locked_cwd = (cwd or project_root or Path.cwd()).resolve(strict=False)
        env = self._build_isolated_env(locked_cwd)
        if self.cli_kind == "claude":
            cmd = [exe, "-p", "--no-session-persistence", "--setting-sources", "", prompt]
            fallback_cmd = [exe, "-p", prompt]
        else:
            cmd = [exe, "exec", "--ephemeral", "--skip-git-repo-check", prompt]
            fallback_cmd = [exe, "exec", prompt]

        proc = subprocess.run(
            cmd,
            cwd=str(locked_cwd),
            env=env,
            shell=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.timeout_sec,
            check=False,
        )
        stderr_lower = (proc.stderr or "").lower()
        if proc.returncode != 0 and any(
            tok in stderr_lower for tok in ("unknown option", "unrecognized", "unexpected argument")
        ):
            proc = subprocess.run(
                fallback_cmd,
                cwd=str(locked_cwd),
                env=env,
                shell=False,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_sec,
                check=False,
            )
        out = _strip_code_fences(proc.stdout)
        if proc.returncode != 0 and not out.strip():
            raise DriverError(
                "LOCAL_CLI_FAILED",
                f"{self.cli_kind} exited {proc.returncode}: {proc.stderr.strip()[:500]}",
            )
        return out

    def execute_dispatch(
        self,
        packet: SubAgentDispatchPacket,
        *,
        project_root: Path,
        run_sandbox_fn: SandboxExecutor,
    ) -> str:
        envelope_note = _build_driver_envelope_note(packet)
        retry_note = (
            f"\n\n[PREVIOUS VALIDATION ERRORS]\n{json.dumps(packet.previous_validation_errors, ensure_ascii=False)}"
            if packet.previous_validation_errors
            else ""
        )
        transcript = f"{packet.system_prompt}{envelope_note}\n\n{packet.user_prompt}{retry_note}"
        jailed_cwd, cleanup_dir = self._resolve_jailed_cwd(packet, project_root)
        try:
            raw_content = self._invoke_cli(transcript, cwd=jailed_cwd)

            for _turn in range(_MAX_SANDBOX_TURNS + 1):
                try:
                    obj = json.loads(raw_content)
                except json.JSONDecodeError:
                    return raw_content

                if not isinstance(obj, dict):
                    return raw_content

                if packet.write_mode != "read_only" and (
                    isinstance(obj.get("file_writes"), dict) or isinstance(obj.get("file_deletes"), list)
                ):
                    file_writes = (
                        {str(k): str(v) for k, v in obj["file_writes"].items()}
                        if isinstance(obj.get("file_writes"), dict)
                        else {}
                    )
                    file_deletes = (
                        [str(p) for p in obj["file_deletes"]]
                        if isinstance(obj.get("file_deletes"), list)
                        else []
                    )
                    _apply_jailed_file_ops(
                        project_root,
                        packet.execution_workspace_relpath,
                        file_writes,
                        file_deletes,
                    )
                    if "artifact" in obj:
                        return json.dumps(obj["artifact"], ensure_ascii=False)
                    return raw_content

                if (
                    packet.agent_role == SubAgentRole.AGENT_3_TIERED_TESTER
                    and isinstance(obj.get("sandbox_command"), str)
                    and _turn < _MAX_SANDBOX_TURNS
                ):
                    try:
                        rcpt = run_sandbox_fn(
                            session_id=packet.session_id,
                            dispatch_id=packet.dispatch_id,
                            command=obj["sandbox_command"],
                            ephemeral_test_files=obj.get("ephemeral_test_files"),
                            build_command=obj.get("build_command"),
                        )
                        feedback = (
                            "SandboxExecutionReceipt:\n"
                            + rcpt.model_dump_json(indent=2)
                            + "\nRun another sandbox command if needed, or output the final TierTestReport pure JSON."
                        )
                    except SandboxError as exc:
                        feedback = (
                            "sandbox_error:\n"
                            + json.dumps(
                                {"sandbox_error": {"code": exc.code, "message": exc.message}},
                                ensure_ascii=False,
                            )
                            + "\nFix the command and retry, or output the final TierTestReport pure JSON."
                        )
                    transcript = f"{transcript}\n\n[ASSISTANT]\n{raw_content}\n\n[USER]\n{feedback}"
                    raw_content = self._invoke_cli(transcript, cwd=jailed_cwd)
                    continue

                return raw_content

            return raw_content
        finally:
            if cleanup_dir is not None and cleanup_dir.exists():
                shutil.rmtree(cleanup_dir, ignore_errors=True)


class DeterministicMockDriver(BaseSubAgentDriver):
    """Offline deterministic driver supporting greenfield, brownfield, 1A-1B-1A, and 2-round convergence."""

    driver_name = "mock"

    def __init__(
        self,
        *,
        inject_round1_bug: bool = False,
        low_initial_readiness: bool = False,
    ) -> None:
        self.inject_round1_bug = inject_round1_bug
        self.low_initial_readiness = low_initial_readiness
        self._agent1a_calls = 0
        self._fixed_bug = False

    def _build_greenfield_prd(self, version_tag: str, source_mode: str, neg: list[str] | None = None) -> PRDSpec:
        return PRDSpec(
            version_tag=version_tag,
            source_mode=source_mode,  # type: ignore[arg-type]
            project_name="v0x_app",
            target_languages=["python"],
            business_goal="Deterministic calculator module generated by V0x autopilot",
            boundaries=BoundarySpec(
                positive_boundaries=["Compute deterministic integer sum via add(a, b)"],
                negative_boundaries=["No external network calls"] if neg is None else neg,
            ),
            modules=[
                ModuleSpec(
                    entity_id="calc.py",
                    file_path="calc.py",
                    language="python",
                    responsibility="Core arithmetic module",
                    functions=[
                        FunctionSpec(
                            entity_id="calc.py::add",
                            name="add",
                            language="python",
                            signature="def add(a: int, b: int) -> int",
                            responsibility="Return integer sum a + b",
                            inputs_contract=["a: int", "b: int"],
                            outputs_contract=["int sum"],
                        )
                    ],
                )
            ],
            e2e_acceptance_scenarios=["add(2, 3) == 5"],
        )

    def _build_brownfield_prd_from_repo(
        self,
        source_dir: Path,
        *,
        version_tag: str,
        source_mode: str,
        neg: list[str],
    ) -> PRDSpec:
        idx = index_repository_ast(source_dir)
        modules: list[ModuleSpec] = []
        for mid in sorted(
            eid for eid, e in idx.entities.items() if e.entity_type == "module" and not e.is_empty_package_marker
        ):
            mod_fp = idx.entities[mid]
            fns: list[FunctionSpec] = []
            for feid, f_ent in sorted(idx.entities.items()):
                if (
                    f_ent.entity_type == "function"
                    and f_ent.file_path == mid
                    and f_ent.owner_type_id is None
                    and f_ent.visibility == "public"
                ):
                    fns.append(
                        FunctionSpec(
                            entity_id=feid,
                            name=feid.split("::")[-1],
                            language=f_ent.language,
                            signature=idx.signatures.get(feid, f"def {feid.split('::')[-1]}()"),
                            responsibility=f"Function {feid.split('::')[-1]}",
                            inputs_contract=["valid arguments"],
                            outputs_contract=["deterministic result"],
                        )
                    )
            modules.append(
                ModuleSpec(
                    entity_id=mid,
                    file_path=mid,
                    language=mod_fp.language,
                    responsibility=f"Module {mid}",
                    functions=fns,
                )
            )
        langs = sorted({m.language for m in modules}) or ["python"]
        return PRDSpec(
            version_tag=version_tag,
            source_mode=source_mode,  # type: ignore[arg-type]
            project_name=source_dir.parent.name or "v0x_project",
            target_languages=langs,
            business_goal="Deterministic verified brownfield project",
            boundaries=BoundarySpec(
                positive_boundaries=["Preserve and verify existing public functions"],
                negative_boundaries=neg,
            ),
            modules=modules,
            e2e_acceptance_scenarios=["All public modules import and pass verification"],
        )

    def _extract_meta_line(self, user_prompt: str, key: str) -> str:
        m = re.search(rf"{re.escape(key)}[：:]\s*([^\s|]+)", user_prompt)
        return m.group(1).strip() if m else ""

    def execute_dispatch(
        self,
        packet: SubAgentDispatchPacket,
        *,
        project_root: Path,
        run_sandbox_fn: SandboxExecutor,
    ) -> str:
        role = packet.agent_role
        ws_dir = project_root / packet.execution_workspace_relpath

        if role == SubAgentRole.AGENT_1C_BROWNFIELD_REVERSE:
            mode = self._extract_meta_line(packet.user_prompt, "期望模式") or "brownfield"
            bf_pure = project_root / f".v0x/sessions/{packet.session_id}/pure/brownfield"
            prd = self._build_brownfield_prd_from_repo(
                bf_pure,
                version_tag="baseline",
                source_mode=mode,
                neg=[],
            )
            return prd.model_dump_json()

        if role == SubAgentRole.AGENT_1A_DECOMPOSER:
            self._agent1a_calls += 1
            vtag = self._extract_meta_line(packet.user_prompt, "期望版本标签") or "draft-1"
            mode = self._extract_meta_line(packet.user_prompt, "期望模式") or "greenfield"
            bf_pure = project_root / f".v0x/sessions/{packet.session_id}/pure/brownfield"
            if mode != "greenfield" and bf_pure.is_dir():
                prd = self._build_brownfield_prd_from_repo(
                    bf_pure,
                    version_tag=vtag,
                    source_mode=mode,
                    neg=["No breaking changes to existing public APIs"],
                )
            else:
                prd = self._build_greenfield_prd(version_tag=vtag, source_mode=mode)

            if self.low_initial_readiness and self._agent1a_calls == 1:
                score = 70
                blind_spots = [
                    ClarifyingQuestion(
                        question_id="q1",
                        category="boundary",
                        question="Should negative integers be supported?",
                        why_it_matters="Defines input range contract",
                        suggested_options=["Yes, support all ints", "Non-negative only"],
                        recommended_option="Yes, support all ints",
                    )
                ]
            else:
                score = 100
                blind_spots = []
            return ReviewOutput(decomposed_prd=prd, blind_spots=blind_spots, readiness_score=score).model_dump_json()

        if role == SubAgentRole.AGENT_1B_DISTILLER:
            vtag = self._extract_meta_line(packet.user_prompt, "期望版本标签") or "draft-1"
            mode = self._extract_meta_line(packet.user_prompt, "期望模式") or "greenfield"
            prd = self._build_greenfield_prd(version_tag=vtag, source_mode=mode)
            return prd.model_dump_json()

        if role == SubAgentRole.AGENT_2_PRIMARY_BUILDER:
            ws_dir.mkdir(parents=True, exist_ok=True)
            if self.inject_round1_bug and not self._fixed_bug:
                code = "def add(a: int, b: int) -> int:\n    return a - b\n"
            else:
                code = "def add(a: int, b: int) -> int:\n    return a + b\n"
            (ws_dir / "calc.py").write_text(code, encoding="utf-8")
            return BuildManifest(
                workspace_relpath=packet.execution_workspace_relpath,
                created_files=["calc.py"],
            ).model_dump_json()

        if role == SubAgentRole.AGENT_6_FREEZE_AWARE_PATCHER:
            self._fixed_bug = True
            modified: list[str] = []
            for rel in packet.allowed_write_relpaths:
                fp = ws_dir / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                if rel == "calc.py":
                    fp.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
                else:
                    existing = fp.read_text(encoding="utf-8") if fp.is_file() else ""
                    fp.write_text(existing + "\n# patched\n", encoding="utf-8")
                modified.append(rel)
            return PatchCommitReport(
                round_num=max(1, packet.round_num),
                workspace_relpath=packet.execution_workspace_relpath,
                modified_files=modified,
                addressed_failed_entity_ids=["calc.py::add"],
                confirmed_no_frozen_entity_touched=True,
            ).model_dump_json()

        if role == SubAgentRole.AGENT_3_TIERED_TESTER:
            # Parse authoritative metadata directly from system_prompt
            m_tier = re.search(r'`tier`:\s*"([^"]+)"', packet.system_prompt)
            m_target = re.search(r'`target_entity_id`:\s*"([^"]+)"', packet.system_prompt)
            m_lang = re.search(r'`language`:\s*"([^"]+)"', packet.system_prompt)
            m_ch = re.search(r'`closure_hash`:\s*"([^"]+)"', packet.system_prompt)
            m_ct = re.search(r'`contract_hash`:\s*"([^"]+)"', packet.system_prompt)
            assert m_tier and m_target and m_lang and m_ch and m_ct

            tier = TestTier(m_tier.group(1))
            target_id = m_target.group(1)
            lang = m_lang.group(1)
            ch = m_ch.group(1)
            ct = m_ct.group(1)

            if target_id.startswith("calc.py") or (tier == TestTier.T5_PROJECT_E2E and (ws_dir / "calc.py").is_file()):
                test_code = (
                    "import calc; res = calc.add(2, 3); "
                    "print('CALC_RES=', res); raise SystemExit(0 if res == 5 else 1)"
                )
            else:
                mod_file = target_id.split("::", 1)[0]
                if mod_file.endswith(".py"):
                    mod_name = mod_file[:-3].replace("/", ".")
                else:
                    py_files = sorted(p.relative_to(ws_dir).as_posix() for p in ws_dir.rglob("*.py") if p.name != "__init__.py")
                    mod_name = py_files[0][:-3].replace("/", ".") if py_files else "sys"
                sym = target_id.split("::")[-1]
                test_code = (
                    f"import importlib; m = importlib.import_module({mod_name!r}); "
                    f"assert m is not None; _s = {sym!r}; print('MOD_VERIFIED=', m.__name__, _s)"
                )

            rcpt = run_sandbox_fn(
                session_id=packet.session_id,
                dispatch_id=packet.dispatch_id,
                command=f"{sys.executable} -c {json.dumps(test_code)}",
            )
            passed = rcpt.exit_code == 0 and not rcpt.timed_out
            first_line = next(
                (ln.strip() for ln in (rcpt.stdout_excerpt + "\n" + rcpt.stderr_excerpt).splitlines() if ln.strip()),
                "NO_OUT",
            )
            return TierTestReport(
                tier=tier,
                target_entity_id=target_id,
                language=lang,
                closure_hash=ch,
                contract_hash=ct,
                mock_inspection=MockInspectionResult(
                    has_stub_or_empty_impl=False,
                    has_hardcoded_mock_return=False,
                    has_unimplemented_branch=False,
                    evidence="Verified via real external sandbox execution",
                ),
                test_cases=[
                    TestCaseExecution(
                        case_id="c1",
                        description=f"Verify {target_id}",
                        sandbox_receipt_id=rcpt.receipt_id,
                        observed_exit_code=rcpt.exit_code,
                        verbatim_output_substring=first_line,
                        concrete_input="2, 3",
                        expected_output="5 / exit 0",
                        actual_output=first_line,
                        passed=passed,
                    )
                ],
                overall_passed=passed,
                failure_root_cause=None if passed else f"Sandbox test failed: {first_line}",
            ).model_dump_json()

        if role == SubAgentRole.AGENT_4_PURE_CODE_REVERSE:
            prd = self._build_brownfield_prd_from_repo(
                ws_dir,
                version_tag=f"v{packet.round_num}",
                source_mode="reverse_engineered",
                neg=[],
            )
            if packet.expected_schema_name == "ModuleReverseOutput":
                chunk_id = self._extract_meta_line(packet.user_prompt, "分片 ID") or "incremental-0"
                return ModuleReverseOutput(
                    chunk_id=chunk_id,
                    modules=prd.modules,
                ).model_dump_json()
            return prd.model_dump_json()

        if role == SubAgentRole.AGENT_5_SEMANTIC_JUDGE:
            # Invariant #26: balanced bracket JSON extraction (never non-greedy regex!)
            pairs = _extract_balanced_json_after(packet.user_prompt, "二元组清单：") or []
            judgments = [
                SemanticJudgmentItem(
                    entity_id=str(p[0]),
                    aspect=str(p[1]),  # type: ignore[arg-type]
                    verdict=SemanticVerdict.EQUIVALENT,
                    rationale="Verified equivalent",
                )
                for p in pairs
            ]
            return SemanticJudgmentBatch(
                round_num=max(1, packet.round_num),
                chunk_id="chunk-0",
                judgments=judgments,
            ).model_dump_json()

        if role == SubAgentRole.AGENT_7_FINAL_ASSEMBLER:
            annotated: list[str] = []
            nodes: list[MindmapNodeMeta] = []
            for rel in packet.allowed_write_relpaths:
                if rel in ("README.md", "API_DOCS.md"):
                    continue
                fp = ws_dir / rel
                if fp.is_file() and rel.endswith(".py"):
                    orig = fp.read_text(encoding="utf-8")
                    if not orig.startswith('"""'):
                        fp.write_text('"""Verified module."""\n' + orig, encoding="utf-8")
                    annotated.append(rel)
                    nodes.append(
                        MindmapNodeMeta(
                            entity_id=rel,
                            parent_entity_id=None,
                            node_kind="module",
                            label=rel,
                            file_relpath=rel,
                            start_line=1,
                            end_line=max(1, len(orig.splitlines())),
                            responsibility_summary=f"Verified module {rel}",
                        )
                    )
            if not annotated:
                annotated = ["calc.py"]
            if not nodes:
                nodes = [
                    MindmapNodeMeta(
                        entity_id=annotated[0],
                        node_kind="module",
                        label=annotated[0],
                        file_relpath=annotated[0],
                        responsibility_summary="Verified module",
                    )
                ]
            (ws_dir / "README.md").write_text(
                "# Verified Project\n\n" + "Generated and verified via V0x deterministic convergence harness. " * 3 + "\n",
                encoding="utf-8",
            )
            (ws_dir / "API_DOCS.md").write_text(
                "# API Documentation\n\n" + "All public modules and functions verified through tiered sandbox testing. " * 3 + "\n",
                encoding="utf-8",
            )
            extra_docs: list[str] = []
            docs_dir = ws_dir / "docs"
            docs_dir.mkdir(parents=True, exist_ok=True)
            (docs_dir / "ARCHITECTURE.md").write_text(
                "# Architecture\n\n" + "Layered modular design hydrated strictly from frozen verified pure code. " * 2 + "\n",
                encoding="utf-8",
            )
            extra_docs.append("docs/ARCHITECTURE.md")
            (docs_dir / "DEPLOYMENT.md").write_text(
                "# Deployment\n\n" + "Install dependencies and execute entrypoints in an isolated environment. " * 2 + "\n",
                encoding="utf-8",
            )
            extra_docs.append("docs/DEPLOYMENT.md")
            if not (ws_dir / "CHANGELOG.md").exists():
                (ws_dir / "CHANGELOG.md").write_text(
                    "# Changelog\n\n## Unreleased\n- Converged and verified initial release via V0x.\n",
                    encoding="utf-8",
                )
                extra_docs.append("CHANGELOG.md")
            return FinalAssemblyOutput(
                workspace_relpath=packet.execution_workspace_relpath,
                annotated_file_relpaths=annotated,
                extra_doc_relpaths=extra_docs,
                mindmap_nodes=nodes,
            ).model_dump_json()

        raise DriverError("UNSUPPORTED_MOCK_ROLE", f"Unhandled role in DeterministicMockDriver: {role.value}")


def resolve_driver(driver_spec: str = "auto") -> BaseSubAgentDriver:
    """Resolve driver name (`auto|http|claude-cli|codex-cli|mock`) without third-party LLM SDKs."""
    spec = driver_spec.strip().lower()
    if spec == "mock":
        return DeterministicMockDriver()
    if spec == "http":
        return OpenAICompatHTTPDriver()
    if spec == "claude-cli":
        return LocalCLIDriver("claude")
    if spec == "codex-cli":
        return LocalCLIDriver("codex")
    if spec == "auto":
        if os.environ.get("V0X_API_KEY") or os.environ.get("V0X_API_BASE"):
            return OpenAICompatHTTPDriver()
        if shutil.which("claude"):
            return LocalCLIDriver("claude")
        if shutil.which("codex"):
            return LocalCLIDriver("codex")
        raise DriverError(
            "NO_DRIVER_AVAILABLE",
            "No driver auto-detected. Set V0X_API_BASE/V0X_API_KEY for HTTP, install claude/codex CLI, or pass --driver mock.",
        )
    raise DriverError("UNKNOWN_DRIVER", f"Unsupported driver: {driver_spec!r}")
