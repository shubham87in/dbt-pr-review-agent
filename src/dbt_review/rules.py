"""Deterministic review rules over a base/head manifest pair.

Rules find the facts; the LLM only explains them. Severity never comes from the model.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any

from .manifest import Manifest


class Severity(IntEnum):
    INFO = 0
    LOW = 1
    MEDIUM = 2
    HIGH = 3


@dataclass(frozen=True)
class Finding:
    severity: Severity
    rule: str
    model: str
    message: str


@dataclass
class Review:
    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    blast_radius: dict[str, list[str]] = field(default_factory=dict)  # changed model -> downstream names

    @property
    def risk(self) -> Severity:
        return max((f.severity for f in self.findings), default=Severity.INFO)


SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/|\{#.*?#\}", re.DOTALL)


def _references(sql: str, column: str) -> bool:
    """Does the SQL mention ``column`` outside comments? Case-insensitive, like warehouse identifiers."""
    return re.search(rf"\b{re.escape(column)}\b", SQL_COMMENT.sub(" ", sql), re.IGNORECASE) is not None


def _name(uid: str, *manifests: Manifest) -> str:
    """Display name for a node id. Versioned models are ``model.pkg.name.v2``, so the id alone is not enough."""
    for m in manifests:
        if uid in m.models:
            return m.models[uid].name
        if uid in m.exposures:
            return str(m.exposures[uid].get("name", uid.split(".")[-1]))
    return uid.split(".")[-1]


def _user(uid: str, *manifests: Manifest) -> str:
    """A dependent as shown in a message: ``rpt_x``, ``dim_customers v2`` or ``exec_dashboard (exposure)``."""
    for m in manifests:
        if uid in m.models or uid in m.exposures:
            return m.label(uid)
    return uid.split(".")[-1]


def review(base: Manifest, head: Manifest) -> Review:
    r = Review()
    r.added = sorted(u for u in head.models if u not in base.models)
    r.removed = sorted(u for u in base.models if u not in head.models)
    r.modified = sorted(
        u for u in head.models if u in base.models and head.models[u].checksum != base.models[u].checksum
    )
    add = r.findings.append

    for uid in r.removed:
        # Only what still points at the deleted model in the PR counts: children migrated in the same
        # PR (a rename) are fine.
        users = [_user(d, head) for d in head.dependents(uid)]
        if users:
            add(
                Finding(
                    Severity.HIGH,
                    "removed-model-in-use",
                    _name(uid, base),
                    f"Model is deleted but still used by: {', '.join(users)}.",
                )
            )

    for uid in r.modified:
        old, new = base.models[uid], head.models[uid]
        children = [head.models[c] for c in head.downstream(uid) if c in head.models]
        for col in sorted(set(old.columns) - set(new.columns)):
            users = [c.name for c in children if _references(c.raw_code, col)]
            if users:
                add(
                    Finding(
                        Severity.HIGH,
                        "breaking-column-removal",
                        new.name,
                        f"Column `{col}` was removed but is referenced by {', '.join(users)}.",
                    )
                )
            elif new.access == "public" or new.contract_enforced:
                add(
                    Finding(
                        Severity.HIGH,
                        "contract-column-removal",
                        new.name,
                        f"Column `{col}` was removed from a public/contracted model; consumers outside this project may break.",
                    )
                )
            else:
                add(Finding(Severity.MEDIUM, "column-removal", new.name, f"Column `{col}` was removed."))
        for col in sorted(set(old.columns) & set(new.columns)):
            if old.columns[col] != new.columns[col] and new.contract_enforced:
                add(
                    Finding(
                        Severity.HIGH,
                        "contract-type-change",
                        new.name,
                        f"`{col}` changed type {old.columns[col]} → {new.columns[col]} under an enforced contract. "
                        "Bump the model version.",
                    )
                )
        if old.contract_enforced and not new.contract_enforced:
            add(Finding(Severity.HIGH, "contract-disabled", new.name, "Enforced contract was turned off."))
        if old.materialized == "incremental" and new.materialized != "incremental":
            add(
                Finding(
                    Severity.MEDIUM,
                    "incremental-removed",
                    new.name,
                    f"Materialization changed incremental → {new.materialized}; full rebuild cost every run.",
                )
            )
        elif old.materialized != new.materialized:
            add(
                Finding(
                    Severity.INFO,
                    "materialization-change",
                    new.name,
                    f"Materialization changed {old.materialized} → {new.materialized}.",
                )
            )

    base_tests = {base.test_signature(t) for t in base.tests.values()}
    head_tests = {head.test_signature(t) for t in head.tests.values()}
    for sig in sorted(base_tests - head_tests):
        model_uid, column, kind = sig.split(":")
        if model_uid in head.models:
            add(
                Finding(
                    Severity.MEDIUM, "test-removed", _name(model_uid, head), f"`{kind}` test on `{column}` was removed."
                )
            )

    for uid in [*r.added, *r.modified]:
        m = head.models[uid]
        if not head.has_primary_key_tests(uid):
            add(
                Finding(
                    Severity.MEDIUM if uid in r.added else Severity.LOW,
                    "missing-primary-key-test",
                    m.name,
                    "No column has both `unique` and `not_null` tests.",
                )
            )
        if not m.description.strip():
            add(Finding(Severity.LOW, "missing-description", m.name, "Model has no description."))
        if re.search(r"select\s+\*", m.raw_code, re.IGNORECASE) and m.access == "public":
            add(
                Finding(
                    Severity.LOW,
                    "select-star-public",
                    m.name,
                    "`select *` in a public model lets upstream columns leak into the contract.",
                )
            )

    version_findings, version_users = _version_findings(base, head)
    r.findings += version_findings
    r.findings += _semantic_findings(base, head)
    for name, users in version_users.items():  # callers moved or left on a deprecated version
        r.blast_radius.setdefault(name, []).extend(u for u in users if u not in r.blast_radius[name])

    for uid in [*r.modified, *r.removed]:
        src = head if uid in head.models else base
        names = r.blast_radius.setdefault(_name(uid, src), [])
        names += [n for n in (_user(d, src) for d in src.downstream(uid)) if n not in names]
    r.blast_radius = {k: v for k, v in r.blast_radius.items() if v}

    r.findings.sort(key=lambda f: (-f.severity, f.model, f.rule))
    return r


# --- model versions ---------------------------------------------------------------------------------


def _unpinned_ref(name: str) -> re.Pattern[str]:
    """``ref('name')`` or ``ref("pkg", "name")`` with no ``v=``/``version=``: resolves to the latest version."""
    return re.compile(rf"""ref\(\s*(?:['"]\w+['"]\s*,\s*)?['"]{re.escape(name)}['"]\s*\)""", re.IGNORECASE)


def _version_findings(base: Manifest, head: Manifest) -> tuple[list[Finding], dict[str, list[str]]]:
    """Findings, plus the callers each finding affects (added to the blast radius)."""
    out: list[Finding] = []
    affected: dict[str, list[str]] = {}
    for name in sorted({m.name for m in head.models.values() if m.version is not None}):
        new_versions = head.versions_of(name)
        old_versions = base.versions_of(name)
        new_latest = next(iter(new_versions.values())).latest_version
        old_latest = next(iter(old_versions.values())).latest_version if old_versions else None
        public = any(m.access == "public" for m in new_versions.values())

        # Unpinned ref('name') follows latest_version, so bumping it silently switches every such caller.
        # The first time a model gets versions (old_latest is None) is not flagged here: see the README.
        if old_latest is not None and new_latest != old_latest:
            pattern = _unpinned_ref(name)
            callers = sorted(
                m.label for m in head.models.values() if m.name != name and pattern.search(SQL_COMMENT.sub(" ", m.raw_code))
            )
            affected.setdefault(name, []).extend(callers)
            where = f"in: {', '.join(callers)}" if callers else "for every caller"
            ext = " Consumers outside this project that don't pin a version switch too." if public else ""
            out.append(
                Finding(
                    Severity.MEDIUM if callers or public else Severity.LOW,
                    "latest-version-bumped",
                    name,
                    f"`latest_version` {old_latest} → {new_latest}: unpinned `ref('{name}')` now resolves to "
                    f"v{new_latest} {where}.{ext}",
                )
            )

        for v, new in sorted(new_versions.items()):
            old = old_versions.get(v)
            if old is None or not new.deprecation_date:
                continue
            if old.deprecation_date and old.deprecation_date <= new.deprecation_date:
                continue  # already deprecated, and not brought forward
            users = [_user(d, head) for d in head.dependents(new.unique_id)]
            affected.setdefault(name, []).extend(users)
            date = new.deprecation_date[:10]
            out.append(
                Finding(
                    Severity.MEDIUM if users else Severity.LOW,
                    "version-deprecated",
                    name,
                    f"v{v} is deprecated from {date}"
                    + (f"; still pinned by {', '.join(users)}." if users else "; nothing in this project uses it."),
                )
            )

    for uid, old in sorted(base.models.items()):
        if old.version is None or uid in head.models or not head.versions_of(old.name):
            continue  # unversioned, still there, or the whole model went (removed-model-in-use covers that)
        if not old.deprecation_date:
            out.append(
                Finding(
                    Severity.MEDIUM,
                    "version-removed-without-deprecation",
                    old.name,
                    f"v{old.version} was deleted without a `deprecation_date` first; consumers pinned to it get no "
                    "warning period.",
                )
            )
    return out, affected


# --- semantic layer (semantic models, measures, metrics) --------------------------------------------

MEASURE_FIELDS = ("agg", "expr", "agg_params", "non_additive_dimension", "agg_time_dimension")
METRIC_IGNORED_TYPE_PARAMS = {"input_measures"}  # derived by dbt from the measure(s)


def _norm(value: Any) -> Any:
    """Normalize a definition for comparison: whitespace in SQL snippets doesn't change a number."""
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, dict):
        return {k: _norm(v) for k, v in sorted(value.items()) if v not in (None, [], {})}
    if isinstance(value, list):
        return [_norm(v) for v in value]
    return value


def _show(value: Any) -> str:
    if value in (None, "", [], {}):
        return "none"
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def _measure_field(measure: dict[str, Any], key: str) -> Any:
    value = measure.get(key)
    if key == "expr" and not value:
        return measure.get("name")  # MetricFlow: no expr means the column with the measure's name
    return _norm(value)


def _filters(metric: dict[str, Any]) -> list[str]:
    where = (metric.get("filter") or {}).get("where_filters") or []
    return sorted(_norm(w.get("where_sql_template", "")) for w in where)


def _metric_measures(metric: dict[str, Any]) -> set[str]:
    tp = metric.get("type_params") or {}
    refs = [tp.get("measure"), tp.get("numerator"), tp.get("denominator"), *(tp.get("input_measures") or [])]
    return {r["name"] for r in refs if isinstance(r, dict) and r.get("name")}


def _semantic_findings(base: Manifest, head: Manifest) -> list[Finding]:
    out: list[Finding] = []
    for uid, new_sm in sorted(head.semantic_models.items()):
        old_sm = base.semantic_models.get(uid)
        if old_sm is None:
            continue
        old_measures = {m["name"]: m for m in old_sm.get("measures") or []}
        for measure in new_sm.get("measures") or []:
            old = old_measures.get(measure["name"])
            if old is None:
                continue
            changes = [
                f"{k} `{_show(_measure_field(old, k))}` → `{_show(_measure_field(measure, k))}`"
                for k in MEASURE_FIELDS
                if _measure_field(old, k) != _measure_field(measure, k)
            ]
            if not changes:
                continue
            metrics = sorted(m["name"] for m in head.metrics.values() if measure["name"] in _metric_measures(m))
            used = f" Metrics built on it change too: {', '.join(f'`{m}`' for m in metrics)}." if metrics else ""
            out.append(
                Finding(
                    Severity.HIGH,
                    "measure-changed",
                    new_sm["name"],
                    f"Measure `{measure['name']}` changed: {'; '.join(changes)}. Historical numbers will not match."
                    + used,
                )
            )

    for uid, new in sorted(head.metrics.items()):
        old = base.metrics.get(uid)
        if old is None:
            continue
        changes = []
        if old.get("type") != new.get("type"):
            changes.append(f"type `{old.get('type')}` → `{new.get('type')}`")
        if _filters(old) != _filters(new):
            changes.append(f"filter `{_show(' and '.join(_filters(old)))}` → `{_show(' and '.join(_filters(new)))}`")
        old_tp, new_tp = old.get("type_params") or {}, new.get("type_params") or {}
        for key in sorted((set(old_tp) | set(new_tp)) - METRIC_IGNORED_TYPE_PARAMS):
            if _norm(old_tp.get(key)) != _norm(new_tp.get(key)):
                changes.append(f"{key} `{_show(_norm(old_tp.get(key)))}` → `{_show(_norm(new_tp.get(key)))}`")
        if changes:
            out.append(
                Finding(
                    Severity.HIGH,
                    "metric-changed",
                    new["name"],
                    f"Metric definition changed: {'; '.join(changes)}. Dashboards using it will show different numbers.",
                )
            )

    for uid, old in sorted(base.metrics.items()):
        if uid not in head.metrics:
            out.append(
                Finding(
                    Severity.MEDIUM,
                    "metric-removed",
                    old["name"],
                    "Metric was deleted; Semantic Layer consumers outside dbt (BI tools, saved queries in other "
                    "projects) that query it will fail.",
                )
            )
    return out
