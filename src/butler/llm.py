from __future__ import annotations

import ast
import json
import re
import uuid
from typing import Any, AsyncIterator

import httpx

from butler.config import ButlerConfig, LLMConfig


class LLMError(RuntimeError):
    pass


def parse_tool_call_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        out = json.loads(raw)
        return out if isinstance(out, dict) else {}
    except json.JSONDecodeError:
        return {}


def _parse_object_literal(text: str) -> dict[str, Any] | None:
    """Parse a dict from JSON or Python-literal form (single-quoted keys)."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        out = json.loads(text)
        return out if isinstance(out, dict) else None
    except json.JSONDecodeError:
        pass
    try:
        out = ast.literal_eval(text)
        return out if isinstance(out, dict) else None
    except (ValueError, SyntaxError):
        return None


def _extract_json_object(text: str) -> dict[str, Any] | None:
    text = (text or "").strip()
    if not text:
        return None
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    parsed = _parse_object_literal(text)
    if parsed is not None:
        return parsed
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return _parse_object_literal(text[start : end + 1])
    return None


def normalize_assistant_message(
    message: dict[str, Any],
    *,
    known_tools: set[str] | None = None,
) -> dict[str, Any]:
    """Normalize provider quirks into OpenAI-style tool_calls.

    Lemonade NPU models often emit tool invocations as JSON in `content`
    instead of structured `tool_calls`.
    """
    msg = dict(message)
    if msg.get("content") is None:
        msg["content"] = ""

    if msg.get("tool_calls"):
        if known_tools:
            filtered = []
            for call in msg["tool_calls"]:
                fn = call.get("function") or {}
                name = (fn.get("name") or "").strip()
                if name in known_tools:
                    filtered.append(call)
            msg["tool_calls"] = filtered
        return msg

    obj = _extract_json_object(str(msg.get("content") or ""))
    if not obj:
        return msg

    name = obj.get("name") or obj.get("tool") or obj.get("function")
    if not isinstance(name, str) or not name.strip():
        return msg
    name = name.strip()
    if known_tools is not None and name not in known_tools:
        return msg

    args = obj.get("parameters")
    if args is None:
        args = obj.get("arguments")
    if args is None:
        args = obj.get("args")
    if not isinstance(args, dict):
        args = {}

    msg["tool_calls"] = [
        {
            "id": f"call_{uuid.uuid4().hex[:12]}",
            "type": "function",
            "function": {
                "name": name,
                "arguments": json.dumps(args),
            },
        }
    ]
    msg["content"] = ""
    return msg


def message_has_tool_calls(message: dict[str, Any]) -> bool:
    return bool(message.get("tool_calls"))


def sanitize_messages_for_provider(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lemonade rejects null content."""
    out: list[dict[str, Any]] = []
    for m in messages:
        item = dict(m)
        if item.get("content") is None:
            item["content"] = ""
        out.append(item)
    return out


def _tool_names_from_schemas(tools: list[dict[str, Any]] | None) -> set[str] | None:
    if not tools:
        return None
    names: set[str] = set()
    for t in tools:
        fn = (t.get("function") or {}) if isinstance(t, dict) else {}
        name = fn.get("name")
        if isinstance(name, str) and name.strip():
            names.add(name.strip())
    return names or None


class LLMClient:
    def __init__(self, cfg: LLMConfig | ButlerConfig):
        llm = cfg.llm if isinstance(cfg, ButlerConfig) else cfg
        self.cfg = llm
        self._client = httpx.AsyncClient(
            base_url=llm.base_url.rstrip("/"),
            timeout=llm.timeout_s,
            headers={
                "Authorization": f"Bearer {llm.api_key}",
                "Content-Type": "application/json",
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = "auto",
        stream: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": sanitize_messages_for_provider(messages),
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice

        try:
            resp = await self._client.post("/chat/completions", json=payload)
        except httpx.HTTPError as e:
            raise LLMError(f"LLM request failed: {e}") from e

        if resp.status_code >= 400:
            raise LLMError(f"LLM HTTP {resp.status_code}: {resp.text[:800]}")

        data = resp.json()
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"Unexpected LLM response shape: {data!r}") from e
        return normalize_assistant_message(
            message, known_tools=_tool_names_from_schemas(tools)
        )

    async def chat_stream_text(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[str]:
        """Stream assistant text when no tools are needed for the final reply."""
        payload: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": sanitize_messages_for_provider(messages),
            "stream": True,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "none"

        try:
            async with self._client.stream("POST", "/chat/completions", json=payload) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    raise LLMError(f"LLM HTTP {resp.status_code}: {body[:800]!r}")
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(data)
                        delta = chunk["choices"][0].get("delta") or {}
                        content = delta.get("content")
                        if content:
                            yield content
                    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                        continue
        except LLMError:
            raise
        except httpx.HTTPError as e:
            raise LLMError(f"LLM stream failed: {e}") from e
