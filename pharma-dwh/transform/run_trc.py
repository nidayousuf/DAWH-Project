"""Builds / refreshes the Traceability & Cold Chain Performance (TRC) mart, Phase 3.

  Postgres stg.*  --(incremental sync)--------------------->  DuckDB raw.*      (files 01, 03, 04 and the 07 IoT stream)
  DuckDB raw.*    --(SQL files in transform/sql/trc)------->  DuckDB trc.* star schema
  DuckDB trc.*    --(publish)------------------------------>  Postgres trc.* (for Power BI and Grafana)

Two ways to run it:
  * full refresh (DAG trc_01): dimensions, facts and aggregates, data-quality gates, publish, load summary.
  * micro-batch (DAG trc_03, every few minutes): only the sensor readings that arrived since the last run are
    validated and added; the hourly / daily tables are rebuilt from the first new reading onward and only that
    window is re-published; new excursions are written to meta.trc_alert_log.

The IoT rows are synced by arrival time (db_inserted_at), not by load_batch_id, because streamed micro-batches
have negative batch ids. Conformed dimensions come from Phase 1 / Phase 2 (sdi, inv) and are only read.

Usage:  python -m transform.run_trc --label refresh_1
        python -m transform.run_trc --micro
"""
import argparse
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from common import db
from common.schema import SOURCES
from transform.run_sdi import DUCK_TYPES, connect as _connect, sync_raw

SQL_DIR = Path(__file__).parent / "sql" / "trc"
TRC_SOURCES = ["master", "delivery", "warehouse"]   # the IoT stream has its own sync (sync_iot)

STEPS = {"dimensions": ("00", "01", "02", "03"),
         "facts": ("10", "11", "12"),
         "aggregates": ("20", "21", "22")}

DIMS = ["dim_device", "dim_vehicle", "dim_alert", "dim_hour"]
# table -> (key column, partition column, load mode)
#   append = only new surrogate keys are copied; window = rows from the changed point onward are replaced;
#   replace = the table is rebuilt.
PUBLISH = {
    "fact_telemetry": ("telemetry_key", "date_key", "append"),
    "agg_thermal_hourly": (None, "date_key", "window"),
    "agg_thermal_daily": (None, "date_key", "window"),
    "fact_excursion_event": ("event_key", None, "replace"),
    "fact_shipment_coldchain": ("shipline_key", None, "replace"),
    "fact_batch_trace": ("trace_key", None, "replace"),
}
STAR_TABLES = DIMS + list(PUBLISH)
INDEXES = {
    "fact_telemetry": ["date_key", "device_key", "vehicle_key", "warehouse_key", "alert_key", "shipment_id", "event_ts"],
    "agg_thermal_hourly": ["date_key", "device_key", "warehouse_key", "vehicle_key", "hour_ts"],
    "agg_thermal_daily": ["date_key", "warehouse_key", "vehicle_key"],
    "fact_excursion_event": ["start_datekey", "device_key", "warehouse_key", "vehicle_key"],
    "fact_shipment_coldchain": ["dispatch_datekey", "carrier_key", "vehicle_key", "med_key", "shipment_id"],
    "fact_batch_trace": ["received_datekey", "batch_key", "med_key", "warehouse_key"],
    "dim_device": ["device_key"], "dim_vehicle": ["vehicle_key"], "dim_alert": ["alert_key"],
}
PG_TYPE = {"INTEGER": "INTEGER", "BIGINT": "BIGINT", "VARCHAR": "TEXT", "DATE": "DATE",
           "TIMESTAMP": "TIMESTAMP", "DOUBLE": "DOUBLE PRECISION", "HUGEINT": "NUMERIC",
           "BOOLEAN": "BOOLEAN", "FLOAT": "REAL"}

META_DDL = """
CREATE TABLE IF NOT EXISTS meta.trc_load_log (
    load_id BIGSERIAL PRIMARY KEY, executed_at TIMESTAMPTZ DEFAULT now(), refresh_label TEXT, as_of DATE,
    telemetry_rows BIGINT, new_telemetry_rows BIGINT, data_through TIMESTAMP, devices INT,
    excursion_readings BIGINT, excursion_events INT, critical_events INT, open_alerts INT,
    excursion_hours NUMERIC(12,1), max_value_exposed_usd NUMERIC(16,2), flags_agree_pct NUMERIC(6,2),
    shipment_lines INT, otif_pct NUMERIC(6,2), freight_cost_usd NUMERIC(16,2), freight_perpack_usd NUMERIC(10,4),
    compliance_gaps INT, lots INT, lots_intact INT, lots_review INT);
CREATE TABLE IF NOT EXISTS meta.trc_microbatch_log (
    run_id BIGSERIAL PRIMARY KEY, executed_at TIMESTAMPTZ DEFAULT now(), events_streamed INT, rows_synced INT,
    telemetry_added INT, excursion_readings_added INT, new_alerts INT, open_alerts INT,
    data_through TIMESTAMP, duration_seconds NUMERIC(10,2), status TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS meta.trc_alert_log (
    alert_id BIGSERIAL PRIMARY KEY, raised_at TIMESTAMPTZ DEFAULT now(), event_key BIGINT, device_id TEXT,
    location TEXT, excursion_type TEXT, severity TEXT, start_ts TIMESTAMP, end_ts TIMESTAMP, readings INT,
    duration_minutes NUMERIC(10,1), max_temp_c NUMERIC(6,2), allowed_range TEXT, max_deviation_c NUMERIC(6,2),
    value_at_risk_usd NUMERIC(14,2), shipment_id TEXT, alert_status TEXT);
"""


def connect():
    con = _connect()
    con.execute("CREATE SCHEMA IF NOT EXISTS trc;")
    return con


def sync_iot(con) -> int:
    """Copies the sensor readings that reached staging since the last sync (by arrival time db_inserted_at),
    skipping any reading DuckDB already has."""
    spec = SOURCES["iot"]
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("""SELECT column_name FROM information_schema.columns
                       WHERE table_schema='stg' AND table_name='iot_readings' ORDER BY ordinal_position""")
        cols = [r[0] for r in cur.fetchall() if r[0] not in ("ingested_at", "source_created_at", "db_inserted_at")]
    if not cols:
        return 0
    exists = con.execute("""SELECT count(*) FROM information_schema.tables
                            WHERE table_schema='raw' AND table_name='iot_readings'""").fetchone()[0]
    has_wm = exists and con.execute("""SELECT count(*) FROM information_schema.columns WHERE table_schema='raw'
                                       AND table_name='iot_readings' AND column_name='db_inserted_at'""").fetchone()[0]
    if exists and not has_wm:           # an older raw copy without the arrival time: rebuild it once
        con.execute("DROP TABLE raw.iot_readings")
        exists = False
    last = con.execute("SELECT max(db_inserted_at) FROM raw.iot_readings").fetchone()[0] if exists else None
    types = {}
    for c in cols:
        t = "VARCHAR"
        for group, dtype in DUCK_TYPES.items():
            if c in spec[group]:
                t = dtype
        types[c] = "BIGINT" if c == "load_batch_id" else t
    types["db_inserted_at"] = "VARCHAR"          # parsed below (it carries microseconds)
    collist = ", ".join(f'"{c}"' for c in cols)
    where = f"WHERE db_inserted_at > TIMESTAMPTZ '{last}+00' - INTERVAL '5 seconds'" if last else ""
    with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as tmp:
        path = tmp.name
    with db.pg_conn() as c, c.cursor() as cur, open(path, "w") as fh:
        cur.copy_expert(f"""COPY (SELECT {collist},
                                         to_char(db_inserted_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US') AS db_inserted_at
                                  FROM stg.iot_readings {where}) TO STDOUT WITH (FORMAT csv, HEADER true)""", fh)
    type_sql = "{" + ", ".join(f"'{k}': '{v}'" for k, v in types.items()) + "}"
    read = (f"read_csv('{path}', header=true, columns={type_sql}, "
            f"timestampformat='%Y-%m-%d %H:%M:%S')")
    select = f"SELECT * REPLACE (strptime(db_inserted_at, '%Y-%m-%d %H:%M:%S.%f') AS db_inserted_at) FROM {read} n"
    before = con.execute("SELECT count(*) FROM raw.iot_readings").fetchone()[0] if exists else 0
    if not exists:
        con.execute(f"CREATE TABLE raw.iot_readings AS {select}")
    else:
        con.execute(f"""INSERT INTO raw.iot_readings {select}
                        WHERE NOT EXISTS (SELECT 1 FROM raw.iot_readings r WHERE r.sensor_reading_id = n.sensor_reading_id)""")
    os.unlink(path)
    return con.execute("SELECT count(*) FROM raw.iot_readings").fetchone()[0] - before


def sync_all(con):
    for key in TRC_SOURCES:
        n = sync_raw(con, key)
        print(f"  synced {n:>8,} new staging rows from {key}")
    n = sync_iot(con)
    print(f"  synced {n:>8,} new sensor readings (iot)")
    return n


def _require_inv(con):
    ok = con.execute("""SELECT count(*) FROM information_schema.tables WHERE table_schema='inv'
                        AND table_name IN ('etl_asof', 'dim_medicine', 'dim_warehouse', 'dim_carrier')""").fetchone()[0] == 4
    if not ok:
        raise RuntimeError("The TRC mart reuses Phase 2's conformed dimensions: run the inventory transform first "
                           "(inv_01_inv_transform, or trc_00_master_pipeline which runs it for you).")


def _count(con, table):
    try:
        return con.execute(f"SELECT count(*) FROM trc.{table}").fetchone()[0]
    except Exception:
        return 0


def _log(label, obj, started, before, after, status="SUCCESS"):
    fin = datetime.now(timezone.utc)
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("""INSERT INTO meta.mart_refresh_log (mart, refresh_label, started_at, finished_at,
                duration_seconds, object_name, rows_before, rows_after, rows_inserted, status)
                VALUES ('TRC',%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (label, started, fin, (fin - started).total_seconds(), obj, before, after, after - before, status))


def build(con, label, step=None, quiet=False):
    """Runs the SQL files of one step (dimensions / facts / aggregates) or all of them."""
    _require_inv(con)
    prefixes = STEPS[step] if step else tuple(p for v in STEPS.values() for p in v)
    files = [f for f in sorted(SQL_DIR.glob("*.sql")) if f.name[:2] in prefixes]
    tables = [t for t in STAR_TABLES
              if step is None
              or (step == "dimensions" and t.startswith("dim_"))
              or (step == "facts" and t.startswith("fact_"))
              or (step == "aggregates" and (t.startswith("agg_") or t == "fact_excursion_event"))]
    before = {t: _count(con, t) for t in tables}
    start = datetime.now(timezone.utc)
    for sql_file in files:
        t = time.perf_counter()
        con.execute(sql_file.read_text())
        if not quiet:
            print(f"  {sql_file.name:34s} {time.perf_counter() - t:6.2f}s")
    if not quiet:
        for t in tables:
            _log(label, f"trc.{t}", start, before[t], _count(con, t))


def quality_checks(con):
    """Post-load data-quality gates. Raises (fails the Airflow task) if any check fails."""
    checks = {
        "every valid staged reading is in the telemetry fact (once)":
            """SELECT (SELECT count(*) FROM trc.fact_telemetry)
                    = (SELECT count(DISTINCT sensor_reading_id) FROM raw.iot_readings
                       WHERE device_id IS NOT NULL AND trim(device_id) <> '' AND temperature_c IS NOT NULL)""",
        "reading id is unique in the telemetry fact":
            "SELECT count(*) = count(DISTINCT reading_id) FROM trc.fact_telemetry",
        "no missing device or alert keys":
            "SELECT count(*) = 0 FROM trc.fact_telemetry WHERE device_key < 0 OR alert_key IS NULL",
        "warehouse readings have a warehouse; shipment readings have a vehicle when the shipment is known":
            """SELECT (SELECT count(*) FROM trc.fact_telemetry WHERE area_type <> 'In transit' AND warehouse_key <= 0)
                    + (SELECT count(*) FROM trc.fact_telemetry f JOIN trc.shipment_profile s USING (shipment_id)
                       WHERE f.area_type = 'In transit' AND f.vehicle_key <= 0) = 0""",
        "every reading has allowed limits (min < max)":
            "SELECT count(*) = 0 FROM trc.fact_telemetry WHERE allowed_min_c IS NULL OR allowed_max_c IS NULL OR allowed_min_c >= allowed_max_c",
        "excursion flag matches the deviation and the limits":
            """SELECT count(*) = 0 FROM trc.fact_telemetry f JOIN trc.dim_alert a USING (alert_key)
               WHERE (a.temp_breach = 'Y') <> (f.temp_deviation_c > 0) OR a.is_excursion <> f.excursion_flag""",
        "hourly table holds every reading exactly once":
            "SELECT (SELECT sum(readings) FROM trc.agg_thermal_hourly) = (SELECT count(*) FROM trc.fact_telemetry)",
        "daily table holds every reading exactly once":
            "SELECT (SELECT sum(readings) FROM trc.agg_thermal_daily) = (SELECT count(*) FROM trc.fact_telemetry)",
        "excursion events cover every excursion reading":
            """SELECT (SELECT COALESCE(sum(readings), 0) FROM trc.fact_excursion_event)
                    = (SELECT count(*) FROM trc.fact_telemetry WHERE excursion_flag = 'Y')""",
        "shipment fact has the same lines as Phase 2's delivery fact":
            "SELECT (SELECT count(*) FROM trc.fact_shipment_coldchain) = (SELECT count(*) FROM inv.fact_delivery)",
        "batch trace has one row per warehouse lot seen by the as-of date":
            """SELECT (SELECT count(*) FROM trc.fact_batch_trace)
                    = (SELECT count(DISTINCT warehouse_lot_id) FROM raw.warehouse_snapshot s, inv.etl_asof a WHERE s.snapshot_date <= a.as_of)""",
        "conformed keys exist in the Phase 1 / Phase 2 dimensions":
            """SELECT (SELECT count(*) FROM trc.fact_shipment_coldchain f WHERE NOT EXISTS (SELECT 1 FROM inv.dim_medicine m WHERE m.med_key = f.med_key))
                    + (SELECT count(*) FROM trc.fact_telemetry f WHERE f.date_key NOT IN (SELECT date_key FROM sdi.dim_date))
                    + (SELECT count(*) FROM trc.fact_batch_trace f WHERE NOT EXISTS (SELECT 1 FROM inv.dim_warehouse w WHERE w.warehouse_key = f.warehouse_key)) = 0""",
        "time in range is between 0 and 100 %":
            "SELECT count(*) = 0 FROM trc.agg_thermal_daily WHERE time_in_range_pct < 0 OR time_in_range_pct > 100",
    }
    failed = []
    for name, sql in checks.items():
        ok = bool(con.execute(sql).fetchone()[0])
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
        if not ok:
            failed.append(name)
    agree = con.execute("SELECT round(100.0 * avg(CASE WHEN flags_agree = 'Y' THEN 1 ELSE 0 END), 2) FROM trc.fact_telemetry").fetchone()[0]
    print(f"  [INFO] our dynamic validation agrees with the device's own breach flag on {agree}% of readings")
    if failed:
        raise RuntimeError(f"Data-quality checks failed: {failed}")
    return checks


def _pg_ddl(con, table):
    parts = []
    for name, dtype, *_ in con.execute(f"DESCRIBE trc.{table}").fetchall():
        pg = PG_TYPE.get(dtype, "TEXT")
        if dtype.startswith("DECIMAL"):
            pg = dtype.replace("DECIMAL", "NUMERIC")
        parts.append(f'"{name}" {pg}')
    return ", ".join(parts)


def _partitions(cur, table, col):
    """Monthly range partitions on a YYYYMMDD integer key, 2023-2027, plus a default."""
    for y in range(2023, 2028):
        for m in range(1, 13):
            nxt = (y + (m == 12), m % 12 + 1)
            cur.execute(f"CREATE TABLE trc.{table}_{y}{m:02d} PARTITION OF trc.{table} "
                        f"FOR VALUES FROM ({y}{m:02d}01) TO ({nxt[0]}{nxt[1]:02d}01)")
    cur.execute(f"CREATE TABLE trc.{table}_other PARTITION OF trc.{table} DEFAULT")


def _copy(con, table, where=""):
    with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as tmp:
        path = tmp.name
    con.execute(f"COPY (SELECT * FROM trc.{table} {where}) TO '{path}' (HEADER, DELIMITER ',')")
    with db.pg_conn() as c, c.cursor() as cur, open(path) as fh:
        cur.copy_expert(f"COPY trc.{table} FROM STDIN WITH (FORMAT csv, HEADER true)", fh)
    os.unlink(path)


def publish(con, tables=None, quiet=False):
    """Copies the star schema to Postgres schema trc (read by Power BI and Grafana). The telemetry fact is appended
    (new keys only) into monthly partitions; the hourly and daily tables replace only the changed window."""
    from_key = con.execute("SELECT CAST(strftime(from_ts, '%Y%m%d') AS INTEGER) FROM trc.etl_change").fetchone()
    from_key = from_key[0] if from_key else None
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("CREATE SCHEMA IF NOT EXISTS trc")
    for table in tables or STAR_TABLES:
        t0 = time.perf_counter()
        key, part_col, mode = PUBLISH.get(table, (None, None, "replace"))
        with db.pg_conn() as c, c.cursor() as cur:
            cur.execute("SELECT to_regclass(%s)", (f"trc.{table}",))
            exists = cur.fetchone()[0] is not None
            where = ""
            if exists and mode == "append":
                cur.execute(f"SELECT COALESCE(max({key}),0) FROM trc.{table}")
                where = f"WHERE {key} > {cur.fetchone()[0]}"
            elif exists and mode == "window":
                if from_key is None:
                    continue                                   # nothing changed
                cur.execute(f"DELETE FROM trc.{table} WHERE date_key >= %s", (from_key,))
                where = f"WHERE date_key >= {from_key}"
            else:
                if exists:
                    cur.execute(f"DROP TABLE trc.{table} CASCADE")
                ddl = _pg_ddl(con, table)
                if part_col:
                    cur.execute(f"CREATE TABLE trc.{table} ({ddl}) PARTITION BY RANGE ({part_col})")
                    _partitions(cur, table, part_col)
                else:
                    cur.execute(f"CREATE TABLE trc.{table} ({ddl})")
        _copy(con, table, where)
        if not quiet:
            print(f"  published trc.{table:28s} {time.perf_counter() - t0:6.2f}s")
    with db.pg_conn() as c, c.cursor() as cur:
        for t, cols in INDEXES.items():
            if tables and t not in tables:
                continue
            for col in cols:
                cur.execute(f"CREATE INDEX IF NOT EXISTS ix_trc_{t}_{col} ON trc.{t} ({col})")
        if not quiet:
            cur.execute("ANALYZE")


def _kpis(con):
    one = lambda sql: con.execute(sql).fetchone()[0]
    return dict(
        telemetry_rows=one("SELECT count(*) FROM trc.fact_telemetry"),
        data_through=one("SELECT max(event_ts) FROM trc.fact_telemetry"),
        devices=one("SELECT count(*) FROM trc.dim_device"),
        excursion_readings=one("SELECT count(*) FROM trc.fact_telemetry WHERE excursion_flag = 'Y'"),
        excursion_events=one("SELECT count(*) FROM trc.fact_excursion_event"),
        critical_events=one("SELECT count(*) FROM trc.fact_excursion_event WHERE severity = 'Critical'"),
        open_alerts=one("SELECT count(*) FROM trc.fact_excursion_event WHERE alert_status = 'Open'"),
        excursion_hours=one("SELECT round(COALESCE(sum(duration_minutes), 0) / 60.0, 1) FROM trc.fact_excursion_event"),
        value_exposed=one("SELECT COALESCE(max(value_at_risk_usd), 0) FROM trc.fact_excursion_event"),   # stock in the area / on the shipment during the worst excursion
        agree=one("SELECT round(100.0 * avg(CASE WHEN flags_agree = 'Y' THEN 1 ELSE 0 END), 2) FROM trc.fact_telemetry"),
        lines=one("SELECT count(*) FROM trc.fact_shipment_coldchain"),
        otif=one("SELECT round(100.0 * avg(is_otif), 2) FROM trc.fact_shipment_coldchain"),
        freight=one("SELECT COALESCE(sum(freight_cost_usd), 0) FROM trc.fact_shipment_coldchain"),
        perpack=one("SELECT round(sum(freight_cost_usd) / NULLIF(sum(qty_shipped), 0), 4) FROM trc.fact_shipment_coldchain"),
        gaps=one("SELECT count(*) FROM trc.fact_shipment_coldchain WHERE compliance_gap = 'Y'"),
        lots=one("SELECT count(*) FROM trc.fact_batch_trace"),
        intact=one("SELECT count(*) FROM trc.fact_batch_trace WHERE integrity_status = 'Intact'"),
        review=one("SELECT count(*) FROM trc.fact_batch_trace WHERE quality_action = 'Quality review needed'"))


def log_load(con, label):
    """One summary row per refresh in meta.trc_load_log (used by the Grafana cold-chain dashboard and the workbook)."""
    k = _kpis(con)
    as_of = con.execute("SELECT as_of FROM inv.etl_asof").fetchone()[0]
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute(META_DDL)
        cur.execute("SELECT COALESCE(max(telemetry_rows), 0) FROM meta.trc_load_log")
        prev = cur.fetchone()[0]
        cur.execute("""INSERT INTO meta.trc_load_log (refresh_label, as_of, telemetry_rows, new_telemetry_rows, data_through, devices,
            excursion_readings, excursion_events, critical_events, open_alerts, excursion_hours, max_value_exposed_usd, flags_agree_pct,
            shipment_lines, otif_pct, freight_cost_usd, freight_perpack_usd, compliance_gaps, lots, lots_intact, lots_review)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (label, as_of, k["telemetry_rows"], k["telemetry_rows"] - prev, k["data_through"], k["devices"],
                     k["excursion_readings"], k["excursion_events"], k["critical_events"], k["open_alerts"], k["excursion_hours"],
                     k["value_exposed"], k["agree"], k["lines"], k["otif"], k["freight"], k["perpack"], k["gaps"],
                     k["lots"], k["intact"], k["review"]))
    print(f"  load summary logged: {k['telemetry_rows']:,} readings (+{k['telemetry_rows'] - prev:,}) through {k['data_through']}, "
          f"{k['excursion_events']} excursions ({k['critical_events']} critical, {k['open_alerts']} open), OTIF {k['otif']}%, "
          f"{k['gaps']} compliance gaps, {k['intact']}/{k['lots']} lots intact")


def _event_signature(con):
    try:
        return {r[0] for r in con.execute("SELECT device_key || '|' || start_ts FROM trc.fact_excursion_event").fetchall()}
    except Exception:
        return set()


def raise_alerts(con, before):
    """Writes the excursions that are new since `before` to meta.trc_alert_log and prints them (the alert)."""
    rows = con.execute("""
        SELECT e.event_key, d.device_id,
               CASE WHEN e.area_type = 'In transit' THEN 'In transit, shipment ' || COALESCE(e.shipment_id, '?')
                    ELSE d.monitored_location END,
               e.excursion_type, e.severity, e.start_ts, e.end_ts, e.readings, e.duration_minutes, e.max_temp_c,
               e.allowed_min_c || ' to ' || e.allowed_max_c || ' C', e.max_deviation_c, e.value_at_risk_usd, e.shipment_id,
               e.alert_status, e.device_key || '|' || e.start_ts AS sig
        FROM trc.fact_excursion_event e JOIN trc.dim_device d USING (device_key)
        ORDER BY e.start_ts""").fetchall()
    new = [r[:-1] for r in rows if r[-1] not in before]
    if new:
        with db.pg_conn() as c, c.cursor() as cur:
            cur.execute(META_DDL)
            cur.executemany("""INSERT INTO meta.trc_alert_log (event_key, device_id, location, excursion_type, severity, start_ts, end_ts,
                   readings, duration_minutes, max_temp_c, allowed_range, max_deviation_c, value_at_risk_usd, shipment_id, alert_status)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", new)
        for r in new[-10:]:
            print(f"  ALERT [{r[4]}] {r[3]} at {r[2]} from {r[5]}: max {r[9]} C (allowed {r[10]}), value exposed ${r[12]:,.0f}")
    return len(new)


def micro_batch(events_streamed=0):
    """One micro-batch: sync the newly arrived readings, validate and load them, rebuild the changed window of the
    aggregates, publish only what changed, raise alerts for new excursions, log the run."""
    t0 = time.perf_counter()
    db.init_metadata()
    con = connect()
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute(META_DDL)
    try:
        exists = con.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='trc' AND table_name='fact_telemetry'").fetchone()[0]
        if not exists:
            raise RuntimeError("the TRC mart has not been built yet: run trc_00_master_pipeline with refresh 0 first")
        for key in TRC_SOURCES:
            sync_raw(con, key)
        synced = sync_iot(con)
        if synced == 0:
            note, added, exc_added, new_alerts = "no new readings", 0, 0, 0
        else:
            before_rows = _count(con, "fact_telemetry")
            before_exc = con.execute("SELECT count(*) FROM trc.fact_telemetry WHERE excursion_flag = 'Y'").fetchone()[0]
            before_events = _event_signature(con)
            build(con, "micro-batch", quiet=True)
            added = _count(con, "fact_telemetry") - before_rows
            exc_added = con.execute("SELECT count(*) FROM trc.fact_telemetry WHERE excursion_flag = 'Y'").fetchone()[0] - before_exc
            publish(con, quiet=True)
            new_alerts = raise_alerts(con, before_events)
            note = f"loaded {added:,} readings"
        k = _kpis(con)
        dur = time.perf_counter() - t0
        with db.pg_conn() as c, c.cursor() as cur:
            cur.execute("""INSERT INTO meta.trc_microbatch_log (events_streamed, rows_synced, telemetry_added, excursion_readings_added,
                           new_alerts, open_alerts, data_through, duration_seconds, status, note)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'SUCCESS',%s)""",
                        (events_streamed, synced, added, exc_added, new_alerts, k["open_alerts"], k["data_through"], round(dur, 2), note))
        print(f"micro-batch: streamed {events_streamed:,}, synced {synced:,}, +{added:,} readings, +{exc_added} excursion readings, "
              f"{new_alerts} new alerts, data through {k['data_through']} ({dur:.1f}s)")
        return added
    finally:
        con.close()


def reset(con):
    """Removes the TRC mart (DuckDB and Postgres) so the demo can start from zero. Phases 1 and 2 are not touched."""
    con.execute("DROP SCHEMA IF EXISTS trc CASCADE")
    con.execute("DROP TABLE IF EXISTS raw.iot_readings")
    con.execute("CREATE SCHEMA trc")
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS trc CASCADE")
        cur.execute("DELETE FROM meta.mart_refresh_log WHERE mart = 'TRC'")
        cur.execute("DROP TABLE IF EXISTS meta.trc_load_log, meta.trc_microbatch_log, meta.trc_alert_log, "
                    "meta.trc_query_log, meta.trc_storage_metrics")
    print("  TRC mart removed")


def run(label="manual", publish_to_pg=True, do_reset=False):
    db.init_metadata()
    con = connect()
    t0 = time.perf_counter()
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute(META_DDL)
    if do_reset:
        reset(con)
        with db.pg_conn() as c, c.cursor() as cur:
            cur.execute(META_DDL)
    sync_all(con)
    build(con, label)
    quality_checks(con)
    if publish_to_pg:
        publish(con)
    log_load(con, label)
    con.close()
    print(f"TRC refresh '{label}' done in {time.perf_counter() - t0:.1f}s")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="manual")
    ap.add_argument("--micro", action="store_true", help="run one micro-batch instead of a full refresh")
    ap.add_argument("--no-publish", action="store_true")
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args()
    if a.micro:
        micro_batch()
    else:
        run(a.label, not a.no_publish, a.reset)
