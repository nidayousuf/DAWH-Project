-- DimWarehouse: Type 1 for name, GLN and location; Type 2 for capacity.
-- Region comes from the state, using the same list as Phase 1's DimLocation (sdi.ref_state).
CREATE SEQUENCE IF NOT EXISTS inv.seq_warehouse START 1;
CREATE TABLE IF NOT EXISTS inv.dim_warehouse (
    warehouse_key INTEGER, warehouse_id VARCHAR, warehouse_gln VARCHAR, warehouse_name VARCHAR,
    city VARCHAR, state VARCHAR, country VARCHAR, capacity_packs INTEGER,
    eff_start_date DATE, eff_end_date DATE, is_current VARCHAR, region VARCHAR);
ALTER TABLE inv.dim_warehouse ADD COLUMN IF NOT EXISTS region VARCHAR;

CREATE OR REPLACE TEMP TABLE src_wh AS
SELECT s.warehouse_id, s.warehouse_gln, s.warehouse_name, s.capacity_packs, s.snapshot_date,
       l.city, l.state, l.country, COALESCE(r.region, 'Unknown') AS region
FROM (SELECT upper(trim(warehouse_id)) AS warehouse_id, trim(warehouse_gln) AS warehouse_gln, trim(warehouse_name) AS warehouse_name,
             CAST(warehouse_total_capacity_packs AS INTEGER) AS capacity_packs, snapshot_date
      FROM raw.warehouse_snapshot w CROSS JOIN inv.etl_asof a WHERE w.snapshot_date <= a.as_of
      QUALIFY row_number() OVER (PARTITION BY upper(trim(warehouse_id)) ORDER BY snapshot_date DESC, inventory_snapshot_id DESC) = 1) s
LEFT JOIN (SELECT upper(trim(destination_warehouse_id)) AS warehouse_id, any_value(trim(destination_city)) AS city,
                  any_value(upper(trim(destination_state))) AS state, any_value(upper(trim(destination_country_code))) AS country
           FROM raw.manufacturer_delivery GROUP BY 1) l USING (warehouse_id)
LEFT JOIN sdi.ref_state r ON r.state = l.state;

UPDATE inv.dim_warehouse d SET warehouse_gln = s.warehouse_gln, warehouse_name = s.warehouse_name,
       city = s.city, state = s.state, country = s.country, region = s.region
FROM src_wh s WHERE d.warehouse_id = s.warehouse_id;

CREATE OR REPLACE TEMP TABLE wh_changes AS
SELECT d.warehouse_key, s.warehouse_id, GREATEST(s.snapshot_date, d.eff_start_date + 1) AS new_start
FROM inv.dim_warehouse d JOIN src_wh s ON d.warehouse_id = s.warehouse_id
WHERE d.is_current = 'Y' AND d.capacity_packs IS DISTINCT FROM s.capacity_packs;

UPDATE inv.dim_warehouse d SET eff_end_date = c.new_start - 1, is_current = 'N'
FROM wh_changes c WHERE d.warehouse_key = c.warehouse_key;

INSERT INTO inv.dim_warehouse (warehouse_key, warehouse_id, warehouse_gln, warehouse_name, city, state, country,
                               capacity_packs, eff_start_date, eff_end_date, is_current, region)
SELECT nextval('inv.seq_warehouse'), s.warehouse_id, s.warehouse_gln, s.warehouse_name, s.city, s.state, s.country,
       s.capacity_packs, COALESCE(c.new_start, DATE '2023-01-01'), DATE '9999-12-31', 'Y', s.region
FROM src_wh s LEFT JOIN wh_changes c ON c.warehouse_id = s.warehouse_id
WHERE NOT EXISTS (SELECT 1 FROM inv.dim_warehouse d WHERE d.warehouse_id = s.warehouse_id AND d.is_current = 'Y')
ORDER BY s.warehouse_id;
