"""Phase 4 - 24/7 real-time operations simulator (multi-threaded data generator).

Five producer threads run at the same time, one per business process, and share one simulated clock:

    manufacturing  batch releases            -> small CSV drops in data/landing  (file-watcher -> API -> stg)
    shipments      manufacturer deliveries    -> small CSV drops in data/landing
    warehouse      daily storage snapshots    -> small CSV drops in data/landing
    sales          pharmacy sales (+ monthly hospital demand) -> small CSV drops in data/landing
    iot            sensor readings            -> POST /ingest/stream every 2 seconds (no file)

Where the rows come from: the oversampling generator (generator.generate) synthesises the next quarter
(refresh 3 = Jul-Sep 2026, then refresh 4 = Oct-Dec 2026). The simulator does not dump that quarter at once:
every thread only releases the rows whose business timestamp is <= the simulated clock, so data arrives
the way it would in a live company - releases, shipments, snapshots, sales and sensor readings interleaved.
By default 1 real second = 1 simulated hour (a quarter takes about 37 minutes); --speed changes that.

Health: every thread writes a heartbeat to meta.rt_thread_status and one row per emit to meta.rt_generator_log
(rows, delivery latency, errors). Grafana dashboard 9 (Enterprise DE Observability) reads both.

Run:   python -m generator.realtime --minutes 30            (or Airflow DAG ent_02_realtime_simulation)
       python -m generator.realtime --minutes 0 --continuous (runs until stopped: 24/7 mode)
"""
import argparse
import json
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

from common import config, db

RT_DIR = config.DATA_DIR / "realtime"
STREAM_DIR = config.DATA_DIR / "stream"
STATE = RT_DIR / "_rt_state.json"
QUARTER_START = {3: "2026-07-01", 4: "2026-10-01"}

DDL = """
CREATE SCHEMA IF NOT EXISTS meta;
CREATE TABLE IF NOT EXISTS meta.rt_generator_log (
    log_id bigserial PRIMARY KEY, logged_at timestamptz DEFAULT now(), session_id text, thread text,
    sim_time timestamp, rows_emitted int, target text, latency_ms numeric, status text, note text);
CREATE TABLE IF NOT EXISTS meta.rt_thread_status (
    thread text PRIMARY KEY, session_id text, status text, last_beat timestamptz, sim_time timestamp,
    rows_total bigint, emits bigint, errors bigint, rows_waiting bigint, note text);
CREATE INDEX IF NOT EXISTS rt_log_time ON meta.rt_generator_log (logged_at);
"""

# thread -> (source key, file prefix, event-time column, seconds between emits)
THREADS = {
    "manufacturing": ("manufacturing", "02_manufacturing_data", "ReleaseOrOrder", 20),
    "shipments": ("delivery", "03_manufacturer_delivery_data", "DispatchDate", 15),
    "warehouse": ("warehouse", "04_warehouse_data", "SnapshotDate", 10),
    "sales": ("sales", "05_pharmacy_sales_data", "SalesTimestampUTC", 6),
    "iot": ("iot", "07_iot_streaming_data", "EventTimestampUTC", 2),
}


class SimClock:
    """Simulated business time shared by all threads."""

    def __init__(self, start: datetime, speed: float):
        self.start, self.speed, self.t0 = start, speed, time.monotonic()

    def now(self) -> datetime:
        return self.start + timedelta(seconds=(time.monotonic() - self.t0) * self.speed)


def _state():
    try:
        return json.loads(STATE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def prepare_quarter(refresh: int) -> dict:
    """Generates the quarter once (if needed) into data/realtime and returns the file of each source."""
    RT_DIR.mkdir(parents=True, exist_ok=True)
    files = {k: sorted(RT_DIR.glob(f"{p}__refresh_{refresh}__*.csv")) for k, (_, p, _, _) in THREADS.items()}
    if not all(files.values()):
        from generator.generate import generate
        print(f"[rt] generating refresh {refresh} into {RT_DIR}")
        generate(refresh, out_dir=RT_DIR)
        # the IoT file goes to data/stream by default: move it, so only this simulator streams it
        for p in STREAM_DIR.glob(f"07_iot_streaming_data__refresh_{refresh}__*.csv"):
            shutil.move(str(p), RT_DIR / p.name)
        files = {k: sorted(RT_DIR.glob(f"{p}__refresh_{refresh}__*.csv")) for k, (_, p, _, _) in THREADS.items()}
    out = {k: v[0] for k, v in files.items()}
    out["master"] = sorted(RT_DIR.glob(f"01_master_data__refresh_{refresh}__*.csv"))[0]
    out["demand"] = sorted(RT_DIR.glob(f"06_hospital_demand_data__refresh_{refresh}__*.csv"))[0]
    return out


def _event_time(df: pd.DataFrame, col: str) -> pd.Series:
    if col == "ReleaseOrOrder":     # a manufacturing order is reported when its batch is released
        rel = pd.to_datetime(df["BatchReleaseDate"], errors="coerce")
        return rel.fillna(pd.to_datetime(df["OrderDate"], errors="coerce"))
    return pd.to_datetime(df[col], errors="coerce", format="mixed", utc=True).dt.tz_convert(None)


class Producer(threading.Thread):
    def __init__(self, name, path: Path, clock: SimClock, session: str, refresh: int, stop: threading.Event,
                 extra: Path = None):
        super().__init__(name=name, daemon=True)
        self.key, self.prefix, self.col, self.every = THREADS[name]
        self.clock, self.session, self.refresh, self.stop_ev = clock, session, refresh, stop
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        # every row is released inside its quarter: rows without a usable date go first, later dates at quarter end
        q0 = pd.Timestamp(QUARTER_START[refresh])
        q1 = q0 + pd.DateOffset(months=3) - pd.Timedelta(seconds=1)
        df["_t"] = _event_time(df, self.col).fillna(q0).clip(lower=q0, upper=q1)
        self.df = df.sort_values("_t", kind="stable").reset_index(drop=True)
        self.pos = 0
        self.extra = extra                      # hospital demand rides with the sales thread (monthly)
        self.demand = None
        if extra is not None:
            d = pd.read_csv(extra, dtype=str, keep_default_na=False)
            d["_t"] = pd.to_datetime(d.iloc[:, 1], errors="coerce")
            self.demand, self.dpos = d.sort_values("_t", kind="stable").reset_index(drop=True), 0
        self.rows_total = self.emits = self.errors = 0
        self.seq = 0

    # ---- health -------------------------------------------------------------------------------------------
    def _log(self, sim, rows, target, latency_ms, status, note=""):
        try:
            with db.pg_conn() as c, c.cursor() as cur:
                cur.execute("""INSERT INTO meta.rt_generator_log (session_id, thread, sim_time, rows_emitted, target,
                               latency_ms, status, note) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                            (self.session, self.name, sim, int(rows), target, latency_ms, status, note[:300]))
        except Exception as exc:  # noqa: BLE001  (logging must never kill the producer)
            print(f"[rt:{self.name}] log failed: {exc}")

    def _beat(self, status, sim, note=""):
        try:
            with db.pg_conn() as c, c.cursor() as cur:
                cur.execute("""INSERT INTO meta.rt_thread_status (thread, session_id, status, last_beat, sim_time, rows_total,
                               emits, errors, rows_waiting, note) VALUES (%s,%s,%s,now(),%s,%s,%s,%s,%s,%s)
                               ON CONFLICT (thread) DO UPDATE SET session_id=EXCLUDED.session_id, status=EXCLUDED.status,
                               last_beat=now(), sim_time=EXCLUDED.sim_time, rows_total=EXCLUDED.rows_total,
                               emits=EXCLUDED.emits, errors=EXCLUDED.errors, rows_waiting=EXCLUDED.rows_waiting,
                               note=EXCLUDED.note""",
                            (self.name, self.session, status, sim, int(self.rows_total), int(self.emits), int(self.errors),
                             int(len(self.df) - self.pos), note[:300]))
        except Exception as exc:  # noqa: BLE001
            print(f"[rt:{self.name}] heartbeat failed: {exc}")

    # ---- delivery -----------------------------------------------------------------------------------------
    def _drop_file(self, prefix, chunk):
        self.seq += 1
        name = f"{prefix}__refresh_{self.refresh}__rt_{self.session}_{self.seq:05d}.csv"
        tmp = config.LANDING_DIR / (name + ".part")
        chunk.drop(columns=["_t"]).to_csv(tmp, index=False)
        tmp.rename(config.LANDING_DIR / name)          # atomic: the watcher never sees half a file
        return name

    def _post_iot(self, chunk):
        now = datetime.now(timezone.utc).isoformat()
        sent = 0
        for i in range(0, len(chunk), 200):
            part = chunk.iloc[i:i + 200].drop(columns=["_t"]).copy()
            part["source_created_at"] = now
            r = requests.post(f"{config.INGEST_API_URL}/ingest/stream", timeout=60,
                              json={"run_label": f"realtime_refresh_{self.refresh}", "window_start": now,
                                    "events": part.to_dict("records")})
            r.raise_for_status()
            sent += len(part)
        return f"/ingest/stream x{(len(chunk) + 199) // 200}"

    def emit_due(self):
        sim = self.clock.now()
        end = int(self.df["_t"].searchsorted(pd.Timestamp(sim), side="right"))
        due = self.df.iloc[self.pos:end]
        if self.demand is not None:              # demand rows of a month are released on its first day
            dend = int(self.demand["_t"].searchsorted(pd.Timestamp(sim), side="right"))
            if dend > self.dpos:
                self._drop_file("06_hospital_demand_data", self.demand.iloc[self.dpos:dend])
                self.dpos = dend
        if due.empty:
            return 0
        t0 = time.perf_counter()
        try:
            target = self._post_iot(due) if self.key == "iot" else self._drop_file(self.prefix, due)
            self.pos = end
            self.rows_total += len(due)
            self.emits += 1
            self._log(sim, len(due), target, round((time.perf_counter() - t0) * 1000, 1), "OK")
            return len(due)
        except Exception as exc:  # noqa: BLE001  - retried on the next tick, the rows stay pending
            self.errors += 1
            self._log(sim, 0, self.key, round((time.perf_counter() - t0) * 1000, 1), "ERROR", f"{type(exc).__name__}: {exc}")
            return 0

    def run(self):
        self._beat("RUNNING", self.clock.now())
        while not self.stop_ev.is_set():
            n = self.emit_due()
            sim = self.clock.now()
            done = self.pos >= len(self.df)
            self._beat("FINISHED" if done else "RUNNING", sim, f"last emit {n} rows")
            if done:
                break
            self.stop_ev.wait(self.every)
        if self.stop_ev.is_set() and self.pos < len(self.df):
            self._beat("STOPPED", self.clock.now(), "stopped by the operator / time limit")


def run(minutes: float = 30, speed: float = 3600, continuous: bool = False, refresh: int = 3):
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute(DDL)
    session = datetime.now().strftime("%m%d%H%M%S")
    deadline = time.monotonic() + minutes * 60 if minutes else None
    while refresh in QUARTER_START:
        files = prepare_quarter(refresh)
        # master data first (full snapshot of the quarter): dimensions must arrive before facts
        shutil.copy(files["master"], config.LANDING_DIR / (files["master"].stem + f"__rt_{session}.csv.part"))
        (config.LANDING_DIR / (files["master"].stem + f"__rt_{session}.csv.part")).rename(
            config.LANDING_DIR / (files["master"].stem + f"__rt_{session}.csv"))
        clock = SimClock(datetime.fromisoformat(QUARTER_START[refresh]), speed)
        stop = threading.Event()
        threads = [Producer(n, files[n], clock, session, refresh, stop, extra=files["demand"] if n == "sales" else None)
                   for n in THREADS]
        print(f"[rt] session {session}: refresh {refresh} from {QUARTER_START[refresh]}, speed x{speed:g}, "
              f"{len(threads)} threads, " + ", ".join(f"{t.name}={len(t.df):,} rows" for t in threads))
        for t in threads:
            t.start()
        try:
            while any(t.is_alive() for t in threads):
                if deadline and time.monotonic() > deadline:
                    stop.set()
                    break
                time.sleep(5)
                print(f"[rt] sim {clock.now():%Y-%m-%d %H:%M}  " +
                      "  ".join(f"{t.name}:{t.rows_total:,}" for t in threads))
        except KeyboardInterrupt:
            stop.set()
        for t in threads:
            t.join(timeout=30)
        if stop.is_set() or not continuous:
            break
        refresh += 1                                    # 24/7: roll on to the next quarter
    print("[rt] simulator finished")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=30, help="how long to run (0 = until the data ends / Ctrl+C)")
    ap.add_argument("--speed", type=float, default=3600, help="simulated seconds per real second (3600 = 1 h/s)")
    ap.add_argument("--continuous", action="store_true", help="after refresh 3 continue with refresh 4")
    ap.add_argument("--refresh", type=int, default=3, choices=sorted(QUARTER_START))
    a = ap.parse_args()
    run(a.minutes, a.speed, a.continuous, a.refresh)
