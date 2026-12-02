"""LLM client abstraction.

Two providers behind one interface:
  * MockLLM      - deterministic, offline. Heuristic "semantic" judgement + dictionary translation.
                   Lets tests and the demo run with zero network and zero cost.
  * OpenAILLM    - any OpenAI-compatible endpoint (DeepSeek / Qwen / GLM / OpenAI ...).

Both return the same pydantic models, so the orchestrator never knows which one is behind.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.core.config import get_settings
from app.core.tokens import TokenUsage, UsageAccumulator, estimate_tokens, estimate_tokens_json

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------------------
# Structured output contracts
# --------------------------------------------------------------------------------------
class ClassifiedItem(BaseModel):
    id: str
    need_i18n: bool
    reason: str = ""
    i18n_key: str = ""
    source_text: str = ""
    template_text: str = ""  # with {{var}} placeholders for interpolated expressions
    placeholders: list[str] = Field(default_factory=list)
    confidence: float = 1.0


class ClassificationBatch(BaseModel):
    items: list[ClassifiedItem]


class TranslationItem(BaseModel):
    i18n_key: str
    source_text: str
    translated_text: str


class TranslationBatch(BaseModel):
    items: list[TranslationItem]


class ToolCall(BaseModel):
    id: str = ""
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class LLMResponse(BaseModel):
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: TokenUsage = Field(default_factory=TokenUsage)
    finish_reason: str = "stop"


class LLMError(Exception):
    def __init__(self, message: str, *, retryable: bool = False, status: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class LLMClient(ABC):
    provider: str = "abstract"
    model_name: str = "unknown"

    @abstractmethod
    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        response_model: type[BaseModel] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse: ...

    async def close(self) -> None:  # pragma: no cover - default no-op
        return None


# --------------------------------------------------------------------------------------
# Helpers shared by both providers
# --------------------------------------------------------------------------------------
_JSON_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)


def extract_json(text: str) -> str:
    """Strip markdown fences / leading prose so a model's answer parses as JSON."""
    text = text.strip()
    text = _JSON_FENCE.sub("", text).strip()
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start > 0:
        text = text[start:]
    return text


def parse_model(text: str, model: type[BaseModel]) -> BaseModel:
    return model.model_validate_json(extract_json(text))


async def _with_retries(fn, *, attempts: int = 3, base_delay: float = 1.0) -> Any:
    """Exponential backoff for retryable errors (429 / 5xx / timeouts)."""
    last: Exception | None = None
    for i in range(attempts):
        try:
            return await fn()
        except LLMError as exc:
            last = exc
            if not exc.retryable or i == attempts - 1:
                raise
            await asyncio.sleep(base_delay * (2**i) + random_jitter())
    raise last  # pragma: no cover


def random_jitter() -> float:
    import random

    return random.uniform(0, 0.3)  # noqa: S311 - non-cryptographic


# --------------------------------------------------------------------------------------
# Mock provider
# --------------------------------------------------------------------------------------
# Tiny dictionary so the mock can produce plausible English without a network call.
_MOCK_GLOSSARY: dict[str, str] = {
    "你好": "Hello",
    "用户": "User",
    "用户名": "Username",
    "密码": "Password",
    "登录": "Log in",
    "退出登录": "Log out",
    "保存": "Save",
    "取消": "Cancel",
    "删除": "Delete",
    "编辑": "Edit",
    "新增": "Add",
    "搜索": "Search",
    "提交": "Submit",
    "重置": "Reset",
    "确认": "Confirm",
    "标题": "Title",
    "内容": "Content",
    "名称": "Name",
    "状态": "Status",
    "操作": "Actions",
    "成功": "Success",
    "失败": "Failed",
    "加载中": "Loading",
    "暂无数据": "No data",
    "请输入": "Please enter",
    "请选择": "Please select",
    "共": "Total",
    "条": "items",
    "欢迎": "Welcome",
    "首页": "Home",
    "设置": "Settings",
    "个人中心": "Profile",
    "订单": "Order",
    "商品": "Product",
    "数量": "Quantity",
    "金额": "Amount",
    "日期": "Date",
    "备注": "Remark",
    "类型": "Type",
    "电话": "Phone",
    "邮箱": "Email",
    "地址": "Address",
    "年龄": "Age",
    "已": "already",
    "未": "not",
}


def mock_translate(text: str) -> str:
    """Greedy longest-match dictionary translation, keeping ASCII segments intact."""
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch.isascii():
            j = i
            while j < len(text) and text[j].isascii():
                j += 1
            out.append(text[i:j])
            i = j
            continue
        for size in range(min(6, len(text) - i), 0, -1):
            piece = text[i : i + size]
            if piece in _MOCK_GLOSSARY:
                out.append(_MOCK_GLOSSARY[piece])
                i += size
                break
        else:
            out.append(ch)
            i += 1
    result = " ".join(p for p in out if p)
    result = re.sub(r"\s+", " ", result).strip()
    return result or text


# Contexts that almost never need i18n: logs, comments, tests, regexes, SQL, internal codes.
# Covers JS `console.*`, SLF4J `log.info(...)` / `logger.warn(...)`, and `System.out.println`.
_LOG_CALL = re.compile(
    r"(\bconsole\.(log|info|warn|error|debug)|\b(?:log|logger|LOG|LOGGER)\.\w+\s*\(|System\.(out|err)\.print)"
)
_TEST_FILE = re.compile(r"(\.test\.|\.spec\.|__tests__|/tests?/)")
_PLACEHOLDER_LANG = re.compile(r"\{\{\s*([A-Za-z_$][\w$.]*|\d+)\s*\}\}")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def mock_needs_i18n(item: dict[str, Any]) -> tuple[bool, str]:
    text = item.get("text", "")
    node_type = item.get("node_type", "")
    file_path = item.get("file", "")
    # Only the candidate's own line decides whether it is a log call; neighbouring lines are
    # just context and must not leak that judgement onto user-facing text.
    line_code = item.get("line_code", "") or item.get("context", "")
    if _LOG_CALL.search(line_code):
        return False, "log output is developer-facing"
    if _TEST_FILE.search(file_path):
        return False, "test fixture / assertion"
    if item.get("kind") == "comment" or node_type in {"comment", "line_comment", "block_comment"}:
        return False, "code comment"
    if item.get("kind") == "java_annotation_string":
        return False, "annotation value is API documentation / configuration, not runtime copy"
    # Module scope is NOT rejected here: plain modules are rewritten through the exported
    # i18n instance (`i18n.global.t`). Whether that instance can be imported is decided by the
    # rewriter, which skips the site when it cannot (no guessing, no uncompilable output).
    if not _CJK.search(text):
        return False, "no CJK text"
    # Pure punctuation / single char separators are usually layout noise.
    if len(_CJK.findall(text)) <= 1 and set(text) <= set("：:，,。.、 /|-"):
        return False, "punctuation only"
    return True, "user-facing text"


def mock_make_key(item: dict[str, Any], text: str) -> str:
    file_path = item.get("file", "")
    parts = re.sub(r"^\.?/", "", file_path).lower()
    parts = re.sub(r"\.(tsx?|jsx?|vue|java)$", "", parts)
    parts = re.sub(r"[^a-z0-9/]+", "-", parts).strip("-")
    segs = [
        s
        for s in parts.split("/")
        if s and s not in {"src", "app", "main", "java", "resources", "com", "org", "www", "cn"}
    ]
    stem = "-".join(segs[-2:]) if segs else "common"
    digest = hashlib.sha1(text.encode()).hexdigest()[:8]
    return f"{stem}.{digest}"


class MockLLM(LLMClient):
    provider = "mock"
    model_name = "mock-1"

    def __init__(self) -> None:
        self.acc = UsageAccumulator(model=self.model_name)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        response_model: type[BaseModel] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        await asyncio.sleep(0.05)
        prompt = "\n".join(str(m.get("content", "")) for m in messages)
        if response_model is ClassificationBatch:
            payload = self._find_json(messages, "items")
            items = [ClassifiedItem(**self._classify(it)) for it in payload]
            usage = self.acc.record(estimate_tokens(prompt), estimate_tokens_json(items))
            return LLMResponse(
                content=ClassificationBatch(items=items).model_dump_json(),
                usage=usage,
            )
        if response_model is TranslationBatch:
            payload = self._find_json(messages, "items")
            out = [
                TranslationItem(
                    i18n_key=it["i18n_key"],
                    source_text=it["source_text"],
                    translated_text=mock_translate(it["source_text"]),
                )
                for it in payload
            ]
            usage = self.acc.record(estimate_tokens(prompt), estimate_tokens_json(out))
            return LLMResponse(content=TranslationBatch(items=out).model_dump_json(), usage=usage)
        if tools:
            # Planning / ReAct: the mock returns a fixed "finish" tool call.
            names = [t["function"]["name"] for t in tools]
            finish = next((n for n in names if n in {"finish_plan", "finish"}), names[-1])
            call = ToolCall(id="call_mock_1", name=finish, arguments={})
            usage = self.acc.record(estimate_tokens(prompt), 10)
            return LLMResponse(
                content="",
                tool_calls=[call],
                usage=usage,
                finish_reason="tool_calls",
            )
        usage = self.acc.record(estimate_tokens(prompt), estimate_tokens(prompt) // 4)
        return LLMResponse(content=prompt[:200], usage=usage)

    @staticmethod
    def _find_json(messages: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
        """Locate the JSON array the orchestrator embedded in the user message."""
        for msg in reversed(messages):
            content = msg.get("content") or ""
            if not isinstance(content, str) or key not in content:
                continue
            try:
                data = json.loads(extract_json(content))
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and key in data:
                return list(data[key])
            if isinstance(data, list):
                return data
        return []

    @staticmethod
    def _classify(item: dict[str, Any]) -> dict[str, Any]:
        text = item.get("text", "")
        need, reason = mock_needs_i18n(item)
        if not need:
            return {
                "id": item["id"],
                "need_i18n": False,
                "reason": reason,
                "source_text": text,
                "confidence": 0.9,
            }
        template, placeholders = _extract_placeholders(item)
        return {
            "id": item["id"],
            "need_i18n": True,
            "reason": reason,
            "i18n_key": mock_make_key(item, template),
            "source_text": text,
            "template_text": template,
            "placeholders": placeholders,
            "confidence": 0.85,
        }


def _extract_placeholders(item: dict[str, Any]) -> tuple[str, list[str]]:
    """Turn `共 {count} 条` / `Hello ${name}` style fragments into a {{var}} template.

    The scanner annotates interpolation boundaries; when absent we keep the text verbatim.
    """
    template = item.get("template") or item.get("text", "")
    placeholders = _PLACEHOLDER_LANG.findall(template)
    return template, placeholders


# --------------------------------------------------------------------------------------
# OpenAI-compatible provider
# --------------------------------------------------------------------------------------
class OpenAILLM(LLMClient):
    provider = "openai"

    def __init__(self) -> None:
        from openai import AsyncOpenAI

        s = get_settings()
        if not s.llm_api_key:
            raise LLMError("LLM_API_KEY is required when LLM_PROVIDER=openai")
        self.model_name = s.llm_model or "gpt-4o-mini"
        self._client = AsyncOpenAI(
            api_key=s.llm_api_key,
            base_url=s.llm_base_url or None,
            timeout=s.llm_timeout_seconds,
            max_retries=0,  # we own the retry policy
        )
        self._temperature = s.llm_temperature
        self._sem = asyncio.Semaphore(s.llm_max_concurrency)
        self.acc = UsageAccumulator(model=self.model_name)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        response_model: type[BaseModel] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        async with self._sem:
            return await _with_retries(lambda: self._once(messages, tools, response_model, temperature))

    async def _once(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        response_model: type[BaseModel] | None,
        temperature: float | None,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": self._temperature if temperature is None else temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        elif response_model is not None:
            # Prefer strict JSON schema when the endpoint supports it; fall back to a hint.
            kwargs["response_format"] = {"type": "json_object"}
        try:
            resp = await self._client.chat.completions.create(**kwargs)
        except Exception as exc:  # openai raises many typed errors; normalise them
            raise self._wrap(exc) from exc

        choice = resp.choices[0] if resp.choices else None
        message = choice.message if choice else None
        u = resp.usage
        cached = getattr(u, "prompt_tokens_details", None)
        cached_tokens = getattr(cached, "cached_tokens", 0) or 0 if cached else 0
        usage = self.acc.record(
            u.prompt_tokens if u else 0,
            u.completion_tokens if u else 0,
            cached_tokens,
        )
        tool_calls = [
            ToolCall(
                id=getattr(tc, "id", "") or "",
                name=tc.function.name,
                arguments=_safe_json(tc.function.arguments),
            )
            for tc in (getattr(message, "tool_calls", None) or [])
        ]
        content = message.content if message else ""
        if response_model is not None and not tool_calls:
            try:
                parse_model(content or "", response_model)
            except (ValidationError, ValueError) as exc:
                raise LLMError(f"model output did not match schema: {exc}", retryable=True) from exc
        return LLMResponse(
            content=content or "",
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=choice.finish_reason if choice else "stop",
        )

    @staticmethod
    def _wrap(exc: Exception) -> LLMError:
        status = getattr(exc, "status_code", None)
        name = type(exc).__name__
        retryable = status in (408, 409, 429) or (isinstance(status, int) and status >= 500)
        retryable = retryable or "Timeout" in name or "Connection" in name
        return LLMError(f"{name}: {exc}", retryable=retryable, status=status)

    async def close(self) -> None:
        await self._client.close()


def _safe_json(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {"value": data}
    except json.JSONDecodeError:
        return {"_raw": raw}


# --------------------------------------------------------------------------------------
# Factory
# --------------------------------------------------------------------------------------
_client: LLMClient | None = None


def get_llm() -> LLMClient:
    global _client
    if _client is None:
        s = get_settings()
        _client = MockLLM() if s.is_mock_llm else OpenAILLM()
    return _client


def set_llm(client: LLMClient | None) -> None:
    """Inject a client (tests) or reset the singleton."""
    global _client
    _client = client
