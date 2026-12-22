"""RAG retrieval module: AST-based chunking + local embeddings + ChromaDB.

Runnable standalone:
    python -m agent.retriever [repo_path] ["bug description"]
"""

import hashlib
import os
from pathlib import Path
from typing import Any, Dict, List

import chromadb
from sentence_transformers import SentenceTransformer

RESUME_VERSION_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHROMA_PERSIST_DIR = os.path.join(RESUME_VERSION_ROOT, "chroma_store")
COLLECTION_NAME = "repo_chunks"

_embedder = None
_client = None


def get_embedder() -> SentenceTransformer:
    global _embedder
    if _embedder is None:
        _embedder = SentenceTransformer("all-MiniLM-L6-v2")
    return _embedder


def get_client() -> "chromadb.ClientAPI":
    global _client
    if _client is None:
        os.makedirs(CHROMA_PERSIST_DIR, exist_ok=True)
        _client = chromadb.PersistentClient(path=CHROMA_PERSIST_DIR)
    return _client


def _chunk_id(file_path: str, symbol_name: str, index: int) -> str:
    raw = f"{file_path}::{symbol_name}::{index}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def extract_chunks(file_path: str) -> List[Dict[str, Any]]:
    """Parse a .py file with `ast` and extract one chunk per top-level function/class.

    Chunk boundaries come from the AST (node line spans), not arbitrary line splits.
    """
    import ast

    with open(file_path, "r", encoding="utf-8") as f:
        source = f.read()

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    lines = source.splitlines()
    chunks = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = node.lineno - 1
            end = getattr(node, "end_lineno", node.lineno)
            code = "\n".join(lines[start:end])
            chunks.append(
                {
                    "file_path": file_path,
                    "symbol_name": node.name,
                    "symbol_type": type(node).__name__,
                    "code": code,
                    "start_line": node.lineno,
                    "end_line": end,
                }
            )
    return chunks


def index_repo(repo_path: str) -> int:
    """Walk all .py files under repo_path, chunk+embed them, and store in ChromaDB.

    Returns the number of chunks indexed. Re-indexing drops the previous
    collection first so stale chunks from an earlier version of the repo
    never linger alongside fresh ones.
    """
    client = get_client()
    try:
        client.delete_collection(COLLECTION_NAME)
    except Exception:
        pass
    collection = client.create_collection(COLLECTION_NAME)

    repo_path = os.path.abspath(repo_path)
    all_chunks: List[Dict[str, Any]] = []
    for path in Path(repo_path).rglob("*.py"):
        all_chunks.extend(extract_chunks(str(path)))

    if not all_chunks:
        return 0

    embedder = get_embedder()
    documents = [c["code"] for c in all_chunks]
    embeddings = embedder.encode(documents).tolist()
    ids = [_chunk_id(c["file_path"], c["symbol_name"], i) for i, c in enumerate(all_chunks)]
    metadatas = [
        {
            "file_path": c["file_path"],
            "symbol_name": c["symbol_name"],
            "symbol_type": c["symbol_type"],
            "start_line": c["start_line"],
            "end_line": c["end_line"],
        }
        for c in all_chunks
    ]

    collection.add(documents=documents, embeddings=embeddings, ids=ids, metadatas=metadatas)
    return len(all_chunks)


def retrieve_context(bug_description: str, top_k: int = 3) -> List[Dict[str, Any]]:
    """Embed the bug description and return the top-k most relevant code chunks."""
    client = get_client()
    try:
        collection = client.get_collection(COLLECTION_NAME)
    except Exception:
        return []

    embedder = get_embedder()
    query_embedding = embedder.encode([bug_description]).tolist()
    results = collection.query(query_embeddings=query_embedding, n_results=top_k)

    docs = results.get("documents", [[]])[0]
    metas = results.get("metadatas", [[]])[0]
    distances = results.get("distances", [[]])[0]

    context = []
    for doc, meta, dist in zip(docs, metas, distances):
        context.append(
            {
                "code": doc,
                "file_path": meta.get("file_path"),
                "symbol_name": meta.get("symbol_name"),
                "symbol_type": meta.get("symbol_type"),
                "distance": dist,
            }
        )
    return context


if __name__ == "__main__":
    import sys

    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(RESUME_VERSION_ROOT, "sample_repo")
    query = (
        sys.argv[2]
        if len(sys.argv) > 2
        else "calculate_average_price crashes with a ZeroDivisionError when the cart is empty"
    )

    n = index_repo(repo)
    print(f"Indexed {n} chunk(s) from {repo}")

    print(f"\nTop matches for: {query!r}\n")
    for r in retrieve_context(query, top_k=3):
        print(f"- {r['symbol_name']} ({r['symbol_type']}) in {r['file_path']}  [distance={r['distance']:.4f}]")
