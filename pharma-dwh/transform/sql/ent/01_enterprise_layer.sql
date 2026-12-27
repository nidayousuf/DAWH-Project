-- Phase 4 - Enterprise Fact Constellation layer (PostgreSQL schema ent).
-- The three marts already share conformed dimensions (sdi.dim_date, the med_key of DimMedicine, inv.dim_warehouse,
-- inv.dim_carrier, inv.dim_batch). This layer answers questions that need more than one fact ("drill-across").
-- Optimisation rule used everywhere: aggregate EACH fact to the common grain first, then join the small results on the
-- conformed keys. Joining the facts row by row would multiply rows (fan-out) and give wrong totals.

CREATE SCHEMA IF NOT EXISTS ent;

-- conformed month and current medicine (one row per medicine id) for the 360 dashboard
DROP TABLE IF EXISTS ent.dim_month CASCADE;
CREATE TABLE ent.dim_month AS
SELECT DISTINCT month_start_date, year, quarter, month_no, month_name,
       to_char(month_start_date, 'YYYY-MM') AS year_month, year * 100 + month_no AS month_key
FROM sdi.dim_date
WHERE month_start_date BETWEEN date '2023-01-01'
      AND (SELECT to_date(max(snapshot_datekey)::text, 'YYYYMMDD') FROM inv.agg_stock_daily);
ALTER TABLE ent.dim_month ADD PRIMARY KEY (month_start_date);

DROP TABLE IF EXISTS ent.dim_medicine CASCADE;
CREATE TABLE ent.dim_medicine AS
SELECT DISTINCT ON (med_id) med_id, med_name, med_class, disease_cat, cold_chain, presc_class, unit_mfgcost_usd
FROM inv.dim_medicine ORDER BY med_id, eff_start_date DESC;
ALTER TABLE ent.dim_medicine ADD PRIMARY KEY (med_id);

-- ---------------------------------------------------------------------------------------- medicine x month (drill-across)
DROP TABLE IF EXISTS ent.agg_medicine_month CASCADE;
CREATE TABLE ent.agg_medicine_month AS
WITH med AS (SELECT med_key, med_id FROM inv.dim_medicine),
sales AS (           -- demand side 1: pharmacy / hospital-pharmacy sales (SDI summary table)
    SELECT a.month_start_date, m.med_id, sum(a.qty_sold) AS qty_sold, sum(a.net_sales_usd) AS net_sales_usd,
           sum(a.gross_margin_usd) AS gross_margin_usd
    FROM sdi.agg_sales_month a JOIN med m USING (med_key) GROUP BY 1, 2),
demand AS (          -- demand side 2: hospital demand (SDI fact)
    SELECT date_trunc('month', to_date(d.date_key::text, 'YYYYMMDD'))::date AS month_start_date, m.med_id,
           sum(qty_forecast) AS qty_forecast, sum(qty_requested) AS qty_requested, sum(qty_received) AS qty_received, sum(qty_consumed) AS qty_consumed,
           sum(qty_unfulfilled) AS qty_unfulfilled, sum(unfulfilled_value_usd) AS unfulfilled_value_usd
    FROM sdi.fact_demand d JOIN med m USING (med_key) GROUP BY 1, 2),
releases AS (        -- supply side 1: manufacturing batch releases (INV fact)
    SELECT date_trunc('month', to_date(release_datekey::text, 'YYYYMMDD'))::date AS month_start_date, m.med_id,
           sum(qty_released) AS qty_released, count(*) AS batches_released
    FROM inv.fact_manufacturing f JOIN med m USING (med_key) WHERE release_datekey IS NOT NULL GROUP BY 1, 2),
deliveries AS (      -- supply side 2: deliveries into the warehouses (INV fact + delivery flags)
    SELECT date_trunc('month', to_date(delivered_datekey::text, 'YYYYMMDD'))::date AS month_start_date, m.med_id,
           count(*) AS delivery_lines, sum(qty_delivered) AS qty_delivered,
           count(*) FILTER (WHERE fl.otif_flag = 'Y') AS otif_lines, sum(freight_cost_usd) AS freight_cost_usd
    FROM inv.fact_delivery f JOIN med m USING (med_key) JOIN inv.dim_delivery_flags fl USING (deliveryflags_key)
    WHERE delivered_datekey IS NOT NULL GROUP BY 1, 2),
month_end AS (SELECT max(snapshot_datekey) AS k FROM inv.agg_stock_daily GROUP BY snapshot_datekey / 100),
stock AS (           -- stock: level on the last snapshot day of each month (never summed over days)
    SELECT date_trunc('month', to_date(a.snapshot_datekey::text, 'YYYYMMDD'))::date AS month_start_date, m.med_id,
           sum(qty_closing) AS qty_closing, sum(qty_available) AS qty_available,
           count(*) FILTER (WHERE stock_status = 'Stockout') AS stockout_pairs,
           count(*) FILTER (WHERE stock_status = 'Stockout risk') AS stockout_risk_pairs,
           count(*) FILTER (WHERE stock_status = 'Overstock') AS overstock_pairs,
           sum(qty_expiry90) AS qty_expiry90, sum(atrisk_value_usd) AS expiry_value_at_risk_usd
    FROM inv.agg_stock_daily a JOIN month_end e ON a.snapshot_datekey = e.k JOIN med m USING (med_key) GROUP BY 1, 2),
lots AS (            -- cold-chain risk 1: lots received and lots over the excursion budget (TRC fact)
    SELECT date_trunc('month', to_date(received_datekey::text, 'YYYYMMDD'))::date AS month_start_date, m.med_id,
           count(*) AS lots_received,
           count(*) FILTER (WHERE integrity_status = 'Excursion budget exceeded') AS lots_over_budget,
           sum(value_on_hand_usd) FILTER (WHERE quality_action = 'Quality review needed') AS value_under_review_usd,
           sum(excursion_minutes) / 60.0 AS lot_hours_out_of_range
    FROM trc.fact_batch_trace b JOIN med m USING (med_key) GROUP BY 1, 2),
transit AS (         -- cold-chain risk 2: what the shipment loggers saw (TRC fact)
    SELECT date_trunc('month', to_date(delivered_datekey::text, 'YYYYMMDD'))::date AS month_start_date, m.med_id,
           count(*) FILTER (WHERE shock_breach_readings > 0) AS lines_with_shock,
           sum(excursion_readings) AS transit_excursion_readings
    FROM trc.fact_shipment_coldchain s JOIN med m USING (med_key) GROUP BY 1, 2),
grid AS (SELECT month_start_date, med_id FROM sales UNION SELECT month_start_date, med_id FROM demand
         UNION SELECT month_start_date, med_id FROM releases UNION SELECT month_start_date, med_id FROM deliveries
         UNION SELECT month_start_date, med_id FROM stock UNION SELECT month_start_date, med_id FROM lots)
SELECT g.month_start_date, (extract(year FROM g.month_start_date) * 100 + extract(month FROM g.month_start_date))::int AS month_key,
       g.med_id,
       coalesce(s.qty_sold, 0) AS qty_sold, coalesce(s.net_sales_usd, 0) AS net_sales_usd, coalesce(s.gross_margin_usd, 0) AS gross_margin_usd,
       coalesce(d.qty_forecast, 0) AS qty_forecast, coalesce(d.qty_requested, 0) AS qty_requested, coalesce(d.qty_received, 0) AS qty_received,
       coalesce(d.qty_consumed, 0) AS qty_consumed, coalesce(d.qty_unfulfilled, 0) AS qty_unfulfilled,
       coalesce(d.unfulfilled_value_usd, 0) AS unfulfilled_value_usd,
       coalesce(r.qty_released, 0) AS qty_released, coalesce(r.batches_released, 0) AS batches_released,
       coalesce(v.delivery_lines, 0) AS delivery_lines, coalesce(v.qty_delivered, 0) AS qty_delivered,
       coalesce(v.otif_lines, 0) AS otif_lines, coalesce(v.freight_cost_usd, 0) AS freight_cost_usd,
       st.qty_closing, st.qty_available, st.stockout_pairs, st.stockout_risk_pairs, st.overstock_pairs,
       st.qty_expiry90, st.expiry_value_at_risk_usd,
       coalesce(l.lots_received, 0) AS lots_received, coalesce(l.lots_over_budget, 0) AS lots_over_budget,
       coalesce(l.value_under_review_usd, 0) AS value_under_review_usd, coalesce(l.lot_hours_out_of_range, 0) AS lot_hours_out_of_range,
       coalesce(t.lines_with_shock, 0) AS lines_with_shock, coalesce(t.transit_excursion_readings, 0) AS transit_excursion_readings
FROM grid g
LEFT JOIN sales s USING (month_start_date, med_id)   LEFT JOIN demand d USING (month_start_date, med_id)
LEFT JOIN releases r USING (month_start_date, med_id) LEFT JOIN deliveries v USING (month_start_date, med_id)
LEFT JOIN stock st USING (month_start_date, med_id)  LEFT JOIN lots l USING (month_start_date, med_id)
LEFT JOIN transit t USING (month_start_date, med_id)
WHERE g.month_start_date IN (SELECT month_start_date FROM ent.dim_month);
ALTER TABLE ent.agg_medicine_month ADD PRIMARY KEY (month_start_date, med_id);
CREATE INDEX ON ent.agg_medicine_month (med_id);

-- ---------------------------------------------------------------------------------------- warehouse x month (drill-across)
DROP TABLE IF EXISTS ent.agg_warehouse_month CASCADE;
CREATE TABLE ent.agg_warehouse_month AS
WITH wh AS (SELECT DISTINCT ON (warehouse_id) warehouse_key AS wkey, warehouse_id FROM inv.dim_warehouse ORDER BY warehouse_id, eff_start_date DESC),
wmap AS (SELECT w.warehouse_key, c.wkey FROM inv.dim_warehouse w JOIN wh c USING (warehouse_id)),   -- every SCD version -> current key
month_end AS (SELECT max(snapshot_datekey) AS k FROM inv.agg_stock_daily GROUP BY snapshot_datekey / 100),
stock AS (
    SELECT date_trunc('month', to_date(a.snapshot_datekey::text, 'YYYYMMDD'))::date AS month_start_date, x.wkey,
           sum(qty_closing) AS qty_closing, sum(qty_closing * dm.unit_mfgcost_usd) AS stock_value_usd,
           count(*) FILTER (WHERE stock_status IN ('Stockout', 'Stockout risk')) AS understocked_pairs,
           count(*) FILTER (WHERE stock_status = 'Overstock') AS overstock_pairs,
           sum(atrisk_value_usd) AS expiry_value_at_risk_usd
    FROM inv.agg_stock_daily a JOIN month_end e ON a.snapshot_datekey = e.k JOIN wmap x USING (warehouse_key)
    JOIN inv.dim_medicine dm USING (med_key) GROUP BY 1, 2),
deliveries AS (
    SELECT date_trunc('month', to_date(delivered_datekey::text, 'YYYYMMDD'))::date AS month_start_date, x.wkey,
           count(*) AS delivery_lines, count(*) FILTER (WHERE fl.otif_flag = 'Y') AS otif_lines, sum(qty_delivered) AS qty_delivered
    FROM inv.fact_delivery f JOIN wmap x USING (warehouse_key) JOIN inv.dim_delivery_flags fl USING (deliveryflags_key)
    WHERE delivered_datekey IS NOT NULL GROUP BY 1, 2),
thermal AS (
    SELECT date_trunc('month', to_date(date_key::text, 'YYYYMMDD'))::date AS month_start_date, x.wkey,
           sum(excursion_minutes) / 60.0 AS hours_out_of_range, sum(exposure_minutes) / 60.0 AS hours_monitored
    FROM trc.agg_thermal_daily t JOIN wmap x USING (warehouse_key) WHERE location_type = 'Warehouse area' GROUP BY 1, 2),
events AS (
    SELECT date_trunc('month', to_date(start_datekey::text, 'YYYYMMDD'))::date AS month_start_date, x.wkey,
           count(*) AS excursion_events, count(*) FILTER (WHERE severity = 'Critical') AS critical_excursions
    FROM trc.fact_excursion_event e JOIN wmap x USING (warehouse_key) WHERE area_type <> 'In transit' GROUP BY 1, 2),
lots AS (
    SELECT date_trunc('month', to_date(received_datekey::text, 'YYYYMMDD'))::date AS month_start_date, x.wkey,
           count(*) AS lots_received, count(*) FILTER (WHERE integrity_status = 'Excursion budget exceeded') AS lots_over_budget,
           sum(value_on_hand_usd) FILTER (WHERE quality_action = 'Quality review needed') AS value_under_review_usd
    FROM trc.fact_batch_trace b JOIN wmap x USING (warehouse_key) GROUP BY 1, 2),
grid AS (SELECT month_start_date, wkey FROM stock UNION SELECT month_start_date, wkey FROM deliveries
         UNION SELECT month_start_date, wkey FROM thermal UNION SELECT month_start_date, wkey FROM lots)
SELECT g.month_start_date, g.wkey AS warehouse_key,
       st.qty_closing, st.stock_value_usd, st.understocked_pairs, st.overstock_pairs, st.expiry_value_at_risk_usd,
       coalesce(d.delivery_lines, 0) AS delivery_lines, coalesce(d.otif_lines, 0) AS otif_lines, coalesce(d.qty_delivered, 0) AS qty_delivered,
       coalesce(t.hours_out_of_range, 0) AS hours_out_of_range, coalesce(t.hours_monitored, 0) AS hours_monitored,
       coalesce(e.excursion_events, 0) AS excursion_events, coalesce(e.critical_excursions, 0) AS critical_excursions,
       coalesce(l.lots_received, 0) AS lots_received, coalesce(l.lots_over_budget, 0) AS lots_over_budget,
       coalesce(l.value_under_review_usd, 0) AS value_under_review_usd
FROM grid g
LEFT JOIN stock st USING (month_start_date, wkey) LEFT JOIN deliveries d USING (month_start_date, wkey)
LEFT JOIN thermal t USING (month_start_date, wkey) LEFT JOIN events e USING (month_start_date, wkey)
LEFT JOIN lots l USING (month_start_date, wkey)
WHERE g.month_start_date IN (SELECT month_start_date FROM ent.dim_month);
ALTER TABLE ent.agg_warehouse_month ADD PRIMARY KEY (month_start_date, warehouse_key);

-- ---------------------------------------------------------------------------------------- freshness of every mart
DROP TABLE IF EXISTS ent.mart_freshness CASCADE;
CREATE TABLE ent.mart_freshness AS
SELECT 'SDI (sales & demand)' AS mart, (SELECT to_date(max(date_key)::text, 'YYYYMMDD') FROM sdi.fact_sales) AS data_through,
       (SELECT count(*) FROM sdi.fact_sales) + (SELECT count(*) FROM sdi.fact_demand) AS fact_rows
UNION ALL
SELECT 'INV (inventory & supply)', (SELECT to_date(max(snapshot_datekey)::text, 'YYYYMMDD') FROM inv.agg_stock_daily),
       (SELECT count(*) FROM inv.fact_inventory_snapshot) + (SELECT count(*) FROM inv.fact_delivery) + (SELECT count(*) FROM inv.fact_manufacturing)
UNION ALL
SELECT 'TRC (traceability & cold chain)', (SELECT max(event_ts)::date FROM trc.fact_telemetry),
       (SELECT count(*) FROM trc.fact_telemetry) + (SELECT count(*) FROM trc.fact_shipment_coldchain) + (SELECT count(*) FROM trc.fact_batch_trace);
