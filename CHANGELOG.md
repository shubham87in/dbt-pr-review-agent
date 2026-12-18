# Changelog

Changes merged to `main`, newest first. Dates are merge dates (UTC). Each entry links to its pull request; earlier work was committed directly before pull requests were used.

## Unreleased

- **Live demo** ([#3](https://github.com/shubham87in/dbt-pr-review-agent/pull/3), 2026-12-18): a DuckDB `demo/` dbt project and a workflow that runs this repo's Action on PRs touching it. The Action now uses an empty base manifest when the base branch has no dbt project.
- **Semantic-layer and model-version rules** ([#2](https://github.com/shubham87in/dbt-pr-review-agent/pull/2), 2026-12-17): changed measures and metric definitions (HIGH), deleted metrics, `latest_version` bumps, deprecations, and versions deleted without a deprecation window. The labeled corpus grew to 28 cases.
- **Reviewer eval and narrative guardrail** ([#1](https://github.com/shubham87in/dbt-pr-review-agent/pull/1), 2026-12-14): a labeled corpus of manifest pairs with per-rule precision/recall in `evals/REPORT.md` (regenerated in CI), three rule fixes the eval found, and a guardrail that falls back to the template writer when an LLM narrative names a model, column or issue that isn't in the findings.

## Initial version (2026-12-08)

- Manifest model and deterministic review rules.
- PR comment renderer, Claude narrative and CLI gate.
- GitHub Action and example workflow.
- Claude Code skills pack for dbt and Snowflake.
- Fixtures, tests, CI and README.
