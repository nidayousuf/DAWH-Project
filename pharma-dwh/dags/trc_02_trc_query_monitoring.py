"""Traceability DAG 2 - Analytical query layer & storage observability for the Traceability & Cold Chain mart
(Phase 3). Runs the cold-chain query catalogue (base fact vs hourly / daily summary table, timed and logged),
captures the storage metrics of the trc schema, and signals the BI layer to refresh. Logs go to meta.trc_* tables
so the Phase 1 and Phase 2 dashboards are unchanged."""
from airflow import DAG
from airflow.models.param import Param
from airflow.operators.python import PythonOperator

from dwh_common import DEFAULT_ARGS, START, refresh_label

TAGS = ["pharma_dwh", "phase3-trc"]


def _queries(**ctx):
    from query.run_trc_queries import run
    run(refresh_label(ctx), repeat=3, inject_error=ctx["params"]["include_negative_test"])


def _storage(**ctx):
    from monitoring.trc_storage_metrics import capture
    capture(refresh_label(ctx))


def _bi_refresh(**ctx):
    """Power BI Desktop: press Refresh. Power BI Service: call the dataset refresh REST API here."""
    from common import db
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("""INSERT INTO meta.mart_refresh_log (mart, refresh_label, started_at, finished_at, duration_seconds,
                       object_name, status) VALUES ('TRC', %s, now(), now(), 0, 'BI refresh signal', 'READY')""", (refresh_label(ctx),))
    print("Traceability mart published - the cold-chain dashboard can refresh now.")


with DAG(
    dag_id="trc_02_trc_query_monitoring",
    description="Timed cold-chain queries + storage metrics + BI refresh signal",
    default_args=DEFAULT_ARGS, start_date=START, schedule=None, catchup=False, tags=TAGS,
    params={"refresh": Param(1, type="integer", minimum=0, maximum=4),
            "include_negative_test": Param(True, type="boolean")},
) as dag:
    q = PythonOperator(task_id="run_timed_coldchain_queries", python_callable=_queries)
    s = PythonOperator(task_id="capture_trc_storage_metrics", python_callable=_storage)
    b = PythonOperator(task_id="signal_bi_refresh", python_callable=_bi_refresh)
    q >> s >> b
