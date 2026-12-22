"""Lexical retriever -- BM25 over identifier-aware tokens (stdlib only).

Tokens are split on snake_case / camelCase and lightly stemmed, so the issue
word "interest" matches `apply_interest` and "overdrafts" matches
`overdraft_limit_cents`, which a raw-word BM25 would miss.

Runnable standalone:
    python -m app.retrieval.lexical <repo_path> "<query>"
"""

import math
from collections import Counter
from typing import List

from app.models import CodeChunk, RepoMap
from app.textutil import tokenize

BM25_K1 = 1.5
BM25_B = 0.75


def _bm25_scores(query_tokens: List[str], doc_tokens: List[List[str]]) -> List[float]:
    n_docs = len(doc_tokens)
    if n_docs == 0:
        return []
    avgdl = sum(len(d) for d in doc_tokens) / n_docs or 1.0

    df: Counter = Counter()
    for doc in doc_tokens:
        df.update(set(doc))
    idf = {t: math.log(1 + (n_docs - df[t] + 0.5) / (df[t] + 0.5)) for t in df}

    scores = []
    for doc in doc_tokens:
        dl = len(doc) or 1
        freq = Counter(doc)
        score = 0.0
        for t in set(query_tokens):
            if t not in freq:
                continue
            f = freq[t]
            denom = f + BM25_K1 * (1 - BM25_B + BM25_B * dl / avgdl)
            score += idf.get(t, 0.0) * (f * (BM25_K1 + 1)) / denom
        scores.append(score)
    return scores


def retrieve(query: str, repo_map: RepoMap, top_k: int = 5) -> List[CodeChunk]:
    symbols = repo_map.all_symbols()
    if not symbols:
        return []

    query_tokens = tokenize(query)
    # the symbol's own name is repeated so a name match outweighs an incidental body match
    doc_tokens = [tokenize(f"{s.qualname or s.name} {s.qualname or s.name} {s.code}") for s in symbols]
    scores = _bm25_scores(query_tokens, doc_tokens)

    ranked = sorted(zip(symbols, scores), key=lambda pair: pair[1], reverse=True)
    chunks: List[CodeChunk] = []
    for symbol, score in ranked:
        if score <= 0.0:
            break
        chunks.append(
            CodeChunk(
                file_path=symbol.file_path, symbol_name=symbol.qualname or symbol.name, symbol_type=symbol.kind,
                code=symbol.code, start_line=symbol.start_line, end_line=symbol.end_line, score=score,
                sources=["lexical"], reason=f"keyword (BM25) score {score:.2f}",
            )
        )
        if len(chunks) >= top_k:
            break
    return chunks


if __name__ == "__main__":
    import os
    import sys

    from app.repo_analyzer import analyze_repo

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(root, "fixtures", "shop_checkout")
    query = sys.argv[2] if len(sys.argv) > 2 else "ZeroDivisionError average item price empty cart"
    for c in retrieve(query, analyze_repo(repo, use_cache=False), top_k=3):
        print(f"  {c.symbol_name} ({c.symbol_type}) {c.file_path}  score={c.score:.4f}")
