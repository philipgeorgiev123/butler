from __future__ import annotations

import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any

from butler.config import ButlerConfig

logger = logging.getLogger(__name__)


class NullMemory:
    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        return []

    def write(self, content: str, *, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"stored": False, "reason": "memory disabled"}

    def add_turn(self, user: str, assistant: str) -> None:
        return None


class SimpleJsonMemory:
    """Readable local fallback when Mem0/LanceDB embeddings are unavailable."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._items: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._items = list(data.get("items") or [])
        except (json.JSONDecodeError, OSError):
            self._items = []

    def _save(self) -> None:
        self.path.write_text(json.dumps({"items": self._items}, indent=2), encoding="utf-8")

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        tokens = [t for t in re.split(r"\W+", query.lower()) if t]
        if not tokens:
            return [{"memory": i.get("content"), "id": i.get("id")} for i in self._items[-limit:]]
        scored: list[tuple[int, dict[str, Any]]] = []
        for item in self._items:
            text = (item.get("content") or "").lower()
            score = sum(1 for t in tokens if t in text)
            if score:
                scored.append((score, item))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {"memory": i.get("content"), "id": i.get("id"), "score": float(s)}
            for s, i in scored[:limit]
        ]

    def write(self, content: str, *, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        item = {
            "id": str(uuid.uuid4()),
            "content": content.strip(),
            "metadata": metadata or {},
        }
        self._items.append(item)
        self._save()
        return {"stored": True, "id": item["id"], "backend": "simple_json"}

    def add_turn(self, user: str, assistant: str) -> None:
        if any(
            k in user.lower()
            for k in ("prefer", "my name", "i am", "i'm", "remember", "always")
        ):
            self.write(f"User said: {user[:240]}", metadata={"source": "turn"})


class Mem0Memory:
    """Mem0 agent memory layer backed by local LanceDB (vector document store)."""

    def __init__(self, cfg: ButlerConfig):
        self.user_id = cfg.memory.user_id
        self._memory = None
        try:
            from mem0 import Memory

            mem_dir = Path(cfg.data_dir) / "mem0_qdrant"
            mem_dir.mkdir(parents=True, exist_ok=True)
            llm = cfg.llm

            config: dict[str, Any] = {
                "version": "v1.1",
                "vector_store": {
                    "provider": "qdrant",
                    "config": {
                        "collection_name": "butler_memories",
                        "path": str(mem_dir),
                        "embedding_model_dims": 768,
                    },
                },
            }

            if llm.provider == "ollama":
                # Ensure optional dependency is present so Mem0 does not prompt interactively.
                try:
                    import ollama  # noqa: F401
                except ImportError as e:
                    raise RuntimeError(
                        "Install the 'ollama' package for Mem0+Ollama memory support"
                    ) from e
                ollama_host = llm.base_url.rstrip("/")
                if ollama_host.endswith("/v1"):
                    ollama_host = ollama_host[: -len("/v1")]
                if ollama_host.endswith("/api"):
                    ollama_host = ollama_host[: -len("/api")]
                config["llm"] = {
                    "provider": "ollama",
                    "config": {
                        "model": llm.model,
                        "ollama_base_url": ollama_host,
                    },
                }
                config["embedder"] = {
                    "provider": "ollama",
                    "config": {
                        "model": "nomic-embed-text",
                        "ollama_base_url": ollama_host,
                        "embedding_dims": 768,
                    },
                }
            else:
                # openai / xai / lemonade / custom — OpenAI-compatible HTTP
                config["vector_store"]["config"]["embedding_model_dims"] = 1536
                config["llm"] = {
                    "provider": "openai",
                    "config": {
                        "model": llm.model,
                        "api_key": llm.api_key or "lemonade",
                        "openai_base_url": llm.base_url.rstrip("/"),
                    },
                }
                # Lemonade may not expose embeddings; Mem0 init can fail and fall back to JSON.
                config["embedder"] = {
                    "provider": "openai",
                    "config": {
                        "model": "text-embedding-3-small",
                        "api_key": llm.api_key or "lemonade",
                        "openai_base_url": llm.base_url.rstrip("/"),
                    },
                }

            self._memory = Memory.from_config(config)
            logger.info("Mem0 ready with Qdrant at %s", mem_dir)
        except Exception as e:
            logger.warning("Mem0+Qdrant unavailable (%s)", e)
            self._memory = None

    @property
    def available(self) -> bool:
        return self._memory is not None

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        if not self._memory:
            return []
        try:
            result = self._memory.search(query, user_id=self.user_id, limit=limit)
            items = result.get("results", result) if isinstance(result, dict) else result
            out: list[dict[str, Any]] = []
            for item in items or []:
                if isinstance(item, dict):
                    out.append(
                        {
                            "memory": item.get("memory") or item.get("text") or str(item),
                            "score": item.get("score"),
                            "id": item.get("id"),
                        }
                    )
                else:
                    out.append({"memory": str(item)})
            return out
        except Exception as e:
            logger.warning("memory search failed: %s", e)
            return []

    def write(self, content: str, *, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self._memory:
            return {"stored": False, "reason": "mem0 unavailable"}
        try:
            result = self._memory.add(
                content,
                user_id=self.user_id,
                metadata=metadata or {"source": "butler"},
            )
            return {"stored": True, "result": result, "backend": "mem0_qdrant"}
        except Exception as e:
            logger.warning("memory write failed: %s", e)
            return {"stored": False, "error": str(e)}

    def add_turn(self, user: str, assistant: str) -> None:
        if not self._memory:
            return
        try:
            self._memory.add(
                [
                    {"role": "user", "content": user},
                    {"role": "assistant", "content": assistant},
                ],
                user_id=self.user_id,
            )
        except Exception as e:
            logger.warning("memory add_turn failed: %s", e)


class HybridMemory:
    def __init__(self, primary: Mem0Memory | None, fallback: SimpleJsonMemory):
        self.primary = primary if primary and primary.available else None
        self.fallback = fallback

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        hits: list[dict[str, Any]] = []
        if self.primary:
            hits.extend(self.primary.search(query, limit=limit))
        if len(hits) < limit:
            hits.extend(self.fallback.search(query, limit=limit - len(hits)))
        return hits[:limit]

    def write(self, content: str, *, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        fb = self.fallback.write(content, metadata=metadata)
        if self.primary:
            primary = self.primary.write(content, metadata=metadata)
            return {"stored": True, "mem0": primary, "local": fb}
        return fb

    def add_turn(self, user: str, assistant: str) -> None:
        self.fallback.add_turn(user, assistant)
        if self.primary:
            self.primary.add_turn(user, assistant)


def build_memory(cfg: ButlerConfig) -> NullMemory | HybridMemory | SimpleJsonMemory:
    if not cfg.memory.enabled:
        return NullMemory()
    simple = SimpleJsonMemory(Path(cfg.data_dir) / "memory.json")
    mem0 = Mem0Memory(cfg)
    if mem0.available:
        logger.info("Memory backend: Mem0 (Qdrant) + JSON fallback")
        return HybridMemory(mem0, simple)
    logger.info("Memory backend: local JSON (Mem0 unavailable)")
    return simple
