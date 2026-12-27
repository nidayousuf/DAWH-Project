-- DimVehicle: the vehicle type that carries a shipment (Type 1).
-- Assumption: the dataset has no vehicle id, so a vehicle is the carrier's vehicle type for a transport mode
-- (e.g. SecureCold Transport refrigerated truck). Vehicle key 0 = "Not in transit" (warehouse sensors).
CREATE TABLE IF NOT EXISTS trc.dim_vehicle (
    vehicle_key INTEGER, vehicle_type_id VARCHAR, vehicle_class VARCHAR, temperature_controlled VARCHAR,
    carrier_id VARCHAR, carrier_name VARCHAR, transport_mode VARCHAR);

INSERT INTO trc.dim_vehicle
SELECT 0, 'NONE', 'Not in transit (warehouse sensor)', 'N/A', 'N/A', 'Not applicable', 'N/A'
WHERE NOT EXISTS (SELECT 1 FROM trc.dim_vehicle WHERE vehicle_key = 0);

CREATE OR REPLACE TEMP TABLE src_vehicle AS
SELECT upper(trim(carrier_id)) AS carrier_id, trim(transport_mode) AS transport_mode,
       arg_max(trim(carrier_name), dispatch_date) AS carrier_name
FROM raw.manufacturer_delivery GROUP BY 1, 2;

UPDATE trc.dim_vehicle v SET carrier_name = s.carrier_name
FROM src_vehicle s WHERE v.carrier_id = s.carrier_id AND v.transport_mode = s.transport_mode;

INSERT INTO trc.dim_vehicle
SELECT (SELECT COALESCE(max(vehicle_key), 0) FROM trc.dim_vehicle) + row_number() OVER (ORDER BY s.carrier_id, s.transport_mode),
       'VEH-' || s.carrier_id || '-' || CASE s.transport_mode WHEN 'Refrigerated road' THEN 'REEFER' WHEN 'Air' THEN 'AIR' ELSE 'VAN' END,
       CASE s.transport_mode WHEN 'Refrigerated road' THEN 'Refrigerated truck (reefer)'
                             WHEN 'Air' THEN 'Air cargo container' ELSE 'Dry van truck' END,
       CASE s.transport_mode WHEN 'Refrigerated road' THEN 'Y' ELSE 'N' END,
       s.carrier_id, s.carrier_name, s.transport_mode
FROM src_vehicle s
WHERE NOT EXISTS (SELECT 1 FROM trc.dim_vehicle v WHERE v.carrier_id = s.carrier_id AND v.transport_mode = s.transport_mode);
