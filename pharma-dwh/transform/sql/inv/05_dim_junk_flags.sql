-- Three junk dimensions: every combination of the listed flags gets one row. New combinations are added when they appear.
CREATE TABLE IF NOT EXISTS inv.dim_stock_flags (stockflags_key INTEGER, inventory_status VARCHAR, stockout_flag VARCHAR, nearexpiry_flag VARCHAR,
    fefo_flag VARCHAR, cyclecount_flag VARCHAR, activity_status VARCHAR);
INSERT INTO inv.dim_stock_flags
SELECT (SELECT COALESCE(max(stockflags_key), 0) FROM inv.dim_stock_flags) + row_number() OVER (ORDER BY c.inventory_status, c.stockout_flag, c.nearexpiry_flag, c.fefo_flag, c.cyclecount_flag, c.activity_status), c.*
FROM (SELECT DISTINCT trim(inventory_status) AS inventory_status, trim(stockout_flag) AS stockout_flag, trim(near_expiry_flag) AS nearexpiry_flag,
             trim(fefo_compliance_flag) AS fefo_flag, trim(cycle_count_performed_flag) AS cyclecount_flag, trim(warehouse_activity_status) AS activity_status
      FROM raw.warehouse_snapshot s CROSS JOIN inv.etl_asof a WHERE s.snapshot_date <= a.as_of) c
WHERE NOT EXISTS (SELECT 1 FROM inv.dim_stock_flags d WHERE d.inventory_status = c.inventory_status AND d.stockout_flag = c.stockout_flag
      AND d.nearexpiry_flag = c.nearexpiry_flag AND d.fefo_flag = c.fefo_flag AND d.cyclecount_flag = c.cyclecount_flag AND d.activity_status = c.activity_status);

CREATE TABLE IF NOT EXISTS inv.dim_delivery_flags (deliveryflags_key INTEGER, shipment_status VARCHAR, ontime_flag VARCHAR, infull_flag VARCHAR, otif_flag VARCHAR,
    coldchain_required VARCHAR, tempmonitor_required VARCHAR, tempexcursion_flag VARCHAR, proofofdelivery_flag VARCHAR, exception_reason VARCHAR);
INSERT INTO inv.dim_delivery_flags
SELECT (SELECT COALESCE(max(deliveryflags_key), 0) FROM inv.dim_delivery_flags) + row_number() OVER (ORDER BY c.shipment_status, c.ontime_flag, c.infull_flag, c.otif_flag, c.coldchain_required, c.tempmonitor_required, c.tempexcursion_flag, c.proofofdelivery_flag, c.exception_reason), c.*
FROM (SELECT DISTINCT trim(shipment_status) AS shipment_status, trim(on_time_delivery_flag) AS ontime_flag, trim(in_full_delivery_flag) AS infull_flag, trim(otif_flag) AS otif_flag,
             trim(cold_chain_required_flag) AS coldchain_required, trim(temperature_monitoring_required_flag) AS tempmonitor_required,
             trim(temperature_excursion_flag) AS tempexcursion_flag, trim(proof_of_delivery_flag) AS proofofdelivery_flag, trim(delivery_exception_reason) AS exception_reason
      FROM raw.manufacturer_delivery d CROSS JOIN inv.etl_asof a WHERE d.actual_delivery_date <= a.as_of) c
WHERE NOT EXISTS (SELECT 1 FROM inv.dim_delivery_flags d WHERE d.shipment_status = c.shipment_status AND d.ontime_flag = c.ontime_flag AND d.infull_flag = c.infull_flag
      AND d.otif_flag = c.otif_flag AND d.coldchain_required = c.coldchain_required AND d.tempmonitor_required = c.tempmonitor_required
      AND d.tempexcursion_flag = c.tempexcursion_flag AND d.proofofdelivery_flag = c.proofofdelivery_flag AND d.exception_reason = c.exception_reason);

CREATE TABLE IF NOT EXISTS inv.dim_production_flags (prodflags_key INTEGER, batch_status VARCHAR, qualitytest_status VARCHAR, deviation_flag VARCHAR, deviation_category VARCHAR,
    delay_reason VARCHAR, mfg_priority VARCHAR, planningrun_type VARCHAR, demandsignal_source VARCHAR);
INSERT INTO inv.dim_production_flags
SELECT (SELECT COALESCE(max(prodflags_key), 0) FROM inv.dim_production_flags) + row_number() OVER (ORDER BY c.batch_status, c.qualitytest_status, c.deviation_flag, c.deviation_category, c.delay_reason, c.mfg_priority, c.planningrun_type, c.demandsignal_source), c.*
FROM (SELECT DISTINCT batch_status, qualitytest_status, deviation_flag, deviation_category, delay_reason, mfg_priority, planningrun_type, demandsignal_source FROM inv.v_mfg_masked) c
WHERE NOT EXISTS (SELECT 1 FROM inv.dim_production_flags d WHERE d.batch_status = c.batch_status AND d.qualitytest_status = c.qualitytest_status AND d.deviation_flag = c.deviation_flag
      AND d.deviation_category = c.deviation_category AND d.delay_reason = c.delay_reason AND d.mfg_priority = c.mfg_priority
      AND d.planningrun_type = c.planningrun_type AND d.demandsignal_source = c.demandsignal_source);
