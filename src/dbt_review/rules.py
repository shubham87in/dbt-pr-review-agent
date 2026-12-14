"""Deterministic review rules over a base/head manifest pair.

Rules find the facts; the LLM only explains them. Severity never comes from the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import IntEnum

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


def _name(uid: str) -> str:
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
        users = [f"{_name(d)} (exposure)" if d.startswith("exposure.") else _name(d) for d in head.dependents(uid)]
        if users:
            add(
                Finding(
                    Severity.HIGH,
                    "removed-model-in-use",
                    _name(uid),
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
            add(Finding(Severity.MEDIUM, "test-removed", _name(model_uid), f"`{kind}` test on `{column}` was removed."))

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

    for uid in [*r.modified, *r.removed]:
        src = head if uid in head.models else base
        names = []
        for d in src.downstream(uid):
            names.append(f"{_name(d)} (exposure)" if d.startswith("exposure.") else _name(d))
        if names:
            r.blast_radius[_name(uid)] = names

    r.findings.sort(key=lambda f: (-f.severity, f.model, f.rule))
    return r
