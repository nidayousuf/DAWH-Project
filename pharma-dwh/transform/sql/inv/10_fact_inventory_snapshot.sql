-- FactInventorySnapshot: periodic snapshot, one row per warehouse lot per day.
-- Incremental: only snapshot rows dated on or before the as-of date whose Snapshot.ID is not loaded yet.
-- Dimension keys are looked up point in time (the version valid on the snapshot date).
CREATE SEQUENCE IF NOT EXISTS inv.seq_snapshot START 1;
CREATE TABLE IF NOT EXISTS inv.fact_inventory_snapshot (
    snapshot_key BIGINT, snapshot_datekey INTEGER, expiry_datekey INTEGER, med_key INTEGER, warehouse_key INTEGER,
    zone_key INTEGER, batch_key INTEGER, stockflags_key INTEGER,
    snapshot_id VARCHAR, warehouselot_id VARCHAR, inbound_shipmentid VARCHAR, inbound_lineno INTEGER,
    qty_opening INTEGER, qty_received INTEGER, qty_putaway INTEGER, qty_quarantine INTEGER, qty_available INTEGER,
    qty_reserved INTEGER, qty_picked INTEGER, qty_shipped INTEGER, qty_transferin INTEGER, qty_transferout INTEGER,
    qty_damaged INTEGER, qty_expired INTEGER, qty_adjustment INTEGER, qty_closing INTEGER,
    days_toexpiry INTEGER, stock_value_usd DECIMAL(14,2), cyclecount_variance INTEGER,
    docktostock_hours DECIMAL(6,1), pickaccuracy_pct DECIMAL(5,2), bincapacity_packs INTEGER);

INSERT INTO inv.fact_inventory_snapshot
SELECT nextval('inv.seq_snapshot'),
       CAST(strftime(s.snapshot_date, '%Y%m%d') AS INTEGER), CAST(strftime(s.batch_expiry_date, '%Y%m%d') AS INTEGER),
       COALESCE(m.med_key, m1.med_key, -1), COALESCE(w.warehouse_key, -1), COALESCE(z.zone_key, -1),
       COALESCE(b.batch_key, -1), COALESCE(f.stockflags_key, -1),
       s.inventory_snapshot_id, s.warehouse_lot_id, s.inbound_shipment_id, CAST(s.inbound_shipment_line_number AS INTEGER),
       CAST(s.opening_quantity_packs AS INTEGER), CAST(s.received_quantity_packs AS INTEGER), CAST(s.putaway_quantity_packs AS INTEGER),
       CAST(s.quarantine_quantity_packs AS INTEGER), CAST(s.available_quantity_packs AS INTEGER), CAST(s.reserved_quantity_packs AS INTEGER),
       CAST(s.picked_quantity_packs AS INTEGER), CAST(s.shipped_quantity_packs AS INTEGER), CAST(s.transfer_in_quantity_packs AS INTEGER),
       CAST(s.transfer_out_quantity_packs AS INTEGER), CAST(s.damaged_quantity_packs AS INTEGER), CAST(s.expired_quantity_packs AS INTEGER),
       CAST(s.adjustment_quantity_packs AS INTEGER), CAST(s.closing_quantity_packs AS INTEGER),
       CAST(GREATEST(date_diff('day', s.snapshot_date, s.batch_expiry_date), 0) AS INTEGER),
       CAST(round(s.closing_quantity_packs * COALESCE(m.unit_mfgcost_usd, m1.unit_mfgcost_usd, 0), 2) AS DECIMAL(14,2)),
       CAST(s.cycle_count_variance_packs AS INTEGER), CAST(s.dock_to_stock_hours AS DECIMAL(6,1)),
       CAST(s.order_picking_accuracy_pct AS DECIMAL(5,2)), CAST(s.allocated_bin_capacity_packs AS INTEGER)
FROM raw.warehouse_snapshot s CROSS JOIN inv.etl_asof a
LEFT JOIN inv.dim_medicine m ON m.med_id = upper(trim(s.medicine_id)) AND s.snapshot_date BETWEEN m.eff_start_date AND m.eff_end_date
LEFT JOIN (SELECT * FROM inv.dim_medicine QUALIFY row_number() OVER (PARTITION BY med_id ORDER BY eff_start_date) = 1) m1 ON m1.med_id = upper(trim(s.medicine_id))
LEFT JOIN inv.dim_warehouse w ON w.warehouse_id = upper(trim(s.warehouse_id)) AND s.snapshot_date BETWEEN w.eff_start_date AND w.eff_end_date
LEFT JOIN inv.dim_storage_zone z ON z.zone_id = upper(trim(s.storage_zone_id)) AND s.snapshot_date BETWEEN z.eff_start_date AND z.eff_end_date
LEFT JOIN inv.dim_batch b ON b.batch_id = upper(trim(s.production_batch_id))
LEFT JOIN inv.dim_stock_flags f ON f.inventory_status = trim(s.inventory_status) AND f.stockout_flag = trim(s.stockout_flag)
      AND f.nearexpiry_flag = trim(s.near_expiry_flag) AND f.fefo_flag = trim(s.fefo_compliance_flag)
      AND f.cyclecount_flag = trim(s.cycle_count_performed_flag) AND f.activity_status = trim(s.warehouse_activity_status)
WHERE s.snapshot_date <= a.as_of
  AND NOT EXISTS (SELECT 1 FROM inv.fact_inventory_snapshot x WHERE x.snapshot_id = s.inventory_snapshot_id)
ORDER BY s.snapshot_date, s.inventory_snapshot_id;
