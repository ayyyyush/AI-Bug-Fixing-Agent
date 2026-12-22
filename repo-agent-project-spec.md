# Project: Adaptive Repo-Aware AI Agent for Autonomous Code Issue Resolution

This is the final, authoritative spec. Unlike the draft it replaces, **Phase 1 below is not
aspirational — it is a description of code that exists, runs, and passes its tests**, verified
directly against `resume_version/` and against the architecture diagram checked into this repo
(`resume_version/architecture.png`). Where the original draft's design differs from what was
actually built, the as-built version wins and the difference is called out explicitly. Phase 2 is
still a forward spec — `final_version/` does not exist yet — but it has been sharpened using
concrete gaps found while auditing Phase 1, not just carried over unchanged.

## Purpose

Portfolio/resume project for AI Engineer / AI Engineer Intern roles. It targets job descriptions
requiring: Python + DSA fundamentals, Generative AI / LLM application development, RAG pipelines
(embeddings, chunking, retrieval, semantic search), vector databases, AI agents with tool
orchestration, AI safety/guardrails, and REST API development.

The project: given a target code repository and a natural-language bug description, the system
retrieves the relevant code, has an LLM plan and generate a patch, applies the patch under safety
constraints, runs the test suite, and — if tests fail — feeds the failure output back into another
LLM call to refine the patch, repeating until tests pass or a retry budget is exhausted. The whole
thing is exposed as REST endpoints via FastAPI.

Two versions, in strict order:

1. **Resume Version** (`resume_version/`) — **STATUS: COMPLETE.** Runs 100% locally/free. Verified
   end-to-end against two structurally different fixture repos, 8 agent-level tests passing.
2. **Final Version** (`final_version/`) — **STATUS: NOT STARTED.** Extends the same codebase (do not
   rewrite from scratch) with Docker-based sandboxing, scalable indexing, baseline-aware regression
   checking, proper multi-agent orchestration, optional cloud deployment, and multimodal input.

---

## Constraints that apply to both versions

- 100% free tools only. No paid API tiers, no paid cloud services.
- LLM calls: Google Gemini API free tier, `gemini-3-flash-preview` falling back to
  `gemini-3.1-flash-lite`. Do NOT use any `gemini-2.5-*` model — shut down October 16, 2026. Groq API
  (`llama-3.3-70b-versatile`) as a secondary provider if Gemini's daily quota is hit.
- Embeddings: `sentence-transformers` with `all-MiniLM-L6-v2` (384-dim vectors), run entirely
  locally.
- Vector DB: ChromaDB, local persistent storage (`PersistentClient`, embedded — no server process).
- Code parsing: Python's built-in `ast` module — used twice, for chunk-boundary extraction
  (retriever) and for patch-syntax validation (guardrails); these are independent uses.
- API keys go in a `.env` file at the repo root, read via `python-dotenv`. **Actual variable names
  are `GeminiAPI` and `GroqAPI`** (not `GEMINI_API_KEY`/`GROQ_API_KEY` — match `.env.example`
  exactly). Never hardcoded, never committed.
- Every module is independently runnable via `python -m agent.<module>`, not just wired into the
  full pipeline — this is a portfolio project the author needs to demo and explain piece by piece.

---

## PHASE 1 — Resume Version (COMPLETE)

Folder: `resume_version/`

### Actual folder structure

```
resume_version/
├── .env.example
├── requirements.txt
├── README.md                # setup, run instructions, sample request/response
├── ARCHITECTURE.md          # deep-dive: every module's purpose/callers/why
├── PROJECT_MASTERY.md        # interview-prep concept study guide, code-verified
├── LIBRARIES.md              # dependency/license notes
├── DEMO.md                   # scripted live-demo walkthrough
├── architecture.png          # the diagram this spec is checked against
├── main.py                   # FastAPI app
├── demo.py                   # narratable one-command demo across both fixtures
├── agent/
│   ├── retriever.py          # RAG: AST chunking + embeddings + ChromaDB
│   ├── tools.py               # named tool registry (TOOLS dict)
│   ├── guardrails.py          # enforced safety layer + RunBudget
│   ├── planner_agent.py       # ReAct loop + LLM calls (Gemini/Groq fallback)
│   └── loop.py                 # resolve_issue() + JSON report writer
├── sample_repo/                # fixture 1: e-commerce checkout, 5 seeded bugs
│   ├── cart.py / checkout.py / discounts.py / inventory.py
│   ├── test_cart.py / test_checkout.py / test_discounts.py / test_inventory.py
│   └── BUGS.md                  # answer key: bug, file, fix, agent-ready description
├── library_repo/                # fixture 2: book lending system, 3 seeded bugs
│   ├── catalog.py / members.py / lending.py / loan_stats.py
│   ├── test_*.py
│   └── BUGS.md
├── chroma_store/                # ChromaDB persistent data (created at runtime)
├── reports/                     # JSON report per run (created at runtime)
└── tests/
    └── test_agent.py            # tests for the agent's own code
```

Two fixtures exist deliberately, beyond the original single-fixture draft: `library_repo/` is a
different domain and file layout with different bug types (boolean-logic bug, `IndexError`, integer
division) than `sample_repo/`'s (`ZeroDivisionError`, off-by-one, wrong comparator, mutable default,
`KeyError`). This is what makes "generalizes to any target repo" a demonstrated property instead of
an assertion tuned to one fixture's shape.

### Installed dependencies (`requirements.txt`, exact)

```
fastapi
uvicorn
chromadb
sentence-transformers
google-genai
groq
pytest
python-dotenv
```

### Architecture (verified against `architecture.png` and code, section by section)

**1. Input** — `repo_path` (filesystem path) + `bug_description` (natural language). No stack
trace/screenshot input in Phase 1 (that's Phase 2, §4 below).

**2. Repository indexing** (`agent/retriever.py::index_repo`, run once per `resolve_issue` call —
see §Known limitations for what "once per call" actually costs):
- Walks every `*.py` file under `repo_path` (`Path(repo_path).rglob("*.py")`).
- Parses each with `ast.parse`, walks the tree, and extracts one chunk per
  `FunctionDef`/`AsyncFunctionDef`/`ClassDef` node, sliced by `lineno`/`end_lineno` — chunk
  boundaries come from the AST, never arbitrary line splits.
- Embeds all chunks in one batch call to `all-MiniLM-L6-v2`.
- Stores in a ChromaDB collection literally named `"repo_chunks"`, with metadata
  `{file_path, symbol_name, symbol_type, start_line, end_line}`.
- **The collection is dropped and rebuilt from scratch on every call** (`delete_collection` then
  `create_collection`), not incrementally updated.

**3. Retrieval** (`agent/retriever.py::retrieve_context`, called once per run — not once per
retry):
- Embeds `bug_description` with the same model.
- `collection.query(...)` returns the top-`k` (default 3) nearest chunks by ChromaDB's default
  distance metric (not explicitly configured to cosine/L2 in code).
- Every unique `file_path` among the results is then read in full
  (`agent/tools.py::read_file`) — the LLM is given complete files, not fragments, so it edits real
  content instead of reconstructing a file from one function's snippet.

**4. LLM planning & generation** (`agent/planner_agent.py`):
- `call_llm(prompt)` tries `GEMINI_MODELS = ["gemini-3-flash-preview", "gemini-3.1-flash-lite"]` in
  order, then falls back to Groq's `llama-3.3-70b-versatile`, only raising if every attempt across
  both providers fails. Each client is constructed with an explicit request timeout
  (`LLM_CALL_TIMEOUT_SECONDS = 60`) so a single hung call can't outlast the run's wall-clock budget.
- The prompt (`PATCH_PROMPT_TEMPLATE`/`build_prompt`) includes: the bug description, the retrieved
  symbol names, the full current contents of every relevant file, and — on a retry — the previous
  attempt's raw test failure output (last 2000 chars).
- Required response format: `PLAN:` / `FILE:` / `CODE:` / `END_CODE`, parsed by
  `parse_structured_response` (regex-based, tolerant of stray markdown fences).
- No sampling parameters (temperature, etc.) are set — generation follows each SDK's default and is
  not guaranteed deterministic.

**5. Guardrails & patch application** (`agent/guardrails.py`, the *only* code path allowed to write
an LLM-authored patch to disk — `agent/tools.py::write_patch` is a thin wrapper over it, never a
direct write):
- `is_path_within_repo`: `os.path.commonpath([repo_root_abs, target_abs]) == repo_root_abs`. Rejects
  any target path that resolves outside the repo root, including a different Windows drive (handled
  via `ValueError` → `False`).
- `validate_syntax`: `ast.parse(code)` — a syntactically broken completion (truncated output, a
  stray fence) is rejected before it ever touches disk, and treated as a failed attempt so the error
  is fed back into the next LLM call.
- `RunBudget`: `max_retries = min(requested, MAX_RETRIES=3)` — the cap is enforced in the
  constructor, so an API caller passing `"max_retries": 999` still only gets 3 attempts.
  `timeout_seconds` (default `WALL_CLOCK_TIMEOUT_SECONDS = 300`) is checked between attempts via
  `can_retry()`.

**6. Test execution & ReAct loop** (`agent/planner_agent.py::run_react_loop`,
`agent/tools.py::run_tests`):
- `subprocess.run([sys.executable, "-m", "pytest", repo_path, "-v"], timeout=60, shell=False)` —
  explicit timeout, `shell=False` always (no shell-injection surface from an attacker-controlled
  `repo_path`).
- Every step is appended to a `history` list tagged `"thought"` / `"action"` / `"observation"` — the
  ReAct structure is a literal, inspectable fact in the code and in every saved report, not just
  prose describing the design.
- Orchestration is **hardcoded Python control flow**, not LLM-driven tool selection: the loop always
  calls `retrieve_context` → `read_file` once, then repeats `call_llm` → `write_patch` → `run_tests`
  while `budget.can_retry()`. The LLM only ever fills in `PLAN`/`FILE`/`CODE` content within that
  fixed sequence — see *Known limitations* for why this is a deliberate scope tradeoff, not an
  oversight.
- On failure, the raw test output becomes `last_failure`, fed into the next `build_prompt` call —
  this is what makes a retry an *informed correction* rather than a blind repeat.

**7. Output** (`agent/loop.py::resolve_issue`):
- Report dict: `run_id`, `repo_path`, `bug_description`, `status` (`"success"`/`"failed"`),
  `attempts`, `max_retries`, `final_patch` (`{file, code}` or `null`), `history`, `elapsed_seconds`.
- Written to `reports/{run_id}.json` (`run_id = uuid4().hex[:12]`) and returned as the HTTP response.

### `main.py` — FastAPI wrapper (as built)

- `POST /index-repo` → `{repo_path}` → `retriever.index_repo` → `{repo_path, chunks_indexed}`.
- `POST /resolve-issue` → `{repo_path, bug_description, max_retries=2}` → `resolve_issue(...)`.
- `GET /report/{run_id}` → reads `reports/{run_id}.json` directly, `404` if missing.
- `400` if `repo_path` doesn't exist (both POST routes check `os.path.isdir` first).
- Runs via `uvicorn main:app --reload`; Swagger UI at `/docs`.

### `tests/test_agent.py` (8 tests, all passing as of this spec)

Covers guardrail rejection of invalid syntax and out-of-repo writes, the hard retry cap (including
that a caller requesting `max_retries=999` still gets capped at 3), wall-clock timeout enforcement,
and retrieval relevance ranking (`distances == sorted(distances)` on a known fixture query).

### Definition of done for Phase 1 — met

- [x] Runs end-to-end against both fixtures (`sample_repo/`: 5 bugs, `library_repo/`: 3 bugs) via
  `demo.py`, including retries that succeed using fed-back failure traces.
- [x] Every module (`retriever.py`, `guardrails.py`, `tools.py`, `planner_agent.py`, `loop.py`) is
  independently runnable via `python -m agent.<module>`.
- [x] `tests/test_agent.py` — 8/8 passing.
- [x] Each `/resolve-issue` (and each CLI) run produces a valid JSON report in `reports/`.
- [x] Explainable end-to-end without this document — see `PROJECT_MASTERY.md` for the design
  rationale in plain language (why ReAct over a fixed pipeline, why AST-based chunking, why
  guardrails are enforced code and not a prompt instruction).

---

## Known engineering limitations carried into Phase 2 (found by auditing Phase 1, not hypothetical)

These are real properties of the as-built code, not gaps in the original draft's imagination. Each
one is addressed by a specific Phase 2 decision below rather than left as a vague "improve this."

1. **Indexing doesn't scale past a demo fixture.** `index_repo` drops and rebuilds the *entire*
   ChromaDB collection on every single `resolve_issue` call — every `.py` file is re-parsed and
   re-embedded from scratch even if nothing changed since the last run. Fine for a ~150-line
   fixture; not fine for a real repo of any size.
2. **One shared collection name across all repos.** `COLLECTION_NAME = "repo_chunks"` is a
   constant — indexing a second repo destroys the first repo's index. Phase 1 gets away with this
   because it always re-indexes the target repo immediately before using it, but it means there's no
   way to hold two repos' indexes ready at once, and no incremental re-use.
3. **"Success" requires the entire suite to be green, with no baseline.** `run_tests` runs the whole
   suite and requires zero failures. On the curated fixtures this is exactly right (every non-seeded
   test is meant to pass). On a real-world repo that already has unrelated pre-existing failures,
   this design can never report success even when the target bug is correctly fixed — there's no
   concept of "these N tests were already failing before I touched anything."
4. **Orchestration is a fixed sequence, not agentic tool selection.** The LLM never chooses which
   tool to call next; `run_react_loop`'s Python code does. This is a legitimate, deliberate
   simplicity/safety tradeoff for Phase 1's scope, but it means "agent" here describes the
   act-observe-retry loop, not free-form planning — worth being precise about in an interview, and
   worth actually changing if Phase 2 wants to demonstrate multi-agent role separation.
5. **Tests run directly against the host filesystem.** An LLM-generated patch with, say, an infinite
   loop is bounded by `timeout=60` on the subprocess, but it still executes with the same
   permissions as the agent process itself, against a real (whitelisted-but-real) directory.

---

## PHASE 2 — Final Version (do not start until Phase 1's DoD is met — it is)

Folder: `final_version/` — copy `resume_version/` in as a starting point and extend it; do not
rewrite from scratch. Every Phase 1 module keeps working unmodified where Phase 2 doesn't
specifically call for a change.

### 1. Docker-based sandbox execution

Replaces direct `subprocess` pytest execution (limitation 5) with an isolated, disposable container
per run.
- Add a `Dockerfile` (minimal Python base image, `pytest` pre-installed) and
  `agent/sandbox_runner.py`: builds/reuses an image once, starts a container per run, copies in the
  *already-patched* repo (guardrails still validate path + syntax on the host before anything is
  copied in — Docker isolation is defense in depth, not a replacement for guardrails), runs
  `pytest -v` inside it with a timeout, captures stdout/stderr, tears the container down
  unconditionally (including on timeout/exception).
- `agent/tools.py::run_tests` becomes a thin dispatcher: sandboxed by default, with the Phase 1
  direct-subprocess path kept and documented as the fallback for environments without Docker — this
  is what keeps "Docker sandbox used for every test execution, not just as a fallback" honestly true
  while not hard-breaking local dev on a machine without Docker installed.

### 2. Indexing that scales (addresses limitations 1 and 2 — new in this revision)

- Namespace ChromaDB collections per repo: `collection_name = f"repo_{sha256(abspath(repo_path))[:16]}"`
  instead of the fixed `"repo_chunks"`, so indexing one repo never destroys another's index and
  multiple repos can be held ready simultaneously.
- Make re-indexing incremental: store each file's mtime (or content hash) alongside its chunks'
  metadata; on `index_repo`, only re-parse/re-embed files whose mtime/hash changed since the last
  index, and delete chunks for files that no longer exist. A full rebuild remains available as an
  explicit `force=True` path (useful for `POST /index-repo` when the caller wants a guaranteed-fresh
  index).

### 3. Baseline-aware regression checking (addresses limitation 3 — sharper than the original draft's
"just re-run everything")

The original draft's "regression safety net" (re-run the full suite after a patch) is already
Phase 1's behavior — `run_tests` always runs the whole suite, not just the target test. What Phase 1
is missing is a *baseline*:
- Before the first patch attempt, run the suite once and record which tests were already failing
  (`baseline_failures: set[str]`).
- After each patch attempt, parse pytest's per-test outcome (not just the process return code) and
  compare: success requires (a) the specific test(s) tied to the bug description now pass, and
  (b) no test outside `baseline_failures` newly fails. Report both the still-pre-existing failures
  and any genuinely new regression explicitly in the JSON report, instead of collapsing everything
  into one boolean.
- This keeps Phase 1's curated-fixture behavior identical (baseline is empty for `sample_repo`/
  `library_repo`, so the check degenerates to "the whole suite is green") while making the tool
  usable against a real repo that has pre-existing, unrelated red tests.

### 4. Proper multi-agent orchestration (addresses limitation 4)

Refactor `planner_agent.py`'s hand-rolled `run_react_loop` into a graph-based orchestration
(LangGraph, or a clearly-justified custom state machine if avoiding the new dependency). Split
responsibilities into distinct roles rather than one function doing both planning and patch
generation — e.g. a **Planner** node that decides retrieval scope and reasons about the failure
trace, and a separate **Coder** node that only ever produces the `PLAN`/`FILE`/`CODE` output, so the
"which tool runs next" decision genuinely becomes part of the graph rather than fixed Python
sequencing. This must be demonstrably more than a relabeling: show a run where the two roles
actually disagree or iterate (e.g. Planner rejects a Coder output and asks for a narrower fix) in
the persisted history.

### 5. Optional cloud deployment

Deploy the FastAPI service to a free tier (Cloud Run or Render) for a live, shareable URL. Keep this
strictly optional and separated from core logic (an env var or config flag switching sandbox/report
paths), so local development and grading still work with zero cloud dependency.

### 6. Multimodal input

Extend `POST /resolve-issue` to accept an optional image upload (a stack-trace/error screenshot)
alongside plain text, using Gemini's multimodal input to extract a `bug_description` from the image
before running the existing pipeline unchanged from that point on.

### Definition of done for Phase 2

- All Phase 1 functionality and its 8 passing tests still work unchanged.
- Docker sandbox is the default execution path for every test run (subprocess remains only as a
  documented, opt-in fallback).
- Indexing is namespaced per repo and incremental, verified by indexing two different repos back to
  back and confirming both remain queryable.
- The regression check distinguishes pre-existing failures from newly-introduced ones, verified
  against a fixture repo seeded with one pre-existing unrelated failure plus the target bug.
- The orchestration refactor is demonstrable as a real improvement — a run history showing more than
  one cooperating role, not a renamed single loop.
- If cloud deployment is included, the deployed URL responds correctly to a live `/resolve-issue`
  call.
- Multimodal input: an uploaded screenshot of a real traceback produces a `bug_description` that
  leads to the same fix as the equivalent hand-typed description on the same fixture.

---

## What NOT to do

- Do not use any paid API tier or any service requiring a credit card.
- Do not skip the guardrails module or treat it as a comment/docstring — it must be enforced code,
  as it already is in Phase 1.
- Do not start Phase 2 work in a way that breaks Phase 1's demo fixtures or its 8 passing tests.
- Do not use `gemini-2.5-*` models.
- Do not use `shell=True` in any subprocess call, in Phase 1 or inside the Phase 2 sandbox runner.
- Do not silently change the `GeminiAPI`/`GroqAPI` env var names — they're referenced throughout
  `resume_version/README.md`, `.env.example`, and the codebase; renaming them is a breaking change
  with no engineering upside.
