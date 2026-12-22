# Architecture

How the system works, why it is built this way, and where to change it. Read
this before touching code. Per-file detail is in `LAYERS_AND_FILES.md`; adding
new capabilities is in `EXTENSIBILITY.md`.

---

## 1. What the system does

Input: a **repository** (Python, pytest) and a **bug description** in plain English.
Output: a **verified patch** committed on its own git branch, plus a complete,
replayable record of everything that happened.

Three ideas drive the design:

1. **Evidence before guessing.** The test suite is run *first*. Its failures tell
   us where the repo is broken, which test the issue is about, and later what
   "fixed" means. (execution grounding)
2. **Tokens are the scarce resource.** Everything that can be done without an LLM
   is done without one; the LLM only writes the patch, as tiny edits.
3. **Nothing is hidden.** Every stage, prompt, token and test result is emitted
   as an event and streamed to the browser.

---

## 2. System view

```
 Browser (web/)                         FastAPI (app/main.py)                     Worker thread (one per run)
 ──────────────                         ──────────────────────                    ───────────────────────────
 index.html / app.js ── POST /api/runs ─▶ runs.start_run() ──spawns──▶ runs._worker ▶ orchestrator.resolve_issue
        ▲                                       │                                         │
        │  SSE  GET /api/runs/{id}/stream       │ RunChannel (events.py)  ◀── emit() ─────┘ every layer
        └───────────────────────────────────────┘   in-memory event list + Condition
                                                    └─ at run end: saved to data/runs/{id}.json (with all events)
```

* **One run = one thread** (`runs._worker`), gated by a semaphore
  (`MAX_CONCURRENT_RUNS`, default 2). Extra runs wait in state `queued`.
* **The event bus is a `contextvars.ContextVar`** holding the run's `RunChannel`.
  Any module calls `events.emit(...)`/`events.stage(...)` without being passed a
  channel; with no active channel (unit tests, CLI) the calls are no-ops.
  Threads you spawn yourself do **not** inherit the context — capture
  `events.current()` and wrap with `events.use_channel(ch)` (see
  `sandbox._run_local`'s reader thread).
* **SSE**: the stream endpoint loops on `RunChannel.wait_for(after, timeout)`
  (a `threading.Condition`), emitting `id: <seq>` frames and a keep-alive every
  15 s. Reconnect with `?after=<last seq>`.
* **Replay**: a finished run's full event list is in its JSON report; the UI
  feeds the same events through the same reducer (`web/app.js: apply()`).
* **Token accounting** is per run (stored on the `RunChannel`), so concurrent
  runs don't corrupt each other.

---

## 3. The pipeline

```
workspace → 1 issue → 2 analyze → 3 baseline → 4 ground → 5 retrieve → 6 plan
          → LOOP (≤ max_iterations, ≤ token budget)
               7 code → 8 verify ─ pass ─▶ 9 confirm ─ pass ─▶ 10 promote ─▶ break
                              └─ fail ─▶ diagnose → repair ─▶ next iteration
          → 11 git → 12 report
```

Stage ids (used in events and the UI): `workspace issue analyze baseline ground
retrieve plan code verify regress diagnose repair promote git`.

| # | Stage | File | Input → Output | LLM |
|---|---|---|---|---|
| – | workspace | `scenarios.make_workspace` | repo path → disposable copy (git-initialised) | no |
| 1 | issue | `issue_understanding.parse_issue` | text → `IssueSpec` | 1 small call |
| 2 | analyze | `repo_analyzer.analyze_repo` | path → `RepoMap` | no |
| 3 | baseline | `sandbox.run_baseline` | repo → `TestResult` (per-test outcomes + tracebacks) | no |
| 4 | ground | `grounding.build_evidence` | issue + baseline → `Evidence` (target tests, suspects) | no |
| 5 | retrieve | `retrieval.retrieve_context` | issue + evidence → `RankedContext` | no |
| 6 | plan | `planning_agent.create_repair_plan` | context → `RepairPlan` | only if evidence is weak |
| 7 | code | `coding_agent.generate_patch` | plan + context (+ previous attempt) → `Diff` | 1 call |
| 8 | verify | `sandbox.run_in_sandbox` + `regression.evaluate_against_baseline` | diff → `RegressionResult` | no |
| 9 | confirm | `regression.run_regression` | same diff, fresh copy → verdict | no |
| – | diagnose | `failure_analyzer.analyze_failure` | result → `FailureInfo` | no |
| – | repair | `adaptive_repair.plan_next_iteration` | failure → new plan/context | no (default) |
| 10 | promote | `guardrails.validate_and_write_diff` | verified diff → real repo | no |
| 11 | git | `git_integration.generate_pr` | diff → branch, commit, (push, PR) | no |
| 12 | report | `report.build_report` + `orchestrator` | everything → `RunReport` JSON | no |

`orchestrator._pipeline()` is the only place that sequences stages. Each stage
is wrapped in `with events.stage(id, title, iteration=…) as s:`; set
`s.summary` (one line on the card), `s.data` (detail payload), and optionally
`s.status`.

### Typical LLM usage
Success on attempt 1 with grounding: **issue (≈300 tok) + code (≈1.5k in / 150 out)**.
Each extra attempt adds one more coding call. Measured example (real Gemini, a
cross-file bug): 1,624 in + 266 out tokens, 2 calls.

---

## 4. Data contracts (`app/models.py`)

All stages communicate through dataclasses — never loose dicts.

| Class | Produced by | Key fields |
|---|---|---|
| `IssueSpec` | issue | `raw_text, problem_statement, expected_behavior, observed_behavior, acceptance_criteria, issue_type`; `query_text()`, `slug()` |
| `SymbolInfo` / `FileInfo` / `RepoMap` | analyze | symbols with `qualname` (`Account.withdraw`), kinds `function/async_function/class/constant`, `is_test` |
| `TestResult` | sandbox | `test_outcomes{id→PASSED/FAILED/ERROR/SKIPPED}`, `failure_text{id→traceback}`, `status` (`ok/timeout/infra_error/rejected`), `sandbox` (`local/docker`) |
| `Evidence` | ground | `targets`, `confidence`, `selection_scores`, `suspects[{file,symbol,why,weight}]`, `error_line`, `digest`, `ambiguous`; `.strong` |
| `CodeChunk` | retrievers | `symbol_name, code, start/end_line, score, sources[], ranks{}, role(source/test), reason` |
| `RankedContext` | retrieve | `chunks, file_contents (full text, diff base), views (what the LLM sees), read_only, evidence, repo_root` |
| `RepairPlan` | plan | `root_cause_hypothesis, steps, test_strategy, confidence, source (llm/grounded)` |
| `Diff` | code | `files_changed{abs path→full new text}, unified_diff, summary, edits` |
| `RegressionResult` | verify | `passed, verified, reason, fixed_tests, new_failures, lost_tests, targets, targets_unfixed` |
| `FailureInfo` | diagnose | `category, failing_tests, error_type, offending_symbol, detail` |
| `RunReport` | report | everything + `verdict (verified/unverified/failed)`, `failure_reason`, `attempts[]`, `events[]` |

Test ids are `module/path::test_name` built from JUnit `classname` + `name`
(`testresults.make_id`) — stable across the baseline and each attempt.

---

## 5. Layer details

### 5.1 Events (`events.py`)
Event envelope: `{seq, t (seconds since run start), type, stage, level, message, data{}}`.

| type | emitted by | `data` highlights |
|---|---|---|
| `run.queued` / `run.start` / `run.end` | runs / orchestrator | start: config; end: verdict, tokens, final diff, git |
| `stage.start` / `stage.end` | `events.stage` | end: `outcome` (ok/failed/error/cancelled/skipped), `duration`, stage payload |
| `iteration.start` | orchestrator | `iteration, retry, tokens_used, token_budget` |
| `llm.start` | llm_client | `call_id, purpose, prompt (full), est_input_tokens` |
| `llm.chunk` / `llm.reset` | llm_client | streamed text batch / clear (fallback after partial output) |
| `llm.end` | llm_client | provider, model, tokens, seconds, full text, running `usage` |
| `patch.proposed` | orchestrator | `files, unified_diff, edits` |
| `test.line` | sandbox | one pytest `-v` result line (≤ 300 per run) |
| `tests.result` | orchestrator | verdict + per-test `outcomes` (feeds the Tests matrix) |
| `log` | anywhere | `level` info/warn/error — warnings show as notes on the running stage |

**Gotcha:** `emit()` has parameters named `type, stage, message, level`. Payload
keys with those names are auto-suffixed with `_` by `events._safe` (this once
crashed the git stage — `GitResult.message`). Every payload string is capped at
24,000 chars.

### 5.2 LLM layer (`llm_client.py`, `mock_llm.py`)
* `call_llm(prompt, purpose)` → `LLMResult(text, provider, model, input_tokens, output_tokens)`.
* Provider chain per run: `mode` = per-run `meta["provider"]` or env `LLM_PROVIDER`
  (`auto | gemini | groq | mock`). `auto` = Gemini models in `GEMINI_MODELS`, then Groq.
* Streaming: `_Streamer` batches chunks (≥48 chars or 120 ms) into `llm.chunk`
  events and checks the cancel flag on each chunk.
* Each failed hop is logged as a warning (`model X failed … → trying Y`) — fallback is never silent.
* No temperature is set for Gemini (Gemini 3 models are meant to run at default);
  Groq uses 0.1 and `max_tokens=4096`.
* **mock**: `mock_llm.complete(prompt)` recognises the prompt type by a marker
  phrase (“issue-understanding stage”, “planning stage”, “coding stage”) and the
  scenario by its issue text; answers from `scenarios/catalog.json → mock`.
  If you rename those prompt phrases, update `mock_llm`.

### 5.3 Workspaces & scenarios (`scenarios.py`, `runs.py`)
* `fixtures/<name>/` is **never modified**. A run in `workspace` mode copies it
  to `data/workspaces/<run_id>`, `git init`s it with one commit, and works there.
  Only the newest 12 workspaces are kept (`KEEP_WORKSPACES`).
* `mode="in_place"` (custom repo paths only) applies the verified patch to the
  user’s own repo. Fixtures are always forced to `workspace`.
* `catalog.json`: `{fixtures{}, scenarios[{id, fixture, title, difficulty, tags,
  issue_text, expected_targets, answer_key{file,symbol,explanation}, mock{edits,
  wrong, bad_search}}]}`. `public_catalog()` hides `mock` from the UI.

### 5.4 Repo analysis (`repo_analyzer.py`)
One AST pass per `.py` file (skipping `__pycache__`, `.git`, `venv`, `data`, …).
* Symbols: top-level functions, classes, methods (qualified `Class.method`),
  and module-level `UPPER_CASE` constants (so config bugs are visible).
  Nested functions stay inside their parent’s chunk. Decorators are included.
* `is_test_file`: filename `test_*.py`/`*_test.py` or a `tests/`/`test/` directory.
* `repo_signature(path, content=False)`: hash of (path, size, mtime) — or file
  contents when `content=True`. It drives the RepoMap cache and the vector
  index key, and notices deleted files.
* Workspace runs skip the RepoMap cache (`use_cache=False`).

### 5.5 Sandbox (`sandbox.py`, `testresults.py`)
Every test run happens in `stage_repo()`’s temp copy — never the real repo.
* A `.sandbox_pytest.ini` is written into the copy (`junit_family=xunit2`,
  `pythonpath=.`, no cache provider) and used with `-c` so a repo’s own
  `pytest.ini` cannot change how results are produced.
* Command: `python -m pytest -c <ini> --rootdir . -v --tb=short --junitxml=.sandbox_junit.xml .`
* **Results come from the JUnit XML.** `status`:
  `ok` (exit 0/1, XML parsed, ≥1 test) · `timeout` · `infra_error` (collection
  error, crash, no tests) · `rejected` (guardrails refused the diff before running).
  Only `ok` can ever pass the verifier.
* Modes (`SANDBOX_MODE`): `auto` (Docker if reachable else local + warning),
  `docker` (never falls back), `local`. Docker: one cached image per
  `requirements.txt` hash, staged copy bind-mounted at `/repo`, network off,
  `cap_drop=ALL`, `no-new-privileges`, 512 MB, 1 CPU, 256 pids.
  **The Docker path has not been exercised on the dev machine.**
* Local mode scrubs env vars matching `KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|API`.
* Timeout default 120 s (`DEFAULT_SANDBOX_TIMEOUT_SECONDS`); the process is killed on timeout.

### 5.6 Execution grounding (`grounding.py`) — the novel layer
Goal: decide *which failing test the issue is about* and *what code that test exercises*.

**Target selection** (`score_failing_tests`), per failing test, 0…1:
```
text  = 0.55 * lexical_overlap(issue tokens, test name×2 + test source + error line)   # IDF-weighted
      + 0.45 * embedding_cosine(issue, test text)  (rescaled (cos-0.10)/0.50, clamped)
code  = BM25 relevance of the SOURCE the test exercises (traceback frames + symbols it calls)
        vs the issue, normalised to the best symbol in the repo (classes ignored if a function exists)
score = 0.5*text + 0.5*code            (0.8*text if no suspect code was found)
        + literal_bonus                (≤ 0.25: +0.12 per exception name / number the issue quotes
                                        that also appears in the test's real "E " error lines)
```
**Decision** (`build_evidence`): best must be ≥ `MIN_SCORE` (0.15) and lead every
test *not about the same code* by ≥ `max(MIN_MARGIN_ABS 0.06, MIN_MARGIN_REL 0.12 × best)`.
Tests within `CLOSE_FRACTION` (0.85) of the best **and sharing suspects** become
co-targets (one bug, several tests). Otherwise it **abstains** (`Evidence.targets == []`,
`ambiguous` lists the tied candidates) → result can only be UNVERIFIED. A wrong pick is
worse than abstaining: the verifier would then demand the wrong test pass.
A user-supplied target (API `targets`) overrides scoring (confidence 1.0).

**Suspects** (`_suspects_for_test`): (a) non-test traceback frames → the smallest
enclosing symbol, innermost = weight 1.0, callers −0.1 each; (b) for assertion
failures, repo symbols the test calls (weight 0.9, or 0.6 if (a) found any).
`refresh_evidence()` recomputes suspects/digest from *new* failure text — used by
adaptive repair.

### 5.7 Retrieval (`retrieval/`)
Retrievers (all local, 0 tokens): `grounded`, `semantic`, `lexical`, `structural`,
`dependency`, `test_aware`. Router (`router.py`) is a regex classifier
(`stack_trace | behavioral | refactor`) choosing the set; `grounded` is prepended
when evidence has suspects.

**Fusion** (`fuse`): weighted Reciprocal Rank Fusion — only ranks are used, because
cosine, BM25 and graph scores aren’t comparable:
`score = Σ weight / (60 + rank)`; weights `grounded 2.0, semantic 1.0, lexical 0.8,
structural 0.7, test_aware 0.5, dependency 0.4`; normalised so the top = 1.0.
Chunks are keyed by `(file, start_line)`.

**Selection**: top `top_k` (6) *source* chunks + ≤ 2 *test* chunks (target tests first).
Test chunks are **read-only context** (the guardrails forbid editing them).

**Packing** (`pack_context`): per source file, whole file if ≤ 7,000 chars and the
14,000-char budget allows, else a header (first ≤ 25 lines) + exact excerpts of the
retrieved symbols. `file_contents` keeps full text (diff base); `views` is what the
LLM sees. This is the main lever on input tokens.

**Semantic index** (`semantic.py`): ChromaDB collection named by a **content hash** of
the repo (+ embedder suffix `_st`/`_hx`) → identical copies share an index, any edit
makes a new one; old ones are pruned (keep 24). Vectors are cached in
`data/embed_cache.sqlite3` keyed by `sha1(embedder + text)`, so changing one function
re-embeds only that function. Embedding text is identifier-expanded
(`Account.apply_interest -- account apply interest -- in bank/accounts.py`). Metadata stores
**relative** paths, re-anchored at query time.
**Embedder fallback:** if `sentence-transformers` fails to load (torch/transformers
mismatch, offline first run), `HashingEmbedder` (signed feature hashing of
identifier tokens, bigrams and char-trigrams, 384-d) is used and a warning is logged.
Health endpoint and UI show which is active.

### 5.8 Planning (`planning_agent.py`)
`PLANNER_MODE=auto`: if `Evidence.strong` (targets **and** suspects) and this is not a
retry, build the plan from evidence (`source="grounded"`, 0 tokens). Else one LLM call
returning JSON (root cause, steps, test strategy, `confidence`, `needs_retrieval_retry`,
`rewritten_query`). `confidence < 0.4` forces one retrieval retry — enforced in code,
not trusted from the model. `always` also re-plans on retries; `never-llm` never calls the LLM.

### 5.9 Coding (`coding_agent.py`)
The prompt contains: the issue (raw text if ≤ 700 chars), hypothesis, steps, the
**target failing tests’ compact traceback digest**, packed code (marked
`editable` / `READ-ONLY test context`), on retries a `PREVIOUS ATTEMPT` block (previous
diff ≤ 1,800 chars + why it failed ≤ 1,300 chars), rules, and the format.

Response format (Aider-style):
```
SUMMARY: <one sentence>

FILE: relative/path.py
<<<<<<< SEARCH
exact existing lines
=======
replacement lines
>>>>>>> REPLACE
```
`parse_edits` → `{path: [(search, replace)]}`; `build_diff` applies to the file **on disk**:
exactly-one match required; falls back to whitespace-tolerant line matching; otherwise
raises `PatchApplyError` with the closest real lines (that text is fed to the next
attempt). Empty SEARCH = create a new file. A legacy `FILE/CODE/END_FILE` whole-file
response is still accepted. Relative paths are resolved against the repo root (suffix-match
fallback). `PatchParseError` consumes an iteration but costs no test run.

### 5.10 Guardrails (`guardrails.py`)
`check_diff()` (no writes) then `validate_and_write_diff()` (all-or-nothing):
1 path inside repo · 2 `.py` only · 3 `ast.parse` · 4 existing tests/`conftest.py`/ini/CI
files are immutable (new `test_*.py` allowed) · 5 no existing function/class removed ·
6 ≤ 120 changed lines. Applied twice: on the staged copy before testing, and on the real
repo at promote. `RunBudget`: iterations (hard cap 4), wall clock (600 s), tokens — a new
attempt is not started once ≥ 85 % of the token budget is used.

### 5.11 Verifier (`regression.py`)
`evaluate_against_baseline(test_result, baseline_outcomes, targets)` → `passed` only if:
1 `status == ok` · 2 no new failures · 3 no baseline-passing test missing/skipped ·
4 every target is `PASSED`. `reason` ∈ `targets_fixed | no_regressions_no_target |
execution_error:<status> | regression | tests_missing_or_skipped | target_not_fixed`
(+ orchestrator-only `no_source_change`: with no targets a patch that only adds new files
is rejected). `verified = passed and targets`. Stage 9 repeats the run on a **fresh copy**
and notes differences in pre-existing failures (flakiness).

### 5.12 Diagnose & repair (`failure_analyzer.py`, `adaptive_repair.py`)
Categories: `Format, Compilation, Environment, Timeout, TestTampering, Regression,
Runtime, Logical`. Only the tests that matter (unfixed targets + new failures) are used for
classification and for the feedback digest. Repair: `Format/Compilation/Environment/Timeout`
→ keep context, feed the exact error back; `Logical/Runtime/Regression/TestTampering` →
refresh evidence from the new failures, widen retrieval (+2 chunks, max 9), keep the plan
(annotated). **No LLM call** unless `PLANNER_MODE=always`.

### 5.13 Git (`git_integration.py`)
Branch `fix/<slug>`; stages **only** the diff’s files; commit message marks
`[unverified: no target test]` when applicable. With `GIT_HOST_TOKEN`/`GITHUB_TOKEN` and a
GitHub `origin`: one-off authenticated `git push` (token never stored or echoed), then a PR
via the REST API. The repo is left checked out on the fix branch. Not a git repo → skipped, reported.

### 5.14 API & UI (`main.py`, `web/`)
Endpoints are listed in `README.md`. UI is dependency-free vanilla JS: one `S` state object,
one `apply(event)` reducer (shared by live SSE and replay), `renderAll()` throttled with
`requestAnimationFrame`; `llm.chunk` events take a fast path that only updates the stream `<pre>`.
“Follow live” auto-switches the inspector tab on `llm.start → Live`, `patch.proposed → Diff`,
`tests.result → Tests`, retrieve end → `Retrieval`, `run.end → Report`.

---

## 6. Persistence

| Path | Content | Lifetime |
|---|---|---|
| `data/runs/<id>.json` | full `RunReport` incl. all events | permanent (delete manually) |
| `data/workspaces/<id>/` | disposable repo copy + fix branch | newest 12 |
| `data/embed_cache.sqlite3` | chunk-text → embedding | permanent, safe to delete |
| `chroma_store/` | vector collections by content hash | pruned to 24 |
| `data/repo_maps/` | RepoMap cache (in-place runs only) | safe to delete |
| `data/chroma_index_state/` | legacy, unused | delete freely |

---

## 7. Configuration reference

| Variable | Default | Where |
|---|---|---|
| `GeminiAPI`, `GroqAPI` | – | `.env` (searched upward from `app/`) |
| `LLM_PROVIDER` | `auto` | `llm_client.current_mode` |
| `SANDBOX_MODE` | `auto` | `sandbox.sandbox_mode` |
| `PLANNER_MODE` | `auto` | `planning_agent.planner_mode` |
| `MAX_CONCURRENT_RUNS` | `2` | `runs.py` |
| `GIT_HOST_TOKEN` / `GITHUB_TOKEN` | – | `git_integration` |
| Per-run (API/UI) | `max_iterations` 1–4 (3), `max_tokens` 4k–200k (40k), `mode`, `targets`, `provider` | `StartRunRequest` |

---

## 8. “I want to change …” cookbook

| Goal | Change |
|---|---|
| Make grounding more/less willing to pick a target | `grounding.py`: `MIN_SCORE`, `MIN_MARGIN_*`, `CLOSE_FRACTION`; signal mix in `score_failing_tests` |
| Give the model more/less code | `retrieval/__init__.py`: `top_k`, `FULL_FILE_CHARS`, `CONTEXT_CHAR_BUDGET`, `MAX_TEST_CHUNKS` |
| Trust a retriever more | `SOURCE_WEIGHTS`; `RRF_K` |
| Allow bigger patches | `guardrails.MAX_CHANGED_LINES` |
| Allow editing tests (e.g. “add a regression test”) | pass `allow_test_edits=True` to `validate_and_write_diff` in `sandbox.run_in_sandbox` and the promote step |
| Spend more/fewer tokens | per-run `max_tokens`; `DEFAULT_TOKEN_BUDGET`; the 0.85 factor in `RunBudget.can_retry` |
| More attempts | per-run `max_iterations`; hard cap `guardrails.MAX_ITERATIONS` |
| Different/extra Gemini models | `llm_client.GEMINI_MODELS`, `GROQ_MODEL` |
| Change the coding prompt | `coding_agent.CODING_PROMPT_TEMPLATE` (keep the marker text `coding stage` and `PREVIOUS ATTEMPT` — the mock depends on them) |
| Slower/faster test timeout | `sandbox.DEFAULT_SANDBOX_TIMEOUT_SECONDS` |
| UI colours/layout | `web/style.css` (CSS variables at top) |
| New stage card renderer | `web/app.js: stageBody()` — one `case` per stage id |

---

## 9. Debugging guide

| Symptom | Look at |
|---|---|
| Run ends instantly with `baseline_unrunnable` | The repo’s tests don’t run unmodified: stage `baseline` card → “test output tail”; usually a collection/import error |
| Always UNVERIFIED | Stage `ground` card: scores table; `Evidence.ambiguous`; pass `targets` explicitly |
| `format_error` attempts | `PatchApplyError` text on the `code` card; the model’s SEARCH didn’t match — check packed `views` contained that code |
| Guardrail rejections | `verify` card `output_tail`; messages come from `guardrails.check_diff` |
| “Docker is not reachable” warnings | Expected without a daemon; set `SANDBOX_MODE=local` to silence or `docker` to forbid |
| `hashing-384` embedder chip is amber | sentence-transformers failed to import (torch ≥ 2.5 needed by transformers 5.x here) |
| Run stuck in `queued` | Other runs hold the 2 slots |
| Need the exact prompt | Inspector → Live code → “show the exact prompt”, or LLM calls tab |
| Reproduce a run | Open `/#run=<id>&fast`, or read `data/runs/<id>.json` |

CLI per layer (each module is runnable): `python -m app.sandbox <repo>`,
`app.grounding <repo> "<issue>"`, `app.retrieval <repo> "<issue>"`,
`app.planning_agent`, `app.coding_agent` (prints the prompt), `app.guardrails`,
`app.orchestrator <repo> "<issue>"` (prints live events).

---

## 10. Testing

`tests/test_stages.py` — 45 tests, LLM-free: guardrails (incl. tamper cases), events, XML
results (collection error / timeout → never a pass), verifier verdicts, analyzer, each
retriever, rank fusion, grounding (right pick / abstain / user target), edit parser, and
end-to-end scenarios using the mock provider with the real sandbox and git.
`RUN_ALL_SCENARIOS=1 python -m pytest tests/` runs all 19 bugs end to end (~3 min).

---

## 11. Known limits

* Python + pytest only; whole-suite runs per iteration.
* Verification quality = test-suite quality; with no matching failing test the result is UNVERIFIED by design.
* Without sentence-transformers the fallback embedder matches words, not meaning. The grounding
  numbers (14 correct / 5 abstain / 0 wrong on the 19-bug catalog) were measured with the fallback
  on a small self-written catalog and the thresholds were tuned on that same catalog.
* Docker and push/PR paths are implemented but untested on the dev machine.
* No authentication on the API; arbitrary `repo_path` is accepted (workspace copy by default).
* Free-tier code is sent to third-party LLM APIs — check their data terms before using private repos.
