"""Postgres helpers: connections, staging DDL from the source contract, fast COPY loads."""
import io
import json
from contextlib import contextmanager
from pathlib import Path

import pandas as pd
import psycopg2

from common import config
from common.schema import SOURCES

INIT_SQL = Path(__file__).resolve().parents[1] / "sql" / "postgres" / "00_init.sql"


@contextmanager
def pg_conn():
    conn = psycopg2.connect(config.pg_dsn())
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_metadata():
    with pg_conn() as c, c.cursor() as cur:
        cur.execute(INIT_SQL.read_text())


def _pg_type(col: str, spec: dict) -> str:
    if col in spec["dates"]:
        return "DATE"
    if col in spec["timestamps"]:
        return "TIMESTAMP"
    if col in spec["ints"]:
        return "BIGINT"
    if col in spec["floats"]:
        return "DOUBLE PRECISION"
    return "TEXT"


AUDIT_COLS = ["load_batch_id", "source_file", "ingested_at"]


def ensure_staging_table(key: str, columns: list[str]):
    """Creates stg.<table> the first time a source is seen. Later files must have the same
    columns (schema-drift check); unknown columns raise an error instead of being lost."""
    spec = SOURCES[key]
    table = spec["table"]
    with pg_conn() as c, c.cursor() as cur:
        cur.execute("""SELECT column_name FROM information_schema.columns
                       WHERE table_schema='stg' AND table_name=%s""", (table,))
        existing = {r[0] for r in cur.fetchall()}
        if not existing:
            cols = ",\n  ".join(f'"{col}" {_pg_type(col, spec)}' for col in columns)
            extra = ""
            if key == "iot":
                # streaming latency: when the source created the row vs when Postgres stored it
                extra = (",\n  source_created_at TIMESTAMPTZ"
                         ",\n  db_inserted_at TIMESTAMPTZ DEFAULT clock_timestamp()")
            cur.execute(f"""CREATE TABLE stg.{table} (
  {cols},
  load_batch_id BIGINT,
  source_file TEXT,
  ingested_at TIMESTAMPTZ DEFAULT now(){extra})""")
            pk = ", ".join(spec["pk"])
            cur.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_pk ON stg.{table} ({pk})")
            cur.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_batch ON stg.{table} (load_batch_id)")
        else:
            drift = set(columns) - existing
            if drift:
                raise ValueError(f"Schema drift in {key}: unexpected columns {sorted(drift)}")


def existing_keys(key: str, keys: pd.Series) -> set:
    """Primary keys already in staging, so a re-dropped file does not create duplicates.
    `keys` holds the (possibly composite) key joined with '|'."""
    spec = SOURCES[key]
    if keys.empty:
        return set()
    expr = " || '|' || ".join(f"s.{c}::text" for c in spec["pk"])
    with pg_conn() as c, c.cursor() as cur:
        cur.execute("CREATE TEMP TABLE _k (k TEXT) ON COMMIT DROP")
        buf = io.StringIO("\n".join(keys.astype(str)) + "\n")
        cur.copy_expert("COPY _k FROM STDIN", buf)
        cur.execute(f"SELECT k FROM _k JOIN stg.{spec['table']} s ON ({expr}) = _k.k")
        return {r[0] for r in cur.fetchall()}


def copy_dataframe(df: pd.DataFrame, schema_table: str):
    """Bulk insert with COPY (≈20x faster than row inserts for the 500k-row sales file)."""
    if df.empty:
        return 0
    buf = io.StringIO()
    df.to_csv(buf, index=False, header=False, na_rep="\\N", date_format="%Y-%m-%d %H:%M:%S.%f")
    buf.seek(0)
    cols = ", ".join(f'"{c}"' for c in df.columns)
    with pg_conn() as c, c.cursor() as cur:
        cur.copy_expert(
            f"COPY {schema_table} ({cols}) FROM STDIN WITH (FORMAT csv, NULL '\\N')", buf)
    return len(df)


def log_rejects(batch_id, key, channel, rejected: pd.DataFrame, reasons: pd.Series):
    if rejected.empty:
        return
    pk = SOURCES[key]["pk"]
    rows = pd.DataFrame({
        "batch_id": batch_id,
        "source_key": key,
        "channel": channel,
        "record_key": rejected[pk].astype(str).agg("|".join, axis=1),
        "reason": reasons.loc[rejected.index].str.rstrip("; "),
        "raw_record": [json.dumps({k: (None if pd.isna(v) else str(v)) for k, v in r.items()})
                       for r in rejected.to_dict("records")],
    })
    copy_dataframe(rows, "meta.rejected_records")
