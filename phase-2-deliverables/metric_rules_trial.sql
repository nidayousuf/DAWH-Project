-- Source of the "Trial of the stock rules" table on the Metric.Rules sheet of INV.Excel.xlsx.
-- Reads the staging tables for files 04 (stg.warehouse_snapshot) and 01 (stg.master_data); nothing is written.
-- Run:  docker compose cp ..\phase-2-deliverables\metric_rules_trial.sql postgres:/tmp/t.sql
--       docker compose exec postgres psql -U postgres -d pharma_dwh -P pager=off -f /tmp/t.sql
-- Cut-off dates = the end of each load: historical, refresh 1, refresh 2. Rules are those on Metric.Rules.

\echo == Stock status of warehouse-medicine pairs (Warehouse-medicine pairs, Not active, Stockout, Stockout risk, Healthy, Overstock)
with cut(d) as (values (date '2025-12-31'), (date '2026-03-31'), (date '2026-06-30')),
-- pairs that have held stock up to the cut-off date
pairs as (select distinct warehouse_id, medicine_id, d from stg.warehouse_snapshot, cut where snapshot_date <= d),
-- available (unexpired) stock on the cut-off date, and average daily shipments over the 30 days up to it
x as (select p.d, p.warehouse_id, p.medicine_id,
             coalesce(sum(s.available_quantity_packs) filter (where s.snapshot_date = p.d and s.batch_expiry_date > p.d), 0) as avail,
             coalesce(sum(s.shipped_quantity_packs), 0) / 30.0 as daily
      from pairs p left join stg.warehouse_snapshot s
        on s.warehouse_id = p.warehouse_id and s.medicine_id = p.medicine_id and s.snapshot_date between p.d - 29 and p.d
      group by 1, 2, 3),
-- policy values from the medicine master (latest version)
m as (select distinct on (medicine_id) medicine_id, safety_stock_days ss, manufacturing_lead_time_days lt, reorder_review_cycle_days rv
      from stg.master_data order by medicine_id, effective_from_date desc),
y as (select d, case when avail = 0 and daily = 0 then 'Not active'
                     when avail = 0 then 'Stockout'
                     when daily = 0 then 'Overstock'
                     when avail / daily < ss then 'Stockout risk'
                     when avail / daily <= ss + lt + rv then 'Healthy'
                     else 'Overstock' end as status
      from x join m using (medicine_id))
select status, count(*) filter (where d = '2025-12-31') as "31-Dec-2025", count(*) filter (where d = '2026-03-31') as "31-Mar-2026", count(*) filter (where d = '2026-06-30') as "30-Jun-2026"
from y group by rollup (status) order by status nulls first;

\echo == Lots with stock, and lots by days left to expiry (Lots with stock, 1-30, 31-60, 61-90, within 180 days)
select snapshot_date,
       count(*) filter (where closing_quantity_packs > 0)                                          as lots_with_stock,
       count(*) filter (where closing_quantity_packs > 0 and days_to_expiry between 1 and 30)      as d1_30,
       count(*) filter (where closing_quantity_packs > 0 and days_to_expiry between 31 and 60)     as d31_60,
       count(*) filter (where closing_quantity_packs > 0 and days_to_expiry between 61 and 90)     as d61_90,
       count(*) filter (where closing_quantity_packs > 0 and days_to_expiry between 1 and 180)     as within_180
from stg.warehouse_snapshot where snapshot_date in ('2025-12-31', '2026-03-31', '2026-06-30')
group by 1 order by 1;
