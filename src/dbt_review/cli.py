"""dbt-review --base base/manifest.json --head target/manifest.json [--out comment.md] [--fail-on high]"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .comment import ClaudeWriter, TemplateWriter, Writer, guarded_narrative, render, sql_diffs
from .manifest import Manifest
from .rules import Severity, review


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="dbt-review")
    p.add_argument("--base", type=Path, required=True, help="manifest.json from the base branch")
    p.add_argument("--head", type=Path, required=True, help="manifest.json from the PR branch")
    p.add_argument("--out", type=Path, help="write the markdown comment here (default: stdout)")
    p.add_argument("--fail-on", choices=["high", "medium", "never"], default="high")
    args = p.parse_args(argv)

    base, head = Manifest.load(args.base), Manifest.load(args.head)
    result = review(base, head)
    diffs = sql_diffs(base, head, result)
    writer: Writer = ClaudeWriter() if os.environ.get("ANTHROPIC_API_KEY") else TemplateWriter()
    narrative, writer_name, note = guarded_narrative(writer, result, base, head, diffs)
    if note:
        print(f"narrative guardrail: {note}", file=sys.stderr)
    comment = render(result, narrative, writer_name, note)
    if args.out:
        args.out.write_text(comment)
    else:
        sys.stdout.write(comment)
    threshold = {"high": Severity.HIGH, "medium": Severity.MEDIUM}.get(args.fail_on)
    return 1 if threshold is not None and result.risk >= threshold else 0


if __name__ == "__main__":
    sys.exit(main())
