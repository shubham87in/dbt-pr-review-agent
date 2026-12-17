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


def node_id(m):
    return P + m["name"] + (f".v{m['version']}" if m.get("version") is not None else "")


def manifest(models, tests, exposures, semantic=None):
    nodes = {node_id(m): m for m in models}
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
    out = {"metadata": {"dbt_version": "1.10.0"}, "nodes": nodes, "exposures": exposures, "child_map": child_map}
    if semantic is not None:
        out["semantic_models"], out["metrics"] = semantic
    return out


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


# --- semantic layer: a semantic model on fct_orders with three metrics --------------------------------


def measure(name, agg, expr=None, **extra):
    return {
        "name": name,
        "agg": agg,
        "description": "",
        "create_metric": False,
        "expr": expr,
        "agg_params": None,
        "non_additive_dimension": None,
        "agg_time_dimension": None,
        **extra,
    }


def metric(name, mtype, type_params, filter_sql=None, description=""):
    measures = [type_params[k] for k in ("measure", "numerator", "denominator") if k in type_params]
    return {
        "name": name,
        "resource_type": "metric",
        "label": name.replace("_", " ").title(),
        "description": description,
        "type": mtype,
        "type_params": {**type_params, "input_measures": measures},
        "filter": {"where_filters": [{"where_sql_template": filter_sql}]} if filter_sql else None,
        "depends_on": {"nodes": ["semantic_model.nimbus.orders"]},
    }


def ref(name, filter_sql=None):
    return {"name": name, "filter": None if filter_sql is None else {"where_filters": [{"where_sql_template": filter_sql}]}, "alias": None}


def semantic_layer():
    orders = {
        "name": "orders",
        "resource_type": "semantic_model",
        "model": "ref('fct_orders')",
        "description": "Orders for the Semantic Layer.",
        "defaults": {"agg_time_dimension": "order_date"},
        "entities": [{"name": "order", "type": "primary", "expr": "order_id"}, {"name": "customer", "type": "foreign", "expr": "customer_id"}],
        "dimensions": [
            {"name": "order_date", "type": "time", "type_params": {"time_granularity": "day"}},
            {"name": "status", "type": "categorical"},
        ],
        "measures": [
            measure("revenue", "sum", "amount_usd"),
            measure("order_count", "count", "order_id"),
            measure("customers", "count_distinct", "customer_id"),
        ],
        "depends_on": {"nodes": [P + "fct_orders"]},
    }
    completed = "{{ Dimension('order__status') }} = 'completed'"
    metrics = {
        "metric.nimbus.revenue": metric("revenue", "simple", {"measure": ref("revenue")}, completed, "Completed-order revenue."),
        "metric.nimbus.order_count": metric("order_count", "simple", {"measure": ref("order_count")}),
        "metric.nimbus.aov": metric(
            "aov", "ratio", {"numerator": ref("revenue"), "denominator": ref("order_count")}, completed, "Average order value."
        ),
    }
    return {"semantic_model.nimbus.orders": orders}, metrics


def sl_pair():
    """Base project plus the semantic layer, as (bm, bt, bsl, hm, ht, hsl)."""
    bm, bt, hm, ht = pair()
    return bm, bt, semantic_layer(), hm, ht, semantic_layer()


def sm_measure(sl, name):
    return next(m for m in sl[0]["semantic_model.nimbus.orders"]["measures"] if m["name"] == name)


def case_measure_expr_changed():
    bm, bt, bsl, hm, ht, hsl = sl_pair()
    sm_measure(hsl, "revenue")["expr"] = "amount_usd - coalesce(discount_usd, 0)"
    return bm, bt, bsl, hm, ht, hsl


def case_measure_agg_changed():
    bm, bt, bsl, hm, ht, hsl = sl_pair()
    sm_measure(hsl, "customers")["agg"] = "count"
    return bm, bt, bsl, hm, ht, hsl


def case_measure_expr_reformatted():
    """Only whitespace changed in the measure expression: the numbers can't change."""
    bm, bt, bsl, hm, ht, hsl = sl_pair()
    sm_measure(hsl, "order_count")["expr"] = "  order_id\n"
    return bm, bt, bsl, hm, ht, hsl


def case_metric_filter_changed():
    bm, bt, bsl, hm, ht, hsl = sl_pair()
    hsl[1]["metric.nimbus.order_count"]["filter"] = {
        "where_filters": [{"where_sql_template": "{{ Dimension('order__status') }} != 'cancelled'"}]
    }
    return bm, bt, bsl, hm, ht, hsl


def case_metric_description_only():
    bm, bt, bsl, hm, ht, hsl = sl_pair()
    hsl[1]["metric.nimbus.aov"]["description"] = "Average order value of completed orders, in USD."
    hsl[1]["metric.nimbus.aov"]["label"] = "AOV (USD)"
    return bm, bt, bsl, hm, ht, hsl


def case_metric_removed():
    bm, bt, bsl, hm, ht, hsl = sl_pair()
    del hsl[1]["metric.nimbus.aov"]
    return bm, bt, bsl, hm, ht, hsl


# --- model versions: dim_customers v1/v2, one unpinned and one pinned caller --------------------------

DIM_V1_SQL = "select customer_id from {{ ref('stg_customers') }}"
DIM_V2_SQL = "select customer_id, upper(country) as country_code from {{ ref('stg_customers') }}"


def versioned_project(latest, versions=(1, 2), deprecated=None, legacy_pin=1):
    """dim_customers as versioned public model. ``deprecated`` maps version -> deprecation date."""
    deprecated = deprecated or {}
    bm = [m for m in copy.deepcopy(base_models) if m["name"] != "dim_customers"]
    bt = [t for t in copy.deepcopy(base_tests) if "dim_customers" not in next(iter(t))]
    for v in versions:
        sql, cols = (DIM_V1_SQL, {"customer_id": "integer"}) if v == 1 else (DIM_V2_SQL, {"customer_id": "integer", "country_code": "varchar"})
        m = model("dim_customers", sql, cols, ["stg_customers"], materialized="table", access="public", description="One row per customer.")
        m.update(version=v, latest_version=latest, deprecation_date=deprecated.get(v))
        m["original_file_path"] = f"models/dim_customers_v{v}.sql"
        bm.append(m)
        for kind in ("unique", "not_null"):
            t = test(kind, "dim_customers", "customer_id")
            (tid, body), = t.items()
            body["attached_node"] = f"{P}dim_customers.v{v}"
            bt.append({f"{tid}_v{v}": body})
    unpinned = model(
        "rpt_customer_count",
        "select count(*) as customers from {{ ref('dim_customers') }}",
        {"customers": "integer"},
        [],
        description="Customer count for the weekly report.",
    )
    unpinned["depends_on"]["nodes"] = [f"{P}dim_customers.v{latest}"]
    pinned = model(
        "rpt_legacy_customers",
        f"select customer_id from {{{{ ref('dim_customers', v={legacy_pin}) }}}}",
        {"customer_id": "integer"},
        [],
        description="Old customer extract still sent to finance.",
    )
    pinned["depends_on"]["nodes"] = [f"{P}dim_customers.v{legacy_pin}"]
    bm += [unpinned, pinned]
    for name, col in (("rpt_customer_count", "customers"), ("rpt_legacy_customers", "customer_id")):
        bt += [test("unique", name, col), test("not_null", name, col)]
    return bm, bt


def case_latest_version_bumped():
    bm, bt = versioned_project(latest=1)
    hm, ht = versioned_project(latest=2)
    return bm, bt, hm, ht


def case_version_deprecated():
    bm, bt = versioned_project(latest=2)
    hm, ht = versioned_project(latest=2, deprecated={1: "2027-03-31T00:00:00+00:00"})
    return bm, bt, hm, ht


def case_new_prerelease_version():
    """v3 is added but latest_version stays 2, so no unpinned caller moves."""
    bm, bt = versioned_project(latest=2)
    hm, ht = versioned_project(latest=2, versions=(1, 2, 3))
    return bm, bt, hm, ht


def case_removed_deprecated_version():
    """v1 had a deprecation date; the PR deletes it and migrates its last caller to v2."""
    bm, bt = versioned_project(latest=2, deprecated={1: "2026-06-30T00:00:00+00:00"})
    hm, ht = versioned_project(latest=2, versions=(2,), legacy_pin=2)
    return bm, bt, hm, ht


def case_removed_version_without_deprecation():
    bm, bt = versioned_project(latest=2)
    hm, ht = versioned_project(latest=2, versions=(2,), legacy_pin=2)
    return bm, bt, hm, ht


def case_first_time_versioning():
    """dim_customers becomes versioned with v1 identical to today's model and latest_version 1: nothing moves."""
    bm, bt, _, _ = pair()
    hm, ht = versioned_project(latest=1, versions=(1,))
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
    "measure-expr-changed": (
        case_measure_expr_changed,
        [("measure-changed", "orders")],
        "Semantic-model measure `revenue` gets a new expr; the revenue and aov metrics move.",
    ),
    "measure-agg-changed": (
        case_measure_agg_changed,
        [("measure-changed", "orders")],
        "Measure aggregation count_distinct -> count (no metric uses it, still a number change).",
    ),
    "measure-expr-reformatted": (
        case_measure_expr_reformatted,
        [],
        "Only whitespace in a measure expr changed.",
    ),
    "metric-filter-changed": (
        case_metric_filter_changed,
        [("metric-changed", "order_count")],
        "A metric gains a where filter.",
    ),
    "metric-description-only": (
        case_metric_description_only,
        [],
        "Metric label and description changed; the definition did not.",
    ),
    "metric-removed": (case_metric_removed, [("metric-removed", "aov")], "A metric is deleted."),
    "latest-version-bumped": (
        case_latest_version_bumped,
        [("latest-version-bumped", "dim_customers")],
        "latest_version 1 -> 2 moves an unpinned ref() caller to v2.",
    ),
    "version-deprecated": (
        case_version_deprecated,
        [("version-deprecated", "dim_customers")],
        "v1 gets a deprecation_date while a pinned caller still uses it.",
    ),
    "new-prerelease-version": (
        case_new_prerelease_version,
        [],
        "v3 added with tests; latest_version unchanged, so nobody moves.",
    ),
    "removed-deprecated-version": (
        case_removed_deprecated_version,
        [],
        "Deprecated v1 removed after its last caller was migrated in the same PR.",
    ),
    "removed-version-without-deprecation": (
        case_removed_version_without_deprecation,
        [("version-removed-without-deprecation", "dim_customers")],
        "v1 removed with no deprecation_date first.",
    ),
    "first-time-versioning": (
        case_first_time_versioning,
        [],
        "Model becomes versioned; v1 is today's model and latest_version is 1.",
    ),
}


def write_corpus(root=HERE / "corpus"):
    labels = {}
    for name, (build, expected, note) in CORPUS.items():
        built = build()
        if len(built) == 6:  # semantic-layer cases
            bm, bt, bsl, hm, ht, hsl = built
        else:
            (bm, bt, hm, ht), bsl, hsl = built, None, None
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "base_manifest.json").write_text(json.dumps(manifest(bm, bt, exposures, bsl), indent=1) + "\n")
        (root / name / "head_manifest.json").write_text(json.dumps(manifest(hm, ht, exposures, hsl), indent=1) + "\n")
        labels[name] = {"note": note, "expected": [{"rule": r, "model": m} for r, m in expected]}
    (root / "labels.json").write_text(json.dumps(labels, indent=1) + "\n")
    return labels


if __name__ == "__main__":
    (HERE / "base_manifest.json").write_text(json.dumps(manifest(base_models, base_tests, exposures), indent=1))
    (HERE / "head_manifest.json").write_text(json.dumps(manifest(head_models, head_tests, exposures), indent=1))
    print("wrote base_manifest.json and head_manifest.json")
    print(f"wrote {len(write_corpus())} labeled cases to corpus/")
