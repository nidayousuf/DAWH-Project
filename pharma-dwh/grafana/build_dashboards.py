"""Generates the Grafana dashboard JSON files (provisioned automatically at start-up).
Run: python grafana/build_dashboards.py"""
import json
from pathlib import Path

OUT = Path(__file__).parent / "dashboards"
DS = {"type": "grafana-postgresql-datasource", "uid": "pharma-pg"}
_id = [0]

LABEL_FILTER = "refresh_label IN (${refresh_label:sqlstring})"


def target(sql, fmt="table", ref="A"):
    return {"refId": ref, "datasource": DS, "rawQuery": True, "editorMode": "code",
            "format": fmt, "rawSql": sql}


def panel(ptype, title, sql, x, y, w, h, desc="", unit=None, options=None, fmt="table",
          overrides=None, decimals=None, thresholds=None, extra_targets=None, field_cfg=None):
    _id[0] += 1
    defaults = {"color": {"mode": "palette-classic"}}
    if unit:
        defaults["unit"] = unit
    if decimals is not None:
        defaults["decimals"] = decimals
    if thresholds:
        defaults["thresholds"] = {"mode": "absolute", "steps": thresholds}
        defaults["color"] = {"mode": "thresholds"}
    if field_cfg:
        defaults.update(field_cfg)
    targets = [target(sql, fmt)] + (extra_targets or [])
    return {"id": _id[0], "type": ptype, "title": title, "description": desc,
            "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": targets, "options": options or {},
            "fieldConfig": {"defaults": defaults, "overrides": overrides or []}}


def stat(title, sql, x, y, w=4, h=4, unit=None, desc="", decimals=None, thresholds=None):
    return panel("stat", title, sql, x, y, w, h, desc, unit,
                 {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                  "colorMode": "background" if thresholds else "value", "graphMode": "none",
                  "textMode": "value_and_name" if False else "auto"},
                 decimals=decimals, thresholds=thresholds)


def bar(title, sql, x, y, w, h, horizontal=False, unit=None, desc="", stacking="none",
        xfield=None):
    opts = {"orientation": "horizontal" if horizontal else "vertical", "showValue": "auto",
            "stacking": stacking, "legend": {"displayMode": "list", "placement": "bottom",
                                              "showLegend": True},
            "xTickLabelRotation": 0 if horizontal else -30, "barWidth": 0.8, "groupWidth": 0.7}
    if xfield:
        opts["xField"] = xfield
    return panel("barchart", title, sql, x, y, w, h, desc, unit, opts)


def ts(title, sql, x, y, w, h, unit=None, desc=""):
    return panel("timeseries", title, sql, x, y, w, h, desc, unit,
                 {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                  "tooltip": {"mode": "multi"}}, fmt="time_series",
                 field_cfg={"custom": {"drawStyle": "line", "lineWidth": 2, "pointSize": 4,
                                       "showPoints": "always", "fillOpacity": 10}})


def table(title, sql, x, y, w, h, desc=""):
    return panel("table", title, sql, x, y, w, h, desc, None,
                 {"showHeader": True, "cellHeight": "sm"})


def pie(title, sql, x, y, w, h, desc="", unit=None):
    return panel("piechart", title, sql, x, y, w, h, desc, unit,
                 {"pieType": "donut", "reduceOptions": {"calcs": ["lastNotNull"], "values": True},
                  "legend": {"displayMode": "table", "placement": "right", "values": ["percent", "value"]},
                  "displayLabels": ["percent"]})


def text(content, x, y, w, h):
    _id[0] += 1
    return {"id": _id[0], "type": "text", "title": "", "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "options": {"mode": "markdown", "content": content}}


def label_var(table_name):
    return {"name": "refresh_label", "label": "Refresh", "type": "query", "datasource": DS,
            "query": f"SELECT DISTINCT refresh_label FROM meta.{table_name} WHERE refresh_label IS NOT NULL ORDER BY 1",
            "refresh": 2, "multi": True, "includeAll": True, "current": {"text": "All", "value": "$__all"},
            "definition": "", "sort": 1}


def dashboard(uid, title, panels, variables=None, refresh="10s", desc=""):
    return {"uid": uid, "title": title, "description": desc, "tags": ["pharma_dwh", "data-engineering"],
            "timezone": "browser", "schemaVersion": 39, "version": 1, "refresh": refresh,
            "time": {"from": "now-24h", "to": "now"}, "editable": True,
            "templating": {"list": variables or []}, "panels": panels,
            "links": [{"title": "All Pharma DWH dashboards", "type": "dashboards", "tags": ["pharma_dwh"],
                       "asDropdown": True}]}


GREEN_RED = [{"color": "red", "value": None}, {"color": "orange", "value": 90},
             {"color": "green", "value": 99}]

# --------------------------------------------------------------------------- 1 BATCH
_id[0] = 0
B = "meta.batch_ingestion_log"
batch = dashboard("dwh-batch", "1 - Batch Ingestion (Excel/CSV -> Staging)", [
    text("**Batch ingestion** - every file dropped in `data/landing` is picked up by the "
         "file-watcher, posted to the ingestion API, validated and COPY-loaded into Postgres "
         "staging. One row per load in `meta.batch_ingestion_log`.", 0, 0, 24, 2),
    stat("Batch Success Rate", f"SELECT 100.0*count(*) FILTER (WHERE status IN ('SUCCESS','PARTIAL'))/NULLIF(count(*),0) FROM {B} WHERE {LABEL_FILTER} AND status<>'RUNNING'",
         0, 2, 4, 4, "percent", "Successful runs / total attempted runs x 100 (PARTIAL = finished, some rows rejected)", 1, GREEN_RED),
    stat("Batches run", f"SELECT count(*) FROM {B} WHERE {LABEL_FILTER}", 4, 2, 4, 4),
    stat("Rows processed", f"SELECT sum(rows_read) FROM {B} WHERE {LABEL_FILTER}", 8, 2, 4, 4, "short"),
    stat("Rows loaded", f"SELECT sum(rows_loaded) FROM {B} WHERE {LABEL_FILTER}", 12, 2, 4, 4, "short"),
    stat("Rows rejected", f"SELECT sum(rows_rejected) FROM {B} WHERE {LABEL_FILTER}", 16, 2, 4, 4, "short",
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}]),
    stat("Total load time", f"SELECT sum(duration_seconds) FROM {B} WHERE {LABEL_FILTER}", 20, 2, 4, 4, "s", decimals=1),
    bar("Batch Load Duration (s) per source file", f"""SELECT regexp_replace(file_name,'(__.*)?\\.csv$','') || ' [' || refresh_label || ']' AS file,
            read_seconds AS "read", validate_seconds AS "validate", insert_seconds AS "insert"
         FROM {B} WHERE {LABEL_FILTER} AND status<>'RUNNING' ORDER BY duration_seconds DESC""",
        0, 6, 12, 11, True, "s", "Timestamp_end - Timestamp_start per file, split into read / validate / insert phases",
        "normal"),
    bar("Rows Processed per Batch (len(df))", f"""SELECT regexp_replace(file_name,'(__.*)?\\.csv$','') || ' [' || refresh_label || ']' AS file,
            rows_loaded AS loaded, rows_rejected AS rejected, rows_skipped AS skipped
         FROM {B} WHERE {LABEL_FILTER} AND status<>'RUNNING' ORDER BY rows_read DESC""",
        12, 6, 12, 11, True, "short", "Rows read from each file, split into loaded / rejected / skipped (already staged)", "normal"),
    bar("Throughput (rows/second) per load", f"""SELECT source_key || ' [' || refresh_label || ']' AS load, rows_per_second
         FROM {B} WHERE {LABEL_FILTER} AND status<>'RUNNING' ORDER BY batch_id""", 0, 17, 12, 9, False, "short"),
    pie("Rejected rows by validation rule", f"""SELECT reason, count(*) FROM meta.rejected_records
         WHERE channel='batch' AND batch_id IN (SELECT batch_id FROM {B} WHERE {LABEL_FILTER}) GROUP BY 1""",
        12, 17, 12, 9, "price > 0, valid dates, non-null SKU, duplicates ..."),
    table("Batch load log", f"""SELECT batch_id, refresh_label, file_name, status, rows_read, rows_loaded,
            rows_rejected, rows_skipped, duration_seconds, rows_per_second, triggered_by, started_at, error_message
         FROM {B} WHERE {LABEL_FILTER} ORDER BY batch_id DESC""", 0, 26, 24, 10),
], [label_var("batch_ingestion_log")])

# --------------------------------------------------------------------------- 2 STREAM
_id[0] = 0
S = "meta.stream_metrics"
SF = "run_label IN (${run_label:sqlstring})"
run_var = {"name": "run_label", "label": "Stream run", "type": "query", "datasource": DS,
           "query": f"SELECT DISTINCT run_label FROM {S} ORDER BY 1", "refresh": 2, "multi": True,
           "includeAll": True, "current": {"text": "All", "value": "$__all"}, "sort": 1}
stream = dashboard("dwh-stream", "2 - Streaming Ingestion (IoT micro-batches)", [
    text("**Streaming ingestion** - the stream simulator emits sensor readings in micro-batches "
         "to `POST /ingest/stream`. Latency = DB insert timestamp - source row creation "
         "timestamp. One row per micro-batch window in `meta.stream_metrics`.", 0, 0, 24, 2),
    stat("Stream Throughput (events/s)", f"""SELECT sum(events_loaded)/NULLIF(extract(epoch FROM max(window_end)-min(window_start)),0)
         FROM {S} WHERE {SF}""", 0, 2, 5, 4, "short", "Total records ingested / total stream duration (s)", 1),
    stat("Events ingested", f"SELECT sum(events_loaded) FROM {S} WHERE {SF}", 5, 2, 5, 4, "short"),
    stat("Avg end-to-end latency", f"SELECT avg(avg_latency_sec) FROM {S} WHERE {SF}", 10, 2, 5, 4, "s", decimals=3,
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 2}, {"color": "red", "value": 5}]),
    stat("Malformed / dropped", f"SELECT sum(events_malformed) FROM {S} WHERE {SF}", 15, 2, 4, 4, "short",
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}]),
    stat("Drop rate", f"SELECT 100.0*sum(events_malformed)/NULLIF(sum(events_received),0) FROM {S} WHERE {SF}",
         19, 2, 5, 4, "percent", decimals=2),
    ts("Stream Throughput (events/second) over the run", f"""SELECT window_end AS time, run_label AS metric, throughput_eps
         FROM {S} WHERE {SF} AND $__timeFilter(window_end) ORDER BY 1""", 0, 6, 24, 9, "short",
       "Flat line = stable pipeline; dips = back-pressure"),
    ts("End-to-End Latency (s): average and p95 per window", f"""SELECT window_end AS time, avg_latency_sec AS "avg latency", p95_latency_sec AS "p95 latency"
         FROM {S} WHERE {SF} AND $__timeFilter(window_end) ORDER BY 1""", 0, 15, 16, 9, "s"),
    bar("Malformed records per run", f"""SELECT run_label, sum(events_malformed) AS malformed, sum(events_loaded) AS loaded
         FROM {S} WHERE {SF} GROUP BY 1 ORDER BY 1""", 16, 15, 8, 9, False, "short"),
    table("Rejected stream events (dead-letter)", """SELECT rejected_at, record_key, reason FROM meta.rejected_records
         WHERE channel='stream' ORDER BY reject_id DESC LIMIT 200""", 0, 24, 24, 8),
], [run_var], refresh="5s")
stream["time"] = {"from": "now-1h", "to": "now"}

# --------------------------------------------------------------------------- 3 STORAGE
_id[0] = 0
M = "meta.storage_metrics"
LAST = f"captured_at = (SELECT max(captured_at) FROM {M})"
storage = dashboard("dwh-storage", "3 - Storage & Staging Layer", [
    text("**Storage** - captured after every refresh: `COUNT(*)` per table, physical size "
         "(`pg_total_relation_size`, `os.path.getsize`) and date coverage (MAX - MIN date, "
         "distinct year-months).", 0, 0, 24, 2),
    stat("Rows in staging (ODS)", f"SELECT sum(row_count) FROM {M} WHERE {LAST} AND layer='staging'", 0, 2, 5, 4, "short"),
    stat("Rows in SDI star schema", f"SELECT sum(row_count) FROM {M} WHERE {LAST} AND layer LIKE 'mart%'", 5, 2, 5, 4, "short"),
    stat("Postgres footprint", f"SELECT size_mb FROM {M} WHERE {LAST} AND object_name LIKE 'Postgres database%'", 10, 2, 5, 4, "decmbytes", decimals=1),
    stat("DuckDB mart file", f"SELECT size_mb FROM {M} WHERE {LAST} AND object_name LIKE 'DuckDB%'", 15, 2, 4, 4, "decmbytes", decimals=1),
    stat("Sales date coverage (days)", f"SELECT date_span_days FROM {M} WHERE {LAST} AND object_name='stg.pharmacy_sales'", 19, 2, 5, 4, "short",
         "MAX(sales_date) - MIN(sales_date); 2023-2025 history = ~1,065 days, grows with each refresh"),
    pie("Storage breakdown - % of staged rows by source domain", f"""SELECT source_domain, row_count FROM {M}
         WHERE {LAST} AND layer='staging'""", 0, 6, 12, 10),
    bar("Storage footprint (MB) by source domain", f"""SELECT source_domain, size_mb FROM {M}
         WHERE {LAST} AND layer='staging' ORDER BY size_mb DESC""", 12, 6, 12, 10, True, "decmbytes"),
    bar("Table row count growth across refreshes (staging)", f"""SELECT refresh_label, sum(row_count) FILTER (WHERE source_domain='Pharmacy sales') AS "Pharmacy sales",
            sum(row_count) FILTER (WHERE source_domain='Warehouse') AS "Warehouse",
            sum(row_count) FILTER (WHERE source_domain='IoT telemetry') AS "IoT telemetry",
            sum(row_count) FILTER (WHERE source_domain='Hospital demand') AS "Hospital demand"
         FROM {M} m WHERE layer='staging' AND captured_at = (SELECT max(captured_at) FROM {M} x WHERE x.refresh_label=m.refresh_label)
         GROUP BY 1 ORDER BY min(captured_at)""", 0, 16, 12, 9, False, "short"),
    bar("SDI mart rows by table", f"""SELECT object_name, row_count FROM {M} WHERE {LAST} AND layer LIKE 'mart%' ORDER BY row_count DESC""",
        12, 16, 12, 9, True, "short"),
    table("Date Coverage Span check (2023 -> latest refresh)", f"""SELECT object_name, min_date, max_date, date_span_days,
            distinct_months, CASE WHEN min_date <= '2023-02-01' AND distinct_months >= 36 THEN 'OK - full 2023-2025 coverage' ELSE 'CHECK' END AS coverage
         FROM {M} WHERE {LAST} AND min_date IS NOT NULL ORDER BY object_name""", 0, 25, 24, 9),
], refresh="30s")

# --------------------------------------------------------------------------- 4 QUERY
_id[0] = 0
Q = "meta.query_log"
query = dashboard("dwh-query", "4 - Analytical Query Layer & Optimisation", [
    text("**Query layer** - every dashboard widget's SQL is run against the star schema "
         "(*base_star*) and against the pre-aggregated summary tables (*optimized_aggregate*), "
         "timed with a `time.perf_counter()` wrapper and logged to `meta.query_log`.", 0, 0, 24, 2),
    stat("Queries executed", f"SELECT count(*) FROM {Q} WHERE {LABEL_FILTER}", 0, 2, 5, 4, "short"),
    stat("Query Error Rate", f"SELECT 100.0*count(*) FILTER (WHERE status='FAILED')/NULLIF(count(*),0) FROM {Q} WHERE {LABEL_FILTER}",
         5, 2, 5, 4, "percent", "Failed / total executed x 100 (includes one deliberate negative test)", 2,
         [{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 5}]),
    stat("Avg execution time", f"SELECT avg(duration_ms) FROM {Q} WHERE {LABEL_FILTER} AND status='SUCCESS'", 10, 2, 5, 4, "ms", decimals=2),
    stat("p95 execution time", f"SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) FROM {Q} WHERE {LABEL_FILTER} AND status='SUCCESS'",
         15, 2, 4, 4, "ms", decimals=2,
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 500}, {"color": "red", "value": 1000}]),
    stat("Speed-up from aggregates", f"""SELECT avg(duration_ms) FILTER (WHERE query_variant='base_star')/NULLIF(avg(duration_ms) FILTER (WHERE query_variant='optimized_aggregate'),0)
         FROM {Q} WHERE {LABEL_FILTER} AND status='SUCCESS' AND query_name IN (SELECT query_name FROM {Q} WHERE query_variant='optimized_aggregate')""",
         19, 2, 5, 4, "x", decimals=1),
    bar("Average Query Execution Time (ms) per dashboard widget", f"""SELECT query_name,
            avg(duration_ms) FILTER (WHERE query_variant='base_star') AS "star schema",
            avg(duration_ms) FILTER (WHERE query_variant='optimized_aggregate') AS "pre-aggregated"
         FROM {Q} WHERE {LABEL_FILTER} AND status='SUCCESS' GROUP BY 1 ORDER BY 1""", 0, 6, 24, 11, False, "ms"),
    bar("Daily Active Query Count", f"""SELECT to_char(executed_at,'YYYY-MM-DD') AS day, count(*) FILTER (WHERE status='SUCCESS') AS succeeded,
            count(*) FILTER (WHERE status='FAILED') AS failed FROM {Q} WHERE {LABEL_FILTER} GROUP BY 1 ORDER BY 1""",
        0, 17, 8, 9, False, "short", stacking="normal"),
    bar("Execution time by refresh (data volume effect)", f"""SELECT refresh_label, avg(duration_ms) AS avg_ms,
            max(duration_ms) AS max_ms FROM {Q} WHERE status='SUCCESS' GROUP BY 1 ORDER BY 1""", 8, 17, 8, 9, False, "ms"),
    table("Failed queries", f"""SELECT executed_at, query_name, widget, error_message FROM {Q}
         WHERE status='FAILED' AND {LABEL_FILTER} ORDER BY executed_at DESC""", 16, 17, 8, 9),
], [label_var("query_log")], refresh="30s")

# --------------------------------------------------------------------------- 0 OVERVIEW
_id[0] = 0
overview = dashboard("dwh-overview", "0 - DE Observability (overview)", [
    text("## Pharma Cold-Chain DWH - Data Engineering Observability\n"
         "Pipeline: **Generator -> Landing -> File-watcher -> Ingestion API -> Postgres ODS -> "
         "DuckDB SDI star schema -> Postgres `sdi` -> Power BI**, orchestrated by Airflow.\n\n"
         "Open the four detail dashboards from the *All Pharma DWH dashboards* menu (top right).", 0, 0, 24, 4),
    stat("Batch success rate", f"SELECT 100.0*count(*) FILTER (WHERE status IN ('SUCCESS','PARTIAL'))/NULLIF(count(*),0) FROM {B} WHERE status<>'RUNNING'",
         0, 4, 6, 4, "percent", decimals=1, thresholds=GREEN_RED),
    stat("Stream throughput (eps)", f"SELECT sum(events_loaded)/NULLIF(extract(epoch FROM max(window_end)-min(window_start)),0) FROM {S}",
         6, 4, 6, 4, "short", decimals=1),
    stat("Rows in ODS", f"SELECT sum(row_count) FROM {M} WHERE {LAST} AND layer='staging'", 12, 4, 6, 4, "short"),
    stat("Avg query time", f"SELECT avg(duration_ms) FROM {Q} WHERE status='SUCCESS'", 18, 4, 6, 4, "ms", decimals=2),
    table("Mart refresh history", """SELECT refresh_label, object_name, rows_before, rows_after, rows_inserted, status, finished_at
         FROM meta.mart_refresh_log WHERE object_name LIKE 'sdi.fact%' OR object_name='BI refresh signal'
         ORDER BY refresh_id DESC""", 0, 8, 24, 10),
], refresh="10s")

# --------------------------------------------------------------------------- 5 INVENTORY MART (Phase 2)
_id[0] = 0
LL = "meta.inv_load_log"
LASTLOAD = f"load_id = (SELECT max(load_id) FROM {LL})"
IM = "meta.inv_storage_metrics"
LASTI = f"captured_at = (SELECT max(captured_at) FROM {IM})"
IQ = "meta.inv_query_log"
inventory = dashboard("dwh-inventory", "5 - Inventory Mart (Phase 2): refresh, storage & query layer", [
    text("**Inventory, Expiry & Replenishment mart** - the Phase 2 pipeline (`inv_00_master_pipeline`). Each refresh moves the *as-of date* "
         "forward and loads the daily snapshots, deliveries and manufacturing milestones up to that date. Sources: "
         "`meta.inv_load_log`, `meta.inv_storage_metrics`, `meta.inv_query_log`, `meta.mart_refresh_log`.", 0, 0, 24, 2),
    stat("Data through (as-of date)", f"SELECT to_char(as_of, 'DD Mon YYYY') FROM {LL} WHERE {LASTLOAD}", 0, 2, 4, 4, None,
         "Newest daily snapshot loaded; moves forward after every refresh"),
    stat("Snapshot rows in DWH", f"SELECT snapshot_rows FROM {LL} WHERE {LASTLOAD}", 4, 2, 4, 4, "short"),
    stat("Delivered lines", f"SELECT delivery_lines FROM {LL} WHERE {LASTLOAD}", 8, 2, 4, 4, "short"),
    stat("Open manufacturing orders", f"SELECT open_orders FROM {LL} WHERE {LASTLOAD}", 12, 2, 4, 4, "short",
         "Orders placed but not yet released on the as-of date (accumulating snapshot)"),
    stat("Stockout pairs", f"SELECT pairs_stockout FROM {LL} WHERE {LASTLOAD}", 16, 2, 4, 4, "short",
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 10}, {"color": "red", "value": 25}]),
    stat("FEFO compliance %", f"SELECT fefo_compliance_pct FROM {LL} WHERE {LASTLOAD}", 20, 2, 4, 4, "percent", decimals=1),
    table("What each refresh added", f"""SELECT refresh_label AS refresh, as_of AS "as-of date", new_snapshot_days AS "new snapshot days",
            new_snapshot_rows AS "new snapshot rows", delivery_lines AS "delivered lines", in_transit_lines AS "in transit",
            manufacturing_orders AS orders, open_orders AS "open orders", executed_at FROM {LL} ORDER BY load_id""", 0, 6, 24, 7),
    bar("Stock status of warehouse-medicine pairs after each refresh", f"""SELECT refresh_label, pairs_stockout AS "Stockout",
            pairs_at_risk AS "Stockout risk", pairs_healthy AS "Healthy", pairs_overstock AS "Overstock" FROM {LL} ORDER BY load_id""",
        0, 13, 12, 9, False, "short", stacking="normal"),
    bar("Expiry exposure and suggestions after each refresh (packs)", f"""SELECT refresh_label, projected_expiry_packs AS "Projected expiry",
            suggested_order_packs AS "Suggested order", suggested_transfer_packs AS "Suggested transfer" FROM {LL} ORDER BY load_id""",
        12, 13, 12, 9, False, "short"),
    bar("Rows added per refresh by table", """SELECT refresh_label, sum(rows_inserted) FILTER (WHERE object_name='inv.fact_inventory_snapshot') AS "Inventory snapshot",
            sum(rows_inserted) FILTER (WHERE object_name='inv.fact_delivery') AS "Delivery", sum(rows_inserted) FILTER (WHERE object_name='inv.fact_manufacturing') AS "Manufacturing"
         FROM meta.mart_refresh_log WHERE mart='INV' AND object_name LIKE 'inv.fact%' GROUP BY 1 ORDER BY min(refresh_id)""", 0, 22, 12, 9, False, "short"),
    table("Mart refresh history (INV)", """SELECT refresh_label, object_name, rows_before, rows_after, rows_inserted, duration_seconds, status, finished_at
         FROM meta.mart_refresh_log WHERE mart='INV' ORDER BY refresh_id DESC LIMIT 60""", 12, 22, 12, 9),
    stat("Rows in INV mart", f"SELECT sum(row_count) FROM {IM} WHERE {LASTI} AND layer LIKE 'inv_%'", 0, 31, 6, 4, "short"),
    stat("DuckDB file (all marts)", f"SELECT size_mb FROM {IM} WHERE {LASTI} AND layer='file'", 6, 31, 6, 4, "decmbytes", decimals=1),
    stat("Snapshot date coverage (days)", f"SELECT date_span_days FROM {IM} WHERE {LASTI} AND object_name='inv.fact_inventory_snapshot'", 12, 31, 6, 4, "short",
         "MAX(snapshot date) - MIN(snapshot date); grows with each refresh"),
    stat("Snapshot fact size (MB)", f"SELECT size_mb FROM {IM} WHERE {LASTI} AND object_name='inv.fact_inventory_snapshot'", 18, 31, 6, 4, "decmbytes", decimals=1,
         desc="Postgres size including its monthly partitions"),
    bar("INV mart rows by table", f"SELECT object_name, row_count FROM {IM} WHERE {LASTI} AND layer LIKE 'inv_%' ORDER BY row_count DESC", 0, 35, 12, 10, True, "short"),
    table("Date coverage of the facts and summary tables", f"""SELECT object_name, min_date, max_date, date_span_days, distinct_months
         FROM {IM} WHERE {LASTI} AND min_date IS NOT NULL ORDER BY object_name""", 12, 35, 12, 10),
    stat("Queries executed", f"SELECT count(*) FROM {IQ} WHERE {LABEL_FILTER}", 0, 45, 5, 4, "short"),
    stat("Query Error Rate", f"SELECT 100.0*count(*) FILTER (WHERE status='FAILED')/NULLIF(count(*),0) FROM {IQ} WHERE {LABEL_FILTER}", 5, 45, 5, 4, "percent",
         "Failed / total executed x 100 (includes one deliberate negative test)", 2,
         [{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 10}]),
    stat("Avg execution time", f"SELECT avg(duration_ms) FROM {IQ} WHERE {LABEL_FILTER} AND status='SUCCESS'", 10, 45, 5, 4, "ms", decimals=2),
    stat("p95 execution time", f"SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) FROM {IQ} WHERE {LABEL_FILTER} AND status='SUCCESS'", 15, 45, 4, 4, "ms", decimals=2),
    stat("Speed-up from the summary table", f"""SELECT avg(duration_ms) FILTER (WHERE query_variant='base_star')/NULLIF(avg(duration_ms) FILTER (WHERE query_variant='optimized_aggregate'),0)
         FROM {IQ} WHERE {LABEL_FILTER} AND status='SUCCESS' AND query_name IN (SELECT query_name FROM {IQ} WHERE query_variant='optimized_aggregate')""", 19, 45, 5, 4, "x", decimals=1,
         desc="Average time of the lot-level (base) query / the same question answered from inv.agg_stock_daily"),
    bar("Average Query Execution Time (ms) per dashboard widget", f"""SELECT query_name, avg(duration_ms) FILTER (WHERE query_variant='base_star') AS "lot-level fact",
            avg(duration_ms) FILTER (WHERE query_variant='optimized_aggregate') AS "summary table" FROM {IQ}
         WHERE {LABEL_FILTER} AND status='SUCCESS' GROUP BY 1 ORDER BY 1""", 0, 49, 16, 10, False, "ms"),
    table("Failed queries", f"""SELECT executed_at, query_name, widget, error_message FROM {IQ} WHERE status='FAILED' AND {LABEL_FILTER} ORDER BY executed_at DESC""", 16, 49, 8, 10),
], [label_var("inv_query_log")], refresh="30s")

# --------------------------------------------------------------------------- 6 LIVE STOCK MONITOR (Phase 2)
_id[0] = 0
A = "inv.agg_stock_daily a"
LATEST = "a.snapshot_datekey = (SELECT max(snapshot_datekey) FROM inv.agg_stock_daily)"
def status_count(status):
    return f"SELECT count(*) FROM {A} WHERE {LATEST} AND a.stock_status = '{status}'"
live = dashboard("dwh-live-stock", "6 - Live Stock Monitor: stockout vs overstock (Phase 2)", [
    text("**Regional warehouse stockout vs overstock**, read straight from PostgreSQL and refreshed every 10 seconds. It always shows "
         "the newest daily snapshot in the mart, so a new load appears here without any manual refresh. A *pair* is one medicine in one warehouse.", 0, 0, 24, 2),
    stat("Newest snapshot", "SELECT to_char(to_date(max(snapshot_datekey)::text, 'YYYYMMDD'), 'DD Mon YYYY') FROM inv.agg_stock_daily", 0, 2, 4, 4),
    stat("Last load finished", f"SELECT to_char(max(executed_at), 'DD Mon HH24:MI') || ' UTC' FROM {LL}", 4, 2, 4, 4),
    stat("Stockout pairs", status_count("Stockout"), 8, 2, 4, 4, thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}]),
    stat("Stockout risk pairs", status_count("Stockout risk"), 12, 2, 4, 4, thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}]),
    stat("Healthy pairs", status_count("Healthy"), 16, 2, 4, 4, thresholds=[{"color": "green", "value": None}]),
    stat("Overstock pairs", status_count("Overstock"), 20, 2, 4, 4, thresholds=[{"color": "blue", "value": None}]),
    bar("Stockout vs overstock by warehouse (active pairs)", f"""SELECT w.warehouse_name AS warehouse,
            count(*) FILTER (WHERE a.stock_status='Stockout') AS "Stockout", count(*) FILTER (WHERE a.stock_status='Stockout risk') AS "Stockout risk",
            count(*) FILTER (WHERE a.stock_status='Healthy') AS "Healthy", count(*) FILTER (WHERE a.stock_status='Overstock') AS "Overstock"
         FROM {A} JOIN inv.dim_warehouse w USING (warehouse_key) WHERE {LATEST} GROUP BY 1 ORDER BY 1""", 0, 6, 24, 10, True, stacking="normal"),
    table("Act now: stockout and at-risk medicines", f"""SELECT w.warehouse_name AS warehouse, m.med_name AS medicine, a.stock_status AS status,
            a.qty_available AS "available", a.qty_intransit AS "in transit", a.days_ofcover AS "days of cover", m.safety_stockdays AS "safety days",
            a.qty_suggestedorder AS "suggested order" FROM {A} JOIN inv.dim_warehouse w USING (warehouse_key) JOIN inv.dim_medicine m USING (med_key)
         WHERE {LATEST} AND a.stock_status IN ('Stockout','Stockout risk') ORDER BY a.stock_status, a.days_ofcover NULLS FIRST, 1""", 0, 16, 24, 12),
], refresh="10s")
colors = {"Stockout": "red", "Stockout risk": "orange", "Healthy": "green", "Overstock": "blue"}
next(p for p in live["panels"] if p["type"] == "barchart")["fieldConfig"]["overrides"] = [
    {"matcher": {"id": "byName", "options": k}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": v}}]} for k, v in colors.items()]

# --------------------------------------------------------------------------- 7 COLD CHAIN LIVE MONITOR (Phase 3)
_id[0] = 0
T = "trc.fact_telemetry"
LASTDAY = f"(SELECT max(date_key) FROM {T})"
D30 = f"(SELECT to_char(to_date(max(date_key)::text, 'YYYYMMDD') - 29, 'YYYYMMDD')::int FROM {T})"
HEAT = {"custom": {"cellOptions": {"type": "color-background", "mode": "basic"}, "align": "center"}}
def heat_cols(n_days):
    """d13 .. d0 = the last n days of data (d0 = newest day), so the column names never change."""
    return ",\n            ".join(
        f"""COALESCE(sum(excursion_minutes) FILTER (WHERE date_key = to_char(to_date({LASTDAY}::text, 'YYYYMMDD') - {i}, 'YYYYMMDD')::int), 0) AS "d-{i}" """
        for i in range(n_days - 1, -1, -1))
coldchain = dashboard("dwh-coldchain-live", "7 - Cold Chain Live Monitor: excursions, alerts & micro-batches (Phase 3)", [
    text("**Live cold-chain monitor** (Phase 3, Traceability & Cold Chain mart). `trc_03_coldchain_microbatch` streams new sensor readings "
         "every 3 minutes, checks each one against the allowed limits of the medicines at that place (dynamic range validation), updates the "
         "hourly thermal exposure tables and raises an alert for every new excursion. This page refreshes every 10 seconds. "
         "Heatmap cells = minutes outside the allowed range (green 0, orange > 0, red >= 3 h).", 0, 0, 24, 3),
    stat("Data through (newest reading)", f"SELECT to_char(max(event_ts), 'DD Mon YYYY HH24:MI') FROM {T}", 0, 3, 4, 4),
    stat("Readings in the mart", f"SELECT count(*) FROM {T}", 4, 3, 4, 4, "short"),
    stat("Open alerts", "SELECT count(*) FROM trc.fact_excursion_event WHERE alert_status = 'Open'", 8, 3, 4, 4, "short",
         "Excursions whose device is still outside its range at its newest reading",
         thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}]),
    stat("Critical excursions (last 30 days)", f"SELECT count(*) FROM trc.fact_excursion_event WHERE severity = 'Critical' AND start_datekey >= {D30}",
         12, 3, 4, 4, "short", thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 10}]),
    stat("Time in range (last 30 days)", f"""SELECT 100.0 * (1 - sum(excursion_minutes) / NULLIF(sum(exposure_minutes), 0))
            FROM trc.agg_thermal_daily WHERE date_key >= {D30}""", 16, 3, 4, 4, "percent", decimals=2,
         thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 98}, {"color": "green", "value": 99.5}]),
    stat("Lots needing quality review", "SELECT count(*) FROM trc.fact_batch_trace WHERE quality_action = 'Quality review needed'", 20, 3, 4, 4, "short",
         "Warehouse lots over the 24-hour excursion budget (transit + storage)",
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}]),
    panel("table", "Excursion heatmap: warehouse areas x last 14 days of data (minutes outside range)", f"""SELECT location_name AS area,
            {heat_cols(14)}
         FROM trc.agg_thermal_daily WHERE location_type = 'Warehouse area' GROUP BY 1 ORDER BY 1""", 0, 7, 14, 9,
          "d-0 = newest day in the mart, d-13 = 13 days earlier", options={"showHeader": True, "cellHeight": "sm"},
          thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 180}], field_cfg=HEAT),
    panel("table", "Excursion heatmap: in-transit vehicles x last 14 days of data (minutes outside range)", f"""SELECT location_name AS vehicle,
            {heat_cols(14)}
         FROM trc.agg_thermal_daily WHERE location_type = 'In transit' GROUP BY 1 ORDER BY 1""", 14, 7, 10, 9,
          "Shock (rough handling) counts as an excursion for shipments", options={"showHeader": True, "cellHeight": "sm"},
          thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 180}], field_cfg=HEAT),
    panel("table", "Hour-of-day heatmap: excursion minutes by area type (last 90 days of data)", f"""SELECT area_type AS area, """ +
          ", ".join(f"""COALESCE(sum(excursion_minutes) FILTER (WHERE hour_key = {h}), 0) AS "{h:02d}h" """ for h in range(24)) + f"""
         FROM trc.agg_thermal_hourly WHERE date_key >= (SELECT to_char(to_date(max(date_key)::text, 'YYYYMMDD') - 89, 'YYYYMMDD')::int FROM {T})
         GROUP BY 1 ORDER BY 1""", 0, 16, 24, 5, options={"showHeader": True, "cellHeight": "sm"},
          thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 360}], field_cfg=HEAT),
    table("Latest alerts (new excursions found by the micro-batches)", """SELECT raised_at, severity, excursion_type AS excursion, location,
            start_ts AS "started", max_temp_c AS "max temp C", allowed_range AS "allowed", max_deviation_c AS "deviation C",
            round(value_at_risk_usd) AS "stock value exposed $", alert_status AS status
         FROM meta.trc_alert_log ORDER BY alert_id DESC LIMIT 25""", 0, 21, 14, 10),
    bar("Excursions per day (last 30 days of data)", f"""SELECT to_char(to_date(start_datekey::text, 'YYYYMMDD'), 'DD Mon') AS day,
            count(*) FILTER (WHERE severity = 'Critical') AS "Critical", count(*) FILTER (WHERE severity = 'Warning') AS "Warning"
         FROM trc.fact_excursion_event WHERE start_datekey >= {D30} GROUP BY start_datekey ORDER BY start_datekey""", 14, 21, 10, 10, False, "short",
        stacking="normal"),
    stat("Last micro-batch", "SELECT to_char(max(executed_at), 'DD Mon HH24:MI:SS') || ' UTC' FROM meta.trc_microbatch_log", 0, 31, 6, 4),
    stat("Readings added by the last micro-batch", "SELECT telemetry_added FROM meta.trc_microbatch_log ORDER BY run_id DESC LIMIT 1", 6, 31, 6, 4, "short"),
    stat("Micro-batch runs", "SELECT count(*) FROM meta.trc_microbatch_log", 12, 31, 6, 4, "short"),
    stat("Avg micro-batch duration", "SELECT avg(duration_seconds) FROM meta.trc_microbatch_log WHERE telemetry_added > 0", 18, 31, 6, 4, "s", decimals=1),
    bar("Readings and new alerts per micro-batch run", """SELECT run_id::text AS run, telemetry_added AS "readings loaded", new_alerts * 100 AS "new alerts (x100)"
         FROM meta.trc_microbatch_log ORDER BY run_id DESC LIMIT 30""", 0, 35, 12, 8, False, "short"),
    table("Micro-batch log", """SELECT run_id, executed_at, events_streamed AS streamed, rows_synced AS synced, telemetry_added AS loaded,
            excursion_readings_added AS "excursion readings", new_alerts AS "new alerts", data_through AS "data through", duration_seconds AS "sec", note
         FROM meta.trc_microbatch_log ORDER BY run_id DESC LIMIT 30""", 12, 35, 12, 8),
], refresh="10s")

# --------------------------------------------------------------------------- 8 TRC MART: REFRESH, STORAGE & QUERY (Phase 3)
_id[0] = 0
TL = "meta.trc_load_log"
TLAST = f"load_id = (SELECT max(load_id) FROM {TL})"
TM = "meta.trc_storage_metrics"
TLASTM = f"captured_at = (SELECT max(captured_at) FROM {TM})"
TQ = "meta.trc_query_log"
trcmart = dashboard("dwh-trc-mart", "8 - Traceability & Cold Chain Mart (Phase 3): refresh, storage & query layer", [
    text("**Traceability & Cold Chain Performance mart** - the Phase 3 pipeline (`trc_00_master_pipeline`, plus the 3-minute micro-batch "
         "`trc_03_coldchain_microbatch`). Sources: `meta.trc_load_log`, `meta.trc_storage_metrics`, `meta.trc_query_log`, `meta.mart_refresh_log`.",
         0, 0, 24, 2),
    stat("Data through", f"SELECT to_char(max(event_ts), 'DD Mon YYYY') FROM {T}", 0, 2, 4, 4),
    stat("Sensor readings", f"SELECT count(*) FROM {T}", 4, 2, 4, 4, "short"),
    stat("Excursion events", "SELECT count(*) FROM trc.fact_excursion_event", 8, 2, 4, 4, "short"),
    stat("Carrier OTIF %", "SELECT 100.0 * avg(is_otif) FROM trc.fact_shipment_coldchain", 12, 2, 4, 4, "percent", decimals=1,
         thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 85}, {"color": "green", "value": 95}]),
    stat("Validation agrees with device flags", f"SELECT 100.0 * avg(CASE WHEN flags_agree = 'Y' THEN 1 ELSE 0 END) FROM {T}", 16, 2, 4, 4, "percent",
         "Share of readings where our dynamic range check gives the same breach result as the device itself", 2),
    stat("Lots within excursion budget", "SELECT 100.0 * avg(CASE WHEN integrity_status <> 'Excursion budget exceeded' THEN 1 ELSE 0 END) FROM trc.fact_batch_trace", 20, 2, 4, 4, "percent",
         decimals=1),
    table("What each refresh added", f"""SELECT refresh_label AS refresh, as_of AS "as-of date", new_telemetry_rows AS "new readings",
            telemetry_rows AS "readings total", data_through AS "data through", excursion_events AS excursions, critical_events AS critical,
            shipment_lines AS "shipment lines", otif_pct AS "OTIF %", lots, lots_review AS "lots to review", executed_at FROM {TL} ORDER BY load_id""",
          0, 6, 24, 7),
    bar("Excursions and alerts after each refresh", f"""SELECT refresh_label, excursion_events AS "Excursions", critical_events AS "Critical",
            open_alerts AS "Open alerts", lots_review AS "Lots to review" FROM {TL} ORDER BY load_id""", 0, 13, 12, 9, False, "short"),
    bar("Rows added per refresh by table", """SELECT refresh_label, sum(rows_inserted) FILTER (WHERE object_name='trc.fact_telemetry') AS "Telemetry",
            sum(rows_inserted) FILTER (WHERE object_name='trc.fact_shipment_coldchain') AS "Shipment lines",
            sum(rows_inserted) FILTER (WHERE object_name='trc.fact_batch_trace') AS "Batch trace"
         FROM meta.mart_refresh_log WHERE mart='TRC' AND object_name LIKE 'trc.fact%' AND refresh_label <> 'micro-batch'
         GROUP BY 1 ORDER BY min(refresh_id)""", 12, 13, 12, 9, False, "short"),
    stat("Rows in TRC mart", f"SELECT sum(row_count) FROM {TM} WHERE {TLASTM} AND layer LIKE 'trc_%'", 0, 22, 6, 4, "short"),
    stat("DuckDB file (all marts)", f"SELECT size_mb FROM {TM} WHERE {TLASTM} AND layer='file'", 6, 22, 6, 4, "decmbytes", decimals=1),
    stat("Telemetry date coverage (days)", f"SELECT date_span_days FROM {TM} WHERE {TLASTM} AND object_name='trc.fact_telemetry'", 12, 22, 6, 4, "short"),
    stat("Telemetry fact size (MB)", f"SELECT size_mb FROM {TM} WHERE {TLASTM} AND object_name='trc.fact_telemetry'", 18, 22, 6, 4, "decmbytes", decimals=1,
         desc="Postgres size including its monthly partitions"),
    bar("TRC mart rows by table", f"SELECT object_name, row_count FROM {TM} WHERE {TLASTM} AND layer LIKE 'trc_%' ORDER BY row_count DESC", 0, 26, 12, 10, True, "short"),
    table("Date coverage of the facts and summary tables", f"""SELECT object_name, min_date, max_date, date_span_days, distinct_months
         FROM {TM} WHERE {TLASTM} AND min_date IS NOT NULL ORDER BY object_name""", 12, 26, 12, 10),
    stat("Queries executed", f"SELECT count(*) FROM {TQ}", 0, 36, 5, 4, "short"),
    stat("Query Error Rate", f"SELECT 100.0*count(*) FILTER (WHERE status='FAILED')/NULLIF(count(*),0) FROM {TQ}", 5, 36, 5, 4, "percent",
         "Failed / total executed x 100 (includes one deliberate negative test)", 2,
         [{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 10}]),
    stat("Avg execution time", f"SELECT avg(duration_ms) FROM {TQ} WHERE status='SUCCESS'", 10, 36, 5, 4, "ms", decimals=2),
    stat("p95 execution time", f"SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) FROM {TQ} WHERE status='SUCCESS'", 15, 36, 4, 4, "ms", decimals=2),
    stat("Speed-up from the hourly / daily tables", f"""SELECT avg(duration_ms) FILTER (WHERE query_variant='base_star')/NULLIF(avg(duration_ms) FILTER (WHERE query_variant='optimized_aggregate'),0)
         FROM {TQ} WHERE status='SUCCESS' AND query_name IN (SELECT query_name FROM {TQ} WHERE query_variant='optimized_aggregate')""", 19, 36, 5, 4, "x", decimals=1),
    bar("Average Query Execution Time (ms) per dashboard widget", f"""SELECT query_name, avg(duration_ms) FILTER (WHERE query_variant='base_star') AS "reading-level fact",
            avg(duration_ms) FILTER (WHERE query_variant='optimized_aggregate') AS "hourly / daily table" FROM {TQ}
         WHERE status='SUCCESS' GROUP BY 1 ORDER BY 1""", 0, 40, 16, 10, False, "ms"),
    table("Failed queries", f"""SELECT executed_at, query_name, widget, error_message FROM {TQ} WHERE status='FAILED' ORDER BY executed_at DESC""", 16, 40, 8, 10),
], refresh="30s")
for d in (coldchain, trcmart):
    for p in d["panels"]:
        if p["title"] in ("Data through (newest reading)", "Data through", "Last micro-batch"):
            p["options"]["reduceOptions"]["fields"] = "/.*/"
        if p["type"] == "table" and "heatmap" in p["title"]:
            p["fieldConfig"]["overrides"] = [{"matcher": {"id": "byName", "options": n},
                                              "properties": [{"id": "custom.cellOptions", "value": {"type": "auto"}}]}
                                             for n in ("area", "vehicle")]
        if p["title"] == "Excursions per day (last 30 days of data)":
            p["fieldConfig"]["overrides"] = [{"matcher": {"id": "byName", "options": k}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": v}}]}
                                             for k, v in {"Critical": "red", "Warning": "orange"}.items()]

# --------------------------------------------------------------------------- 9 ENTERPRISE DE OBSERVABILITY (Phase 4)
_id[0] = 0
RT = "meta.rt_thread_status"
TK = "meta.ent_task_log"
def tsl(title, sql, x, y, w, h, unit=None, desc=""):
    """time series in long format: columns time, metric, value"""
    return panel("timeseries", title, sql, x, y, w, h, desc, unit,
                 {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True}, "tooltip": {"mode": "multi"}},
                 fmt="time_series", field_cfg={"custom": {"drawStyle": "bars", "lineWidth": 1, "fillOpacity": 70, "stacking": {"mode": "normal"}}})
enterprise = dashboard("dwh-enterprise-de", "9 - Enterprise DE Observability: 24/7 pipeline health across all marts (Phase 4)", [
    text("**Enterprise Fact Constellation - unified data-engineering view.** 24/7 simulator (`ent_02`, 5 threads) -> file-watcher / "
         "stream API -> PostgreSQL staging -> DuckDB marts SDI, INV, TRC -> enterprise layer `ent` -> Power BI 360 dashboard. "
         "Orchestrated by `ent_00_enterprise_master` (cross-mart sensors, SLAs, retries) and `trc_03` (3-minute cold-chain micro-batches). "
         "Refreshes every 10 s.", 0, 0, 24, 3),
    stat("Generator threads alive", f"SELECT count(*) FROM {RT} WHERE status = 'RUNNING' AND last_beat > now() - interval '1 minute'", 0, 3, 3, 4, "short",
         thresholds=[{"color": "orange", "value": None}, {"color": "green", "value": 5}]),
    stat("Rows generated (last 5 min)", "SELECT coalesce(sum(rows_emitted), 0) FROM meta.rt_generator_log WHERE logged_at > now() - interval '5 minutes'", 3, 3, 3, 4, "short"),
    stat("Batch loads OK (last hour)", """SELECT 100.0 * count(*) FILTER (WHERE status IN ('SUCCESS','PARTIAL')) / NULLIF(count(*), 0)
         FROM meta.batch_ingestion_log WHERE started_at > now() - interval '1 hour' AND status <> 'RUNNING'""", 6, 3, 3, 4, "percent", decimals=1,
         thresholds=GREEN_RED),
    stat("Stream p95 latency (last 10 min)", "SELECT avg(p95_latency_sec) FROM meta.stream_metrics WHERE window_start > now() - interval '10 minutes'", 9, 3, 3, 4, "s", decimals=2),
    stat("Open cold-chain alerts", "SELECT count(*) FROM trc.fact_excursion_event WHERE alert_status = 'Open'", 12, 3, 3, 4, "short",
         thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}]),
    stat("Tasks within SLA (24 h)", f"SELECT 100.0 * avg(CASE WHEN sla_met THEN 1 ELSE 0 END) FROM {TK} WHERE sla_met IS NOT NULL AND logged_at > now() - interval '24 hours'",
         15, 3, 3, 4, "percent", decimals=1, thresholds=GREEN_RED),
    stat("Retries / failures (24 h)", f"""SELECT count(*) FILTER (WHERE state = 'up_for_retry') || ' / ' || count(*) FILTER (WHERE state = 'failed')
         FROM {TK} WHERE logged_at > now() - interval '24 hours'""", 18, 3, 3, 4),
    stat("Conformance checks passing", """SELECT count(*) FILTER (WHERE status = 'PASS') || ' / ' || count(*) FROM meta.ent_conformance_log
         WHERE checked_at = ANY (SELECT max(checked_at) FROM meta.ent_conformance_log GROUP BY check_name)""", 21, 3, 3, 4),
    table("24/7 simulator threads", f"""SELECT thread, status, round(extract(epoch FROM now() - last_beat)) AS "s since heartbeat", sim_time AS "simulated clock",
            rows_total AS "rows sent", rows_waiting AS "rows waiting", errors FROM {RT} ORDER BY thread""", 0, 7, 10, 7),
    tsl("Rows generated per minute by thread", """SELECT date_trunc('minute', logged_at) AS time, thread AS metric, sum(rows_emitted) AS value
         FROM meta.rt_generator_log WHERE $__timeFilter(logged_at) GROUP BY 1, 2 ORDER BY 1""", 10, 7, 14, 7, "short"),
    tsl("Batch files loaded per minute (file-watcher -> API)", """SELECT date_trunc('minute', started_at) AS time, source_key || ' ' || lower(status) AS metric, count(*) AS value
         FROM meta.batch_ingestion_log WHERE $__timeFilter(started_at) GROUP BY 1, 2 ORDER BY 1""", 0, 14, 12, 8, "short"),
    ts("Stream ingestion: events loaded per window and p95 latency", """SELECT window_start AS time, events_loaded AS "events loaded", p95_latency_sec * 100 AS "p95 latency (s x100)"
         FROM meta.stream_metrics WHERE $__timeFilter(window_start) ORDER BY 1""", 12, 14, 12, 8, "short"),
    table("Mart freshness (data through) vs the simulated clock", f"""SELECT mart, data_through AS "data through", fact_rows AS "fact rows",
            (SELECT max(sim_time)::date FROM {RT}) - data_through AS "days behind simulator" FROM ent.mart_freshness ORDER BY mart""", 0, 22, 10, 6),
    table("Last enterprise runs", """SELECT executed_at, run_label, medicine_months AS "medicine-months", warehouse_months AS "warehouse-months",
            checks_passed AS passed, checks_failed AS failed, sdi_through AS "SDI through", inv_through AS "INV through", trc_through AS "TRC through", status
         FROM meta.ent_run_log ORDER BY run_id DESC LIMIT 8""", 10, 22, 14, 6),
    bar("Last master run: task duration vs SLA (seconds)", f"""SELECT task_id, duration_seconds AS "duration", sla_seconds AS "SLA" FROM {TK}
         WHERE run_id = (SELECT run_id FROM {TK} WHERE dag_id = 'ent_00_enterprise_master' ORDER BY log_id DESC LIMIT 1) AND sla_seconds IS NOT NULL
         ORDER BY log_id""", 0, 28, 12, 9, True, "s"),
    table("Retries, failures and SLA misses", f"""SELECT logged_at, dag_id, task_id, state, try_number AS try, duration_seconds AS "sec", sla_seconds AS "SLA sec", note
         FROM {TK} WHERE state <> 'success' OR sla_met = false ORDER BY log_id DESC LIMIT 20""", 12, 28, 12, 9),
    table("Conformance and reconciliation checks (latest)", """SELECT DISTINCT ON (check_name) check_name AS "check", dimension, marts, bad_rows AS "bad rows", status, checked_at
         FROM meta.ent_conformance_log ORDER BY check_name, check_id DESC""", 0, 37, 12, 9),
    bar("Multi-fact query: naive join vs optimized (latest run, ms)", """SELECT variant, duration_ms AS "ms", result_check / 1000 AS "packs sold (thousands)" FROM meta.ent_query_log
         WHERE query_id IN (SELECT max(query_id) FROM meta.ent_query_log GROUP BY variant) ORDER BY duration_ms DESC""", 12, 37, 12, 9, True, "short",
        "The naive join is slower AND wrong: it multiplies sales rows by deliveries (fan-out), so packs sold is about twice the true value"),
    ts("Cold-chain micro-batches: readings loaded and new alerts", """SELECT executed_at AS time, telemetry_added AS "readings loaded", new_alerts * 100 AS "new alerts (x100)"
         FROM meta.trc_microbatch_log WHERE $__timeFilter(executed_at) ORDER BY 1""", 0, 46, 12, 8, "short"),
    bar("Storage by layer (PostgreSQL, MB)", """SELECT n.nspname AS layer, round(sum(pg_total_relation_size(c.oid)) / 1048576.0, 1) AS "MB"
         FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname IN ('stg', 'sdi', 'inv', 'trc', 'ent', 'meta') AND c.relkind IN ('r', 'm') GROUP BY 1 ORDER BY 2 DESC""", 12, 46, 6, 8, True, "decmbytes"),
    table("Rejected records (last hour)", """SELECT source_key AS source, channel, reason, count(*) AS rows FROM meta.rejected_records
         WHERE rejected_at > now() - interval '1 hour' GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 10""", 18, 46, 6, 8),
], refresh="10s")
for p in enterprise["panels"]:
    if p["title"] in ("Retries / failures (24 h)", "Conformance checks passing"):
        p["options"]["reduceOptions"]["fields"] = "/.*/"

# text values (dates) need all fields in the stat reducer; status series get fixed colours
STATUS_COLORS = {"Stockout": "red", "Stockout risk": "orange", "Healthy": "green", "Overstock": "blue"}
for d in (inventory, live):
    for p in d["panels"]:
        if p["title"] in ("Data through (as-of date)", "Newest snapshot", "Last load finished"):
            p["options"]["reduceOptions"]["fields"] = "/.*/"
        if p["title"].startswith("Stock status of warehouse-medicine pairs"):
            p["fieldConfig"]["overrides"] = [{"matcher": {"id": "byName", "options": k}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": v}}]}
                                             for k, v in STATUS_COLORS.items()]

OUT.mkdir(exist_ok=True)
for name, d in [("00_de_observability", overview), ("01_batch_ingestion", batch),
                ("02_stream_ingestion", stream), ("03_storage", storage), ("04_query_layer", query),
                    ("05_inventory_mart", inventory), ("06_live_stock_monitor", live),
                ("07_coldchain_live_monitor", coldchain), ("08_trc_mart", trcmart),
                ("09_enterprise_de_observability", enterprise)]:
    (OUT / f"{name}.json").write_text(json.dumps(d, indent=2))
    print("wrote", name)
