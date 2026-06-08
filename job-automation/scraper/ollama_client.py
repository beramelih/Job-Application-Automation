"""Thin async client for the local Ollama REST API.

Used by the JobAnalyzer (Part 3). Designed to degrade gracefully: if Ollama is
not running or the model is missing, calls raise a typed `OllamaUnavailable`
that callers catch to skip LLM work rather than crashing the scrape.

Ollama endpoints used:
    GET  /api/tags         -> health/model-list check
    POST /api/generate     -> single-prompt completion ({"stream": false})
"""

from __future__ import annotations

import json
from typing import Any, Optional

import httpx
import structlog

log = structlog.get_logger(__name__)


class OllamaUnavailable(RuntimeError):
    """Raised when Ollama can't be reached or the model isn't available."""


class OllamaClient:
    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        model: str = "gemma4:12b",
        timeout: float = 300.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout

    @property
    def model(self) -> str:
        return self._model

    async def health(self) -> bool:
        """Return True if Ollama responds and the configured model is present."""
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(f"{self._base_url}/api/tags")
            resp.raise_for_status()
            tags = resp.json().get("models", [])
            names = {m.get("name", "") for m in tags}
            # Ollama tags look like "gemma4:12b"; allow a loose prefix match too.
            present = self._model in names or any(
                n.split(":")[0] == self._model.split(":")[0] for n in names
            )
            if not present:
                log.warning(
                    "ollama.model_missing",
                    model=self._model,
                    available=sorted(names),
                )
            return present
        except httpx.HTTPError as exc:
            log.warning("ollama.health_failed", base_url=self._base_url, error=str(exc))
            return False

    async def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        json_mode: bool = False,
        options: Optional[dict[str, Any]] = None,
    ) -> str:
        """Run a single-shot completion. Returns the raw response text.

        Raises OllamaUnavailable on transport/HTTP errors so callers can fall back.
        """
        body: dict[str, Any] = {
            "model": self._model,
            "prompt": prompt,
            "stream": False,
        }
        if system:
            body["system"] = system
        if json_mode:
            # Ask Ollama to constrain output to valid JSON.
            body["format"] = "json"
        if options:
            body["options"] = options

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(f"{self._base_url}/api/generate", json=body)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise OllamaUnavailable(str(exc)) from exc

        data = resp.json()
        return data.get("response", "")

    async def generate_json(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        options: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Generate with JSON mode and parse the result into a dict."""
        text = await self.generate(
            prompt, system=system, json_mode=True, options=options
        )
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            log.warning("ollama.json_parse_failed", snippet=text[:200], error=str(exc))
            raise OllamaUnavailable(f"invalid JSON from model: {exc}") from exc
