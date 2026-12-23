- **Shorter, faster rolling and ClickHouse queries:** `rolling` totals now scan their rows once
  instead of once per spanned period, shrinking generated SQL across all warehouses and fixing
  timeouts and OOMs on 28-day ClickHouse queries. Lookups by cast columns on dated tables under
  ClickHouse row conditions also no longer repeat conditions past server limits.
