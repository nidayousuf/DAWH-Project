-- FactManufacturing: accumulating snapshot, one row per manufacturing order placed by the as-of date.
-- A new order is inserted with only its planned values. When a later load reaches a milestone (start, completion,
-- quality sample, release) the same row is updated: the milestone date key is filled and the results appear.
CREATE SEQUENCE IF NOT EXISTS inv.seq_mfg START 1;
CREATE TABLE IF NOT EXISTS inv.fact_manufacturing (
    mfg_key BIGINT, order_datekey INTEGER, planstart_datekey INTEGER, planend_datekey INTEGER, actualstart_datekey INTEGER,
    actualend_datekey INTEGER, sample_datekey INTEGER, release_datekey INTEGER,
    med_key INTEGER, plant_key INTEGER, batch_key INTEGER, prodflags_key INTEGER, mfg_orderid VARCHAR,
    qty_planned INTEGER, qty_produced INTEGER, qty_rejected INTEGER, qty_released INTEGER, yield_pct DECIMAL(5,2),
    setup_hours DECIMAL(8,1), run_hours DECIMAL(8,1), downtime_hours DECIMAL(8,1), delay_days INTEGER,
    labor_cost_usd DECIMAL(12,2), material_cost_usd DECIMAL(12,2), overhead_cost_usd DECIMAL(12,2), total_cost_usd DECIMAL(12,2),
    cost_perpack_usd DECIMAL(10,4), planned_leaddays INTEGER, ordertorelease_days INTEGER);

CREATE OR REPLACE TEMP TABLE mfg_now AS
SELECT v.mfg_orderid,
       CAST(strftime(v.order_date, '%Y%m%d') AS INTEGER) AS order_datekey,
       CAST(strftime(v.planned_start_date, '%Y%m%d') AS INTEGER) AS planstart_datekey,
       CAST(strftime(v.planned_completion_date, '%Y%m%d') AS INTEGER) AS planend_datekey,
       CAST(strftime(v.actual_start_date, '%Y%m%d') AS INTEGER) AS actualstart_datekey,
       CAST(strftime(v.actual_completion_date, '%Y%m%d') AS INTEGER) AS actualend_datekey,
       CAST(strftime(v.quality_sample_date, '%Y%m%d') AS INTEGER) AS sample_datekey,
       CAST(strftime(v.batch_release_date, '%Y%m%d') AS INTEGER) AS release_datekey,
       COALESCE(m.med_key, m1.med_key, -1) AS med_key, COALESCE(p.plant_key, -1) AS plant_key,
       COALESCE(b.batch_key, -1) AS batch_key, COALESCE(f.prodflags_key, -1) AS prodflags_key,
       CAST(v.qty_planned AS INTEGER) AS qty_planned, CAST(v.qty_produced AS INTEGER) AS qty_produced,
       CAST(v.qty_rejected AS INTEGER) AS qty_rejected, CAST(v.qty_released AS INTEGER) AS qty_released,
       CAST(v.yield_pct AS DECIMAL(5,2)) AS yield_pct, CAST(v.setup_hours AS DECIMAL(8,1)) AS setup_hours,
       CAST(v.run_hours AS DECIMAL(8,1)) AS run_hours, CAST(v.downtime_hours AS DECIMAL(8,1)) AS downtime_hours,
       CAST(v.delay_days AS INTEGER) AS delay_days, CAST(v.labor_cost_usd AS DECIMAL(12,2)) AS labor_cost_usd,
       CAST(v.material_cost_usd AS DECIMAL(12,2)) AS material_cost_usd, CAST(v.overhead_cost_usd AS DECIMAL(12,2)) AS overhead_cost_usd,
       CAST(v.total_cost_usd AS DECIMAL(12,2)) AS total_cost_usd, CAST(v.cost_perpack_usd AS DECIMAL(10,4)) AS cost_perpack_usd,
       CAST(v.planned_leaddays AS INTEGER) AS planned_leaddays, CAST(v.ordertorelease_days AS INTEGER) AS ordertorelease_days
FROM inv.v_mfg_masked v
LEFT JOIN inv.dim_medicine m ON m.med_id = v.med_id AND v.order_date BETWEEN m.eff_start_date AND m.eff_end_date
LEFT JOIN (SELECT * FROM inv.dim_medicine QUALIFY row_number() OVER (PARTITION BY med_id ORDER BY eff_start_date) = 1) m1 ON m1.med_id = v.med_id
LEFT JOIN inv.dim_plant p ON p.plant_id = v.plant_id
LEFT JOIN inv.dim_batch b ON b.batch_id = v.batch_id
LEFT JOIN inv.dim_production_flags f ON f.batch_status = v.batch_status AND f.qualitytest_status = v.qualitytest_status
      AND f.deviation_flag = v.deviation_flag AND f.deviation_category = v.deviation_category AND f.delay_reason = v.delay_reason
      AND f.mfg_priority = v.mfg_priority AND f.planningrun_type = v.planningrun_type AND f.demandsignal_source = v.demandsignal_source;

-- new orders
INSERT INTO inv.fact_manufacturing
SELECT nextval('inv.seq_mfg'), n.order_datekey, n.planstart_datekey, n.planend_datekey, n.actualstart_datekey, n.actualend_datekey,
       n.sample_datekey, n.release_datekey, n.med_key, n.plant_key, n.batch_key, n.prodflags_key, n.mfg_orderid,
       n.qty_planned, n.qty_produced, n.qty_rejected, n.qty_released, n.yield_pct, n.setup_hours, n.run_hours, n.downtime_hours,
       n.delay_days, n.labor_cost_usd, n.material_cost_usd, n.overhead_cost_usd, n.total_cost_usd, n.cost_perpack_usd,
       n.planned_leaddays, n.ordertorelease_days
FROM mfg_now n WHERE NOT EXISTS (SELECT 1 FROM inv.fact_manufacturing f WHERE f.mfg_orderid = n.mfg_orderid)
ORDER BY n.order_datekey, n.mfg_orderid;

-- orders that reached a new milestone since the last load
UPDATE inv.fact_manufacturing f SET
       actualstart_datekey = n.actualstart_datekey, actualend_datekey = n.actualend_datekey, sample_datekey = n.sample_datekey,
       release_datekey = n.release_datekey, prodflags_key = n.prodflags_key, qty_produced = n.qty_produced, qty_rejected = n.qty_rejected,
       qty_released = n.qty_released, yield_pct = n.yield_pct, setup_hours = n.setup_hours, run_hours = n.run_hours,
       downtime_hours = n.downtime_hours, delay_days = n.delay_days, labor_cost_usd = n.labor_cost_usd, material_cost_usd = n.material_cost_usd,
       overhead_cost_usd = n.overhead_cost_usd, total_cost_usd = n.total_cost_usd, cost_perpack_usd = n.cost_perpack_usd,
       ordertorelease_days = n.ordertorelease_days
FROM mfg_now n
WHERE f.mfg_orderid = n.mfg_orderid
  AND (f.actualstart_datekey, f.actualend_datekey, f.sample_datekey, f.release_datekey, f.prodflags_key)
      IS DISTINCT FROM (n.actualstart_datekey, n.actualend_datekey, n.sample_datekey, n.release_datekey, n.prodflags_key);
