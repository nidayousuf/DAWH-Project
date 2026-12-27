-- DimDevice: one row per IoT logger (Type 1: the newest attributes overwrite the old ones).
-- Warehouse sensors watch one storage area; shipment loggers travel with a shipment and can be reused.
CREATE TABLE IF NOT EXISTS trc.dim_device (
    device_key INTEGER, device_id VARCHAR, device_type VARCHAR, asset_type VARCHAR, area_type VARCHAR,
    monitored_location VARCHAR, warehouse_id VARCHAR, zone_id VARCHAR,
    sensor_min_c DOUBLE, sensor_max_c DOUBLE, sensor_max_hum DOUBLE, source_stream VARCHAR,
    first_seen TIMESTAMP, last_seen TIMESTAMP, last_battery_pct DOUBLE, readings BIGINT);

CREATE OR REPLACE TEMP TABLE src_device AS
SELECT device_id,
       arg_max(device_type, event_ts)   AS device_type,
       arg_max(asset_type, event_ts)    AS asset_type,
       arg_max(area_type, event_ts)     AS area_type,
       arg_max(warehouse_id, event_ts)  AS warehouse_id,
       arg_max(zone_id, event_ts)       AS zone_id,
       arg_max(sensor_min_c, event_ts)  AS sensor_min_c,
       arg_max(sensor_max_c, event_ts)  AS sensor_max_c,
       arg_max(sensor_max_hum, event_ts) AS sensor_max_hum,
       arg_max(source_stream, event_ts) AS source_stream,
       min(event_ts) AS first_seen, max(event_ts) AS last_seen,
       arg_max(battery_pct, event_ts)   AS last_battery_pct,
       count(*)                         AS readings
FROM trc.v_iot WHERE device_id IS NOT NULL AND device_id <> ''
GROUP BY device_id;

UPDATE trc.dim_device d SET device_type = s.device_type, asset_type = s.asset_type, area_type = s.area_type,
       warehouse_id = s.warehouse_id, zone_id = s.zone_id, sensor_min_c = s.sensor_min_c, sensor_max_c = s.sensor_max_c,
       sensor_max_hum = s.sensor_max_hum, source_stream = s.source_stream, first_seen = s.first_seen, last_seen = s.last_seen,
       last_battery_pct = s.last_battery_pct, readings = s.readings,
       monitored_location = CASE WHEN s.area_type = 'In transit' THEN 'In-transit shipment logger'
                                 ELSE s.warehouse_id || ' ' || s.area_type || ' area' END
FROM src_device s WHERE d.device_id = s.device_id;

INSERT INTO trc.dim_device
SELECT (SELECT COALESCE(max(device_key), 0) FROM trc.dim_device)
         + row_number() OVER (ORDER BY CASE WHEN s.area_type = 'In transit' THEN 1 ELSE 0 END, s.device_id),
       s.device_id, s.device_type, s.asset_type, s.area_type,
       CASE WHEN s.area_type = 'In transit' THEN 'In-transit shipment logger' ELSE s.warehouse_id || ' ' || s.area_type || ' area' END,
       s.warehouse_id, s.zone_id, s.sensor_min_c, s.sensor_max_c, s.sensor_max_hum, s.source_stream,
       s.first_seen, s.last_seen, s.last_battery_pct, s.readings
FROM src_device s
WHERE NOT EXISTS (SELECT 1 FROM trc.dim_device d WHERE d.device_id = s.device_id);
