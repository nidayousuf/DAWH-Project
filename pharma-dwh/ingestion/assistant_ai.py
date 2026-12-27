"""Online / AI mode for the "Ask me" assistant.

When the rule-based assistant cannot answer, the question goes to a language model through any
OpenAI-compatible chat API. The model writes one read-only SQL query over the warehouse, we run it
safely, and the model turns the rows into a short plain-English answer.

Pick the model in assistant_ai.env (next to docker-compose.yml, never committed):
  * Online, free key:  Google Gemini      LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
  * Offline, no key:   Ollama on laptop   LLM_BASE_URL=http://host.docker.internal:11434/v1
  * Any other OpenAI-compatible API (OpenAI, Groq, ...).
If the file is missing or the model cannot be reached, the assistant simply stays in offline mode.
"""
import json
import re
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import requests

from common import db

ENV_FILE = Path(__file__).resolve().parents[1] / "assistant_ai.env"

# tables the model may read (schema.table); only those that exist are offered
ALLOWED = ["sdi.agg_sales_month", "sdi.fact_demand", "sdi.dim_medicine", "sdi.dim_location", "sdi.dim_pharmacy",
           "sdi.dim_hospital", "sdi.dim_date", "sdi.agg_medicine_velocity",
           "ent.agg_medicine_month", "ent.agg_warehouse_month", "ent.dim_medicine", "ent.dim_month", "ent.mart_freshness",
           "inv.dim_warehouse"]
NOTES = """Notes:
- sdi.agg_sales_month = monthly pharmacy sales (one row per month, medicine, pharmacy, location, channel). Use it for sales questions.
  channel_group is 'Retail', 'Hospital' or 'E-commerce'. Money columns are in US dollars.
- sdi.fact_demand = monthly hospital demand (requested, received, consumed, unfulfilled, stockout_days); join sdi.dim_date on date_key for the month.
- Join medicines with med_key (sdi) or med_id (ent). Medicine names are in med_name; match names with ILIKE '%name%'.
- ent.agg_medicine_month = one row per medicine and month joining sales, demand, supply (released, delivered, OTIF lines),
  month-end stock (qty_closing, stockout_pairs, overstock_pairs, expiry value) and cold chain (lots_over_budget, lines_with_shock).
- ent.agg_warehouse_month = one row per warehouse and month (stock value, OTIF lines, hours out of range, excursion events);
  join inv.dim_warehouse on warehouse_key for the warehouse name.
- OTIF % = otif_lines / delivery_lines. Fill rate % = qty_received / qty_requested.
- "This quarter/month/year" means the latest one in the data (data through {through}), not today's date."""

SYSTEM = """You are "Ask me", the help assistant inside a pharmaceutical data-warehouse dashboard (Power BI).
Managers ask short questions in plain English (sometimes Roman Urdu). Answer in simple words.
You can read these PostgreSQL tables (schema.table: columns):
{schema}
{notes}

Reply with ONE JSON object and nothing else:
- If the question needs numbers from the data: {{"type": "sql", "sql": "<one PostgreSQL SELECT query>"}}
  The query must be a single SELECT (or WITH ... SELECT), use only the tables above, round money to 0 decimals, and return at most 20 rows.
- If it does not need data (a definition, how to read a chart, general pharma or business question): {{"type": "text", "answer": "<2-4 short sentences>"}}
- If it is unrelated to pharma, sales, supply chain, data or the dashboard: {{"type": "text", "answer": "<one polite sentence saying you help with the dashboard and its data>"}}"""

ANSWER = """Question: {q}
SQL that was run: {sql}
Result rows (JSON): {rows}
Write the answer for a busy manager in 1-3 short sentences: lead with the number, use $ and thousands separators,
name the period. Do not mention SQL or tables. If there are no rows, say no data was found for that selection."""


def settings():
    cfg = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg if cfg.get("LLM_BASE_URL") and cfg.get("LLM_MODEL") else None


def status():
    cfg = settings()
    if not cfg:
        return {"ai": False, "mode": "offline", "detail": "No assistant_ai.env: rules only"}
    online = "localhost" not in cfg["LLM_BASE_URL"] and "host.docker.internal" not in cfg["LLM_BASE_URL"]
    return {"ai": True, "mode": "online" if online else "offline-ai", "model": cfg["LLM_MODEL"]}


def _chat(cfg, messages, timeout=60):
    headers = {"Content-Type": "application/json"}
    if cfg.get("LLM_API_KEY"):
        headers["Authorization"] = f"Bearer {cfg['LLM_API_KEY']}"
    r = requests.post(cfg["LLM_BASE_URL"].rstrip("/") + "/chat/completions", headers=headers, timeout=timeout,
                      json={"model": cfg["LLM_MODEL"], "messages": messages, "temperature": 0})
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


_schema_cache = {"t": 0, "text": "", "through": ""}


def _schema():
    if time.time() - _schema_cache["t"] < 600:
        return _schema_cache["text"], _schema_cache["through"]
    lines = []
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("""SELECT table_schema || '.' || table_name, string_agg(column_name, ', ' ORDER BY ordinal_position)
                       FROM information_schema.columns WHERE table_schema || '.' || table_name = ANY(%s) GROUP BY 1 ORDER BY 1""", (ALLOWED,))
        for t, cols in cur.fetchall():
            lines.append(f"- {t}: {cols}")
        cur.execute("SELECT max(month_start_date) FROM sdi.agg_sales_month")
        through = cur.fetchone()[0]
    _schema_cache.update(t=time.time(), text="\n".join(lines), through=f"{through:%B %Y}" if through else "unknown")
    return _schema_cache["text"], _schema_cache["through"]


def _json(text):
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0)) if m else {"type": "text", "answer": text}


def _safe_sql(sql):
    s = sql.strip().rstrip(";").strip()
    if ";" in s or not re.match(r"(?is)^\s*(select|with)\b", s):
        raise ValueError("only one SELECT query is allowed")
    if re.search(r"(?i)\b(insert|update|delete|drop|alter|create|grant|revoke|truncate|copy|call|do|vacuum|set|reset|dblink\w*|lo_\w+|pg_\w+|information_schema|current_setting|set_config)\b", s):
        raise ValueError("query uses a blocked keyword")
    for schema_table in re.findall(r"(?i)\b(?:from|join)\s+([a-z_]+\.[a-z_0-9]+)", s):
        if schema_table.lower() not in ALLOWED:
            raise ValueError(f"table {schema_table} is not allowed")
    return f"SELECT * FROM ({s}) q LIMIT 50"


def _run(sql):
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '8s'")
        cur.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = [[float(v) if isinstance(v, Decimal) else v.isoformat() if isinstance(v, date) else v for v in r] for r in cur.fetchall()]
        c.rollback()
    return cols, rows


def ask(question):
    """Returns an answer dict like assistant.answer(), or None when AI mode is off or fails."""
    cfg = settings()
    if not cfg:
        return None
    t0 = time.perf_counter()
    try:
        schema, through = _schema()
        sysmsg = SYSTEM.format(schema=schema, notes=NOTES.format(through=through))
        plan = _json(_chat(cfg, [{"role": "system", "content": sysmsg}, {"role": "user", "content": question}]))
        if plan.get("type") == "sql" and plan.get("sql"):
            sql = plan["sql"]
            try:
                cols, rows = _run(_safe_sql(sql))
            except Exception as exc:  # one retry with the error message
                fix = _json(_chat(cfg, [{"role": "system", "content": sysmsg}, {"role": "user", "content": question},
                                        {"role": "assistant", "content": json.dumps(plan)},
                                        {"role": "user", "content": f"That query failed: {exc}. Reply with a corrected JSON object."}]))
                sql = fix.get("sql") or sql
                cols, rows = _run(_safe_sql(sql))
            text = _chat(cfg, [{"role": "user", "content": ANSWER.format(q=question, sql=sql, rows=json.dumps([dict(zip(cols, r)) for r in rows[:20]], default=str))}])
            money = [bool(re.search(r"usd|sales|value|cost|margin|revenue", c_, re.I)) and not re.search(r"qty|pack|count|lines|pct|rate", c_, re.I) for c_ in cols]
            chart = None
            if len(cols) >= 2 and 1 < len(rows) <= 20 and isinstance(rows[0][-1], (int, float)):
                chart = {"labels": [str(r[0]) for r in rows], "values": [r[-1] or 0 for r in rows], "money": money[-1]}
            return {"answer": text, "columns": cols, "rows": rows[:20], "money": money, "chart": chart, "sql": sql,
                    "source": "ai", "model": cfg["LLM_MODEL"], "ms": round((time.perf_counter() - t0) * 1000)}
        return {"answer": plan.get("answer") or "Sorry, I could not answer that.", "source": "ai", "model": cfg["LLM_MODEL"],
                "ms": round((time.perf_counter() - t0) * 1000)}
    except Exception as exc:  # noqa: BLE001  (network down, bad key, model error: fall back to rules)
        return {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
