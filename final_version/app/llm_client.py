"""LLM provider layer.

Providers: Gemini (with a model fallback list), Groq, and `mock` -- a scripted
offline provider (app/mock_llm.py) used by tests and for UI demos without
spending tokens.

What this layer adds over the first final_version:
  * streaming -- every token chunk is emitted as a `llm.chunk` event, so the
    browser can show the model "typing" the patch live;
  * every call emits llm.start (with the full prompt) and llm.end (tokens,
    latency, provider/model) -- nothing the model sees or says is hidden;
  * every fallback hop is logged (`gemini-3-flash-preview failed: 429 ... ->
    trying gemini-3.1-flash-lite`) instead of being silent;
  * token usage is tracked per run (events.add_usage), thread-safe;
  * the provider can be chosen per run (`auto | gemini | groq | mock`).

Runnable standalone:
    python -m app.llm_client "say hello in five words"
"""

import os
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

from dotenv import load_dotenv

from app import events

load_dotenv()

GEMINI_API_KEY = os.getenv("GeminiAPI")
GROQ_API_KEY = os.getenv("GroqAPI")

GEMINI_MODELS = ["gemini-3-flash-preview", "gemini-3.1-flash-lite"]
GROQ_MODEL = "llama-3.3-70b-versatile"
LLM_CALL_TIMEOUT_SECONDS = 90
GROQ_MAX_OUTPUT_TOKENS = 4096
VALID_MODES = ("auto", "gemini", "groq", "mock")

_gemini_client = None
_groq_client = None


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0


def configured_providers() -> dict:
    return {"gemini": bool(GEMINI_API_KEY), "groq": bool(GROQ_API_KEY), "mock": True}


def current_mode() -> str:
    ch = events.current()
    mode = (ch.meta.get("provider") if ch else None) or os.getenv("LLM_PROVIDER", "auto")
    mode = str(mode).lower()
    return mode if mode in VALID_MODES else "auto"


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _get_gemini_client():
    global _gemini_client
    if _gemini_client is None and GEMINI_API_KEY:
        from google import genai
        from google.genai import types

        _gemini_client = genai.Client(
            api_key=GEMINI_API_KEY,
            http_options=types.HttpOptions(timeout=LLM_CALL_TIMEOUT_SECONDS * 1000),
        )
    return _gemini_client


def _get_groq_client():
    global _groq_client
    if _groq_client is None and GROQ_API_KEY:
        from groq import Groq

        _groq_client = Groq(api_key=GROQ_API_KEY, timeout=LLM_CALL_TIMEOUT_SECONDS)
    return _groq_client


class _Streamer:
    """Collects chunks and emits them to the UI in small batches (not one event per token)."""

    def __init__(self, call_id: str, purpose: str):
        self.call_id = call_id
        self.purpose = purpose
        self.parts: List[str] = []
        self._pending: List[str] = []
        self._last = time.monotonic()
        self.emitted = False

    def add(self, text: Optional[str]) -> None:
        if not text:
            return
        self.parts.append(text)
        self._pending.append(text)
        if sum(len(p) for p in self._pending) >= 48 or time.monotonic() - self._last > 0.12:
            self.flush()
        events.check_cancel()

    def flush(self) -> None:
        if self._pending:
            events.emit("llm.chunk", message="", call_id=self.call_id, purpose=self.purpose, text="".join(self._pending))
            self._pending = []
            self.emitted = True
        self._last = time.monotonic()

    @property
    def text(self) -> str:
        return "".join(self.parts)


def _call_gemini(prompt: str, st: _Streamer, on_hop: Callable[[str], None]) -> LLMResult:
    client = _get_gemini_client()
    if client is None:
        raise RuntimeError("Gemini not configured: set GeminiAPI in .env")

    last_error: Exception = RuntimeError("no models attempted")
    for i, model in enumerate(GEMINI_MODELS):
        try:
            usage = None
            for chunk in client.models.generate_content_stream(model=model, contents=prompt):
                st.add(getattr(chunk, "text", None))
                usage = getattr(chunk, "usage_metadata", None) or usage
            st.flush()
            text = st.text
            if not text.strip():
                raise RuntimeError("empty response")
            return LLMResult(
                text=text,
                provider="gemini",
                model=model,
                input_tokens=getattr(usage, "prompt_token_count", 0) or estimate_tokens(prompt),
                output_tokens=getattr(usage, "candidates_token_count", 0) or estimate_tokens(text),
            )
        except events.RunCancelled:
            raise
        except Exception as e:
            last_error = e
            nxt = GEMINI_MODELS[i + 1] if i + 1 < len(GEMINI_MODELS) else "next provider"
            on_hop(f"{model} failed: {str(e)[:160]} -> trying {nxt}")
            if st.emitted:
                events.emit("llm.reset", call_id=st.call_id)
            st.parts.clear()
            st._pending.clear()
            st.emitted = False
    raise RuntimeError(f"all gemini models failed: {last_error}")


def _call_groq(prompt: str, st: _Streamer, on_hop: Callable[[str], None]) -> LLMResult:
    client = _get_groq_client()
    if client is None:
        raise RuntimeError("Groq not configured: set GroqAPI in .env")

    usage = None
    stream = client.chat.completions.create(
        model=GROQ_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=GROQ_MAX_OUTPUT_TOKENS,
        stream=True,
    )
    for chunk in stream:
        try:
            st.add(chunk.choices[0].delta.content)
        except (IndexError, AttributeError):
            pass
        usage = getattr(getattr(chunk, "x_groq", None), "usage", None) or usage
    st.flush()
    text = st.text
    if not text.strip():
        raise RuntimeError("empty response")
    return LLMResult(
        text=text,
        provider="groq",
        model=GROQ_MODEL,
        input_tokens=getattr(usage, "prompt_tokens", 0) or estimate_tokens(prompt),
        output_tokens=getattr(usage, "completion_tokens", 0) or estimate_tokens(text),
    )


def _call_mock(prompt: str, st: _Streamer, on_hop: Callable[[str], None]) -> LLMResult:
    from app import mock_llm

    text = mock_llm.complete(prompt)
    step = 24
    for i in range(0, len(text), step):
        st.add(text[i : i + step])
        time.sleep(0.004)
    st.flush()
    return LLMResult(
        text=text,
        provider="mock",
        model="scripted",
        input_tokens=estimate_tokens(prompt),
        output_tokens=estimate_tokens(text),
    )


_PROVIDERS = {"gemini": _call_gemini, "groq": _call_groq, "mock": _call_mock}


def call_llm(prompt: str, purpose: str = "llm") -> LLMResult:
    """Call the configured provider chain, streaming + emitting events as it goes."""
    events.check_cancel()
    mode = current_mode()
    order = [mode] if mode in _PROVIDERS else ["gemini", "groq"]

    ch = events.current()
    call_id = ch.next_call_id() if ch else "c0"
    events.emit(
        "llm.start",
        message=purpose,
        call_id=call_id,
        purpose=purpose,
        mode=mode,
        prompt_chars=len(prompt),
        est_input_tokens=estimate_tokens(prompt),
        prompt=prompt,
    )

    def on_hop(msg: str) -> None:
        events.log(msg, level="warn", call_id=call_id)

    errors: List[str] = []
    t0 = time.monotonic()
    for name in order:
        st = _Streamer(call_id, purpose)
        try:
            result = _PROVIDERS[name](prompt, st, on_hop)
        except events.RunCancelled:
            raise
        except Exception as e:
            errors.append(f"{name}: {e}")
            on_hop(f"provider {name} failed: {str(e)[:200]}")
            if st.emitted:
                events.emit("llm.reset", call_id=call_id)
            continue
        events.add_usage(result.input_tokens, result.output_tokens)
        events.emit(
            "llm.end",
            message=purpose,
            call_id=call_id,
            purpose=purpose,
            provider=result.provider,
            model=result.model,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            seconds=round(time.monotonic() - t0, 2),
            text=result.text,
            usage=events.get_usage(),
        )
        return result

    events.emit("llm.end", message=purpose, level="error", call_id=call_id, purpose=purpose, failed=True, errors=errors)
    raise RuntimeError("All LLM providers failed: " + " | ".join(errors))


if __name__ == "__main__":
    import sys

    prompt = sys.argv[1] if len(sys.argv) > 1 else "Say hello in exactly five words."
    result = call_llm(prompt, purpose="cli")
    print(f"[{result.provider}/{result.model}] {result.text}")
    print(f"tokens: in={result.input_tokens} out={result.output_tokens}")
