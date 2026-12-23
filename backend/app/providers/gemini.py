"""Provider gateway: every LLM / embedding / vision call goes through here.

Responsibilities: shared RPM/TPM limiting, bounded retries honouring Retry-After, model fallback chain
(Gemini models -> Groq), circuit breaker, and per-call usage accounting in `usage_events`."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import time
from contextvars import ContextVar
from typing import Any

import httpx

from app.cache.redis_client import cache
from app.core.config import get_settings
from app.core.errors import PermanentError, RateLimited, TransientError
from app.database.db import execute, get_conn
from app.providers.ratelimit import CircuitBreaker, SlidingWindowLimiter

logger = logging.getLogger(__name__)

THINKING_HEADROOM = 4096  # output tokens reserved for a Gemini model's hidden thinking, on top of the answer itself

usage_ctx: ContextVar[dict] = ContextVar("usage_ctx", default={})


def set_usage_context(**kw) -> None:
    usage_ctx.set({**usage_ctx.get(), **kw})


def _est_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 3.6))


def _parse_retry_after(msg: str) -> float | None:
    m = re.search(r"retry(?:Delay)?\W{1,6}(\d+(?:\.\d+)?)\s*s", msg, re.I) or re.search(r"retry in (\d+(?:\.\d+)?)", msg, re.I)
    return float(m.group(1)) if m else None


class Gateway:
    def __init__(self):
        self.s = get_settings()
        self._client = None
        self._lock = threading.Lock()
        self.gem_limiter = SlidingWindowLimiter("gemini", self.s.gemini_rpm_limit, self.s.gemini_tpm_limit)
        self.groq_limiter = SlidingWindowLimiter("groq", self.s.groq_rpm_limit)
        self.gem_breaker = CircuitBreaker("gemini")
        self.groq_breaker = CircuitBreaker("groq")

    # ---------- plumbing ----------
    @property
    def client(self):
        with self._lock:
            if self._client is None:
                from google import genai

                if not self.s.gemini_api_key:
                    raise PermanentError("GEMINI_API_KEY is not configured", code="no_api_key")
                from google.genai import types

                # without a client timeout an overloaded model can hold a request (and a worker) for minutes
                self._client = genai.Client(api_key=self.s.gemini_api_key,
                                            http_options=types.HttpOptions(api_version="v1beta",  # preview models exist only on v1beta
                                                                               timeout=int(self.s.llm_timeout_s * 1000)))
            return self._client

    def _record(self, purpose: str, provider: str, model: str, tin: int, tout: int, ms: int, status: str = "ok", error: str | None = None):
        ctx = usage_ctx.get()
        try:
            with get_conn() as conn:
                execute(
                    conn,
                    """INSERT INTO usage_events (tenant_id, job_id, session_id, version_id, provider, model, tokens_in, tokens_out,
                                                latency_ms, purpose, status, error, trace_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (ctx.get("tenant_id"), ctx.get("job_id"), ctx.get("session_id"), ctx.get("version_id"), provider, model,
                     tin, tout, ms, purpose, status, (error or "")[:500] or None, ctx.get("trace_id")),
                )
        except Exception as e:  # accounting must never break a call
            logger.warning("usage record failed: %s", e)

    @staticmethod
    def _classify(e: Exception) -> TransientError | PermanentError:
        code = getattr(e, "code", None)
        msg = str(e)
        if code in (429, 503, 500, 502, 504) or "RESOURCE_EXHAUSTED" in msg or "UNAVAILABLE" in msg or "timed out" in msg.lower():
            if code == 429 or "RESOURCE_EXHAUSTED" in msg:
                if "PerDay" in msg:  # the quota id sits deep in the message: a daily cap is not worth retrying for an hour
                    return RateLimited(msg[:280] + " [daily quota]", max(_parse_retry_after(msg) or 0, 3600))
                return RateLimited(msg[:300], _parse_retry_after(msg))
            return TransientError(msg[:300], _parse_retry_after(msg))
        if isinstance(e, (httpx.TimeoutException, httpx.NetworkError, ConnectionError, TimeoutError)):
            return TransientError(str(e)[:300])
        return PermanentError(msg[:300], code=str(code or "provider_error"))

    # ---------- generation ----------
    def generate_json(self, system: str, prompt: str, purpose: str, schema_hint: str = "", max_tokens: int = 4096, temperature: float = 0.0,
                      list_key: str | None = None) -> dict:
        """Always returns a dict. Models sometimes answer with a bare JSON list; `list_key` names where such a list belongs."""
        text = self.generate_text(system, prompt, purpose, json_mode=True, max_tokens=max_tokens, temperature=temperature)
        res = parse_json_loose(text)
        if isinstance(res, list):
            if list_key:
                return {list_key: res}
            first = res[0] if res and isinstance(res[0], dict) else {}
            return first
        return res if isinstance(res, dict) else {}

    def generate_text(self, system: str, prompt: str, purpose: str, json_mode: bool = False, max_tokens: int = 4096, temperature: float = 0.0,
                      parts: list | None = None) -> str:
        """Gemini (primary model, then fallback models) -> Groq. If every provider is only *temporarily* unavailable
        (503 'high demand', short 429 windows) wait for the shortest advertised delay and go round again, a few times."""
        waited = 0.0
        for round_no in range(self.s.llm_retry_rounds + 1):
            try:
                return self._generate_once(system, prompt, purpose, json_mode, max_tokens, temperature, parts)
            except TransientError as e:
                if round_no >= self.s.llm_retry_rounds or (e.retry_after or 0) > self.s.llm_retry_max_wait_s:
                    raise  # out of rounds, or the provider asked for a wait too long to sit through here
                delay = min(float(e.retry_after or 0) or 4.0 * (round_no + 1), self.s.llm_retry_max_wait_s)
                if waited + delay > self.s.llm_retry_max_wait_s * 2:
                    raise
                logger.warning("all LLM providers busy (%s); waiting %.0fs then retrying (round %d)", str(e)[:120], delay, round_no + 1)
                time.sleep(delay)
                waited += delay
        raise TransientError("LLM providers unavailable")  # pragma: no cover

    # ---------- routing ----------
    @staticmethod
    def _split(csv: str) -> list[str]:
        return [m.strip() for m in (csv or "").split(",") if m.strip()]

    def candidates(self, vision: bool = False) -> list[tuple[str, str]]:
        """Every (provider, model) the router may use, in preference order. Free-tier limits are per model, so a chain of
        models multiplies the capacity that one model has. Groq is text-only."""
        s = self.s
        out: list[tuple[str, str]] = []
        if s.gemini_api_key:
            for m in [s.gemini_model, *self._split(s.gemini_model_fallbacks)]:
                if ("gemini", m) not in out:
                    out.append(("gemini", m))
        if s.groq_api_key and not vision:
            for m in [s.groq_model, *self._split(getattr(s, "groq_model_fallbacks", ""))]:
                if ("groq", m) not in out:
                    out.append(("groq", m))
        return out

    @staticmethod
    def _cool_key(provider: str, model: str) -> str:
        return f"llm:cool:{provider}:{model}"

    def cooldown_left(self, provider: str, model: str) -> float:
        try:
            ttl = cache().pttl(self._cool_key(provider, model))
            return max(0.0, ttl / 1000.0) if ttl and ttl > 0 else 0.0
        except Exception:
            return 0.0

    def _cool(self, provider: str, model: str, seconds: float, reason: str) -> None:
        """Shared across API and workers (Redis), so one process learning that a model is out spares the others the call."""
        seconds = max(1, int(math.ceil(seconds)))
        try:
            cache().setex(self._cool_key(provider, model), seconds, reason[:200])
        except Exception:
            pass
        logger.warning("llm model cooling down: %s/%s for %ss (%s)", provider, model, seconds, reason[:120])

    @staticmethod
    def _cooldown_for(e: Exception) -> tuple[float, str]:
        """How long a failed model should be left alone, from what the provider said."""
        msg = str(e)
        if isinstance(e, PermanentError):  # model withdrawn / unknown to this key
            return 24 * 3600, "model not available"
        if isinstance(e, RateLimited):
            if "daily quota" in msg or "PerDay" in msg or "per day" in msg.lower() or "(RPD)" in msg:
                return max(e.retry_after or 0, 3600), "daily quota exhausted"
            return max(e.retry_after or 0, 10), "rate limited"
        return max(getattr(e, "retry_after", None) or 0, 15), "overloaded or timed out"

    def _generate_once(self, system, prompt, purpose, json_mode, max_tokens, temperature, parts) -> str:
        cands = self.candidates(vision=parts is not None)
        if not cands:
            raise PermanentError("no LLM provider available (set GEMINI_API_KEY and/or GROQ_API_KEY)", code="no_provider")
        last: Exception | None = None
        tried = 0
        for provider, model in cands:
            if self.cooldown_left(provider, model):
                continue
            tried += 1
            try:
                if provider == "gemini":
                    text = self._gemini_generate(model, system, prompt, purpose, json_mode, max_tokens, temperature, parts)
                else:
                    text = self._groq_generate(system, prompt, purpose, json_mode, max_tokens, temperature, model=model)
                if json_mode:
                    parse_json_loose(text)  # cut-off or malformed JSON is this model's failure: let the next one try
                return text
            except PermanentError as e:
                if e.code == "too_large":  # this request exceeds this model's per-request budget: the next model may take it
                    last = TransientError(str(e), code="too_large")
                    continue
                if str(e.code) in ("404", "NOT_FOUND", "groq_404") or "NOT_FOUND" in str(e) or "no longer available" in str(e):
                    self._cool(provider, model, *self._cooldown_for(e))
                    last = e
                    continue
                raise
            except TransientError as e:
                if e.code == "bad_json":  # the model is up, it just answered badly: no cooldown
                    logger.warning("llm returned invalid JSON: %s/%s (%s), trying the next model", provider, model, purpose)
                    last = e
                    continue
                # 429 / 503 / timeout on one model says nothing about another model's capacity
                self._cool(provider, model, *self._cooldown_for(e))
                last = e
                continue
        # nothing answered: report when the soonest model is expected back, so callers can wait or defer honestly
        waits = [w for w in (self.cooldown_left(p, m) for p, m in cands) if w > 0]
        detail = f"{len(cands)} models busy or cooling down, {tried} tried now" + (f"; last error: {str(last)[:160]}" if last else "")
        raise RateLimited(f"AI providers temporarily unavailable ({detail})", retry_after=min(waits) if waits else 10)

    # calls made while a user waits for an answer; ingestion calls keep the longer llm_timeout_s
    QUERY_PURPOSES = frozenset({"analyze", "rerank", "generate", "verify"})

    def _timeout_s(self, purpose: str) -> float:
        return self.s.llm_query_timeout_s if purpose in self.QUERY_PURPOSES else self.s.llm_timeout_s

    def _gemini_generate(self, model, system, prompt, purpose, json_mode, max_tokens, temperature, parts) -> str:
        from google.genai import types

        est = _est_tokens(system + prompt) + max_tokens // 2
        self.gem_limiter.acquire(est)
        cfg: dict[str, Any] = dict(system_instruction=system or None, temperature=temperature,
                                   # Gemini counts hidden thinking against this limit, which cut JSON answers off half-way
                                   max_output_tokens=max_tokens + THINKING_HEADROOM)
        if json_mode:
            cfg["response_mime_type"] = "application/json"
        if purpose in self.QUERY_PURPOSES:
            cfg["http_options"] = types.HttpOptions(api_version="v1beta", timeout=int(self._timeout_s(purpose) * 1000))
        if self.s.gemini_thinking_budget is not None:
            cfg["thinking_config"] = types.ThinkingConfig(thinking_budget=self.s.gemini_thinking_budget)
        elif purpose in self.QUERY_PURPOSES and model.startswith("gemini-3"):  # older models reject thinking_level
            cfg["thinking_config"] = types.ThinkingConfig(thinking_level="low")
        contents = parts if parts is not None else prompt
        t0 = time.time()
        try:
            r = self.client.models.generate_content(model=model, contents=contents, config=types.GenerateContentConfig(**cfg))
        except Exception as e:
            err = self._classify(e)
            self._record(purpose, "gemini", model, est, 0, int((time.time() - t0) * 1000), "error", str(e))
            raise err
        um = getattr(r, "usage_metadata", None)
        tin = getattr(um, "prompt_token_count", None) or est
        tout = getattr(um, "candidates_token_count", None) or 0
        self._record(purpose, "gemini", model, tin, tout, int((time.time() - t0) * 1000))
        self.gem_breaker.success()
        text = r.text or ""
        if not text.strip():
            raise TransientError("empty response from model", code="empty_response")
        return text

    def _groq_generate(self, system, prompt, purpose, json_mode, max_tokens, temperature, model: str | None = None) -> str:
        s = self.s
        model = model or s.groq_model
        est = _est_tokens(system + prompt)
        self.groq_limiter.acquire(est)
        body: dict[str, Any] = {
            "model": model,
            "messages": ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if "qwen" in model.lower():
            body["reasoning_format"] = "hidden"  # keep <think> traces out of the answer
        t0 = time.time()
        try:
            r = httpx.post("https://api.groq.com/openai/v1/chat/completions", json=body, timeout=self._timeout_s(purpose),
                           headers={"Authorization": f"Bearer {s.groq_api_key}"})
        except Exception as e:
            self._record(purpose, "groq", model, est, 0, int((time.time() - t0) * 1000), "error", str(e))
            raise self._classify(e)
        ms = int((time.time() - t0) * 1000)
        if r.status_code >= 400:
            msg = r.text[:300]
            self._record(purpose, "groq", model, est, 0, ms, "error", msg)
            ra = r.headers.get("retry-after")
            if r.status_code == 413 or "Request too large" in msg:
                raise PermanentError(msg, code="too_large")
            if r.status_code == 400 and json_mode and ("json_validate_failed" in msg or "Failed to generate JSON" in msg or "Failed to validate JSON" in msg):
                # Groq's strict JSON mode rejected the model's output; the prompt itself asks for JSON, so ask again
                # without the server-side check and parse leniently.
                return self._groq_generate(system, prompt, purpose, False, max_tokens, temperature, model=model)
            if r.status_code in (429, 500, 502, 503, 504):
                raise (RateLimited if r.status_code == 429 else TransientError)(msg, float(ra) if ra else None)
            raise PermanentError(msg, code=f"groq_{r.status_code}")
        data = r.json()
        u = data.get("usage", {})
        self._record(purpose, "groq", model, u.get("prompt_tokens", est), u.get("completion_tokens", 0), ms)
        text = data["choices"][0]["message"].get("content") or ""
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
        if not text:
            raise TransientError("empty response from model", code="empty_response")
        return text

    # ---------- vision ----------
    def _image_part(self, png: bytes):
        from google.genai import types

        return types.Part.from_bytes(data=png, mime_type="image/png")

    def describe_image(self, png: bytes, hint: str = "") -> str:
        prompt = (
            "Describe this figure from a corporate report for search and question answering. State what kind of figure it is, "
            "its title/axes/legend, and list the key data points or trends with the exact numbers visible. "
            "Do not guess values that are not visible. " + (f"Nearby caption: {hint}" if hint else "")
        )
        return self.generate_text("You are a precise document analyst.", prompt, "figure_description", max_tokens=700,
                                  parts=[self._image_part(png), prompt])

    def ocr_image(self, png: bytes, tables_as_markdown: bool = False) -> str:
        prompt = "Transcribe all text in this page image exactly as written, preserving line breaks. Output only the text."
        if tables_as_markdown:
            prompt += (" Write every table as a Markdown table (one row per line, a header row, empty cells left empty) so"
                       " that each value stays next to its row and column labels. Copy numbers, names and punctuation exactly;"
                       " write [illegible] for anything you cannot read instead of guessing.")
        return self.generate_text("", prompt, "ocr_fallback", max_tokens=8192, parts=[self._image_part(png), prompt])

    # ---------- embeddings ----------
    def embed(self, texts: list[str], task: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
        s = self.s
        if not texts:
            return []
        if s.embedding_provider == "hash":
            return [hash_embedding(t, s.embedding_dim) for t in texts]
        if s.embedding_provider == "minilm":
            from app.providers import local_embed

            t0 = time.time()
            vecs = local_embed.embed(texts, s.embedding_model)
            self._record("embedding", "local", s.embedding_model, sum(_est_tokens(t) for t in texts), 0, int((time.time() - t0) * 1000))
            return vecs
        from google.genai import types

        out: list[list[float]] = []
        for i in range(0, len(texts), 64):
            batch = texts[i : i + 64]
            est = sum(_est_tokens(t) for t in batch)
            self.gem_limiter.acquire(est)
            t0 = time.time()
            try:
                r = self.client.models.embed_content(
                    model=s.embedding_model, contents=batch,
                    config=types.EmbedContentConfig(task_type=task, output_dimensionality=s.embedding_dim),
                )
            except Exception as e:
                self._record("embedding", "gemini", s.embedding_model, est, 0, int((time.time() - t0) * 1000), "error", str(e))
                raise self._classify(e)
            self._record("embedding", "gemini", s.embedding_model, est, 0, int((time.time() - t0) * 1000))
            for emb in r.embeddings:
                v = list(emb.values)
                n = math.sqrt(sum(x * x for x in v)) or 1.0
                out.append([x / n for x in v])
        return out


def hash_embedding(text: str, dim: int) -> list[float]:
    """Deterministic bag-of-words vector. Offline dev/test only (EMBEDDING_PROVIDER=hash)."""
    v = [0.0] * dim
    for tok in re.findall(r"[a-z0-9]+", text.lower()):
        h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
        v[h % dim] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def parse_json_loose(text: str) -> dict:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.I)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    raise TransientError("model returned invalid JSON", code="bad_json")


_gateway: Gateway | None = None
_gw_lock = threading.Lock()


def get_gateway() -> Gateway:
    global _gateway
    with _gw_lock:
        if _gateway is None:
            _gateway = Gateway()
        return _gateway
