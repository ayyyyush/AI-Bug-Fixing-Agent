"""Standalone CLI for the hybrid retrieval package.

    python -m app.retrieval <repo_path> "<issue text>"
"""

import os
import sys

from app.models import IssueSpec
from app.repo_analyzer import analyze_repo
from app.retrieval import retrieve_context

if __name__ == "__main__":
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(root, "fixtures", "shop_checkout")
    text = (
        sys.argv[2]
        if len(sys.argv) > 2
        else "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total."
    )
    spec = IssueSpec(raw_text=text, problem_statement=text, expected_behavior="", observed_behavior=text)
    repo_map = analyze_repo(repo, use_cache=False)
    ctx = retrieve_context(spec, repo_map, top_k=6)
    print(f"issue_type:       {spec.issue_type}")
    print(f"retrievers_used:  {ctx.retrievers_used}")
    print(f"files read:       {list(ctx.file_contents.keys())}")
    for c in ctx.chunks:
        print(f"  {c.symbol_name:30s} score={c.score:.3f} role={c.role} sources={c.sources}")
