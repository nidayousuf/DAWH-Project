"""Traceability DAG 1 - Transformation & dimensional modelling (Traceability & Cold Chain mart, Phase 3).

    sync staging (files 01, 03, 04 + IoT) -> dimensions -> facts (dynamic range validation) -> hourly / daily thermal
    exposure + excursion events -> quality gates -> publish -> log

Dynamic range validation: every sensor reading is checked against the allowed limits of the medicines at that place
and time (what is stored in the warehouse area that day, or what is on the shipment). Conformed dimensions come from
Phase 1 (sdi.dim_date) and Phase 2 (inv.dim_medicine, dim_warehouse, dim_storage_zone, dim_carrier, dim_batch)."""
from airflow import DAG
from airflow.models.param import Param
from airflow.operators.python import PythonOperator

from dwh_common import DEFAULT_ARGS, START, refresh_label

TAGS = ["pharma_dwh", "phase3-trc"]


def _sync(**_):
    from transform.run_trc import connect, sync_all
    con = connect()
    sync_all(con)
    con.close()


def _step(step):
    def fn(**ctx):
        from transform.run_trc import build, connect
        con = connect()
        build(con, refresh_label(ctx), step)
        con.close()
    return fn


def _dq(**_):
    from transform.run_trc import connect, quality_checks
    con = connect()
    quality_checks(con)
    con.close()


def _publish(**_):
    from transform.run_trc import connect, publish
    con = connect()
    publish(con)
    con.close()


def _log(**ctx):
    from transform.run_trc import connect, log_load
    con = connect()
    log_load(con, refresh_label(ctx))
    con.close()


with DAG(
    dag_id="trc_01_trc_transform",
    description="Staging -> DuckDB traceability & cold-chain star schema (TRC mart) -> Postgres trc schema",
    default_args=DEFAULT_ARGS, start_date=START, schedule=None, catchup=False, tags=TAGS, max_active_runs=1,
    params={"refresh": Param(1, type="integer", minimum=0, maximum=4)},
) as dag:
    sync = PythonOperator(task_id="sync_staging_and_sensor_readings", python_callable=_sync)
    dims = PythonOperator(task_id="load_dimensions", python_callable=_step("dimensions"))
    facts = PythonOperator(task_id="load_facts_with_dynamic_range_validation", python_callable=_step("facts"))
    aggs = PythonOperator(task_id="build_thermal_exposure_and_excursions", python_callable=_step("aggregates"))
    dq = PythonOperator(task_id="data_quality_gates", python_callable=_dq)
    pub = PythonOperator(task_id="publish_trc_to_postgres", python_callable=_publish)
    log = PythonOperator(task_id="log_load_summary", python_callable=_log)
    sync >> dims >> facts >> aggs >> dq >> pub >> log
