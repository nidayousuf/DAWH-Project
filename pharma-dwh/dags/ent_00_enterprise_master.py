"""Enterprise DAG 0 - Master orchestrated workflow of the Enterprise Fact Constellation (Phase 4).

One workflow now refreshes all three marts in the right order. Each mart runs as its own DAG (unchanged), and the
master waits for it with a cross-mart dependency sensor before it starts the next mart:

  platform health -> new data? -> ingestion settled -> DuckDB free
    -> SDI (shared DimDate, DimMedicine)          [sensor: sdi_04 published]
    -> INV (DimWarehouse, Zone, Carrier, Batch)   [sensor: inv_01 published]   needs SDI's conformed dimensions
    -> TRC (cold-chain facts)                     [sensor: trc_01 published]   needs INV's conformed dimensions
    -> ENT layer (conformance, drill-across, reconcile, benchmark)  [sensor: ent_01 finished]
    -> query & storage monitoring of every mart -> run summary

Reliability: every task has an SLA (sla=...; Airflow records misses of scheduled runs, sla_miss_callback writes them
to meta.ent_sla_log), 3 retries with exponential back-off, and callbacks that log every attempt (success / retry /
failure, duration vs SLA) to meta.ent_task_log for the unified Data Engineering dashboard (Grafana 9).

Schedule: every 15 minutes while the 24/7 simulator (ent_02) feeds new data; the 'new data?' check skips a run when
nothing arrived since the last successful run. It is paused when first created: switch it on for the 24/7 demo, or
trigger it by hand with {"refresh": 3, "force": true}."""
from datetime import timedelta

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.empty import EmptyOperator
from airflow.operators.python import PythonOperator, ShortCircuitOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.sensors.external_task import ExternalTaskSensor
from airflow.sensors.python import PythonSensor

from dwh_common import START
from ent_common import ENT_DEFAULT_ARGS, ENT_TAGS, sla_miss

DUCKDB_WRITERS = ["trc_03_coldchain_microbatch", "inv_03_daily_snapshot", "sdi_00_master_pipeline",
                  "inv_00_master_pipeline", "trc_00_master_pipeline"]


def _health(**_):
    import requests
    from common import config, db
    requests.get(f"{config.INGEST_API_URL}/health", timeout=10).raise_for_status()
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("SELECT 1")
    if not config.DUCKDB_PATH.parent.exists() or not __import__("os").access(config.DUCKDB_PATH.parent, __import__("os").W_OK):
        raise PermissionError(f"{config.DUCKDB_PATH.parent} is not writable by the Airflow user")
    print("ingestion API, PostgreSQL and the DuckDB folder are healthy")


def _new_data(**ctx):
    """Skip the run when no batch file and no streamed reading arrived since the last successful enterprise run."""
    from common import db
    if ctx["params"].get("force"):
        return True
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("SELECT to_regclass('meta.ent_run_log') IS NOT NULL")
        if not cur.fetchone()[0]:
            return True
        cur.execute("SELECT max(executed_at) FROM meta.ent_run_log WHERE status = 'SUCCESS'")
        last = cur.fetchone()[0]
        if last is None:
            return True
        cur.execute("""SELECT (SELECT count(*) FROM meta.batch_ingestion_log WHERE started_at > %s)
                            + (SELECT count(*) FROM meta.stream_metrics WHERE window_start > %s)""", (last, last))
        n = cur.fetchone()[0]
    print(f"{n} batch loads / stream windows since the last enterprise run ({last})")
    return n > 0


def _settled():
    """Batch ingestion is settled when no landing file is older than 60 s (the watcher is behind) and no load runs."""
    import time
    from common import config, db
    old = [p.name for p in config.LANDING_DIR.glob("*.csv") if time.time() - p.stat().st_mtime > 60]
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("SELECT count(*) FROM meta.batch_ingestion_log WHERE status = 'RUNNING' AND started_at > now() - interval '30 minutes'")
        running = cur.fetchone()[0]
    print(f"{len(old)} landing files waiting > 60 s, {running} loads running")
    return not old and running == 0


def _duckdb_free():
    from airflow.models import DagRun
    busy = [d for d in DUCKDB_WRITERS if DagRun.find(dag_id=d, state="running")]
    print("DuckDB busy with: " + ", ".join(busy) if busy else "DuckDB is free")
    return not busy


def _summary(**ctx):
    from common import db
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("""SELECT task_id, state, try_number, duration_seconds, sla_seconds, sla_met FROM meta.ent_task_log
                       WHERE run_id = %s ORDER BY log_id""", (ctx["run_id"],))
        rows = cur.fetchall()
    retries = sum(1 for r in rows if r[1] == "up_for_retry")
    missed = [r[0] for r in rows if r[5] is False]
    for r in rows:
        print(r)
    print(f"enterprise refresh finished: {len(rows)} task attempts logged, {retries} retries, SLA missed by: {missed or 'none'}")


def trigger(task_id, dag_id, sla_min):
    return TriggerDagRunOperator(task_id=task_id, trigger_dag_id=dag_id, conf={"refresh": "{{ params.refresh }}"},
                                 logical_date="{{ logical_date }}", reset_dag_run=True, wait_for_completion=False,
                                 sla=timedelta(minutes=sla_min))


def sense(task_id, dag_id, ext_task, sla_min):
    return ExternalTaskSensor(task_id=task_id, external_dag_id=dag_id, external_task_id=ext_task,
                              allowed_states=["success"], failed_states=["failed", "upstream_failed"],
                              mode="reschedule", poke_interval=15, timeout=1800, check_existence=True,
                              retries=1, sla=timedelta(minutes=sla_min))


with DAG(
    dag_id="ent_00_enterprise_master",
    description="Enterprise constellation: SDI -> INV -> TRC -> ENT with cross-mart sensors, SLAs and retries",
    default_args=ENT_DEFAULT_ARGS, start_date=START, schedule="*/15 * * * *", catchup=False, max_active_runs=1,
    is_paused_upon_creation=True, tags=ENT_TAGS + ["master"], sla_miss_callback=sla_miss,
    render_template_as_native_obj=True,
    params={"refresh": Param(3, type="integer", minimum=0, maximum=4, description="label of the data (3 = Jul-Sep 2026 real-time quarter)"),
            "force": Param(False, type="boolean", description="run even if no new data arrived")},
) as dag:
    start = EmptyOperator(task_id="start")
    health = PythonOperator(task_id="check_platform_health", python_callable=_health, sla=timedelta(minutes=1))
    new_data = ShortCircuitOperator(task_id="new_data_since_last_run", python_callable=_new_data, sla=timedelta(minutes=1))
    settled = PythonSensor(task_id="wait_ingestion_settled", python_callable=_settled, mode="reschedule",
                           poke_interval=20, timeout=900, retries=1, sla=timedelta(minutes=5))
    free = PythonSensor(task_id="wait_duckdb_free", python_callable=_duckdb_free, mode="reschedule",
                        poke_interval=15, timeout=900, retries=1, sla=timedelta(minutes=6))
    sdi = trigger("trigger_sdi_mart", "sdi_04_sdi_transform", 7)
    sdi_ok = sense("sensor_sdi_conformed_dims_published", "sdi_04_sdi_transform", "publish_star_to_postgres", 15)
    inv = trigger("trigger_inv_mart", "inv_01_inv_transform", 16)
    inv_ok = sense("sensor_inv_conformed_dims_published", "inv_01_inv_transform", "log_load_summary", 25)
    trc = trigger("trigger_trc_mart", "trc_01_trc_transform", 26)
    trc_ok = sense("sensor_trc_mart_published", "trc_01_trc_transform", "log_load_summary", 35)
    ent = trigger("trigger_enterprise_layer", "ent_01_enterprise_layer", 36)
    ent_ok = sense("sensor_enterprise_layer_ready", "ent_01_enterprise_layer", "signal_bi_refresh", 40)
    mon = []
    for n, d, sla in (("sdi", "sdi_05_query_monitoring", 44), ("inv", "inv_02_inv_query_monitoring", 48), ("trc", "trc_02_trc_query_monitoring", 52)):
        mon += [trigger(f"trigger_{n}_monitoring", d, sla - 2), sense(f"sensor_{n}_monitoring_done", d, "signal_bi_refresh", sla)]
    summary = PythonOperator(task_id="log_run_summary", python_callable=_summary, sla=timedelta(minutes=55))
    end = EmptyOperator(task_id="enterprise_refresh_complete")
    start >> health >> new_data >> settled >> free >> sdi >> sdi_ok >> inv >> inv_ok >> trc >> trc_ok >> ent >> ent_ok
    ent_ok >> mon[0] >> mon[1] >> mon[2] >> mon[3] >> mon[4] >> mon[5] >> summary >> end
