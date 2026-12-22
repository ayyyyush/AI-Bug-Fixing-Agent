"""STAGE 2 -- Repository Analyzer.

One AST pass over every .py file produces the RepoMap: symbols, imports, test
files, entry points, build system.

Changes vs the first final_version:
  * methods carry a qualified name (`Account.withdraw`), so two `add` methods
    in different classes are no longer indistinguishable;
  * module-level UPPER_CASE constants (e.g. `DISCOUNT_TIERS`) become symbols --
    previously a bug in a config constant was invisible to every retriever;
  * the cache is keyed by a signature of (path, size, mtime) for every file, so
    deleted or replaced files invalidate it (the old newest-mtime check missed
    deletions);
  * test-file detection also looks at directory names (tests/, test/).

Runnable standalone:
    python -m app.repo_analyzer <repo_path>
"""

import ast
import dataclasses
import hashlib
import json
import os
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from app.models import FileInfo, RepoMap, SymbolInfo

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "repo_maps")

BUILD_SYSTEM_MARKERS = {
    "requirements.txt": "pip",
    "pyproject.toml": "poetry/pep517",
    "setup.py": "setuptools",
    "Pipfile": "pipenv",
    "package.json": "npm",
}

IGNORED_DIR_PARTS = {
    "__pycache__", ".git", "chroma_store", "data", ".pytest_cache", "node_modules", ".venv", "venv", ".mypy_cache",
}
TEST_DIR_NAMES = {"tests", "test"}


def iter_py_files(repo_path: str) -> Iterator[Path]:
    root = Path(repo_path)
    for path in sorted(root.rglob("*.py")):
        rel_parts = path.relative_to(root).parts
        if any(part in IGNORED_DIR_PARTS for part in rel_parts):
            continue
        yield path


def is_test_file(path: Path, repo_path: str) -> bool:
    rel_parts = path.relative_to(repo_path).parts
    return path.name.startswith("test_") or path.name.endswith("_test.py") or any(p in TEST_DIR_NAMES for p in rel_parts[:-1])


def repo_signature(repo_path: str, content: bool = False) -> str:
    """Fingerprint of the repo's python files. content=True hashes bytes (identical copies match)."""
    h = hashlib.sha256()
    root = Path(repo_path)
    for p in iter_py_files(repo_path):
        rel = str(p.relative_to(root)).replace("\\", "/")
        if content:
            h.update(rel.encode() + b"\0" + p.read_bytes() + b"\0")
        else:
            st = p.stat()
            h.update(f"{rel}:{st.st_size}:{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


def newest_py_mtime(repo_path: str) -> float:
    return max((p.stat().st_mtime for p in iter_py_files(repo_path)), default=0.0)


def _repo_cache_path(repo_path: str) -> str:
    key = hashlib.sha256(os.path.abspath(repo_path).encode()).hexdigest()[:16]
    return os.path.join(DATA_DIR, f"{key}.json")


def _detect_build_system(repo_path: str) -> Tuple[Optional[str], Optional[str]]:
    for filename, system in BUILD_SYSTEM_MARKERS.items():
        candidate = os.path.join(repo_path, filename)
        if os.path.isfile(candidate):
            return system, candidate
    return None, None


def _node_symbol(node, lines: List[str], file_path: str, qual_prefix: str) -> SymbolInfo:
    kind = "class" if isinstance(node, ast.ClassDef) else (
        "async_function" if isinstance(node, ast.AsyncFunctionDef) else "function"
    )
    start = node.lineno - 1
    if getattr(node, "decorator_list", None):
        start = min(start, min(d.lineno for d in node.decorator_list) - 1)
    end = getattr(node, "end_lineno", node.lineno)
    return SymbolInfo(
        name=node.name,
        kind=kind,
        file_path=file_path,
        start_line=start + 1,
        end_line=end,
        code="\n".join(lines[start:end]),
        qualname=f"{qual_prefix}{node.name}",
    )


def extract_symbols(file_path: str) -> Tuple[List[SymbolInfo], List[str]]:
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            source = f.read()
        tree = ast.parse(source)
    except (SyntaxError, OSError, UnicodeDecodeError):
        return [], []

    lines = source.splitlines()
    symbols: List[SymbolInfo] = []
    imports: List[str] = []

    def visit_defs(parent, prefix: str, depth: int) -> None:
        for node in ast.iter_child_nodes(parent):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append(_node_symbol(node, lines, file_path, prefix))
                # nested helper functions stay part of their parent's chunk
            elif isinstance(node, ast.ClassDef):
                symbols.append(_node_symbol(node, lines, file_path, prefix))
                visit_defs(node, f"{prefix}{node.name}.", depth + 1)

    visit_defs(tree, "", 0)

    for node in tree.body:
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name) and t.id.isupper() and len(t.id) > 1:
                    start, end = node.lineno - 1, getattr(node, "end_lineno", node.lineno)
                    symbols.append(
                        SymbolInfo(
                            name=t.id, kind="constant", file_path=file_path, start_line=start + 1, end_line=end,
                            code="\n".join(lines[start:end]), qualname=t.id,
                        )
                    )
    return symbols, imports


def _save(repo_map: RepoMap, signature: str, cache_path: str) -> None:
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    data = dataclasses.asdict(repo_map)
    data["signature"] = signature
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(data, f)


def _load(cache_path: str) -> Tuple[Optional[RepoMap], str]:
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        files = [
            FileInfo(
                path=fi["path"], language=fi["language"], is_test=fi["is_test"],
                symbols=[SymbolInfo(**s) for s in fi.get("symbols", [])], imports=fi.get("imports", []),
            )
            for fi in data.get("files", [])
        ]
        return RepoMap(
            repo_path=data["repo_path"], languages=data["languages"], build_system=data.get("build_system"),
            dependency_manifest=data.get("dependency_manifest"), files=files, test_files=data.get("test_files", []),
            entry_points=data.get("entry_points", []), generated_at=data.get("generated_at", 0.0),
        ), data.get("signature", "")
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        return None, ""


def analyze_repo(repo_path: str, use_cache: bool = True) -> RepoMap:
    repo_path = os.path.abspath(repo_path)
    cache_path = _repo_cache_path(repo_path)
    signature = repo_signature(repo_path)

    if use_cache:
        cached, cached_sig = _load(cache_path)
        if cached is not None and cached_sig == signature:
            return cached

    languages: dict = {}
    files: List[FileInfo] = []
    test_files: List[str] = []
    entry_points: List[str] = []

    for path in iter_py_files(repo_path):
        rel = str(path)
        languages["python"] = languages.get("python", 0) + 1
        symbols, imports = extract_symbols(rel)
        is_test = is_test_file(path, repo_path)
        files.append(FileInfo(path=rel, language="python", is_test=is_test, symbols=symbols, imports=imports))
        if is_test:
            test_files.append(rel)
        if path.name in ("main.py", "app.py", "__main__.py"):
            entry_points.append(rel)

    build_system, manifest = _detect_build_system(repo_path)
    repo_map = RepoMap(
        repo_path=repo_path, languages=languages, build_system=build_system, dependency_manifest=manifest,
        files=files, test_files=test_files, entry_points=entry_points,
    )
    if use_cache:
        _save(repo_map, signature, cache_path)
    return repo_map


if __name__ == "__main__":
    import sys

    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "shop_checkout")
    repo_map = analyze_repo(repo, use_cache=False)
    print(f"repo_path:    {repo_map.repo_path}")
    print(f"languages:    {repo_map.languages}   build: {repo_map.build_system}")
    print(f"files:        {len(repo_map.files)}  ({len(repo_map.test_files)} test files)")
    print(f"symbols:      {len(repo_map.all_symbols())}")
    for s in repo_map.all_symbols()[:12]:
        print(f"  - {s.kind:14s} {s.qualname:32s} {os.path.relpath(s.file_path, repo_path)}:{s.start_line}-{s.end_line}")
