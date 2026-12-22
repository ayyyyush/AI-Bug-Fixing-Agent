"""FastAPI backend + the live UI.

    uvicorn app.main:app --reload        then open http://127.0.0.1:8000/

The browser UI (web/) is served by this same app and talks only to these
endpoints -- there is no separate frontend server:

    GET  /                          the UI
    GET  /api/health                providers, sandbox mode, embedder
    GET  /api/scenarios             the catalog (fixtures + bugs)
    GET  /api/fixtures/{name}/files list a fixture's files;  /api/fixtures/{name}/file?path=...
    POST /api/runs                  start a run -> {run_id}   (returns immediately)
    GET  /api/runs                  run history (live + saved)
    GET  /api/runs/{id}             snapshot: events so far / full saved report
    GET  /api/runs/{id}/stream      Server-Sent Events: every stage, LLM token, patch, test
    POST /api/runs/{id}/cancel      stop a running run

Legacy synchronous endpoints are kept: POST /resolve-issue, GET /report/{run_id}.
"""

import dataclasses
import json
import os
import re
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import runs, sandbox, scenarios
from app.llm_client import configured_providers
from app.orchestrator import REPORTS_DIR, resolve_issue

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
RUN_ID_RE = re.compile(r"^[0-9a-f]{6,32}$")

app = FastAPI(
    title="Adaptive Repo-Aware AI Agent -- live pipeline",
    description="Execution-grounded bug repair with a transparent, streamed pipeline. UI at /.",
    version="3.0.0",
)


@app.on_event("startup")
def _warm_up():
    """Load the embedding model in the background so the first run doesn't pay for it."""
    import threading

    from app.retrieval import semantic

    threading.Thread(target=semantic.get_embedder, daemon=True, name="embedder-warmup").start()


class StartRunRequest(BaseModel):
    scenario_id: Optional[str] = None
    fixture: Optional[str] = Field(None, description="Fixture name from /api/scenarios (custom issue on a fixture)")
    repo_path: Optional[str] = Field(None, description="Path of your own repository")
    issue_text: str = ""
    max_iterations: int = Field(3, ge=1, le=4)
    max_tokens: int = Field(40000, ge=4000, le=200000)
    mode: str = Field("workspace", description="workspace (copy, default) | in_place (apply the fix to repo_path)")
    targets: List[str] = Field(default_factory=list, description="Optional: failing test ids/names the issue is about")
    provider: Optional[str] = Field(None, description="auto | gemini | groq | mock")


def _check_run_id(run_id: str) -> None:
    if not RUN_ID_RE.match(run_id):
        raise HTTPException(status_code=400, detail="invalid run id")


@app.get("/api/health")
def health():
    from app.retrieval import semantic

    return {
        "providers": configured_providers(),
        "sandbox_mode": sandbox.sandbox_mode(),
        "docker_available": sandbox.docker_available(),
        "embedder": semantic.embedder_name(),
        "planner_mode": os.getenv("PLANNER_MODE", "auto"),
        "max_concurrent_runs": runs.MAX_CONCURRENT_RUNS,
    }


@app.get("/api/scenarios")
def get_scenarios():
    return scenarios.public_catalog()


@app.get("/api/fixtures/{name}/files")
def fixture_files(name: str):
    try:
        return {"files": scenarios.list_fixture_files(name)}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="unknown fixture")


@app.get("/api/fixtures/{name}/file")
def fixture_file(name: str, path: str = Query(...)):
    try:
        root = os.path.abspath(scenarios.fixture_path(name))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="unknown fixture")
    target = os.path.abspath(os.path.join(root, path))
    if os.path.commonpath([root, target]) != root or not os.path.isfile(target) or not target.endswith((".py", ".md")):
        raise HTTPException(status_code=404, detail="no such file")
    with open(target, "r", encoding="utf-8") as f:
        return {"path": path, "content": f.read()}


@app.post("/api/runs")
def start_run(req: StartRunRequest):
    try:
        run_id = runs.start_run(
            issue_text=req.issue_text, scenario_id=req.scenario_id, repo_path=req.repo_path, fixture=req.fixture,
            max_iterations=req.max_iterations, mode=req.mode, targets=req.targets, max_tokens=req.max_tokens,
            provider=req.provider,
        )
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"run_id": run_id}


@app.get("/api/runs")
def list_runs():
    return {"runs": runs.list_runs()}


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    _check_run_id(run_id)
    ch = runs.get_channel(run_id)
    if ch is not None and not ch.done:
        return {"run_id": run_id, "status": ch.status, "live": True, "events": list(ch.events)}
    report = runs.load_report(run_id)
    if report is None:
        raise HTTPException(status_code=404, detail="no such run")
    return report


@app.get("/api/runs/{run_id}/stream")
def stream_run(run_id: str, after: int = 0):
    _check_run_id(run_id)
    ch = runs.get_channel(run_id)

    def sse_from_events(evs, start):
        for ev in evs:
            yield f"id: {ev['seq']}\ndata: {json.dumps(ev)}\n\n"

    if ch is None:  # finished earlier / server restarted: replay from the saved report
        report = runs.load_report(run_id)
        if report is None:
            raise HTTPException(status_code=404, detail="no such run")
        evs = [e for e in report.get("events", []) if e["seq"] > after]
        return StreamingResponse(
            sse_from_events(evs, after), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    def gen():
        seen = after
        while True:
            new, finished = ch.wait_for(seen, timeout=15.0)
            if not new and not finished:
                yield ": keep-alive\n\n"
            for ev in new:
                yield f"id: {ev['seq']}\ndata: {json.dumps(ev)}\n\n"
            seen += len(new)
            if finished:
                yield "event: end\ndata: {}\n\n"
                return

    return StreamingResponse(
        gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@app.post("/api/runs/{run_id}/cancel")
def cancel(run_id: str):
    _check_run_id(run_id)
    return {"cancelled": runs.cancel_run(run_id)}


# ---- legacy synchronous endpoints -------------------------------------------------


class ResolveIssueRequest(BaseModel):
    repo_path: str
    issue_text: str
    max_iterations: int = 3


@app.post("/resolve-issue")
def resolve_issue_endpoint(req: ResolveIssueRequest):
    if not os.path.isdir(req.repo_path):
        raise HTTPException(status_code=400, detail=f"repo_path '{req.repo_path}' does not exist")
    report = resolve_issue(req.repo_path, req.issue_text, max_iterations=req.max_iterations, mode="workspace")
    return dataclasses.asdict(report)


@app.get("/report/{run_id}")
def get_report(run_id: str):
    _check_run_id(run_id)
    report = runs.load_report(run_id)
    if report is None:
        raise HTTPException(status_code=404, detail=f"No report found for run_id '{run_id}'")
    return report


# ---- UI ---------------------------------------------------------------------------

if os.path.isdir(WEB_DIR):
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(os.path.join(WEB_DIR, "index.html"), headers={"Cache-Control": "no-cache"})
