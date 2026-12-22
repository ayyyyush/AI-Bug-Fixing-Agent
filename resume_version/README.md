# Adaptive Repo-Aware AI Agent — Resume Version

An autonomous agent that takes a target code repository and a natural-language
bug description, retrieves the relevant code with a RAG pipeline, has an LLM
plan and generate a patch, applies it under an enforced safety layer, runs the
test suite, and — if tests fail — feeds the failure output back into another
LLM call to refine the patch. This repeats (ReAct-style: Thought → Action →
Observation) until tests pass or a retry budget is exhausted. The whole thing
is exposed as a REST API via FastAPI.

Runs 100% locally/free: local embeddings, local vector store, no Docker, and
free-tier LLM APIs (Gemini primary, Groq fallback).

## Architecture

```
                     ┌─────────────────────────┐
                     │   bug_description (NL)   │
                     └────────────┬─────────────┘
                                  │
                                  ▼
 ┌────────────────────────────────────────────────────────────┐
 │  agent/retriever.py — RAG                                   │
 │  1. index_repo(): walk *.py, chunk with `ast` (function/     │
 │     class boundaries), embed with all-MiniLM-L6-v2,         │
 │     store in ChromaDB (persistent, local)                   │
 │  2. retrieve_context(): embed bug_description, top-k query  │
 └────────────────────────────┬─────────────────────────────────┘
                               │ retrieved code chunks
                               ▼
 ┌────────────────────────────────────────────────────────────┐
 │  agent/planner_agent.py — ReAct loop                         │
 │                                                               │
 │   ┌─────────┐   ┌──────────┐   ┌─────────────┐               │
 │   │ Thought │──▶│  Action  │──▶│ Observation │──┐            │
 │   └─────────┘   └──────────┘   └─────────────┘  │            │
 │        ▲                                        │            │
 │        └────────── retry w/ failure trace ───────┘            │
 │                                                               │
 │   Action = call a tool from agent/tools.py:                  │
 │     retrieve_context | read_file | write_patch | run_tests   │
 │                                                               │
 │   LLM: Gemini (gemini-3-flash-preview →                      │
 │        gemini-3.1-flash-lite fallback), else Groq             │
 │        (llama-3.3-70b-versatile)                              │
 └────────────────────────────┬─────────────────────────────────┘
                               │ every write_patch call
                               ▼
 ┌────────────────────────────────────────────────────────────┐
 │  agent/guardrails.py — enforced safety layer                 │
 │   • path whitelist: writes confined to the target repo path  │
 │   • ast.parse() validation before any bytes hit disk          │
 │   • hard retry cap (max 3) + wall-clock timeout               │
 │   • subprocess tests: explicit timeout, never shell=True      │
 └────────────────────────────┬─────────────────────────────────┘
                               │
                               ▼
 ┌────────────────────────────────────────────────────────────┐
 │  agent/loop.py — resolve_issue()                              │
 │   orchestrates the above, writes reports/{run_id}.json        │
 └────────────────────────────┬─────────────────────────────────┘
                               │
                               ▼
                     ┌───────────────────┐
                     │  main.py (FastAPI) │
                     │  /index-repo       │
                     │  /resolve-issue    │
                     │  /report/{run_id}  │
                     └───────────────────┘
```

### Why these design choices

- **ReAct loop, not a fixed pipeline**: a linear "retrieve → generate → apply
  → test" pipeline can't react to *why* a patch failed. The ReAct loop feeds
  the actual pytest failure output back into the next LLM call as new
  observation, so retries are informed corrections, not blind repeats.
- **AST-based chunking, not line splitting**: splitting code every N lines
  can cut a function in half, destroying the semantic unit an LLM needs to
  reason about. Chunking on `ast.FunctionDef` / `ast.ClassDef` boundaries
  guarantees every retrieved chunk is a complete, coherent piece of code.
- **Guardrails as enforced code, not a convention**: `write_patch` in
  `tools.py` cannot write to disk except through `guardrails.py`, which
  checks the target path is inside the whitelisted repo and that the code
  parses with `ast.parse()` first. An LLM hallucinating a path outside the
  repo, or emitting broken syntax, is caught mechanically before any damage,
  not by hoping the prompt was followed.

## Project layout

```
resume_version/
├── .env.example
├── requirements.txt
├── main.py                  # FastAPI app
├── agent/
│   ├── retriever.py          # RAG: AST chunking + embeddings + ChromaDB
│   ├── tools.py               # named tools the ReAct loop calls
│   ├── guardrails.py          # enforced safety layer
│   ├── planner_agent.py       # ReAct loop + LLM calls (Gemini/Groq)
│   └── loop.py                 # resolve_issue() + JSON report writer
├── sample_repo/               # fixture 1: e-commerce checkout, 5 seeded bugs
│   ├── cart.py / checkout.py / discounts.py / inventory.py
│   ├── test_cart.py / test_checkout.py / test_discounts.py / test_inventory.py
│   └── BUGS.md                # answer key: which bug, where, and the fix
├── library_repo/               # fixture 2: book lending system, 3 seeded bugs
│   ├── catalog.py / members.py / lending.py
│   ├── test_catalog.py / test_members.py / test_lending.py
│   └── BUGS.md                # answer key for this fixture
├── reports/                    # JSON report per run (created at runtime)
├── demo.py                     # narratable one-command demo (see DEMO.md)
└── tests/
    └── test_agent.py           # tests for the agent's own code
```

Two structurally different sample repos are included on purpose — the
second one (`library_repo/`, a different domain, different file layout,
different bug types: a boolean-logic bug and an IndexError, versus
`sample_repo/`'s ZeroDivisionError/off-by-one/comparison/mutable-default/
KeyError) exists specifically to demonstrate that indexing, retrieval, and
patching generalize to any target repo rather than being tuned to one
fixture's shape. `demo.py` runs bugs from both.

See `ARCHITECTURE.md` for a deep-dive on every module, `LIBRARIES.md` for
license-verified dependency notes, and `DEMO.md` for a full live-demo
script.

## Setup

1. **Python**: 3.10+ recommended.
2. **Install dependencies** (from inside `resume_version/`):

   ```bash
   pip install -r requirements.txt
   ```

3. **API keys**: this project reads `GeminiAPI` and `GroqAPI` from a `.env`
   file. `python-dotenv`'s `load_dotenv()` searches upward from the calling
   file, so a `.env` at the repository root (one level above
   `resume_version/`) is found automatically — you don't need to duplicate it
   inside `resume_version/`. `.env.example` here shows the expected format:

   ```
   GeminiAPI=your_gemini_api_key_here
   GroqAPI=your_groq_api_key_here
   ```

   - Gemini key (free tier): https://aistudio.google.com/apikey
   - Groq key (free tier, used as fallback if Gemini's daily quota is hit):
     https://console.groq.com/keys

4. **First run note**: `sentence-transformers` downloads the
   `all-MiniLM-L6-v2` model (~90 MB) on first use and caches it locally —
   needs internet once, then works fully offline for embeddings.

## Running it

### As standalone modules (for demoing/explaining each piece)

```bash
# from resume_version/
python -m agent.retriever                 # index sample_repo/, run a sample query
python -m agent.guardrails                # demo: valid patch, invalid syntax, path escape, retry cap
python -m agent.tools                     # demo: retrieve_context, read_file, run_tests
python -m agent.planner_agent             # run the full ReAct loop once against sample_repo
python -m agent.loop                      # resolve_issue() end-to-end, writes a report
```

### As a REST API

```bash
# from resume_version/
uvicorn main:app --reload
```

Open http://127.0.0.1:8000/docs for the interactive Swagger UI.

### Running the test suites

```bash
# from resume_version/
python -m pytest tests/ -v          # tests for the agent's own code
python -m pytest sample_repo/ -v    # will show 5 failed, 5 passed — see sample_repo/BUGS.md
```

## Sample request/response — `POST /resolve-issue`

`sample_repo/BUGS.md` has the full answer key for all 5 seeded bugs, and
`DEMO.md` has a full live-demo script. This is real output from one actual
run (see "note on running this against the whole repo" below).

Request:

```json
POST /resolve-issue
{
  "repo_path": "sample_repo",
  "bug_description": "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total.",
  "max_retries": 2
}
```

Response (abridged — full `history` array omitted for brevity; see
`ARCHITECTURE.md` §4 for what the full history looks like):

```json
{
  "run_id": "85697849a17e",
  "repo_path": "F:\\Projects\\AI_IssueSolver\\resume_version\\sample_repo",
  "bug_description": "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total.",
  "status": "success",
  "attempts": 1,
  "max_retries": 2,
  "final_patch": {
    "file": "F:\\Projects\\AI_IssueSolver\\resume_version\\sample_repo\\checkout.py",
    "code": "def calculate_average_item_price(cart, prices):\n    if not cart:\n        return 0.0\n    total = cart_total(cart, prices)\n    return total / len(cart)\n"
  },
  "elapsed_seconds": 26.38,
  "report_path": "F:\\...\\resume_version\\reports\\85697849a17e.json"
}
```

Retrieve the full saved report later:

```
GET /report/85697849a17e
```

**Note on running this against the whole repo**: `sample_repo/` seeds 5
independent bugs (see `BUGS.md`), and `run_tests()` checks the *entire*
test suite, not just the test for the bug you described. Calling
`/resolve-issue` with only one bug fixed while the other 4 are still seeded
will correctly report `"status": "failed"`, because 4 unrelated tests are
still red — that's accurate regression-checking, not a malfunction. `DEMO.md`
explains this in full and `demo.py` handles it for you automatically.

## Definition of done (Phase 1)

- Runs end-to-end against the seeded bugs in `sample_repo/` (see `BUGS.md`
  and `demo.py`).
- Every module (`retriever.py`, `guardrails.py`, `tools.py`, `planner_agent.py`,
  `loop.py`) is runnable and testable independently — see the standalone
  commands above.
- `tests/test_agent.py` passes, covering guardrail rejection of invalid
  syntax and out-of-repo writes, retry-cap enforcement, and retrieval
  relevance ranking.
- Each `/resolve-issue` run produces a JSON report in `reports/`.
