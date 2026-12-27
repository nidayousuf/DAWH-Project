-- Setup for the Traceability & Cold Chain Performance (TRC) mart, Phase 3.
-- Conformed dimensions are reused, never copied: sdi.dim_date, inv.dim_medicine, inv.dim_warehouse,
-- inv.dim_storage_zone, inv.dim_carrier, inv.dim_batch, inv.dim_plant. The as-of date is Phase 2's inv.etl_asof.
CREATE SCHEMA IF NOT EXISTS trc;
CREATE TABLE IF NOT EXISTS trc.etl_change (from_ts TIMESTAMP, new_rows BIGINT, set_at TIMESTAMP);

-- Allowed limits of each medicine (newest master version). These are the "medicine allowed limits" used by the
-- dynamic range validation.
CREATE OR REPLACE VIEW trc.v_med_limits AS
SELECT upper(trim(medicine_id))                 AS med_id,
       CAST(storage_min_temp_c AS DOUBLE)       AS min_c,
       CAST(storage_max_temp_c AS DOUBLE)       AS max_c,
       CAST(max_humidity_pct AS DOUBLE)         AS max_hum,
       CAST(unit_manufacturing_cost_usd AS DOUBLE) AS unit_cost,
       trim(cold_chain_flag)                    AS cold_chain_flag
FROM raw.master_data
QUALIFY row_number() OVER (PARTITION BY upper(trim(medicine_id)) ORDER BY effective_from_date DESC, load_batch_id DESC) = 1;

-- Sensor readings, cleaned: ids trimmed and upper-cased, the monitored area of a warehouse sensor worked out.
-- Assumption: every warehouse has an Ambient area (sensors ...-AMB-01/02) and a Cold room (sensors ...-COLD-01/02);
-- a storage zone is watched by the sensors of its own warehouse and storage condition.
CREATE OR REPLACE VIEW trc.v_iot AS
SELECT trim(sensor_reading_id)                              AS reading_id,
       upper(trim(device_id))                               AS device_id,
       trim(device_type)                                    AS device_type,
       trim(asset_type)                                     AS asset_type,
       NULLIF(trim(shipment_id), '')                        AS shipment_id,
       NULLIF(trim(sscc18), '')                             AS sscc18,
       NULLIF(upper(trim(warehouse_id)), '')                AS warehouse_id,
       NULLIF(upper(trim(storage_zone_id)), '')             AS zone_id,
       CASE WHEN trim(asset_type) = 'Shipment' THEN 'In transit'
            WHEN upper(storage_zone_id) LIKE '%COLD%' THEN 'Cold' ELSE 'Ambient' END AS area_type,
       event_timestamp_utc                                  AS event_ts,
       CAST(event_sequence_number AS INTEGER)               AS event_seq,
       CAST(temperature_c AS DOUBLE)                        AS temperature_c,
       CAST(relative_humidity_pct AS DOUBLE)                AS humidity_pct,
       CAST(latitude AS DOUBLE)                             AS latitude,
       CAST(longitude AS DOUBLE)                            AS longitude,
       COALESCE(trim(door_open_flag), 'N')                  AS door_open,
       CAST(shock_g AS DOUBLE)                              AS shock_g,
       CAST(battery_level_pct AS DOUBLE)                    AS battery_pct,
       CAST(signal_strength_dbm AS INTEGER)                 AS signal_dbm,
       CAST(storage_min_temp_c AS DOUBLE)                   AS sensor_min_c,
       CAST(storage_max_temp_c AS DOUBLE)                   AS sensor_max_c,
       CAST(max_humidity_pct AS DOUBLE)                     AS sensor_max_hum,
       COALESCE(trim(temperature_breach_flag), 'N')         AS source_temp_breach,
       COALESCE(trim(threshold_breach_flag), 'N')           AS source_breach,
       COALESCE(trim(alert_severity), 'Normal')             AS source_severity,
       COALESCE(trim(reading_quality), 'Valid')             AS reading_quality,
       COALESCE(trim(late_arrival_flag), 'N')               AS late_arrival,
       CAST(data_latency_seconds AS INTEGER)                AS latency_sec,
       trim(source_stream)                                  AS source_stream
FROM raw.iot_readings;

-- Stock held in each monitored warehouse area per day, and the tightest limits of the medicines stored there.
-- A zone sensor reading is checked against these limits (dynamic: they change with what is stored that day).
CREATE OR REPLACE TABLE trc.area_day_stock AS
SELECT upper(trim(w.warehouse_id))                                         AS warehouse_id,
       CASE WHEN upper(w.storage_zone_id) LIKE '%COLD%' THEN 'Cold' ELSE 'Ambient' END AS area_type,
       w.snapshot_date,
       max(l.min_c)                                                        AS min_c,
       min(l.max_c)                                                        AS max_c,
       min(l.max_hum)                                                      AS max_hum,
       CAST(sum(w.closing_quantity_packs) AS BIGINT)                       AS packs,
       round(sum(w.closing_quantity_packs * l.unit_cost), 2)               AS value_usd,
       count(DISTINCT upper(trim(w.medicine_id)))                          AS medicines
FROM raw.warehouse_snapshot w
JOIN trc.v_med_limits l ON l.med_id = upper(trim(w.medicine_id))
WHERE w.closing_quantity_packs > 0
GROUP BY 1, 2, 3;

-- One row per shipment: the medicines on it (tightest limits), its primary medicine and batch (line 1),
-- carrier, mode and the value carried. A shipment sensor reading is checked against these limits.
CREATE OR REPLACE TABLE trc.shipment_profile AS
SELECT d.shipment_id,
       max(l.min_c)                                                      AS min_c,
       min(l.max_c)                                                      AS max_c,
       min(l.max_hum)                                                    AS max_hum,
       arg_min(upper(trim(d.medicine_id)), d.shipment_line_number)       AS med_id,
       arg_min(upper(trim(d.production_batch_id)), d.shipment_line_number) AS batch_id,
       arg_min(upper(trim(d.carrier_id)), d.shipment_line_number)        AS carrier_id,
       arg_min(trim(d.transport_mode), d.shipment_line_number)           AS transport_mode,
       arg_min(upper(trim(d.destination_warehouse_id)), d.shipment_line_number) AS warehouse_id,
       min(d.dispatch_date)                                              AS dispatch_date,
       CAST(sum(d.shipped_quantity_packs) AS BIGINT)                     AS packs,
       round(sum(d.shipped_quantity_packs * l.unit_cost), 2)             AS value_usd,
       count(*)                                                          AS lines
FROM raw.manufacturer_delivery d
JOIN trc.v_med_limits l ON l.med_id = upper(trim(d.medicine_id))
GROUP BY d.shipment_id;
