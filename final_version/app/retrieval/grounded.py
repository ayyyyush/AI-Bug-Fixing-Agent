"""Grounded retriever -- turns execution evidence (app/grounding.py) into chunks.

Highest-weight retriever when evidence exists: these are the functions the
failing test's traceback passes through / the failing test calls, i.e. observed
facts rather than similarity guesses. The target tests themselves come back as
read-only test chunks.
"""

from typing import List

from app.models import CodeChunk, Evidence, RepoMap


def retrieve(evidence: Evidence, repo_map: RepoMap, top_k: int = 6) -> List[CodeChunk]:
    from app.grounding import _find_symbol, _func_name  # lazy: grounding imports this package

    if evidence is None or not evidence.targets:
        return []
    chunks: List[CodeChunk] = []
    for s in evidence.suspects[:top_k]:
        sym = next(
            (x for x in repo_map.all_symbols() if x.file_path == s["file"] and (x.qualname or x.name) == s["symbol"]), None
        )
        if sym is None:
            continue
        chunks.append(
            CodeChunk(
                file_path=sym.file_path, symbol_name=sym.qualname or sym.name, symbol_type=sym.kind, code=sym.code,
                start_line=sym.start_line, end_line=sym.end_line, score=float(s["weight"]),
                sources=["grounded"], reason=str(s["why"]),
            )
        )
    for tid in evidence.targets[:2]:
        sym = _find_symbol(repo_map, _func_name(tid), tid.split("::")[0] + ".py")
        if sym is not None:
            chunks.append(
                CodeChunk(
                    file_path=sym.file_path, symbol_name=sym.qualname or sym.name, symbol_type=sym.kind, code=sym.code,
                    start_line=sym.start_line, end_line=sym.end_line, score=0.5, sources=["grounded"], role="test",
                    reason="target failing test",
                )
            )
    return chunks
