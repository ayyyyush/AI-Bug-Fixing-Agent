"""Live event bus.

Every layer of the pipeline calls `emit(...)` / `stage(...)`; the events land
in the current run's `RunChannel`, which the API streams to the browser over
Server-Sent Events and which is also saved into the run's JSON report (so any
past run can be replayed in the UI exactly as it happened).

Nothing here depends on the rest of the app. When no channel is active (unit
tests, plain CLI use) every call is a cheap no-op, so modules can emit
unconditionally.

Token usage is tracked per run here as well, which makes it thread-safe when
several runs are active at once.
"""

from __future__ import annotations

import contextlib
import contextvars
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

MAX_FIELD_CHARS = 24000  # cap any single string in an event payload


class RunCancelled(Exception):
    """Raised inside a run when the user pressed Cancel."""


def _clip(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= MAX_FIELD_CHARS else value[:MAX_FIELD_CHARS] + "\n...[truncated]"
    if isinstance(value, dict):
        return {str(k): _clip(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clip(v) for v in value]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)


class RunChannel:
    def __init__(self, run_id: str, meta: Optional[Dict[str, Any]] = None):
        self.run_id = run_id
        self.meta: Dict[str, Any] = dict(meta or {})
        self.events: List[Dict[str, Any]] = []
        self.cond = threading.Condition()
        self.t0 = time.time()
        self.done = False
        self.status = "queued"  # queued | running | success | failed | cancelled | error
        self.cancel_flag = threading.Event()
        self.usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0}
        self._call_seq = 0

    # -- emitting ---------------------------------------------------------
    def emit(self, type: str, stage: Optional[str] = None, message: str = "", level: str = "info", **data: Any) -> Dict[str, Any]:
        with self.cond:
            ev = {
                "seq": len(self.events) + 1,
                "t": round(time.time() - self.t0, 3),
                "type": type,
                "stage": stage,
                "level": level,
                "message": message,
                "data": _clip(data),
            }
            self.events.append(ev)
            self.cond.notify_all()
            return ev

    def next_call_id(self) -> str:
        with self.cond:
            self._call_seq += 1
            return f"c{self._call_seq}"

    def finish(self, status: str) -> None:
        with self.cond:
            self.status = status
            self.done = True
            self.cond.notify_all()

    # -- consuming (SSE) --------------------------------------------------
    def wait_for(self, after: int, timeout: float = 15.0) -> Tuple[List[Dict[str, Any]], bool]:
        """Block until there are events with seq > `after`, the run is done, or `timeout` passes."""
        with self.cond:
            if len(self.events) <= after and not self.done:
                self.cond.wait(timeout)
            new = list(self.events[after:])
            return new, (self.done and not new)

    def cancel(self) -> None:
        self.cancel_flag.set()
        self.emit("log", message="Cancel requested -- stopping at the next safe point.", level="warn")


_current: contextvars.ContextVar[Optional[RunChannel]] = contextvars.ContextVar("run_channel", default=None)
_fallback_usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0}


def current() -> Optional[RunChannel]:
    return _current.get()


@contextlib.contextmanager
def use_channel(channel: Optional[RunChannel]) -> Iterator[Optional[RunChannel]]:
    token = _current.set(channel)
    try:
        yield channel
    finally:
        _current.reset(token)


def emit(type: str, stage: Optional[str] = None, message: str = "", level: str = "info", **data: Any) -> None:
    ch = _current.get()
    if ch is not None:
        ch.emit(type, stage=stage, message=message, level=level, **data)


def log(message: str, level: str = "info", stage: Optional[str] = None, **data: Any) -> None:
    emit("log", stage=stage, message=message, level=level, **data)


def check_cancel() -> None:
    ch = _current.get()
    if ch is not None and ch.cancel_flag.is_set():
        raise RunCancelled()


# -- token accounting (per run, thread-safe) ---------------------------------
def add_usage(input_tokens: int, output_tokens: int) -> None:
    ch = _current.get()
    target = ch.usage if ch is not None else _fallback_usage
    lock = ch.cond if ch is not None else None
    if lock:
        with lock:
            target["input_tokens"] += input_tokens
            target["output_tokens"] += output_tokens
            target["calls"] += 1
    else:
        target["input_tokens"] += input_tokens
        target["output_tokens"] += output_tokens
        target["calls"] += 1


def get_usage() -> Dict[str, int]:
    ch = _current.get()
    return dict(ch.usage if ch is not None else _fallback_usage)


def reset_usage() -> None:
    ch = _current.get()
    target = ch.usage if ch is not None else _fallback_usage
    target.update({"input_tokens": 0, "output_tokens": 0, "calls": 0})


def tokens_used() -> int:
    u = get_usage()
    return u["input_tokens"] + u["output_tokens"]


_RESERVED = {"type", "stage", "message", "level"}


def _safe(data: Dict[str, Any]) -> Dict[str, Any]:
    """Payload keys must not collide with emit()'s own parameters."""
    return {(k + "_" if k in _RESERVED else k): v for k, v in data.items()}


class stage:
    """Context manager: emits stage.start / stage.end around a pipeline step.

        with events.stage("retrieve", "Hybrid retrieval", iteration=0) as st:
            ...
            st.summary = "6 chunks from 4 retrievers"
            st.data["chunks"] = [...]
    """

    def __init__(self, id: str, title: str, iteration: int = 0, **start_data: Any):
        self.id = id
        self.title = title
        self.iteration = iteration
        self.start_data = start_data
        self.summary = ""
        self.status: Optional[str] = None
        self.data: Dict[str, Any] = {}
        self._t = 0.0

    def __enter__(self) -> "stage":
        self._t = time.monotonic()
        emit("stage.start", stage=self.id, message=self.title, iteration=self.iteration, **_safe(self.start_data))
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        status = self.status
        if exc_type is not None:
            status = "cancelled" if issubclass(exc_type, RunCancelled) else "error"
            if not self.summary:
                self.summary = f"{exc_type.__name__}: {exc}"
        emit(
            "stage.end",
            stage=self.id,
            message=self.summary,
            level="error" if status == "error" else "info",
            iteration=self.iteration,
            outcome=status or "ok",
            duration=round(time.monotonic() - self._t, 3),
            **_safe(self.data),
        )
        return False
