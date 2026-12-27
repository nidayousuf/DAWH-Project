-- FactTelemetry: transaction fact, one row per sensor reading (insert only, incremental).
-- Dynamic range validation: each reading is checked against the allowed limits of the medicines at that place
-- and time (warehouse area: the medicines stored there that day; shipment: the medicines on the shipment).
-- When nothing is stored in the area, the sensor's own setting is used. Our flags are compared with the device's.
-- Rules (assumptions): shock above 2.5 G is a breach; Critical = temperature >= 3 C outside the range,
-- humidity >= 5 points above the limit, or shock >= 3.5 G; any other breach = Warning.
CREATE SEQUENCE IF NOT EXISTS trc.seq_telemetry START 1;
CREATE TABLE IF NOT EXISTS trc.fact_telemetry (
    telemetry_key BIGINT, date_key INTEGER, hour_key INTEGER, event_ts TIMESTAMP,
    device_key INTEGER, vehicle_key INTEGER, warehouse_key INTEGER, zone_key INTEGER, carrier_key INTEGER,
    med_key INTEGER, batch_key INTEGER, alert_key INTEGER,
    reading_id VARCHAR, shipment_id VARCHAR, sscc18 VARCHAR, area_type VARCHAR, event_seq INTEGER,
    temperature_c DOUBLE, humidity_pct DOUBLE, shock_g DOUBLE, battery_pct DOUBLE, signal_dbm INTEGER,
    latitude DOUBLE, longitude DOUBLE, latency_sec INTEGER,
    allowed_min_c DOUBLE, allowed_max_c DOUBLE, allowed_max_hum DOUBLE, limit_source VARCHAR,
    temp_deviation_c DOUBLE, excursion_flag VARCHAR, severity VARCHAR,
    source_breach VARCHAR, source_severity VARCHAR, flags_agree VARCHAR,
    packs_at_location BIGINT, value_at_location_usd DOUBLE);

-- Early-arriving facts (Phase 4 real-time feed): an IoT reading can stream in before its shipment file or the
-- warehouse snapshot of that day is loaded. It is then checked against the sensor's own setting and has no vehicle.
-- Once the shipment / snapshot is known, those readings are taken out here and loaded again below with the right
-- limits and keys (the aggregates are rebuilt from the earliest such reading through trc.etl_change).
CREATE OR REPLACE TEMP TABLE late_fix AS
SELECT f.reading_id FROM trc.fact_telemetry f JOIN trc.shipment_profile sp ON sp.shipment_id = f.shipment_id
WHERE f.area_type = 'In transit' AND (f.vehicle_key <= 0 OR f.limit_source <> 'Medicines on shipment')
UNION
SELECT f.reading_id FROM trc.fact_telemetry f
JOIN trc.v_iot r ON r.reading_id = f.reading_id
JOIN trc.area_day_stock a ON a.warehouse_id = r.warehouse_id AND a.area_type = r.area_type AND a.snapshot_date = CAST(r.event_ts AS DATE)
WHERE f.area_type <> 'In transit' AND f.limit_source = 'Sensor setting';
DELETE FROM trc.fact_telemetry WHERE reading_id IN (SELECT reading_id FROM late_fix);

CREATE OR REPLACE TEMP TABLE new_readings AS
SELECT r.* FROM trc.v_iot r
WHERE r.device_id IS NOT NULL AND r.temperature_c IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM trc.fact_telemetry f WHERE f.reading_id = r.reading_id)
QUALIFY row_number() OVER (PARTITION BY r.reading_id ORDER BY r.event_ts) = 1;   -- a reading streamed twice counts once

CREATE OR REPLACE TEMP TABLE checked AS
SELECT r.*,
       CAST(r.event_ts AS DATE) AS event_date,
       COALESCE(CASE WHEN r.area_type = 'In transit' THEN sp.min_c   ELSE a.min_c   END, r.sensor_min_c)   AS allowed_min_c,
       COALESCE(CASE WHEN r.area_type = 'In transit' THEN sp.max_c   ELSE a.max_c   END, r.sensor_max_c)   AS allowed_max_c,
       COALESCE(CASE WHEN r.area_type = 'In transit' THEN sp.max_hum ELSE a.max_hum END, r.sensor_max_hum) AS allowed_max_hum,
       CASE WHEN r.area_type = 'In transit' AND sp.shipment_id IS NOT NULL THEN 'Medicines on shipment'
            WHEN r.area_type <> 'In transit' AND a.warehouse_id IS NOT NULL THEN 'Medicines stored in area'
            ELSE 'Sensor setting' END AS limit_source,
       CASE WHEN r.area_type = 'In transit' THEN sp.packs ELSE a.packs END       AS packs_at_location,
       CASE WHEN r.area_type = 'In transit' THEN sp.value_usd ELSE a.value_usd END AS value_at_location_usd,
       sp.med_id AS ship_med_id, sp.batch_id AS ship_batch_id, sp.carrier_id AS ship_carrier_id,
       sp.transport_mode AS ship_mode, sp.warehouse_id AS ship_warehouse_id, sp.shipment_id AS known_shipment
FROM new_readings r
LEFT JOIN trc.shipment_profile sp ON sp.shipment_id = r.shipment_id
LEFT JOIN trc.area_day_stock a ON a.warehouse_id = r.warehouse_id AND a.area_type = r.area_type
                               AND a.snapshot_date = CAST(r.event_ts AS DATE);

CREATE OR REPLACE TEMP TABLE flagged AS
SELECT c.*,
       round(GREATEST(c.allowed_min_c - c.temperature_c, c.temperature_c - c.allowed_max_c, 0), 2) AS temp_deviation_c,
       CASE WHEN c.temperature_c < c.allowed_min_c OR c.temperature_c > c.allowed_max_c THEN 'Y' ELSE 'N' END AS temp_breach,
       CASE WHEN c.humidity_pct > c.allowed_max_hum THEN 'Y' ELSE 'N' END                                    AS humidity_breach,
       CASE WHEN c.shock_g > 2.5 THEN 'Y' ELSE 'N' END                                                        AS shock_breach
FROM checked c;

INSERT INTO trc.fact_telemetry
SELECT nextval('trc.seq_telemetry'),
       CAST(strftime(f.event_ts, '%Y%m%d') AS INTEGER), CAST(hour(f.event_ts) AS INTEGER), f.event_ts,
       COALESCE(dv.device_key, -1),
       CASE WHEN f.area_type <> 'In transit' THEN 0 ELSE COALESCE(v.vehicle_key, -1) END,
       COALESCE(w.warehouse_key, w1.warehouse_key, CASE WHEN f.area_type = 'In transit' THEN 0 ELSE -1 END),
       COALESCE(z.zone_key, 0),
       CASE WHEN f.area_type <> 'In transit' THEN 0 ELSE COALESCE(cr.carrier_key, cr1.carrier_key, -1) END,
       CASE WHEN f.area_type <> 'In transit' THEN 0 ELSE COALESCE(m.med_key, m1.med_key, -1) END,
       CASE WHEN f.area_type <> 'In transit' THEN 0 ELSE COALESCE(b.batch_key, -1) END,
       al.alert_key,
       f.reading_id, f.shipment_id, f.sscc18, f.area_type, f.event_seq,
       f.temperature_c, f.humidity_pct, f.shock_g, f.battery_pct, f.signal_dbm, f.latitude, f.longitude, f.latency_sec,
       f.allowed_min_c, f.allowed_max_c, f.allowed_max_hum, f.limit_source,
       f.temp_deviation_c, sev.excursion_flag, sev.severity,
       f.source_breach, f.source_severity,
       CASE WHEN sev.excursion_flag = f.source_breach THEN 'Y' ELSE 'N' END,
       f.packs_at_location, f.value_at_location_usd
FROM flagged f
CROSS JOIN LATERAL (
    SELECT CASE WHEN f.temp_breach = 'Y' OR f.humidity_breach = 'Y' OR f.shock_breach = 'Y' THEN 'Y' ELSE 'N' END AS excursion_flag,
           CASE WHEN f.temp_deviation_c >= 3 OR f.humidity_pct - f.allowed_max_hum >= 5 OR f.shock_g >= 3.5 THEN 'Critical'
                WHEN f.temp_breach = 'Y' OR f.humidity_breach = 'Y' OR f.shock_breach = 'Y' THEN 'Warning'
                ELSE 'Normal' END AS severity) sev
LEFT JOIN trc.dim_device dv ON dv.device_id = f.device_id
LEFT JOIN trc.dim_vehicle v ON v.carrier_id = f.ship_carrier_id AND v.transport_mode = f.ship_mode
LEFT JOIN inv.dim_warehouse w ON w.warehouse_id = COALESCE(f.warehouse_id, f.ship_warehouse_id)
                             AND f.event_date BETWEEN w.eff_start_date AND w.eff_end_date
LEFT JOIN (SELECT * FROM inv.dim_warehouse WHERE is_current = 'Y') w1 ON w1.warehouse_id = COALESCE(f.warehouse_id, f.ship_warehouse_id)
LEFT JOIN inv.dim_storage_zone z ON z.zone_id = f.zone_id AND f.event_date BETWEEN z.eff_start_date AND z.eff_end_date
LEFT JOIN inv.dim_carrier cr ON cr.carrier_id = f.ship_carrier_id AND f.event_date BETWEEN cr.eff_start_date AND cr.eff_end_date
LEFT JOIN (SELECT * FROM inv.dim_carrier WHERE is_current = 'Y') cr1 ON cr1.carrier_id = f.ship_carrier_id
LEFT JOIN inv.dim_medicine m ON m.med_id = f.ship_med_id AND f.event_date BETWEEN m.eff_start_date AND m.eff_end_date
LEFT JOIN (SELECT * FROM inv.dim_medicine QUALIFY row_number() OVER (PARTITION BY med_id ORDER BY eff_start_date) = 1) m1
       ON m1.med_id = f.ship_med_id
LEFT JOIN inv.dim_batch b ON b.batch_id = f.ship_batch_id
LEFT JOIN trc.dim_alert al ON al.temp_breach = f.temp_breach AND al.humidity_breach = f.humidity_breach
      AND al.shock_breach = f.shock_breach AND al.door_open = f.door_open AND al.severity = sev.severity
      AND al.reading_quality = f.reading_quality AND al.late_arrival = f.late_arrival
ORDER BY f.event_ts, f.reading_id;

-- where the aggregates must be rebuilt from (3 hours earlier, so the reading before the new ones gets its new interval)
DELETE FROM trc.etl_change;
INSERT INTO trc.etl_change
SELECT date_trunc('hour', min(event_ts)) - INTERVAL 3 HOUR, count(*), now() FROM new_readings;
