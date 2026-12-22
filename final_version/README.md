# Adaptive Repo-Aware AI Agent — live, execution-grounded pipeline

Give it a repository and a bug description in plain English. It finds the code,
writes a minimal patch, proves the patch works by running your tests in a
sandbox, and commits it on its own git branch — and **every step is visible in
the browser while it happens**, including the model's patch streaming in token
by token.

```bash
pip install -r requirements.txt          # from final_version/
uvicorn app.main:app --reload            # then open http://127.0.0.1:8000/
```

API keys go in a `.env` (searched upward): `GeminiAPI`, `GroqAPI`. No key? Pick
the **offline mock** provider in the UI — it replays the catalog's answer key so
the whole pipeline runs with zero tokens.

## The UI

* **Scenarios** — 19 seeded bugs in 4 repos (flat module, package with classes,
  a cross-file bug, string utilities), easy → hard, several with issue wording
  deliberately unlike the code's vocabulary. Click one, press Run.
* **Custom issue** — pick a repo (or give a path to your own), write the bug in
  your own words, optionally name the target test, choose provider / attempts /
  token budget. Your repo is **copied** to a workspace by default; tick the box
  to apply the fix in place.
* **Pipeline strip + timeline** — each stage lights up as it runs, with its
  duration and a one-line result; click a card for its detail (grounding scores,
  retrieval ranks, test results, failure diagnosis).
* **Inspector** — *Live code* (model output streaming, plus the exact prompt),
  *Diff*, *Retrieval* (which retriever found what, fused ranks), *Tests*
  (before/after matrix, ★ = target test), *LLM calls* (every prompt/response,
  tokens, latency), *Events*, *Report* (verdict, tokens, answer-key check).
* **History** — every run is saved with its full event log; click to replay it.
  Deep link: `/#run=<run_id>` (add `&fast` to skip the delays).

## The pipeline

```
workspace → 1 issue → 2 analyze → 3 baseline → 4 ground → 5 retrieve → 6 plan
          → loop: 7 code → 8 verify → ( 9 confirm | diagnose → repair ) → 10 promote → 11 git → 12 report
```

| Stage | What it does | LLM tokens |
|---|---|---|
| issue | extracts expected vs. observed behaviour | ~300 |
| analyze | AST symbol map: functions, `Class.method`, module-level constants | 0 |
| baseline | runs the suite once, before any change (JUnit XML, not stdout regex) | 0 |
| **ground** | picks the failing test the issue is about; reads its traceback and calls to find suspect code | 0 |
| retrieve | grounded + semantic + BM25 + call-graph + import-graph + test-aware, fused by weighted RRF, packed to a char budget | 0 |
| plan | built from the evidence when grounding succeeded; LLM only when it did not | 0 – 600 |
| code | model returns SEARCH/REPLACE edit blocks, applied to the file on disk | ~150–400 out |
| verify | sandbox run + verifier (below) | 0 |
| diagnose / repair | classify the failure from the tests that matter, refresh evidence, widen retrieval, show the model its failed patch | 0 |
| promote / git | only a verified patch is written; branch + commit of just the changed files; push + PR if a token is set | 0 |

### What counts as success (the verifier)
A patch passes only if: the test run was healthy (not timeout / collection
error); nothing outside the baseline failures fails; no previously-passing test
vanished or was skipped; and **every target test now passes**. If no target test
could be identified the result is labelled **UNVERIFIED** — never "verified".

### Guardrails (code, not prompts)
Path stays inside the repo · Python files only · `ast.parse` · **existing tests
and `conftest.py`/ini/CI files cannot be edited** · no existing function/class may
silently disappear · patch size cap · all-or-nothing writes · iteration, wall-clock
**and token** budgets · API keys scrubbed from the test subprocess environment.

## What is novel here (and why it earns its place)

1. **Execution-grounded retrieval.** The baseline run is free, exact evidence of
   where the repo is broken. The issue is matched to a failing test (name +
   source + the *code it exercises* + literals like exception names/values
   against the real error line), the traceback's innermost frames and the test's
   calls become suspects, and those get the highest retrieval weight. It also
   gives the verifier its pass criterion. It abstains rather than guess when two
   unrelated tests tie.
2. **Adaptive compute.** Grounding replaces the LLM router, usually the LLM
   planner, and every retry re-plan. A typical fix is 2 LLM calls and ≈2k tokens
   (a real Gemini run on a cross-file bug: 1,624 in + 266 out).
3. **Search/replace edits** instead of whole-file rewrites: tiny outputs, minimal
   diffs by construction, no dropped code, works on large files; a bad edit costs
   one precise error message, not a rewrite.
4. **Retries carry evidence:** the failed patch and only the failing target's
   traceback go back to the model (the old version sent whole pytest output and
   never showed the model its own previous patch).

Measured on the 19-bug catalog with the offline hashing embedder (this machine
cannot load sentence-transformers): grounding picks the correct target test for
14, abstains on 5, and is wrong on 0 (the first, naive scoring got 11 right).
The scripted-model run fixes 19/19 and exercises the retry paths
(`target_not_fixed`, `regression`, `format_error`). These numbers are on a
small, self-written catalog — they show the machinery works, not a benchmark.

## Sandbox
`SANDBOX_MODE=auto|docker|local` (default `auto`). Docker mode builds one cached
image per `requirements.txt`, bind-mounts the staged copy and runs with
`--network none`, dropped capabilities, memory/CPU/pid limits. `auto` falls back
to a local subprocess **with a visible warning**; `docker` refuses to fall back.
The Docker path is implemented but was not exercised on the development machine
(no daemon running) — test it before trusting it.

## Configuration
| Variable | Default | |
|---|---|---|
| `GeminiAPI`, `GroqAPI` | – | provider keys |
| `LLM_PROVIDER` | `auto` | `auto` / `gemini` / `groq` / `mock` (UI can override per run) |
| `SANDBOX_MODE` | `auto` | see above |
| `PLANNER_MODE` | `auto` | `always` also re-plans with the LLM on retries; `never-llm` |
| `MAX_CONCURRENT_RUNS` | `2` | extra runs queue |
| `GIT_HOST_TOKEN` | – | enables push + PR |

## API
`GET /api/health` · `GET /api/scenarios` · `POST /api/runs` → `{run_id}` ·
`GET /api/runs/{id}/stream` (SSE) · `GET /api/runs/{id}` · `POST /api/runs/{id}/cancel` ·
`GET /api/runs` · fixtures: `/api/fixtures/{name}/files`. Legacy: `POST /resolve-issue`, `GET /report/{id}`.
Interactive docs at `/docs`.

## Layout
```
app/  events.py llm_client.py mock_llm.py guardrails.py sandbox.py testresults.py
      repo_analyzer.py grounding.py retrieval/ planning_agent.py coding_agent.py
      regression.py failure_analyzer.py adaptive_repair.py git_integration.py
      report.py orchestrator.py runs.py scenarios.py main.py
web/  index.html style.css app.js          # served by the same FastAPI app
fixtures/ shop_checkout library_lending bank_pkg text_toolkit   # never modified
scenarios/catalog.json                     # bugs, issue texts, answer keys
data/ runs/ (saved runs + events)  workspaces/ (disposable copies)
tests/test_stages.py                       # 45 tests; RUN_ALL_SCENARIOS=1 runs all 19 end to end
```

## Known limits
* Python repos with pytest only. Whole-repo test runs (no test selection), so
  slow suites mean slow iterations.
* Verification is only as good as the suite: with no failing test that matches
  the issue the result is UNVERIFIED by design.
* Grounding quality depends on the embedder; without sentence-transformers the
  hashing fallback matches words, not meaning.
* Docker path untested here; push/PR path untested (needs a real remote + token).
* The first-party catalog is small and self-authored; use SWE-bench-style data
  for a real benchmark.
