"""Build small but realistic dbt manifests for a base branch and a risky PR.

The PR renames a column used downstream, drops incremental materialization, deletes a test,
and adds an undocumented public model with `select *`. Run: python tests/fixtures/make_fixtures.py
"""

import copy
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).parent
P = "model.nimbus."


def model(name, sql, cols, deps, materialized="view", access="protected", contract=False, description="x"):
    return {
        "resource_type": "model",
        "name": name,
        "original_file_path": f"models/{name}.sql",
        "checksum": {"name": "sha256", "checksum": hashlib.sha256(sql.encode()).hexdigest()},
        "config": {"materialized": materialized, "contract": {"enforced": contract}, "access": access},
        "access": access,
        "description": description,
        "columns": {c: {"name": c, "data_type": t} for c, t in cols.items()},
        "raw_code": sql,
        "depends_on": {"nodes": [P + d for d in deps]},
    }


def test(kind, model_name, column):
    return {
        f"test.nimbus.{kind}_{model_name}_{column}": {
            "resource_type": "test",
            "name": f"{kind}_{model_name}_{column}",
            "attached_node": P + model_name,
            "column_name": column,
            "test_metadata": {"name": kind},
        }
    }


def manifest(models, tests, exposures):
    nodes = {P + m["name"]: m for m in models}
    for t in tests:
        nodes.update(t)
    child_map = {uid: [] for uid in nodes}
    for uid, n in nodes.items():
        for parent in n.get("depends_on", {}).get("nodes", []):
            child_map.setdefault(parent, []).append(uid)
        if n["resource_type"] == "test":
            child_map.setdefault(n["attached_node"], []).append(uid)
    for uid, e in exposures.items():
        for parent in e["depends_on"]["nodes"]:
            child_map.setdefault(parent, []).append(uid)
    return {"metadata": {"dbt_version": "1.10.0"}, "nodes": nodes, "exposures": exposures, "child_map": child_map}


ORDER_COLS = {
    "order_id": "integer",
    "customer_id": "integer",
    "order_date": "date",
    "amount_usd": "double",
    "status": "varchar",
}
base_models = [
    model("stg_orders", "select * from {{ source('app', 'orders') }}", ORDER_COLS, []),
    model("stg_customers", "select * from {{ source('app', 'customers') }}", {"customer_id": "integer"}, []),
    model(
        "fct_orders",
        "{{ config(materialized='incremental', unique_key='order_id') }}\n"
        "select order_id, customer_id, order_date, amount_usd, status from {{ ref('stg_orders') }}\n"
        "{% if is_incremental() %} where order_date > (select max(order_date) from {{ this }}) {% endif %}",
        ORDER_COLS,
        ["stg_orders"],
        materialized="incremental",
        access="public",
        contract=True,
        description="One row per order.",
    ),
    model(
        "dim_customers",
        "select customer_id from {{ ref('stg_customers') }}",
        {"customer_id": "integer"},
        ["stg_customers"],
        materialized="table",
        access="public",
        description="One row per customer.",
    ),
    model(
        "rpt_revenue_daily",
        "select order_date, sum(amount_usd) as revenue from {{ ref('fct_orders') }} "
        "where status = 'completed' group by 1",
        {"order_date": "date", "revenue": "double"},
        ["fct_orders"],
        materialized="table",
        description="Daily revenue for the exec dashboard.",
    ),
]
base_tests = [
    test("unique", "fct_orders", "order_id"),
    test("not_null", "fct_orders", "order_id"),
    test("accepted_values", "fct_orders", "status"),
    test("unique", "dim_customers", "customer_id"),
    test("not_null", "dim_customers", "customer_id"),
    test("unique", "rpt_revenue_daily", "order_date"),
    test("not_null", "rpt_revenue_daily", "order_date"),
]
exposures = {
    "exposure.nimbus.exec_dashboard": {
        "name": "exec_dashboard",
        "type": "dashboard",
        "owner": {"name": "Finance Analytics"},
        "depends_on": {"nodes": [P + "rpt_revenue_daily"]},
    }
}

head_models = copy.deepcopy(base_models)
fct = next(m for m in head_models if m["name"] == "fct_orders")
fct_sql = "select order_id, customer_id, order_date, amount_usd as amount, status from {{ ref('stg_orders') }}"
fct.update(
    model(
        "fct_orders",
        fct_sql,
        {**{k: v for k, v in ORDER_COLS.items() if k != "amount_usd"}, "amount": "double"},
        ["stg_orders"],
        materialized="table",
        access="public",
        contract=True,
        description="One row per order.",
    )
)
head_models.append(
    model(
        "fct_refunds",
        "select * from {{ ref('stg_orders') }} where status = 'refunded'",
        ORDER_COLS,
        ["stg_orders"],
        materialized="table",
        access="public",
        description="",
    )
)
head_tests = [t for t in base_tests if "accepted_values_fct_orders_status" not in next(iter(t))]

if __name__ == "__main__":
    (HERE / "base_manifest.json").write_text(json.dumps(manifest(base_models, base_tests, exposures), indent=1))
    (HERE / "head_manifest.json").write_text(json.dumps(manifest(head_models, head_tests, exposures), indent=1))
    print("wrote base_manifest.json and head_manifest.json")
