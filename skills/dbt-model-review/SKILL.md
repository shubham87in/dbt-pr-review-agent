---
name: dbt-model-review
description: Review a dbt model change before opening a PR. Use when the user asks to review, check, or sanity-test dbt model SQL or YAML changes, or before committing changes under models/.
---

# Review a dbt change before it ships

Run this before opening a PR. The goal is to find what will break for someone else.

## Steps

1. **Find what changed.** `git diff --name-only origin/main...HEAD -- models/`. For each changed `.sql`, read the model and its YAML.
2. **Build the manifests and run the rules.**
   ```bash
   git stash && dbt parse --target-path /tmp/base && git stash pop
   dbt parse --target-path /tmp/head
   dbt-review --base /tmp/base/manifest.json --head /tmp/head/manifest.json --fail-on never
   ```
   Treat every HIGH finding as a blocker.
3. **Check the blast radius yourself** for removed or renamed columns: `dbt ls -s <model>+ --resource-type model exposure`. Search the children for the old column name.
4. **Contracts.** If the model has `contract: {enforced: true}` or `access: public`, a column removal or type change needs a new model version (`versions:` with `latest_version`), not an in-place edit.
5. **Tests.** Every model needs `unique` + `not_null` on its grain. Never delete a failing test to make CI pass; fix the data or ask the owner.
6. **Build only what changed.** `dbt build -s state:modified+ --defer --state /tmp/base`.

## Output

Report: risk level, each finding with the fix, and the exact commands you ran. Do not push or open the PR unless the user asks.
