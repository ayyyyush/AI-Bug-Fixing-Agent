# Extensibility Guide

Concrete recipes for extending the system, in order of how often you’ll need
them. Each recipe lists **where** to change, **what contract to honour**, and
**how to test**. Background: `ARCHITECTURE.md`.

General rules that apply to every extension:

* Stages talk through the dataclasses in `app/models.py`. Add fields with defaults; don’t break existing ones (saved reports are plain `asdict` JSON).
* Emit events for anything a human would want to see (`events.stage`, `events.log`). A silent step is a bug in this project.
* Keep guardrails as **code**, never as prompt text.
* Tokens are scarce: prefer a deterministic step to an LLM step, and bound every prompt.
* Payload keys named `type/stage/message/level` get a `_` suffix automatically (`events._safe`).

---

## 1. Add an LLM provider (e.g. OpenAI, Anthropic, local Ollama)

**Where:** `app/llm_client.py`.
1. Write `_call_myprovider(prompt, st: _Streamer, on_hop) -> LLMResult`. Stream by calling `st.add(text_piece)` for each piece, then `st.flush()`, return `LLMResult(text=st.text, provider=…, model=…, input_tokens, output_tokens)` (use `estimate_tokens` if the API doesn’t report usage). Raise on failure; call `on_hop("…")` to log a fallback hop.
2. Register it: `_PROVIDERS["myprovider"] = _call_myprovider`; add to `VALID_MODES`; add its key to `configured_providers()`.
3. Add the option to the two provider `<select>`s in `web/index.html` and `renderScenarios()` in `web/app.js`.
4. For fallback ordering in `auto`, edit `order = …` in `call_llm`.

**Contract:** must be streamable or at least return the full text; must not mutate global state per call (runs are concurrent). **Test:** run with `LLM_PROVIDER=myprovider python -m app.llm_client "hi"`, then one scenario in the UI.

---

## 2. Add a retriever

Example: a retriever that finds recently changed files (git blame/log).

**Where:** `app/retrieval/myretriever.py` + `retrieval/__init__.py`.
1. Implement `retrieve(…, top_k) -> List[CodeChunk]`; set `sources=["myretriever"]`, a `reason` string (shown in the UI), and any `score` (only the *rank* is used by fusion). Mark test code `role="test"`.
2. In `retrieve_context`: add it to `lists[...]` (guarded by `if "myretriever" in active`), and add the name to the relevant `ROUTES` lists in `router.py`.
3. Give it a weight in `SOURCE_WEIGHTS`.
4. UI: add a badge colour `.badge.src-myretriever` in `style.css`.

**Test:** add a unit test beside `test_structural_expands_one_hop`; check the Retrieval tab shows your badge.

### Better embeddings / reranking
* Different embedder: change `MODEL_NAME` or make `get_embedder()` return any object with `.encode(list[str], normalize_embeddings=True)`; the embedding cache and collection names are keyed by `_embedder_name`, so switching is safe. A code-trained embedding model is the highest-value upgrade for retrieval quality.
* Reranker: add a step after `fuse()` in `retrieve_context` that rescored the top ~12 chunks with a cross-encoder; keep the ≤ `top_k` output.

---

## 3. Tune or extend execution grounding

**Where:** `app/grounding.py`.
* New signal: add a `_my_scores(issue, failing, repo_map) -> {test_id: 0..1}` and blend it in `score_failing_tests`. Re-measure with the diagnostic loop: for each catalog scenario call `score_failing_tests` and compare to `expected_targets` (the loop used during development is easy to rebuild from `scenarios.load_catalog()`; prefer a small script in `tests/` marked slow).
* Rule of thumb: **bias toward abstaining.** A wrong target makes the verifier reject correct patches; an abstain only downgrades to UNVERIFIED.
* Non-pytest failures (e.g. a crash log): add a parser producing the same `Evidence` (targets may be empty; `suspects` are what retrieval needs).

---

## 4. Support another language / test runner

The Python assumptions live in four places:

| Concern | File | What to replace |
|---|---|---|
| Symbol extraction | `repo_analyzer.extract_symbols` | e.g. tree-sitter per language → same `SymbolInfo` |
| Syntax check | `guardrails.validate_syntax`, `.py` suffix check in `check_diff`, `_qualified_defs` | language-specific parser / extensions |
| Test execution + results | `sandbox._pytest_cmd`, `testresults.parse_junit` | run the runner of your language with **JUnit XML output** (jest-junit, `go test -json` → junit, Maven surefire…) — `parse_junit` already handles generic JUnit; adjust `make_id` and `extract_frames` for the traceback format |
| Docker image | `sandbox._docker_image` | base image and dependency install command |

Keep the *contract*: `TestResult.test_outcomes` (id → PASSED/FAILED/ERROR/SKIPPED), `failure_text`, and a `status`. Everything above the sandbox (grounding, verifier, UI) is language-agnostic once these exist. Introduce a small `Language` strategy object rather than scattering `if lang ==`.

---

## 5. Add a pipeline stage

Example: a static-analysis gate (ruff/mypy) between verify and confirm.

1. Write the function in its own module (runnable via `python -m`).
2. In `orchestrator._pipeline`, wrap it: `with events.stage("lint", "Static analysis", iteration=it) as s: …; s.summary=…; s.data={…}`.
3. On failure, create a `FailureInfo` (add a category to `failure_analyzer` and to `KEEP_CONTEXT_CATEGORIES` or the widen path in `adaptive_repair`) and `continue`.
4. UI: add the id to `STAGE_LABEL` (and `BASE_STAGES`/`TAIL_STAGES` if it is not per-iteration) in `web/app.js`, and a `case` in `stageBody()`.
5. Add the stage to the table in `ARCHITECTURE.md`.

---

## 6. Add or change a guardrail

**Where:** `guardrails.check_diff` — return `(False, "actionable message")`. The message is shown in the UI **and** fed back to the model, so phrase it as an instruction (“Fix the source code, not the test”). Add a unit test next to the existing tamper tests.

Opt-outs are keyword arguments (`allow_test_edits`, `max_changed_lines`, `allow_symbol_removal`); thread them from the API request through `resolve_issue` if users need them, never default them to permissive.

Candidates: forbid changes to files outside the retrieved set; deny new imports of network/subprocess modules; require the patch to touch the suspect file(s) from grounding; secret scanning on added lines.

---

## 7. Change what “success” means (verifier)

**Where:** `regression.evaluate_against_baseline` (pure function — easiest to test) and the `no_source_change` special-case in `orchestrator`. Keep `reason` values stable; `failure_analyzer` and the UI switch on them.

Ideas: require coverage of the changed lines by the target test; run the target test N times to reject flaky passes; add mutation of the fix (revert → target must fail again) to prove the test actually exercises it.

---

## 8. Add scenarios / fixtures

1. Create `fixtures/<name>/` with source and tests such that **only the seeded bug’s tests fail** (run `python -m pytest` inside it).
2. Add the fixture to `catalog["fixtures"]` and scenarios to `catalog["scenarios"]`. The catalog is generated for the shipped set by a script during development; editing the JSON directly is fine.
3. Scenario fields: `id, fixture, title, difficulty (easy|medium|hard), tags, issue_text, expected_targets (substrings of test names), answer_key{file, symbol, explanation}`.
4. **Mock support (optional):** `mock.edits[{file, search, replace}]` — `search` must occur **exactly once** in the fixture file. `mock.wrong` = a plausible wrong first attempt, `mock.bad_search` = an unmatchable first attempt (exercise the Format path). The mock identifies the scenario by `issue_text` appearing in the coding prompt, so keep issue texts unique.
5. Check: `RUN_ALL_SCENARIOS=1 python -m pytest tests/ -k end_to_end`.

Realism tips: vary vocabulary (issue words ≠ code words), put the root cause one call away from the symptom, include a bug the suite doesn’t cover (UNVERIFIED path), and one that needs two edits.

---

## 9. Benchmarking (recommended next step)

Build `bench/run_bench.py`: iterate tasks (your catalog, BugsInPy, or SWE-bench-Lite repos) → `resolve_issue(...)` with a real provider → write a CSV: `task, verdict, iterations, tokens_in, tokens_out, seconds, target_correct, retrieval_recall@k`. Retrieval recall = whether the gold file/symbol is among `RankedContext.chunks` (available in the `retrieve` stage event). This is how to turn the 19-bug numbers into evidence, and the only way to tune `grounding` thresholds without overfitting. Ablations that matter: grounding on/off (`evidence=None`), planner `always` vs `auto`, search/replace vs whole-file.

---

## 10. Scale / productise

| Need | Approach |
|---|---|
| Many users | Replace the in-process thread + `_channels` dict (`runs.py`) with a job queue (RQ/Celery) and publish events through Redis pub/sub; keep `RunChannel` as the in-worker buffer. SSE endpoint then subscribes to the channel. |
| Auth | FastAPI dependency on all `/api/*` routes; per-user run ownership in `list_runs`; restrict `repo_path` to an allow-list or accept only Git URLs cloned into a workspace. |
| Persistence | Swap JSON files in `data/runs` for a database; keep events as a separate table (they are large). |
| Cost control | Per-user token quotas enforced in `RunBudget`; surface `usage` already emitted on every `llm.end`. |
| Hosting | Run Uvicorn behind a proxy with SSE buffering off (`X-Accel-Buffering: no` is already set); Docker sandbox needs the Docker socket — use a dedicated worker host. |
| Metrics | Subscribe to the event stream and export counters (runs, verdicts, tokens, stage durations) to Prometheus. |

---

## 11. Smaller extension points

* **More git hosts:** `git_integration._parse_github_remote/_open_pr` — add GitLab/Bitbucket behind the same `generate_pr` result.
* **Multimodal input (screenshot of a traceback):** add an optional file field to `StartRunRequest`, call a Gemini multimodal prompt in stage 1 to produce `raw_text`, then continue unchanged.
* **Human-in-the-loop:** pause before `promote` (add an `asyncio`/`threading.Event` the UI sets via a new `POST /api/runs/{id}/approve`).
* **Test generation for uncovered bugs:** when `Evidence.targets` is empty, allow the coder to add a *new* `test_*.py` (already permitted by guardrails); the verifier then treats it as an ordinary new test. To prove it, run it against the unpatched repo first and require it to fail.
* **Candidate sampling:** generate N patches in one iteration, verify each in its own staged copy, accept the first verified one (costs tokens — gate on remaining budget).
* **Incremental baseline:** cache baseline outcomes by `repo_signature(content=True)` to skip the baseline run for repeat issues on the same repo state.
* **Windows/Linux line endings:** `guardrails.validate_and_write_diff` writes LF; preserve the original ending style if you need byte-minimal diffs.

---

## 12. Pitfalls we already hit

* A payload key named `message` collided with `emit()`’s own parameter → fixed in `events._safe`; keep payloads flat dicts.
* `python -c`/heredoc editing of regex strings mangled backslashes (`\b` became a backspace); edit regex files with a real editor.
* `sentence-transformers` can fail to import with a **NameError** (torch/transformers mismatch) — catch `Exception`, not just `ImportError`.
* A repo’s own `pytest.ini` can silently change collection (`python_classes =` in this repo’s root did) — that is why the sandbox passes its own `-c` ini.
* A timeout or collection error yields *no parsed tests*; treat “no outcomes” as an error, never as “no failures”.
