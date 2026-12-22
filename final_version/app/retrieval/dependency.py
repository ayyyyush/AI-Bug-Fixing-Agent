"""Dependency retriever -- file-level import graph.

Given seed files, returns symbols from files the seeds import (what the
suspected code depends on) and files that import the seeds (what depends on
it). Module resolution is now PATH-based: `from bank.ledger import x` resolves
to bank/ledger.py through the dotted path relative to the repo root, falling
back to the basename only for flat repos -- so same-named modules in different
packages no longer collide.

Runnable standalone:
    python -m app.retrieval.dependency <repo_path> <seed_file>
"""

import os
from typing import Dict, List, Set

from app.models import CodeChunk, RepoMap


def _dotted(path: str, repo_root: str) -> str:
    rel = os.path.relpath(path, repo_root).replace("\\", "/")
    rel = rel[:-3] if rel.endswith(".py") else rel
    parts = [p for p in rel.split("/") if p]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _build_import_graph(repo_map: RepoMap) -> Dict[str, Set[str]]:
    by_dotted: Dict[str, str] = {_dotted(f.path, repo_map.repo_path): f.path for f in repo_map.files}
    by_base: Dict[str, List[str]] = {}
    for f in repo_map.files:
        by_base.setdefault(os.path.splitext(os.path.basename(f.path))[0], []).append(f.path)

    graph: Dict[str, Set[str]] = {}
    for f in repo_map.files:
        deps: Set[str] = set()
        for imp in f.imports:
            target = by_dotted.get(imp)
            if target is None:  # try shorter prefixes: pkg.mod.name -> pkg.mod -> pkg
                parts = imp.split(".")
                while target is None and len(parts) > 1:
                    parts = parts[:-1]
                    target = by_dotted.get(".".join(parts))
            if target is None:
                cands = by_base.get(imp.split(".")[-1], [])
                target = cands[0] if len(cands) == 1 else None  # ambiguous basename -> don't guess
            if target and target != f.path:
                deps.add(target)
        graph[f.path] = deps
    return graph


def retrieve(seed_files: List[str], repo_map: RepoMap, top_k: int = 5) -> List[CodeChunk]:
    if not seed_files:
        return []

    graph = _build_import_graph(repo_map)
    related: Dict[str, str] = {}
    for seed in seed_files:
        for dep in graph.get(seed, set()):
            related.setdefault(dep, f"imported by {os.path.basename(seed)}")
        for other, deps in graph.items():
            if seed in deps:
                related.setdefault(other, f"imports {os.path.basename(seed)}")
    for seed in seed_files:
        related.pop(seed, None)

    chunks: List[CodeChunk] = []
    for file_path, why in related.items():
        info = repo_map.file_info(file_path)
        if not info or info.is_test:
            continue
        for s in info.symbols:
            chunks.append(
                CodeChunk(
                    file_path=s.file_path, symbol_name=s.qualname or s.name, symbol_type=s.kind, code=s.code,
                    start_line=s.start_line, end_line=s.end_line, score=0.5, sources=["dependency"], reason=why,
                )
            )
    return chunks[:top_k]


if __name__ == "__main__":
    import sys

    from app.repo_analyzer import analyze_repo

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(root, "fixtures", "shop_checkout")
    rm = analyze_repo(repo, use_cache=False)
    seed = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.abspath(repo), "checkout.py")
    for c in retrieve([seed], rm, top_k=5):
        print(f"  {c.symbol_name} in {c.file_path}  {c.reason}")
