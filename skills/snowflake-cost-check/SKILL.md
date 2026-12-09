---
name: snowflake-cost-check
description: Find the most expensive dbt models and queries on Snowflake and suggest fixes. Use when the user asks about Snowflake cost, credits, slow dbt runs, or warehouse sizing.
---

# Snowflake cost check for a dbt project

## 1. Most expensive dbt models (last 7 days)
dbt sets `query_tag` per model when `query_tag` is configured, so attribute cost by tag:
```sql
select query_tag,
       count(*) as runs,
       sum(total_elapsed_time) / 1000 / 60 as minutes,
       sum(credits_used_cloud_services) as cloud_credits,
       max(bytes_scanned) / power(1024, 3) as max_gb_scanned
from snowflake.account_usage.query_history
where start_time > dateadd('day', -7, current_timestamp())
  and query_tag ilike 'dbt%'
group by 1
order by minutes desc
limit 20;
```
For per-query credit attribution, join `snowflake.account_usage.query_attribution_history` on `query_id`.

## 2. For each top model, check
- **Full rebuilds of large tables** → make it incremental (see the `dbt-incremental-model` skill).
- **Partition pruning**: `partitions_scanned / partitions_total` close to 1 on a big table means the filter doesn't match clustering. Add `cluster_by` or filter on the clustered column.
- **Spilling** (`bytes_spilled_to_remote_storage > 0`) → the warehouse is too small for that query, or the join explodes.
- **Warehouse size**: `snowflake_warehouse` per model lets heavy models use a larger warehouse without upsizing everything.
- **AI functions**: check `snowflake.account_usage.cortex_functions_usage_history` if models call `AI_COMPLETE` / `AI_CLASSIFY`, and cache results incrementally.

## 3. Report
A table of the top models with minutes, credits and the proposed fix, plus an estimated saving where you can compute one. Don't change warehouse settings yourself.
