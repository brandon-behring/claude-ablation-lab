"""Runner parser + argv/env tests against captured `claude --output-format json` fixtures."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from claude_ablation_lab.runner import (
    AUTH_ENV_STRIP,
    DEFAULT_TOOLS,
    KNOWN_BUILTIN_TOOLS,
    ClaudeCodeRunner,
    classify_status,
    extract_json,
    parse_stream_json,
    result_from_payload,
    stream_available_tools,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


@pytest.mark.unit
def test_success_payload_classifies_ok() -> None:
    assert classify_status(_load("claude_json_success.json")) == "ok"


@pytest.mark.unit
def test_api_usage_limit_classifies_rate_limited() -> None:
    # The 400 "usage limit" error must be rate_limited, NOT model failure.
    assert classify_status(_load("claude_json_api_limit.json")) == "rate_limited"


@pytest.mark.unit
def test_generic_error_is_infra_error() -> None:
    assert classify_status(
        {"is_error": True, "result": "tool crashed", "api_error_status": 500}
    ) == ("infra_error")


@pytest.mark.unit
def test_result_from_success_payload() -> None:
    res = result_from_payload(
        _load("claude_json_success.json"),
        run_id="r1",
        latency_s=2.39,
        transcript_path="results/transcripts/r1.json",
    )
    assert res.status == "ok"
    assert res.output == "ok"
    assert res.cost_usd == pytest.approx(0.0355077)
    assert res.model_resolved == "claude-haiku-4-5-20251001"  # alias resolved
    assert res.num_turns == 1
    assert res.session_id == "0bec25f8-6239-4498-9673-f54b562767b0"
    assert res.usage["output_tokens"] == 40
    assert res.transcript_path == "results/transcripts/r1.json"


@pytest.mark.unit
def test_result_from_rate_limited_payload() -> None:
    res = result_from_payload(
        _load("claude_json_api_limit.json"), run_id="r2", latency_s=0.65, transcript_path=None
    )
    assert res.status == "rate_limited"
    assert res.cost_usd == 0.0


@pytest.mark.unit
def test_result_from_payload_hardens_nonfinite_numeric_fields() -> None:
    # B5: a literal NaN cost survives `float(x or 0.0)` and poisons every projection; a
    # NaN/inf or bad-string num_turns/cost crashes int()/float() on the paid ok path. Both
    # must coerce to a finite floor (0) — the raw payload is still preserved on res.raw.
    base = dict(_load("claude_json_success.json"))
    nan_cost = result_from_payload(
        {**base, "total_cost_usd": float("nan")}, run_id="r", latency_s=1.0, transcript_path=None
    )
    assert nan_cost.status == "ok" and nan_cost.cost_usd == 0.0  # NaN floored, not propagated
    bad = result_from_payload(
        {**base, "total_cost_usd": "abc", "num_turns": float("inf")},
        run_id="r",
        latency_s=1.0,
        transcript_path=None,
    )
    assert bad.cost_usd == 0.0 and bad.num_turns == 0  # no raise; both floored
    # A huge JSON integer literal overflows float() (OverflowError, not ValueError) — must
    # still floor, not crash the paid ok path (adversarial review, finding 4).
    huge = result_from_payload(
        {**base, "total_cost_usd": 10**400, "num_turns": 10**400},
        run_id="r",
        latency_s=1.0,
        transcript_path=None,
    )
    assert huge.cost_usd == 0.0 and huge.num_turns == 0


@pytest.mark.unit
def test_argv_includes_core_flags_and_optionals() -> None:
    runner = ClaudeCodeRunner(max_budget_usd=1.0, permission_mode="acceptEdits")
    argv = runner._argv("do x", "haiku", "low")
    assert argv[:2] == ["claude", "-p"]
    assert "do x" in argv
    for flag in ("--model", "--effort", "--output-format", "--max-budget-usd", "--permission-mode"):
        assert flag in argv
    assert argv[argv.index("--output-format") + 1] == "json"
    # Hermeticity flags ride on EVERY cell: no user MCP servers, no session files left
    # on the host (they accumulate gold), and only the treatment's own tool available — a
    # live probe showed a control cell running Bash and locating its own gold outside the
    # worktree. The list says what a cell MAY use, so a tool a later CLI adds stays out.
    assert "--strict-mcp-config" in argv
    assert "--no-session-persistence" in argv
    assert DEFAULT_TOOLS == ("Skill",)
    assert argv[argv.index("--tools") + 1] == "Skill"
    assert "--disallowedTools" not in argv


@pytest.mark.unit
def test_argv_pairs_flags_with_their_values() -> None:
    # Presence alone would pass with --model and --effort transposed, shipping every
    # cell to the wrong model with green tests (review finding) — assert the pairing.
    argv = ClaudeCodeRunner(max_budget_usd=2.5)._argv("p", "sonnet", "high")
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--effort") + 1] == "high"
    assert argv[argv.index("--max-budget-usd") + 1] == "2.5"


@pytest.mark.unit
def test_env_strips_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in AUTH_ENV_STRIP:
        monkeypatch.setenv(key, "sk-should-be-removed")
    env = ClaudeCodeRunner()._env()
    for key in AUTH_ENV_STRIP:
        assert key not in env


# --- Phase 1.5: extract_json robustness -------------------------------------


@pytest.mark.unit
def test_extract_json_clean() -> None:
    assert extract_json('{"a": 1}') == {"a": 1}


@pytest.mark.unit
def test_extract_json_with_preamble() -> None:
    text = "⚠ claude.ai connectors disabled\n" + '{"result": "ok", "is_error": false}'
    assert extract_json(text) == {"result": "ok", "is_error": False}


@pytest.mark.unit
def test_extract_json_trailing_after_json() -> None:
    parsed = extract_json('{"x": 1}\n[done]')
    assert parsed is not None
    assert parsed["x"] == 1


@pytest.mark.unit
def test_extract_json_garbage_returns_none() -> None:
    assert extract_json("not json at all") is None


@pytest.mark.unit
def test_returncode_override_ok_to_infra_error() -> None:
    res = result_from_payload(
        _load("claude_json_success.json"),
        run_id="r",
        latency_s=1.0,
        transcript_path=None,
        returncode=1,
    )
    assert res.status == "infra_error"  # nonzero exit + ok payload = suspect
    assert res.returncode == 1


# --- Phase 1.5: run() envelope + status paths (monkeypatched subprocess) -----


def _fake_proc(
    stdout: str, returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["claude"], returncode=returncode, stdout=stdout, stderr=stderr
    )


@pytest.mark.unit
def test_run_preamble_stdout_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    success = (FIXTURES / "claude_json_success.json").read_text()
    monkeypatch.setattr(
        "claude_ablation_lab.runner.subprocess.run",
        lambda *a, **k: _fake_proc("⚠ notice line\n" + success),
    )
    res = ClaudeCodeRunner(transcript_dir=tmp_path).run(
        "hi", model="haiku", effort="low", cwd=tmp_path
    )
    assert res.status == "ok"
    assert res.output == "ok"
    assert res.returncode == 0
    assert res.transcript_path is not None
    envelope = json.loads(Path(res.transcript_path).read_text())
    assert {"argv", "cwd", "returncode", "stdout", "stderr"} <= envelope.keys()


@pytest.mark.unit
def test_run_ok_survives_transcript_write_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # B3: a paid `ok` run must still yield a RunResult (→ ledger row) when the transcript
    # sidecar can't be written — else the sweep crashes after paying and re-pays on resume.
    success = (FIXTURES / "claude_json_success.json").read_text()
    monkeypatch.setattr(
        "claude_ablation_lab.runner.subprocess.run", lambda *a, **k: _fake_proc(success)
    )
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a dir")  # mkdir under a file → NotADirectoryError (OSError)
    res = ClaudeCodeRunner(transcript_dir=blocker / "sub").run(
        "hi", model="haiku", effort="low", cwd=tmp_path
    )
    assert res.status == "ok"  # the paid result is preserved
    assert res.transcript_path is None  # sidecar failed gracefully, not a crash


@pytest.mark.unit
def test_run_missing_binary_is_infra_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def boom(*a: object, **k: object) -> object:
        raise FileNotFoundError("claude not found")

    monkeypatch.setattr("claude_ablation_lab.runner.subprocess.run", boom)
    res = ClaudeCodeRunner(transcript_dir=tmp_path).run(
        "hi", model="haiku", effort="low", cwd=tmp_path
    )
    assert res.status == "infra_error"  # did not crash the sweep


def _fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    """Put a real executable named ``claude`` first on PATH, running ``body`` as Python."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "claude"
    exe.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=":")


@pytest.mark.unit
def test_run_timeout_keeps_a_readable_transcript(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A real child, because subprocess hands a timed-out stream back as BYTES even with
    # text=True: a mock returning str hid that the transcript was lost (issue #29).
    _fake_claude(
        tmp_path,
        monkeypatch,
        "import sys, time\n"
        "print('partial é out', flush=True); print('err out', file=sys.stderr, flush=True)\n"
        "time.sleep(30)",
    )
    res = ClaudeCodeRunner(transcript_dir=tmp_path / "t").run(
        "hi", model="haiku", effort="low", cwd=tmp_path, timeout_s=1.5
    )
    assert res.status == "timeout"
    assert "1.5" in res.output and res.latency_s < 15
    assert res.transcript_path is not None
    envelope = json.loads(Path(res.transcript_path).read_text())
    assert envelope["stdout"] == "partial é out\n"
    assert envelope["stderr"] == "err out\n"


@pytest.mark.unit
def test_runner_timeout_overrides_the_tasks_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_claude(tmp_path, monkeypatch, "import time; time.sleep(30)")
    res = ClaudeCodeRunner(timeout_s=0.5).run(
        "hi", model="haiku", effort="low", cwd=tmp_path, timeout_s=600.0
    )
    assert res.status == "timeout" and res.latency_s < 15


@pytest.mark.unit
def test_run_closes_stdin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # `claude -p` waits 3 s for piped input when stdin is open and not a terminal, which
    # inflates every latency. Give this process an open pipe as stdin, so that a child which
    # inherits it blocks on read() until the timeout instead of seeing end-of-file at once.
    _fake_claude(
        tmp_path,
        monkeypatch,
        "import json, sys; print(json.dumps({'result': repr(sys.stdin.read())}))",
    )
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    try:
        os.dup2(read_end, 0)
        res = ClaudeCodeRunner().run("hi", model="haiku", effort="low", cwd=tmp_path, timeout_s=5)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end, write_end):
            os.close(fd)
    assert (res.status, res.output) == ("ok", "''")


@pytest.mark.unit
def test_run_nonzero_rate_limit_stays_rate_limited(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    limit = (FIXTURES / "claude_json_api_limit.json").read_text()
    monkeypatch.setattr(
        "claude_ablation_lab.runner.subprocess.run",
        lambda *a, **k: _fake_proc(limit, returncode=1),
    )
    res = ClaudeCodeRunner(transcript_dir=tmp_path).run(
        "hi", model="haiku", effort="low", cwd=tmp_path
    )
    assert res.status == "rate_limited"  # classification wins over the nonzero override


# --- Phase 3: structured output + per-call permission override ---------------


@pytest.mark.unit
def test_argv_includes_json_schema_when_requested() -> None:
    schema = {"type": "object", "properties": {"x": {"type": "integer"}}}
    argv = ClaudeCodeRunner()._argv("p", "haiku", "low", json_schema=schema)
    assert "--json-schema" in argv
    assert json.loads(argv[argv.index("--json-schema") + 1]) == schema  # serialized inline


@pytest.mark.unit
def test_argv_per_call_permission_mode_overrides_instance() -> None:
    runner = ClaudeCodeRunner(permission_mode="default")
    argv = runner._argv("p", "haiku", "low", permission_mode="acceptEdits")
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"


@pytest.mark.unit
def test_argv_omits_json_schema_by_default() -> None:
    assert "--json-schema" not in ClaudeCodeRunner()._argv("p", "haiku", "low")


@pytest.mark.unit
def test_run_passes_json_schema_through(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, list[str]] = {}
    success = (FIXTURES / "claude_json_success.json").read_text()

    def fake(argv, *a, **k):  # noqa: ANN001, ANN002, ANN003
        captured["argv"] = argv
        return _fake_proc(success)

    monkeypatch.setattr("claude_ablation_lab.runner.subprocess.run", fake)
    ClaudeCodeRunner(transcript_dir=tmp_path).run(
        "hi", model="haiku", effort="low", cwd=tmp_path, json_schema={"type": "object"}
    )
    assert "--json-schema" in captured["argv"]


# --- D6: task-scoped tool policy + mechanism capture ----------


@pytest.mark.unit
def test_argv_per_call_tools_override_the_instance_default() -> None:
    argv = ClaudeCodeRunner()._argv("p", "haiku", "low", tools=("Skill", "Read", "Bash"))
    assert argv[argv.index("--tools") + 1] == "Skill,Read,Bash"


@pytest.mark.unit
def test_argv_empty_tools_means_no_tools_not_all_tools() -> None:
    # `--tools ""` is the CLI's spelling of "none". Omitting the flag would mean "all".
    argv = ClaudeCodeRunner()._argv("p", "haiku", "low", tools=())
    assert argv[argv.index("--tools") + 1] == ""


@pytest.mark.unit
def test_argv_none_tools_falls_back_to_the_instance() -> None:
    argv = ClaudeCodeRunner(tools=("Read",))._argv("p", "haiku", "low", tools=None)
    assert argv[argv.index("--tools") + 1] == "Read"


def _stream(tools: list[str] | None, result: str = "done") -> str:
    """A stream-json capture whose first event reports ``tools`` (None: no such event)."""
    init = [] if tools is None else [{"type": "system", "subtype": "init", "tools": tools}]
    end = {"type": "result", "is_error": False, "result": result, "total_cost_usd": 0.25}
    return "\n".join(json.dumps(e) for e in [*init, end])


@pytest.mark.unit
def test_stream_available_tools_reads_the_init_event() -> None:
    assert stream_available_tools(_stream(["Skill", "Read"])) == frozenset({"Skill", "Read"})
    assert stream_available_tools(_stream([])) == frozenset()  # reported, and empty
    assert stream_available_tools(_stream(None)) is None  # not reported


@pytest.mark.unit
@pytest.mark.parametrize(
    ("reported", "schema", "problem"),
    [
        (["Skill"], None, None),
        (["StructuredOutput", "Skill"], {"type": "object"}, None),  # how --json-schema works
        (["Skill", "Brand New Tool"], None, "Brand New Tool"),  # wider than the task asked for
        ([], None, "Skill"),  # a renamed tool is dropped by the CLI without an error
        (["Skill"], {"type": "object"}, "StructuredOutput"),
        (None, None, "did not report"),
    ],
)
def test_run_fails_closed_unless_the_cell_had_exactly_the_tools_asked_for(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    reported: list[str] | None,
    schema: dict | None,
    problem: str | None,
) -> None:
    monkeypatch.setattr(
        "claude_ablation_lab.runner.subprocess.run", lambda *a, **k: _fake_proc(_stream(reported))
    )
    res = ClaudeCodeRunner(transcript_dir=tmp_path, capture_mechanism=True).run(
        "hi", model="haiku", effort="low", cwd=tmp_path, json_schema=schema
    )
    if problem is None:
        assert res.status == "ok" and res.output == "done"
    else:
        assert res.status == "infra_error" and problem in res.output
        assert res.cost_usd == 0.25 and res.transcript_path  # the spend stays on record


@pytest.mark.unit
@pytest.mark.parametrize(("used", "warns"), [("Skill", False), ("Grep", True)])
def test_run_warns_about_a_used_tool_that_was_not_asked_for(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    used: str,
    warns: bool,
) -> None:
    # The first event lists only the cell's own tools; a skill's subagent can have others.
    call = {"type": "tool_use", "name": used, "id": "x", "input": {}}
    event = json.dumps({"type": "assistant", "message": {"content": [call]}})
    first, last = _stream(["Skill"]).split("\n")
    monkeypatch.setattr(
        "claude_ablation_lab.runner.subprocess.run",
        lambda *a, **k: _fake_proc("\n".join([first, event, last])),
    )
    res = ClaudeCodeRunner(transcript_dir=tmp_path, capture_mechanism=True).run(
        "hi", model="haiku", effort="low", cwd=tmp_path
    )
    assert res.status == "ok" and res.tools_used == (used,)
    assert ("not asked for: ['Grep']" in caplog.text) is warns


@pytest.mark.unit
def test_known_builtin_tools_holds_the_names_tasks_may_declare() -> None:
    assert {"Skill", "StructuredOutput", "Bash", "Read", "Write", "Edit"} <= set(
        KNOWN_BUILTIN_TOOLS
    )
    assert "SlashCommand" not in KNOWN_BUILTIN_TOOLS  # never a real tool name


@pytest.mark.unit
def test_argv_capture_mechanism_uses_stream_json_and_verbose() -> None:
    runner = ClaudeCodeRunner(capture_mechanism=True)
    argv = runner._argv("p", "haiku", "low")
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--verbose" in argv


@pytest.mark.unit
def test_argv_default_capture_mechanism_off_uses_json_no_verbose() -> None:
    argv = ClaudeCodeRunner()._argv("p", "haiku", "low")
    assert argv[argv.index("--output-format") + 1] == "json"
    assert "--verbose" not in argv


@pytest.mark.unit
def test_parse_stream_json_on_real_capture() -> None:
    # A genuine `claude -p ... --output-format stream-json --verbose` capture
    # (2026-07-02, v2.1.198) — not hand-authored. See the fixture file's own
    # provenance note. Trimmed only to drop a leaking system/init preamble that
    # parse_stream_json doesn't read anyway (see runner.py's module docstring).
    text = (FIXTURES / "claude_stream_json_tool_use.txt").read_text()
    payload, tools_used = parse_stream_json(text)
    assert tools_used == ("Bash",)
    assert payload is not None and payload["type"] == "result" and payload["is_error"] is False
    res = result_from_payload(
        payload,
        run_id="r",
        latency_s=1.0,
        transcript_path=None,
        returncode=0,
        tools_used=tools_used,
    )
    assert res.status == "ok"
    assert res.tools_used == ("Bash",)
    assert res.cost_usd > 0


@pytest.mark.unit
def test_parse_stream_json_tolerates_unknown_events_and_stray_lines() -> None:
    lines = [
        json.dumps({"type": "system", "subtype": "hook_started"}),
        "not json at all",
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "..."},
                        {"type": "tool_use", "name": "Skill", "id": "x", "input": {}},
                    ]
                },
            }
        ),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [{"type": "tool_use", "name": "Skill", "id": "y", "input": {}}]
                },
            }
        ),
        json.dumps({"type": "result", "is_error": False, "result": "done"}),
    ]
    payload, tools_used = parse_stream_json("\n".join(lines))
    assert tools_used == ("Skill", "Skill")  # ordered, not deduped — counted downstream
    assert payload == {"type": "result", "is_error": False, "result": "done"}


@pytest.mark.unit
def test_parse_stream_json_no_terminal_result_returns_none_payload() -> None:
    line = json.dumps(
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "x"}]}}
    )
    payload, tools_used = parse_stream_json(line)
    assert payload is None
    assert tools_used == ()


@pytest.mark.unit
def test_run_with_capture_mechanism_populates_tools_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The stored capture had its init event trimmed; put back the one this cell would emit.
    init = json.dumps({"type": "system", "subtype": "init", "tools": ["Bash"]})
    stream_text = init + "\n" + (FIXTURES / "claude_stream_json_tool_use.txt").read_text()
    monkeypatch.setattr(
        "claude_ablation_lab.runner.subprocess.run",
        lambda *a, **k: _fake_proc(stream_text),
    )
    res = ClaudeCodeRunner(transcript_dir=tmp_path, capture_mechanism=True).run(
        "hi", model="haiku", effort="low", cwd=tmp_path, tools=("Bash",)
    )
    assert res.status == "ok"
    assert res.tools_used == ("Bash",)


@pytest.mark.unit
def test_run_without_capture_mechanism_leaves_tools_used_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    success = (FIXTURES / "claude_json_success.json").read_text()
    monkeypatch.setattr(
        "claude_ablation_lab.runner.subprocess.run", lambda *a, **k: _fake_proc(success)
    )
    res = ClaudeCodeRunner(transcript_dir=tmp_path).run(
        "hi", model="haiku", effort="low", cwd=tmp_path
    )
    assert res.status == "ok"
    # None ("not measured"), never () — plain json format has no per-tool events to
    # report, and that must not be misread as "measured, zero tool calls" (D6 fix).
    assert res.tools_used is None


@pytest.mark.unit
def test_run_capture_mechanism_and_json_schema_together_extracts_structured_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A synthetic stream-json capture modeled on two real, directly-observed probes
    # (2026-07-02, v2.1.198): one where StructuredOutput fires cleanly (result
    # carries the schema-shaped JSON), one where denying it produces a
    # "permission was denied" text response instead of the tool_use block below —
    # this fixture is the FIRST (allowed) case, proving the parse path stays correct
    # once StructuredOutput is available.
    events = [
        {"type": "system", "subtype": "init", "tools": ["Skill", "StructuredOutput"]},
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "StructuredOutput",
                        "input": {"classifications": [{"idx": 0, "label": 1}]},
                    }
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "tool_use_id": "toolu_1",
                        "type": "tool_result",
                        "content": "Structured output provided successfully",
                    }
                ]
            },
        },
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": '{"classifications": [{"idx": 0, "label": 1}]}',
            "session_id": "s",
            "total_cost_usd": 0.01,
            "num_turns": 2,
            "usage": {},
            "structured_output": {"classifications": [{"idx": 0, "label": 1}]},
        },
    ]
    stream_text = "\n".join(json.dumps(e) for e in events)
    monkeypatch.setattr(
        "claude_ablation_lab.runner.subprocess.run",
        lambda *a, **k: _fake_proc(stream_text),
    )
    res = ClaudeCodeRunner(transcript_dir=tmp_path, capture_mechanism=True).run(
        "classify",
        model="haiku",
        effort="low",
        cwd=tmp_path,
        json_schema={"type": "object"},
    )
    assert res.status == "ok"
    assert res.tools_used == ("StructuredOutput",)
    assert json.loads(res.output) == {"classifications": [{"idx": 0, "label": 1}]}
