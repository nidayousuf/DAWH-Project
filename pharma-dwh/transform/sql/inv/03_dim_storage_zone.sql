-- DimStorageZone: Type 0 for the zone and its warehouse; Type 2 for the storage condition.
CREATE SEQUENCE IF NOT EXISTS inv.seq_zone START 1;
CREATE TABLE IF NOT EXISTS inv.dim_storage_zone (
    zone_key INTEGER, zone_id VARCHAR, zone_warehouseid VARCHAR, storage_condition VARCHAR,
    eff_start_date DATE, eff_end_date DATE, is_current VARCHAR);

CREATE OR REPLACE TEMP TABLE src_zone AS
SELECT upper(trim(storage_zone_id)) AS zone_id, upper(trim(warehouse_id)) AS zone_warehouseid,
       trim(storage_condition) AS storage_condition, snapshot_date
FROM raw.warehouse_snapshot w CROSS JOIN inv.etl_asof a WHERE w.snapshot_date <= a.as_of
QUALIFY row_number() OVER (PARTITION BY upper(trim(storage_zone_id)) ORDER BY snapshot_date DESC, inventory_snapshot_id DESC) = 1;

CREATE OR REPLACE TEMP TABLE zone_changes AS
SELECT d.zone_key, s.zone_id, GREATEST(s.snapshot_date, d.eff_start_date + 1) AS new_start
FROM inv.dim_storage_zone d JOIN src_zone s ON d.zone_id = s.zone_id
WHERE d.is_current = 'Y' AND d.storage_condition IS DISTINCT FROM s.storage_condition;

UPDATE inv.dim_storage_zone d SET eff_end_date = c.new_start - 1, is_current = 'N'
FROM zone_changes c WHERE d.zone_key = c.zone_key;

INSERT INTO inv.dim_storage_zone
SELECT (SELECT COALESCE(max(zone_key), 0) FROM inv.dim_storage_zone) + row_number() OVER (ORDER BY s.zone_id),
       s.zone_id, s.zone_warehouseid, s.storage_condition, COALESCE(c.new_start, DATE '2023-01-01'), DATE '9999-12-31', 'Y'
FROM src_zone s LEFT JOIN zone_changes c ON c.zone_id = s.zone_id
WHERE NOT EXISTS (SELECT 1 FROM inv.dim_storage_zone d WHERE d.zone_id = s.zone_id AND d.is_current = 'Y');
