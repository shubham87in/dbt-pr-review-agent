"""Turn a Review into a PR comment. The LLM writes the narrative; tables come from the rules."""

from __future__ import annotations

import difflib
import json
import os
import urllib.request
from typing import ClassVar, Protocol

from .guardrails import check_narrative
from .manifest import Manifest
from .rules import Review, Severity

BADGE = {Severity.HIGH: "🔴 HIGH", Severity.MEDIUM: "🟠 MEDIUM", Severity.LOW: "🟡 LOW", Severity.INFO: "🟢 INFO"}
SYSTEM = """You review dbt pull requests for a data platform team. You get findings computed by
deterministic rules, the blast radius, and the changed SQL. Write a short review (max 120 words):
what this PR risks in plain words, then a numbered list of concrete fixes, most important first.
Do not invent issues that are not in the findings. Do not restate the tables."""


class Writer(Protocol):
    name: str

    def narrative(self, review: Review, sql_diffs: dict[str, str]) -> str: ...


class TemplateWriter:
    """Deterministic narrative used in tests and when no API key is configured."""

    name = "template"

    FIXES: ClassVar[dict[str, str]] = {
        "breaking-column-removal": "Keep the old column (alias it) or update the downstream models in this PR.",
        "contract-column-removal": "Add a new model version instead of changing the existing contract.",
        "contract-type-change": "Add a new model version (`versions:`) instead of changing the contract in place.",
        "contract-disabled": "Re-enable the contract or explain why in the PR description.",
        "removed-model-in-use": "Migrate the downstream models before deleting this one.",
        "incremental-removed": "Keep `incremental` unless the table is small; note the cost change if intended.",
        "test-removed": "Restore the removed test, or replace it with a stronger one.",
        "missing-primary-key-test": "Add `unique` and `not_null` tests on the grain column.",
        "missing-description": "Add a model description in the YAML.",
        "select-star-public": "List columns explicitly so the public contract is deliberate.",
        "measure-changed": "Add a new measure and metric for the new definition, or tell the metric owners the "
        "numbers change.",
        "metric-changed": "Add a new metric for the new definition, or tell its consumers the numbers change.",
        "metric-removed": "Check Semantic Layer consumers outside dbt before deleting the metric.",
        "latest-version-bumped": "Pin callers that are not ready to the previous version, or migrate them in this PR.",
        "version-deprecated": "Migrate the pinned callers to the latest version before the deprecation date.",
        "version-removed-without-deprecation": "Set a `deprecation_date` on the version first and delete it once "
        "consumers have moved.",
    }

    def narrative(self, review: Review, sql_diffs: dict[str, str]) -> str:
        if not review.findings:
            return "No issues found by the rules. Looks safe to merge after normal review."
        high = [f for f in review.findings if f.severity == Severity.HIGH]
        lead = (
            f"This PR has {len(high)} breaking change{'s' if len(high) > 1 else ''} that will hit downstream consumers."
            if high
            else "No breaking changes, but a few things to tidy up before merging."
        )
        steps: list[str] = []
        seen: set[tuple[str, str]] = set()
        for f in review.findings:
            if f.rule in self.FIXES and (f.rule, f.model) not in seen:
                seen.add((f.rule, f.model))
                steps.append(f"{len(steps) + 1}. `{f.model}`: {self.FIXES[f.rule]}")
        return lead + "\n\n" + "\n".join(steps)


class ClaudeWriter:
    def __init__(self) -> None:
        self.model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
        self.name = f"anthropic:{self.model}"

    def narrative(self, review: Review, sql_diffs: dict[str, str]) -> str:
        payload = {
            "findings": [
                {"severity": f.severity.name, "rule": f.rule, "model": f.model, "message": f.message}
                for f in review.findings
            ],
            "blast_radius": review.blast_radius,
            "changed_sql": sql_diffs,
        }
        body = {
            "model": self.model,
            "max_tokens": 800,
            "system": SYSTEM,
            "messages": [{"role": "user", "content": json.dumps(payload)}],
        }
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(body).encode(),
            headers={
                "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            return "".join(b.get("text", "") for b in json.load(resp)["content"]).strip()


def sql_diffs(base: Manifest, head: Manifest, review: Review) -> dict[str, str]:
    """Unified diff of the SQL of each modified model, keyed by model name."""
    return {
        head.models[u].name: "".join(
            difflib.unified_diff(
                base.models[u].raw_code.splitlines(keepends=True), head.models[u].raw_code.splitlines(keepends=True)
            )
        )
        for u in review.modified
    }


def guarded_narrative(
    writer: Writer, review: Review, base: Manifest, head: Manifest, diffs: dict[str, str]
) -> tuple[str, str, str | None]:
    """(narrative, writer name, guardrail note). Falls back to the template if the LLM output fails the check."""
    template = TemplateWriter()
    if isinstance(writer, TemplateWriter):
        return writer.narrative(review, diffs), writer.name, None
    try:
        text = writer.narrative(review, diffs)
    except Exception as exc:  # noqa: BLE001 - network, quota, bad response: the rules still get posted
        return template.narrative(review, diffs), template.name, f"`{writer.name}` failed ({type(exc).__name__})"
    problems = check_narrative(text, review, base, head, diffs)
    if problems:
        return template.narrative(review, diffs), template.name, f"`{writer.name}` narrative rejected: " + "; ".join(problems)
    return text, writer.name, None


def render(review: Review, narrative: str, writer_name: str, guardrail_note: str | None = None) -> str:
    lines = [
        "## 🤖 dbt PR review",
        "",
        (
            f"**Risk: {BADGE[review.risk]}** · {len(review.added)} added · {len(review.modified)} modified · "
            f"{len(review.removed)} removed"
        ),
        "",
        narrative,
    ]
    if review.findings:
        lines += ["", "### Findings", "", "| Severity | Model | Rule | Detail |", "|---|---|---|---|"]
        lines += [f"| {BADGE[f.severity]} | `{f.model}` | {f.rule} | {f.message} |" for f in review.findings]
    if review.blast_radius:
        lines += ["", "### Blast radius", ""]
        lines += [f"- `{m}` → {', '.join(f'`{d}`' for d in ds)}" for m, ds in review.blast_radius.items()]
    lines += [
        "",
        f"<sub>Rules are deterministic; narrative by `{writer_name}`. Severity never comes from the LLM.</sub>",
    ]
    if guardrail_note:
        lines.append(f"<sub>Narrative guardrail: {guardrail_note}. Using the template instead.</sub>")
    return "\n".join(lines) + "\n"
