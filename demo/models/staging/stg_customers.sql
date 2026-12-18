select
    customer_id,
    customer_name,
    country
from {{ ref('raw_customers') }}
