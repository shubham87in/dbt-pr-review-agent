# dbt PR Review Agent

**A GitHub Action that reads what your dbt PR changes, works out who it breaks, and posts a review before a human has to.**

It parses the dbt project on the base branch and on the PR, diffs the two `manifest.json` files, and runs deterministic rules: removed columns still used downstream, contract changes, deleted tests, lost incremental materialization, missing primary-key tests, and `select *` in public models. It walks the DAG to the affected models and **exposures** (dashboards), then posts one comment. Claude writes the plain-English review on top when an API key is set. **Severity always comes from the rules, never the model.**

The repo also ships a **Claude Code skills pack** for day-to-day dbt work.

## What a review looks like

> **Risk: 🔴 HIGH** · 1 added · 1 modified · 0 removed
>
> | Severity | Model | Rule | Detail |
> |---|---|---|---|
> | 🔴 HIGH | `fct_orders` | breaking-column-removal | Column `amount_usd` was removed but is referenced by rpt_revenue_daily. |
> | 🟠 MEDIUM | `fct_orders` | incremental-removed | Materialization changed incremental → table; full rebuild cost every run. |
> | 🟠 MEDIUM | `fct_orders` | test-removed | `accepted_values` test on `status` was removed. |
> | 🟠 MEDIUM | `fct_refunds` | missing-primary-key-test | No column has both `unique` and `not_null` tests. |
>
> **Blast radius:** `fct_orders` → `rpt_revenue_daily`, `exec_dashboard (exposure)`

Full output: [examples/sample_comment.md](examples/sample_comment.md).

## How it works

```mermaid
flowchart LR
    B[base branch] -->|dbt parse| MB[(manifest.json)]
    H[PR branch] -->|dbt parse| MH[(manifest.json)]
    MB & MH --> R[Rules engine<br/>severity + facts]
    MH --> D[DAG walk<br/>models + exposures]
    R & D --> L[Claude<br/>narrative only]
    R & D & L --> C[PR comment + CI gate]
```

`dbt parse` doesn't connect to the warehouse, so the action needs no credentials beyond a dummy profile.

| Rule | Severity |
|---|---|
| Column removed and referenced by a downstream model | HIGH |
| Column removed from a public or contracted model | HIGH |
| Column type changed under an enforced contract | HIGH |
| Contract disabled · model deleted while still used | HIGH |
| Test removed · incremental → table/view | MEDIUM |
| New model without `unique` + `not_null` on any column | MEDIUM (LOW if modified) |
| Missing description · `select *` in a public model | LOW |

## Use it

```yaml
# .github/workflows/dbt-pr-review.yml
on: pull_request
permissions: {contents: read, pull-requests: write}
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: shubham87in/dbt-pr-review-agent@v1
        with:
          dbt-adapter: dbt-snowflake
          profiles-dir: ci
          fail-on: high
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}   # optional
```

Locally, with any two manifests:

```bash
pip install -e .
dbt-review --base base/manifest.json --head target/manifest.json --fail-on never
```

## Claude Code skills for dbt

Copy any folder from [`skills/`](skills) into `.claude/skills/` in your dbt repo:

| Skill | What it does |
|---|---|
| [`dbt-model-review`](skills/dbt-model-review/SKILL.md) | Pre-PR review: manifest diff, blast radius, contract and test checks, `state:modified+` build |
| [`dbt-add-tests`](skills/dbt-add-tests/SKILL.md) | Finds the grain and adds primary-key, relationship, accepted-values and unit tests |
| [`dbt-incremental-model`](skills/dbt-incremental-model/SKILL.md) | Correct incremental models on Snowflake: load-time filters, lookback, merge dedupe, microbatch |
| [`snowflake-cost-check`](skills/snowflake-cost-check/SKILL.md) | Ranks dbt models by Snowflake cost from `ACCOUNT_USAGE` and proposes fixes |

The skills encode the same rules as the Action, so the agent in your editor and the reviewer in CI agree.

## Development

```bash
pip install -e ".[dev]"
pytest -q
python tests/fixtures/make_fixtures.py   # regenerate the sample manifests
```

No runtime dependencies: the rules engine and the Claude client use only the standard library.

## License

MIT
