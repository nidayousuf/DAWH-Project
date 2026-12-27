"""Enterprise DAG 2 - 24/7 real-time operations simulation (Phase 4).
Starts the multi-threaded generator (generator/realtime.py): five threads - manufacturing releases, shipments,
warehouse snapshots, sales (+ hospital demand) and IoT - release the next quarter's data along a shared simulated
clock. Files go through file-watcher -> API, IoT through /ingest/stream. trc_03 (every 3 min) turns the readings into
alerts; ent_00 (every 15 min) refreshes all marts. Stop it any time with 'Mark Failed' - the threads stop cleanly."""
from datetime import timedelta

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.python import PythonOperator

from dwh_common import START
from ent_common import ENT_TAGS, on_failure, on_success


def _simulate(**ctx):
    from generator.realtime import run
    p = ctx["params"]
    run(minutes=float(p["minutes"]), speed=float(p["speed"]), continuous=bool(p["continuous"]), refresh=int(p["start_refresh"]))


with DAG(
    dag_id="ent_02_realtime_simulation",
    description="Multi-threaded 24/7 generator: manufacturing, shipments, warehouse, sales, IoT in real time",
    default_args={"owner": "dwh-team", "retries": 0, "on_success_callback": on_success, "on_failure_callback": on_failure},
    start_date=START, schedule=None, catchup=False, max_active_runs=1, tags=ENT_TAGS,
    params={"minutes": Param(30, type="number", minimum=0, description="run time in real minutes (0 = until the data ends)"),
            "speed": Param(3600, type="number", minimum=60, description="simulated seconds per real second (3600 = 1 hour per second)"),
            "continuous": Param(False, type="boolean", description="after Jul-Sep 2026 continue with Oct-Dec 2026"),
            "start_refresh": Param(3, type="integer", minimum=3, maximum=4)},
) as dag:
    PythonOperator(task_id="run_multithreaded_generator", python_callable=_simulate, execution_timeout=timedelta(hours=3))
