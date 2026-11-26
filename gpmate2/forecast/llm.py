"""Thin OpenAI Responses API wrapper that returns parsed JSON and token usage."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

LOGGER = logging.getLogger(__name__)


@dataclass
class LLMResult:
    ok: bool
    payload: dict[str, Any] | None
    model: str
    usage: dict[str, int] = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0})
    error: str = ""


def parse_json_object(text: str) -> dict[str, Any] | None:
    """Tolerate code fences and surrounding prose around a JSON object."""
    text = (text or "").strip()
    if not text:
        return None
    candidates = [text] + [m.strip() for m in re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.S)]
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


class LLM:
    def __init__(self, api_key: str, model: str) -> None:
        self.model = model
        self._client = None
        if api_key:
            try:
                from openai import OpenAI  # type: ignore[import-not-found]

                self._client = OpenAI(api_key=api_key)
            except Exception as exc:  # pragma: no cover
                LOGGER.warning("OpenAI client unavailable: %s", exc)

    def json_call(self, system_prompt: str, user_payload: dict[str, Any], retries: int = 1, tools: list[dict[str, Any]] | None = None) -> LLMResult:
        """One Responses API call returning a JSON object. With ``tools`` (e.g. web_search) the
        strict JSON output format is not requested; the prompt must ask for JSON and the
        answer is extracted from the text."""
        if self._client is None:
            return LLMResult(False, None, self.model, error="OpenAI client unavailable")
        user_text = json.dumps(user_payload, ensure_ascii=False, default=str)
        last_error = ""
        for attempt in range(retries + 1):
            try:
                kwargs: dict[str, Any] = {}
                if tools:
                    kwargs["tools"] = tools
                else:
                    kwargs["text"] = {"format": {"type": "json_object"}}
                response = self._client.responses.create(
                    model=self.model,
                    input=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_text}],
                    **kwargs,
                )
            except Exception as exc:
                last_error = f"api error: {exc}"
                LOGGER.warning("LLM call failed (attempt %d): %s", attempt + 1, exc)
                continue
            usage_obj = getattr(response, "usage", None)
            usage = {
                "input_tokens": int(getattr(usage_obj, "input_tokens", 0) or 0),
                "output_tokens": int(getattr(usage_obj, "output_tokens", 0) or 0),
                "total_tokens": int(getattr(usage_obj, "total_tokens", 0) or 0),
            }
            payload = parse_json_object(getattr(response, "output_text", "") or "")
            if payload is not None:
                return LLMResult(True, payload, self.model, usage)
            last_error = "json parse error"
        return LLMResult(False, None, self.model, error=last_error)
