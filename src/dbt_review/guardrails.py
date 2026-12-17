"""Narrative guardrail: an LLM-written review may only talk about what the rules found.

The rules decide what is wrong; the LLM only explains it. This check rejects a narrative that names a
model, a column or a kind of issue the findings don't contain, so a hallucinated "this also breaks
`fct_payments`" never reaches a PR. A rejected narrative is replaced by the deterministic template.

What a narrative may name:

- models: those with a finding, plus the blast radius (changed models and their downstream models
  and exposures), which the LLM is given and the comment shows;
- columns: identifiers inside backticks in a finding message (columns, measures, metrics, SQL), plus identifiers on the changed lines of the SQL diff
  of a model with a finding (the LLM is shown that diff, e.g. the new name of a renamed column);
- dbt vocabulary (``not_null``, ``unique_key``, ``versions``, ...) and rule ids.

Kinds of issue (contract, incremental, removed test, primary key, description, ``select *``,
materialization, semantic layer (measures/metrics), model versions, "breaking") may be raised only if a
finding of that kind exists.
"""

from __future__ import annotations

import re

from .manifest import Manifest
from .rules import Review, Severity

DBT_TERMS = {
    "unique", "not_null", "accepted_values", "relationships", "unique_key", "unique_combination_of_columns",
    "incremental", "is_incremental", "incremental_strategy", "on_schema_change", "microbatch", "table", "view",
    "ephemeral", "materialized", "materialization", "contract", "enforced", "versions", "version",
    "latest_version", "deprecation_date", "access", "public", "protected", "private", "description", "select",
    "ref", "source", "config", "this", "dbt_utils", "dbt_expectations", "state", "modified", "dbt", "build",
    "data_type", "columns", "tests", "data_tests", "exposure", "exposures", "group_by", "full_refresh", "v",
    "semantic_model", "semantic_models", "measure", "measures", "metric", "metrics", "agg", "expr", "filter",
    "agg_params", "agg_time_dimension", "non_additive_dimension", "type_params", "count_distinct", "sum", "count",
    "where", "saved_query", "saved_queries", "Dimension", "TimeDimension", "Entity",
}  # fmt: skip

# kind of issue -> (pattern in the narrative, rules that license it)
ISSUES: dict[str, tuple[re.Pattern[str], set[str]]] = {
    "contract": (
        re.compile(r"\bcontract", re.IGNORECASE),
        # select-star-public is about columns leaking into a public model's contract
        {"contract-column-removal", "contract-type-change", "contract-disabled", "select-star-public"},
    ),
    "incremental": (re.compile(r"\bincremental\b", re.IGNORECASE), {"incremental-removed"}),
    "materialization": (
        re.compile(r"\bmateriali[sz]", re.IGNORECASE),
        {"incremental-removed", "materialization-change"},
    ),
    "removed test": (
        re.compile(
            r"\btests?\b[^.\n]{0,25}\b(removed|deleted|dropped)\b|\b(removed|deleted|dropped)\b[^.\n]{0,25}\btests?\b",
            re.IGNORECASE,
        ),
        {"test-removed"},
    ),
    "primary key": (re.compile(r"primary[- ]key", re.IGNORECASE), {"missing-primary-key-test"}),
    "missing description": (
        # "a description", "no description", "add a model description"; not "the PR description"
        re.compile(r"\b(no|missing|without|add|a|an)\s+(model\s+)?description\b|\bundocumented\b", re.IGNORECASE),
        {"missing-description"},
    ),
    "semantic layer": (
        re.compile(r"\b(measures?|metrics?|semantic)\b", re.IGNORECASE),
        {"measure-changed", "metric-changed", "metric-removed"},
    ),
    "model version": (
        re.compile(r"\blatest[_ ]version\b|\bdeprecat|\bv\d+\b|\bversions?\b", re.IGNORECASE),
        {"latest-version-bumped", "version-deprecated", "version-removed-without-deprecation", "contract-type-change",
         "contract-column-removal"},  # the template's fix for contract changes is "add a new model version"
    ),
    "select *": (re.compile(r"select\s*\*", re.IGNORECASE), {"select-star-public"}),
    "breaking change": (
        re.compile(r"(?<!\bno )(?<!\bnot )(?<!n't )\bbreak(s|ing)?\b", re.IGNORECASE),
        set(),  # licensed by any HIGH finding, see below
    ),
}

BACKTICKED = re.compile(r"`([^`\n]+)`")
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SNAKE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")


def _diff_identifiers(diff: str) -> set[str]:
    changed = [line[1:] for line in diff.splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")]
    return {t.lower() for line in changed for t in IDENT.findall(line)}


def check_narrative(
    text: str, review: Review, base: Manifest, head: Manifest, sql_diffs: dict[str, str] | None = None
) -> list[str]:
    """Problems with an LLM narrative; empty means it may be posted."""
    if not text.strip():
        return ["narrative is empty"]
    sql_diffs = sql_diffs or {}
    flagged = {f.model for f in review.findings}
    models_ok = flagged | set(review.blast_radius)
    models_ok |= {d.removesuffix(" (exposure)") for ds in review.blast_radius.values() for d in ds}
    columns_ok = {
        t.lower() for f in review.findings for span in BACKTICKED.findall(f.message) for t in IDENT.findall(span)
    }
    for model in flagged:
        columns_ok |= _diff_identifiers(sql_diffs.get(model, ""))
    rules = {f.rule for f in review.findings}
    known_models = {m.name for m in (*base.models.values(), *head.models.values())}
    known_models |= {e.get("name", u.split(".")[-1]) for u, e in (*base.exposures.items(), *head.exposures.items())}
    known_columns = {c.lower() for m in (*base.models.values(), *head.models.values()) for c in m.columns}
    known_semantic = {
        x["name"] for x in (*base.metrics.values(), *head.metrics.values(), *base.semantic_models.values(),
                            *head.semantic_models.values())
    }  # fmt: skip

    candidates = {t for span in BACKTICKED.findall(text) for t in IDENT.findall(span)} | set(SNAKE.findall(text))
    problems = []
    for token in sorted(candidates):
        low = token.lower()
        if token in models_ok or low in columns_ok or low in DBT_TERMS or token in rules:
            continue
        if token in known_models:
            problems.append(f"mentions model `{token}`, which has no finding")
        elif token in known_semantic:
            problems.append(f"mentions metric or semantic model `{token}`, which has no finding")
        elif low in known_columns:
            problems.append(f"mentions column `{token}`, which is not in any finding")
        else:
            problems.append(f"mentions `{token}`, which is not in the project or the findings")

    for kind, (pattern, licensed_by) in ISSUES.items():
        if not pattern.search(text):
            continue
        licensed = review.risk >= Severity.HIGH if kind == "breaking change" else bool(rules & licensed_by)
        if not licensed:
            problems.append(f"raises an issue about {kind}, but no finding is about that")
    return problems
