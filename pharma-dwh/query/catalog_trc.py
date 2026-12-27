"""Analytical (OLAP) queries behind the Traceability & Cold Chain dashboard widgets (TRC mart, Phase 3).
Where the hourly / daily thermal exposure tables can answer the same question, the query has a BASE version on the
reading-level fact (everything computed on the fly) and an OPTIMISED version that reads the summary table.
run_trc_queries.py times both, so the Grafana dashboard shows what pre-aggregation buys."""

LAST_DAY = "(SELECT max(date_key) FROM trc.fact_telemetry)"
LAST_30 = f"(SELECT CAST(strftime(strptime(CAST({LAST_DAY} AS VARCHAR), '%Y%m%d') - INTERVAL 29 DAY, '%Y%m%d') AS INTEGER))"
LAST_90 = f"(SELECT CAST(strftime(strptime(CAST({LAST_DAY} AS VARCHAR), '%Y%m%d') - INTERVAL 89 DAY, '%Y%m%d') AS INTEGER))"
INTERVAL_SQL = """COALESCE(LEAST(date_diff('minute', f.event_ts, lead(f.event_ts) OVER (PARTITION BY f.device_key ORDER BY f.event_ts, f.reading_id)),
                          CASE WHEN f.area_type = 'In transit' THEN 60 ELSE 180 END), CASE WHEN f.area_type = 'In transit' THEN 60 ELSE 180 END)"""

QUERIES = [
    dict(name="T01_area_excursion_heatmap", widget="Warehouse area x day excursion heatmap (last 30 days)",
         stakeholder="Quality manager / warehouse managers", olap="Slice (last 30 days) x dice (area x day)",
         question="Which warehouse areas left their allowed range on which days, and for how long?",
         base=f"""WITH r AS (SELECT f.*, {INTERVAL_SQL} AS mins FROM trc.fact_telemetry f
                             WHERE f.area_type <> 'In transit' AND f.date_key >= {LAST_30})
                  SELECT w.warehouse_id || ' ' || r.area_type AS area, r.date_key,
                         sum(mins) FILTER (WHERE excursion_flag = 'Y') AS excursion_minutes, max(temp_deviation_c) AS worst_deviation
                  FROM r JOIN inv.dim_warehouse w USING (warehouse_key) GROUP BY 1, 2 ORDER BY 1, 2""",
         optimized=f"""SELECT location_name, date_key, excursion_minutes, max_deviation_c FROM trc.agg_thermal_daily
                       WHERE location_type = 'Warehouse area' AND date_key >= {LAST_30} ORDER BY 1, 2"""),
    dict(name="T02_hour_of_day_heatmap", widget="Excursion minutes by hour of day and area (last 90 days)",
         stakeholder="Warehouse operations", olap="Pivot (hour of day x area)",
         question="At what time of day do excursions happen (e.g. afternoon heat, door openings at shift change)?",
         base=f"""WITH r AS (SELECT f.*, {INTERVAL_SQL} AS mins FROM trc.fact_telemetry f WHERE f.date_key >= {LAST_90})
                  SELECT r.area_type, h.day_part, h.hour_label, sum(mins) FILTER (WHERE excursion_flag = 'Y') AS excursion_minutes
                  FROM r JOIN trc.dim_hour h ON h.hour_key = r.hour_key GROUP BY 1, 2, 3 ORDER BY 1, 3""",
         optimized=f"""SELECT a.area_type, h.day_part, h.hour_label, sum(a.excursion_minutes) FROM trc.agg_thermal_hourly a
                       JOIN trc.dim_hour h USING (hour_key) WHERE a.date_key >= {LAST_90} GROUP BY 1, 2, 3 ORDER BY 1, 3"""),
    dict(name="T03_mkt_time_in_range_month", widget="Mean Kinetic Temperature and time in range by location and month",
         stakeholder="Quality / regulatory affairs", olap="Roll-up (day -> month) x dice (location)",
         question="Did each location keep its Mean Kinetic Temperature inside the label range, month by month?",
         base="""WITH r AS (SELECT f.*, """ + INTERVAL_SQL + """ AS mins FROM trc.fact_telemetry f)
                 SELECT COALESCE(w.warehouse_id || ' ' || r.area_type, v.vehicle_class || ' - ' || v.carrier_name) AS location, r.date_key // 100 AS yyyymm,
                        round(10000.0 / -ln(avg(exp(-10000.0 / (r.temperature_c + 273.15)))) - 273.15, 2) AS mkt_c,
                        round(100.0 * (1 - COALESCE(sum(mins) FILTER (WHERE excursion_flag = 'Y'), 0) / sum(mins)), 2) AS time_in_range_pct
                 FROM r LEFT JOIN inv.dim_warehouse w ON w.warehouse_key = r.warehouse_key AND r.area_type <> 'In transit'
                 LEFT JOIN trc.dim_vehicle v ON v.vehicle_key = r.vehicle_key AND r.area_type = 'In transit'
                 GROUP BY 1, 2 ORDER BY 1, 2""",
         # optimised: MKT cannot be re-aggregated from daily MKTs exactly; this reads the daily table (approximation)
         optimized="""SELECT location_name, date_key // 100, round(avg(mkt_c), 2),
                             round(100.0 * (1 - sum(excursion_minutes) / sum(exposure_minutes)), 2)
                      FROM trc.agg_thermal_daily GROUP BY 1, 2 ORDER BY 1, 2"""),
    dict(name="T04_vehicle_week_heatmap", widget="In-transit vehicle x week heatmap (temperature and shocks)",
         stakeholder="Logistics manager", olap="Slice (in transit) x dice (vehicle type x week)",
         question="Which vehicle types and carriers expose shipments to excursions or rough handling, week by week?",
         base="""SELECT v.vehicle_class || ' - ' || v.carrier_name AS vehicle, date_trunc('week', f.event_ts) AS week,
                        round(avg(f.temperature_c), 2) AS avg_temp, max(f.temperature_c) AS max_temp,
                        count(*) FILTER (WHERE a.shock_breach = 'Y') AS shocks, count(*) FILTER (WHERE a.temp_breach = 'Y') AS temp_breaches
                 FROM trc.fact_telemetry f JOIN trc.dim_vehicle v USING (vehicle_key) JOIN trc.dim_alert a USING (alert_key)
                 WHERE f.area_type = 'In transit' GROUP BY 1, 2 ORDER BY 1, 2""",
         optimized="""SELECT v.vehicle_class || ' - ' || v.carrier_name, date_trunc('week', h.hour_ts), round(avg(h.avg_temp_c), 2),
                             max(h.max_temp_c), sum(h.excursion_readings)
                      FROM trc.agg_thermal_hourly h JOIN trc.dim_vehicle v USING (vehicle_key)
                      WHERE h.area_type = 'In transit' GROUP BY 1, 2 ORDER BY 1, 2"""),
    dict(name="T05_carrier_otif_freight", widget="Carrier OTIF delivery performance and freight cost efficiency",
         stakeholder="CSCO / procurement", olap="Dice (carrier x vehicle) x roll-up (all months)",
         question="Which carrier delivers on time and in full, at what freight cost per pack and per mile?",
         base="""SELECT c.carrier_name, v.vehicle_class, count(*) AS lines, round(100.0 * avg(f.is_otif), 1) AS otif_pct,
                        round(100.0 * avg(f.is_ontime), 1) AS ontime_pct, round(100.0 * avg(f.is_infull), 1) AS infull_pct,
                        round(sum(f.freight_cost_usd) / sum(f.qty_shipped), 4) AS cost_per_pack,
                        round(sum(f.freight_cost_usd) / NULLIF(sum(f.distance_miles), 0), 2) AS cost_per_mile,
                        sum(f.shock_breach_readings) AS shocks, round(avg(f.delay_days), 2) AS avg_delay_days
                 FROM trc.fact_shipment_coldchain f JOIN inv.dim_carrier c USING (carrier_key) JOIN trc.dim_vehicle v USING (vehicle_key)
                 GROUP BY 1, 2 ORDER BY otif_pct DESC"""),
    dict(name="T06_open_and_critical_alerts", widget="Excursion alerts: open and critical events",
         stakeholder="Quality manager (alerting)", olap="Slice (severity = Critical or status = Open)",
         question="Which excursions are still open or critical, where, and how much stock do they expose?",
         base="""SELECT e.severity, e.alert_status, e.excursion_type, d.monitored_location, e.start_ts, e.duration_minutes,
                        e.max_deviation_c, e.value_at_risk_usd
                 FROM trc.fact_excursion_event e JOIN trc.dim_device d USING (device_key)
                 WHERE e.severity = 'Critical' OR e.alert_status = 'Open' ORDER BY e.start_ts DESC LIMIT 50"""),
    dict(name="T07_batch_traceability", widget="Batch traceability: lots that need a quality review",
         stakeholder="QA / regulatory (recall readiness)", olap="Drill-through (batch -> plant -> carrier -> warehouse -> zone)",
         question="Which batches went outside their excursion budget, and what was their route from plant to zone?",
         base="""SELECT b.batch_id, m.med_name, p.plant_name, c.carrier_name, w.warehouse_name, z.zone_id, t.days_stored,
                        t.transit_excursion_readings, t.storage_excursion_readings, t.excursion_minutes, t.integrity_status,
                        t.value_on_hand_usd
                 FROM trc.fact_batch_trace t JOIN inv.dim_batch b USING (batch_key) JOIN inv.dim_medicine m USING (med_key)
                 LEFT JOIN inv.dim_plant p USING (plant_key) LEFT JOIN inv.dim_carrier c USING (carrier_key)
                 JOIN inv.dim_warehouse w USING (warehouse_key) LEFT JOIN inv.dim_storage_zone z USING (zone_key)
                 WHERE t.quality_action = 'Quality review needed' ORDER BY t.excursion_minutes DESC LIMIT 100"""),
    dict(name="T08_live_latest_readings", widget="Live: latest reading of every warehouse sensor",
         stakeholder="Control room", olap="Slice (latest timestamp per device)",
         question="What is the temperature right now in each monitored area, and is it inside the allowed range?",
         base="""SELECT d.monitored_location, d.device_id, f.event_ts, f.temperature_c, f.humidity_pct,
                        f.allowed_min_c, f.allowed_max_c, f.excursion_flag
                 FROM trc.fact_telemetry f JOIN trc.dim_device d USING (device_key)
                 WHERE f.area_type <> 'In transit'
                 QUALIFY row_number() OVER (PARTITION BY f.device_key ORDER BY f.event_ts DESC) = 1 ORDER BY 1, 2""",
         optimized="""SELECT d.monitored_location, d.device_id, h.hour_ts, h.avg_temp_c, h.avg_humidity_pct, h.excursion_readings
                      FROM trc.agg_thermal_hourly h JOIN trc.dim_device d USING (device_key) WHERE h.area_type <> 'In transit'
                      QUALIFY row_number() OVER (PARTITION BY h.device_key ORDER BY h.hour_ts DESC) = 1 ORDER BY 1, 2"""),
]

# negative test: a deliberately wrong column name, so the error rate panel is exercised
BROKEN_QUERY = dict(name="T99_negative_test", widget="(negative test)", stakeholder="-", olap="-", question="-",
                    base="SELECT carrier_nam, avg(otif_flag) FROM trc.fact_shipment_coldchain GROUP BY 1")
