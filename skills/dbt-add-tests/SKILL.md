---
name: dbt-add-tests
description: Add data tests and unit tests to dbt models. Use when the user asks to add tests, improve test coverage, or harden a dbt model, or when a model has no primary-key tests.
---

# Add the right tests to a dbt model

## 1. Find the grain
Read the model SQL and description. The grain is the column set that should be unique per row (e.g. `order_id`, or `date + region`). If it is unclear, ask; don't guess.

## 2. Primary key tests (always)
```yaml
columns:
  - name: order_id
    data_tests: [unique, not_null]
```
For a composite grain use `dbt_utils.unique_combination_of_columns`.

## 3. Business-rule tests (only where a rule exists)
- `accepted_values` for status-like columns. Take the values from the source system's docs or from `select distinct`, then confirm them with the user.
- `relationships` for every foreign key to a dimension in the same project.
- `dbt_utils.expression_is_true` for invariants such as `amount_usd >= 0`.
- Use `config: {severity: warn}` for rules the business has not committed to.

## 4. Unit tests for logic (dbt ≥ 1.8)
Add a `unit_tests:` block for any CASE logic, window function or incremental filter. Use 2–4 input rows that cover the edge case, and give the expected output.

## 5. Verify
`dbt build -s <model>` and paste the result. If a new test fails, report the failing rows (`--store-failures`). Don't weaken the test.
