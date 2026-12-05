"""Inventory DAG 0 - Master orchestration for one refresh cycle of the Inventory, Expiry & Replenishment mart (Phase 2).

    oversampling -> batch ingestion -> SDI transform (conformed Date and Medicine) -> INV transform -> INV queries & monitoring
                                    +-> stream ingestion (IoT)

It reuses Phase 1's DAGs for data generation, ingestion and the shared dimensions, so the Phase 1 master pipeline is
unchanged. Streaming ingestion runs beside the transform so that every refresh exercises all pipeline layers; the IoT
readings stay in staging and are modelled in Phase 3, so the inventory mart does not use them. Phase 4 will merge the master DAGs.

Trigger with {"refresh": 0} for the historical initial load, then {"refresh": 1} and {"refresh": 2}."""
import shutil

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.empty import EmptyOperator
from airflow.operators.python import BranchPythonOperator, PythonOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator

from dwh_common import DEFAULT_ARGS, START

TAGS = ["pharma_dwh", "phase2-inv", "master"]


def _branch(**ctx):
    return "stage_seed_files" if int(ctx["params"]["refresh"]) == 0 else "run_oversampling"


def _stage_seed(**_):
    from common import config
    for p in sorted(config.SEED_DIR.glob("*.csv")):   # history of all sources goes through the same watcher -> API path
        tmp = config.LANDING_DIR / (p.name + ".part")
        shutil.copy(p, tmp)
        tmp.rename(config.LANDING_DIR / p.name)


def trigger(task_id, dag_id):
    return TriggerDagRunOperator(task_id=task_id, trigger_dag_id=dag_id, conf={"refresh": "{{ params.refresh }}"},
                                 wait_for_completion=True, poke_interval=10, reset_dag_run=True,
                                 trigger_rule="none_failed_min_one_success")


with DAG(
    dag_id="inv_00_master_pipeline",
    description="End-to-end refresh of the Inventory, Expiry & Replenishment mart",
    default_args=DEFAULT_ARGS, start_date=START, schedule=None, catchup=False, tags=TAGS, max_active_runs=1,
    render_template_as_native_obj=True,
    params={"refresh": Param(1, type="integer", minimum=0, maximum=4, description="0 = historical load, 1..4 = generated quarter")},
) as dag:
    start = EmptyOperator(task_id="start")
    branch = BranchPythonOperator(task_id="initial_load_or_refresh", python_callable=_branch)
    seed = PythonOperator(task_id="stage_seed_files", python_callable=_stage_seed)
    gen = trigger("run_oversampling", "sdi_01_oversampling")
    batch = trigger("run_batch_ingestion", "sdi_02_batch_ingestion")
    sdi = trigger("run_sdi_transform_shared_dimensions", "sdi_04_sdi_transform")
    inv = trigger("run_inv_transform", "inv_01_inv_transform")
    mon = trigger("run_inv_queries_and_monitoring", "inv_02_inv_query_monitoring")
    stream = trigger("run_stream_ingestion", "sdi_03_stream_ingestion")
    end = EmptyOperator(task_id="refresh_complete")
    start >> branch >> [seed, gen]
    [seed, gen] >> batch >> sdi >> inv >> mon >> end
    batch >> stream >> end
