"""EXECUTION GROUNDING -- turn the baseline test run into retrieval evidence.

The idea: the baseline run (needed anyway to know which failures pre-exist) is
free, exact information about where the repo is broken. Instead of guessing
the location of the bug only from the issue's wording (embeddings / BM25 over
code), we:

  1. pick the failing test(s) the issue is about, by matching the issue text
     against each failing test's name, source and error message
     (lexical overlap + embedding cosine, no LLM call);
  2. read their tracebacks -- the innermost non-test frame is the code that
     raised -- and, for plain assertion failures, the repo symbols the test
     calls ("code under test");
  3. hand those suspects to retrieval as the highest-weight retriever and use
     the target tests later as the verifier's pass criterion
     ("these tests must flip from FAILED to PASSED").

Cost: zero LLM tokens. It fixes the two things pure semantic retrieval is bad
at (vocabulary mismatch between issue and code; ranking tests above source),
and it turns "no new failures" into the much stronger "target tests now pass".

Runnable standalone:
    python -m app.grounding <repo_path> "<issue text>"
"""

import math
import os
import re
from collections import Counter
from typing import Dict, List, Optional, Tuple

from app import testresults
from app.textutil import tokenize
from app.models import Evidence, IssueSpec, RepoMap, SymbolInfo, TestResult
from app.retrieval.structural import called_names

MIN_SCORE = 0.15  # below this nothing is credibly about the issue
MIN_MARGIN_ABS = 0.06  # the best test must lead the runner-up by at least this ...
MIN_MARGIN_REL = 0.12  # ... and by this fraction of its own score
CLOSE_FRACTION = 0.85  # extra targets must score within this fraction of the best
_NUM_RE = re.compile(r"(?<![\w.])-?\$?\d+(?:\.\d+)?")
_EXC_NAME_RE = re.compile(r"\b[A-Z][A-Za-z0-9]*(?:Error|Exception)\b")


def _func_name(test_id: str) -> str:
    return re.sub(r"\[.*\]$", "", test_id.split("::")[-1])


def _find_symbol(repo_map: RepoMap, name: str, path_hint: str = "") -> Optional[SymbolInfo]:
    cands = [s for s in repo_map.all_symbols() if s.name == name]
    if path_hint:
        hinted = [s for s in cands if s.file_path.replace("\\", "/").endswith(path_hint)]
        cands = hinted or cands
    return cands[0] if cands else None


def _test_doc(test_id: str, failure: str, repo_map: RepoMap) -> str:
    fn = _func_name(test_id)
    module = test_id.split("::")[0]
    sym = _find_symbol(repo_map, fn, module + ".py")
    return f"{fn} {sym.code if sym else ''} {testresults.error_line(failure)}"


def _semantic_scores(query: str, docs: Dict[str, str]) -> Dict[str, float]:
    try:
        from app.retrieval import semantic

        emb = semantic.get_embedder()
        ids = list(docs)
        vecs = emb.encode([query] + [docs[i][:1200] for i in ids], normalize_embeddings=True)
        q = vecs[0]
        return {tid: float(q @ vecs[i + 1]) for i, tid in enumerate(ids)}
    except Exception:
        return {tid: 0.0 for tid in docs}


def _text_scores(issue: IssueSpec, failing: Dict[str, str], repo_map: RepoMap) -> Dict[str, float]:
    """Signal 1: the issue vs the failing test's own name / source / error (lexical overlap + embedding cosine)."""
    docs = {tid: _test_doc(tid, txt, repo_map) for tid, txt in failing.items()}
    q_text = f"{issue.raw_text} {issue.problem_statement} {issue.expected_behavior} {issue.observed_behavior}"
    q_tokens = set(tokenize(q_text))
    if not q_tokens or not docs:
        return {tid: 0.0 for tid in docs}

    doc_tokens = {tid: set(tokenize(d)) for tid, d in docs.items()}
    df: Counter = Counter()
    for toks in doc_tokens.values():
        df.update(toks)
    n = len(docs)
    idf = {t: math.log(1 + (n + 1) / (df.get(t, 0) + 0.5)) for t in q_tokens | set(df)}
    q_weight = sum(idf[t] for t in q_tokens) or 1.0

    sem = _semantic_scores(q_text, docs)
    scores: Dict[str, float] = {}
    for tid, toks in doc_tokens.items():
        # the test NAME is the strongest, most intentional signal: weight its tokens double
        name_toks = set(tokenize(_func_name(tid)))
        lex = sum(idf[t] * (2.0 if t in name_toks else 1.0) for t in q_tokens & toks) / q_weight
        lex = min(1.0, lex)
        sem_n = max(0.0, min(1.0, (sem[tid] - 0.10) / 0.50))
        scores[tid] = round(0.55 * lex + 0.45 * sem_n, 4)
    return scores


def _code_scores(issue: IssueSpec, failing: Dict[str, str], repo_map: RepoMap) -> Dict[str, float]:
    """Signal 2: the issue vs the SOURCE CODE the failing test exercises.

    Tests are often terse, but the code under test uses the same domain words an issue
    reporter uses ("product", "cart", "countdown"). For each failing test, take the code it
    reaches (traceback frames + symbols it calls) and score it against the issue with BM25
    over all non-test symbols, normalised to the best symbol in the repo. Classes are ignored
    when a function was found: a class chunk contains every method and would match everything.
    """
    from app.retrieval.lexical import _bm25_scores

    test_paths = {f.path for f in repo_map.files if f.is_test}
    src = [s for s in repo_map.all_symbols() if s.file_path not in test_paths and s.kind != "constant"]
    q_tokens = tokenize(f"{issue.raw_text} {issue.problem_statement} {issue.observed_behavior}")
    if not src or not q_tokens:
        return {tid: 0.0 for tid in failing}
    docs = [tokenize(f"{s.qualname or s.name} {s.qualname or s.name} {s.code}") for s in src]
    bm = _bm25_scores(q_tokens, docs)
    top = max(bm) or 1.0
    rel = {(s.file_path, s.qualname or s.name): b / top for s, b in zip(src, bm)}
    kind = {(s.file_path, s.qualname or s.name): s.kind for s in src}

    out: Dict[str, float] = {}
    for tid, txt in failing.items():
        sus = _suspects_for_test(tid, txt, repo_map)
        keys = [(str(x["file"]), str(x["symbol"])) for x in sus]
        funcs = [k for k in keys if kind.get(k) != "class"]
        use = funcs or keys
        out[tid] = max((rel.get(k, 0.0) for k in use), default=0.0)
    return out


def _literal_bonus(issue: IssueSpec, failure: str) -> float:
    """Signal 3 (observed behaviour): literals the reporter quotes that also appear in the
    failing test's actual error line -- an exception name ("ZeroDivisionError") or a wrong value
    ("shows as 7" vs `assert 7 == 4`). Small, capped, and only from the failure's E-lines."""
    e_lines = "\n".join(l for l in (failure or "").splitlines() if l.lstrip().startswith("E"))
    if not e_lines:
        return 0.0
    q = f"{issue.raw_text} {issue.observed_behavior}"
    hits = len(set(_EXC_NAME_RE.findall(q)) & set(_EXC_NAME_RE.findall(e_lines)))
    q_nums = {n.lstrip("$") for n in _NUM_RE.findall(q) if n.lstrip("-$")}
    e_nums = {n.lstrip("$") for n in _NUM_RE.findall(e_lines)}
    hits += len(q_nums & e_nums)
    return min(0.25, 0.12 * hits)


def score_failing_tests(issue: IssueSpec, failing: Dict[str, str], repo_map: RepoMap) -> Dict[str, float]:
    """Relevance of each failing test to the issue, 0..1: blend of the test-side and code-side signals."""
    text = _text_scores(issue, failing, repo_map)
    code = _code_scores(issue, failing, repo_map)
    scores: Dict[str, float] = {}
    for tid in failing:
        c = code.get(tid, 0.0)
        base = 0.5 * text[tid] + 0.5 * c if c > 0 else 0.8 * text[tid]
        scores[tid] = round(min(1.0, base + _literal_bonus(issue, failing[tid])), 4)
    return scores


def _suspects_for_test(test_id: str, failure: str, repo_map: RepoMap) -> List[Dict[str, object]]:
    root = repo_map.repo_path
    suspects: List[Dict[str, object]] = []
    seen = set()

    def add(sym: SymbolInfo, why: str, weight: float) -> None:
        key = (sym.file_path, sym.qualname or sym.name)
        if key in seen:
            return
        seen.add(key)
        suspects.append({"file": sym.file_path, "symbol": sym.qualname or sym.name, "line": sym.start_line, "why": why, "weight": weight})

    # 1) non-test frames of the traceback; innermost (last) = where it actually blew up
    frames = testresults.extract_frames(failure)
    src_frames = []
    for file, line, func in frames:
        abs_path = os.path.normpath(os.path.join(root, file))
        info = repo_map.file_info(abs_path) or next(
            (f for f in repo_map.files if f.path.replace("\\", "/").endswith(file.replace("\\", "/"))), None
        )
        if info is not None and not info.is_test:
            src_frames.append((info, line, func))
    for rank, (info, line, func) in enumerate(reversed(src_frames)):
        containing = [s for s in info.symbols if s.start_line <= line <= s.end_line and s.kind != "constant"]
        if containing:
            sym = min(containing, key=lambda s: s.end_line - s.start_line)  # innermost enclosing def
            add(sym, "innermost traceback frame" if rank == 0 else "caller in traceback", 1.0 - 0.1 * rank)

    # 2) assertion failures: the code under test = repo symbols the failing test calls
    fn = _func_name(test_id)
    tsym = _find_symbol(repo_map, fn, test_id.split("::")[0] + ".py")
    if tsym is not None:
        by_name: Dict[str, List[SymbolInfo]] = {}
        for s in repo_map.all_symbols():
            info = repo_map.file_info(s.file_path)
            if info is not None and not info.is_test and s.kind != "constant":
                by_name.setdefault(s.name, []).append(s)
        for name in sorted(called_names(tsym.code)):
            for s in by_name.get(name, []):
                add(s, f"called by failing test {fn}", 0.9 if not src_frames else 0.6)
    return sorted(suspects, key=lambda d: -float(d["weight"]))


def build_evidence(
    issue: IssueSpec,
    baseline: TestResult,
    repo_map: RepoMap,
    user_targets: Optional[List[str]] = None,
) -> Evidence:
    failing = {tid: baseline.failure_text.get(tid, "") for tid, o in baseline.test_outcomes.items() if o in ("FAILED", "ERROR")}
    ev = Evidence()
    if not failing:
        return ev

    if user_targets:
        chosen = [t for t in failing if any(u == t or u in t for u in user_targets)]
        if chosen:
            ev.targets, ev.confidence, ev.user_supplied = chosen, 1.0, True
            ev.selection_scores = {t: 1.0 for t in chosen}

    if not ev.targets:
        scores = score_failing_tests(issue, failing, repo_map)
        ev.selection_scores = scores
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        best_id, best = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        if best >= MIN_SCORE:
            sus_best = {(str(x["file"]), str(x["symbol"])) for x in _suspects_for_test(best_id, failing[best_id], repo_map)}
            # tests that are about the same code as the best one are co-targets (one bug, several tests)
            group = [best_id]
            rivals = []
            for tid, sc in ranked[1:]:
                if sc < max(best * CLOSE_FRACTION, MIN_SCORE):
                    continue
                sus = {(str(x["file"]), str(x["symbol"])) for x in _suspects_for_test(tid, failing[tid], repo_map)}
                (group if sus & sus_best else rivals).append(tid)
            others = [scores[t] for t, _ in ranked[1:] if t not in group]  # everything not about the same code
            lead = best - max(others, default=0.0)
            if lead >= max(MIN_MARGIN_ABS, MIN_MARGIN_REL * best):
                ev.targets = group
                ev.confidence = best
            else:
                ev.ambiguous = [best_id] + rivals or [best_id, ranked[1][0]]

    if ev.targets:
        ev = refresh_evidence(ev, baseline.failure_text, repo_map)
    return ev


def refresh_evidence(ev: Evidence, failure_text: Dict[str, str], repo_map: RepoMap, extra_ids: Optional[List[str]] = None) -> Evidence:
    """(Re)derive suspects + digest from the CURRENT failure text of the target (and extra) tests."""
    ids = list(dict.fromkeys(list(ev.targets) + list(extra_ids or [])))
    suspects: List[Dict[str, object]] = []
    for tid in ids:
        suspects.extend(_suspects_for_test(tid, failure_text.get(tid, ""), repo_map))
    merged: Dict[Tuple[str, str], Dict[str, object]] = {}
    for s in suspects:
        key = (str(s["file"]), str(s["symbol"]))
        if key not in merged or float(s["weight"]) > float(merged[key]["weight"]):
            merged[key] = s
    ev.suspects = sorted(merged.values(), key=lambda d: -float(d["weight"]))[:6]
    ev.digest = testresults.failure_digest(failure_text, ids)
    first = next((failure_text[t] for t in ids if failure_text.get(t)), "")
    ev.error_line = testresults.error_line(first)
    return ev


if __name__ == "__main__":
    import sys

    from app import sandbox
    from app.repo_analyzer import analyze_repo

    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "shop_checkout")
    text = sys.argv[2] if len(sys.argv) > 2 else "Checking out with an empty cart crashes with a ZeroDivisionError."
    rm = analyze_repo(repo, use_cache=False)
    base = sandbox.run_baseline(repo, "cli")
    spec = IssueSpec(raw_text=text, problem_statement=text, expected_behavior="", observed_behavior=text)
    ev = build_evidence(spec, base, rm)
    print("targets:    ", ev.targets, f"(confidence {ev.confidence:.2f})")
    print("scores:     ", ev.selection_scores)
    for s in ev.suspects:
        print("suspect:    ", os.path.relpath(str(s["file"]), repo), s["symbol"], "--", s["why"])
    print("error line: ", ev.error_line)
    sandbox.cleanup_workdir(base.workdir)
