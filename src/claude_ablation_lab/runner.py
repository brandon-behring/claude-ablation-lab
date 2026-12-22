"""Substrate runners: execute one task cell and return a structured RunResult.

v1 substrate is Claude Code headless (`claude -p ... --output-format json`).
Auth strategy: the runner strips ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN from the
subprocess environment so `claude` falls back to the claude.ai/subscription login
(in this environment a rate-limited API key would otherwise take precedence).

Status taxonomy keeps infra failure separate from model quality (the talk's
failure-mode #2): `ok | rate_limited | infra_error | timeout | parse_fail`.
Every run writes a full diagnostic envelope to a transcript sidecar.
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

__all__ = [
    "RunStatus",
    "RunResult",
    "Runner",
    "ClaudeCodeRunner",
    "classify_status",
    "result_from_payload",
    "extract_json",
    "parse_stream_json",
    "stream_available_tools",
    "AUTH_ENV_STRIP",
    "DEFAULT_TIMEOUT_S",
    "DEFAULT_TOOLS",
    "KNOWN_BUILTIN_TOOLS",
]

logger = logging.getLogger(__name__)

RunStatus = Literal["ok", "rate_limited", "infra_error", "timeout", "parse_fail"]

# Env vars removed from the subprocess so `claude` uses the subscription login.
AUTH_ENV_STRIP: tuple[str, ...] = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

#: Names a task may declare under ``tools:``. This is a spelling check only: ``--tools``
#: ignores a name it does not know without an error, so a typo should fail when the task is
#: loaded. It is not the boundary around a cell. That is :data:`DEFAULT_TOOLS` plus what the
#: task declares, so a tool missing from this list cannot widen a cell; add one here when a
#: task needs it. Last compared with the CLI's own names on 2026-07-04, v2.1.201.
KNOWN_BUILTIN_TOOLS: tuple[str, ...] = (
    "Agent",
    "Artifact",
    "AskUserQuestion",
    "Bash",
    "BashOutput",
    "CronCreate",
    "CronDelete",
    "CronList",
    "DesignSync",
    "Edit",
    "EnterPlanMode",
    "EnterWorktree",
    "ExitPlanMode",
    "ExitWorktree",
    "Glob",
    "Grep",
    "KillShell",
    "ListMcpResourcesTool",
    "LSP",
    "Monitor",
    "NotebookEdit",
    "PowerShell",
    "PushNotification",
    "Read",
    "ReadMcpResourceTool",
    "RemoteTrigger",
    "ReportFindings",
    "ScheduleWakeup",
    "SendMessage",
    "SendUserFile",
    "ShareOnboardingGuide",
    "Skill",  # the one tool every cell has (DEFAULT_TOOLS)
    "StructuredOutput",
    "Task",
    "TaskCreate",
    "TaskGet",
    "TaskList",
    "TaskOutput",
    "TaskStop",
    "TaskUpdate",
    "TodoWrite",
    "ToolSearch",
    "WaitForMcpServers",
    "WebFetch",
    "WebSearch",
    "Workflow",
    "Write",
)

#: The tools every cell has, passed to ``--tools``: only ``Skill``, the treatment under test.
#: Everything else stays out, because a live probe (2026-07-02) showed a control-arm cell
#: running Bash and finding its own gold outside the worktree. An agentic task adds what it
#: declares in ``Task.tools`` (see ``prepare.py``).
#:
#: This lists what a cell MAY use. The earlier version listed what it may NOT, which let in
#: any tool a newer CLI added (``ListAgents`` and ``McpTaskCheck`` by v2.1.351) and so needed
#: a pinned CLI version. The remaining risk is a renamed tool, which ``--tools`` drops
#: without an error; :func:`_tool_mismatch` catches it from what the cell itself reports.
DEFAULT_TOOLS: tuple[str, ...] = ("Skill",)

#: How ``--json-schema`` works: the CLI adds this tool itself, whatever ``--tools`` says.
_SCHEMA_TOOL = "StructuredOutput"

#: Wall-clock cap for a cell whose task does not set its own ``timeout_s``.
DEFAULT_TIMEOUT_S = 900.0


@dataclass(frozen=True, slots=True)
class RunResult:
    """The outcome of a single headless cell, ready to append to the ledger."""

    run_id: str
    status: RunStatus
    output: str
    cost_usd: float
    latency_s: float
    returncode: int | None
    model_resolved: str | None
    num_turns: int
    session_id: str | None
    usage: dict[str, Any]
    transcript_path: str | None
    raw: dict[str, Any] | None
    #: Ordered tool names from ``tool_use`` content blocks — mechanism evidence.
    #: ``None`` means *not measured* (plain ``json`` format has no per-tool events —
    #: ``ClaudeCodeRunner.capture_mechanism=False``, or the run failed before any
    #: events parsed); ``()`` means *measured, zero tool calls*. Collapsing these
    #: (review finding, D6) would make "we didn't look" indistinguishable from "we
    #: looked and saw nothing" — exactly the kind of overclaim this project has been
    #: burned by before (PR #11's "control cells make zero tool calls" needed the
    #: full session harvest to state precisely). Supersedes the now-impossible
    #: post-hoc ``~/.claude/projects`` harvest, since cells run
    #: ``--no-session-persistence``.
    tools_used: tuple[str, ...] | None = None


@runtime_checkable
class Runner(Protocol):
    """A substrate that runs a prompt at a given model+effort and reports cost/latency.

    ``json_schema`` requests structured output (T1's batched verdict array);
    ``permission_mode`` overrides the runner default per call (agentic T2 needs a
    non-interactive mode so the skill's file writes don't block); ``tools`` replaces the
    runner's default list of available tools (agentic T2 needs real ones — see
    ``prepare.py``'s ``Prepared.tools``). ``None`` for either means "use the runner's own
    default", not "allow everything". ``timeout_s`` is the task's own wall-clock cap.
    """

    def run(
        self,
        prompt: str,
        *,
        model: str,
        effort: str,
        cwd: Path,
        json_schema: dict[str, Any] | None = None,
        permission_mode: str | None = None,
        tools: tuple[str, ...] | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> RunResult: ...


def extract_json(text: str) -> dict[str, Any] | None:
    """Best-effort extraction of the JSON result object from CLI stdout.

    Tolerates preamble/warning lines that some `claude` invocations print before the
    JSON: try the whole string, then each line bottom-up, then a first-`{`…last-`}`
    slice. Returns None if nothing parses to a dict.
    """
    candidates: list[str] = [text]
    candidates += [ln for ln in reversed(text.splitlines()) if ln.strip().startswith("{")]
    first, last = text.find("{"), text.rfind("}")
    if first != -1 and last > first:
        candidates.append(text[first : last + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def parse_stream_json(text: str) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    """Parse ``--output-format stream-json --verbose`` NDJSON output.

    Returns ``(result_payload, tools_used)``. The terminal ``type: "result"`` event
    is structurally identical to the single-shot ``json`` payload (same fields
    :func:`result_from_payload` already reads: ``is_error``/``result``/
    ``total_cost_usd``/``usage``/``session_id``/``num_turns``/``modelUsage``) —
    verified against a live capture, 2026-07-02. ``tools_used`` is every
    ``tool_use`` content-block ``name`` from ``type: "assistant"`` events, in
    invocation order (an assistant turn may mix ``thinking``/``text``/``tool_use``
    blocks — only the latter are collected). Tolerant of stray non-JSON or
    non-dict lines, same defensive posture as :func:`extract_json`; a stream that
    never reaches its terminal event (e.g. cut off mid-run) returns
    ``(None, tools_used-so-far)`` rather than raising.
    """
    payload: dict[str, Any] | None = None
    tools_used: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "result":
            payload = event
        elif event.get("type") == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        name = block.get("name")
                        if isinstance(name, str):
                            tools_used.append(name)
    return payload, tuple(tools_used)


def stream_available_tools(text: str) -> frozenset[str] | None:
    """The tools a ``stream-json`` cell reported having, or ``None`` if it reported none.

    Read from the ``type: "system", subtype: "init"`` event, which lists what is available
    (:func:`parse_stream_json` collects what was *used*). An empty set is a real report:
    the cell had no tools.
    """
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("subtype") != "init":
            continue
        tools = event.get("tools")
        if event.get("type") == "system" and isinstance(tools, list):
            return frozenset(str(tool) for tool in tools)
    return None


def _tool_mismatch(reported: frozenset[str] | None, expected: frozenset[str]) -> str | None:
    """Why a cell's reported tools are not the ones asked for (``None`` when they are)."""
    if reported is None:
        return "tool check failed: the cell did not report its tools"
    if reported == expected:
        return None
    return (
        f"tool check failed: not asked for {sorted(reported - expected)}, "
        f"missing {sorted(expected - reported)}"
    )


def _as_text(stream: str | bytes | None) -> str:
    """A timed-out child's partial stream as text (``subprocess`` returns it as bytes)."""
    if isinstance(stream, bytes):
        return stream.decode("utf-8", errors="replace")
    return stream or ""


def classify_status(payload: dict[str, Any]) -> RunStatus:
    """Map a parsed payload to a RunStatus (payload-only; returncode applied later).

    Usage/rate-limit errors are `rate_limited` (back off, don't blame the model);
    any other `is_error` is `infra_error`; otherwise `ok`.
    """
    if payload.get("is_error"):
        message = str(payload.get("result", "")).lower()
        api_status = payload.get("api_error_status")
        if api_status in (400, 429) and ("usage limit" in message or "rate limit" in message):
            return "rate_limited"
        return "infra_error"
    return "ok"


def _resolve_model(payload: dict[str, Any]) -> str | None:
    """Recover the concrete model id Claude reported (alias → full id)."""
    model_usage = payload.get("modelUsage")
    if isinstance(model_usage, dict) and model_usage:
        return str(next(iter(model_usage)))
    return None


def _finite_float(value: object) -> float:
    """A finite float from a CLI numeric field; ``NaN``/``inf``/malformed → ``0.0``.

    The CLI JSON can carry a literal ``NaN`` (e.g. a cost calc that divided by zero),
    which is truthy and survives ``... or 0.0`` to poison every downstream number, or a
    non-numeric value on which ``float()`` raises. Never raises, never returns non-finite.
    The raw payload is still preserved verbatim on ``RunResult.raw`` / the transcript.
    """
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        # OverflowError: a huge JSON *integer* literal (e.g. 10**400) that float() can't hold.
        return 0.0
    return result if math.isfinite(result) else 0.0


def _finite_nonneg_int(value: object) -> int:
    """A finite, non-negative int from a CLI numeric field; malformed/NaN → ``0``.

    Guards the same ``int(... or 0)`` fragility for count fields (e.g. ``num_turns``):
    ``int(NaN)``/``int("abc")`` would otherwise raise on the paid ``ok`` path.
    """
    result = _finite_float(value)
    return int(result) if result >= 0 else 0


def result_from_payload(
    payload: dict[str, Any],
    *,
    run_id: str,
    latency_s: float,
    transcript_path: str | None,
    returncode: int | None = None,
    tools_used: tuple[str, ...] | None = None,
) -> RunResult:
    """Build a RunResult from a parsed JSON payload (pure; unit-tested on fixtures).

    A nonzero exit with an otherwise-`ok` payload is overridden to `infra_error`:
    the CLI signalled failure even though the JSON looks clean, so the run is suspect.
    """
    status = classify_status(payload)
    if returncode not in (0, None) and status == "ok":
        status = "infra_error"
    usage = payload.get("usage")
    return RunResult(
        run_id=run_id,
        status=status,
        output=str(payload.get("result", "")),
        cost_usd=_finite_float(payload.get("total_cost_usd")),
        latency_s=latency_s,
        returncode=returncode,
        model_resolved=_resolve_model(payload),
        num_turns=_finite_nonneg_int(payload.get("num_turns")),
        session_id=payload.get("session_id"),
        usage=usage if isinstance(usage, dict) else {},
        transcript_path=transcript_path,
        raw=payload,
        tools_used=tools_used,
    )


@dataclass(frozen=True, slots=True)
class ClaudeCodeRunner:
    """Runs `claude -p` headless, parsing the JSON result into a RunResult.

    Args:
        transcript_dir: where full per-run JSON envelopes are written (the talk's
            "read your transcripts"). None disables sidecar dumps.
        timeout_s: wall-clock cap (→ status `timeout`) that overrides every task's own;
            None lets each task's `timeout_s` apply.
        max_budget_usd: soft per-call runaway-loop stop passed to `--max-budget-usd`.
        permission_mode: `--permission-mode` for agentic tasks so tools don't block.
        capture_mechanism: use `--output-format stream-json --verbose` and populate
            `RunResult.tools_used` instead of the default single-shot `json` format.
            A sweep-level choice (not per-call, unlike `tools`): either the whole sweep
            wants mechanism evidence or it doesn't. It also lets the runner check that
            each cell had exactly the tools asked for; the `json` format can't show that.
    """

    transcript_dir: Path | None = None
    timeout_s: float | None = None
    max_budget_usd: float | None = None
    permission_mode: str | None = None
    tools: tuple[str, ...] = DEFAULT_TOOLS
    capture_mechanism: bool = False

    def _argv(
        self,
        prompt: str,
        model: str,
        effort: str,
        *,
        json_schema: dict[str, Any] | None = None,
        permission_mode: str | None = None,
        tools: tuple[str, ...] | None = None,
    ) -> list[str]:
        argv = [
            "claude",
            "-p",
            prompt,
            "--model",
            model,
            "--effort",
            effort,
            "--output-format",
            "stream-json" if self.capture_mechanism else "json",
            # Hermetic cells (2026-07-02 checkpoint review + extended-pilot probe): no
            # user MCP servers, and only the listed tools are available, so a cell can
            # only see its prompt, its cwd-loaded memory/skills, and the Skill tool.
            # The A/B control arm must have no path to its gold — which is public in
            # this repo and present in prior sessions' transcripts on the host.
            # --no-session-persistence stops NEW gold-bearing session files accumulating
            # under ~/.claude/projects (the source the probe's grep actually found);
            # mechanism evidence comes from the runner's own transcript sidecars.
            "--strict-mcp-config",
            "--no-session-persistence",
            "--tools",
            ",".join(self.tools if tools is None else tools),  # "" is "none", not "all"
        ]
        if self.capture_mechanism:
            argv.append("--verbose")  # required for stream-json to emit tool_use blocks
        if json_schema is not None:
            argv += ["--json-schema", json.dumps(json_schema)]
        if self.max_budget_usd is not None:
            argv += ["--max-budget-usd", str(self.max_budget_usd)]
        mode = permission_mode or self.permission_mode
        if mode is not None:
            argv += ["--permission-mode", mode]
        return argv

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        for key in AUTH_ENV_STRIP:
            env.pop(key, None)
        return env

    def _write_transcript(self, run_id: str, envelope: dict[str, Any]) -> str | None:
        if self.transcript_dir is None:
            return None
        try:
            self.transcript_dir.mkdir(parents=True, exist_ok=True)
            path = self.transcript_dir / f"{run_id}.json"
            path.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
        except (OSError, TypeError, ValueError) as exc:
            # Best-effort: a paid `ok` run must still return a RunResult (and thus yield a
            # ledger row) even if this forensic sidecar can't be written — losing a
            # transcript is far cheaper than crashing the sweep and re-paying on resume.
            logger.warning("transcript write failed for %s (recording None): %s", run_id, exc)
            return None
        return str(path)

    def _failure(
        self,
        run_id: str,
        status: RunStatus,
        output: str,
        latency_s: float,
        transcript_path: str | None,
    ) -> RunResult:
        return RunResult(
            run_id=run_id,
            status=status,
            output=output,
            cost_usd=0.0,
            latency_s=latency_s,
            returncode=None,
            model_resolved=None,
            num_turns=0,
            session_id=None,
            usage={},
            transcript_path=transcript_path,
            raw=None,
        )

    def run(
        self,
        prompt: str,
        *,
        model: str,
        effort: str,
        cwd: Path,
        json_schema: dict[str, Any] | None = None,
        permission_mode: str | None = None,
        tools: tuple[str, ...] | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> RunResult:
        cap_s = timeout_s if self.timeout_s is None else self.timeout_s
        run_id = uuid.uuid4().hex
        argv = self._argv(
            prompt,
            model,
            effort,
            json_schema=json_schema,
            permission_mode=permission_mode,
            tools=tools,
        )
        base_envelope: dict[str, Any] = {"argv": argv, "cwd": str(cwd)}
        start = time.monotonic()
        try:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                env=self._env(),
                stdin=subprocess.DEVNULL,  # else `claude -p` waits 3 s for piped input
                capture_output=True,
                text=True,
                timeout=cap_s,
                check=False,
            )
        except subprocess.TimeoutExpired as e:
            latency_s = time.monotonic() - start
            tp = self._write_transcript(
                run_id,
                {
                    **base_envelope,
                    "returncode": None,
                    "stdout": _as_text(e.stdout),
                    "stderr": _as_text(e.stderr),
                    "timeout": True,
                    "parsed_ok": False,
                },
            )
            return self._failure(run_id, "timeout", f"timeout after {cap_s}s", latency_s, tp)
        except (FileNotFoundError, NotADirectoryError, OSError) as e:
            # Missing `claude`, bad cwd, argv too large, etc. — never crash the sweep.
            latency_s = time.monotonic() - start
            tp = self._write_transcript(
                run_id, {**base_envelope, "error": str(e), "parsed_ok": False}
            )
            return self._failure(run_id, "infra_error", str(e), latency_s, tp)

        latency_s = time.monotonic() - start
        if self.capture_mechanism:
            payload, tools_used = parse_stream_json(proc.stdout)
        else:
            payload, tools_used = extract_json(proc.stdout), None  # not measured, not "zero"
        tp = self._write_transcript(
            run_id,
            {
                **base_envelope,
                "returncode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "parsed_ok": payload is not None,
            },
        )
        if payload is None:
            status: RunStatus = "infra_error" if proc.returncode != 0 else "parse_fail"
            return self._failure(run_id, status, (proc.stdout or proc.stderr)[:2000], latency_s, tp)
        result = result_from_payload(
            payload,
            run_id=run_id,
            latency_s=latency_s,
            transcript_path=tp,
            returncode=proc.returncode,
            tools_used=tools_used,
        )
        if self.capture_mechanism and result.status == "ok":
            expected = frozenset(self.tools if tools is None else tools)
            if json_schema is not None:
                expected |= {_SCHEMA_TOOL}
            problem = _tool_mismatch(stream_available_tools(proc.stdout), expected)
            if problem is not None:  # fail closed, keeping the cost and the transcript
                return replace(result, status="infra_error", output=problem)
            extra = sorted(set(tools_used or ()) - expected)
            if extra:  # a skill's subagent can bring tools of its own
                logger.warning("cell %s used tools that were not asked for: %s", run_id, extra)
        return result
