"""Inventory DAG 3 - Daily snapshot extraction (Inventory, Expiry & Replenishment mart, Phase 2). Scheduled once a day.

    new snapshots in staging? -> conformed dimensions -> INV transform -> INV queries & monitoring

It does not generate data. The file-watcher stages whatever files arrive; this DAG picks up warehouse snapshots that are
newer than the mart's as-of date and loads them. It does nothing when there is nothing new, before the initial load,
or while a manual pipeline run is active (DuckDB allows one writer)."""
from airflow import DAG
from airflow.operators.python import PythonOperator, ShortCircuitOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator

from dwh_common import DEFAULT_ARGS, START

TAGS = ["pharma_dwh", "phase2-inv", "daily"]
BUSY = ["inv_00_master_pipeline", "inv_01_inv_transform", "inv_02_inv_query_monitoring",
        "sdi_00_master_pipeline", "sdi_01_oversampling", "sdi_02_batch_ingestion", "sdi_04_sdi_transform", "sdi_05_query_monitoring",
        "trc_00_master_pipeline", "trc_01_trc_transform", "trc_02_trc_query_monitoring", "trc_03_coldchain_microbatch"]


def _has_new_snapshots(**_):
    from airflow.models import DagRun
    from common import db

    running = [d for d in BUSY if DagRun.find(dag_id=d, state="running")]
    if running:
        print(f"skipped: another pipeline run is active ({', '.join(running)})")
        return False
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("SELECT to_regclass('meta.inv_load_log') IS NOT NULL AND to_regclass('stg.warehouse_snapshot') IS NOT NULL")
        if not cur.fetchone()[0]:
            print("skipped: the initial load has not been run yet (use inv_00_master_pipeline with refresh 0)")
            return False
        cur.execute("SELECT (SELECT max(snapshot_date) FROM stg.warehouse_snapshot), (SELECT max(as_of) FROM meta.inv_load_log)")
        staged, loaded = cur.fetchone()
    if staged is None or loaded is None or staged <= loaded:
        print(f"nothing new: newest staged snapshot {staged}, mart as-of {loaded}")
        return False
    print(f"new snapshots to load: mart as-of {loaded}, staging reaches {staged}")
    return True


def trigger(task_id, dag_id):
    # the refresh number only labels the log rows; it is the next one after the loads already logged
    return TriggerDagRunOperator(task_id=task_id, trigger_dag_id=dag_id, wait_for_completion=True, poke_interval=10,
                                 conf={"refresh": "{{ ti.xcom_pull(task_ids='next_refresh_number') }}"})


def _next_refresh(**_):
    from common import db
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("SELECT count(DISTINCT as_of) FROM meta.inv_load_log")
        return min(int(cur.fetchone()[0]), 4)


with DAG(
    dag_id="inv_03_daily_snapshot",
    description="Scheduled daily: load new warehouse snapshots into the inventory mart",
    default_args=DEFAULT_ARGS, start_date=START, schedule="@daily", catchup=False, tags=TAGS, max_active_runs=1,
    is_paused_upon_creation=False, render_template_as_native_obj=True,
) as dag:
    check = ShortCircuitOperator(task_id="check_for_new_daily_snapshots", python_callable=_has_new_snapshots)
    number = PythonOperator(task_id="next_refresh_number", python_callable=_next_refresh)
    sdi = TriggerDagRunOperator(task_id="refresh_shared_dimensions", trigger_dag_id="sdi_04_sdi_transform",
                                wait_for_completion=True, poke_interval=10,
                                conf={"refresh": "{{ ti.xcom_pull(task_ids='next_refresh_number') }}"})
    inv = trigger("run_inv_transform", "inv_01_inv_transform")
    mon = trigger("run_inv_queries_and_monitoring", "inv_02_inv_query_monitoring")
    check >> number >> sdi >> inv >> mon
