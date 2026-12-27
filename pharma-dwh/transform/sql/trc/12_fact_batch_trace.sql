-- FactBatchTrace: accumulating snapshot, one row per warehouse lot (a batch received into a warehouse), rebuilt on
-- every run. It traces the batch end to end: plant -> carrier / vehicle -> warehouse -> storage zone, and says whether
-- its cold chain stayed intact: excursions recorded by the shipment logger in transit, and excursions recorded by the
-- sensors of its warehouse area while the lot was stored there (from the first to the last day it was seen).
-- Excursion budget (assumption): a lot may spend up to 24 hours in total outside its range (each warehouse reading
-- stands for 3 hours, each shipment reading for 1 hour). More than that, or a critical excursion in transit,
-- needs a quality review before the stock is sold. Shocks in transit are shown separately (handling risk).
-- Same as-of rule as Phase 2: only snapshots on or before the as-of date are used.
CREATE OR REPLACE TEMP TABLE lots AS
SELECT s.warehouse_lot_id,
       arg_min(upper(trim(s.production_batch_id)), s.snapshot_date)    AS batch_id,
       arg_min(upper(trim(s.medicine_id)), s.snapshot_date)            AS med_id,
       arg_min(upper(trim(s.warehouse_id)), s.snapshot_date)           AS warehouse_id,
       arg_max(upper(trim(s.storage_zone_id)), s.snapshot_date)        AS zone_id,
       arg_min(s.inbound_shipment_id, s.snapshot_date)                 AS inbound_shipment_id,
       arg_min(s.inbound_shipment_line_number, s.snapshot_date)        AS inbound_lineno,
       CASE WHEN arg_max(upper(s.storage_zone_id), s.snapshot_date) LIKE '%COLD%' THEN 'Cold' ELSE 'Ambient' END AS area_type,
       min(s.snapshot_date) AS first_seen, max(s.snapshot_date) AS last_seen,
       CAST(sum(s.received_quantity_packs) AS BIGINT) AS qty_received,
       CAST(arg_max(s.closing_quantity_packs, s.snapshot_date) AS BIGINT) AS qty_on_hand,
       CAST(sum(s.shipped_quantity_packs) AS BIGINT) AS qty_shipped_out,
       arg_max(s.batch_expiry_date, s.snapshot_date) AS expiry_date
FROM raw.warehouse_snapshot s CROSS JOIN inv.etl_asof a
WHERE s.snapshot_date <= a.as_of
GROUP BY s.warehouse_lot_id;

-- excursions of the area sensors while each lot was stored
CREATE OR REPLACE TEMP TABLE area_exc AS
SELECT x.warehouse_id, f.area_type, f.event_ts, f.severity, f.temp_deviation_c
FROM trc.fact_telemetry f JOIN inv.dim_warehouse x ON x.warehouse_key = f.warehouse_key
WHERE f.excursion_flag = 'Y' AND f.area_type <> 'In transit';

CREATE OR REPLACE TEMP TABLE lot_storage AS
SELECT l.warehouse_lot_id,
       count(*)                                         AS storage_excursion_readings,
       count(*) FILTER (WHERE e.severity = 'Critical')  AS storage_critical_readings,
       max(e.temp_deviation_c)                          AS storage_max_deviation_c
FROM lots l
JOIN area_exc e ON e.warehouse_id = l.warehouse_id AND e.area_type = l.area_type
     AND e.event_ts >= CAST(l.first_seen AS TIMESTAMP) AND e.event_ts < CAST(l.last_seen AS TIMESTAMP) + INTERVAL 1 DAY
GROUP BY l.warehouse_lot_id;

CREATE OR REPLACE TABLE trc.fact_batch_trace AS
SELECT row_number() OVER (ORDER BY l.first_seen, l.warehouse_lot_id) AS trace_key,
       CAST(strftime(l.first_seen, '%Y%m%d') AS INTEGER)  AS received_datekey,
       CAST(strftime(l.last_seen, '%Y%m%d') AS INTEGER)   AS lastseen_datekey,
       COALESCE(b.batch_key, -1)       AS batch_key,
       COALESCE(m.med_key, m1.med_key, -1) AS med_key,
       COALESCE(p.plant_key, -1)       AS plant_key,
       COALESCE(c.carrier_key, -1)     AS carrier_key,
       COALESCE(v.vehicle_key, -1)     AS vehicle_key,
       COALESCE(w.warehouse_key, -1)   AS warehouse_key,
       COALESCE(z.zone_key, -1)        AS zone_key,
       l.warehouse_lot_id, l.inbound_shipment_id, l.area_type,
       date_diff('day', l.first_seen, l.last_seen) + 1 AS days_stored,
       l.qty_received, l.qty_on_hand, l.qty_shipped_out,
       COALESCE(sc.temp_breach_readings + sc.humidity_breach_readings, 0) AS transit_excursion_readings,
       COALESCE(sc.shock_breach_readings, 0)     AS transit_shock_readings,
       sc.coldchain_status                       AS transit_status,
       COALESCE(ls.storage_excursion_readings, 0) AS storage_excursion_readings,
       COALESCE(ls.storage_critical_readings, 0)  AS storage_critical_readings,
       ls.storage_max_deviation_c,
       round(l.qty_on_hand * COALESCE(lim.unit_cost, 0), 2) AS value_on_hand_usd,
       COALESCE(sc.temp_breach_readings + sc.humidity_breach_readings, 0) * 60
         + COALESCE(ls.storage_excursion_readings, 0) * 180      AS excursion_minutes,
       CASE WHEN COALESCE(sc.temp_breach_readings + sc.humidity_breach_readings, 0) * 60
                 + COALESCE(ls.storage_excursion_readings, 0) * 180 = 0 THEN 'Intact'
            WHEN COALESCE(sc.temp_breach_readings + sc.humidity_breach_readings, 0) * 60
                 + COALESCE(ls.storage_excursion_readings, 0) * 180 <= 1440 THEN 'Excursion within budget'
            ELSE 'Excursion budget exceeded' END AS integrity_status,
       CASE WHEN COALESCE(sc.temp_breach_readings + sc.humidity_breach_readings, 0) * 60
                 + COALESCE(ls.storage_excursion_readings, 0) * 180 > 1440
              OR COALESCE(sc.max_deviation_c, 0) >= 3 THEN 'Quality review needed'
            ELSE 'Release OK' END AS quality_action,
       CASE WHEN COALESCE(sc.shock_breach_readings, 0) > 0 THEN 'Shock in transit' ELSE 'No shock' END AS handling_flag
FROM lots l
LEFT JOIN trc.fact_shipment_coldchain sc ON sc.shipment_id = l.inbound_shipment_id AND sc.shipment_lineno = l.inbound_lineno
LEFT JOIN raw.manufacturer_delivery d ON d.shipment_id = l.inbound_shipment_id AND d.shipment_line_number = l.inbound_lineno
LEFT JOIN lot_storage ls ON ls.warehouse_lot_id = l.warehouse_lot_id
LEFT JOIN trc.v_med_limits lim ON lim.med_id = l.med_id
LEFT JOIN inv.dim_batch b ON b.batch_id = l.batch_id
LEFT JOIN inv.dim_medicine m ON m.med_id = l.med_id AND l.first_seen BETWEEN m.eff_start_date AND m.eff_end_date
LEFT JOIN (SELECT * FROM inv.dim_medicine QUALIFY row_number() OVER (PARTITION BY med_id ORDER BY eff_start_date) = 1) m1 ON m1.med_id = l.med_id
LEFT JOIN inv.dim_plant p ON p.plant_id = upper(trim(d.origin_plant_id))
LEFT JOIN (SELECT * FROM inv.dim_carrier WHERE is_current = 'Y') c ON c.carrier_id = upper(trim(d.carrier_id))
LEFT JOIN trc.dim_vehicle v ON v.carrier_id = upper(trim(d.carrier_id)) AND v.transport_mode = trim(d.transport_mode)
LEFT JOIN inv.dim_warehouse w ON w.warehouse_id = l.warehouse_id AND l.first_seen BETWEEN w.eff_start_date AND w.eff_end_date
LEFT JOIN inv.dim_storage_zone z ON z.zone_id = l.zone_id AND l.last_seen BETWEEN z.eff_start_date AND z.eff_end_date;
