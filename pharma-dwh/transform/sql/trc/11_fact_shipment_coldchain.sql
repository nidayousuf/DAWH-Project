-- FactShipmentColdChain: one row per delivered shipment line (rebuilt on every run; keys follow dispatch order,
-- so earlier lines keep their key). Combines the delivery (OTIF, freight cost) with what the shipment's IoT logger
-- recorded on the way (excursions, Mean Kinetic Temperature, shocks).
-- Same as-of rule as Phase 2: a line appears once its delivery date is on or before the as-of date.
-- compliance_gap = 'Y' when the logger recorded a temperature / humidity excursion but the carrier reported none.
-- Shocks are kept apart: they are a handling (damage) risk, not a cold-chain excursion.
CREATE OR REPLACE TEMP TABLE ship_iot AS
SELECT f.shipment_id,
       count(*)                                                        AS iot_readings,
       count(*) FILTER (WHERE f.excursion_flag = 'Y')                  AS excursion_readings,
       count(*) FILTER (WHERE a.temp_breach = 'Y')                     AS temp_breach_readings,
       count(*) FILTER (WHERE a.humidity_breach = 'Y')                 AS humidity_breach_readings,
       count(*) FILTER (WHERE a.shock_breach = 'Y')                    AS shock_breach_readings,
       count(*) FILTER (WHERE a.door_open = 'Y')                       AS door_open_readings,
       min(f.temperature_c) AS min_temp_c, max(f.temperature_c) AS max_temp_c, round(avg(f.temperature_c), 2) AS avg_temp_c,
       round(10000.0 / -ln(avg(exp(-10000.0 / (f.temperature_c + 273.15)))) - 273.15, 2) AS mkt_c,
       max(f.shock_g) AS max_shock_g, max(f.temp_deviation_c) AS max_deviation_c,
       arg_max(f.device_key, f.event_ts) AS device_key
FROM trc.fact_telemetry f JOIN trc.dim_alert a USING (alert_key)
WHERE f.shipment_id IS NOT NULL
GROUP BY f.shipment_id;

CREATE OR REPLACE TABLE trc.fact_shipment_coldchain AS
SELECT row_number() OVER (ORDER BY d.dispatch_date, d.shipment_id, d.shipment_line_number) AS shipline_key,
       CAST(strftime(d.dispatch_date, '%Y%m%d') AS INTEGER)          AS dispatch_datekey,
       CAST(strftime(d.promised_delivery_date, '%Y%m%d') AS INTEGER) AS promised_datekey,
       CAST(strftime(d.actual_delivery_date, '%Y%m%d') AS INTEGER)   AS delivered_datekey,
       COALESCE(m.med_key, m1.med_key, -1)        AS med_key,
       COALESCE(b.batch_key, -1)                  AS batch_key,
       COALESCE(p.plant_key, -1)                  AS plant_key,
       COALESCE(w.warehouse_key, w1.warehouse_key, -1) AS warehouse_key,
       COALESCE(c.carrier_key, c1.carrier_key, -1) AS carrier_key,
       COALESCE(v.vehicle_key, -1)                AS vehicle_key,
       COALESCE(i.device_key, 0)                  AS device_key,
       d.shipment_id, CAST(d.shipment_line_number AS INTEGER) AS shipment_lineno, d.sscc18, d.seal_number AS seal_no,
       trim(d.shipment_status) AS shipment_status, trim(d.delivery_exception_reason) AS exception_reason,
       trim(d.cold_chain_required_flag) AS coldchain_required, trim(d.temperature_monitoring_required_flag) AS tempmonitor_required,
       CAST(d.shipped_quantity_packs AS INTEGER)  AS qty_shipped,
       CAST(d.received_quantity_packs AS INTEGER) AS qty_received,
       CAST(d.damaged_quantity_packs AS INTEGER)  AS qty_damaged,
       CAST(d.short_quantity_packs AS INTEGER)    AS qty_short,
       CAST(d.distance_miles AS INTEGER)          AS distance_miles,
       CAST(d.transit_hours AS INTEGER)           AS transit_hours,
       CAST(date_diff('day', d.promised_delivery_date, d.actual_delivery_date) AS INTEGER) AS delay_days,
       CASE WHEN trim(d.on_time_delivery_flag) = 'Y' THEN 1 ELSE 0 END AS is_ontime,
       CASE WHEN trim(d.in_full_delivery_flag) = 'Y' THEN 1 ELSE 0 END AS is_infull,
       CASE WHEN trim(d.otif_flag) = 'Y' THEN 1 ELSE 0 END             AS is_otif,
       CAST(d.freight_cost_usd AS DECIMAL(12,2))                      AS freight_cost_usd,
       CAST(d.freight_cost_per_pack_usd AS DECIMAL(10,4))             AS freight_perpack_usd,
       CAST(round(d.freight_cost_usd / NULLIF(d.distance_miles, 0), 4) AS DECIMAL(10,4)) AS freight_permile_usd,
       trim(d.temperature_excursion_flag)                             AS carrier_reported_excursion,
       COALESCE(i.iot_readings, 0)             AS iot_readings,
       COALESCE(i.excursion_readings, 0)       AS excursion_readings,
       COALESCE(i.temp_breach_readings, 0)     AS temp_breach_readings,
       COALESCE(i.humidity_breach_readings, 0) AS humidity_breach_readings,
       COALESCE(i.shock_breach_readings, 0)    AS shock_breach_readings,
       COALESCE(i.door_open_readings, 0)       AS door_open_readings,
       i.min_temp_c, i.max_temp_c, i.avg_temp_c, i.mkt_c, i.max_shock_g, i.max_deviation_c,
       CASE WHEN i.shipment_id IS NULL THEN 'No logger data'
            WHEN i.temp_breach_readings + i.humidity_breach_readings > 0 THEN 'Temperature excursion'
            WHEN i.shock_breach_readings > 0 THEN 'Shock only (handling)'
            ELSE 'Within limits' END AS coldchain_status,
       CASE WHEN COALESCE(i.temp_breach_readings + i.humidity_breach_readings, 0) > 0
             AND trim(d.temperature_excursion_flag) <> 'Y' THEN 'Y' ELSE 'N' END AS compliance_gap
FROM raw.manufacturer_delivery d CROSS JOIN inv.etl_asof a
LEFT JOIN ship_iot i ON i.shipment_id = d.shipment_id
LEFT JOIN inv.dim_medicine m ON m.med_id = upper(trim(d.medicine_id)) AND d.dispatch_date BETWEEN m.eff_start_date AND m.eff_end_date
LEFT JOIN (SELECT * FROM inv.dim_medicine QUALIFY row_number() OVER (PARTITION BY med_id ORDER BY eff_start_date) = 1) m1
       ON m1.med_id = upper(trim(d.medicine_id))
LEFT JOIN inv.dim_batch b ON b.batch_id = upper(trim(d.production_batch_id))
LEFT JOIN inv.dim_plant p ON p.plant_id = upper(trim(d.origin_plant_id))
LEFT JOIN inv.dim_warehouse w ON w.warehouse_id = upper(trim(d.destination_warehouse_id)) AND d.dispatch_date BETWEEN w.eff_start_date AND w.eff_end_date
LEFT JOIN (SELECT * FROM inv.dim_warehouse WHERE is_current = 'Y') w1 ON w1.warehouse_id = upper(trim(d.destination_warehouse_id))
LEFT JOIN inv.dim_carrier c ON c.carrier_id = upper(trim(d.carrier_id)) AND d.dispatch_date BETWEEN c.eff_start_date AND c.eff_end_date
LEFT JOIN (SELECT * FROM inv.dim_carrier WHERE is_current = 'Y') c1 ON c1.carrier_id = upper(trim(d.carrier_id))
LEFT JOIN trc.dim_vehicle v ON v.carrier_id = upper(trim(d.carrier_id)) AND v.transport_mode = trim(d.transport_mode)
WHERE d.actual_delivery_date <= a.as_of;
