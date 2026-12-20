"""Text-model wrapper used for script writing, scholarly review and image (vision) checks.

Two providers share one interface, `json_call(...)` → dict:
  * gemini  – Google Gemini API, free tier (GEMINI_API_KEY). Default.
  * claude  – Anthropic Claude API, paid (ANTHROPIC_API_KEY).
Choose with `llm.provider` in config.yaml.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image

from .config import ConfigError

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


class LLM:
    """Common interface. `content` is a list of blocks: {"type": "text", "text": ...} or image_block(...)."""

    provider = "none"

    def __init__(self) -> None:
        self.usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0}
        self._usage_lock = threading.Lock()

    def _add_usage(self, inp: int | None, out: int | None) -> None:
        with self._usage_lock:
            self.usage["input_tokens"] += inp or 0
            self.usage["output_tokens"] += out or 0

    def json_call(self, *, system: str, content: list[dict] | str, schema: dict, effort: str = "high",
                  max_tokens: int = 32000, what: str = "llm", role: str = "script") -> dict:
        raise NotImplementedError


def make_llm(cfg: dict) -> LLM:
    provider = cfg["llm"].get("provider", "gemini")
    if provider == "gemini":
        return GeminiLLM(cfg)
    if provider == "claude":
        return ClaudeLLM(cfg)
    raise ConfigError(f"llm.provider must be 'gemini' or 'claude', not {provider!r}")


def llm_ready(cfg: dict) -> bool:
    """True when the configured provider has an API key (used by `preview`, where the LLM is optional)."""
    if cfg["llm"].get("provider", "gemini") == "claude":
        return bool(os.environ.get("ANTHROPIC_API_KEY"))
    return bool(_gemini_key())


def llm_key_name(cfg: dict) -> str:
    return "ANTHROPIC_API_KEY" if cfg["llm"].get("provider", "gemini") == "claude" else "GEMINI_API_KEY"


def image_block(path: Path, max_side: int = 1280) -> dict:
    """Downscaled JPEG as a base64 image block (smaller = faster, enough for QA)."""
    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88)
    data = base64.standard_b64encode(buf.getvalue()).decode("ascii")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def _parse_json(text: str | None, what: str) -> dict:
    if not text:
        raise LLMError(f"{what}: empty reply")
    text = text.strip()
    if text.startswith("```"):  # tolerate a fenced reply
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise LLMError(f"{what}: reply was not valid JSON: {text[:300]}") from e
    if not isinstance(data, dict):
        raise LLMError(f"{what}: reply was not a JSON object")
    return data


def schema_problems(value: Any, schema: dict, path: str = "$") -> list[str]:
    """Small JSON-schema check (type, required, enum, items) so a malformed reply fails clearly."""
    problems: list[str] = []
    typ = schema.get("type")
    types = typ if isinstance(typ, list) else [typ] if typ else []
    py = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float),
          "boolean": bool, "null": type(None)}
    if types and not any(isinstance(value, py[t]) and not (t in ("integer", "number") and isinstance(value, bool))
                         for t in types if t in py):
        return [f"{path}: expected {'/'.join(types)}"]
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: {value!r} not one of {schema['enum']}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                problems.append(f"{path}.{key}: missing")
        for key, sub in schema.get("properties", {}).items():
            if key in value:
                problems += schema_problems(value[key], sub, f"{path}.{key}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            problems += schema_problems(item, schema["items"], f"{path}[{i}]")
    return problems


# ─────────────────────────────────────────────────────────────────────────────
# Gemini (free tier)
# ─────────────────────────────────────────────────────────────────────────────

def _gemini_key() -> str | None:
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


class _Skip(Exception):
    """This model can't answer this request; try the next model in the list."""


class GeminiLLM(LLM):
    provider = "gemini"
    # finish reasons that mean "this model declined"; another model may still answer
    DECLINED = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "LANGUAGE", "OTHER",
                "MODEL_ARMOR", "MALFORMED_RESPONSE"}
    LEVELS = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}

    def __init__(self, cfg: dict, client: Any = None):
        super().__init__()
        g = cfg["llm"].get("gemini", {})
        self.models = {
            "script": list(g.get("script_models") or ["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"]),
            "qa": list(g.get("qa_models") or ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-helium"]),
        }
        rpm = float(g.get("requests_per_minute", 5) or 0)
        self.min_interval = 60.0 / rpm if rpm > 0 else 0.0
        self.max_output_tokens = int(g.get("max_output_tokens", 65536))
        self.minute_retries = int(g.get("rate_limit_retries", 3))
        # A request with no answer by its timeout counts as a busy try (picture checks are quick, so they get less).
        self.timeout_ms = int(float(g.get("timeout_seconds", 300)) * 1000)
        self.role_timeout_ms = {"qa": int(float(g.get("qa_timeout_seconds", 120)) * 1000)}
        # A busy model ("high demand", 5xx, no answer) gets len(busy_waits) + 1 tries with these waits between,
        # then the next (lighter) model. It is not skipped for later calls: every request starts with the best model.
        self.busy_waits = [float(w) for w in (g.get("busy_waits") or [60, 120])]
        self.safety = g.get("safety_threshold", "BLOCK_ONLY_HIGH")
        self._lock = threading.Lock()
        self._last_call: dict[str, float] = {}
        self._model_locks: dict[str, threading.Lock] = {}
        self.exhausted: set[str] = set()  # models whose free daily quota ran out (or that no longer exist)
        if client is not None:
            self.client = client
        else:
            key = _gemini_key()
            if not key:
                raise ConfigError("GEMINI_API_KEY is not set (free key: https://aistudio.google.com/apikey)")
            from google import genai
            from google.genai import types

            self.client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=self.timeout_ms))

    # ── helpers ───────────────────────────────────────────────────────────
    @staticmethod
    def _parts(content: list[dict] | str) -> list:
        from google.genai import types

        if isinstance(content, str):
            return [types.Part.from_text(text=content)]
        parts = []
        for block in content:
            if block.get("type") == "text":
                parts.append(types.Part.from_text(text=block["text"]))
            elif block.get("type") == "image":
                src = block["source"]
                parts.append(types.Part.from_bytes(data=base64.b64decode(src["data"]), mime_type=src["media_type"]))
            else:
                raise LLMError(f"unsupported content block {block.get('type')!r}")
        return parts

    def _config(self, system: str, schema: dict, effort: str, timeout_ms: int | None = None):
        from google.genai import types

        cats = ("HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
                "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")
        return types.GenerateContentConfig(
            http_options=types.HttpOptions(timeout=timeout_ms or self.timeout_ms),
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=schema,
            max_output_tokens=self.max_output_tokens,  # includes thinking tokens on Gemini
            thinking_config=types.ThinkingConfig(thinking_level=self.LEVELS.get(effort, "high")),
            # epic battles (Kurukshetra, Lanka) must not be blocked by default thresholds
            safety_settings=[types.SafetySetting(category=c, threshold=self.safety) for c in cats],
        )

    def _throttle(self, model: str) -> None:
        """Keep each model under the free per-minute request limit (calls from parallel threads queue up)."""
        if not self.min_interval:
            return
        with self._lock:
            mlock = self._model_locks.setdefault(model, threading.Lock())
        with mlock:
            wait = self._last_call.get(model, 0.0) + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_call[model] = time.monotonic()

    @staticmethod
    def _quota_info(err: Any) -> tuple[bool, float]:
        """(is_daily_quota, retry_after_seconds) from a 429 error."""
        blob = json.dumps(getattr(err, "details", None) or {}, default=str) + " " + str(getattr(err, "message", "") or "")
        daily = bool(re.search(r"PerDay|per[ _-]?day|daily|quota_exceeded", blob, re.I))
        m = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', blob) or re.search(r"retry in (\d+(?:\.\d+)?)\s*s", blob, re.I)
        return daily, (float(m.group(1)) if m else 30.0)

    def _wait_while_busy(self, model: str, what: str, tries: int, why: str, err: Exception) -> None:
        """After a busy try: wait before trying the same model again, or give up on it for this request."""
        if tries > len(self.busy_waits):
            raise _Skip(f"{model}: still {why} after {tries} tries") from err
        wait = self.busy_waits[tries - 1]
        log.info("%s: %s is %s; trying it again in %.0fs (try %d of %d)",
                 what, model, why, wait, tries + 1, len(self.busy_waits) + 1)
        time.sleep(wait)

    # ── one model ─────────────────────────────────────────────────────────
    def _call_model(self, model: str, parts: list, config: Any, schema: dict, what: str) -> dict:
        from google.genai import errors

        minute_tries = 0
        busy_tries = 0
        while True:
            self._throttle(model)
            try:
                resp = self.client.models.generate_content(model=model, contents=parts, config=config)
            except errors.APIError as e:
                code = int(getattr(e, "code", 0) or 0)
                msg = str(getattr(e, "message", "") or e)[:300]
                if code == 429:
                    daily, delay = self._quota_info(e)
                    if daily:
                        with self._lock:
                            self.exhausted.add(model)
                        raise _Skip(f"{model}: free daily quota used up") from e
                    minute_tries += 1
                    if minute_tries > self.minute_retries:
                        with self._lock:
                            self.exhausted.add(model)
                        raise _Skip(f"{model}: still rate limited after {self.minute_retries} waits") from e
                    log.info("%s: %s rate limited, waiting %.0fs", what, model, delay)
                    time.sleep(min(delay + 1, 90))
                    continue
                if code == 404:
                    with self._lock:
                        self.exhausted.add(model)
                    raise _Skip(f"{model}: model not found (renamed or retired?)") from e
                if code in (401, 403):
                    raise LLMError(f"{what}: Gemini rejected the API key ({code}): {msg}") from e
                if code in (408, 500, 502, 503, 504):
                    busy_tries += 1
                    self._wait_while_busy(model, what, busy_tries, f"busy (HTTP {code})", e)
                    continue
                if code == 400:
                    raise _Skip(f"{model}: bad request: {msg}") from e
                raise _Skip(f"{model}: API error {code}: {msg}") from e
            except Exception as e:  # noqa: BLE001 - timeouts and network errors (httpx etc.): no answer
                busy_tries += 1
                self._wait_while_busy(model, what, busy_tries, f"not answering ({type(e).__name__})", e)
                continue
            break

        um = getattr(resp, "usage_metadata", None)
        if um is not None:
            self._add_usage(getattr(um, "prompt_token_count", 0),
                            (getattr(um, "candidates_token_count", 0) or 0) + (getattr(um, "thoughts_token_count", 0) or 0))
        fb = getattr(resp, "prompt_feedback", None)
        if fb is not None and getattr(fb, "block_reason", None):
            raise _Skip(f"{model}: prompt blocked ({_name(fb.block_reason)})")
        cands = getattr(resp, "candidates", None) or []
        if not cands:
            raise _Skip(f"{model}: no answer")
        reason = _name(getattr(cands[0], "finish_reason", None))
        if reason == "MAX_TOKENS":
            raise _Skip(f"{model}: reply truncated at max_output_tokens")
        if reason in self.DECLINED:
            raise _Skip(f"{model}: declined ({reason})")
        try:
            data = _parse_json(resp.text, what)
        except LLMError as e:
            raise _Skip(f"{model}: {e}") from e
        problems = schema_problems(data, schema)
        if problems:
            raise _Skip(f"{model}: reply did not match the schema: {problems[:3]}")
        return data

    # ── public ────────────────────────────────────────────────────────────
    def json_call(self, *, system: str, content: list[dict] | str, schema: dict, effort: str = "high",
                  max_tokens: int = 32000, what: str = "llm", role: str = "script") -> dict:
        parts = self._parts(content)
        config = self._config(system, schema, effort, self.role_timeout_ms.get(role))
        failures: list[str] = []
        for model in self.models.get(role) or self.models["script"]:
            if model in self.exhausted:
                continue
            try:
                data = self._call_model(model, parts, config, schema, what)
                if failures:
                    log.info("%s: answered by %s after: %s", what, model, "; ".join(failures))
                return data
            except _Skip as e:
                log.warning("%s: %s; trying the next model", what, e)
                failures.append(str(e))
        raise LLMError(f"{what}: no Gemini model could answer ({'; '.join(failures) or 'all free quotas used up today'})")


def _name(v: Any) -> str:
    return str(getattr(v, "name", None) or getattr(v, "value", None) or v or "").upper()


# ─────────────────────────────────────────────────────────────────────────────
# Claude (paid)
# ─────────────────────────────────────────────────────────────────────────────

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeLLM(LLM):
    provider = "claude"

    def __init__(self, cfg: dict):
        super().__init__()
        import anthropic

        self.anthropic = anthropic
        c = cfg["llm"].get("claude", {})
        # Credentials: ANTHROPIC_API_KEY (GitHub secret / .env) or a local `ant auth login` profile.
        self.client = anthropic.Anthropic(max_retries=4)
        self.model = c.get("model") or cfg["llm"].get("model") or "claude-opus-5-5"
        self.use_fallbacks = bool(c.get("fallbacks", cfg["llm"].get("fallbacks", True)))

    def json_call(self, *, system: str, content: list[dict] | str, schema: dict, effort: str = "high",
                  max_tokens: int = 32000, what: str = "claude", role: str = "script") -> dict:
        """One request whose reply is JSON constrained to `schema` (structured outputs)."""
        anthropic = self.anthropic
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
        if self.use_fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        try:
            with self.client.beta.messages.stream(**kwargs) as stream:
                msg = stream.get_final_message()
        except anthropic.BadRequestError as e:
            raise LLMError(f"{what}: bad request: {e.message}") from e
        except anthropic.AuthenticationError as e:
            raise LLMError(f"{what}: no valid Claude credentials (set ANTHROPIC_API_KEY)") from e
        except anthropic.RateLimitError as e:
            raise LLMError(f"{what}: rate limited after retries") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"{what}: API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError(f"{what}: network error: {e}") from e

        if msg.usage:
            self._add_usage(msg.usage.input_tokens, msg.usage.output_tokens)
        if msg.stop_reason == "refusal":
            detail = getattr(msg, "stop_details", None)
            raise LLMError(f"{what}: model declined ({getattr(detail, 'category', None)})")
        if msg.stop_reason == "max_tokens":
            raise LLMError(f"{what}: reply truncated at max_tokens")
        return _parse_json(next((b.text for b in msg.content if b.type == "text"), None), what)
