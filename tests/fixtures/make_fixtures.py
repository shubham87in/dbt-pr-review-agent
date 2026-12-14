"""Build small but realistic dbt manifests for a base branch and a risky PR, plus a labeled corpus.

The sample PR renames a column used downstream, drops incremental materialization, deletes a test,
and adds an undocumented public model with `select *`.

The corpus (``corpus/<case>/{base,head}_manifest.json`` + ``corpus/labels.json``) is a set of
base/head pairs, each a small PR against the same project, labeled with the findings a careful human
reviewer would expect as (rule, model) pairs. Labels say what *should* be flagged, not what the rules
currently output, so the eval (``dbt-review-eval``) can show misses and false alarms.

Run: python tests/fixtures/make_fixtures.py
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



# --- labeled corpus ---------------------------------------------------------------------------------


def find(models, name):
    return next(m for m in models if m["name"] == name)


def set_sql(m, sql):
    m["raw_code"] = sql
    m["checksum"]["checksum"] = hashlib.sha256(sql.encode()).hexdigest()


def drop_test(tests, name):
    return [t for t in tests if name not in next(iter(t))]


def pair():
    """A fresh (base_models, base_tests, head_models, head_tests) copy of the base project."""
    return (copy.deepcopy(base_models), copy.deepcopy(base_tests), copy.deepcopy(base_models), copy.deepcopy(base_tests))


def case_risky_pr():
    return copy.deepcopy(base_models), copy.deepcopy(base_tests), copy.deepcopy(head_models), copy.deepcopy(head_tests)


def case_noop():
    return pair()


def case_docs_only():
    bm, bt, hm, ht = pair()
    find(hm, "fct_orders")["description"] = "One row per order, including cancelled ones."
    return bm, bt, hm, ht


def case_contract_type_change():
    bm, bt, hm, ht = pair()
    for models in (bm, hm):
        dim = find(models, "dim_customers")
        dim["config"]["contract"]["enforced"] = True
    dim = find(hm, "dim_customers")
    dim["columns"]["customer_id"]["data_type"] = "varchar"
    set_sql(dim, "select cast(customer_id as varchar) as customer_id from {{ ref('stg_customers') }}")
    return bm, bt, hm, ht


def case_contract_disabled():
    bm, bt, hm, ht = pair()
    fct = find(hm, "fct_orders")
    fct["config"]["contract"]["enforced"] = False
    set_sql(fct, fct["raw_code"] + "\n-- contract off while we migrate")
    return bm, bt, hm, ht


def case_removed_model_used_by_exposure():
    bm, bt, hm, ht = pair()
    hm = [m for m in hm if m["name"] != "rpt_revenue_daily"]
    return bm, bt, hm, drop_test(ht, "rpt_revenue_daily")


def case_removed_unused_model():
    bm, bt, hm, ht = pair()
    bm.append(model("int_orders_legacy", "select order_id from {{ ref('stg_orders') }}", {"order_id": "integer"}, ["stg_orders"]))
    return bm, bt, hm, ht


def case_private_column_removal():
    bm, bt, hm, ht = pair()
    stg = find(bm, "stg_orders")
    stg["columns"]["_loaded_at"] = {"name": "_loaded_at", "data_type": "timestamp"}
    set_sql(stg, "select *, current_timestamp as _loaded_at from {{ source('app', 'orders') }}")
    return bm, bt, hm, ht


def case_public_column_removal_unreferenced():
    bm, bt, hm, ht = pair()
    dim = find(bm, "dim_customers")
    dim["columns"]["email"] = {"name": "email", "data_type": "varchar"}
    set_sql(dim, "select customer_id, email from {{ ref('stg_customers') }}")
    return bm, bt, hm, ht


def case_table_to_view():
    bm, bt, hm, ht = pair()
    rpt = find(hm, "rpt_revenue_daily")
    rpt["config"]["materialized"] = "view"
    set_sql(rpt, "{{ config(materialized='view') }}\n" + rpt["raw_code"])
    return bm, bt, hm, ht


def case_new_well_formed_model():
    bm, bt, hm, ht = pair()
    hm.append(
        model(
            "fct_refunds",
            "select order_id, customer_id, amount_usd from {{ ref('stg_orders') }} where status = 'refunded'",
            {"order_id": "integer", "customer_id": "integer", "amount_usd": "double"},
            ["stg_orders"],
            materialized="table",
            description="One row per refunded order.",
        )
    )
    ht += [test("unique", "fct_refunds", "order_id"), test("not_null", "fct_refunds", "order_id")]
    return bm, bt, hm, ht


def case_test_removed():
    bm, bt, hm, ht = pair()
    return bm, bt, hm, drop_test(ht, "not_null_dim_customers_customer_id")


def case_column_only_in_downstream_comment():
    """The removed column appears downstream only inside a SQL comment, so nothing downstream breaks."""
    bm, bt, hm, ht = pair()
    for models in (bm, hm):
        rpt = find(models, "rpt_revenue_daily")
        set_sql(rpt, "-- revenue is not split by customer_id on purpose\n" + rpt["raw_code"])
    fct = find(hm, "fct_orders")
    del fct["columns"]["customer_id"]
    set_sql(fct, fct["raw_code"].replace("customer_id, ", ""))
    return bm, bt, hm, ht


def case_uppercase_downstream_reference():
    """Downstream SQL references the column in upper case; warehouse identifiers are case-insensitive."""
    bm, bt, hm, ht = pair()
    for models in (bm, hm):
        rpt = find(models, "rpt_revenue_daily")
        set_sql(rpt, rpt["raw_code"].replace("sum(amount_usd)", "sum(AMOUNT_USD)"))
    fct = find(hm, "fct_orders")
    del fct["columns"]["amount_usd"]
    set_sql(fct, fct["raw_code"].replace("amount_usd, ", ""))
    return bm, bt, hm, ht


def case_renamed_model_with_migrated_children():
    """stg_customers is renamed and its only child is updated in the same PR, so nothing is left dangling."""
    bm, bt, hm, ht = pair()
    hm = [m for m in hm if m["name"] != "stg_customers"]
    hm.append(model("stg_app_customers", "select * from {{ source('app', 'customers') }}", {"customer_id": "integer"}, []))
    dim = find(hm, "dim_customers")
    dim["depends_on"]["nodes"] = [P + "stg_app_customers"]
    set_sql(dim, "select customer_id from {{ ref('stg_app_customers') }}")
    return bm, bt, hm, ht


def case_select_star_public():
    bm, bt, hm, ht = pair()
    hm.append(
        model(
            "dim_orders",
            "select * from {{ ref('stg_orders') }}",
            ORDER_COLS,
            ["stg_orders"],
            materialized="table",
            access="public",
            description="Orders for BI tools.",
        )
    )
    ht += [test("unique", "dim_orders", "order_id"), test("not_null", "dim_orders", "order_id")]
    return bm, bt, hm, ht


# case name -> (builder, expected (rule, model) findings, note)
CORPUS = {
    "risky-pr": (
        case_risky_pr,
        [
            ("breaking-column-removal", "fct_orders"),
            ("incremental-removed", "fct_orders"),
            ("test-removed", "fct_orders"),
            ("missing-primary-key-test", "fct_refunds"),
            ("missing-description", "fct_refunds"),
            ("select-star-public", "fct_refunds"),
        ],
        "The sample PR: renamed column used downstream, incremental dropped, test deleted, sloppy new model.",
    ),
    "noop": (case_noop, [], "Identical manifests."),
    "docs-only": (case_docs_only, [], "Only a description changed; the SQL did not."),
    "contract-type-change": (
        case_contract_type_change,
        [("contract-type-change", "dim_customers")],
        "Type change under an enforced contract.",
    ),
    "contract-disabled": (case_contract_disabled, [("contract-disabled", "fct_orders")], "Contract switched off."),
    "removed-model-used-by-exposure": (
        case_removed_model_used_by_exposure,
        [("removed-model-in-use", "rpt_revenue_daily")],
        "Deleted model still feeds a dashboard.",
    ),
    "removed-unused-model": (case_removed_unused_model, [], "Deleted model with no consumers."),
    "private-column-removal": (
        case_private_column_removal,
        [("column-removal", "stg_orders"), ("missing-primary-key-test", "stg_orders")],
        "Unreferenced column dropped from a protected staging model (which has no key tests).",
    ),
    "public-column-removal-unreferenced": (
        case_public_column_removal_unreferenced,
        [("contract-column-removal", "dim_customers")],
        "Column dropped from a public model; no in-project consumer, but external ones may break.",
    ),
    "table-to-view": (
        case_table_to_view,
        [("materialization-change", "rpt_revenue_daily")],
        "Materialization table -> view.",
    ),
    "new-well-formed-model": (case_new_well_formed_model, [], "New model with description and key tests."),
    "test-removed": (case_test_removed, [("test-removed", "dim_customers")], "not_null test deleted."),
    "column-only-in-downstream-comment": (
        case_column_only_in_downstream_comment,
        [("contract-column-removal", "fct_orders")],
        (
            "Removed column is only mentioned in a downstream SQL comment: not a downstream break, but the model "
            "is public and contracted."
        ),
    ),
    "uppercase-downstream-reference": (
        case_uppercase_downstream_reference,
        [("breaking-column-removal", "fct_orders")],
        "Downstream references the removed column as AMOUNT_USD.",
    ),
    "renamed-model-with-migrated-children": (
        case_renamed_model_with_migrated_children,
        [("missing-primary-key-test", "stg_app_customers")],
        "Model renamed and its child migrated in the same PR; only the new model's missing key tests matter.",
    ),
    "select-star-public": (
        case_select_star_public,
        [("select-star-public", "dim_orders")],
        "New public model built with select *.",
    ),
}


def write_corpus(root=HERE / "corpus"):
    labels = {}
    for name, (build, expected, note) in CORPUS.items():
        bm, bt, hm, ht = build()
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "base_manifest.json").write_text(json.dumps(manifest(bm, bt, exposures), indent=1) + "\n")
        (root / name / "head_manifest.json").write_text(json.dumps(manifest(hm, ht, exposures), indent=1) + "\n")
        labels[name] = {"note": note, "expected": [{"rule": r, "model": m} for r, m in expected]}
    (root / "labels.json").write_text(json.dumps(labels, indent=1) + "\n")
    return labels


if __name__ == "__main__":
    (HERE / "base_manifest.json").write_text(json.dumps(manifest(base_models, base_tests, exposures), indent=1))
    (HERE / "head_manifest.json").write_text(json.dumps(manifest(head_models, head_tests, exposures), indent=1))
    print("wrote base_manifest.json and head_manifest.json")
    print(f"wrote {len(write_corpus())} labeled cases to corpus/")
