"""Gemini Developer API adapter; advisory-only and disabled unless explicitly configured."""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from typing import Any

from atlas.ai.contracts import AIRequest, AIResponse, AIUnavailable

_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "side": {"type": "STRING", "enum": ["LONG", "SHORT", "HOLD"]},
        "confidence": {"type": "NUMBER"},
        "summary": {"type": "STRING"},
        "evidence": {"type": "ARRAY", "items": {"type": "STRING"}},
        "limitations": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["side", "confidence", "summary", "evidence", "limitations"],
}


class GeminiProvider:
    """Small REST adapter using only the Python standard library."""

    name = "gemini"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._api_key = api_key or os.getenv("GEMINI_API_KEY", "")
        self.model = model or os.getenv("GEMINI_MODEL", "")
        self.timeout_seconds = timeout_seconds
        if not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self._api_key and (len(self._api_key) < 20 or any(c.isspace() for c in self._api_key)):
            raise ValueError("GEMINI_API_KEY has an invalid shape")
        if self.model and ("/" in self.model or any(c.isspace() for c in self.model)):
            raise ValueError("GEMINI_MODEL must be a model identifier")

    async def generate(self, request: AIRequest) -> AIResponse:
        if not self._api_key:
            raise AIUnavailable("GEMINI_API_KEY is not configured")
        if not self.model:
            raise AIUnavailable("GEMINI_MODEL is not configured")
        payload = {
            "systemInstruction": {"parts": [{"text": request.system_prompt}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": request.user_prompt
                            + "\\n\\nDATA_CONTEXT_JSON:\\n"
                            + json.dumps(request.context, ensure_ascii=False, separators=(",", ":"))
                        }
                    ],
                }
            ],
            "generationConfig": {
                "temperature": request.temperature,
                "maxOutputTokens": request.max_tokens,
                "responseMimeType": "application/json",
                "responseSchema": _RESPONSE_SCHEMA,
            },
        }
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        )
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        result = await asyncio.to_thread(self._post, url, body)
        try:
            candidates = result["candidates"]
            parts = candidates[0]["content"]["parts"]
            content = "".join(part.get("text", "") for part in parts)
            usage = result.get("usageMetadata", {})
            input_tokens = int(usage.get("promptTokenCount", 0))
            output_tokens = int(usage.get("candidatesTokenCount", 0))
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise AIUnavailable("Gemini returned an unexpected response envelope") from exc
        if not content.strip():
            raise AIUnavailable("Gemini returned no candidate text")
        return AIResponse(
            provider=self.name,
            model=self.model,
            content=content,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    def _post(self, url: str, body: bytes) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self._api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                if response.status != 200:
                    raise AIUnavailable(f"Gemini HTTP status {response.status}")
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # Do not include response bodies: they may contain request details.
            raise AIUnavailable(f"Gemini HTTP error {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            raise AIUnavailable("Gemini network or response decoding failure") from None
        if not isinstance(data, dict):
            raise AIUnavailable("Gemini response must be an object")
        return data
