-- AggStockDaily: one row per warehouse, medicine and date for every pair that has held stock up to that date
-- (pairs with zero stock included). Holds stock status, days of cover, expiry buckets, in-transit packs and
-- the columns that the added features (I1, I2, I4) fill in later. Rebuilt on every run.
CREATE OR REPLACE TABLE inv.agg_stock_daily AS
WITH lots AS (
    SELECT d.full_date AS dt, w.warehouse_id, m.med_id,
           SUM(CASE WHEN f.expiry_datekey > f.snapshot_datekey THEN f.qty_available ELSE 0 END) AS avail,
           SUM(f.qty_closing) AS closing, SUM(f.qty_shipped) AS shipped,
           SUM(CASE WHEN f.days_toexpiry BETWEEN 1 AND 30  THEN f.qty_closing ELSE 0 END) AS e30,
           SUM(CASE WHEN f.days_toexpiry BETWEEN 31 AND 60 THEN f.qty_closing ELSE 0 END) AS e60,
           SUM(CASE WHEN f.days_toexpiry BETWEEN 61 AND 90 THEN f.qty_closing ELSE 0 END) AS e90,
           SUM(CASE WHEN f.days_toexpiry BETWEEN 91 AND 180 THEN f.qty_closing ELSE 0 END) AS e180,
           SUM(CASE WHEN f.days_toexpiry BETWEEN 1 AND 90 THEN f.stock_value_usd ELSE 0 END) AS risk_value
    FROM inv.fact_inventory_snapshot f
    JOIN sdi.dim_date d ON d.date_key = f.snapshot_datekey
    JOIN inv.dim_warehouse w ON w.warehouse_key = f.warehouse_key
    JOIN inv.dim_medicine m ON m.med_key = f.med_key
    GROUP BY 1, 2, 3),
dates AS (SELECT DISTINCT dt FROM lots),
firsts AS (SELECT warehouse_id, med_id, min(dt) AS first_dt FROM lots GROUP BY 1, 2),
grid AS (SELECT f.warehouse_id, f.med_id, d.dt FROM firsts f JOIN dates d ON d.dt >= f.first_dt),
daily AS (
    SELECT g.warehouse_id, g.med_id, g.dt,
           CAST(COALESCE(l.avail, 0) AS BIGINT) AS avail, CAST(COALESCE(l.closing, 0) AS BIGINT) AS closing, CAST(COALESCE(l.shipped, 0) AS BIGINT) AS shipped,
           CAST(COALESCE(l.e30, 0) AS BIGINT) AS e30, CAST(COALESCE(l.e60, 0) AS BIGINT) AS e60, CAST(COALESCE(l.e90, 0) AS BIGINT) AS e90,
           CAST(COALESCE(l.e180, 0) AS BIGINT) AS e180, COALESCE(l.risk_value, 0) AS risk_value
    FROM grid g LEFT JOIN lots l ON l.warehouse_id = g.warehouse_id AND l.med_id = g.med_id AND l.dt = g.dt),
win AS (
    SELECT *, SUM(shipped) OVER (PARTITION BY warehouse_id, med_id ORDER BY dt
                                 RANGE BETWEEN INTERVAL 29 DAY PRECEDING AND CURRENT ROW) / 30.0 AS avgdaily
    FROM daily),
transit AS (
    SELECT g.warehouse_id, g.med_id, g.dt, SUM(l.shipped_quantity_packs) AS in_transit
    FROM grid g JOIN inv.v_delivery_seen l ON l.wh_id = g.warehouse_id AND l.med_id = g.med_id
         AND l.dispatch_date <= g.dt AND (l.delivered_seen IS NULL OR l.delivered_seen > g.dt)
    GROUP BY 1, 2, 3),
keyed AS (
    SELECT w.*, COALESCE(t.in_transit, 0) AS in_transit,
           m.med_key, wh.warehouse_key, m.safety_stockdays AS ss, m.mfg_leadtimedays AS lt, m.reorder_cycledays AS rv, m.unit_mfgcost_usd
    FROM win w
    LEFT JOIN transit t ON t.warehouse_id = w.warehouse_id AND t.med_id = w.med_id AND t.dt = w.dt
    LEFT JOIN inv.dim_medicine m ON m.med_id = w.med_id AND w.dt BETWEEN m.eff_start_date AND m.eff_end_date
    LEFT JOIN inv.dim_warehouse wh ON wh.warehouse_id = w.warehouse_id AND w.dt BETWEEN wh.eff_start_date AND wh.eff_end_date)
SELECT CAST(strftime(dt, '%Y%m%d') AS INTEGER) AS snapshot_datekey, warehouse_key, med_key,
       CAST(avail AS INTEGER) AS qty_available, CAST(closing AS INTEGER) AS qty_closing, CAST(shipped AS INTEGER) AS qty_shipped,
       CAST(avgdaily AS DECIMAL(12,2)) AS avgdaily_shipped,
       CAST(CASE WHEN avgdaily > 0 THEN avail / avgdaily END AS DECIMAL(10,1)) AS days_ofcover,
       CASE WHEN avail = 0 AND avgdaily = 0 THEN 'Not active'
            WHEN avail = 0 THEN 'Stockout'
            WHEN avgdaily = 0 THEN 'Overstock'
            WHEN avail / avgdaily < ss THEN 'Stockout risk'
            WHEN avail / avgdaily <= ss + lt + rv THEN 'Healthy'
            ELSE 'Overstock' END AS stock_status,
       CAST(e30 AS INTEGER) AS qty_expiry30, CAST(e60 AS INTEGER) AS qty_expiry60, CAST(e90 AS INTEGER) AS qty_expiry90, CAST(e180 AS INTEGER) AS qty_expiry180,
       CAST(risk_value AS DECIMAL(14,2)) AS atrisk_value_usd,
       CAST(in_transit AS INTEGER) AS qty_intransit,
       CAST(0 AS INTEGER) AS qty_projectedexpiry, CAST(0 AS INTEGER) AS qty_suggestedorder, CAST(0 AS INTEGER) AS qty_suggestedtransferin
FROM keyed
ORDER BY snapshot_datekey, warehouse_key, med_key;
