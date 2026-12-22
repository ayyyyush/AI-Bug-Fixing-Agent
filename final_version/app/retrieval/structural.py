"""Structural retriever -- AST call-graph traversal.

Seeds: symbols whose name is mentioned in the issue (literally, or with all of
its words present) plus any `seed_names` handed in by execution grounding.
Expansion: one hop along a lightweight call graph (callees and callers).

Dunder methods and names defined in test files are not used as graph nodes --
`__init__` would otherwise connect everything to everything.

Runnable standalone:
    python -m app.retrieval.structural <repo_path> "<issue text>"
"""

import ast
from typing import Dict, Iterable, List, Optional, Set

from app.models import CodeChunk, RepoMap, SymbolInfo
from app.textutil import tokenize


def called_names(code: str) -> Set[str]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        # a method chunk is indented; retry dedented
        import textwrap

        try:
            tree = ast.parse(textwrap.dedent(code))
        except SyntaxError:
            return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def _chunk(symbol: SymbolInfo, score: float, reason: str) -> CodeChunk:
    return CodeChunk(
        file_path=symbol.file_path, symbol_name=symbol.qualname or symbol.name, symbol_type=symbol.kind,
        code=symbol.code, start_line=symbol.start_line, end_line=symbol.end_line, score=score,
        sources=["structural"], reason=reason,
    )


def retrieve(
    issue_text: str, repo_map: RepoMap, top_k: int = 5, seed_names: Optional[Iterable[str]] = None
) -> List[CodeChunk]:
    test_paths = {f.path for f in repo_map.files if f.is_test}
    symbols = [s for s in repo_map.all_symbols() if s.file_path not in test_paths and s.kind != "constant"]
    if not symbols:
        return []

    lowered = issue_text.lower()
    issue_tokens = set(tokenize(issue_text))
    by_name: Dict[str, List[SymbolInfo]] = {}
    for s in symbols:
        by_name.setdefault(s.name, []).append(s)

    seeds: Dict[str, SymbolInfo] = {}
    reasons: Dict[str, str] = {}
    for s in symbols:
        if s.name.startswith("__") or len(s.name) <= 2:
            continue
        name_tokens = set(tokenize(s.name))
        if s.name.lower() in lowered:
            seeds[f"{s.file_path}::{s.qualname}"] = s
            reasons[f"{s.file_path}::{s.qualname}"] = "name mentioned in issue"
        elif len(name_tokens) >= 2 and name_tokens <= issue_tokens:
            seeds[f"{s.file_path}::{s.qualname}"] = s
            reasons[f"{s.file_path}::{s.qualname}"] = "all words of its name appear in the issue"
    for name in seed_names or []:
        for s in by_name.get(name.split(".")[-1], []):
            seeds.setdefault(f"{s.file_path}::{s.qualname}", s)
            reasons.setdefault(f"{s.file_path}::{s.qualname}", "suspect from failing test")

    scored: Dict[str, tuple] = {k: (s, 1.0, reasons[k]) for k, s in seeds.items()}
    call_edges: Dict[str, Set[str]] = {f"{s.file_path}::{s.qualname}": called_names(s.code) for s in symbols}

    for key, seed in list(seeds.items()):
        for callee_name in call_edges.get(key, set()):
            if callee_name.startswith("__"):
                continue
            for callee in by_name.get(callee_name, []):
                ck = f"{callee.file_path}::{callee.qualname}"
                if ck not in scored:
                    scored[ck] = (callee, 0.6, f"called by {seed.qualname}")
        for caller in symbols:
            ck = f"{caller.file_path}::{caller.qualname}"
            if seed.name in call_edges.get(ck, set()) and ck not in scored:
                scored[ck] = (caller, 0.6, f"calls {seed.qualname}")

    ranked = sorted(scored.values(), key=lambda t: t[1], reverse=True)
    return [_chunk(s, score, why) for s, score, why in ranked[:top_k]]


if __name__ == "__main__":
    import os
    import sys

    from app.repo_analyzer import analyze_repo

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(root, "fixtures", "shop_checkout")
    issue = sys.argv[2] if len(sys.argv) > 2 else "calculate_average_item_price crashes on an empty cart"
    for c in retrieve(issue, analyze_repo(repo, use_cache=False), top_k=5):
        print(f"  {c.symbol_name} {c.sources} {c.reason}")
