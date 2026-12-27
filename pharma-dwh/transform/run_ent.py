"""Phase 4 - Enterprise Fact Constellation layer.

    conformance  : proves the three marts share the same dimension keys (the bus matrix holds in the data)
    build        : drill-across summary tables in schema ent (medicine x month, warehouse x month, mart freshness)
    reconcile    : the enterprise totals must equal the totals of each mart (no rows lost or doubled)
    benchmark    : multi-fact query run two ways - naive fact-to-fact join vs aggregate-then-join on conformed keys
    log          : one row per run in meta.ent_run_log

Everything runs in PostgreSQL (the marts are published there), so this layer does not compete for the DuckDB file.
Run:  python -m transform.run_ent            (all steps)     python -m transform.run_ent --step benchmark
"""
import argparse
import time
from pathlib import Path

from common import config, db

SQL = Path(__file__).parent / "sql" / "ent"

META = """
CREATE SCHEMA IF NOT EXISTS meta;
CREATE TABLE IF NOT EXISTS meta.ent_conformance_log (check_id bigserial PRIMARY KEY, checked_at timestamptz DEFAULT now(),
    run_label text, check_name text, dimension text, marts text, bad_rows bigint, status text, detail text);
CREATE TABLE IF NOT EXISTS meta.ent_query_log (query_id bigserial PRIMARY KEY, executed_at timestamptz DEFAULT now(),
    run_label text, query_name text, variant text, duration_ms numeric, rows_returned bigint, result_check numeric, status text, note text);
CREATE TABLE IF NOT EXISTS meta.ent_run_log (run_id bigserial PRIMARY KEY, executed_at timestamptz DEFAULT now(), run_label text,
    medicine_months bigint, warehouse_months bigint, checks_passed int, checks_failed int, sdi_through date, inv_through date,
    trc_through date, duration_seconds numeric, status text);
CREATE TABLE IF NOT EXISTS meta.ent_task_log (log_id bigserial PRIMARY KEY, logged_at timestamptz DEFAULT now(), dag_id text,
    task_id text, run_id text, state text, try_number int, duration_seconds numeric, sla_seconds numeric, sla_met boolean, note text);
CREATE TABLE IF NOT EXISTS meta.ent_sla_log (sla_id bigserial PRIMARY KEY, logged_at timestamptz DEFAULT now(), dag_id text,
    task_list text, note text);
"""

# (name, dimension, marts, SQL returning the number of bad rows)
CHECKS = [
    ("Medicine keys mean the same medicine in SDI and INV", "DimMedicine", "SDI-INV",
     "SELECT count(*) FROM inv.dim_medicine i FULL JOIN sdi.dim_medicine s USING (med_key) WHERE i.med_id IS DISTINCT FROM s.med_id"),
    ("Sales use known medicine keys", "DimMedicine", "SDI",
     "SELECT count(*) FROM sdi.agg_sales_month a LEFT JOIN inv.dim_medicine m USING (med_key) WHERE m.med_key IS NULL"),
    ("Cold-chain facts use known medicine keys", "DimMedicine", "TRC",
     """SELECT count(*) FROM (SELECT med_key FROM trc.fact_shipment_coldchain UNION ALL SELECT med_key FROM trc.fact_batch_trace) f
        LEFT JOIN inv.dim_medicine m USING (med_key) WHERE m.med_key IS NULL"""),
    ("Cold-chain facts use known warehouse keys", "DimWarehouse", "INV-TRC",
     """SELECT count(*) FROM (SELECT warehouse_key FROM trc.fact_batch_trace UNION ALL SELECT warehouse_key FROM trc.fact_shipment_coldchain) f
        LEFT JOIN inv.dim_warehouse w USING (warehouse_key) WHERE w.warehouse_key IS NULL"""),
    ("Cold-chain facts use known carrier keys", "DimCarrier", "INV-TRC",
     """SELECT count(*) FROM trc.fact_shipment_coldchain f LEFT JOIN inv.dim_carrier c USING (carrier_key) WHERE c.carrier_key IS NULL"""),
    ("Cold-chain facts use known batch keys", "DimBatch", "INV-TRC",
     """SELECT count(*) FROM trc.fact_batch_trace f LEFT JOIN inv.dim_batch b USING (batch_key) WHERE b.batch_key IS NULL"""),
    ("Every fact date exists in the shared DimDate", "DimDate", "SDI-INV-TRC",
     """SELECT count(*) FROM (SELECT DISTINCT date_key k FROM sdi.fact_demand UNION SELECT DISTINCT snapshot_datekey FROM inv.agg_stock_daily
        UNION SELECT DISTINCT delivered_datekey FROM inv.fact_delivery UNION SELECT DISTINCT date_key FROM trc.agg_thermal_daily
        UNION SELECT DISTINCT received_datekey FROM trc.fact_batch_trace) f LEFT JOIN sdi.dim_date d ON d.date_key = f.k
        WHERE f.k IS NOT NULL AND d.date_key IS NULL"""),
    ("Same shipment lines in INV and TRC", "Shipment (degenerate)", "INV-TRC",
     """SELECT count(*) FROM (SELECT shipment_id, shipment_lineno FROM inv.fact_delivery WHERE delivered_datekey IS NOT NULL) a
        FULL JOIN (SELECT shipment_id, shipment_lineno FROM trc.fact_shipment_coldchain) b USING (shipment_id, shipment_lineno)
        WHERE a.shipment_id IS NULL OR b.shipment_id IS NULL"""),
]
RECONCILE = [
    ("Sales packs: enterprise = SDI", "SELECT abs((SELECT sum(qty_sold) FROM ent.agg_medicine_month) - (SELECT sum(qty_sold) FROM sdi.agg_sales_month))"),
    ("Hospital demand: enterprise = SDI", "SELECT abs((SELECT sum(qty_requested) FROM ent.agg_medicine_month) - (SELECT sum(qty_requested) FROM sdi.fact_demand))"),
    ("Delivered lines: enterprise = INV", "SELECT abs((SELECT sum(delivery_lines) FROM ent.agg_medicine_month) - (SELECT count(*) FROM inv.fact_delivery WHERE delivered_datekey IS NOT NULL))"),
    ("Lots over budget: enterprise = TRC", "SELECT abs((SELECT sum(lots_over_budget) FROM ent.agg_medicine_month) - (SELECT count(*) FROM trc.fact_batch_trace WHERE integrity_status = 'Excursion budget exceeded'))"),
    ("Warehouse hours out of range: enterprise = TRC", """SELECT round(abs((SELECT sum(hours_out_of_range) FROM ent.agg_warehouse_month)
        - (SELECT sum(excursion_minutes) / 60 FROM trc.agg_thermal_daily WHERE location_type = 'Warehouse area'))::numeric, 3)"""),
]

# Multi-fact question: "per medicine and month, packs sold vs packs delivered vs lots over budget"
NAIVE = """
SELECT m.med_id, date_trunc('month', to_date(s.date_key::text, 'YYYYMMDD')) AS month,
       sum(s.qty_sold) AS qty_sold, sum(d.qty_delivered) AS qty_delivered, count(DISTINCT b.trace_key) AS lots
FROM sdi.fact_sales s
JOIN inv.dim_medicine m ON m.med_key = s.med_key
LEFT JOIN inv.fact_delivery d ON d.med_key = s.med_key AND d.delivered_datekey / 100 = s.date_key / 100
LEFT JOIN trc.fact_batch_trace b ON b.med_key = s.med_key AND b.received_datekey / 100 = s.date_key / 100
WHERE s.date_key >= 20260101
GROUP BY 1, 2"""
OPTIMIZED = """
SELECT med_id, month_start_date AS month, qty_sold, qty_delivered, lots_received AS lots
FROM ent.agg_medicine_month WHERE month_start_date >= date '2026-01-01'"""
OPTIMIZED_LIVE = """
WITH s AS (SELECT med_key, date_key / 100 AS ym, sum(qty_sold) q FROM sdi.fact_sales WHERE date_key >= 20260101 GROUP BY 1, 2),
     d AS (SELECT med_key, delivered_datekey / 100 AS ym, sum(qty_delivered) q FROM inv.fact_delivery WHERE delivered_datekey >= 20260101 GROUP BY 1, 2),
     b AS (SELECT med_key, received_datekey / 100 AS ym, count(*) n FROM trc.fact_batch_trace WHERE received_datekey >= 20260101 GROUP BY 1, 2)
SELECT m.med_id, s.ym, sum(s.q) AS qty_sold, sum(d.q) AS qty_delivered, sum(b.n) AS lots
FROM s JOIN inv.dim_medicine m USING (med_key) LEFT JOIN d USING (med_key, ym) LEFT JOIN b USING (med_key, ym)
GROUP BY 1, 2"""


def _exec(sql):
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall() if cur.description else None


def setup():
    _exec(META)


def conformance(label="manual"):
    passed = failed = 0
    for name, dim, marts, sql in CHECKS:
        bad = _exec(sql)[0][0]
        status = "PASS" if bad == 0 else "FAIL"
        passed += status == "PASS"
        failed += status == "FAIL"
        _exec_params("INSERT INTO meta.ent_conformance_log (run_label, check_name, dimension, marts, bad_rows, status) VALUES (%s,%s,%s,%s,%s,%s)",
                     (label, name, dim, marts, bad, status))
        print(f"  [{status}] {name}: {bad} bad rows")
    return passed, failed


def _exec_params(sql, params):
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute(sql, params)


def build():
    t0 = time.perf_counter()
    _exec((SQL / "01_enterprise_layer.sql").read_text())
    print(f"  enterprise layer rebuilt in {time.perf_counter() - t0:.1f}s")


def reconcile(label="manual"):
    passed = failed = 0
    for name, sql in RECONCILE:
        diff = _exec(sql)[0][0] or 0
        status = "PASS" if float(diff) < 0.01 else "FAIL"
        passed += status == "PASS"
        failed += status == "FAIL"
        _exec_params("INSERT INTO meta.ent_conformance_log (run_label, check_name, dimension, marts, bad_rows, status, detail) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                     (label, name, "reconciliation", "ENT", int(round(float(diff))), status, f"difference {diff}"))
        print(f"  [{status}] {name}: difference {diff}")
    return passed, failed


def benchmark(label="manual", repeat=3):
    results = {}
    for variant, sql in (("naive fact-to-fact join", NAIVE), ("aggregate then join (live)", OPTIMIZED_LIVE),
                         ("enterprise summary table", OPTIMIZED)):
        times, rows, check = [], 0, None
        for _ in range(repeat):
            t0 = time.perf_counter()
            with db.pg_conn() as c, c.cursor() as cur:
                cur.execute("SET statement_timeout = '120s'")
                cur.execute(f"SELECT count(*), sum(qty_sold) FROM ({sql}) q")
                rows, check = cur.fetchone()
            times.append((time.perf_counter() - t0) * 1000)
        ms = sorted(times)[len(times) // 2]
        results[variant] = (ms, rows, check)
        _exec_params("""INSERT INTO meta.ent_query_log (run_label, query_name, variant, duration_ms, rows_returned, result_check, status, note)
                        VALUES (%s,'sold vs delivered vs lots per medicine-month (2026)',%s,%s,%s,%s,'SUCCESS',%s)""",
                     (label, variant, round(ms, 2), rows, check, "median of %d runs; result_check = total packs sold" % repeat))
        print(f"  {variant:30s} {ms:9.1f} ms  rows={rows}  packs sold={check}")
    true_sold = results["enterprise summary table"][2]
    naive_sold = results["naive fact-to-fact join"][2]
    if true_sold and naive_sold and naive_sold != true_sold:
        print(f"  naive join double counts: {naive_sold:,.0f} packs vs the true {true_sold:,.0f} (fan-out)")
    return results


def run(label="manual", step="all"):
    t0 = time.perf_counter()
    setup()
    p1 = f1 = p2 = f2 = 0
    if step in ("all", "conformance"):
        print("conformance checks"); p1, f1 = conformance(label)
        if f1:
            raise RuntimeError(f"{f1} conformance checks failed: the marts do not share their dimensions")
    if step in ("all", "build"):
        print("drill-across tables"); build()
    if step in ("all", "reconcile"):
        print("reconciliation"); p2, f2 = reconcile(label)
        if f2:
            raise RuntimeError(f"{f2} reconciliation checks failed")
    if step in ("all", "benchmark"):
        print("multi-fact query benchmark"); benchmark(label)
    if step == "all":
        r = _exec("""SELECT (SELECT count(*) FROM ent.agg_medicine_month), (SELECT count(*) FROM ent.agg_warehouse_month),
                     (SELECT data_through FROM ent.mart_freshness WHERE mart LIKE 'SDI%'), (SELECT data_through FROM ent.mart_freshness WHERE mart LIKE 'INV%'),
                     (SELECT data_through FROM ent.mart_freshness WHERE mart LIKE 'TRC%')""")[0]
        _exec_params("""INSERT INTO meta.ent_run_log (run_label, medicine_months, warehouse_months, checks_passed, checks_failed, sdi_through,
                        inv_through, trc_through, duration_seconds, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'SUCCESS')""",
                     (label, r[0], r[1], p1 + p2, f1 + f2, r[2], r[3], r[4], round(time.perf_counter() - t0, 2)))
    print(f"enterprise layer done in {time.perf_counter() - t0:.1f}s")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="manual")
    ap.add_argument("--step", default="all", choices=["all", "conformance", "build", "reconcile", "benchmark"])
    a = ap.parse_args()
    run(a.label, a.step)
