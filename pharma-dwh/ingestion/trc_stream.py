"""Micro-batch IoT streaming for Phase 3 (Traceability & Cold Chain mart).

Every run of DAG trc_03 (every 3 minutes) calls stream_next(): it takes the next slice of the generated sensor
readings that have not reached staging yet, in event-time order (oldest first, like a live feed), and POSTs them
in small micro-batches to the ingestion API (/ingest/stream). The API validates them, commits the good rows to
stg.iot_readings and records latency / throughput / malformed counts in meta.stream_metrics, exactly as in Phase 1.

Progress per file is kept in data/stream/_trc_offsets.json. Rows already in staging (for example the part that
Phase 1's stream DAG sent) are skipped, so nothing is sent twice. A fully streamed file is also added to
data/stream/_streamed.json, so Phase 1's stream DAG will not send it again.

Usage: python -m ingestion.trc_stream --max-events 6000 --eps 400 --batch 100
"""
import argparse
import json
import time
from datetime import datetime, timezone

import pandas as pd
import requests

from common import config, db

STREAM_DIR = config.DATA_DIR / "stream"
OFFSETS = STREAM_DIR / "_trc_offsets.json"
DONE = STREAM_DIR / "_streamed.json"


def _load_json(path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return default


def _staged_ids(first, last):
    """Sensor reading ids between first and last that are already in staging."""
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("SELECT to_regclass('stg.iot_readings') IS NOT NULL")
        if not cur.fetchone()[0]:
            return set()
        cur.execute("SELECT sensor_reading_id FROM stg.iot_readings WHERE sensor_reading_id BETWEEN %s AND %s", (first, last))
        return {r[0] for r in cur.fetchall()}


def pending_files():
    offsets = _load_json(OFFSETS, {})
    files = []
    for p in sorted(STREAM_DIR.glob("07_iot*.csv")):
        n_rows = offsets.get(p.name, {}).get("rows")
        if n_rows is None or offsets[p.name]["sent"] < n_rows:
            files.append(p)
    return files, offsets


def stream_next(max_events=6000, eps=400, batch=100):
    """Streams up to max_events not-yet-staged readings. Returns (events sent, events still waiting)."""
    files, offsets = pending_files()
    sent_total = 0
    for path in files:
        if sent_total >= max_events:
            break
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        df = df.sort_values(["EventTimestampUTC", "SensorReadingID"], kind="stable").reset_index(drop=True)
        state = offsets.setdefault(path.name, {"sent": 0})
        state["rows"] = len(df)
        start = state["sent"]
        todo = df.iloc[start:start + (max_events - sent_total)]
        ids = todo.SensorReadingID[todo.SensorReadingID != ""]
        staged = _staged_ids(ids.min(), ids.max()) if len(ids) else set()
        fresh = todo[~todo.SensorReadingID.isin(staged)]
        label = path.name.split("__")[1] if "__" in path.name else "stream"
        interval = batch / eps
        for i in range(0, len(fresh), batch):
            t0 = time.perf_counter()
            chunk = fresh.iloc[i:i + batch].copy()
            now = datetime.now(timezone.utc)
            chunk["source_created_at"] = now.isoformat()
            payload = {"run_label": f"{label}_micro", "window_start": now.isoformat(), "events": chunk.to_dict("records")}
            r = requests.post(f"{config.INGEST_API_URL}/ingest/stream", json=payload, timeout=60)
            r.raise_for_status()
            time.sleep(max(0.0, interval - (time.perf_counter() - t0)))
        state["sent"] = start + len(todo)
        sent_total += len(todo)
        OFFSETS.write_text(json.dumps(offsets, indent=1))
        print(f"{path.name}: sent {len(fresh):,} new readings (skipped {len(todo) - len(fresh):,} already staged), "
              f"progress {state['sent']:,}/{state['rows']:,}")
        if state["sent"] >= state["rows"]:
            done = set(_load_json(DONE, []))
            done.add(path.name)
            DONE.write_text(json.dumps(sorted(done)))
    waiting = 0
    for p in STREAM_DIR.glob("07_iot*.csv"):
        st = offsets.get(p.name)
        if st is None:
            waiting += max(sum(1 for _ in open(p)) - 1, 0)
        else:
            waiting += st.get("rows", 0) - st.get("sent", 0)
    return sent_total, waiting


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-events", type=int, default=6000)
    ap.add_argument("--eps", type=float, default=400)
    ap.add_argument("--batch", type=int, default=100)
    a = ap.parse_args()
    sent, waiting = stream_next(a.max_events, a.eps, a.batch)
    print(f"streamed {sent:,} events, {waiting:,} still waiting")
