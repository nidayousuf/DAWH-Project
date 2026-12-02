-- Setup for the Inventory, Expiry & Replenishment (INV) mart.
-- as-of rule: nothing dated after inv.etl_asof.as_of is shown in the mart. run_inv.py sets the as-of date
-- (default: the newest warehouse snapshot date in staging). The views below apply the rule to the source rows.
CREATE SCHEMA IF NOT EXISTS inv;
CREATE TABLE IF NOT EXISTS inv.etl_asof (as_of DATE, set_at TIMESTAMP);

-- Manufacturing orders as known on the as-of date. A milestone that has not been reached yet is NULL
-- and the results that depend on it are hidden; status flags show 'Pending'.
CREATE OR REPLACE VIEW inv.v_mfg_masked AS
SELECT m.manufacturing_order_id                                   AS mfg_orderid,
       upper(trim(m.production_batch_id))                         AS batch_id,
       upper(trim(m.medicine_id))                                 AS med_id,
       upper(trim(m.plant_id))                                    AS plant_id,
       m.order_date, m.planned_start_date, m.planned_completion_date,
       CASE WHEN m.actual_start_date      <= a.as_of THEN m.actual_start_date      END AS actual_start_date,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.actual_completion_date END AS actual_completion_date,
       CASE WHEN m.quality_sample_date    <= a.as_of THEN m.quality_sample_date    END AS quality_sample_date,
       CASE WHEN m.batch_release_date     <= a.as_of THEN m.batch_release_date     END AS batch_release_date,
       m.planned_quantity_packs                                   AS qty_planned,
       -- known when production is completed
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.actual_quantity_packs   END AS qty_produced,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.rejected_quantity_packs END AS qty_rejected,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.setup_hours             END AS setup_hours,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.run_hours               END AS run_hours,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.downtime_hours          END AS downtime_hours,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.delay_days              END AS delay_days,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.labor_cost_usd          END AS labor_cost_usd,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.material_cost_usd       END AS material_cost_usd,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.overhead_cost_usd       END AS overhead_cost_usd,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.total_manufacturing_cost_usd END AS total_cost_usd,
       CASE WHEN m.actual_completion_date <= a.as_of THEN m.expiry_date             END AS expiry_date,
       -- known at batch release
       CASE WHEN m.batch_release_date <= a.as_of THEN m.released_quantity_packs     END AS qty_released,
       CASE WHEN m.batch_release_date <= a.as_of THEN m.yield_pct                   END AS yield_pct,
       CASE WHEN m.batch_release_date <= a.as_of THEN m.cost_per_released_pack_usd  END AS cost_perpack_usd,
       m.manufacturing_lead_time_days                             AS planned_leaddays,
       CASE WHEN m.batch_release_date <= a.as_of THEN date_diff('day', m.order_date, m.batch_release_date) END AS ordertorelease_days,
       -- flags
       CASE WHEN m.batch_release_date     <= a.as_of THEN trim(m.batch_status)        ELSE 'Pending' END AS batch_status,
       CASE WHEN m.batch_release_date     <= a.as_of THEN trim(m.quality_test_status) ELSE 'Pending' END AS qualitytest_status,
       CASE WHEN m.actual_completion_date <= a.as_of THEN trim(m.deviation_flag)      ELSE 'Pending' END AS deviation_flag,
       CASE WHEN m.actual_completion_date <= a.as_of THEN trim(m.deviation_category)  ELSE 'Pending' END AS deviation_category,
       CASE WHEN m.actual_completion_date <= a.as_of THEN trim(m.delay_reason)        ELSE 'Pending' END AS delay_reason,
       trim(m.manufacturing_priority)                             AS mfg_priority,
       trim(m.planning_run_type)                                  AS planningrun_type,
       trim(m.demand_signal_source)                               AS demandsignal_source
FROM raw.manufacturing m CROSS JOIN inv.etl_asof a
WHERE m.order_date <= a.as_of;

-- Delivery lines as known on the as-of date: dispatched lines only. delivered_seen is NULL while the line is
-- still in transit (its real delivery date is later than the as-of date and is not known yet).
CREATE OR REPLACE VIEW inv.v_delivery_seen AS
SELECT d.*, upper(trim(d.destination_warehouse_id)) AS wh_id, upper(trim(d.medicine_id)) AS med_id,
       CASE WHEN d.actual_delivery_date <= a.as_of THEN d.actual_delivery_date END AS delivered_seen
FROM raw.manufacturer_delivery d CROSS JOIN inv.etl_asof a
WHERE d.dispatch_date <= a.as_of;
