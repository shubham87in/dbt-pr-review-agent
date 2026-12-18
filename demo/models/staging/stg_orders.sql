select
    order_id,
    customer_id,
    cast(ordered_at as date) as order_date,
    status,
    amount_cents / 100.0 as amount_usd
from {{ ref('raw_orders') }}
