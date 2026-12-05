"""Inventory DAG 2 - Analytical query layer & storage observability for the Inventory mart (Phase 2).
Runs the inventory query catalogue (base vs summary table, timed and logged), captures the storage metrics of the
inv schema, and signals the BI layer to refresh. Logs go to meta.inv_* tables so Phase 1's dashboards are unchanged."""
from airflow import DAG
from airflow.models.param import Param
from airflow.operators.python import PythonOperator

from dwh_common import DEFAULT_ARGS, START, refresh_label

TAGS = ["pharma_dwh", "phase2-inv"]


def _queries(**ctx):
    from query.run_inv_queries import run
    run(refresh_label(ctx), repeat=3, inject_error=ctx["params"]["include_negative_test"])


def _storage(**ctx):
    from monitoring.inv_storage_metrics import capture
    capture(refresh_label(ctx))


def _bi_refresh(**ctx):
    """Power BI Desktop: press Refresh. Power BI Service: call the dataset refresh REST API here."""
    from common import db
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("""INSERT INTO meta.mart_refresh_log (mart, refresh_label, started_at, finished_at, duration_seconds,
                       object_name, status) VALUES ('INV', %s, now(), now(), 0, 'BI refresh signal', 'READY')""", (refresh_label(ctx),))
    print("Inventory mart published - the inventory dashboard can refresh now.")


with DAG(
    dag_id="inv_02_inv_query_monitoring",
    description="Timed inventory queries + storage metrics + BI refresh signal",
    default_args=DEFAULT_ARGS, start_date=START, schedule=None, catchup=False, tags=TAGS,
    params={"refresh": Param(1, type="integer", minimum=0, maximum=4),
            "include_negative_test": Param(True, type="boolean")},
) as dag:
    q = PythonOperator(task_id="run_timed_inventory_queries", python_callable=_queries)
    s = PythonOperator(task_id="capture_inv_storage_metrics", python_callable=_storage)
    b = PythonOperator(task_id="signal_bi_refresh", python_callable=_bi_refresh)
    [q, s] >> b
