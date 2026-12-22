"""Run manager: starts pipeline runs in background threads and keeps their live
event channels so the API can stream them (SSE) while they execute.

A small semaphore caps concurrent runs (free-tier LLM quotas, CPU, the
embedding model); extra runs wait in "queued". Finished runs are served from
the JSON reports on disk, which contain the full event log, so any past run can
be replayed in the UI exactly as it happened.
"""

import json
import os
import threading
import uuid
from typing import Any, Dict, List, Optional

from app import events, guardrails, scenarios
from app.orchestrator import REPORTS_DIR, resolve_issue

MAX_CONCURRENT_RUNS = int(os.getenv("MAX_CONCURRENT_RUNS", "2"))
_slots = threading.BoundedSemaphore(MAX_CONCURRENT_RUNS)
_channels: Dict[str, events.RunChannel] = {}
_lock = threading.Lock()


def _worker(ch: events.RunChannel, params: Dict[str, Any]) -> None:
    with events.use_channel(ch):
        events.emit("run.queued", message="Waiting for a free run slot...", run_id=ch.run_id)
    with _slots:
        resolve_issue(
            params["repo_path"], params["issue_text"], max_iterations=params["max_iterations"], mode=params["mode"],
            targets=params["targets"], max_tokens=params["max_tokens"], run_id=ch.run_id, channel=ch,
            scenario_id=params.get("scenario_id"), provider=params.get("provider"),
        )


def start_run(
    *,
    issue_text: str,
    scenario_id: Optional[str] = None,
    repo_path: Optional[str] = None,
    fixture: Optional[str] = None,
    max_iterations: int = 3,
    mode: str = "workspace",
    targets: Optional[List[str]] = None,
    max_tokens: int = guardrails.DEFAULT_TOKEN_BUDGET,
    provider: Optional[str] = None,
) -> str:
    if scenario_id:
        sc = scenarios.get_scenario(scenario_id)
        if sc is None:
            raise ValueError(f"unknown scenario '{scenario_id}'")
        fixture = fixture or sc["fixture"]
        issue_text = issue_text or sc["issue_text"]
    if fixture:
        repo_path = scenarios.fixture_path(fixture)
    if not repo_path or not os.path.isdir(repo_path):
        raise ValueError(f"repo_path '{repo_path}' does not exist")
    if not issue_text.strip():
        raise ValueError("issue_text is empty")
    if mode not in ("workspace", "in_place"):
        raise ValueError("mode must be 'workspace' or 'in_place'")
    if fixture and mode == "in_place":
        mode = "workspace"  # fixtures are never modified in place

    run_id = uuid.uuid4().hex[:12]
    ch = events.RunChannel(run_id, meta={"provider": provider} if provider else {})
    with _lock:
        _channels[run_id] = ch
        for old in [k for k, v in _channels.items() if v.done and k != run_id][:-30]:
            _channels.pop(old, None)
    params = dict(
        repo_path=repo_path, issue_text=issue_text, max_iterations=max_iterations, mode=mode, targets=targets or [],
        max_tokens=max_tokens, scenario_id=scenario_id, provider=provider,
    )
    threading.Thread(target=_worker, args=(ch, params), daemon=True, name=f"run-{run_id}").start()
    return run_id


def get_channel(run_id: str) -> Optional[events.RunChannel]:
    with _lock:
        return _channels.get(run_id)


def load_report(run_id: str) -> Optional[Dict[str, Any]]:
    path = os.path.join(REPORTS_DIR, f"{run_id}.json")
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def cancel_run(run_id: str) -> bool:
    ch = get_channel(run_id)
    if ch is None or ch.done:
        return False
    ch.cancel()
    return True


def list_runs(limit: int = 40) -> List[Dict[str, Any]]:
    rows: Dict[str, Dict[str, Any]] = {}
    if os.path.isdir(REPORTS_DIR):
        files = sorted(
            (os.path.join(REPORTS_DIR, f) for f in os.listdir(REPORTS_DIR) if f.endswith(".json")),
            key=os.path.getmtime, reverse=True,
        )[:limit]
        for p in files:
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                rows[d["run_id"]] = {
                    "run_id": d["run_id"], "status": d.get("status"), "verdict": d.get("verdict", d.get("status")),
                    "issue_text": d.get("issue_text", "")[:140], "iterations": d.get("iterations"),
                    "elapsed": d.get("elapsed_seconds"), "tokens": d.get("token_usage", {}), "scenario_id": d.get("scenario_id"),
                    "repo": os.path.basename(d.get("source_repo") or d.get("repo_path") or ""), "mtime": os.path.getmtime(p),
                    "has_events": bool(d.get("events")),
                }
            except (OSError, ValueError, KeyError):
                continue
    with _lock:
        for rid, ch in _channels.items():
            if rid not in rows or not ch.done:
                first = next((e for e in ch.events if e["type"] == "run.start"), None)
                rows[rid] = {
                    "run_id": rid, "status": ch.status, "verdict": ch.status, "live": not ch.done,
                    "issue_text": (first["data"].get("issue_text", "") if first else "")[:140], "iterations": None,
                    "elapsed": round(__import__("time").time() - ch.t0, 1), "tokens": dict(ch.usage),
                    "scenario_id": first["data"].get("scenario_id") if first else None,
                    "repo": first["data"].get("repo") if first else "", "mtime": ch.t0, "has_events": True,
                }
    return sorted(rows.values(), key=lambda r: r.get("mtime", 0), reverse=True)[:limit]
