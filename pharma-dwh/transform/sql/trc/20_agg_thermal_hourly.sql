-- AggThermalHourly: the hourly thermal exposure table (one row per device per hour that has readings).
-- Each reading stands for the minutes until the device's next reading (at most 180 min for warehouse sensors,
-- which report every 3 hours, and 60 min for shipment loggers, which report hourly).
-- excursion_minutes = minutes outside the allowed range; degree_minutes = degrees outside x minutes (how severe).
-- Incremental: only the hours from trc.etl_change.from_ts onward are deleted and rebuilt.
CREATE TABLE IF NOT EXISTS trc.agg_thermal_hourly (
    hour_ts TIMESTAMP, date_key INTEGER, hour_key INTEGER, device_key INTEGER, vehicle_key INTEGER,
    warehouse_key INTEGER, zone_key INTEGER, area_type VARCHAR,
    readings INTEGER, avg_temp_c DOUBLE, min_temp_c DOUBLE, max_temp_c DOUBLE,
    avg_humidity_pct DOUBLE, max_humidity_pct DOUBLE, max_shock_g DOUBLE,
    excursion_readings INTEGER, critical_readings INTEGER,
    exposure_minutes DOUBLE, excursion_minutes DOUBLE, degree_minutes DOUBLE, max_deviation_c DOUBLE);

DELETE FROM trc.agg_thermal_hourly WHERE hour_ts >= (SELECT from_ts FROM trc.etl_change);

INSERT INTO trc.agg_thermal_hourly
WITH r AS (
    SELECT f.*,
           COALESCE(LEAST(date_diff('minute', f.event_ts, lead(f.event_ts) OVER (PARTITION BY f.device_key ORDER BY f.event_ts, f.reading_id)),
                          CASE WHEN f.area_type = 'In transit' THEN 60 ELSE 180 END),
                    CASE WHEN f.area_type = 'In transit' THEN 60 ELSE 180 END) AS interval_min
    FROM trc.fact_telemetry f
    WHERE f.event_ts >= (SELECT from_ts - INTERVAL 6 HOUR FROM trc.etl_change))
SELECT date_trunc('hour', event_ts)                                  AS hour_ts,
       CAST(strftime(date_trunc('hour', event_ts), '%Y%m%d') AS INTEGER) AS date_key,
       CAST(hour(event_ts) AS INTEGER)                               AS hour_key,
       device_key, any_value(vehicle_key), any_value(warehouse_key), any_value(zone_key), any_value(area_type),
       count(*), round(avg(temperature_c), 2), min(temperature_c), max(temperature_c),
       round(avg(humidity_pct), 2), max(humidity_pct), max(shock_g),
       count(*) FILTER (WHERE excursion_flag = 'Y'), count(*) FILTER (WHERE severity = 'Critical'),
       sum(interval_min),
       COALESCE(sum(interval_min) FILTER (WHERE excursion_flag = 'Y'), 0),
       round(sum(interval_min * temp_deviation_c), 2),
       max(temp_deviation_c)
FROM r
WHERE event_ts >= (SELECT from_ts FROM trc.etl_change)
GROUP BY 1, 2, 3, device_key;
