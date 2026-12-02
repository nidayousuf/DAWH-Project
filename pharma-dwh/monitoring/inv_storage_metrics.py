"""Storage metrics of the Inventory (INV) mart -> meta.inv_storage_metrics.

Same three metrics as the SDI storage dashboard: Table Row Count (COUNT(*)), Storage Footprint (MB, from
pg_total_relation_size and the DuckDB file size) and Date Coverage Span (MAX - MIN date, distinct year-months).
Kept in its own table so that the Phase 1 storage dashboard is not affected.

Usage: python -m monitoring.inv_storage_metrics --label refresh_1
"""
import argparse
import os

import duckdb

from common import config, db

DDL = """CREATE TABLE IF NOT EXISTS meta.inv_storage_metrics (
    capture_id BIGSERIAL PRIMARY KEY, captured_at TIMESTAMPTZ DEFAULT now(), refresh_label TEXT, layer TEXT, object_name TEXT,
    row_count BIGINT, size_mb NUMERIC(14,3), min_date DATE, max_date DATE, date_span_days INT, distinct_months INT)"""
DATE_KEYS = {"fact_inventory_snapshot": "snapshot_datekey", "fact_delivery": "dispatch_datekey",
             "fact_manufacturing": "order_datekey", "agg_stock_daily": "snapshot_datekey",
             "agg_transfer_suggestion": "snapshot_datekey"}


def capture(label="manual"):
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute(DDL)
        cur.execute("""SELECT c.relname, pg_total_relation_size(c.oid)/1048576.0 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = 'inv' AND c.relkind IN ('r', 'p') AND NOT c.relispartition""")
        sizes = dict(cur.fetchall())
        for parent in DATE_KEYS:       # partitioned parents report 0 bytes: add their partitions
            cur.execute("""SELECT COALESCE(sum(pg_total_relation_size(inhrelid)), 0)/1048576.0 FROM pg_inherits
                           WHERE inhparent = to_regclass(%s)""", (f"inv.{parent}",))
            sizes[parent] = float(cur.fetchone()[0])
    rows = []
    con = duckdb.connect(str(config.DUCKDB_PATH), read_only=True)
    for (t,) in con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='inv' AND table_type='BASE TABLE' ORDER BY 1").fetchall():
        if t.startswith("etl_"):
            continue
        n = con.execute(f"SELECT count(*) FROM inv.{t}").fetchone()[0]
        dmin = dmax = months = span = None
        if t in DATE_KEYS:
            k = DATE_KEYS[t]
            dmin, dmax, months = con.execute(f"SELECT strptime(min({k})::VARCHAR,'%Y%m%d')::DATE, strptime(max({k})::VARCHAR,'%Y%m%d')::DATE, count(DISTINCT {k}//100) FROM inv.{t}").fetchone()
            span = (dmax - dmin).days
        layer = "inv_fact" if t.startswith("fact") else "inv_aggregate" if t.startswith("agg") else "inv_dimension"
        rows.append((label, layer, f"inv.{t}", n, sizes.get(t), dmin, dmax, span, months))
    con.close()
    rows.append((label, "file", "DuckDB file (OLAP marts)", None, os.path.getsize(config.DUCKDB_PATH) / 1048576, None, None, None, None))
    with db.pg_conn() as c, c.cursor() as cur:
        cur.executemany("""INSERT INTO meta.inv_storage_metrics (refresh_label, layer, object_name, row_count, size_mb, min_date, max_date,
               date_span_days, distinct_months) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""", rows)
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="manual")
    for r in capture(ap.parse_args().label):
        print(f"{r[1]:14s} {r[2]:34s} rows={r[3]!s:>9}  mb={float(r[4] or 0):8.2f}  {r[5]}..{r[6]}")
