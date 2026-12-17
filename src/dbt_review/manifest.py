"""A thin, typed view over the parts of dbt's manifest.json the reviewer needs."""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ModelNode:
    unique_id: str
    name: str
    path: str
    checksum: str
    materialized: str
    access: str
    contract_enforced: bool
    description: str
    columns: dict[str, str | None]  # column -> data_type
    raw_code: str
    depends_on: tuple[str, ...]
    version: str | None = None  # dbt model versions: "1", "2", ...; None for an unversioned model
    latest_version: str | None = None
    deprecation_date: str | None = None

    @property
    def label(self) -> str:
        """``dim_customers`` or, for a versioned model, ``dim_customers v2``."""
        return self.name if self.version is None else f"{self.name} v{self.version}"


def _version(value: Any) -> str | None:
    return None if value is None else str(value)


class Manifest:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.models: dict[str, ModelNode] = {}
        for uid, n in data.get("nodes", {}).items():
            if n.get("resource_type") != "model":
                continue
            cfg = n.get("config", {})
            self.models[uid] = ModelNode(
                unique_id=uid,
                name=n["name"],
                path=n.get("original_file_path", ""),
                checksum=n.get("checksum", {}).get("checksum", ""),
                materialized=cfg.get("materialized", "view"),
                access=n.get("access") or cfg.get("access") or "protected",
                contract_enforced=bool(cfg.get("contract", {}).get("enforced", False)),
                description=n.get("description", ""),
                columns={c: v.get("data_type") for c, v in n.get("columns", {}).items()},
                raw_code=n.get("raw_code", ""),
                depends_on=tuple(n.get("depends_on", {}).get("nodes", [])),
                version=_version(n.get("version")),
                latest_version=_version(n.get("latest_version")),
                deprecation_date=n.get("deprecation_date"),
            )
        self.tests: dict[str, dict[str, Any]] = {
            uid: n for uid, n in data.get("nodes", {}).items() if n.get("resource_type") == "test"
        }
        self.exposures: dict[str, dict[str, Any]] = data.get("exposures", {})
        self.child_map: dict[str, list[str]] = data.get("child_map", {})
        # dbt Semantic Layer (MetricFlow) definitions, kept as the raw manifest dicts
        self.semantic_models: dict[str, dict[str, Any]] = data.get("semantic_models") or {}
        self.metrics: dict[str, dict[str, Any]] = data.get("metrics") or {}

    @classmethod
    def load(cls, path: Path) -> Manifest:
        return cls(json.loads(path.read_text()))

    def label(self, uid: str) -> str:
        """Human name for a node id: model name (with version), exposure name, or the id's last part."""
        if uid in self.models:
            return self.models[uid].label
        if uid in self.exposures:
            return f"{self.exposures[uid].get('name', uid.split('.')[-1])} (exposure)"
        return uid.split(".")[-1]

    def versions_of(self, name: str) -> dict[str, ModelNode]:
        """Versioned nodes of model ``name``, keyed by version."""
        return {m.version: m for m in self.models.values() if m.name == name and m.version is not None}

    def tests_for(self, model_uid: str) -> list[dict[str, Any]]:
        return [t for t in self.tests.values() if t.get("attached_node") == model_uid]

    def test_signature(self, test: dict[str, Any]) -> str:
        meta = test.get("test_metadata", {})
        return f"{test.get('attached_node')}:{test.get('column_name')}:{meta.get('name', test.get('name'))}"

    def has_primary_key_tests(self, model_uid: str) -> bool:
        kinds: dict[str | None, set[str]] = {}
        for t in self.tests_for(model_uid):
            kinds.setdefault(t.get("column_name"), set()).add(t.get("test_metadata", {}).get("name", ""))
        return any({"unique", "not_null"} <= k for k in kinds.values())

    def dependents(self, uid: str) -> list[str]:
        """Models and exposures in this manifest that depend on ``uid`` directly."""
        models = [m.unique_id for m in self.models.values() if uid in m.depends_on]
        exposures = [e for e, x in self.exposures.items() if uid in x.get("depends_on", {}).get("nodes", [])]
        return models + exposures

    def downstream(self, uid: str) -> list[str]:
        """All descendants (models and exposures), breadth-first, excluding tests."""
        seen: list[str] = []
        queue = deque(self.child_map.get(uid, []))
        while queue:
            child = queue.popleft()
            if child in seen or child.startswith("test."):
                continue
            seen.append(child)
            queue.extend(self.child_map.get(child, []))
        return seen
