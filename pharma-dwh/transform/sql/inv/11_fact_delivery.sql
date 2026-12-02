-- FactDelivery: transaction fact, one row per delivered shipment line (insert only).
-- A line is loaded once its delivery date is on or before the as-of date. Lines still in transit are not in this fact;
-- they appear in the stock summary as in transit.
CREATE SEQUENCE IF NOT EXISTS inv.seq_delivery START 1;
CREATE TABLE IF NOT EXISTS inv.fact_delivery (
    delivery_key BIGINT, dispatch_datekey INTEGER, promised_datekey INTEGER, delivered_datekey INTEGER,
    med_key INTEGER, plant_key INTEGER, warehouse_key INTEGER, carrier_key INTEGER, batch_key INTEGER, deliveryflags_key INTEGER,
    shipment_id VARCHAR, shipment_lineno INTEGER, sscc18 VARCHAR, mfg_orderid VARCHAR, seal_no VARCHAR,
    qty_shipped INTEGER, qty_delivered INTEGER, qty_damaged INTEGER, qty_short INTEGER,
    distance_miles INTEGER, transit_hours INTEGER, freight_cost_usd DECIMAL(12,2), freight_perpack_usd DECIMAL(10,4), delay_days INTEGER);

INSERT INTO inv.fact_delivery
SELECT nextval('inv.seq_delivery'),
       CAST(strftime(d.dispatch_date, '%Y%m%d') AS INTEGER), CAST(strftime(d.promised_delivery_date, '%Y%m%d') AS INTEGER),
       CAST(strftime(d.actual_delivery_date, '%Y%m%d') AS INTEGER),
       COALESCE(m.med_key, m1.med_key, -1), COALESCE(p.plant_key, -1), COALESCE(w.warehouse_key, -1), COALESCE(c.carrier_key, -1),
       COALESCE(b.batch_key, -1), COALESCE(f.deliveryflags_key, -1),
       d.shipment_id, CAST(d.shipment_line_number AS INTEGER), d.sscc18, d.manufacturing_order_id, d.seal_number,
       CAST(d.shipped_quantity_packs AS INTEGER), CAST(d.received_quantity_packs AS INTEGER), CAST(d.damaged_quantity_packs AS INTEGER),
       CAST(d.short_quantity_packs AS INTEGER), CAST(d.distance_miles AS INTEGER), CAST(d.transit_hours AS INTEGER),
       CAST(d.freight_cost_usd AS DECIMAL(12,2)), CAST(d.freight_cost_per_pack_usd AS DECIMAL(10,4)),
       CAST(date_diff('day', d.promised_delivery_date, d.actual_delivery_date) AS INTEGER)
FROM raw.manufacturer_delivery d CROSS JOIN inv.etl_asof a
LEFT JOIN inv.dim_medicine m ON m.med_id = upper(trim(d.medicine_id)) AND d.dispatch_date BETWEEN m.eff_start_date AND m.eff_end_date
LEFT JOIN (SELECT * FROM inv.dim_medicine QUALIFY row_number() OVER (PARTITION BY med_id ORDER BY eff_start_date) = 1) m1 ON m1.med_id = upper(trim(d.medicine_id))
LEFT JOIN inv.dim_plant p ON p.plant_id = upper(trim(d.origin_plant_id))
LEFT JOIN inv.dim_warehouse w ON w.warehouse_id = upper(trim(d.destination_warehouse_id)) AND d.dispatch_date BETWEEN w.eff_start_date AND w.eff_end_date
LEFT JOIN inv.dim_carrier c ON c.carrier_id = upper(trim(d.carrier_id)) AND d.dispatch_date BETWEEN c.eff_start_date AND c.eff_end_date
LEFT JOIN inv.dim_batch b ON b.batch_id = upper(trim(d.production_batch_id))
LEFT JOIN inv.dim_delivery_flags f ON f.shipment_status = trim(d.shipment_status) AND f.ontime_flag = trim(d.on_time_delivery_flag)
      AND f.infull_flag = trim(d.in_full_delivery_flag) AND f.otif_flag = trim(d.otif_flag) AND f.coldchain_required = trim(d.cold_chain_required_flag)
      AND f.tempmonitor_required = trim(d.temperature_monitoring_required_flag) AND f.tempexcursion_flag = trim(d.temperature_excursion_flag)
      AND f.proofofdelivery_flag = trim(d.proof_of_delivery_flag) AND f.exception_reason = trim(d.delivery_exception_reason)
WHERE d.actual_delivery_date <= a.as_of
  AND NOT EXISTS (SELECT 1 FROM inv.fact_delivery x WHERE x.shipment_id = d.shipment_id AND x.shipment_lineno = d.shipment_line_number)
ORDER BY d.dispatch_date, d.shipment_id, d.shipment_line_number;
