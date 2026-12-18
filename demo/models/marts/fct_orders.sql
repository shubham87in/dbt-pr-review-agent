select
    o.order_id,
    o.customer_id,
    c.country,
    o.order_date,
    o.status,
    cast(o.amount_usd as decimal(18, 2)) as order_total_usd
from {{ ref('stg_orders') }} as o
left join {{ ref('stg_customers') }} as c using (customer_id)
