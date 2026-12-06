"""Provider-agnostic LLM client returning parsed JSON.

Supported providers: anthropic, openai, gemini, ollama. Choose with LLM_PROVIDER.
"""
import json
import re
import threading
import time

import httpx

from app.config import get_settings

DEFAULT_MODELS = {
    "anthropic": "claude-haiku-5-5",
    "openai": "gpt-4o-mini",
    "gemini": "gemini-2.5-flash",
    "ollama": "qwen2.5:7b",
}


class LLMError(Exception):
    pass


_rate_lock = threading.Lock()
_last_call = [0.0]


def _throttle(rpm: int) -> None:
    """Space out calls to stay under a requests-per-minute limit (per worker process)."""
    if rpm <= 0:
        return
    interval = 60.0 / rpm
    with _rate_lock:
        wait = _last_call[0] + interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.monotonic()


def _parse_json(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise LLMError("LLM did not return JSON")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"Invalid JSON from LLM: {exc}") from exc


class LLMClient:
    def __init__(self, provider: str | None = None, model: str | None = None):
        s = get_settings()
        self.settings = s
        self.provider = (provider or s.llm_provider).lower()
        if self.provider not in DEFAULT_MODELS:
            raise LLMError(f"Unknown LLM provider '{self.provider}'")
        self.model = model or s.llm_model or DEFAULT_MODELS[self.provider]
        self.usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0}

    @property
    def name(self) -> str:
        return f"llm:{self.provider}:{self.model}"

    def complete_json(self, system: str, user: str, retries: int = 4) -> dict:
        last: Exception | None = None
        for attempt in range(retries + 1):
            try:
                _throttle(self.settings.llm_rpm)
                raw = getattr(self, f"_call_{self.provider}")(system, user)
                self.usage["calls"] += 1
                return _parse_json(raw)
            except httpx.HTTPStatusError as exc:
                last = exc
                if exc.response.status_code == 429 or exc.response.status_code >= 500:
                    # rate limited / overloaded (common on free tiers): honour Retry-After, else back off
                    try:
                        wait = float(exc.response.headers.get("retry-after", ""))
                    except ValueError:
                        wait = 15.0 * (attempt + 1)
                    time.sleep(min(max(wait, 5.0), 65.0))
                else:
                    # 400/401/403/404: retrying will not help - keep the provider's explanation
                    body = exc.response.text[:300].replace("\n", " ")
                    last = LLMError(f"HTTP {exc.response.status_code} from {exc.request.url}: {body}")
                    break
            except (httpx.HTTPError, LLMError, KeyError, IndexError) as exc:
                last = exc
                time.sleep(1.5 * (attempt + 1))
            except Exception as exc:  # SDK-specific errors (rate limit, overloaded)
                last = exc
                time.sleep(2.0 * (attempt + 1))
        raise LLMError(f"{self.provider} failed after {retries + 1} attempts: {last}")

    # --- providers -------------------------------------------------------------------
    def _call_anthropic(self, system: str, user: str) -> str:
        import anthropic

        if not self.settings.anthropic_api_key:
            raise LLMError("ANTHROPIC_API_KEY is not set")
        client = anthropic.Anthropic(api_key=self.settings.anthropic_api_key, timeout=self.settings.llm_timeout_s,
                                     max_retries=2)
        msg = client.messages.create(model=self.model, max_tokens=4096, temperature=0, system=system,
                                     messages=[{"role": "user", "content": user}])
        self.usage["input_tokens"] += msg.usage.input_tokens
        self.usage["output_tokens"] += msg.usage.output_tokens
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")

    def _call_openai(self, system: str, user: str) -> str:
        if not self.settings.openai_api_key:
            raise LLMError("OPENAI_API_KEY is not set")
        r = httpx.post(f"{self.settings.openai_base_url.rstrip('/')}/chat/completions", timeout=self.settings.llm_timeout_s,
                       headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
                       json={"model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
                             "messages": [{"role": "system", "content": system},
                                          {"role": "user", "content": user}]})
        r.raise_for_status()
        data = r.json()
        usage = data.get("usage", {})
        self.usage["input_tokens"] += usage.get("prompt_tokens", 0)
        self.usage["output_tokens"] += usage.get("completion_tokens", 0)
        return data["choices"][0]["message"]["content"]

    def _call_gemini(self, system: str, user: str) -> str:
        if not self.settings.gemini_api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        r = httpx.post(url, timeout=self.settings.llm_timeout_s,
                       headers={"x-goog-api-key": self.settings.gemini_api_key},
                       json={"systemInstruction": {"parts": [{"text": system}]},
                             "contents": [{"role": "user", "parts": [{"text": user}]}],
                             "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}})
        r.raise_for_status()
        data = r.json()
        meta = data.get("usageMetadata", {})
        self.usage["input_tokens"] += meta.get("promptTokenCount", 0)
        self.usage["output_tokens"] += meta.get("candidatesTokenCount", 0)
        return data["candidates"][0]["content"]["parts"][0]["text"]

    def _call_ollama(self, system: str, user: str) -> str:
        r = httpx.post(f"{self.settings.ollama_url.rstrip('/')}/api/chat", timeout=self.settings.llm_timeout_s * 3,
                       json={"model": self.model, "stream": False, "format": "json",
                             "options": {"temperature": 0},
                             "messages": [{"role": "system", "content": system},
                                          {"role": "user", "content": user}]})
        r.raise_for_status()
        data = r.json()
        self.usage["input_tokens"] += data.get("prompt_eval_count", 0)
        self.usage["output_tokens"] += data.get("eval_count", 0)
        return data["message"]["content"]
