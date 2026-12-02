"""Analytical (OLAP) queries behind the Inventory dashboard widgets (INV mart).
Where a pre-aggregated summary table (inv.agg_stock_daily) can answer the same question, the query has a BASE
version on the lot-level fact (everything computed on the fly) and an OPTIMISED version that reads the summary table.
run_inv_queries.py times both so the inventory Grafana dashboard shows the effect honestly (it can be small or none)."""

LATEST = "(SELECT max(snapshot_datekey) FROM inv.agg_stock_daily)"

QUERIES = [
    dict(name="I01_stock_status_monitor", widget="Stockout vs overstock by warehouse (latest date)",
         stakeholder="CSCO / warehouse managers", olap="Slice (latest date) x dice (warehouse x status)",
         question="How many medicines are in stockout, at risk, healthy or overstocked in each warehouse?",
         # base: the status is worked out from the lots, 30 days of shipments and the policy values
         base=f"""WITH k AS (SELECT {LATEST} AS dk),
                       d AS (SELECT full_date AS dt FROM sdi.dim_date, k WHERE date_key = k.dk),
                       cur AS (SELECT w.warehouse_id, m.med_id, sum(CASE WHEN f.expiry_datekey > f.snapshot_datekey THEN f.qty_available ELSE 0 END) AS avail
                               FROM inv.fact_inventory_snapshot f JOIN inv.dim_medicine m USING (med_key) JOIN inv.dim_warehouse w USING (warehouse_key), k
                               WHERE f.snapshot_datekey = k.dk GROUP BY 1, 2),
                       ship AS (SELECT w.warehouse_id, m.med_id, sum(f.qty_shipped) / 30.0 AS dl
                                FROM inv.fact_inventory_snapshot f JOIN sdi.dim_date dd ON dd.date_key = f.snapshot_datekey
                                JOIN inv.dim_medicine m USING (med_key) JOIN inv.dim_warehouse w USING (warehouse_key), d
                                WHERE dd.full_date BETWEEN d.dt - 29 AND d.dt GROUP BY 1, 2),
                       pairs AS (SELECT COALESCE(c.warehouse_id, s.warehouse_id) AS warehouse_id, COALESCE(c.med_id, s.med_id) AS med_id,
                                        COALESCE(c.avail, 0) AS avail, COALESCE(s.dl, 0) AS dl
                                 FROM cur c FULL OUTER JOIN ship s ON s.warehouse_id = c.warehouse_id AND s.med_id = c.med_id),
                       policy AS (SELECT p.*, w.warehouse_name, m.safety_stockdays ss, m.mfg_leadtimedays lt, m.reorder_cycledays rv
                                  FROM pairs p JOIN inv.dim_warehouse w ON w.warehouse_id = p.warehouse_id AND w.is_current = 'Y'
                                  JOIN inv.dim_medicine m ON m.med_id = p.med_id AND m.is_current = 'Y')
                  SELECT warehouse_name,
                         CASE WHEN avail = 0 THEN 'Stockout' WHEN dl = 0 THEN 'Overstock' WHEN avail / dl < ss THEN 'Stockout risk'
                              WHEN avail / dl <= ss + lt + rv THEN 'Healthy' ELSE 'Overstock' END AS status, count(*) AS pairs
                  FROM policy WHERE avail > 0 OR dl > 0 GROUP BY 1, 2 ORDER BY 1, 2""",
         # optimised: the status is already stored in the summary table
         optimized=f"""SELECT w.warehouse_name, a.stock_status, count(*) FROM inv.agg_stock_daily a JOIN inv.dim_warehouse w USING (warehouse_key)
                       WHERE a.snapshot_datekey = {LATEST} AND a.stock_status <> 'Not active' GROUP BY 1, 2 ORDER BY 1, 2"""),
    dict(name="I02_near_expiry_matrix", widget="Near-expiry risk matrix 30/60/90 days (latest date)",
         stakeholder="Quality manager / CFO", olap="Slice (latest date) x pivot (expiry bucket x warehouse)",
         question="How many packs and how much value expire within 30, 60 and 90 days in each warehouse?",
         base=f"""SELECT w.warehouse_name,
                         sum(CASE WHEN f.days_toexpiry BETWEEN 1 AND 30 THEN f.qty_closing ELSE 0 END) AS d30,
                         sum(CASE WHEN f.days_toexpiry BETWEEN 31 AND 60 THEN f.qty_closing ELSE 0 END) AS d60,
                         sum(CASE WHEN f.days_toexpiry BETWEEN 61 AND 90 THEN f.qty_closing ELSE 0 END) AS d90,
                         sum(CASE WHEN f.days_toexpiry BETWEEN 1 AND 90 THEN f.stock_value_usd ELSE 0 END) AS at_risk_usd
                  FROM inv.fact_inventory_snapshot f JOIN inv.dim_warehouse w USING (warehouse_key)
                  WHERE f.snapshot_datekey = {LATEST} GROUP BY 1 ORDER BY 1""",
         optimized=f"""SELECT w.warehouse_name, sum(a.qty_expiry30), sum(a.qty_expiry60), sum(a.qty_expiry90), sum(a.atrisk_value_usd)
                       FROM inv.agg_stock_daily a JOIN inv.dim_warehouse w USING (warehouse_key)
                       WHERE a.snapshot_datekey = {LATEST} GROUP BY 1 ORDER BY 1"""),
    dict(name="I03_at_risk_trend", widget="At-risk value by month (last snapshot of each month)",
         stakeholder="CFO / quality manager", olap="Roll-up (day to month) with last-snapshot semantics",
         question="How has the value of stock expiring within 90 days changed month by month?",
         base="""WITH me AS (SELECT max(date_key) AS dk FROM sdi.dim_date WHERE date_key IN (SELECT DISTINCT snapshot_datekey FROM inv.fact_inventory_snapshot) GROUP BY month_start_date)
                 SELECT d.month_start_date, sum(CASE WHEN f.days_toexpiry BETWEEN 1 AND 90 THEN f.stock_value_usd ELSE 0 END) AS at_risk_usd
                 FROM inv.fact_inventory_snapshot f JOIN sdi.dim_date d ON d.date_key = f.snapshot_datekey
                 WHERE f.snapshot_datekey IN (SELECT dk FROM me) GROUP BY 1 ORDER BY 1""",
         optimized="""WITH me AS (SELECT max(date_key) AS dk FROM sdi.dim_date WHERE date_key IN (SELECT DISTINCT snapshot_datekey FROM inv.agg_stock_daily) GROUP BY month_start_date)
                      SELECT d.month_start_date, sum(a.atrisk_value_usd) FROM inv.agg_stock_daily a JOIN sdi.dim_date d ON d.date_key = a.snapshot_datekey
                      WHERE a.snapshot_datekey IN (SELECT dk FROM me) GROUP BY 1 ORDER BY 1"""),
    dict(name="I04_fefo_by_warehouse", widget="FEFO compliance score per warehouse",
         stakeholder="Quality manager", olap="Roll-up (lot-day to warehouse)",
         question="What share of shipping rows follow first-expired-first-out in each warehouse?",
         base="""SELECT w.warehouse_name, round(100.0 * count(*) FILTER (WHERE s.fefo_flag = 'Y') / count(*), 2) AS fefo_pct
                 FROM inv.fact_inventory_snapshot f JOIN inv.dim_stock_flags s USING (stockflags_key) JOIN inv.dim_warehouse w USING (warehouse_key)
                 WHERE f.qty_shipped > 0 GROUP BY 1 ORDER BY 1""", optimized=None),
    dict(name="I05_projected_expiry", widget="Projected expiry list (latest date)",
         stakeholder="Planners / CFO", olap="Top-N on a derived measure",
         question="Which warehouse-medicine pairs hold stock that will not ship before it expires?",
         base=f"""SELECT w.warehouse_name, m.med_name, a.qty_projectedexpiry, round(a.qty_projectedexpiry * m.unit_mfgcost_usd, 2) AS value_usd
                  FROM inv.agg_stock_daily a JOIN inv.dim_warehouse w USING (warehouse_key) JOIN inv.dim_medicine m USING (med_key)
                  WHERE a.snapshot_datekey = {LATEST} AND a.qty_projectedexpiry > 0 ORDER BY value_usd DESC LIMIT 50""", optimized=None),
    dict(name="I06_reorder_suggestions", widget="Reorder suggestions (latest date)",
         stakeholder="Planners", olap="Exception list",
         question="How many packs should be ordered for each warehouse and medicine?",
         base=f"""SELECT w.warehouse_name, m.med_name, a.stock_status, a.days_ofcover, a.qty_suggestedorder
                  FROM inv.agg_stock_daily a JOIN inv.dim_warehouse w USING (warehouse_key) JOIN inv.dim_medicine m USING (med_key)
                  WHERE a.snapshot_datekey = {LATEST} AND a.qty_suggestedorder > 0 ORDER BY a.qty_suggestedorder DESC""", optimized=None),
    dict(name="I07_transfer_suggestions", widget="Transfer suggestions (latest date)",
         stakeholder="Planners / CSCO", olap="Drill-across between two warehouse roles",
         question="Which overstocked warehouse could supply which short warehouse?",
         base=f"""SELECT wf.warehouse_name AS from_wh, wt.warehouse_name AS to_wh, m.med_name, t.qty_suggested
                  FROM inv.agg_transfer_suggestion t JOIN inv.dim_warehouse wf ON wf.warehouse_key = t.from_warehousekey
                  JOIN inv.dim_warehouse wt ON wt.warehouse_key = t.to_warehousekey JOIN inv.dim_medicine m USING (med_key)
                  WHERE t.snapshot_datekey = {LATEST} ORDER BY t.qty_suggested DESC""", optimized=None),
    dict(name="I08_otif_by_carrier", widget="OTIF by carrier",
         stakeholder="CSCO", olap="Roll-up (line to carrier)",
         question="Which carriers deliver on time and in full?",
         base="""SELECT c.carrier_name, count(*) AS lines, round(100.0 * count(*) FILTER (WHERE fl.otif_flag = 'Y') / count(*), 1) AS otif_pct,
                        round(avg(f.transit_hours), 1) AS avg_transit_h, round(sum(f.freight_cost_usd) / sum(f.qty_delivered), 4) AS freight_per_pack
                 FROM inv.fact_delivery f JOIN inv.dim_carrier c USING (carrier_key) JOIN inv.dim_delivery_flags fl USING (deliveryflags_key)
                 GROUP BY 1 ORDER BY 3 DESC""", optimized=None),
    dict(name="I09_order_to_release", widget="Order-to-release and yield by plant",
         stakeholder="Manufacturing planners", olap="Roll-up (order to plant)",
         question="How long does a batch take from order to release, and what is the yield?",
         base="""SELECT p.plant_name, count(*) AS orders, count(*) FILTER (WHERE f.release_datekey IS NULL) AS open_orders,
                        round(avg(f.ordertorelease_days), 1) AS avg_days, round(100.0 * sum(f.qty_released) / NULLIF(sum(f.qty_produced) FILTER (WHERE f.release_datekey IS NOT NULL), 0), 2) AS yield_pct
                 FROM inv.fact_manufacturing f JOIN inv.dim_plant p USING (plant_key) GROUP BY 1 ORDER BY 1""", optimized=None),
    dict(name="I10_shelf_life_by_warehouse", widget="Days remaining shelf life by warehouse (latest date)",
         stakeholder="Quality manager", olap="Weighted average",
         question="Which warehouses hold the oldest stock?",
         base=f"""SELECT w.warehouse_name, round(sum(f.days_toexpiry * f.qty_closing) / NULLIF(sum(f.qty_closing), 0), 0) AS avg_days_left
                  FROM inv.fact_inventory_snapshot f JOIN inv.dim_warehouse w USING (warehouse_key)
                  WHERE f.snapshot_datekey = {LATEST} AND f.qty_closing > 0 GROUP BY 1 ORDER BY 1""", optimized=None),
]

BROKEN_QUERY = dict(
    name="I99_negative_test", widget="(negative test) query with a wrong column name",
    stakeholder="QA", olap="n/a", question="Proves that failed queries are caught and counted.",
    base="SELECT sum(qty_on_hand) FROM inv.fact_inventory_snapshot", optimized=None)
