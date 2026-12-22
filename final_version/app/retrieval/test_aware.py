"""Test-aware retriever -- existing tests that exercise the suspected code.

A test that calls a seed symbol shows the expected call shape and often the
exact assertion the bug violates. These come back with role="test": they are
shown to the coder as READ-ONLY context (the guardrails forbid editing them).

Runnable standalone:
    python -m app.retrieval.test_aware <repo_path> <seed_symbol_name>
"""

from typing import List

from app.models import CodeChunk, RepoMap
from app.retrieval.structural import called_names


def retrieve(seed_symbol_names: List[str], repo_map: RepoMap, top_k: int = 5) -> List[CodeChunk]:
    if not seed_symbol_names:
        return []
    seed_set = {n.split(".")[-1] for n in seed_symbol_names}
    chunks: List[CodeChunk] = []
    for f in repo_map.files:
        if not f.is_test:
            continue
        for s in f.symbols:
            if s.kind == "constant":
                continue
            hits = called_names(s.code) & seed_set
            if hits:
                chunks.append(
                    CodeChunk(
                        file_path=s.file_path, symbol_name=s.qualname or s.name, symbol_type=s.kind, code=s.code,
                        start_line=s.start_line, end_line=s.end_line, score=0.5 + 0.1 * len(hits),
                        sources=["test_aware"], role="test", reason=f"test exercises {', '.join(sorted(hits))}",
                    )
                )
    chunks.sort(key=lambda c: c.score, reverse=True)
    return chunks[:top_k]


if __name__ == "__main__":
    import os
    import sys

    from app.repo_analyzer import analyze_repo

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(root, "fixtures", "shop_checkout")
    seed = sys.argv[2] if len(sys.argv) > 2 else "calculate_average_item_price"
    for c in retrieve([seed], analyze_repo(repo, use_cache=False), top_k=5):
        print(f"  {c.symbol_name} in {c.file_path}  {c.reason}")
