from __future__ import annotations

import json
import logging
from typing import Any, Callable

logger = logging.getLogger(__name__)


def _ok(data: Any) -> str:
    return json.dumps({"ok": True, "data": data}, default=str)


def _err(message: str) -> str:
    return json.dumps({"ok": False, "error": message})


RESEARCH_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the web for current facts. Use only when the user asks you to look "
                "something up or clearly needs an external/current fact. Returns short snippets."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
    },
]


def make_research_handlers(
    *,
    enabled: bool,
    default_max_results: int = 5,
) -> dict[str, Callable[[dict[str, Any]], str]]:
    def web_search(args: dict[str, Any]) -> str:
        if not enabled:
            return _err("web research is disabled")
        query = (args.get("query") or "").strip()
        if not query:
            return _err("query is required")
        try:
            limit = int(args.get("max_results") or default_max_results)
        except (TypeError, ValueError):
            limit = default_max_results
        limit = max(1, min(limit, 10))

        try:
            from ddgs import DDGS
        except ImportError:
            try:
                from duckduckgo_search import DDGS  # type: ignore
            except ImportError:
                return _err("ddgs package is not installed")

        results: list[dict[str, str]] = []
        try:
            with DDGS() as ddgs:
                for item in ddgs.text(query, max_results=limit):
                    results.append(
                        {
                            "title": str(item.get("title") or ""),
                            "url": str(item.get("href") or item.get("link") or ""),
                            "snippet": str(item.get("body") or item.get("snippet") or ""),
                        }
                    )
        except Exception as e:
            logger.warning("web_search failed: %s", e)
            return _err(f"search failed: {e}")

        return _ok({"query": query, "results": results})

    return {"web_search": web_search}
