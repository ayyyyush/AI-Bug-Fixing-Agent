"""Semantic retriever: embeddings + ChromaDB, rebuilt around two ideas.

1. Content-addressed collections. The collection name is a hash of the repo's
   file CONTENTS, so
     * an unchanged repo is never re-indexed -- even when it is a fresh copy at
       a new path (every UI run works on a workspace copy of a fixture),
     * a changed repo gets a new collection, so a stale index can never be
       queried (the old mtime check missed deleted files),
     * chunk metadata stores repo-RELATIVE paths and they are re-anchored to the
       caller's path at query time.
2. A persistent embedding cache keyed by sha1(model + chunk text). Changing one
   function re-embeds only that function; everything else comes from SQLite.
   This is the real "incremental indexing" the spec asked for.

Embedding text is "identifier-expanded": `Account.apply_interest` is prefixed
with its words ("account apply interest") so a general-purpose text model like
MiniLM can connect "interest is truncated" to the right function even though
the issue never mentions the identifier.

Runnable standalone:
    python -m app.retrieval.semantic <repo_path> "<query>"
"""

import hashlib
import os
import sqlite3
import threading
import time
import zlib
from typing import List

import numpy as np

from app import events
from app.models import CodeChunk, RepoMap
from app.repo_analyzer import repo_signature
from app.textutil import split_identifier, tokenize

DATA_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CHROMA_PERSIST_DIR = os.path.join(DATA_ROOT, "chroma_store")
EMBED_CACHE_DB = os.path.join(DATA_ROOT, "data", "embed_cache.sqlite3")
MODEL_NAME = "all-MiniLM-L6-v2"
KEEP_COLLECTIONS = 24

_embedder = None
_embedder_name = ""
_client = None
_lock = threading.Lock()
_embedder_lock = threading.Lock()


class HashingEmbedder:
    """Deterministic offline fallback: signed feature hashing of identifier-aware tokens,
    their bigrams and character trigrams, L2-normalised to 384 dims. No model download,
    no torch. It captures lexical/sub-word overlap (e.g. 'overdraft' ~ 'overdrafts'), not
    synonyms -- the sentence-transformers model is preferred when it can load."""

    name = "hashing-384"
    dim = 384

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        toks = tokenize(text)

        def add(feature: str, w: float) -> None:
            h = zlib.crc32(feature.encode("utf-8"))
            v[h % self.dim] += w if (h >> 16) & 1 else -w

        for i, t in enumerate(toks):
            add("w:" + t, 1.0)
            if i + 1 < len(toks):
                add("b:" + t + "_" + toks[i + 1], 0.5)
            if len(t) > 4:
                for j in range(len(t) - 2):
                    add("c:" + t[j : j + 3], 0.25)
        n = float(np.linalg.norm(v))
        return v / n if n else v

    def encode(self, texts, normalize_embeddings: bool = True, **_kw):
        if isinstance(texts, str):
            texts = [texts]
        return np.stack([self._vec(t) for t in texts]) if texts else np.zeros((0, self.dim), dtype=np.float32)


def get_embedder():
    """sentence-transformers MiniLM when it loads, else the hashing fallback (with a warning)."""
    global _embedder, _embedder_name
    with _embedder_lock:
        return _load_embedder()


def _load_embedder():
    global _embedder, _embedder_name
    if _embedder is None:
        try:
            from sentence_transformers import SentenceTransformer

            _embedder = SentenceTransformer(MODEL_NAME)
            _embedder_name = MODEL_NAME
        except Exception as e:  # ImportError, torch/transformers version clash, offline first run...
            _embedder = HashingEmbedder()
            _embedder_name = _embedder.name
            events.log(
                f"sentence-transformers unavailable ({type(e).__name__}); using the offline hashing embedder instead. "
                "Retrieval still works but without synonym-level semantics.",
                level="warn", stage="retrieve",
            )
    return _embedder


def embedder_name() -> str:
    get_embedder()
    return _embedder_name


def get_client():
    global _client
    if _client is None:
        import chromadb

        os.makedirs(CHROMA_PERSIST_DIR, exist_ok=True)
        _client = chromadb.PersistentClient(path=CHROMA_PERSIST_DIR)
    return _client


def _cache_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(EMBED_CACHE_DB), exist_ok=True)
    conn = sqlite3.connect(EMBED_CACHE_DB)
    conn.execute("CREATE TABLE IF NOT EXISTS emb (h TEXT PRIMARY KEY, v BLOB)")
    return conn


def _embed_texts(texts: List[str]) -> List[List[float]]:
    """Embed with a persistent cache. Returns vectors in input order."""
    emb = get_embedder()
    keys = [hashlib.sha1(f"{_embedder_name}\0{t}".encode()).hexdigest() for t in texts]
    vecs: List = [None] * len(texts)
    conn = _cache_conn()
    try:
        for i, k in enumerate(keys):
            row = conn.execute("SELECT v FROM emb WHERE h=?", (k,)).fetchone()
            if row:
                vecs[i] = np.frombuffer(row[0], dtype=np.float32)
        missing = [i for i, v in enumerate(vecs) if v is None]
        if missing:
            fresh = emb.encode([texts[i] for i in missing], normalize_embeddings=True)
            for i, v in zip(missing, fresh):
                v = np.asarray(v, dtype=np.float32)
                vecs[i] = v
                conn.execute("INSERT OR REPLACE INTO emb VALUES (?, ?)", (keys[i], v.tobytes()))
            conn.commit()
        events.log(f"embeddings: {len(texts) - len(missing)} from cache, {len(missing)} newly computed", stage="retrieve")
    finally:
        conn.close()
    return [v.tolist() for v in vecs]


def _chunk_text(rel_path: str, qualname: str, kind: str, code: str) -> str:
    return f"{qualname} ({kind}) -- {split_identifier(qualname)} -- in {rel_path}\n{code}"


def _collection_name(repo_path: str) -> str:
    return "repo_" + repo_signature(repo_path, content=True)[:16] + ("_st" if embedder_name() == MODEL_NAME else "_hx")


def _prune(client) -> None:
    try:
        cols = [c for c in client.list_collections() if str(getattr(c, "name", c)).startswith("repo_")]
        if len(cols) <= KEEP_COLLECTIONS:
            return
        cols.sort(key=lambda c: (getattr(c, "metadata", None) or {}).get("created", 0))
        for c in cols[: len(cols) - KEEP_COLLECTIONS]:
            client.delete_collection(getattr(c, "name", c))
    except Exception:
        pass


def index_repo(repo_map: RepoMap) -> dict:
    """Ensure a collection for this repo's current contents exists. Returns {name, chunks, reused}."""
    repo_path = repo_map.repo_path
    name = _collection_name(repo_path)
    with _lock:
        client = get_client()
        try:
            col = client.get_collection(name)
            if col.count() > 0:
                return {"name": name, "chunks": col.count(), "reused": True}
        except Exception:
            pass

        symbols = repo_map.all_symbols()
        col = client.get_or_create_collection(name, metadata={"hnsw:space": "cosine", "created": time.time()})
        if not symbols:
            return {"name": name, "chunks": 0, "reused": False}
        rels = [os.path.relpath(s.file_path, repo_path).replace("\\", "/") for s in symbols]
        texts = [_chunk_text(r, s.qualname or s.name, s.kind, s.code) for r, s in zip(rels, symbols)]
        embeddings = _embed_texts(texts)
        col.add(
            ids=[hashlib.sha1(f"{r}:{s.start_line}:{s.qualname}".encode()).hexdigest()[:24] for r, s in zip(rels, symbols)],
            embeddings=embeddings,
            documents=[s.code for s in symbols],
            metadatas=[
                {"rel_path": r, "symbol_name": s.name, "qualname": s.qualname or s.name, "symbol_type": s.kind,
                 "start_line": s.start_line, "end_line": s.end_line}
                for r, s in zip(rels, symbols)
            ],
        )
        _prune(client)
        return {"name": name, "chunks": len(symbols), "reused": False}


def retrieve(query: str, repo_map: RepoMap, top_k: int = 5) -> List[CodeChunk]:
    info = index_repo(repo_map)
    if info["chunks"] == 0:
        return []
    col = get_client().get_collection(info["name"])
    qvec = _embed_texts([query])[0]
    res = col.query(query_embeddings=[qvec], n_results=min(top_k, col.count()))
    docs = res.get("documents", [[]])[0]
    metas = res.get("metadatas", [[]])[0]
    dists = res.get("distances", [[]])[0]

    chunks: List[CodeChunk] = []
    for doc, meta, dist in zip(docs, metas, dists):
        sim = max(0.0, 1.0 - float(dist))  # cosine distance -> similarity
        chunks.append(
            CodeChunk(
                file_path=os.path.normpath(os.path.join(repo_map.repo_path, meta["rel_path"])),
                symbol_name=meta.get("qualname") or meta.get("symbol_name"),
                symbol_type=meta.get("symbol_type"),
                code=doc,
                start_line=meta.get("start_line", 0),
                end_line=meta.get("end_line", 0),
                score=sim,
                sources=["semantic"],
                reason=f"embedding similarity {sim:.2f}",
            )
        )
    return chunks


if __name__ == "__main__":
    import sys

    from app.repo_analyzer import analyze_repo

    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(DATA_ROOT, "fixtures", "shop_checkout")
    query = sys.argv[2] if len(sys.argv) > 2 else "customers crash when the cart is empty"
    rm = analyze_repo(repo, use_cache=False)
    print(index_repo(rm))
    for c in retrieve(query, rm, top_k=4):
        print(f"  {c.symbol_name} ({c.symbol_type}) {os.path.basename(c.file_path)}  sim={c.score:.3f}")
