import copy
from pathlib import Path

from dbt_review.cli import main
from dbt_review.comment import TemplateWriter, render
from dbt_review.manifest import Manifest
from dbt_review.rules import Severity, review

FIX = Path(__file__).parent / "fixtures"
BASE = Manifest.load(FIX / "base_manifest.json")
HEAD = Manifest.load(FIX / "head_manifest.json")


def rules(r):
    return {(f.rule, f.model) for f in r.findings}


def test_detects_every_seeded_problem():
    r = review(BASE, HEAD)
    assert r.risk is Severity.HIGH
    assert rules(r) == {
        ("breaking-column-removal", "fct_orders"),
        ("incremental-removed", "fct_orders"),
        ("test-removed", "fct_orders"),
        ("missing-primary-key-test", "fct_refunds"),
        ("missing-description", "fct_refunds"),
        ("select-star-public", "fct_refunds"),
    }


def test_blast_radius_reaches_exposures():
    assert review(BASE, HEAD).blast_radius["fct_orders"] == ["rpt_revenue_daily", "exec_dashboard (exposure)"]


def test_identical_manifests_are_clean():
    r = review(BASE, BASE)
    assert r.findings == [] and r.risk is Severity.INFO


def test_contract_type_change_is_high():
    head = copy.deepcopy(BASE.data)
    node = head["nodes"]["model.nimbus.dim_customers"]
    node["config"]["contract"]["enforced"] = True
    base = copy.deepcopy(head)
    node["columns"]["customer_id"]["data_type"] = "varchar"
    node["checksum"]["checksum"] = "changed"
    r = review(Manifest(base), Manifest(head))
    assert ("contract-type-change", "dim_customers") in rules(r)


def test_removed_model_still_in_use_is_high():
    head = copy.deepcopy(BASE.data)
    del head["nodes"]["model.nimbus.rpt_revenue_daily"]
    r = review(BASE, Manifest(head))
    assert ("removed-model-in-use", "rpt_revenue_daily") in rules(r)


def test_comment_renders_tables_and_narrative():
    r = review(BASE, HEAD)
    md = render(r, TemplateWriter().narrative(r, {}), "template")
    assert "Risk: 🔴 HIGH" in md
    assert "`fct_orders` → `rpt_revenue_daily`, `exec_dashboard (exposure)`" in md
    assert "1 breaking change that" in md


def test_cli_gate(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    args = ["--base", str(FIX / "base_manifest.json"), "--head", str(FIX / "head_manifest.json")]
    assert main([*args, "--out", str(tmp_path / "c.md")]) == 1
    assert main([*args, "--out", str(tmp_path / "c.md"), "--fail-on", "never"]) == 0


def test_skills_have_frontmatter():
    for skill in (Path(__file__).parents[1] / "skills").glob("*/SKILL.md"):
        text = skill.read_text()
        assert text.startswith("---\nname: " + skill.parent.name + "\ndescription: "), skill
