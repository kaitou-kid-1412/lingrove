"""ReAct loop used for the non-deterministic phases (repository discovery / verify-fix).

The loop is deliberately small: build context -> call model with tools -> guard -> execute ->
observe, until the model calls `finish_plan` or a guardrail trips. Every iteration is persisted
as an AgentStep and pushed to SSE so the UI shows a live trace.

Tools are registered with a risk level; LOCAL_MUTATION tools require a checkpoint to be
approved first (HITL). REMOTE_MUTATION (git push) is never executed by this loop.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.core.llm import LLMClient, LLMError
from app.orchestrator.context_manager import ContextManager, Turn, compact_log
from app.orchestrator.guardrails import (
    Budget,
    GuardrailError,
    LoopDetector,
    LoopState,
    RiskLevel,
    canonical_args_hash,
)
from app.orchestrator.tracer import Span, Tracer

logger = logging.getLogger(__name__)


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema
    handler: Callable[[dict[str, Any]], Awaitable[str]]
    risk: RiskLevel = RiskLevel.READ_ONLY


@dataclass
class ReactResult:
    finished: bool
    finish_args: dict[str, Any] = field(default_factory=dict)
    steps: int = 0
    stop_reason: str = ""


class ReactLoop:
    def __init__(
        self,
        llm: LLMClient,
        tracer: Tracer,
        *,
        tools: list[ToolSpec],
        budget: Budget | None = None,
        detector: LoopDetector | None = None,
        on_step: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        max_iterations: int = 12,
        nudge_after: int | None = None,
    ) -> None:
        self.llm = llm
        self.tracer = tracer
        self.tools = {t.name: t for t in tools}
        self.budget = budget or Budget.from_settings()
        self.detector = detector or LoopDetector()
        self.loop_state = LoopState()
        self.on_step = on_step
        self.max_iterations = max_iterations
        self.nudge_after = nudge_after

    # ------------------------------------------------------------------ public
    async def run(
        self,
        ctx: ContextManager,
        task_message: str,
        parent_span: Span | None = None,
        finish_tool: str = "finish_plan",
    ) -> ReactResult:
        ctx.add(Turn(role="user", content=task_message))
        tool_schemas = [self._schema(t) for t in self.tools.values()]
        stage = parent_span

        for iteration in range(self.max_iterations):
            if self.nudge_after is not None and iteration == self.nudge_after:
                # Real projects can tempt the model into reading every file forever. At the
                # mid-point of the budget inject one deterministic nudge to finish the plan
                # with the evidence already collected (works for models that never self-stop).
                ctx.add(
                    Turn(
                        role="user",
                        content=(
                            "STOP exploring. You have read enough files. Call finish_plan NOW with "
                            "the best plan supported by the evidence above; do not call any more "
                            "read/list tools."
                        ),
                    )
                )
            messages = ctx.build({"phase": "react", "tools": list(self.tools)})
            async with self.tracer.span(
                "llm.decide", "llm", parent=stage, model_name=self.llm.model_name
            ) as llm_span:
                try:
                    resp = await self.llm.chat(messages, tools=tool_schemas)
                except LLMError as exc:
                    llm_span.status = "error"
                    llm_span.metadata["error"] = str(exc)
                    raise
                llm_span.usage = resp.usage
                llm_span.metadata["finish_reason"] = resp.finish_reason
            self.budget.consume(tokens=resp.usage.total_tokens, cost_usd=resp.usage.cost_usd)
            # OpenAI wire format: the assistant message carries {id, type, function{name,arguments}}
            # and arguments MUST be a JSON string. The previous dict shape is rejected by
            # providers (DeepSeek returns 422 "missing field id").
            wire_calls: list[dict[str, Any]] = []
            for index, tc in enumerate(resp.tool_calls):
                call_id = tc.id or f"call_{self.budget.steps}_{index}"
                tc.id = call_id
                wire_calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                    }
                )
            ctx.add(Turn(role="assistant", content=resp.content, tool_calls=wire_calls))

            if not resp.tool_calls:
                # Model answered in prose; treat as finish with the text as the plan.
                return ReactResult(
                    finished=True,
                    finish_args={"summary": resp.content},
                    steps=self.budget.steps,
                    stop_reason="prose",
                )

            # The model may return several parallel calls in one assistant message (all valid
            # OpenAI tools are returned together). The provider then REQUIRES one tool message
            # per tool_call_id, so execute every call and answer each one.
            finish_call = next((tc for tc in resp.tool_calls if tc.name == finish_tool), None)
            if finish_call is not None:
                return ReactResult(
                    finished=True,
                    finish_args=finish_call.arguments,
                    steps=self.budget.steps,
                    stop_reason="finish_tool",
                )

            for tool_call in resp.tool_calls:
                tool = self.tools.get(tool_call.name)
                if tool is None:
                    observation = f"Unknown tool '{tool_call.name}'. Available: {list(self.tools)}"
                else:
                    nudge = self.detector.check_call(
                        self.loop_state, tool.name, tool_call.arguments
                    )
                    if nudge:
                        observation = nudge
                    else:
                        observation = await self._execute(tool, tool_call.arguments, stage)

                ctx.add(Turn(role="tool", content=observation, tool_call_id=tool_call.id))
                if self.on_step:
                    await self.on_step(
                        {
                            "tool": tool_call.name,
                            "args": tool_call.arguments,
                            "args_hash": canonical_args_hash(tool_call.name, tool_call.arguments),
                            "observation": observation[:500],
                            "thought": resp.content,
                        }
                    )
        raise GuardrailError("MAX_ITERATIONS", f"react loop exceeded max_iterations={self.max_iterations}")

    # ------------------------------------------------------------------ tools
    async def _execute(self, tool: ToolSpec, args: dict[str, Any], parent: Span) -> str:
        async with self.tracer.span(
            f"tool.{tool.name}", "tool", parent=parent, metadata={"args": args}
        ) as sp:
            try:
                if tool.risk == RiskLevel.LOCAL_MUTATION:
                    # Workspace writes go through the PathSandbox in the handler itself; the
                    # risk flag is what makes HITL require approval before this phase runs.
                    pass
                raw = await tool.handler(args)
            except GuardrailError:
                raise
            except Exception as exc:  # tool errors become observations, not crashes
                sp.status = "error"
                sp.metadata["error"] = f"{type(exc).__name__}: {exc}"
                return f"Tool `{tool.name}` failed: {type(exc).__name__}: {exc}"
            sp.metadata["result_chars"] = len(raw)
            return compact_log(raw) if tool.name != "read_file" else raw

    @staticmethod
    def _schema(t: ToolSpec) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            },
        }
