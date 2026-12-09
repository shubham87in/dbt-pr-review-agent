## 🤖 dbt PR review

**Risk: 🔴 HIGH** · 1 added · 1 modified · 0 removed

This PR has 1 breaking change that will hit downstream consumers.

1. `fct_orders`: Keep the old column (alias it) or update the downstream models in this PR.
2. `fct_orders`: Keep `incremental` unless the table is small; note the cost change if intended.
3. `fct_orders`: Restore the removed test, or replace it with a stronger one.
4. `fct_refunds`: Add `unique` and `not_null` tests on the grain column.
5. `fct_refunds`: Add a model description in the YAML.
6. `fct_refunds`: List columns explicitly so the public contract is deliberate.

### Findings

| Severity | Model | Rule | Detail |
|---|---|---|---|
| 🔴 HIGH | `fct_orders` | breaking-column-removal | Column `amount_usd` was removed but is referenced by rpt_revenue_daily. |
| 🟠 MEDIUM | `fct_orders` | incremental-removed | Materialization changed incremental → table; full rebuild cost every run. |
| 🟠 MEDIUM | `fct_orders` | test-removed | `accepted_values` test on `status` was removed. |
| 🟠 MEDIUM | `fct_refunds` | missing-primary-key-test | No column has both `unique` and `not_null` tests. |
| 🟡 LOW | `fct_refunds` | missing-description | Model has no description. |
| 🟡 LOW | `fct_refunds` | select-star-public | `select *` in a public model lets upstream columns leak into the contract. |

### Blast radius

- `fct_orders` → `rpt_revenue_daily`, `exec_dashboard (exposure)`

<sub>Rules are deterministic; narrative by `template`. Severity never comes from the LLM.</sub>
