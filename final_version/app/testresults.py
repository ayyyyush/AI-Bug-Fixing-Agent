"""Structured test results.

The first final_version regex-parsed pytest's stdout. That silently produced an
EMPTY outcome set for collection errors and timeouts -- which the regression
check read as "zero new failures". Here results come from pytest's JUnit XML,
which records collection errors as ERROR test cases, and a run whose XML is
missing/unreadable is reported as an infrastructure error, never as a pass.
"""

import re
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple

_FRAME_RE = re.compile(r"^(?P<file>[^\s:'\"]+\.py):(?P<line>\d+): in (?P<func>\S+)", re.MULTILINE)
_E_LINE_RE = re.compile(r"^E\s+(?P<text>\S.*)$", re.MULTILINE)
_EXC_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception|Exit|Interrupt))\b")


def make_id(classname: str, name: str) -> str:
    """Stable id: 'tests.test_ledger' + 'test_x' -> 'tests/test_ledger::test_x'."""
    module = (classname or "").replace(".", "/")
    return f"{module}::{name}" if module else name


def parse_junit(path: str) -> Optional[Tuple[Dict[str, str], Dict[str, str]]]:
    """Return (outcomes, failure_text) or None if the XML is missing/unreadable."""
    try:
        tree = ET.parse(path)
    except (OSError, ET.ParseError):
        return None

    outcomes: Dict[str, str] = {}
    failures: Dict[str, str] = {}
    for case in tree.getroot().iter("testcase"):
        tid = make_id(case.get("classname", ""), case.get("name", "?"))
        failure = case.find("failure")
        error = case.find("error")
        skipped = case.find("skipped")
        if failure is not None:
            outcomes[tid] = "FAILED"
            failures[tid] = _node_text(failure)
        elif error is not None:
            outcomes[tid] = "ERROR"
            failures[tid] = _node_text(error)
        elif skipped is not None:
            outcomes[tid] = "SKIPPED"
        else:
            outcomes[tid] = "PASSED"
    return outcomes, failures


def _node_text(node: ET.Element) -> str:
    text = (node.text or "").strip()
    msg = node.get("message") or ""
    return text if text else msg


def extract_frames(text: str) -> List[Tuple[str, int, str]]:
    """Traceback frames (file, line, function), outermost first -- pytest --tb=short format."""
    return [(m.group("file"), int(m.group("line")), m.group("func")) for m in _FRAME_RE.finditer(text or "")]


def error_line(text: str) -> str:
    """The final 'E   SomeError: message' line of a failure, or ''."""
    lines = [m.group("text").strip() for m in _E_LINE_RE.finditer(text or "")]
    for line in lines:
        if _EXC_RE.search(line):
            return line[:240]
    return lines[0][:240] if lines else ""


def error_type(text: str) -> Optional[str]:
    line = error_line(text)
    m = _EXC_RE.search(line)
    return m.group(1) if m else None


def compact_failure(text: str, max_chars: int = 600) -> str:
    """Keep the frames and the E-lines (the signal), drop long assertion diffs."""
    keep: List[str] = []
    for line in (text or "").splitlines():
        s = line.rstrip()
        if _FRAME_RE.match(s) or s.startswith("E ") or s.startswith("    "):
            keep.append(s)
        if sum(len(k) + 1 for k in keep) > max_chars:
            break
    out = "\n".join(keep) if keep else (text or "")[:max_chars]
    return out[:max_chars]


def failure_digest(failure_text: Dict[str, str], ids: List[str], per_test: int = 600, total: int = 1500) -> str:
    """Compact, bounded digest of the selected tests' failures (what the LLM actually needs)."""
    parts: List[str] = []
    used = 0
    for tid in ids:
        if tid not in failure_text:
            continue
        block = f"[{tid}]\n{compact_failure(failure_text[tid], per_test)}"
        if used + len(block) > total:
            break
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts)
