"""Inventory DAG 1 - Transformation & dimensional modelling (Inventory, Expiry & Replenishment mart, Phase 2).

    extract daily snapshots -> dimensions -> facts -> stock summary (+ suggestions) -> quality gates -> publish -> log

The daily snapshot extraction copies the new staging batches of files 01-04 into DuckDB and sets the as-of date
(newest snapshot date in staging, or the `as_of` parameter). Nothing dated after the as-of date is loaded: new
snapshots, deliveries and the milestones of manufacturing orders appear as later refreshes move the date forward.
Phase 1's sdi schema is only read."""
from airflow import DAG
from airflow.models.param import Param
from airflow.operators.python import PythonOperator

from dwh_common import DEFAULT_ARGS, START, refresh_label

TAGS = ["pharma_dwh", "phase2-inv"]


def _extract(**ctx):
    from transform.run_inv import connect, extract
    con = connect()
    extract(con, ctx["params"].get("as_of") or None)
    con.close()


def _step(step):
    def fn(**ctx):
        from transform.run_inv import build, connect
        con = connect()
        build(con, refresh_label(ctx), step)
        con.close()
    return fn


def _dq(**_):
    from transform.run_inv import connect, quality_checks
    con = connect()
    quality_checks(con)
    con.close()


def _publish(**_):
    from transform.run_inv import connect, publish
    con = connect()
    publish(con)
    con.close()


def _log(**ctx):
    from transform.run_inv import connect, log_load
    con = connect()
    log_load(con, refresh_label(ctx))
    con.close()


with DAG(
    dag_id="inv_01_inv_transform",
    description="Staging -> DuckDB inventory star schema (INV mart) -> Postgres inv schema",
    default_args=DEFAULT_ARGS, start_date=START, schedule=None, catchup=False, tags=TAGS, max_active_runs=1,
    params={"refresh": Param(1, type="integer", minimum=0, maximum=4),
            "as_of": Param(None, type=["null", "string"], description="YYYY-MM-DD; empty = newest snapshot date in staging")},
) as dag:
    extract = PythonOperator(task_id="extract_daily_snapshots", python_callable=_extract)
    dims = PythonOperator(task_id="load_dimensions_scd", python_callable=_step("dimensions"))
    facts = PythonOperator(task_id="load_facts_incremental", python_callable=_step("facts"))
    aggs = PythonOperator(task_id="build_stock_summary_and_suggestions", python_callable=_step("aggregates"))
    dq = PythonOperator(task_id="data_quality_gates", python_callable=_dq)
    pub = PythonOperator(task_id="publish_inv_to_postgres", python_callable=_publish)
    log = PythonOperator(task_id="log_load_summary", python_callable=_log)
    extract >> dims >> facts >> aggs >> dq >> pub >> log
