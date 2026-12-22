"""FastAPI wrapper around the agent pipeline.

Run with:
    uvicorn main:app --reload

Then open http://127.0.0.1:8000/docs for the interactive Swagger UI.
"""

import json
import os

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from agent import retriever
from agent.loop import REPORTS_DIR, resolve_issue

app = FastAPI(
    title="Adaptive Repo-Aware AI Agent",
    description="Retrieves relevant code, patches a bug with an LLM, tests it, and retries on failure.",
    version="1.0.0",
)


class IndexRepoRequest(BaseModel):
    repo_path: str


class ResolveIssueRequest(BaseModel):
    repo_path: str
    bug_description: str
    max_retries: int = 2


@app.get("/")
def root():
    return {"message": "Adaptive Repo-Aware AI Agent API. See /docs for interactive usage."}


@app.post("/index-repo")
def index_repo_endpoint(req: IndexRepoRequest):
    if not os.path.isdir(req.repo_path):
        raise HTTPException(status_code=400, detail=f"repo_path '{req.repo_path}' does not exist")
    count = retriever.index_repo(req.repo_path)
    return {"repo_path": os.path.abspath(req.repo_path), "chunks_indexed": count}


@app.post("/resolve-issue")
def resolve_issue_endpoint(req: ResolveIssueRequest):
    if not os.path.isdir(req.repo_path):
        raise HTTPException(status_code=400, detail=f"repo_path '{req.repo_path}' does not exist")
    return resolve_issue(req.repo_path, req.bug_description, max_retries=req.max_retries)


@app.get("/report/{run_id}")
def get_report(run_id: str):
    report_path = os.path.join(REPORTS_DIR, f"{run_id}.json")
    if not os.path.isfile(report_path):
        raise HTTPException(status_code=404, detail=f"No report found for run_id '{run_id}'")
    with open(report_path, "r", encoding="utf-8") as f:
        return json.load(f)
