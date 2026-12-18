select
    cast(order_date as varchar) || '|' || coalesce(country, 'unknown') as revenue_day_key,
    order_date,
    country,
    count(*) as orders,
    sum(amount_usd) as revenue_usd
from {{ ref('fct_orders') }}
where status = 'completed'
group by order_date, country
