-- I1 Projected expiry: packs that will not ship before they expire at the recent daily shipping rate.
-- Per warehouse and medicine, lots are taken in expiry order (first-expired-first-out). With
--   C_k = packs in lots 1..k   and   t_k = days left of lot k,  D = average daily shipments of the last 30 days,
-- the packs of lots 1..k that cannot be sold in time are  max(0, C_k - D * t_k - packs already lost)  per lot, which adds up to
--   projected expiry = max(0, max over lots of (C_k - D * t_k)).
-- (This equals the lot-by-lot rule on the Metric.Rules sheet; it is checked against a lot-by-lot simulation.)
CREATE OR REPLACE TEMP TABLE proj AS
WITH lots AS (
    SELECT f.snapshot_datekey, w.warehouse_id, m.med_id, f.days_toexpiry AS t, f.qty_closing AS q, f.warehouselot_id
    FROM inv.fact_inventory_snapshot f
    JOIN inv.dim_warehouse w ON w.warehouse_key = f.warehouse_key
    JOIN inv.dim_medicine m ON m.med_key = f.med_key
    WHERE f.qty_closing > 0 AND f.days_toexpiry >= 1),
cum AS (
    SELECT *, SUM(q) OVER (PARTITION BY snapshot_datekey, warehouse_id, med_id ORDER BY t, warehouselot_id
                           ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS c
    FROM lots),
pairs AS (
    SELECT a.snapshot_datekey, a.warehouse_key, a.med_key, w.warehouse_id, m.med_id, a.avgdaily_shipped
    FROM inv.agg_stock_daily a
    JOIN inv.dim_warehouse w ON w.warehouse_key = a.warehouse_key
    JOIN inv.dim_medicine m ON m.med_key = a.med_key)
SELECT p.snapshot_datekey, p.warehouse_key, p.med_key, GREATEST(0, MAX(c.c - p.avgdaily_shipped * c.t)) AS proj
FROM cum c JOIN pairs p ON p.snapshot_datekey = c.snapshot_datekey AND p.warehouse_id = c.warehouse_id AND p.med_id = c.med_id
GROUP BY 1, 2, 3;

UPDATE inv.agg_stock_daily a SET qty_projectedexpiry = CAST(round(p.proj) AS INTEGER)
FROM proj p
WHERE a.snapshot_datekey = p.snapshot_datekey AND a.warehouse_key = p.warehouse_key AND a.med_key = p.med_key;
