"""STAGE 6 -- Coding agent (search/replace edits).

The first final_version asked the model to re-emit WHOLE files. That costs
output tokens proportional to file size, invites silent truncation or dropped
functions, and can't be used on large files. Here the model returns small
SEARCH/REPLACE edit blocks (the format popularised by Aider):

    FILE: bank/ledger.py
    <<<<<<< SEARCH
        return sum(e["cents"] for e in entries if e["date"] < date)
    =======
        return sum(e["cents"] for e in entries if e["date"] <= date)
    >>>>>>> REPLACE

The blocks are applied to the file as it is on disk; a SEARCH block must match
exactly once, otherwise a precise error (with the closest real lines) goes back
to the model -- far cheaper than a whole-file retry. Output tokens drop to a few
dozen per fix, the diff is minimal by construction, and the model only needs to
SEE the relevant code, not whole files.

The prompt is also bounded: relevant code (packed by the retriever), the
target-test traceback digest, and -- on retries -- the previous patch plus
only the failure of the tests that matter. It never includes whole pytest
output.

Runnable standalone:
    python -m app.coding_agent
"""

import difflib
import os
import re
from typing import Dict, List, Optional, Tuple

from app.llm_client import call_llm
from app.models import Diff, IssueSpec, RankedContext, RepairPlan

PREVIOUS_MARKER = "PREVIOUS ATTEMPT (it did not work -- do not repeat it)"

CODING_PROMPT_TEMPLATE = """You are the coding stage of an automated bug-repair agent. Fix the bug with the SMALLEST possible change.

ISSUE: {issue}

ROOT-CAUSE HYPOTHESIS: {hypothesis}
PLAN: {steps}
{evidence_block}
CODE (paths are relative to the repo root; only "editable" files may be changed):
{files_block}
{previous_block}
RULES
- Edit only the code responsible for the bug. Never edit tests. Never delete or rename existing functions/classes.
- Each SEARCH block must be copied EXACTLY from the code above (same indentation) and must match only one place; include 1-2 neighbouring lines if needed to make it unique.
- Output ONLY the format below. No explanations, no markdown fences.

FORMAT
SUMMARY: <one sentence describing the fix>

FILE: <relative/path.py>
<<<<<<< SEARCH
<exact existing lines>
=======
<replacement lines>
>>>>>>> REPLACE
"""


class PatchParseError(Exception):
    """The model's response did not contain any usable edit."""


class PatchApplyError(PatchParseError):
    """An edit could not be applied to the file on disk (no/ambiguous match, bad path)."""


def _rel(path: str, root: str) -> str:
    return os.path.relpath(path, root).replace("\\", "/") if root else path


def _files_block(ctx: RankedContext) -> str:
    if not ctx.views:
        return "(no code retrieved)"
    parts = []
    for path, text in ctx.views.items():
        tag = "READ-ONLY test context" if path in ctx.read_only else "editable"
        parts.append(f"=== FILE: {_rel(path, ctx.repo_root)} ({tag}) ===\n{text}")
    return "\n\n".join(parts)


def build_prompt(
    issue: IssueSpec,
    plan: RepairPlan,
    ctx: RankedContext,
    last_attempt: Optional[Dict[str, str]] = None,
) -> str:
    steps = " ".join(f"{i + 1}) {s}" for i, s in enumerate(plan.steps)) or "(none)"
    ev = ctx.evidence
    evidence_block = ""
    if ev and ev.digest:
        evidence_block = f"\nFAILING TEST(S) THAT MUST PASS AFTER THE FIX:\n{ev.digest}\n"

    previous_block = ""
    if last_attempt:
        diff_text = (last_attempt.get("diff") or "").strip()
        previous_block = (
            f"\n{PREVIOUS_MARKER}\n"
            f"{diff_text[:1800] if diff_text else '(no patch could be applied)'}\n"
            f"WHY IT FAILED: {(last_attempt.get('failure') or '').strip()[:1300]}\n"
        )

    issue_text = (issue.raw_text if len(issue.raw_text) <= 700 else issue.problem_statement).strip()
    return CODING_PROMPT_TEMPLATE.format(
        issue=issue_text,
        hypothesis=plan.root_cause_hypothesis or "(not established)",
        steps=steps,
        evidence_block=evidence_block,
        files_block=_files_block(ctx),
        previous_block=previous_block,
    )


# --- parsing ------------------------------------------------------------------

_FILE_RE = re.compile(r"^FILE:\s*(.+?)\s*$", re.MULTILINE)
_BLOCK_RE = re.compile(r"<<<<<<< SEARCH[ \t]*\n(.*?)\n?=======[ \t]*\n(.*?)\n?>>>>>>> REPLACE", re.DOTALL)
_LEGACY_RE = re.compile(r"FILE:\s*(.*?)\s*CODE:\s*(.*?)\s*END_FILE", re.DOTALL)


def _strip_fence(code: str) -> str:
    code = re.sub(r"^```[a-zA-Z]*\n", "", code.strip("\n"))
    return re.sub(r"\n```\s*$", "", code)


def parse_edits(text: str) -> Tuple[str, Dict[str, List[Tuple[str, str]]]]:
    """-> (summary, {raw_path: [(search, replace), ...]})"""
    cleaned = text.replace("**", "")
    summary_match = re.search(r"SUMMARY:\s*(.*?)\s*(?:\n\s*\n|\nFILE:)", cleaned, re.DOTALL)
    summary = summary_match.group(1).strip() if summary_match else ""

    edits: Dict[str, List[Tuple[str, str]]] = {}
    matches = list(_FILE_RE.finditer(cleaned))
    for i, m in enumerate(matches):
        raw_path = m.group(1).strip().strip("`").strip()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(cleaned)
        for b in _BLOCK_RE.finditer(cleaned[m.end() : end]):
            edits.setdefault(raw_path, []).append((b.group(1), b.group(2)))
    if edits:
        return summary, edits

    # fallback: legacy whole-file blocks -> one edit that replaces everything
    legacy = _LEGACY_RE.findall(cleaned)
    for raw_path, code in legacy:
        edits.setdefault(raw_path.strip().strip("`"), []).append(("\0WHOLE_FILE\0", _strip_fence(code)))
    if not edits:
        raise PatchParseError(
            "Could not find any `FILE:` + `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` edit block in the response:\n"
            + text[:600]
        )
    return summary, edits


def _resolve_path(raw: str, repo_root: str, known: List[str]) -> str:
    raw = raw.replace("\\", "/").strip()
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    candidate = os.path.normpath(os.path.join(repo_root, raw))
    if os.path.isfile(candidate) or not known:
        return candidate
    suffix_matches = [k for k in known if k.replace("\\", "/").endswith("/" + raw) or os.path.basename(k) == os.path.basename(raw)]
    if len(suffix_matches) == 1:
        return suffix_matches[0]
    return candidate


def _all_repo_py(repo_root: str) -> List[str]:
    out = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d not in {".git", "__pycache__", "node_modules", ".venv", "venv"}]
        out.extend(os.path.join(dirpath, f) for f in filenames if f.endswith(".py"))
    return out


def _apply_one(text: str, search: str, replace: str, rel: str) -> str:
    if search == "\0WHOLE_FILE\0":
        return replace
    if search.strip() == "":
        if text.strip():
            raise PatchApplyError(f"{rel}: an empty SEARCH block is only allowed when creating a new file.")
        return replace

    count = text.count(search)
    if count == 1:
        return text.replace(search, replace, 1)
    if count > 1:
        raise PatchApplyError(
            f"{rel}: the SEARCH block matches {count} places. Include 1-2 neighbouring lines so it matches exactly one."
        )

    # tolerate trailing-whitespace / blank-line differences: match on stripped lines
    t_lines = text.split("\n")
    s_lines = [l.rstrip() for l in search.strip("\n").split("\n")]
    matches = [
        i for i in range(len(t_lines) - len(s_lines) + 1)
        if [l.rstrip() for l in t_lines[i : i + len(s_lines)]] == s_lines
    ]
    if len(matches) == 1:
        i = matches[0]
        r_lines = replace.strip("\n").split("\n") if replace.strip("\n") else []
        return "\n".join(t_lines[:i] + r_lines + t_lines[i + len(s_lines) :])

    close = difflib.get_close_matches(s_lines[0].strip(), [l.strip() for l in t_lines if l.strip()], n=3, cutoff=0.5)
    hint = ("\nClosest existing lines:\n  " + "\n  ".join(close)) if close else ""
    raise PatchApplyError(
        f"{rel}: the SEARCH block does not match the file. Copy the lines exactly as they appear in the code shown "
        f"(same indentation).{hint}"
    )


def build_diff(
    summary: str,
    edits: Dict[str, List[Tuple[str, str]]],
    ctx: RankedContext,
) -> Diff:
    repo_root = ctx.repo_root
    known = list(ctx.file_contents) or _all_repo_py(repo_root)
    files_changed: Dict[str, str] = {}
    diff_parts: List[str] = []
    n_edits = 0

    for raw_path, blocks in edits.items():
        path = _resolve_path(raw_path, repo_root, known)
        rel = _rel(path, repo_root)
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                original = f.read()
        else:
            original = ""
        text = original
        for search, replace in blocks:
            text = _apply_one(text, search, replace, rel)
            n_edits += 1
        if text == original:
            raise PatchApplyError(f"{rel}: the edit changes nothing.")
        files_changed[path] = text
        diff_parts.append(
            "".join(
                difflib.unified_diff(
                    original.splitlines(keepends=True), text.splitlines(keepends=True),
                    fromfile=f"a/{rel}", tofile=f"b/{rel}",
                )
            )
        )
    return Diff(files_changed=files_changed, unified_diff="\n".join(diff_parts), summary=summary or "Automated fix", edits=n_edits)


def generate_patch(
    issue: IssueSpec,
    plan: RepairPlan,
    ctx: RankedContext,
    last_attempt: Optional[Dict[str, str]] = None,
    attempt: int = 1,
) -> Diff:
    prompt = build_prompt(issue, plan, ctx, last_attempt)
    result = call_llm(prompt, purpose=f"coding (attempt {attempt})")
    summary, edits = parse_edits(result.text)
    return build_diff(summary, edits, ctx)


if __name__ == "__main__":
    from app import sandbox
    from app.grounding import build_evidence
    from app.planning_agent import create_repair_plan
    from app.repo_analyzer import analyze_repo
    from app.retrieval import retrieve_context

    repo = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "shop_checkout")
    text = "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total."
    spec = IssueSpec(raw_text=text, problem_statement=text, expected_behavior="", observed_behavior=text)
    rm = analyze_repo(repo, use_cache=False)
    base = sandbox.run_baseline(repo, "cli")
    ev = build_evidence(spec, base, rm)
    ctx = retrieve_context(spec, rm, evidence=ev)
    plan = create_repair_plan(spec, ctx)
    print(build_prompt(spec, plan, ctx))
    sandbox.cleanup_workdir(base.workdir)
