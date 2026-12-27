"""Shared settings of the Phase 4 enterprise DAGs (not a DAG itself): retry policy, SLA targets and the callbacks
that record every task attempt in meta.ent_task_log (read by Grafana dashboard 9)."""
from datetime import timedelta

from dwh_common import START  # noqa: F401  (also puts the project code on sys.path)

ENT_TAGS = ["pharma_dwh", "phase4-enterprise"]

# Retry policy: 3 retries with exponential back-off (20 s, 40 s, 80 s ... capped at 5 min).
ENT_RETRY = {
    "retries": 3,
    "retry_delay": timedelta(seconds=20),
    "retry_exponential_backoff": True,
    "max_retry_delay": timedelta(minutes=5),
}


def _log(context, state, note=""):
    try:
        from common import db
        ti = context["task_instance"]
        task = context["task"]
        sla = task.sla.total_seconds() if getattr(task, "sla", None) else None
        dur = ti.duration
        if dur is None and ti.start_date is not None:
            from datetime import datetime, timezone
            dur = (datetime.now(timezone.utc) - ti.start_date).total_seconds()
        with db.pg_conn() as c, c.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS meta.ent_task_log (log_id bigserial PRIMARY KEY, logged_at timestamptz DEFAULT now(),
                           dag_id text, task_id text, run_id text, state text, try_number int, duration_seconds numeric,
                           sla_seconds numeric, sla_met boolean, note text)""")
            cur.execute("""INSERT INTO meta.ent_task_log (dag_id, task_id, run_id, state, try_number, duration_seconds, sla_seconds, sla_met, note)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (ti.dag_id, ti.task_id, ti.run_id, state, ti.try_number, round(dur or 0, 2), sla,
                         None if sla is None or dur is None else dur <= sla, note[:300]))
    except Exception as exc:  # noqa: BLE001  (monitoring must never fail a task)
        print(f"ent_task_log write failed: {exc}")


def on_success(context):
    _log(context, "success")


def on_failure(context):
    _log(context, "failed", str(context.get("exception") or ""))


def on_retry(context):
    _log(context, "up_for_retry", str(context.get("exception") or ""))


def sla_miss(dag, task_list, blocking_task_list, slas, blocking_tis):
    """Airflow calls this when a task of a scheduled run finishes later than its SLA."""
    try:
        from common import db
        with db.pg_conn() as c, c.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS meta.ent_sla_log (sla_id bigserial PRIMARY KEY, logged_at timestamptz DEFAULT now(),
                           dag_id text, task_list text, note text)""")
            cur.execute("INSERT INTO meta.ent_sla_log (dag_id, task_list, note) VALUES (%s,%s,%s)",
                        (dag.dag_id, str(task_list)[:500], f"blocking: {blocking_task_list}"[:300]))
    except Exception as exc:  # noqa: BLE001
        print(f"ent_sla_log write failed: {exc}")


ENT_DEFAULT_ARGS = {
    "owner": "dwh-team",
    **ENT_RETRY,
    "execution_timeout": timedelta(minutes=40),
    "on_success_callback": on_success,
    "on_failure_callback": on_failure,
    "on_retry_callback": on_retry,
}
