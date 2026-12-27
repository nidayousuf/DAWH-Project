-- FactExcursionEvent: one row per excursion (rebuilt on every run). An excursion is a run of back-to-back readings
-- of the same device that are all outside the allowed limits. This is the table behind excursion alerting:
-- severity, how long it lasted, how far outside the range it went, and the stock value exposed.
-- alert_status = 'Open' while the device's newest reading is still part of the excursion.
CREATE OR REPLACE TABLE trc.fact_excursion_event AS
WITH r AS (
    SELECT f.*, a.temp_breach, a.humidity_breach, a.shock_breach,
           COALESCE(LEAST(date_diff('minute', f.event_ts, lead(f.event_ts) OVER w),
                          CASE WHEN f.area_type = 'In transit' THEN 60 ELSE 180 END),
                    CASE WHEN f.area_type = 'In transit' THEN 60 ELSE 180 END) AS interval_min,
           row_number() OVER w AS rn,
           row_number() OVER (PARTITION BY f.device_key, f.excursion_flag ORDER BY f.event_ts, f.reading_id) AS rk,
           max(f.event_ts) OVER (PARTITION BY f.device_key) AS device_last_ts
    FROM trc.fact_telemetry f JOIN trc.dim_alert a USING (alert_key)
    WINDOW w AS (PARTITION BY f.device_key ORDER BY f.event_ts, f.reading_id)),
e AS (
    SELECT device_key, rn - rk AS grp,
           min(event_ts) AS start_ts, max(event_ts) AS last_ts, any_value(device_last_ts) AS device_last_ts,
           count(*) AS readings, sum(interval_min) AS duration_minutes,
           arg_min(vehicle_key, event_ts) AS vehicle_key, arg_min(warehouse_key, event_ts) AS warehouse_key,
           arg_min(zone_key, event_ts) AS zone_key, arg_min(carrier_key, event_ts) AS carrier_key,
           arg_min(med_key, event_ts) AS med_key, arg_min(batch_key, event_ts) AS batch_key,
           arg_min(shipment_id, event_ts) AS shipment_id, arg_min(area_type, event_ts) AS area_type,
           max(temperature_c) AS max_temp_c, min(temperature_c) AS min_temp_c,
           arg_min(allowed_min_c, event_ts) AS allowed_min_c, arg_min(allowed_max_c, event_ts) AS allowed_max_c,
           max(temp_deviation_c) AS max_deviation_c, round(sum(interval_min * temp_deviation_c), 2) AS degree_minutes,
           max(humidity_pct) AS max_humidity_pct, max(shock_g) AS max_shock_g,
           bool_or(temp_breach = 'Y') AS any_temp, bool_or(humidity_breach = 'Y') AS any_hum, bool_or(shock_breach = 'Y') AS any_shock,
           bool_or(severity = 'Critical') AS any_critical,
           max(packs_at_location) AS packs_at_risk, max(value_at_location_usd) AS value_at_risk_usd
    FROM r WHERE excursion_flag = 'Y'
    GROUP BY device_key, rn - rk)
SELECT row_number() OVER (ORDER BY start_ts, device_key)          AS event_key,
       CAST(strftime(start_ts, '%Y%m%d') AS INTEGER)              AS start_datekey,
       CAST(hour(start_ts) AS INTEGER)                            AS start_hourkey,
       device_key, vehicle_key, warehouse_key, zone_key, carrier_key, med_key, batch_key,
       shipment_id, area_type, start_ts, last_ts AS end_ts, readings, duration_minutes,
       max_temp_c, min_temp_c, allowed_min_c, allowed_max_c, max_deviation_c, degree_minutes, max_humidity_pct, max_shock_g,
       CASE WHEN any_temp AND max_temp_c > allowed_max_c THEN 'Too warm'
            WHEN any_temp THEN 'Too cold'
            WHEN any_hum THEN 'Too humid' ELSE 'Shock / impact' END AS excursion_type,
       concat_ws(' + ', CASE WHEN any_temp THEN 'Temperature' END, CASE WHEN any_hum THEN 'Humidity' END,
                        CASE WHEN any_shock THEN 'Shock' END)       AS breach_type,
       CASE WHEN any_critical THEN 'Critical' ELSE 'Warning' END    AS severity,
       COALESCE(packs_at_risk, 0) AS packs_at_risk, COALESCE(value_at_risk_usd, 0) AS value_at_risk_usd,
       CASE WHEN last_ts = device_last_ts THEN 'Open' ELSE 'Closed' END AS alert_status
FROM e;
