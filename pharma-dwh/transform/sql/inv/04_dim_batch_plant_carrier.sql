-- DimBatch (Type 0 id, Type 1 expiry date), DimPlant (Type 1), DimCarrier (Type 1 name, Type 2 transport mode).

-- ---- DimBatch: one row per production batch of every order placed by the as-of date.
-- The expiry date is only known once production is complete, so it is filled in by a later load.
CREATE TABLE IF NOT EXISTS inv.dim_batch (batch_key INTEGER, batch_id VARCHAR, expiry_date DATE);
INSERT INTO inv.dim_batch
SELECT (SELECT COALESCE(max(batch_key), 0) FROM inv.dim_batch) + row_number() OVER (ORDER BY v.batch_id), v.batch_id, v.expiry_date
FROM inv.v_mfg_masked v
WHERE NOT EXISTS (SELECT 1 FROM inv.dim_batch b WHERE b.batch_id = v.batch_id);
UPDATE inv.dim_batch b SET expiry_date = v.expiry_date
FROM inv.v_mfg_masked v WHERE b.batch_id = v.batch_id AND v.expiry_date IS NOT NULL AND b.expiry_date IS DISTINCT FROM v.expiry_date;

-- ---- DimPlant
CREATE TABLE IF NOT EXISTS inv.dim_plant (plant_key INTEGER, plant_id VARCHAR, plant_gln VARCHAR, plant_name VARCHAR);
CREATE OR REPLACE TEMP TABLE src_plant AS
SELECT p.plant_id, l.plant_gln, l.plant_name
FROM (SELECT DISTINCT upper(trim(plant_id)) AS plant_id FROM raw.manufacturing m CROSS JOIN inv.etl_asof a WHERE m.order_date <= a.as_of) p
LEFT JOIN (SELECT upper(trim(origin_plant_id)) AS plant_id, any_value(trim(origin_plant_gln)) AS plant_gln, any_value(trim(origin_plant_name)) AS plant_name
           FROM raw.manufacturer_delivery GROUP BY 1) l USING (plant_id);
UPDATE inv.dim_plant d SET plant_gln = s.plant_gln, plant_name = s.plant_name FROM src_plant s WHERE d.plant_id = s.plant_id;
INSERT INTO inv.dim_plant
SELECT (SELECT COALESCE(max(plant_key), 0) FROM inv.dim_plant) + row_number() OVER (ORDER BY s.plant_id), s.plant_id, s.plant_gln, s.plant_name
FROM src_plant s WHERE NOT EXISTS (SELECT 1 FROM inv.dim_plant d WHERE d.plant_id = s.plant_id);

-- ---- DimCarrier
CREATE TABLE IF NOT EXISTS inv.dim_carrier (
    carrier_key INTEGER, carrier_id VARCHAR, carrier_name VARCHAR, transport_mode VARCHAR,
    eff_start_date DATE, eff_end_date DATE, is_current VARCHAR);
CREATE OR REPLACE TEMP TABLE src_carrier AS
SELECT upper(trim(carrier_id)) AS carrier_id, trim(carrier_name) AS carrier_name, trim(transport_mode) AS transport_mode, dispatch_date
FROM raw.manufacturer_delivery d CROSS JOIN inv.etl_asof a WHERE d.dispatch_date <= a.as_of
QUALIFY row_number() OVER (PARTITION BY upper(trim(carrier_id)) ORDER BY dispatch_date DESC, shipment_id DESC, shipment_line_number DESC) = 1;
UPDATE inv.dim_carrier d SET carrier_name = s.carrier_name FROM src_carrier s WHERE d.carrier_id = s.carrier_id;
CREATE OR REPLACE TEMP TABLE carrier_changes AS
SELECT d.carrier_key, s.carrier_id, GREATEST(s.dispatch_date, d.eff_start_date + 1) AS new_start
FROM inv.dim_carrier d JOIN src_carrier s ON d.carrier_id = s.carrier_id
WHERE d.is_current = 'Y' AND d.transport_mode IS DISTINCT FROM s.transport_mode;
UPDATE inv.dim_carrier d SET eff_end_date = c.new_start - 1, is_current = 'N' FROM carrier_changes c WHERE d.carrier_key = c.carrier_key;
INSERT INTO inv.dim_carrier
SELECT (SELECT COALESCE(max(carrier_key), 0) FROM inv.dim_carrier) + row_number() OVER (ORDER BY s.carrier_id),
       s.carrier_id, s.carrier_name, s.transport_mode, COALESCE(c.new_start, DATE '2023-01-01'), DATE '9999-12-31', 'Y'
FROM src_carrier s LEFT JOIN carrier_changes c ON c.carrier_id = s.carrier_id
WHERE NOT EXISTS (SELECT 1 FROM inv.dim_carrier d WHERE d.carrier_id = s.carrier_id AND d.is_current = 'Y');
