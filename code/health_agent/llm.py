"""LLM adapter abstraction with Fake and OpenRouter implementations."""

import json
import os
import time
import urllib.request
from typing import Any


class LLMAdapter:
    """Abstract LLM adapter."""

    def generate(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        raise NotImplementedError


class FakeLLM(LLMAdapter):
    """Fake LLM that always returns no_action. Used for offline testing."""

    def __init__(self, responses: list[dict] | None = None) -> None:
        self.responses = responses or []
        self._idx = 0
        self.calls: list[dict] = []

    def generate(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        self.calls.append({"messages": messages, "tools": tools})
        if self._idx < len(self.responses):
            resp = self.responses[self._idx]
            self._idx += 1
            return resp
        return {
            "decision": {"action": "no_action", "reason": "fake baseline", "evidence": [], "uncertainty": 0.0},
            "tool_calls": None,
        }

    def add_response(self, response: dict) -> None:
        self.responses.append(response)


class OpenRouterAdapter(LLMAdapter):
    """Real OpenRouter adapter using nvidia/nemotron-3-ultra-550b-a55b:free."""

    BASE_URL = "https://openrouter.ai/api/v1"
    MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"

    def __init__(self) -> None:
        self.api_key = os.environ.get("OPENROUTER_API_KEY", "")
        if not self.api_key:
            raise RuntimeError("OPENROUTER_API_KEY not set")

    def generate(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        body: dict[str, Any] = {
            "model": self.MODEL,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": 512,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"{self.BASE_URL}/chat/completions",
            data=data,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )

        start = time.time()
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                result = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            return {"error": str(e), "latency_ms": (time.time() - start) * 1000}

        latency_ms = (time.time() - start) * 1000
        return self._parse_response(result, latency_ms)

    def _parse_response(self, raw: dict, latency_ms: float) -> dict:
        try:
            choice = raw["choices"][0]
            msg = choice.get("message", {})
            content = msg.get("content", "")

            tool_calls = msg.get("tool_calls")
            if tool_calls:
                parsed = []
                for tc in tool_calls:
                    func = tc.get("function", {})
                    try:
                        args = json.loads(func.get("arguments", "{}"))
                    except json.JSONDecodeError:
                        args = {}
                    parsed.append({"name": func.get("name", ""), "arguments": args})
                return {"decision": None, "tool_calls": parsed, "latency_ms": latency_ms}

            # Try to parse decision from content
            try:
                decision = json.loads(content) if content else {}
            except json.JSONDecodeError:
                decision = {"action": "no_action", "reason": content, "evidence": [], "uncertainty": 0.5}

            return {"decision": decision, "tool_calls": None, "latency_ms": latency_ms}
        except Exception as e:
            return {"error": str(e), "latency_ms": latency_ms, "decision": None, "tool_calls": None}


def parse_llm_decision(response: dict) -> dict:
    """Parse LLM response into a normalized decision dict."""
    if "error" in response:
        return {"action": "no_action", "reason": f"LLM error: {response['error']}", "evidence": [], "uncertainty": 0.5}

    dec = response.get("decision") or {}
    return {
        "action": dec.get("action", "no_action"),
        "reason": dec.get("reason", ""),
        "evidence": dec.get("evidence", []),
        "uncertainty": float(dec.get("uncertainty", 0.5)),
    }
