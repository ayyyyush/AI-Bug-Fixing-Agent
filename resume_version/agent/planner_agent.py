"""ReAct-style orchestration loop: Thought -> Action -> Observation, repeating
until tests pass or the guardrail retry cap is hit.

LLM provider: Gemini first (gemini-3-flash-preview, falling back to
gemini-3.1-flash-lite), then Groq (llama-3.3-70b-versatile) if Gemini is
unavailable or its quota is exhausted.

Runnable standalone:
    python -m agent.planner_agent
"""

import os
import re
import sys
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.guardrails import RunBudget
from agent.tools import TOOLS

load_dotenv()

GEMINI_API_KEY = os.getenv("GeminiAPI")
GROQ_API_KEY = os.getenv("GroqAPI")

GEMINI_MODELS = ["gemini-3-flash-preview", "gemini-3.1-flash-lite"]
GROQ_MODEL = "llama-3.3-70b-versatile"

# A single hung network call must never be able to block the whole run past
# its wall-clock budget (agent/guardrails.py only checks the budget *between*
# attempts), so every provider call gets an explicit client-side timeout.
LLM_CALL_TIMEOUT_SECONDS = 60

_gemini_client = None
_groq_client = None


def _get_gemini_client():
    global _gemini_client
    if _gemini_client is None and GEMINI_API_KEY:
        from google import genai
        from google.genai import types

        _gemini_client = genai.Client(
            api_key=GEMINI_API_KEY,
            http_options=types.HttpOptions(timeout=LLM_CALL_TIMEOUT_SECONDS * 1000),
        )
    return _gemini_client


def _get_groq_client():
    global _groq_client
    if _groq_client is None and GROQ_API_KEY:
        from groq import Groq

        _groq_client = Groq(api_key=GROQ_API_KEY, timeout=LLM_CALL_TIMEOUT_SECONDS)
    return _groq_client


def call_llm(prompt: str) -> Dict[str, str]:
    """Call Gemini first (with model fallback), then Groq as a secondary provider.

    Returns {"text": ..., "provider": ..., "model": ...}.
    Raises RuntimeError only if every provider/model attempt fails.
    """
    errors = []

    gemini_client = _get_gemini_client()
    if gemini_client is not None:
        for model in GEMINI_MODELS:
            try:
                response = gemini_client.models.generate_content(model=model, contents=prompt)
                return {"text": response.text, "provider": "gemini", "model": model}
            except Exception as e:
                errors.append(f"gemini/{model}: {e}")

    groq_client = _get_groq_client()
    if groq_client is not None:
        try:
            response = groq_client.chat.completions.create(
                model=GROQ_MODEL,
                messages=[{"role": "user", "content": prompt}],
            )
            return {"text": response.choices[0].message.content, "provider": "groq", "model": GROQ_MODEL}
        except Exception as e:
            errors.append(f"groq/{GROQ_MODEL}: {e}")

    if not errors:
        raise RuntimeError("No LLM provider configured: set GeminiAPI and/or GroqAPI in .env")
    raise RuntimeError("All LLM providers failed: " + " | ".join(errors))


PATCH_PROMPT_TEMPLATE = """You are an autonomous Python bug-fixing agent.

Bug description:
{bug_description}

Symbols retrieval identified as most relevant to this bug:
{symbols_block}

Below are the FULL, CURRENT contents of every file those symbols live in.
This is the complete, authoritative source - nothing has been omitted.
{files_block}
{failure_block}
Your job: produce a plan and a full corrected version of ONE of the files
shown above that fixes the bug.

Rules:
- Copy the file's full current contents exactly, then apply the MINIMAL
  change needed to fix the bug. Do not remove, rename, or rewrite any
  function/class that is not directly responsible for the bug.
- Do not invent functions, files, or behavior that isn't shown above.

Respond in EXACTLY this format, with no extra commentary outside it and no markdown formatting:

PLAN:
<one or two sentence natural-language repair plan>

FILE:
<the single file path to modify, exactly as shown above>

CODE:
<the FULL corrected source code for that file - the entire file content, not a diff>
END_CODE
"""


def build_prompt(
    bug_description: str,
    context: List[Dict[str, Any]],
    file_contents: Dict[str, str],
    last_failure: Optional[str] = None,
) -> str:
    symbols_block = (
        "\n".join(f"- {c['symbol_name']} ({c['symbol_type']}) in {c['file_path']}" for c in context)
        or "(no context retrieved)"
    )

    files_block = (
        "\n\n".join(f"--- FULL CONTENTS OF {path} ---\n{content}" for path, content in file_contents.items())
        or "(no file contents available)"
    )

    failure_block = ""
    if last_failure:
        failure_block = (
            f"\nThe previous patch attempt failed with this test output:\n{last_failure}\n"
            "Fix the underlying issue causing this failure.\n"
        )

    return PATCH_PROMPT_TEMPLATE.format(
        bug_description=bug_description,
        symbols_block=symbols_block,
        files_block=files_block,
        failure_block=failure_block,
    )


class PatchParseError(Exception):
    pass


def parse_structured_response(text: str) -> Dict[str, str]:
    """Parse the LLM's delimited PLAN / FILE / CODE response into a dict."""
    cleaned = text.replace("**", "")

    plan_match = re.search(r"PLAN:\s*(.*?)\s*FILE:", cleaned, re.DOTALL)
    file_match = re.search(r"FILE:\s*(.*?)\s*CODE:", cleaned, re.DOTALL)
    code_match = re.search(r"CODE:\s*(.*?)\s*(END_CODE|$)", cleaned, re.DOTALL)

    if not (plan_match and file_match and code_match):
        raise PatchParseError(f"Could not parse structured LLM response:\n{text}")

    plan = plan_match.group(1).strip()
    file_path = file_match.group(1).strip().strip("`")
    code = code_match.group(1).strip()

    # Strip a markdown code fence if the model wrapped the code in one anyway.
    code = re.sub(r"^```[a-zA-Z]*\n", "", code)
    code = re.sub(r"\n```$", "", code)

    if not plan or not file_path or not code:
        raise PatchParseError(f"Structured response had an empty section:\n{text}")

    return {"plan": plan, "file_path": file_path, "code": code}


def run_react_loop(repo_path: str, bug_description: str, budget: RunBudget) -> Dict[str, Any]:
    """Thought -> Action -> Observation, repeating until tests pass or the budget runs out."""
    history: List[Dict[str, Any]] = []

    # Thought: always retrieve context first.
    history.append({"step": "thought", "detail": "Retrieve relevant code context for the bug description."})
    context = TOOLS["retrieve_context"](bug_description, 3)
    history.append({"step": "action", "tool": "retrieve_context", "input": {"query": bug_description, "top_k": 3}})
    history.append(
        {
            "step": "observation",
            "detail": f"Retrieved {len(context)} chunk(s).",
            "chunks": [c["symbol_name"] for c in context],
        }
    )

    # Thought: retrieval only surfaces fragments — read the full current file
    # for each unique file it pointed at, so the LLM edits real content
    # instead of reconstructing a whole file from memory of one function.
    unique_file_paths = list(dict.fromkeys(c["file_path"] for c in context))
    history.append({"step": "thought", "detail": "Read full current contents of each retrieved file."})
    file_contents: Dict[str, str] = {}
    for path in unique_file_paths:
        try:
            file_contents[path] = TOOLS["read_file"](path)
        except OSError as e:
            history.append({"step": "observation", "detail": f"Could not read {path}: {e}"})
    history.append({"step": "action", "tool": "read_file", "input": {"paths": unique_file_paths}})
    history.append({"step": "observation", "detail": f"Read {len(file_contents)} full file(s)."})

    last_failure: Optional[str] = None
    final_status = "failed"
    final_patch: Optional[Dict[str, str]] = None

    while budget.can_retry():
        budget.record_attempt()
        attempt_record: Dict[str, Any] = {"attempt": budget.attempts}

        history.append(
            {
                "step": "thought",
                "detail": f"Attempt {budget.attempts}: ask the LLM for a patch."
                + (" Feeding back the previous test failure." if last_failure else ""),
            }
        )

        prompt = build_prompt(bug_description, context, file_contents, last_failure)
        try:
            llm_result = call_llm(prompt)
        except RuntimeError as e:
            attempt_record.update({"status": "llm_error", "error": str(e)})
            history.append({"step": "observation", "detail": f"LLM call failed: {e}"})
            history.append(attempt_record)
            break

        attempt_record["provider"] = llm_result["provider"]
        attempt_record["model"] = llm_result["model"]

        try:
            parsed = parse_structured_response(llm_result["text"])
        except PatchParseError as e:
            last_failure = f"Your previous response could not be parsed: {e}"
            attempt_record.update({"status": "parse_error", "raw_response": llm_result["text"]})
            history.append({"step": "observation", "detail": "Failed to parse structured LLM response."})
            history.append(attempt_record)
            continue

        attempt_record.update({"plan": parsed["plan"], "file": parsed["file_path"]})
        history.append(
            {"step": "action", "tool": "write_patch", "input": {"path": parsed["file_path"], "plan": parsed["plan"]}}
        )

        write_ok, write_msg = TOOLS["write_patch"](parsed["file_path"], parsed["code"], repo_path)
        history.append({"step": "observation", "detail": write_msg})

        if not write_ok:
            last_failure = write_msg
            attempt_record.update({"status": "guardrail_rejected", "guardrail_message": write_msg})
            history.append(attempt_record)
            continue

        history.append({"step": "action", "tool": "run_tests", "input": {"repo_path": repo_path}})
        passed, test_output = TOOLS["run_tests"](repo_path)
        history.append(
            {
                "step": "observation",
                "detail": "Tests passed." if passed else "Tests failed.",
                "output": test_output[-2000:],
            }
        )

        attempt_record.update(
            {"status": "tests_passed" if passed else "tests_failed", "test_output": test_output[-2000:]}
        )
        history.append(attempt_record)

        if passed:
            final_status = "success"
            final_patch = {"file": parsed["file_path"], "code": parsed["code"]}
            break

        last_failure = test_output

    return {
        "status": final_status,
        "attempts": budget.attempts,
        "final_patch": final_patch,
        "history": history,
    }


if __name__ == "__main__":
    sample_repo = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample_repo")
    from agent import retriever

    retriever.index_repo(sample_repo)

    budget = RunBudget(max_retries=3, timeout_seconds=120)
    result = run_react_loop(
        sample_repo,
        "calculate_average_price crashes with a ZeroDivisionError when the cart is empty",
        budget,
    )
    print(f"status={result['status']}  attempts={result['attempts']}")
    if result["final_patch"]:
        print(f"final patch file: {result['final_patch']['file']}")
