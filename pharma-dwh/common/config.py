"""Central configuration. Every value can be overridden with an environment variable,
so the same code runs inside Docker (Airflow, API, watcher) and on a laptop."""
import os
from pathlib import Path

PROJECT_ROOT = Path(os.getenv("DWH_HOME", Path(__file__).resolve().parents[1]))
DATA_DIR = Path(os.getenv("DWH_DATA_DIR", PROJECT_ROOT / "data"))

SEED_DIR = DATA_DIR / "seed"          # the 7 original CSVs (historical load 2023-2025)
LANDING_DIR = DATA_DIR / "landing"    # watched folder: new batch files arrive here
ARCHIVE_DIR = DATA_DIR / "archive"    # files move here after a successful load
REJECTED_DIR = DATA_DIR / "rejected"  # files that failed completely
WAREHOUSE_DIR = DATA_DIR / "warehouse"
GENERATOR_STATE = DATA_DIR / "generator_state.json"

DUCKDB_PATH = Path(os.getenv("DWH_DUCKDB", WAREHOUSE_DIR / "pharma_dwh.duckdb"))

PG_HOST = os.getenv("PG_HOST", "localhost")
PG_PORT = int(os.getenv("PG_PORT", "5432"))
PG_DB = os.getenv("PG_DB", "pharma_dwh")
PG_USER = os.getenv("PG_USER", "postgres")
PG_PASSWORD = os.getenv("PG_PASSWORD", "postgres")

INGEST_API_URL = os.getenv("INGEST_API_URL", "http://localhost:8000")


def pg_dsn() -> str:
    return (f"host={PG_HOST} port={PG_PORT} dbname={PG_DB} "
            f"user={PG_USER} password={PG_PASSWORD} options='-c timezone=UTC'")


def duckdb_pg_attach() -> str:
    """Connection string DuckDB's postgres extension uses to read staging."""
    return (f"host={PG_HOST} port={PG_PORT} dbname={PG_DB} "
            f"user={PG_USER} password={PG_PASSWORD}")


for _d in (LANDING_DIR, ARCHIVE_DIR, REJECTED_DIR, WAREHOUSE_DIR, SEED_DIR):
    _d.mkdir(parents=True, exist_ok=True)
