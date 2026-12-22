"""STAGE 4 -- Hybrid, execution-grounded context retrieval.

Retrievers (all local, zero LLM tokens):
  grounded   -- suspects derived from the failing test's traceback / calls (app/grounding.py)
  semantic   -- embeddings + ChromaDB (content-addressed, cached)
  lexical    -- BM25 over identifier-aware tokens
  structural -- AST call graph, seeded by names in the issue and by grounded suspects
  dependency -- path-resolved import graph
  test_aware -- existing tests that exercise the suspects (read-only context)

Fusion: weighted Reciprocal Rank Fusion. Scores from different retrievers are
not comparable (cosine vs. BM25 vs. a flat graph score), so only each
retriever's RANK is used: score = sum_w  w / (60 + rank). A chunk that several
independent retrievers agree on rises; the grounded retriever carries the
highest weight because its evidence is observed, not inferred.

Packing: the LLM sees a bounded amount of code. Source files are shown whole
when small, otherwise as exact excerpts of the retrieved symbols; test chunks
are shown as read-only context. The char budget is the main knob protecting the
token budget.

Runnable standalone:
    python -m app.retrieval <repo_path> "<issue text>"
"""

import os
from typing import Dict, List, Optional

from app import events
from app.models import CodeChunk, Evidence, IssueSpec, RankedContext, RepoMap
from app.retrieval import dependency, grounded, lexical, router, semantic, structural, test_aware

RRF_K = 60
SOURCE_WEIGHTS = {
    "grounded": 2.0,
    "semantic": 1.0,
    "lexical": 0.8,
    "structural": 0.7,
    "dependency": 0.4,
    "test_aware": 0.5,
}
FULL_FILE_CHARS = 7000
CONTEXT_CHAR_BUDGET = 14000
HEADER_LINES = 25
MAX_TEST_CHUNKS = 2


def _key(c: CodeChunk):
    return (os.path.normcase(c.file_path), c.start_line)


def fuse(ranked_lists: Dict[str, List[CodeChunk]]) -> List[CodeChunk]:
    """Weighted Reciprocal Rank Fusion over per-retriever ranked lists."""
    merged: Dict[tuple, CodeChunk] = {}
    for name, chunks in ranked_lists.items():
        w = SOURCE_WEIGHTS.get(name, 0.5)
        ordered = sorted(chunks, key=lambda c: c.score, reverse=True)
        for rank, c in enumerate(ordered, start=1):
            k = _key(c)
            contrib = w / (RRF_K + rank)
            if k not in merged:
                merged[k] = CodeChunk(**{**c.__dict__, "sources": [name], "ranks": {name: rank}, "score": contrib})
                merged[k].reason = c.reason
            else:
                m = merged[k]
                m.score += contrib
                m.ranks[name] = rank
                if name not in m.sources:
                    m.sources.append(name)
                if c.role == "test":
                    m.role = "test"
                if name == "grounded":
                    m.reason = c.reason  # the observed reason beats an inferred one
    out = sorted(merged.values(), key=lambda c: c.score, reverse=True)
    top = out[0].score if out else 1.0
    for c in out:
        c.score = round(c.score / top, 4)
    return out


def pack_context(source: List[CodeChunk], tests: List[CodeChunk], repo_root: str, budget: int = CONTEXT_CHAR_BUDGET):
    """Return (file_contents, views, read_only) -- the bounded view the LLM gets."""
    file_contents: Dict[str, str] = {}
    views: Dict[str, str] = {}
    by_file: Dict[str, List[CodeChunk]] = {}
    for c in source:
        by_file.setdefault(c.file_path, []).append(c)

    used = 0
    for path, chunks in by_file.items():
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        file_contents[path] = text
        if len(text) <= FULL_FILE_CHARS and used + len(text) <= budget:
            views[path] = text
            used += len(text)
            continue
        lines = text.splitlines()
        first = min(c.start_line for c in chunks)
        parts = []
        if first > 1:
            parts.append("\n".join(lines[: min(HEADER_LINES, first - 1)]))
        for c in sorted(chunks, key=lambda c: c.start_line):
            parts.append(f"# ... (lines {c.start_line}-{c.end_line}: {c.symbol_name}) ...\n{c.code}")
        view = "\n\n".join(parts)
        views[path] = view
        used += len(view)

    read_only: List[str] = []
    for c in tests:
        header = f"# ... (lines {c.start_line}-{c.end_line}: {c.symbol_name}) ...\n"
        if c.file_path in views:
            views[c.file_path] += "\n\n" + header + c.code
        else:
            views[c.file_path] = header + c.code
            read_only.append(c.file_path)
        used += len(c.code)
    return file_contents, views, read_only


def retrieve_context(
    issue_spec: IssueSpec,
    repo_map: RepoMap,
    evidence: Optional[Evidence] = None,
    top_k: int = 6,
    query_override: Optional[str] = None,
) -> RankedContext:
    issue_type = router.classify_issue(issue_spec)
    issue_spec.issue_type = issue_type
    active = router.active_retrievers(issue_type)
    use_grounded = bool(evidence and evidence.targets and evidence.suspects)
    if use_grounded:
        active.insert(0, "grounded")

    query = query_override or issue_spec.query_text()
    lists: Dict[str, List[CodeChunk]] = {}

    if "grounded" in active:
        lists["grounded"] = grounded.retrieve(evidence, repo_map, top_k=top_k)
    if "semantic" in active:
        lists["semantic"] = semantic.retrieve(query, repo_map, top_k=top_k + 4)
    if "lexical" in active:
        lists["lexical"] = lexical.retrieve(query, repo_map, top_k=top_k + 4)

    is_test = {f.path for f in repo_map.files if f.is_test}
    primary = [c for name in ("grounded", "semantic", "lexical") for c in lists.get(name, []) if c.file_path not in is_test]
    seed_files = list(dict.fromkeys(c.file_path for c in primary))[:5]
    seed_symbols = list(dict.fromkeys(c.symbol_name for c in primary))[:5]
    suspect_names = [str(s["symbol"]) for s in (evidence.suspects if use_grounded else [])]

    if "structural" in active:
        lists["structural"] = structural.retrieve(
            f"{issue_spec.raw_text} {query}", repo_map, top_k=top_k, seed_names=suspect_names
        )
    if "dependency" in active:
        lists["dependency"] = dependency.retrieve(seed_files, repo_map, top_k=top_k)
    if "test_aware" in active:
        lists["test_aware"] = test_aware.retrieve(seed_symbols, repo_map, top_k=top_k)

    fused = fuse({k: v for k, v in lists.items() if v})
    for c in fused:
        if c.file_path in is_test:
            c.role = "test"

    source = [c for c in fused if c.role != "test"][:top_k]
    target_ids = {t.split("::")[-1] for t in (evidence.targets if use_grounded else [])}
    tests = sorted(
        [c for c in fused if c.role == "test"],
        key=lambda c: (c.symbol_name not in target_ids, -c.score),
    )[:MAX_TEST_CHUNKS]

    file_contents, views, read_only = pack_context(source, tests, repo_map.repo_path)
    ctx = RankedContext(
        chunks=source + tests,
        file_contents=file_contents,
        retrievers_used=[k for k in active if k in lists],
        query=query,
        repo_root=repo_map.repo_path,
        views=views,
        read_only=read_only,
        evidence=evidence if use_grounded else None,
        prompt_chars=sum(len(v) for v in views.values()),
    )
    return ctx
