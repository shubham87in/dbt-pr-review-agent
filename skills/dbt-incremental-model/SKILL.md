---
name: dbt-incremental-model
description: Convert a dbt model to incremental or fix an incremental model on Snowflake. Use for slow or expensive table rebuilds, late-arriving data, or duplicate rows after incremental runs.
---

# Build a correct incremental model (Snowflake)

## Decide first
Make a model incremental only if a full rebuild is slow or costly **and** new rows can be found by a timestamp or id. Small tables should stay `table`.

## Template
```sql
{{ config(
    materialized='incremental',
    unique_key='event_id',
    incremental_strategy='merge',
    on_schema_change='append_new_columns',
    cluster_by=['event_date']
) }}

select ...
from {{ ref('stg_events') }}
{% if is_incremental() %}
  -- lookback window to catch late-arriving events
  where loaded_at > (select dateadd('hour', -{{ var('lookback_hours', 3) }}, max(loaded_at)) from {{ this }})
{% endif %}
```

## Rules
- Filter on **load time** (`loaded_at`), not event time, so late events aren't skipped. Keep a lookback and let `merge` dedupe on `unique_key`.
- `unique_key` must really be unique in each batch. Dedupe in the select with `qualify row_number() over (partition by event_id order by loaded_at desc) = 1`.
- For very large append-only tables, `incremental_strategy='microbatch'` with `event_time` and `batch_size` gives automatic backfills.
- Test the incremental path: `dbt build -s model` twice, then `dbt build -s model --full-refresh`, and compare row counts and sums.
- Document the lookback and the backfill command in the model description.
