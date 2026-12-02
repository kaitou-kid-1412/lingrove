"""ReAct loop tests: the agent path, driven by a scripted LLM.

With the mock LLM the planning stage is deterministic (no agent), so the ReAct engine itself
would otherwise never execute in CI. A scripted client plays the model: it emits tool calls in
a fixed order and asserts on what the loop does with them — tool execution, observations,
loop detection, budget fuses and the finish contract.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.core.config import reset_settings_cache  # noqa: E402
from app.core.llm import (
    BaseModel,
    ClassificationBatch,
    LLMClient,
    LLMResponse,
    ToolCall,
    set_llm,
)
from app.core.tokens import TokenUsage  # noqa: E402
from app.orchestrator.context_manager import ContextManager  # noqa: E402
from app.orchestrator.guardrails import (  # noqa: E402
    Budget,
    GuardrailError,
    LoopDetector,
    LoopState,
)
from app.orchestrator.planning import build_planning_tools, detect_framework  # noqa: E402
from app.orchestrator.react_loop import ReactLoop  # noqa: E402
from app.orchestrator.tracer import Span  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "demo-react-ts"


class TracerStub:
    """Records spans without a database (same Span type the real tracer uses)."""

    def __init__(self) -> None:
        self.spans: list[Span] = []

    def span(self, name, span_type="stage", parent=None, model_name="", metadata=None):
        outer = self

        class _Ctx:
            async def __aenter__(self_inner):
                self_inner.span = Span(
                    span_id=len(outer.spans) + 1,
                    name=name,
                    span_type=span_type,
                    parent_id=parent.span_id if parent else None,
                    started=0.0,
                    model_name=model_name,
                    metadata=dict(metadata or {}),
                )
                outer.spans.append(self_inner.span)
                return self_inner.span

            async def __aexit__(self_inner, *exc):
                return False

        return _Ctx()


class ScriptedLLM(LLMClient):
    """Plays a fixed script of tool calls, then finishes. Records the messages it receives."""

    provider = "scripted"
    model_name = "scripted-1"

    def __init__(self, calls: list[ToolCall], *, finish: dict | None = None, usage: TokenUsage | None = None):
        self.calls = list(calls)
        self.finish = finish or {}
        self.usage = usage or TokenUsage(prompt_tokens=10, completion_tokens=5, cost_usd=0.001)
        self.seen: list[list[dict]] = []
        self.system_prompts: list[str] = []

    async def chat(
        self, messages, *, tools=None, response_model: type[BaseModel] | None = None, temperature=None
    ):
        self.seen.append(messages)
        self.system_prompts = [m["content"] for m in messages if m["role"] == "system"]
        if response_model is ClassificationBatch:  # not used here
            raise AssertionError("react tests never classify")
        if self.calls:
            return LLMResponse(content="", tool_calls=[self.calls.pop(0)], usage=self.usage)
        names = [t["function"]["name"] for t in (tools or [])]
        finish_name = "finish_plan" if "finish_plan" in names else (names[-1] if names else "finish")
        return LLMResponse(
            content="plan complete",
            tool_calls=[ToolCall(name=finish_name, arguments=self.finish)],
            usage=self.usage,
        )


@pytest.fixture(autouse=True)
def _settings(tmp_path: Path):
    os.environ["DATA_DIR"] = str(tmp_path / "data")
    os.environ["LLM_PROVIDER"] = "openai"  # a non-mock provider so nothing short-circuits
    reset_settings_cache()
    yield
    os.environ["LLM_PROVIDER"] = "mock"
    reset_settings_cache()
    set_llm(None)


@pytest.fixture
def repo() -> Path:
    dst = Path(tempfile.mkdtemp()) / "repo"
    shutil.copytree(FIXTURE, dst, ignore=shutil.ignore_patterns("node_modules", ".git"))
    return dst


def _ctx() -> ContextManager:
    ctx = ContextManager()
    ctx.set_system("You are the planning agent. Call finish_plan when ready.")
    return ctx


@pytest.mark.asyncio
async def test_react_loop_executes_tools_and_finishes(repo):
    llm = ScriptedLLM(
        [
            ToolCall(name="list_files", arguments={"pattern": "src/**/*"}),
            ToolCall(name="read_file", arguments={"path": "package.json"}),
            ToolCall(name="search_code", arguments={"query": "createI18n|useTranslation|vue-i18n"}),
            ToolCall(name="load_skill", arguments={"framework": "react"}),
        ],
        finish={"framework": "react", "locale_dir": "src/locales", "i18n_library": "react-i18next"},
    )
    steps: list[dict] = []

    async def on_step(info):
        steps.append(info)

    loop = ReactLoop(
        llm,
        TracerStub(),
        tools=build_planning_tools(repo),
        budget=Budget(max_steps=10, max_tokens=10_000, max_cost_usd=1.0),
        on_step=on_step,
    )
    result = await loop.run(_ctx(), "Plan the migration of this repository.")

    assert result.finished and result.stop_reason == "finish_tool"
    assert result.finish_args["framework"] == "react"
    assert [s["tool"] for s in steps] == ["list_files", "read_file", "search_code", "load_skill"]
    # observations actually came back from the deterministic tools
    assert "LoginForm.tsx" in steps[0]["observation"]
    assert '"react"' in steps[1]["observation"]
    assert "useTranslation" in steps[2]["observation"]
    assert "react-i18next" in steps[3]["observation"]  # the skill markdown was loaded
    assert len(llm.seen) == 5  # four tool rounds + the finish round


@pytest.mark.asyncio
async def test_react_loop_nudges_on_repeated_calls(repo):
    same = ToolCall(name="read_file", arguments={"path": "package.json"})
    llm = ScriptedLLM([same, same, same], finish={"framework": "react", "locale_dir": "src/locales"})
    steps: list[dict] = []

    loop = ReactLoop(
        llm,
        TracerStub(),
        tools=build_planning_tools(repo),
        budget=Budget(max_steps=10, max_tokens=10_000, max_cost_usd=1.0),
        on_step=lambda info: _collect(steps, info),
    )
    result = await loop.run(_ctx(), "Plan.")
    assert result.finished
    # 2nd identical call is blocked with a reflective nudge instead of re-running the tool
    observed = [s["observation"] for s in steps]
    assert "already called `read_file`" in observed[1]
    # the nudge reaches the model as an observation on the next round
    assert any(
        "already called `read_file`" in m.get("content", "") for m in llm.seen[-1] if m.get("role") == "tool"
    )
    assert loop.loop_state.nudges >= 2


async def _collect(sink: list[dict], info: dict) -> None:
    sink.append(info)


@pytest.mark.asyncio
async def test_react_loop_stops_on_step_budget(repo):
    # Never finishes: a fresh argument each round so loop detection does not fire first.
    calls = [ToolCall(name="read_file", arguments={"path": f"src/f{i}.tsx"}) for i in range(20)]
    llm = ScriptedLLM(calls)
    loop = ReactLoop(
        llm,
        TracerStub(),
        tools=build_planning_tools(repo),
        budget=Budget(max_steps=3, max_tokens=10_000, max_cost_usd=1.0),
    )
    with pytest.raises(GuardrailError) as exc:
        await loop.run(_ctx(), "Plan.")
    assert exc.value.code == "MAX_STEPS"


@pytest.mark.asyncio
async def test_react_loop_stops_on_token_budget(repo):
    calls = [ToolCall(name="read_file", arguments={"path": f"src/f{i}.tsx"}) for i in range(20)]
    llm = ScriptedLLM(calls, usage=TokenUsage(prompt_tokens=500, completion_tokens=500, cost_usd=0.01))
    loop = ReactLoop(
        llm,
        TracerStub(),
        tools=build_planning_tools(repo),
        budget=Budget(max_steps=50, max_tokens=1200, max_cost_usd=100.0),
    )
    with pytest.raises(GuardrailError) as exc:
        await loop.run(_ctx(), "Plan.")
    assert exc.value.code == "MAX_TOKENS"


@pytest.mark.asyncio
async def test_react_loop_stops_on_cost_budget(repo):
    calls = [ToolCall(name="read_file", arguments={"path": f"src/f{i}.tsx"}) for i in range(20)]
    llm = ScriptedLLM(calls, usage=TokenUsage(prompt_tokens=10, completion_tokens=10, cost_usd=0.4))
    loop = ReactLoop(
        llm,
        TracerStub(),
        tools=build_planning_tools(repo),
        budget=Budget(max_steps=50, max_tokens=1_000_000, max_cost_usd=0.9),
    )
    with pytest.raises(GuardrailError) as exc:
        await loop.run(_ctx(), "Plan.")
    assert exc.value.code == "MAX_COST"


@pytest.mark.asyncio
async def test_react_loop_reports_unknown_tools_and_tool_failures(repo):
    llm = ScriptedLLM(
        [
            ToolCall(name="nope", arguments={}),
            ToolCall(name="read_file", arguments={"path": "../../etc/passwd"}),
            ToolCall(name="read_file", arguments={"path": "package.json"}),
        ],
        finish={"framework": "react", "locale_dir": "src/locales"},
    )
    steps: list[dict] = []
    loop = ReactLoop(
        llm,
        TracerStub(),
        tools=build_planning_tools(repo),
        budget=Budget(max_steps=10, max_tokens=100_000, max_cost_usd=10.0),
        on_step=lambda info: _collect(steps, info),
    )
    result = await loop.run(_ctx(), "Plan.")
    assert result.finished
    assert "Unknown tool 'nope'" in steps[0]["observation"]
    # the sandbox rejects the escape; the loop turns it into an observation, not a crash
    assert "escapes repository" in steps[1]["observation"]


@pytest.mark.asyncio
async def test_prefix_stays_cacheable_and_working_state_is_volatile(repo):
    """The stable prefix (system + skill) must be byte-identical across rounds."""
    llm = ScriptedLLM(
        [ToolCall(name="list_files", arguments={"pattern": "*"})],
        finish={"framework": "react", "locale_dir": "src/locales"},
    )
    ctx = _ctx()
    ctx.append_to_prefix("system", "Framework skill (react): …rules…")
    loop = ReactLoop(
        llm,
        TracerStub(),
        tools=build_planning_tools(repo),
        budget=Budget(max_steps=5, max_tokens=100_000, max_cost_usd=10.0),
    )
    await loop.run(ctx, "Plan.")

    # The cacheable prefix is exactly [system prompt, loaded skill]: same bytes every round.
    prefix_len = 2
    assert [m["role"] for m in llm.seen[0][:prefix_len]] == ["system", "system"]
    assert llm.seen[0][:prefix_len] == llm.seen[-1][:prefix_len]
    assert llm.seen[-1][0]["content"] == "You are the planning agent. Call finish_plan when ready."
    assert llm.seen[-1][1]["content"].startswith("Framework skill")
    # Everything volatile (working state, task, tool traffic) comes after the prefix.
    assert llm.seen[-1][prefix_len]["content"].startswith("Working state:")
    assert llm.seen[-1][prefix_len + 1] == {"role": "user", "content": "Plan."}


@pytest.mark.asyncio
async def test_stalled_signatures_abort_the_fix_loop():
    """Three identical validation signatures mean no progress: the loop hands over to a human."""
    detector = LoopDetector()
    state = LoopState()
    assert detector.check_signature(state, "TS2322 same file") is False
    assert detector.check_signature(state, "TS2322 same file") is False
    assert detector.check_signature(state, "TS2322 same file") is True
    # a changed error means the agent is making progress again
    state2 = LoopState()
    for sig in ("E1", "E1", "E2"):
        last = detector.check_signature(state2, sig)
    assert last is False


@pytest.mark.asyncio
async def test_framework_detection_covers_all_three(repo):
    assert detect_framework(repo) == "react"
    assert detect_framework(Path(__file__).resolve().parents[2] / "fixtures" / "demo-vue3") == "vue"
    assert (
        detect_framework(Path(__file__).resolve().parents[2] / "fixtures" / "demo-springboot") == "springboot"
    )

class ParallelCallLLM(LLMClient):
    """Returns TWO parallel tool calls in one assistant message, then finish_plan."""

    provider = "parallel"
    model_name = "parallel-1"

    def __init__(self) -> None:
        self.calls = 0
        self.seen: list[list[dict]] = []

    async def chat(self, messages, *, tools=None, response_model=None, temperature=None):
        self.seen.append(messages)
        self.calls += 1
        usage = TokenUsage(prompt_tokens=10, completion_tokens=5, cost_usd=0.001)
        if self.calls == 1:
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(id="call_a", name="list_files", arguments={"pattern": "src/**/*"}),
                    ToolCall(id="call_b", name="read_file", arguments={"path": "package.json"}),
                ],
                usage=usage,
            )
        names = [t["function"]["name"] for t in (tools or [])]
        finish_name = "finish_plan" if "finish_plan" in names else (names[-1] if names else "finish")
        return LLMResponse(
            content="",
            tool_calls=[ToolCall(id="call_finish", name=finish_name, arguments={"framework": "react"})],
            usage=usage,
        )


@pytest.mark.asyncio
async def test_parallel_tool_calls_all_get_responses(repo):
    llm = ParallelCallLLM()
    tools = build_planning_tools(repo)
    steps: list[dict] = []

    async def on_step(info: dict) -> None:
        steps.append(info)

    loop = ReactLoop(
        llm,
        TracerStub(),
        tools=tools,
        budget=Budget(max_steps=10, max_tokens=100_000, max_cost_usd=1.0),
        on_step=on_step,
    )
    result = await loop.run(_ctx(), "explore the repo and plan", finish_tool="finish_plan")
    assert result.finished and result.stop_reason == "finish_tool"
    assert len(steps) == 2  # every parallel call executed

    # The follow-up request must contain the assistant tool_calls followed by one tool message
    # per tool_call_id (OpenAI protocol requirement; DeepSeek rejects anything else).
    follow_up = llm.seen[1]
    assistant_idx = next(i for i, msg in enumerate(follow_up) if msg.get("tool_calls"))
    assistant = follow_up[assistant_idx]
    ids = [call["id"] for call in assistant["tool_calls"]]
    assert ids == ["call_a", "call_b"]
    tool_msgs = [msg for msg in follow_up[assistant_idx + 1 :] if msg["role"] == "tool"]
    assert [msg["tool_call_id"] for msg in tool_msgs] == ids


def test_context_trim_keeps_valid_tool_pairs():
    ctx = _ctx()
    from app.orchestrator.context_manager import Turn

    ctx.add(Turn(role="user", content="task"))
    for i in range(10):
        ctx.add(
            Turn(
                role="assistant",
                content="",
                tool_calls=[
                    {
                        "id": f"call_{i}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
            )
        )
        ctx.add(Turn(role="tool", content="ok", tool_call_id=f"call_{i}"))
    recent, summary = ctx.summarise_older(2)
    assert recent and recent[0]["role"] != "tool"
    open_ids: set[str] = set()
    for msg in recent:
        if msg["role"] == "assistant" and msg.get("tool_calls"):
            open_ids = {call["id"] for call in msg["tool_calls"]}
        elif msg["role"] == "tool":
            assert msg["tool_call_id"] in open_ids
    assert summary
