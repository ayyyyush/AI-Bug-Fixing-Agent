# Layers and Files

One page that answers two questions: **what does each layer do**, and **what
does each file in it do**. Paths are relative to `final_version/`.

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ L9  Presentation     web/index.html · style.css · app.js                     │
├──────────────────────────────────────────────────────────────────────────────┤
│ L8  API & jobs       app/main.py · runs.py · scenarios.py                    │
├──────────────────────────────────────────────────────────────────────────────┤
│ L7  Orchestration    app/orchestrator.py · report.py · git_integration.py    │
├──────────────────────────────────────────────────────────────────────────────┤
│ L6  Repair loop      app/coding_agent.py · failure_analyzer.py ·             │
│                      adaptive_repair.py · planning_agent.py                  │
├──────────────────────────────────────────────────────────────────────────────┤
│ L5  Verification     app/regression.py (verifier) · guardrails.py            │
├──────────────────────────────────────────────────────────────────────────────┤
│ L4  Retrieval        app/retrieval/*  · textutil.py                          │
├──────────────────────────────────────────────────────────────────────────────┤
│ L3  Grounding        app/grounding.py   (the novel layer)                    │
├──────────────────────────────────────────────────────────────────────────────┤
│ L2  Execution        app/sandbox.py · testresults.py · repo_analyzer.py      │
├──────────────────────────────────────────────────────────────────────────────┤
│ L1  Foundations      app/models.py · events.py · llm_client.py · mock_llm.py │
└──────────────────────────────────────────────────────────────────────────────┘
 Data: fixtures/ · scenarios/catalog.json · data/ · chroma_store/      Tests: tests/
```
Dependencies point downward only (a layer imports from layers below it, never above),
with one deliberate exception: `retrieval/grounded.py` imports `grounding` lazily
to avoid a cycle.

---

## L1 — Foundations
*Shared vocabulary and the three cross-cutting services: data contracts, live events, LLM access.*

| File | What it does | Key members |
|---|---|---|
| `app/models.py` | Every inter-stage dataclass. Add fields here (with defaults) when a stage needs to pass something new. | `IssueSpec, RepoMap, SymbolInfo, CodeChunk, Evidence, RankedContext, RepairPlan, Diff, TestResult, FailureInfo, RegressionResult, GitResult, RunReport` |
| `app/events.py` | The live event bus. A per-run `RunChannel` (event list + condition variable + cancel flag + token usage) held in a `ContextVar`, so any module can emit without plumbing. No-ops when no channel is active. | `RunChannel.emit/wait_for/cancel/finish`, `use_channel`, `emit`, `log`, `stage` (context manager), `check_cancel`, `add_usage/get_usage/tokens_used`, `RunCancelled` |
| `app/llm_client.py` | Provider chain (Gemini models → Groq, or a pinned/mock provider), **streaming**, per-call events (`llm.start/chunk/end` incl. full prompt), visible fallback hops, per-run token accounting. | `call_llm(prompt, purpose)`, `current_mode`, `configured_providers`, `estimate_tokens`, `_Streamer`, `GEMINI_MODELS`, `GROQ_MODEL` |
| `app/mock_llm.py` | Offline scripted “LLM” for tests and no-token demos. Recognises prompt type by marker phrases and scenario by issue text; replays the catalog answer key, optionally a wrong/unmatchable first attempt. | `complete(prompt)` |

## L2 — Execution & repository understanding
*Facts about the repo, produced without any LLM.*

| File | What it does | Key members |
|---|---|---|
| `app/repo_analyzer.py` | AST pass → `RepoMap`: functions, classes, `Class.method`, module constants, imports, test files. Content/mtime **signature** for cache and index keys. | `analyze_repo`, `extract_symbols`, `iter_py_files`, `is_test_file`, `repo_signature`, `IGNORED_DIR_PARTS` |
| `app/sandbox.py` | Runs the test suite on a **disposable copy**. Local subprocess (secrets scrubbed, live `test.line` events) or Docker (cached image, bind mount, no network, resource limits). Owns the `status` semantics (`ok/timeout/infra_error/rejected`). | `run_baseline`, `run_in_sandbox`, `stage_repo`, `remap_diff`, `cleanup_workdir`, `sandbox_mode`, `docker_available`, `_run_local`, `_run_docker`, `_finalize` |
| `app/testresults.py` | JUnit XML → per-test outcomes and tracebacks; traceback frame/exception extraction; compact failure digests for prompts. Replaces the old stdout regex. | `parse_junit`, `make_id`, `extract_frames`, `error_line`, `error_type`, `compact_failure`, `failure_digest` |

## L3 — Execution grounding *(novel)*
*Turns the baseline run into retrieval evidence and the verifier’s pass criterion.*

| File | What it does | Key members |
|---|---|---|
| `app/grounding.py` | Scores each failing test against the issue (test-side text + code-side BM25 + observed-literal bonus), decides targets or **abstains**, derives suspect symbols from tracebacks/calls, refreshes evidence after failed attempts. Tunables: `MIN_SCORE, MIN_MARGIN_ABS, MIN_MARGIN_REL, CLOSE_FRACTION`. | `build_evidence`, `refresh_evidence`, `score_failing_tests`, `_text_scores`, `_code_scores`, `_literal_bonus`, `_suspects_for_test` |

## L4 — Retrieval
*Find and pack the right code, cheaply.*

| File | What it does | Key members |
|---|---|---|
| `app/retrieval/__init__.py` | Entry point. Runs the active retrievers, fuses by **weighted RRF**, splits source vs read-only test chunks, **packs** a bounded prompt view. Tunables: `SOURCE_WEIGHTS, RRF_K, FULL_FILE_CHARS, CONTEXT_CHAR_BUDGET, MAX_TEST_CHUNKS`. | `retrieve_context`, `fuse`, `pack_context` |
| `app/retrieval/router.py` | Regex issue classifier (`stack_trace/behavioral/refactor`) → which retrievers run. **No LLM.** | `classify_issue`, `active_retrievers`, `ROUTES` |
| `app/retrieval/grounded.py` | Turns `Evidence.suspects` + target tests into chunks (highest weight). | `retrieve` |
| `app/retrieval/semantic.py` | ChromaDB vector search; collection named by content hash; SQLite embedding cache; identifier-expanded text; MiniLM or the hashing fallback. | `index_repo`, `retrieve`, `get_embedder`, `embedder_name`, `HashingEmbedder`, `_embed_texts` |
| `app/retrieval/lexical.py` | BM25 over identifier-split, stemmed tokens (name weighted ×2). | `retrieve` |
| `app/retrieval/structural.py` | AST call graph, 1-hop expansion from names in the issue and grounded suspects; `called_names()` is reused elsewhere. | `retrieve`, `called_names` |
| `app/retrieval/dependency.py` | Import graph resolved by dotted package path (basename only as an unambiguous fallback). | `retrieve` |
| `app/retrieval/test_aware.py` | Existing tests that call the suspect symbols → read-only context. | `retrieve` |
| `app/retrieval/__main__.py` | CLI: `python -m app.retrieval <repo> "<issue>"`. | – |
| `app/textutil.py` | Identifier-aware tokenizer shared by grounding and lexical retrieval. | `tokenize`, `split_identifier`, `stem`, `STOPWORDS` |

## L5 — Verification & safety
*Decide what is allowed to run and what counts as fixed.*

| File | What it does | Key members |
|---|---|---|
| `app/guardrails.py` | Enforced safety checks on every diff (path, `.py`, syntax, **no test/config edits**, no deleted definitions, size cap), all-or-nothing writes, and `RunBudget` (iterations, wall clock, **tokens**). | `check_diff`, `validate_and_write_diff`, `is_test_path`, `is_protected_config`, `RunBudget`, `MAX_ITERATIONS`, `MAX_CHANGED_LINES`, `DEFAULT_TOKEN_BUDGET` |
| `app/regression.py` | The **verifier**: healthy run + no new failures + no lost tests + target tests pass. Also the confirmation re-run on a fresh copy. | `evaluate_against_baseline`, `run_regression`, `baseline_failing` |

## L6 — Planning & repair loop
*Everything that involves deciding what to change.*

| File | What it does | Key members |
|---|---|---|
| `app/issue_understanding.py` | Stage 1: one small LLM call → structured `IssueSpec` (falls back to raw text on bad JSON). | `parse_issue` |
| `app/planning_agent.py` | Plan from evidence (0 tokens) or one LLM call; low-confidence → one retrieval retry. `PLANNER_MODE`. | `create_repair_plan`, `grounded_plan`, `planner_mode` |
| `app/coding_agent.py` | Bounded prompt; **SEARCH/REPLACE** parsing and application to the file on disk; unified diff; precise apply errors fed back. | `build_prompt`, `generate_patch`, `parse_edits`, `build_diff`, `PatchParseError`, `PatchApplyError` |
| `app/failure_analyzer.py` | Deterministic failure category from the tests that matter + compact feedback digest. | `analyze_failure` |
| `app/adaptive_repair.py` | Chooses the next attempt’s strategy (keep context vs refresh evidence + widen) with **no extra LLM call**. | `plan_next_iteration` |

## L7 — Orchestration & delivery

| File | What it does | Key members |
|---|---|---|
| `app/orchestrator.py` | **The only file that sequences stages.** Builds workspace, runs stages 1–11 inside `events.stage`, owns the iteration loop, budgets, cancel handling, report + event persistence. Also a CLI that prints live events. | `resolve_issue`, `_pipeline`, `_State`, `_verdict_text`, `_eval_payload`, `REPORTS_DIR` |
| `app/git_integration.py` | Branch `fix/<slug>`, commit **only changed files**, optional authenticated push + GitHub PR. | `generate_pr`, `commit_patch`, `create_branch` |
| `app/report.py` | Builds `RunReport` and the human summary (VERIFIED / UNVERIFIED / FAILED + reason). | `build_report` |

## L8 — API & job management

| File | What it does | Key members |
|---|---|---|
| `app/main.py` | FastAPI app: run lifecycle (`/api/runs`, SSE stream, cancel), catalog, health, fixture browser, legacy sync endpoints, serves the UI. Warms up the embedder at startup. | `app`, `StartRunRequest`, `stream_run` |
| `app/runs.py` | Starts runs in threads, concurrency semaphore, live channel registry, history (disk + live), report loading. | `start_run`, `get_channel`, `cancel_run`, `list_runs`, `load_report` |
| `app/scenarios.py` | Catalog loading, public view (hides mock answers), fixture paths/files, **workspace creation** (copy + `git init`), pruning. | `load_catalog`, `public_catalog`, `make_workspace`, `fixture_path` |

## L9 — Presentation (`web/`)

| File | What it does |
|---|---|
| `web/index.html` | Page skeleton: top bar (health chips, token meter), sidebar tabs (Scenarios / Custom issue / History), pipeline strip, timeline, inspector tabs, code-browser modal. |
| `web/style.css` | Theme (CSS variables, light/dark), layout, stage cards, badges, diff colouring, tables. Colours are all at the top of the file. |
| `web/app.js` | Single-state UI: `apply(event)` reducer shared by live SSE and replay; renderers per stage (`stageBody`) and inspector tab; follow-live logic; run launch/cancel; history; deep link `#run=<id>[&fast]`; fixture code browser. |

---

## Data, fixtures and tests

| Path | What it is |
|---|---|
| `fixtures/shop_checkout/` | Flat e-commerce module. 5 bugs (ZeroDivision, off-by-one, `>` vs `>=`, mutable default, KeyError). Has its own `BUGS.md` answer key. |
| `fixtures/library_lending/` | Library lending, one bug per file. 3 bugs. |
| `fixtures/bank_pkg/` | Package layout (`bank/`, `tests/`) with classes; vocabulary-gap issues; cross-file bug (`balance_at` vs statements). 5 bugs. |
| `fixtures/text_toolkit/` | String utilities (`textkit/`). 6 bugs. |
| `scenarios/catalog.json` | 19 scenarios: issue texts, expected target tests, answer keys, mock scripts. |
| `data/runs/` | Saved run reports with full event logs (the first 5 are from the earlier version, without events — they appear in History but can’t be replayed). |
| `data/workspaces/` | Disposable per-run repo copies (newest 12). |
| `data/embed_cache.sqlite3`, `chroma_store/` | Embedding cache and vector collections (safe to delete). |
| `data/repo_maps/`, `data/chroma_index_state/` | RepoMap cache / legacy index state (safe to delete). |
| `tests/test_stages.py` | 45 offline tests (guardrails, events, sandbox, verifier, retrievers, grounding, edit parser, end-to-end with mock). |
| `docs/` | This documentation set. |
| `pytest.ini` | Disables class collection (`python_classes =`) because `TestResult` is not a test. |
| `requirements.txt`, `.env.example` | Dependencies and the variable list. |

## Legacy (kept, not part of the live pipeline)

| Path | Note |
|---|---|
| `sample_repo/` | The original fixture with its own git history (5 fix branches from the first final version). The live pipeline uses `fixtures/shop_checkout` instead. |
| `../resume_version/` | The original 5-module version + `architecture.png`; unchanged. |
| `../repo-agent-project-spec.md` | The original spec (stale: says Phase 2 “not started”). |

## Quick lookup: “where is …?”

| Question | Answer |
|---|---|
| Where are stages sequenced? | `orchestrator._pipeline` |
| Where is the prompt the model gets? | `coding_agent.CODING_PROMPT_TEMPLATE` / `planning_agent.PLANNING_PROMPT_TEMPLATE` / `issue_understanding.ISSUE_PROMPT_TEMPLATE` |
| Where is “fixed” defined? | `regression.evaluate_against_baseline` |
| Where are tests protected from edits? | `guardrails.check_diff` |
| Where does streaming happen? | `llm_client._Streamer` → `llm.chunk` events → `main.stream_run` → `web/app.js` |
| Where do retries get the failed patch? | `coding_agent.build_prompt(last_attempt=…)` ← `orchestrator` (`last_attempt`) |
| Where is the token budget enforced? | `guardrails.RunBudget.can_retry` |
| Where are scenarios defined? | `scenarios/catalog.json` (+ fixtures) |
