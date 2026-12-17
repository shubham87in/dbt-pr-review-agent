"""Rules for dbt Semantic Layer definitions (measures, metrics) and model versions."""

import copy
from pathlib import Path

from dbt_review.manifest import Manifest
from dbt_review.rules import Severity, _unpinned_ref, review

CORPUS = Path(__file__).parent / "fixtures" / "corpus"


def load(case):
    base = Manifest.load(CORPUS / case / "base_manifest.json")
    head = Manifest.load(CORPUS / case / "head_manifest.json")
    return base, head


def findings(base, head):
    return {(f.rule, f.model): f for f in review(base, head).findings}


# --- semantic layer ---------------------------------------------------------------------------------


def test_measure_expr_change_is_high_and_names_dependent_metrics():
    f = findings(*load("measure-expr-changed"))[("measure-changed", "orders")]
    assert f.severity is Severity.HIGH
    assert "`amount_usd` → `amount_usd - coalesce(discount_usd, 0)`" in f.message
    assert "`aov`, `revenue`" in f.message


def test_measure_agg_change_is_high():
    f = findings(*load("measure-agg-changed"))[("measure-changed", "orders")]
    assert f.severity is Severity.HIGH and "agg `count_distinct` → `count`" in f.message


def test_whitespace_only_measure_change_is_ignored():
    assert findings(*load("measure-expr-reformatted")) == {}


def test_missing_expr_means_the_measure_name():
    base, _ = load("measure-expr-changed")
    data = copy.deepcopy(base.data)
    m = next(x for x in data["semantic_models"]["semantic_model.nimbus.orders"]["measures"] if x["name"] == "customers")
    head_data = copy.deepcopy(data)
    m["expr"] = None  # MetricFlow reads column `customers`
    head_data["semantic_models"]["semantic_model.nimbus.orders"]["measures"][2]["expr"] = "customers"
    assert findings(Manifest(data), Manifest(head_data)) == {}


def test_metric_filter_change_is_high():
    f = findings(*load("metric-filter-changed"))[("metric-changed", "order_count")]
    assert f.severity is Severity.HIGH
    assert "filter `none` → `{{ Dimension('order__status') }} != 'cancelled'`" in f.message


def test_measure_input_filter_on_a_metric_is_a_definition_change():
    base, _ = load("metric-filter-changed")
    head = copy.deepcopy(base.data)
    head["metrics"]["metric.nimbus.aov"]["type_params"]["numerator"]["filter"] = {
        "where_filters": [{"where_sql_template": "{{ Dimension('order__status') }} = 'refunded'"}]
    }
    assert ("metric-changed", "aov") in findings(base, Manifest(head))


def test_metric_label_and_description_do_not_count():
    assert findings(*load("metric-description-only")) == {}


def test_metric_removed_is_medium():
    assert findings(*load("metric-removed"))[("metric-removed", "aov")].severity is Severity.MEDIUM


# --- model versions ---------------------------------------------------------------------------------


def test_versioned_nodes_keep_their_model_name():
    base, _ = load("latest-version-bumped")
    assert {m.label for m in base.models.values() if m.name == "dim_customers"} == {"dim_customers v1", "dim_customers v2"}
    assert set(base.versions_of("dim_customers")) == {"1", "2"}


def test_latest_version_bump_lists_only_unpinned_callers():
    base, head = load("latest-version-bumped")
    r = review(base, head)
    f = next(f for f in r.findings if f.rule == "latest-version-bumped")
    assert f.severity is Severity.MEDIUM
    assert "rpt_customer_count" in f.message and "rpt_legacy_customers" not in f.message
    assert r.blast_radius == {"dim_customers": ["rpt_customer_count"]}


def test_unpinned_ref_pattern():
    p = _unpinned_ref("dim_customers")
    assert p.search("select * from {{ ref('dim_customers') }}")
    assert p.search('from {{ ref("nimbus", "dim_customers") }}')
    assert not p.search("from {{ ref('dim_customers', v=1) }}")
    assert not p.search("from {{ ref('dim_customers', version=2) }}")
    assert not p.search("from {{ ref('dim_customers_v2') }}")


def test_deprecation_with_pinned_caller_is_medium_and_without_is_low():
    base, head = load("version-deprecated")
    f = findings(base, head)[("version-deprecated", "dim_customers")]
    assert f.severity is Severity.MEDIUM and "2027-03-31" in f.message and "rpt_legacy_customers" in f.message

    data = copy.deepcopy(head.data)
    legacy = data["nodes"]["model.nimbus.rpt_legacy_customers"]
    legacy["depends_on"]["nodes"] = ["model.nimbus.dim_customers.v2"]
    assert findings(base, Manifest(data))[("version-deprecated", "dim_customers")].severity is Severity.LOW


def test_deprecation_brought_forward_is_flagged_but_pushed_back_is_not():
    _, head = load("version-deprecated")  # v1 deprecated from 2027-03-31
    earlier = copy.deepcopy(head.data)
    later = copy.deepcopy(head.data)
    earlier["nodes"]["model.nimbus.dim_customers.v1"]["deprecation_date"] = "2027-01-15T00:00:00+00:00"
    later["nodes"]["model.nimbus.dim_customers.v1"]["deprecation_date"] = "2027-06-30T00:00:00+00:00"
    assert ("version-deprecated", "dim_customers") in findings(head, Manifest(earlier))
    assert findings(head, Manifest(later)) == {}


def test_removing_a_version_without_deprecation_is_flagged():
    assert ("version-removed-without-deprecation", "dim_customers") in findings(
        *load("removed-version-without-deprecation")
    )
    assert findings(*load("removed-deprecated-version")) == {}


def test_removed_version_still_in_use_names_the_model_not_the_version_suffix():
    base, head = load("version-deprecated")
    data = copy.deepcopy(head.data)
    del data["nodes"]["model.nimbus.dim_customers.v1"]
    f = findings(base, Manifest(data))[("removed-model-in-use", "dim_customers")]
    assert "rpt_legacy_customers" in f.message


def test_first_time_versioning_is_quiet():
    assert findings(*load("first-time-versioning")) == {}
