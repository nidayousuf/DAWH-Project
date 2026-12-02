"""Builds / refreshes the Inventory, Expiry & Replenishment (INV) mart.

  Postgres stg.*  --(incremental sync by load_batch_id)-->  DuckDB raw.*      (files 01, 02, 03, 04)
  DuckDB raw.*    --(SQL files in transform/sql/inv)----->  DuckDB inv.* star schema
  DuckDB inv.*    --(publish)---------------------------->  Postgres inv.* (for Power BI)

The as-of rule: nothing dated after the as-of date is shown in the mart. The as-of date is the newest warehouse
snapshot date in staging unless --as-of is given. A later refresh moves the as-of date forward and reveals the
next part of the data (new snapshots, deliveries, and milestones of manufacturing orders).

Phase 1 objects (the sdi schema) are only read, never changed.

Usage:  python -m transform.run_inv --label refresh_1
        python -m transform.run_inv --label historical --as-of 2025-12-31 --reset
"""
import argparse
import os
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path

from common import db
from transform.run_sdi import connect as _connect, sync_raw

SQL_DIR = Path(__file__).parent / "sql" / "inv"
INV_SOURCES = ["master", "manufacturing", "delivery", "warehouse"]

STEPS = {"dimensions": ("00", "01", "02", "03", "04", "05"),
         "facts": ("10", "11", "12"),
         "aggregates": ("20", "21", "22", "23")}

DIMS = ["dim_medicine", "dim_warehouse", "dim_storage_zone", "dim_batch", "dim_plant", "dim_carrier",
        "dim_stock_flags", "dim_delivery_flags", "dim_production_flags"]
# table -> (kind, key column, partition column, partition size, load mode)
PUBLISH = {
    "fact_inventory_snapshot": ("fact", "snapshot_key", "snapshot_datekey", "month", "append"),
    "fact_delivery": ("fact", "delivery_key", "dispatch_datekey", "year", "append"),
    "fact_manufacturing": ("fact", "mfg_key", "order_datekey", "year", "replace"),
    "agg_stock_daily": ("agg", None, "snapshot_datekey", "month", "replace"),
    "agg_transfer_suggestion": ("agg", None, "snapshot_datekey", "month", "replace"),
}
STAR_TABLES = DIMS + list(PUBLISH)
INDEXES = {
    "fact_inventory_snapshot": ["snapshot_datekey", "med_key", "warehouse_key", "batch_key", "warehouselot_id"],
    "fact_delivery": ["dispatch_datekey", "delivered_datekey", "med_key", "warehouse_key", "carrier_key", "mfg_orderid"],
    "fact_manufacturing": ["order_datekey", "med_key", "plant_key", "mfg_orderid"],
    "agg_stock_daily": ["snapshot_datekey", "warehouse_key", "med_key", "stock_status"],
    "agg_transfer_suggestion": ["snapshot_datekey", "med_key"],
    "dim_medicine": ["med_id", "med_key"], "dim_warehouse": ["warehouse_key"], "dim_batch": ["batch_key"],
}
PG_TYPE = {"INTEGER": "INTEGER", "BIGINT": "BIGINT", "VARCHAR": "TEXT", "DATE": "DATE",
           "TIMESTAMP": "TIMESTAMP", "DOUBLE": "DOUBLE PRECISION", "HUGEINT": "NUMERIC",
           "BOOLEAN": "BOOLEAN", "FLOAT": "REAL"}


def connect():
    con = _connect()
    con.execute("CREATE SCHEMA IF NOT EXISTS inv;")
    return con


def sync_all(con):
    for key in INV_SOURCES:
        n = sync_raw(con, key)
        print(f"  synced {n:>8,} new staging rows from {key}")


def set_as_of(con, as_of=None):
    """Sets the as-of date: the given date, or the newest warehouse snapshot date in staging."""
    con.execute("CREATE TABLE IF NOT EXISTS inv.etl_asof (as_of DATE, set_at TIMESTAMP)")
    if as_of is None:
        as_of = con.execute("SELECT max(snapshot_date) FROM raw.warehouse_snapshot").fetchone()[0]
    elif isinstance(as_of, str):
        as_of = date.fromisoformat(as_of)
    con.execute("DELETE FROM inv.etl_asof")
    con.execute("INSERT INTO inv.etl_asof VALUES (?, now())", [as_of])
    print(f"  as-of date: {as_of}")
    return as_of


def extract(con, as_of=None):
    """Daily snapshot extraction: copies the new staging batches (files 01-04) into DuckDB and sets the as-of date.
    Prints how many daily snapshots are now available to load."""
    sync_all(con)
    as_of = set_as_of(con, as_of)
    days, first, last = con.execute("""SELECT count(DISTINCT snapshot_date), min(snapshot_date), max(snapshot_date)
                                       FROM raw.warehouse_snapshot WHERE snapshot_date <= ?""", [as_of]).fetchone()
    loaded = con.execute("SELECT count(DISTINCT snapshot_datekey) FROM inv.fact_inventory_snapshot").fetchone()[0] \
        if con.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='inv' AND table_name='fact_inventory_snapshot'").fetchone()[0] else 0
    print(f"  daily snapshots available up to the as-of date: {days:,} days ({first} .. {last}); already loaded: {loaded:,}; new: {days - loaded:,}")
    return as_of


LOAD_LOG_DDL = """CREATE TABLE IF NOT EXISTS meta.inv_load_log (
    load_id BIGSERIAL PRIMARY KEY, executed_at TIMESTAMPTZ DEFAULT now(), refresh_label TEXT, as_of DATE,
    snapshot_days INT, new_snapshot_days INT, snapshot_rows BIGINT, new_snapshot_rows BIGINT,
    delivery_lines BIGINT, in_transit_lines INT, manufacturing_orders BIGINT, open_orders INT,
    pairs_not_active INT, pairs_stockout INT, pairs_at_risk INT, pairs_healthy INT, pairs_overstock INT,
    atrisk_value_usd NUMERIC(14,2), projected_expiry_packs BIGINT, suggested_order_packs BIGINT, suggested_transfer_packs BIGINT,
    fefo_compliance_pct NUMERIC(6,2), stock_value_usd NUMERIC(16,2))"""


def log_load(con, label):
    """Writes one summary row per refresh to meta.inv_load_log: what the refresh added and the KPI values after it.
    Used by the Grafana inventory dashboard and by the Refresh.Log sheet of the workbook."""
    k = con.execute("SELECT CAST(strftime(as_of, '%Y%m%d') AS INTEGER), as_of FROM inv.etl_asof").fetchone()
    key, as_of = k
    one = lambda sql: con.execute(sql).fetchone()[0]
    status = dict(con.execute(f"SELECT stock_status, count(*) FROM inv.agg_stock_daily WHERE snapshot_datekey = {key} GROUP BY 1").fetchall())
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute(LOAD_LOG_DDL)
        cur.execute("SELECT COALESCE(max(snapshot_days),0), COALESCE(max(snapshot_rows),0) FROM meta.inv_load_log")
        prev_days, prev_rows = cur.fetchone()
    days = one("SELECT count(DISTINCT snapshot_datekey) FROM inv.fact_inventory_snapshot")
    rows = one("SELECT count(*) FROM inv.fact_inventory_snapshot")
    fefo = con.execute("""SELECT round(100.0 * count(*) FILTER (WHERE s.fefo_flag = 'Y') / NULLIF(count(*), 0), 2)
                          FROM inv.fact_inventory_snapshot f JOIN inv.dim_stock_flags s USING (stockflags_key) WHERE f.qty_shipped > 0""").fetchone()[0]
    rec = (label, as_of, days, days - prev_days, rows, rows - prev_rows,
           one("SELECT count(*) FROM inv.fact_delivery"), one("SELECT count(*) FROM inv.v_delivery_seen WHERE delivered_seen IS NULL"),
           one("SELECT count(*) FROM inv.fact_manufacturing"), one("SELECT count(*) FROM inv.fact_manufacturing WHERE release_datekey IS NULL"),
           status.get("Not active", 0), status.get("Stockout", 0), status.get("Stockout risk", 0), status.get("Healthy", 0), status.get("Overstock", 0),
           one(f"SELECT COALESCE(sum(atrisk_value_usd), 0) FROM inv.agg_stock_daily WHERE snapshot_datekey = {key}"),
           one(f"SELECT COALESCE(sum(qty_projectedexpiry), 0) FROM inv.agg_stock_daily WHERE snapshot_datekey = {key}"),
           one(f"SELECT COALESCE(sum(qty_suggestedorder), 0) FROM inv.agg_stock_daily WHERE snapshot_datekey = {key}"),
           one(f"SELECT COALESCE(sum(qty_suggested), 0) FROM inv.agg_transfer_suggestion WHERE snapshot_datekey = {key}"),
           fefo, one(f"SELECT COALESCE(sum(stock_value_usd), 0) FROM inv.fact_inventory_snapshot WHERE snapshot_datekey = {key}"))
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("""INSERT INTO meta.inv_load_log (refresh_label, as_of, snapshot_days, new_snapshot_days, snapshot_rows, new_snapshot_rows,
            delivery_lines, in_transit_lines, manufacturing_orders, open_orders, pairs_not_active, pairs_stockout, pairs_at_risk, pairs_healthy,
            pairs_overstock, atrisk_value_usd, projected_expiry_packs, suggested_order_packs, suggested_transfer_packs, fefo_compliance_pct, stock_value_usd)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", rec)
    print(f"  load summary logged: as-of {as_of}, +{days - prev_days} snapshot days, +{rows - prev_rows:,} rows, {rec[9]} open orders, "
          f"stockout/risk/healthy/overstock = {rec[11]}/{rec[12]}/{rec[13]}/{rec[14]}")


def _count(con, table):
    try:
        return con.execute(f"SELECT count(*) FROM inv.{table}").fetchone()[0]
    except Exception:
        return 0


def _log(label, obj, started, before, after, status="SUCCESS"):
    fin = datetime.now(timezone.utc)
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("""INSERT INTO meta.mart_refresh_log (mart, refresh_label, started_at, finished_at,
                duration_seconds, object_name, rows_before, rows_after, rows_inserted, status)
                VALUES ('INV',%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (label, started, fin, (fin - started).total_seconds(), obj, before, after, after - before, status))


def build(con, label, step=None):
    """Runs the SQL files of one step (dimensions / facts / aggregates) or all of them."""
    prefixes = STEPS[step] if step else tuple(p for v in STEPS.values() for p in v)
    files = [f for f in sorted(SQL_DIR.glob("*.sql")) if f.name[:2] in prefixes]
    tables = [t for t in STAR_TABLES
              if step is None
              or (step == "dimensions" and t.startswith("dim_"))
              or (step == "facts" and t.startswith("fact_"))
              or (step == "aggregates" and t.startswith("agg_"))]
    before = {t: _count(con, t) for t in tables}
    start = datetime.now(timezone.utc)
    for sql_file in files:
        t = time.perf_counter()
        con.execute(sql_file.read_text())
        print(f"  {sql_file.name:34s} {time.perf_counter() - t:6.2f}s")
    for t in tables:
        _log(label, f"inv.{t}", start, before[t], _count(con, t))


def quality_checks(con):
    """Post-load data-quality gates. Raises (fails the Airflow task) if any check fails."""
    asof_key = "(SELECT CAST(strftime(as_of, '%Y%m%d') AS INTEGER) FROM inv.etl_asof)"
    checks = {
        "inventory rows == staged snapshot rows up to the as-of date":
            "SELECT (SELECT count(*) FROM inv.fact_inventory_snapshot) = (SELECT count(*) FROM raw.warehouse_snapshot s, inv.etl_asof a WHERE s.snapshot_date <= a.as_of)",
        "delivery rows == staged lines delivered by the as-of date":
            "SELECT (SELECT count(*) FROM inv.fact_delivery) = (SELECT count(*) FROM raw.manufacturer_delivery d, inv.etl_asof a WHERE d.actual_delivery_date <= a.as_of)",
        "manufacturing rows == staged orders placed by the as-of date":
            "SELECT (SELECT count(*) FROM inv.fact_manufacturing) = (SELECT count(*) FROM raw.manufacturing m, inv.etl_asof a WHERE m.order_date <= a.as_of)",
        "grain is unique in all three facts":
            """SELECT (SELECT count(*) - count(DISTINCT snapshot_id) FROM inv.fact_inventory_snapshot)
                    + (SELECT count(*) - count(DISTINCT (shipment_id, shipment_lineno)) FROM inv.fact_delivery)
                    + (SELECT count(*) - count(DISTINCT mfg_orderid) FROM inv.fact_manufacturing) = 0""",
        "no missing dimension keys":
            """SELECT (SELECT count(*) FROM inv.fact_inventory_snapshot WHERE med_key < 0 OR warehouse_key < 0 OR zone_key < 0 OR batch_key < 0 OR stockflags_key < 0)
                    + (SELECT count(*) FROM inv.fact_delivery WHERE med_key < 0 OR plant_key < 0 OR warehouse_key < 0 OR carrier_key < 0 OR batch_key < 0 OR deliveryflags_key < 0)
                    + (SELECT count(*) FROM inv.fact_manufacturing WHERE med_key < 0 OR plant_key < 0 OR batch_key < 0 OR prodflags_key < 0) = 0""",
        "closing stock = opening + received + transfers - shipped - damaged - expired + adjustment":
            """SELECT count(*) = 0 FROM inv.fact_inventory_snapshot
               WHERE qty_closing <> qty_opening + qty_received + qty_transferin - qty_shipped - qty_transferout - qty_damaged - qty_expired + qty_adjustment""",
        "closing stock = available + reserved + quarantine":
            "SELECT count(*) = 0 FROM inv.fact_inventory_snapshot WHERE qty_closing <> qty_available + qty_reserved + qty_quarantine",
        "opening stock continues from the previous day's closing stock":
            """SELECT count(*) = 0 FROM (SELECT qty_opening, lag(qty_closing) OVER (PARTITION BY warehouselot_id ORDER BY snapshot_datekey) AS prev
                                         FROM inv.fact_inventory_snapshot) WHERE prev IS NOT NULL AND qty_opening <> prev""",
        "days to expiry matches the source":
            """SELECT count(*) = 0 FROM inv.fact_inventory_snapshot f JOIN raw.warehouse_snapshot s ON s.inventory_snapshot_id = f.snapshot_id
               WHERE f.days_toexpiry <> s.days_to_expiry""",
        "stock value = closing stock x unit cost of the medicine version":
            """SELECT count(*) = 0 FROM inv.fact_inventory_snapshot f JOIN inv.dim_medicine m ON m.med_key = f.med_key
               WHERE abs(f.stock_value_usd - round(f.qty_closing * m.unit_mfgcost_usd, 2)) > 0.01""",
        "nothing dated after the as-of date is in the facts":
            f"""SELECT (SELECT count(*) FROM inv.fact_inventory_snapshot WHERE snapshot_datekey > {asof_key})
                     + (SELECT count(*) FROM inv.fact_delivery WHERE delivered_datekey > {asof_key})
                     + (SELECT count(*) FROM inv.fact_manufacturing WHERE actualstart_datekey > {asof_key} OR actualend_datekey > {asof_key}
                                                                           OR sample_datekey > {asof_key} OR release_datekey > {asof_key}) = 0""",
        "pending manufacturing orders show no results yet":
            """SELECT count(*) = 0 FROM inv.fact_manufacturing
               WHERE (release_datekey IS NULL) <> (qty_released IS NULL) OR (actualend_datekey IS NULL) <> (qty_produced IS NULL)""",
        "stock summary has one row per date, warehouse and medicine":
            "SELECT count(*) = count(DISTINCT (snapshot_datekey, warehouse_key, med_key)) FROM inv.agg_stock_daily",
        "stock summary on the newest date == fact stock":
            """SELECT (SELECT sum(qty_closing) FROM inv.agg_stock_daily WHERE snapshot_datekey = (SELECT max(snapshot_datekey) FROM inv.agg_stock_daily))
                    = (SELECT sum(qty_closing) FROM inv.fact_inventory_snapshot WHERE snapshot_datekey = (SELECT max(snapshot_datekey) FROM inv.fact_inventory_snapshot))""",
        "projected expiry is never more than the stock held":
            "SELECT count(*) = 0 FROM inv.agg_stock_daily WHERE qty_projectedexpiry < 0 OR qty_projectedexpiry > qty_closing",
        "suggested orders only for pairs that are active and not overstocked":
            "SELECT count(*) = 0 FROM inv.agg_stock_daily WHERE qty_suggestedorder < 0 OR (qty_suggestedorder > 0 AND stock_status IN ('Not active', 'Overstock'))",
        "transfers go between two different warehouses and are positive":
            "SELECT count(*) = 0 FROM inv.agg_transfer_suggestion WHERE from_warehousekey = to_warehousekey OR qty_suggested <= 0",
        "Phase 1 medicine keys are unchanged in inv.dim_medicine":
            "SELECT (SELECT count(*) FROM inv.dim_medicine) = (SELECT count(*) FROM sdi.dim_medicine) AND (SELECT count(*) FROM inv.dim_medicine i JOIN sdi.dim_medicine s USING (med_key, med_id)) = (SELECT count(*) FROM sdi.dim_medicine)",
    }
    failed = []
    for name, sql in checks.items():
        ok = bool(con.execute(sql).fetchone()[0])
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
        if not ok:
            failed.append(name)
    if failed:
        raise RuntimeError(f"Data-quality checks failed: {failed}")
    return checks


def _pg_ddl(con, table):
    parts = []
    for name, dtype, *_ in con.execute(f"DESCRIBE inv.{table}").fetchall():
        pg = PG_TYPE.get(dtype, "TEXT")
        if dtype.startswith("DECIMAL"):
            pg = dtype.replace("DECIMAL", "NUMERIC")
        parts.append(f'"{name}" {pg}')
    return ", ".join(parts)


def _partitions(cur, table, col, size):
    """Creates range partitions on a YYYYMMDD integer key: monthly or yearly, 2023-2027, plus a default."""
    if size == "month":
        for y in range(2023, 2028):
            for m in range(1, 13):
                nxt = (y + (m == 12), m % 12 + 1)
                cur.execute(f"CREATE TABLE inv.{table}_{y}{m:02d} PARTITION OF inv.{table} "
                            f"FOR VALUES FROM ({y}{m:02d}01) TO ({nxt[0]}{nxt[1]:02d}01)")
    else:
        for y in range(2023, 2028):
            cur.execute(f"CREATE TABLE inv.{table}_{y} PARTITION OF inv.{table} FOR VALUES FROM ({y}0101) TO ({y + 1}0101)")
    cur.execute(f"CREATE TABLE inv.{table}_other PARTITION OF inv.{table} DEFAULT")


def publish(con):
    """Copies the star schema to Postgres schema inv, which Power BI reads.
    Dimensions, the manufacturing fact (rows are updated) and the stock summary are replaced.
    The stock fact and the delivery fact are appended (new surrogate keys only) into range partitions."""
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("CREATE SCHEMA IF NOT EXISTS inv")
    for table in STAR_TABLES:
        t0 = time.perf_counter()
        kind, key, part_col, size, mode = PUBLISH.get(table, ("dim", None, None, None, "replace"))
        with db.pg_conn() as c, c.cursor() as cur:
            cur.execute("SELECT to_regclass(%s)", (f"inv.{table}",))
            exists = cur.fetchone()[0] is not None
            where = ""
            if mode == "append" and exists:
                cur.execute(f"SELECT COALESCE(max({key}),0) FROM inv.{table}")
                where = f"WHERE {key} > {cur.fetchone()[0]}"
            else:
                if exists:
                    cur.execute(f"DROP TABLE inv.{table} CASCADE")
                ddl = _pg_ddl(con, table)
                if part_col:
                    cur.execute(f"CREATE TABLE inv.{table} ({ddl}) PARTITION BY RANGE ({part_col})")
                    _partitions(cur, table, part_col, size)
                else:
                    cur.execute(f"CREATE TABLE inv.{table} ({ddl})")
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as tmp:
            path = tmp.name
        con.execute(f"COPY (SELECT * FROM inv.{table} {where}) TO '{path}' (HEADER, DELIMITER ',')")
        with db.pg_conn() as c, c.cursor() as cur, open(path) as fh:
            cur.copy_expert(f"COPY inv.{table} FROM STDIN WITH (FORMAT csv, HEADER true)", fh)
        os.unlink(path)
        print(f"  published inv.{table:28s} {time.perf_counter() - t0:6.2f}s")
    with db.pg_conn() as c, c.cursor() as cur:
        for t, cols in INDEXES.items():
            for col in cols:
                cur.execute(f"CREATE INDEX IF NOT EXISTS ix_inv_{t}_{col} ON inv.{t} ({col})")
        cur.execute("ANALYZE")


def reset(con):
    """Removes the INV mart (DuckDB and Postgres) so the demo can start from zero. Phase 1 is not touched."""
    con.execute("DROP SCHEMA IF EXISTS inv CASCADE")
    con.execute("CREATE SCHEMA inv")
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS inv CASCADE")
        cur.execute("DELETE FROM meta.mart_refresh_log WHERE mart = 'INV'")
        cur.execute("DROP TABLE IF EXISTS meta.inv_load_log, meta.inv_query_log, meta.inv_storage_metrics")
    print("  INV mart removed")


def run(label="manual", as_of=None, publish_to_pg=True, do_reset=False):
    db.init_metadata()
    con = connect()
    t0 = time.perf_counter()
    if do_reset:
        reset(con)
    extract(con, as_of)
    build(con, label)
    quality_checks(con)
    if publish_to_pg:
        publish(con)
    log_load(con, label)
    con.close()
    print(f"INV refresh '{label}' done in {time.perf_counter() - t0:.1f}s")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="manual")
    ap.add_argument("--as-of", default=None, help="YYYY-MM-DD; default = newest snapshot date in staging")
    ap.add_argument("--no-publish", action="store_true")
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args()
    run(a.label, a.as_of, not a.no_publish, a.reset)
