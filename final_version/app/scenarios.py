"""Scenario catalog + disposable workspaces.

Fixtures live in final_version/fixtures/<name>/ and are NEVER modified by a
run. Each UI/API run (mode="workspace", the default) works on a fresh copy in
data/workspaces/<run_id>/ -- turned into a throwaway git repository so the
branch + commit step is real -- and the fix lands there. That makes every
scenario repeatable: run the same bug a hundred times, the fixture stays
broken exactly as seeded.

Runnable standalone:
    python -m app.scenarios
"""

import json
import os
import shutil
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES_DIR = os.path.join(ROOT, "fixtures")
CATALOG_PATH = os.path.join(ROOT, "scenarios", "catalog.json")
WORKSPACES_DIR = os.path.join(ROOT, "data", "workspaces")
KEEP_WORKSPACES = 12
_COPY_IGNORE = shutil.ignore_patterns("__pycache__", ".pytest_cache", ".git", "*.pyc", ".sandbox_*")

_catalog: Optional[Dict[str, Any]] = None


def load_catalog() -> Dict[str, Any]:
    global _catalog
    if _catalog is None:
        with open(CATALOG_PATH, "r", encoding="utf-8") as f:
            _catalog = json.load(f)
    return _catalog


def public_catalog() -> Dict[str, Any]:
    """Catalog for the UI: the mock's scripted fixes are not exposed."""
    cat = load_catalog()
    scenarios = []
    for s in cat["scenarios"]:
        item = {k: v for k, v in s.items() if k != "mock"}
        item["has_retry_demo"] = bool(s["mock"].get("wrong") or s["mock"].get("bad_search"))
        scenarios.append(item)
    return {"fixtures": cat["fixtures"], "scenarios": scenarios}


def get_scenario(scenario_id: str) -> Optional[Dict[str, Any]]:
    return next((s for s in load_catalog()["scenarios"] if s["id"] == scenario_id), None)


def fixture_path(name: str) -> str:
    path = os.path.join(FIXTURES_DIR, name)
    if not os.path.isdir(path):
        raise FileNotFoundError(f"unknown fixture '{name}'")
    return path


def make_workspace(src_repo: str, run_id: str) -> str:
    """Copy `src_repo` to data/workspaces/<run_id> and make it a git repo with one commit."""
    dst = os.path.join(WORKSPACES_DIR, run_id)
    if os.path.exists(dst):
        shutil.rmtree(dst)
    shutil.copytree(src_repo, dst, ignore=_COPY_IGNORE)
    try:
        import git

        repo = git.Repo.init(dst)
        with repo.config_writer() as cw:
            cw.set_value("user", "name", "Repo Agent")
            cw.set_value("user", "email", "agent@localhost")
        repo.git.add("-A")
        repo.index.commit("Initial state (seeded bugs)")
    except Exception:
        pass  # git is optional; the pipeline reports "not a git repository" and carries on
    prune_workspaces()
    return dst


def prune_workspaces(keep: int = KEEP_WORKSPACES) -> None:
    if not os.path.isdir(WORKSPACES_DIR):
        return
    dirs = [os.path.join(WORKSPACES_DIR, d) for d in os.listdir(WORKSPACES_DIR) if os.path.isdir(os.path.join(WORKSPACES_DIR, d))]
    dirs.sort(key=os.path.getmtime, reverse=True)
    for d in dirs[keep:]:
        shutil.rmtree(d, ignore_errors=True)


def list_fixture_files(name: str) -> List[str]:
    root = fixture_path(name)
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in {"__pycache__", ".pytest_cache"}]
        out.extend(os.path.relpath(os.path.join(dirpath, f), root).replace("\\", "/") for f in filenames if f.endswith((".py", ".md")))
    return sorted(out)


if __name__ == "__main__":
    cat = public_catalog()
    for fx, meta in cat["fixtures"].items():
        n = sum(1 for s in cat["scenarios"] if s["fixture"] == fx)
        print(f"{fx:16s} {n} scenarios -- {meta['title']}")
