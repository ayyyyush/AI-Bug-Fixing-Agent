# LIBRARIES.md — dependencies used in `resume_version/`

Every entry below was verified against the license metadata of the actually
installed package (`pip show <pkg>` and, where that field was blank, the
package's own PyPI trove classifiers via `importlib.metadata`) — not
recalled from memory. Versions are what was installed in this project's
environment at the time of writing; check `pip show <package>` yourself if
you want current numbers.

| Package | Version seen | License |
|---|---|---|
| fastapi | 0.122.0 | MIT |
| uvicorn | 0.38.0 | BSD-3-Clause |
| chromadb | 1.5.9 | Apache-2.0 |
| sentence-transformers | 6.0.1 | Apache-2.0 |
| google-genai | 1.60.0 | Apache-2.0 |
| groq | 1.7.0 | Apache-2.0 |
| pytest | 9.1.1 | MIT |
| python-dotenv | 1.2.1 | BSD-3-Clause |

**Portfolio/interview-use implication: none for any of them.** MIT,
BSD-3-Clause, and Apache-2.0 are all OSI-approved permissive licenses. None
of them are copyleft (no GPL/AGPL anywhere in this list), so nothing here
requires this project's own source to be published, licensed a particular
way, or accompanied by anything beyond the ordinary "keep the library's own
copyright notice" obligation that applies to using any open-source library
at all. Showing this project in an interview, on a resume, or in a private
or public repo carries no license-driven restriction or disclosure
obligation from any dependency in this list.

---

## fastapi — MIT

Provides the whole REST layer in `main.py`: the `FastAPI()` app instance,
the `@app.get`/`@app.post` route decorators for `/`, `/index-repo`,
`/resolve-issue`, and `/report/{run_id}`, and the automatic OpenAPI/Swagger
UI at `/docs` that's used to demo the API interactively without writing a
frontend. Request bodies (`IndexRepoRequest`, `ResolveIssueRequest`) are
defined as Pydantic models and FastAPI handles validation and JSON parsing
for them automatically.

## uvicorn — BSD-3-Clause

The ASGI server that actually runs the FastAPI app (`uvicorn main:app
--reload`). FastAPI defines the application; uvicorn is what listens on a
socket, accepts HTTP connections, and dispatches them into that
application. Without it, `main.py` would just define an app object with no
way to actually serve it over HTTP.

## chromadb — Apache-2.0

The local, persistent vector database used in `agent/retriever.py`. Stores
one embedding per AST-extracted code chunk (function/class), along with
metadata (`file_path`, `symbol_name`, `symbol_type`, line numbers), in a
`PersistentClient` backed by files under `chroma_store/` — no server process
and no network calls, which is what makes the RAG pipeline fully local and
free. `retrieve_context()` queries this collection by embedding similarity
to find the code most relevant to a bug description.

## sentence-transformers — Apache-2.0

Produces the embeddings chromadb stores and queries, via the
`all-MiniLM-L6-v2` model loaded in `agent/retriever.py`'s `get_embedder()`.
Runs entirely on the local CPU/GPU with no API calls — this is what lets the
embedding half of the RAG pipeline be free and offline (after the one-time
model download on first use).

## google-genai — Apache-2.0

The official Gemini SDK, used in `agent/planner_agent.py`'s
`_get_gemini_client()`/`call_llm()` as the primary LLM provider. Sends the
structured patch-generation prompt (bug description + retrieved code +
prior failure trace) to `gemini-3-flash-preview` (falling back to
`gemini-3.1-flash-lite` if that model call fails) and returns the model's
plan/file/code response that `parse_structured_response()` then parses.

## groq — Apache-2.0

The official Groq SDK, used in the same `call_llm()` function as the
secondary/fallback LLM provider (model `llama-3.3-70b-versatile`) if every
Gemini attempt fails — e.g. the free Gemini daily quota is exhausted. Keeps
the whole pipeline usable without paying for either provider, since Groq
also has a free tier.

## pytest — MIT

Two separate jobs in this project. First, it's what `agent/tools.py`'s
`run_tests()` shells out to (`python -m pytest <repo_path> -v`) to actually
check whether an LLM-generated patch fixed the bug — this is the test
harness the ReAct loop's Observation step is built on. Second, it's what
runs this project's own test suite (`tests/test_agent.py`) to verify the
agent's guardrails, retry cap, and retriever behave correctly.

## python-dotenv — BSD-3-Clause

Loads `GeminiAPI` and `GroqAPI` out of a `.env` file into the process
environment via `load_dotenv()` in `agent/planner_agent.py`, so API keys
never need to be hardcoded or committed. Its default `load_dotenv()` search
walks upward from the calling file's directory, which is why the `.env` at
the repository root (one level above `resume_version/`) is found
automatically without needing a copy inside `resume_version/`.
