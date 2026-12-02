-- I4 Transfer suggestion: surplus stock in overstocked warehouses that could cover a shortage in another warehouse.
--   Giving:    status Overstock. Surplus = available packs above avgdaily x (safety + lead time + review cycle days),
--              but only from unexpired lots that still have at least the medicine's minimum remaining shelf life.
--   Receiving: status Stockout or Stockout risk. Need = avgdaily x safety stock days - (available + in transit).
-- Within a date and medicine, receivers are served in priority order (stockouts first, then lowest cover) from the
-- largest surplus first, by laying both lists on a number line and taking the overlaps.
-- Distance and transfer cost are not considered.
CREATE OR REPLACE TABLE inv.agg_transfer_suggestion AS
WITH usable AS (
    SELECT f.snapshot_datekey, w.warehouse_id, m.med_id,
           SUM(CASE WHEN f.days_toexpiry >= GREATEST(m.min_remshelflifedays, 1) THEN f.qty_available ELSE 0 END) AS usable
    FROM inv.fact_inventory_snapshot f
    JOIN inv.dim_warehouse w ON w.warehouse_key = f.warehouse_key
    JOIN inv.dim_medicine m ON m.med_key = f.med_key
    WHERE f.expiry_datekey > f.snapshot_datekey
    GROUP BY 1, 2, 3),
base AS (
    SELECT a.snapshot_datekey, a.warehouse_key, a.med_key, w.warehouse_id, m.med_id, a.stock_status,
           a.avgdaily_shipped AS dl, a.qty_available AS avail, a.qty_intransit AS it, a.days_ofcover AS cover,
           m.safety_stockdays AS ss, m.mfg_leadtimedays AS lt, m.reorder_cycledays AS rv, m.unit_mfgcost_usd AS cost,
           COALESCE(u.usable, 0) AS usable
    FROM inv.agg_stock_daily a
    JOIN inv.dim_warehouse w ON w.warehouse_key = a.warehouse_key
    JOIN inv.dim_medicine m ON m.med_key = a.med_key
    LEFT JOIN usable u ON u.snapshot_datekey = a.snapshot_datekey AND u.warehouse_id = w.warehouse_id AND u.med_id = m.med_id
    WHERE a.stock_status IN ('Overstock', 'Stockout', 'Stockout risk')),
giving AS (
    SELECT snapshot_datekey, med_id, med_key, warehouse_key, warehouse_id, cost,
           LEAST(usable, CAST(floor(avail - dl * (ss + lt + rv)) AS BIGINT)) AS qty
    FROM base WHERE stock_status = 'Overstock'),
giving_pos AS (
    SELECT *, SUM(qty) OVER (PARTITION BY snapshot_datekey, med_id ORDER BY qty DESC, warehouse_id ROWS UNBOUNDED PRECEDING) AS hi
    FROM giving WHERE qty > 0),
receiving AS (
    SELECT snapshot_datekey, med_id, warehouse_key, warehouse_id, stock_status, cover,
           CAST(ceil(dl * ss - (avail + it)) AS BIGINT) AS qty
    FROM base WHERE stock_status IN ('Stockout', 'Stockout risk')),
receiving_pos AS (
    SELECT *, SUM(qty) OVER (PARTITION BY snapshot_datekey, med_id
                             ORDER BY CASE WHEN stock_status = 'Stockout' THEN 0 ELSE 1 END, COALESCE(cover, 0), warehouse_id
                             ROWS UNBOUNDED PRECEDING) AS hi
    FROM receiving WHERE qty > 0)
SELECT g.snapshot_datekey, g.med_key, g.warehouse_key AS from_warehousekey, r.warehouse_key AS to_warehousekey,
       CAST(LEAST(g.hi, r.hi) - GREATEST(g.hi - g.qty, r.hi - r.qty) AS INTEGER) AS qty_suggested,
       CAST(round((LEAST(g.hi, r.hi) - GREATEST(g.hi - g.qty, r.hi - r.qty)) * g.cost, 2) AS DECIMAL(14,2)) AS transfer_value_usd
FROM giving_pos g JOIN receiving_pos r ON r.snapshot_datekey = g.snapshot_datekey AND r.med_id = g.med_id
WHERE LEAST(g.hi, r.hi) > GREATEST(g.hi - g.qty, r.hi - r.qty)
ORDER BY g.snapshot_datekey, g.med_key, from_warehousekey, to_warehousekey;

UPDATE inv.agg_stock_daily a SET qty_suggestedtransferin = t.qty
FROM (SELECT snapshot_datekey, med_key, to_warehousekey, CAST(SUM(qty_suggested) AS INTEGER) AS qty
      FROM inv.agg_transfer_suggestion GROUP BY 1, 2, 3) t
WHERE a.snapshot_datekey = t.snapshot_datekey AND a.med_key = t.med_key AND a.warehouse_key = t.to_warehousekey;
