"""Enterprise DAG 1 - Enterprise Fact Constellation layer (Phase 4).
Proves the three marts are conformed, builds the drill-across summary tables (schema ent), reconciles them with each
mart, times the multi-fact query naive vs optimized, and signals the 360-degree BI dashboard. PostgreSQL only."""
from datetime import timedelta

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.python import PythonOperator

from dwh_common import START, refresh_label
from ent_common import ENT_DEFAULT_ARGS, ENT_TAGS


def _step(step):
    def fn(**ctx):
        from transform.run_ent import run
        run(refresh_label(ctx), step)
    return fn


def _log(**ctx):
    from transform.run_ent import _exec, _exec_params
    r = _exec("""SELECT (SELECT count(*) FROM ent.agg_medicine_month), (SELECT count(*) FROM ent.agg_warehouse_month),
                 (SELECT data_through FROM ent.mart_freshness WHERE mart LIKE 'SDI%'), (SELECT data_through FROM ent.mart_freshness WHERE mart LIKE 'INV%'),
                 (SELECT data_through FROM ent.mart_freshness WHERE mart LIKE 'TRC%'),
                 (SELECT count(*) FILTER (WHERE status='PASS') FROM meta.ent_conformance_log WHERE checked_at > now() - interval '30 minutes'),
                 (SELECT count(*) FILTER (WHERE status='FAIL') FROM meta.ent_conformance_log WHERE checked_at > now() - interval '30 minutes')""")[0]
    _exec_params("""INSERT INTO meta.ent_run_log (run_label, medicine_months, warehouse_months, checks_passed, checks_failed, sdi_through,
                    inv_through, trc_through, duration_seconds, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NULL,'SUCCESS')""",
                 (refresh_label(ctx), r[0], r[1], r[5], r[6], r[2], r[3], r[4]))
    print(f"medicine-months {r[0]}, warehouse-months {r[1]}, data through SDI {r[2]} / INV {r[3]} / TRC {r[4]}")


def _bi(**ctx):
    from common import db
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("""INSERT INTO meta.mart_refresh_log (mart, refresh_label, started_at, finished_at, rows_inserted, object_name, status)
                       VALUES ('ENT', %s, now(), now(), 0, 'BI refresh signal', 'READY')""", (refresh_label(ctx),))


with DAG(
    dag_id="ent_01_enterprise_layer",
    description="Conformance checks, drill-across tables, reconciliation and multi-fact query benchmark",
    default_args=ENT_DEFAULT_ARGS, start_date=START, schedule=None, catchup=False, max_active_runs=1, tags=ENT_TAGS,
    params={"refresh": Param(3, type="integer", minimum=0, maximum=4)},
) as dag:
    conf = PythonOperator(task_id="conformance_checks", python_callable=_step("conformance"), sla=timedelta(minutes=2))
    build = PythonOperator(task_id="build_drill_across_tables", python_callable=_step("build"), sla=timedelta(minutes=4))
    rec = PythonOperator(task_id="reconcile_with_marts", python_callable=_step("reconcile"), sla=timedelta(minutes=5))
    bench = PythonOperator(task_id="benchmark_multi_fact_queries", python_callable=_step("benchmark"), sla=timedelta(minutes=8))
    log = PythonOperator(task_id="log_enterprise_run", python_callable=_log, sla=timedelta(minutes=9))
    bi = PythonOperator(task_id="signal_bi_refresh", python_callable=_bi, sla=timedelta(minutes=10))
    conf >> build >> rec >> bench >> log >> bi
