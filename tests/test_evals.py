import json
from pathlib import Path

import pytest

from dbt_review import cli
from dbt_review.comment import ClaudeWriter, TemplateWriter, guarded_narrative, render, sql_diffs
from dbt_review.evals import evaluate, to_markdown
from dbt_review.guardrails import check_narrative
from dbt_review.manifest import Manifest
from dbt_review.rules import review

ROOT = Path(__file__).parents[1]
FIX = ROOT / "tests" / "fixtures"
CORPUS = FIX / "corpus"
NARRATIVES = FIX / "narratives.json"


@pytest.fixture(scope="module")
def report():
    return evaluate(CORPUS, NARRATIVES)


def load(case):
    base = Manifest.load(CORPUS / case / "base_manifest.json")
    head = Manifest.load(CORPUS / case / "head_manifest.json")
    return base, head, review(base, head)


# --- reviewer eval ----------------------------------------------------------------------------------


def test_corpus_has_at_least_12_labeled_pairs():
    labels = json.loads((CORPUS / "labels.json").read_text())
    assert len(labels) >= 12
    assert {p.name for p in CORPUS.iterdir() if p.is_dir()} == set(labels)


def test_rules_match_every_label(report):
    """Regression gate: a rule change that adds a false alarm or a miss on the corpus fails CI."""
    wrong = {c.name: (sorted(c.missed), sorted(c.false_alarms)) for c in report.cases if c.expected != c.found}
    assert wrong == {}
    overall = report.overall()
    assert overall.precision == overall.recall == 1.0


def test_committed_report_is_current(report):
    assert (ROOT / "evals" / "REPORT.md").read_text() == to_markdown(report)


def test_per_rule_scores_count_misses_and_false_alarms(report):
    from dbt_review.evals import CaseResult, EvalReport

    r = EvalReport([CaseResult("x", "", {("a", "m1"), ("b", "m1")}, {("a", "m1"), ("c", "m2")})])
    scores = r.per_rule()
    assert (scores["a"].tp, scores["b"].fn, scores["c"].fp) == (1, 1, 1)
    assert scores["b"].precision is None and scores["c"].recall is None


def test_uppercase_downstream_reference_is_breaking():
    _, _, r = load("uppercase-downstream-reference")
    assert {(f.rule, f.model) for f in r.findings} == {("breaking-column-removal", "fct_orders")}


def test_column_mentioned_only_in_a_comment_is_not_breaking():
    _, _, r = load("column-only-in-downstream-comment")
    assert {f.rule for f in r.findings} == {"contract-column-removal"}


def test_rename_with_migrated_children_is_not_a_removed_model_in_use():
    _, _, r = load("renamed-model-with-migrated-children")
    assert "removed-model-in-use" not in {f.rule for f in r.findings}


# --- narrative guardrail ----------------------------------------------------------------------------


def test_guardrail_classifies_every_labeled_narrative(report):
    assert len(report.narratives) >= 12
    assert [n for n in report.narratives if not n.correct] == []
    assert report.template_rejected == []


def test_guardrail_rejects_unknown_model_and_unflagged_column():
    base, head, r = load("risky-pr")
    diffs = sql_diffs(base, head, r)
    assert check_narrative("Fine. Also look at `fct_payments`.", r, base, head, diffs)
    assert check_narrative("`stg_customers` is affected too.", r, base, head, diffs)
    assert check_narrative("", r, base, head, diffs) == ["narrative is empty"]


def test_guardrail_allows_renamed_column_from_the_diff():
    base, head, r = load("risky-pr")
    text = "`amount_usd` became `amount` in `fct_orders`; this breaks `rpt_revenue_daily`."
    assert check_narrative(text, r, base, head, sql_diffs(base, head, r)) == []
    assert check_narrative(text, r, base, head, {})  # without the diff, `amount` is unexplained


def test_guardrail_negated_breaking_is_fine_without_high_findings():
    base, head, r = load("table-to-view")
    assert check_narrative("No breaking changes; `rpt_revenue_daily` becomes a view.", r, base, head, {}) == []
    assert check_narrative("This breaks `rpt_revenue_daily`.", r, base, head, {})


class FakeWriter:
    name = "fake:llm"

    def __init__(self, text=None, exc=None):
        self.text, self.exc = text, exc

    def narrative(self, review, sql_diffs):
        if self.exc:
            raise self.exc
        return self.text


def test_rejected_narrative_falls_back_to_template():
    base, head, r = load("risky-pr")
    text, name, note = guarded_narrative(FakeWriter("This also breaks `fct_payments`."), r, base, head, {})
    assert name == "template" and text == TemplateWriter().narrative(r, {})
    assert note and "fct_payments" in note
    assert "Narrative guardrail: `fake:llm` narrative rejected" in render(r, text, name, note)


def test_failed_llm_call_falls_back_to_template():
    base, head, r = load("risky-pr")
    _, name, note = guarded_narrative(FakeWriter(exc=TimeoutError()), r, base, head, {})
    assert name == "template" and note == "`fake:llm` failed (TimeoutError)"


def test_faithful_narrative_is_kept():
    base, head, r = load("contract-disabled")
    text = "`fct_orders` had its enforced contract turned off.\n\n1. Re-enable it."
    assert guarded_narrative(FakeWriter(text), r, base, head, sql_diffs(base, head, r)) == (text, "fake:llm", None)


def test_cli_posts_template_when_llm_hallucinates(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(ClaudeWriter, "narrative", lambda self, r, d: "Also breaks `fct_payments`.")
    out = tmp_path / "c.md"
    args = ["--base", str(FIX / "base_manifest.json"), "--head", str(FIX / "head_manifest.json")]
    cli.main([*args, "--out", str(out), "--fail-on", "never"])
    md = out.read_text()
    assert "fct_payments" in md.split("<sub>Narrative guardrail")[1]  # only in the guardrail note
    assert "narrative by `template`" in md
    assert "narrative guardrail:" in capsys.readouterr().err
