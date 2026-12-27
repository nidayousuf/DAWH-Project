"""Traceability DAG 3 - High-frequency IoT micro-batch (Traceability & Cold Chain mart, Phase 3). Runs every 3 minutes.

    ready? -> stream the next slice of sensor readings (API /ingest/stream) -> validate & load them
           (dynamic range check, hourly thermal exposure, excursion events, publish the changed window) -> raise alerts

The stream task replays the generated readings of the newest quarter in event-time order, like a live MQTT feed,
in micro-batches of 100 readings at about 400 readings per second. When every reading has been streamed it does
nothing. The DAG also does nothing before the historical load, or while another pipeline run is writing the
DuckDB file (DuckDB allows one writer at a time)."""
from datetime import timedelta

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.python import PythonOperator, ShortCircuitOperator

from dwh_common import DEFAULT_ARGS, START

TAGS = ["pharma_dwh", "phase3-trc", "streaming", "micro-batch"]
BUSY = ["sdi_00_master_pipeline", "inv_00_master_pipeline", "trc_00_master_pipeline",
        "sdi_01_oversampling", "sdi_02_batch_ingestion", "sdi_03_stream_ingestion", "sdi_04_sdi_transform",
        "sdi_05_query_monitoring", "inv_01_inv_transform", "inv_02_inv_query_monitoring", "inv_03_daily_snapshot",
        "trc_01_trc_transform", "trc_02_trc_query_monitoring"]


def _ready(**ctx):
    from airflow.models import DagRun
    from common import db
    busy = [d for d in BUSY if DagRun.find(dag_id=d, state="running")]
    if ctx["params"].get("from_master"):
        busy = [d for d in busy if d != "trc_00_master_pipeline"]
    if busy:
        print(f"skipped: another pipeline run is active ({', '.join(busy)})")
        return False
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("SELECT to_regclass('trc.fact_telemetry') IS NOT NULL")
        if not cur.fetchone()[0]:
            print("skipped: the TRC mart has not been built yet (run trc_00_master_pipeline with refresh 0)")
            return False
    return True


def _stream(**ctx):
    from ingestion.trc_stream import stream_next
    p = ctx["params"]
    sent, waiting = stream_next(max_events=int(p["max_events"]), eps=float(p["events_per_second"]),
                                batch=int(p["micro_batch_size"]))
    print(f"streamed {sent:,} sensor readings, {waiting:,} still waiting")
    return sent


def _load(**ctx):
    from transform.run_trc import micro_batch
    sent = ctx["ti"].xcom_pull(task_ids="stream_next_sensor_readings") or 0
    micro_batch(events_streamed=sent)


with DAG(
    dag_id="trc_03_coldchain_microbatch",
    description="Every 3 minutes: stream new IoT readings, validate against medicine limits, update thermal exposure, raise alerts",
    default_args={**DEFAULT_ARGS, "retries": 1, "retry_delay": timedelta(seconds=20),
                  "execution_timeout": timedelta(minutes=10)},
    start_date=START, schedule="*/3 * * * *", catchup=False, tags=TAGS, max_active_runs=1,
    dagrun_timeout=timedelta(minutes=15),
    params={"max_events": Param(6000, type="integer", minimum=0, description="sensor readings per run"),
            "events_per_second": Param(400, type="number"),
            "micro_batch_size": Param(100, type="integer"),
            "from_master": Param(False, type="boolean", description="set by trc_00 when it runs the first micro-batch")},
) as dag:
    ready = ShortCircuitOperator(task_id="mart_ready_and_not_busy", python_callable=_ready)
    stream = PythonOperator(task_id="stream_next_sensor_readings", python_callable=_stream)
    load = PythonOperator(task_id="validate_load_and_raise_alerts", python_callable=_load)
    ready >> stream >> load
