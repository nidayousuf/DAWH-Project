-- inv.dim_medicine: conformed with Phase 1. Same Med.Key values and the same attributes as sdi.dim_medicine,
-- plus the six inventory attributes. Phase 1's table is only read, never changed.
-- Rebuilt on every run (the keys come from sdi.dim_medicine, so they are stable).
-- Policy values are taken from the master row that was valid when each version started.
CREATE OR REPLACE TABLE inv.dim_medicine AS
WITH pol AS (
    SELECT upper(trim(medicine_id))                 AS med_id,
           CAST(effective_from_date AS DATE)        AS eff_from,
           CAST(safety_stock_days AS INTEGER)       AS safety_stockdays,
           CAST(reorder_review_cycle_days AS INTEGER) AS reorder_cycledays,
           CAST(manufacturing_lead_time_days AS INTEGER) AS mfg_leadtimedays,
           CAST(minimum_remaining_shelf_life_days AS INTEGER) AS min_remshelflifedays,
           CAST(standard_batch_size_packs AS INTEGER) AS std_batchpacks,
           CAST(unit_manufacturing_cost_usd AS DECIMAL(10,4)) AS unit_mfgcost_usd
    FROM raw.master_data)
SELECT m.*, p.safety_stockdays, p.reorder_cycledays, p.mfg_leadtimedays, p.min_remshelflifedays,
       p.std_batchpacks, p.unit_mfgcost_usd
FROM sdi.dim_medicine m
ASOF LEFT JOIN pol p ON m.med_id = p.med_id AND m.eff_start_date >= p.eff_from;
