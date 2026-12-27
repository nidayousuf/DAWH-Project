-- AggThermalDaily: one row per monitored location per day, for the heatmaps.
-- A location is a warehouse area (warehouse x Ambient / Cold) or an in-transit vehicle type.
-- MKT = Mean Kinetic Temperature (the single temperature that has the same ageing effect on a medicine as the
-- temperatures it really saw; activation energy 83.144 kJ/mol, so dH/R = 10,000 K).
-- time_in_range_pct = share of the monitored minutes inside the allowed range.
-- Incremental: the days from trc.etl_change.from_ts onward are deleted and rebuilt.
CREATE TABLE IF NOT EXISTS trc.agg_thermal_daily (
    date_key INTEGER, location_type VARCHAR, location_name VARCHAR, warehouse_key INTEGER, vehicle_key INTEGER, area_type VARCHAR,
    devices INTEGER, readings INTEGER, avg_temp_c DOUBLE, min_temp_c DOUBLE, max_temp_c DOUBLE, mkt_c DOUBLE,
    avg_humidity_pct DOUBLE, max_humidity_pct DOUBLE, max_shock_g DOUBLE,
    excursion_readings INTEGER, critical_readings INTEGER, exposure_minutes DOUBLE, excursion_minutes DOUBLE,
    time_in_range_pct DOUBLE, max_deviation_c DOUBLE, packs_at_risk BIGINT, value_at_risk_usd DOUBLE);

DELETE FROM trc.agg_thermal_daily
WHERE date_key >= (SELECT CAST(strftime(from_ts, '%Y%m%d') AS INTEGER) FROM trc.etl_change);

INSERT INTO trc.agg_thermal_daily
WITH r AS (
    SELECT f.*,
           COALESCE(LEAST(date_diff('minute', f.event_ts, lead(f.event_ts) OVER (PARTITION BY f.device_key ORDER BY f.event_ts, f.reading_id)),
                          CASE WHEN f.area_type = 'In transit' THEN 60 ELSE 180 END),
                    CASE WHEN f.area_type = 'In transit' THEN 60 ELSE 180 END) AS interval_min
    FROM trc.fact_telemetry f
    WHERE f.event_ts >= (SELECT CAST(CAST(from_ts AS DATE) AS TIMESTAMP) - INTERVAL 6 HOUR FROM trc.etl_change)),
loc AS (
    SELECT r.*,
           CASE WHEN r.area_type = 'In transit' THEN 'In transit' ELSE 'Warehouse area' END AS location_type,
           CASE WHEN r.area_type = 'In transit' THEN 0 ELSE r.warehouse_key END            AS loc_warehouse,
           CASE WHEN r.area_type = 'In transit' THEN r.vehicle_key ELSE 0 END              AS loc_vehicle
    FROM r WHERE r.event_ts >= (SELECT CAST(CAST(from_ts AS DATE) AS TIMESTAMP) FROM trc.etl_change))
SELECT l.date_key, l.location_type,
       CASE WHEN l.location_type = 'In transit' THEN COALESCE(any_value(v.vehicle_class) || ' - ' || any_value(v.carrier_name), 'Unknown vehicle')
            ELSE COALESCE(any_value(w.warehouse_id), 'Unknown') || ' ' || l.area_type END,
       l.loc_warehouse, l.loc_vehicle, l.area_type,
       count(DISTINCT l.device_key), count(*),
       round(avg(l.temperature_c), 2), min(l.temperature_c), max(l.temperature_c),
       round(10000.0 / -ln(avg(exp(-10000.0 / (l.temperature_c + 273.15)))) - 273.15, 2),
       round(avg(l.humidity_pct), 2), max(l.humidity_pct), max(l.shock_g),
       count(*) FILTER (WHERE l.excursion_flag = 'Y'), count(*) FILTER (WHERE l.severity = 'Critical'),
       sum(l.interval_min), COALESCE(sum(l.interval_min) FILTER (WHERE l.excursion_flag = 'Y'), 0),
       round(100.0 * (1 - COALESCE(sum(l.interval_min) FILTER (WHERE l.excursion_flag = 'Y'), 0) / sum(l.interval_min)), 2),
       max(l.temp_deviation_c),
       COALESCE(max(l.packs_at_location) FILTER (WHERE l.excursion_flag = 'Y'), 0),
       COALESCE(max(l.value_at_location_usd) FILTER (WHERE l.excursion_flag = 'Y'), 0)
FROM loc l
LEFT JOIN inv.dim_warehouse w ON w.warehouse_key = l.loc_warehouse
LEFT JOIN trc.dim_vehicle v ON v.vehicle_key = l.loc_vehicle
GROUP BY l.date_key, l.location_type, l.loc_warehouse, l.loc_vehicle, l.area_type;
