"""Traceability DAG 0 - Master orchestration for one refresh cycle of the Traceability & Cold Chain Performance
mart (Phase 3).

    oversampling -> batch ingestion -> SDI transform (Date, Medicine) -> INV transform (Warehouse, Zone, Carrier, Batch)
                 -> TRC transform -> TRC queries & monitoring -> Phase 1 / Phase 2 storage & query monitoring
                 -> first IoT micro-batch

It reuses the Phase 1 and Phase 2 DAGs for data generation, batch ingestion and the conformed dimensions, so their
master pipelines are unchanged. Refresh 0 loads the historical IoT file through the batch path. For refresh 1 and 2
the new quarter's sensor readings are NOT loaded in one go: they are streamed by trc_03_coldchain_microbatch, which
runs every 3 minutes (this master runs the first micro-batch at the end), so the cold-chain dashboards fill up live.

Trigger with {"refresh": 0} for the historical initial load, then {"refresh": 1} and {"refresh": 2}."""
import shutil

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.empty import EmptyOperator
from airflow.operators.python import BranchPythonOperator, PythonOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator

from dwh_common import DEFAULT_ARGS, START

TAGS = ["pharma_dwh", "phase3-trc", "master"]


def _branch(**ctx):
    return "stage_seed_files" if int(ctx["params"]["refresh"]) == 0 else "run_oversampling"


def _stage_seed(**_):
    from common import config
    for p in sorted(config.SEED_DIR.glob("*.csv")):   # history of all sources goes through the same watcher -> API path
        tmp = config.LANDING_DIR / (p.name + ".part")
        shutil.copy(p, tmp)
        tmp.rename(config.LANDING_DIR / p.name)


def trigger(task_id, dag_id, conf=None):
    return TriggerDagRunOperator(task_id=task_id, trigger_dag_id=dag_id,
                                 conf=conf or {"refresh": "{{ params.refresh }}"},
                                 wait_for_completion=True, poke_interval=10, reset_dag_run=True,
                                 trigger_rule="none_failed_min_one_success")


with DAG(
    dag_id="trc_00_master_pipeline",
    description="End-to-end refresh of the Traceability & Cold Chain Performance mart",
    default_args=DEFAULT_ARGS, start_date=START, schedule=None, catchup=False, tags=TAGS, max_active_runs=1,
    render_template_as_native_obj=True,
    params={"refresh": Param(1, type="integer", minimum=0, maximum=4, description="0 = historical load, 1..4 = generated quarter"),
            "first_microbatch_events": Param(6000, type="integer", minimum=0,
                                             description="sensor readings streamed by the first micro-batch at the end")},
) as dag:
    start = EmptyOperator(task_id="start")
    branch = BranchPythonOperator(task_id="initial_load_or_refresh", python_callable=_branch)
    seed = PythonOperator(task_id="stage_seed_files", python_callable=_stage_seed)
    gen = trigger("run_oversampling", "sdi_01_oversampling")
    batch = trigger("run_batch_ingestion", "sdi_02_batch_ingestion")
    sdi = trigger("run_sdi_transform_conformed_date_medicine", "sdi_04_sdi_transform")
    inv = trigger("run_inv_transform_conformed_warehouse_carrier", "inv_01_inv_transform")
    trc = trigger("run_trc_transform", "trc_01_trc_transform")
    mon = trigger("run_trc_queries_and_monitoring", "trc_02_trc_query_monitoring")
    sdi_mon = trigger("run_sdi_queries_and_storage_metrics", "sdi_05_query_monitoring")
    inv_mon = trigger("run_inv_queries_and_storage_metrics", "inv_02_inv_query_monitoring")
    micro = trigger("run_first_iot_microbatch", "trc_03_coldchain_microbatch",
                    conf={"max_events": "{{ params.first_microbatch_events }}", "from_master": True})
    end = EmptyOperator(task_id="refresh_complete")
    start >> branch >> [seed, gen]
    [seed, gen] >> batch >> sdi >> inv >> trc >> mon >> sdi_mon >> inv_mon >> micro >> end
