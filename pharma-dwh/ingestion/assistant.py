"""Pharma DWH Assistant - a chatbot that answers sales & demand questions (SDI mart) in plain English.

No AI service and no internet: the question is parsed with rules (medicine, place, channel, period, measure,
grouping), turned into ONE parameterised SQL query on the published SDI star schema in PostgreSQL, and answered in
a sentence plus a small table and chart. The SQL is shown under every answer, so a manager can see exactly what
was counted. Every question is logged to meta.assistant_log.

Examples:  "net sales of Metformin this quarter"   "top 5 medicines by quantity in 2026"
           "insulin sales by month this year"       "unfulfilled hospital demand last quarter by medicine"
           "compare Metformin and Sitagliptin revenue in Q2 2026"   "sales growth of Atorvastatin this quarter"
"""
import difflib
import re
import time
from datetime import date

from common import db

MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9

# measure key -> (table, SQL expression, label, money?)
SALES = "sales"
DEMAND = "demand"
MEASURES = {
    "net_sales": (SALES, "sum(f.net_sales_usd)", "net sales", True),
    "qty_sold": (SALES, "sum(f.qty_sold)", "packs sold", False),
    "margin": (SALES, "sum(f.gross_margin_usd)", "gross margin", True),
    "discount": (SALES, "sum(f.discount_usd)", "discounts", True),
    "returns": (SALES, "sum(f.qty_returned)", "packs returned", False),
    "txns": (SALES, "sum(f.txn_count)", "sales transactions", False),
    "requested": (DEMAND, "sum(f.qty_requested)", "hospital demand (packs requested)", False),
    "consumed": (DEMAND, "sum(f.qty_consumed)", "packs consumed by hospitals", False),
    "forecast": (DEMAND, "sum(f.qty_forecast)", "forecast demand", False),
    "unfulfilled": (DEMAND, "sum(f.qty_unfulfilled)", "unfulfilled hospital demand (packs)", False),
    "unfulfilled_value": (DEMAND, "sum(f.unfulfilled_value_usd)", "value of unfulfilled demand", True),
    "stockout_days": (DEMAND, "sum(f.stockout_days)", "hospital stockout days", False),
}
MEASURE_WORDS = [  # checked in order; first hit wins
    ("unfulfilled_value", r"(unfulfilled|unmet|lost) (demand )?(value|worth|\$|dollars?)|value of (unfulfilled|unmet|lost)"),
    ("unfulfilled", r"unfulfill|unmet|shortage|shortfall|not (been )?(delivered|fulfilled)|lost demand"),
    ("stockout_days", r"stock ?out days?|stockout"),
    ("forecast", r"forecast"),
    ("consumed", r"consum|usage|used by hospital"),
    ("requested", r"demand|request|order(ed)? by hospital|hospital need"),
    ("margin", r"margin|profit"),
    ("discount", r"discount"),
    ("returns", r"return"),
    ("txns", r"transaction|number of sales|how many sales|orders"),
    ("qty_sold", r"\bunits?\b|packs?|quantity|\bqty\b|volume|how many|sold\b"),
    ("net_sales", r"revenue|net sales|sales value|value|turnover|\$|dollar|earn|income|amount|money|worth"),
]
GROUPS = {  # entity -> (SQL column, join, label)
    "medicine": ("m.med_name", "", "medicine"),
    "class": ("m.med_class", "", "medicine class"),
    "city": ("l.city", "JOIN sdi.dim_location l ON l.location_key = f.location_key", "city"),
    "state": ("l.state", "JOIN sdi.dim_location l ON l.location_key = f.location_key", "state"),
    "region": ("l.region", "JOIN sdi.dim_location l ON l.location_key = f.location_key", "region"),
    "pharmacy": ("p.pharm_name", "JOIN sdi.dim_pharmacy p ON p.pharm_key = f.pharm_key", "pharmacy"),
    "pharmacy_type": ("p.pharm_type", "JOIN sdi.dim_pharmacy p ON p.pharm_key = f.pharm_key", "pharmacy type"),
    "hospital": ("h.hosp_name", "JOIN sdi.dim_hospital h ON h.hosp_key = f.hosp_key", "hospital"),
    "channel": ("f.sales_channel", "", "sales channel"),
}
GROUP_WORDS = [("pharmacy_type", r"pharmacy types?|type of pharmac"), ("class", r"class|categor|group of medicine|therap"),
               ("region", r"region"), ("state", r"\bstates?\b"), ("city", r"cit(y|ies)"), ("pharmacy", r"pharmac(y|ies)\b"),
               ("hospital", r"hospitals?\b"), ("channel", r"channel|online|e-?commerce vs|retail vs"),
               ("medicine", r"medicine|drug|product|item|sku|brand")]
_CACHE = {}


def _q(sql, params=()):
    with db.pg_conn() as c, c.cursor() as cur:
        cur.execute(sql, params)
        cols = [d[0] for d in cur.description] if cur.description else []
        return cols, (cur.fetchall() if cur.description else [])


def _lookups():
    if _CACHE.get("t", 0) > time.time() - 300:
        return _CACHE
    _CACHE["meds"] = [r[0] for r in _q("SELECT DISTINCT med_name FROM sdi.dim_medicine")[1]]
    _CACHE["classes"] = [r[0] for r in _q("SELECT DISTINCT med_class FROM sdi.dim_medicine")[1]]
    loc = _q("SELECT DISTINCT city, state, region FROM sdi.dim_location")[1]
    _CACHE["cities"] = sorted({r[0] for r in loc}); _CACHE["states"] = sorted({r[1] for r in loc})
    _CACHE["regions"] = sorted({r[2] for r in loc})
    _CACHE["channels"] = [r[0] for r in _q("SELECT DISTINCT sales_channel FROM sdi.agg_sales_month")[1]]
    _CACHE["ptypes"] = [r[0] for r in _q("SELECT DISTINCT pharm_type FROM sdi.dim_pharmacy")[1]]
    _CACHE["last_sales"] = _q("SELECT max(month_start_date) FROM sdi.agg_sales_month")[1][0][0]
    _CACHE["t"] = time.time()
    return _CACHE


def _find_names(text, names):
    """names mentioned in the text: exact (case-insensitive) first, then a fuzzy match for typos."""
    t = f" {text} "
    hits = [n for n in sorted(names, key=len, reverse=True) if re.search(rf"(?<![a-z0-9]){re.escape(n.lower())}(?![a-z0-9])", t)]
    out = []
    for h in hits:  # drop names contained in a longer hit ("Insulin" inside "Insulin Glargine")
        if not any(h != o and h.lower() in o.lower() for o in out):
            out.append(h)
    if out:
        return out
    words = re.findall(r"[a-z][a-z0-9\-]{3,}", text)
    low = {n.lower(): n for n in names}
    for w in words:
        m = difflib.get_close_matches(w, list(low), n=1, cutoff=0.84)
        if m:
            out.append(low[m[0]])
    return out


def _quarter_start(d):
    return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def _add_months(d, n):
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def _period(text, last):
    """returns (start, end_exclusive, label) of the period the question asks about."""
    qs = _quarter_start(last)
    m = re.search(r"\bq([1-4])\s*(?:of\s*)?(20\d\d)\b|\b(20\d\d)\s*q([1-4])\b|\b(first|second|third|fourth) quarter (?:of )?(20\d\d)", text)
    if m:
        if m.group(1):
            qn, y = int(m.group(1)), int(m.group(2))
        elif m.group(3):
            qn, y = int(m.group(4)), int(m.group(3))
        else:
            qn, y = ["first", "second", "third", "fourth"].index(m.group(5)) + 1, int(m.group(6))
        s = date(y, 3 * qn - 2, 1)
        return s, _add_months(s, 3), f"Q{qn} {y}"
    m = re.search(r"\bq([1-4])\b", text)
    if m:
        s = date(last.year, 3 * int(m.group(1)) - 2, 1)
        return s, _add_months(s, 3), f"Q{m.group(1)} {last.year}"
    m = re.search(r"\b(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\w*\s+(20\d\d)\b", text)
    if m:
        s = date(int(m.group(2)), MONTHS[m.group(1)], 1)
        return s, _add_months(s, 1), s.strftime("%B %Y")
    m = re.search(r"last (\d{1,2}) months?", text)
    if m:
        n = int(m.group(1))
        return _add_months(last, -(n - 1)), _add_months(last, 1), f"the last {n} months"
    if re.search(r"this quarter|current quarter|latest quarter", text):
        return qs, _add_months(qs, 3), f"this quarter (Q{(qs.month + 2) // 3} {qs.year})"
    if re.search(r"(last|previous|past) quarter", text):
        s = _add_months(qs, -3)
        return s, qs, f"last quarter (Q{(s.month + 2) // 3} {s.year})"
    if re.search(r"this month|current month|latest month", text):
        return last, _add_months(last, 1), f"this month ({last:%B %Y})"
    if re.search(r"(last|previous|past) month", text):
        s = _add_months(last, -1)
        return s, last, f"last month ({s:%B %Y})"
    if re.search(r"this year|current year|year to date|\bytd\b", text):
        return date(last.year, 1, 1), _add_months(last, 1), f"this year ({last.year} to date)"
    if re.search(r"(last|previous|past) year", text):
        return date(last.year - 1, 1, 1), date(last.year, 1, 1), str(last.year - 1)
    m = re.search(r"\b(20\d\d)\b", text)
    if m:
        y = int(m.group(1))
        return date(y, 1, 1), date(y + 1, 1, 1), str(y)
    return date(2023, 1, 1), _add_months(last, 1), f"all data (Jan 2023 - {last:%b %Y})"


def parse(question):
    L = _lookups()
    text = re.sub(r"\s+", " ", question.lower().replace("’", "'")).strip()
    p = {"question": question}
    hit = next((k for k, rx in MEASURE_WORDS if re.search(rx, text)), None)
    p["measure"] = hit or "net_sales"
    p["known"] = hit is not None or bool(re.search(r"\bsales?\b|\bsell|\bsold\b", text))
    p["both"] = p["measure"] == "net_sales" and re.search(r"\bsales?\b|\bsold\b|\bsell", text) is not None \
        and not re.search(r"revenue|net sales|value|\$|dollar", text)
    p["meds"] = _find_names(text, L["meds"])
    p["classes"] = [] if p["meds"] else [c for c in L["classes"] if c.lower() in text]
    p["med_like"] = None
    if not p["meds"] and not p["classes"]:   # a word that is part of several names: "insulin", "statin"
        for w in re.findall(r"[a-z]{5,}", text):
            if w not in ("sales", "sold", "medicine", "medicines", "quarter", "demand", "month", "region", "hospital", "pharmacy") \
                    and sum(w in n.lower() for n in L["meds"]) >= 2:
                p["med_like"] = w
                break
    p["cities"] = _find_names(text, L["cities"]); p["states"] = [s for s in L["states"] if re.search(rf"\b{re.escape(s.lower())}\b", text)]
    p["regions"] = [r for r in L["regions"] if re.search(rf"\b{re.escape(r.lower())}\b", text)]
    p["channels"] = [c for c in L["channels"] if c.lower() in text] or (["Ecommerce"] if re.search(r"online|e-?commerce", text) else [])
    p["ptypes"] = [t for t in L["ptypes"] if t.lower() in text]
    p["start"], p["end"], p["period"] = _period(text, L["last_sales"])
    m = re.search(r"\b(top|best|highest|most|biggest|largest|bottom|lowest|least|worst|fewest)\b(?: (\d{1,2}))?", text)
    p["rank"] = None
    if m or re.search(r"\bwhich\b|\bwho\b", text):
        p["rank"] = ("ASC" if m and m.group(1) in ("bottom", "lowest", "least", "worst", "fewest") else "DESC")
        p["limit"] = int(m.group(2)) if m and m.group(2) else (5 if m else 5)
    p["group"] = None
    by = re.search(r"\b(?:by|per|each|across|split by|breakdown by|for every)\s+([a-z\- ]+)", text)
    scope = by.group(1) if by else (text if p["rank"] else "")
    for sc in ([scope, text] if p["rank"] else [scope]):
        for g, rx in GROUP_WORDS:
            if sc and re.search(rx, sc):
                p["group"] = g
                break
        if p["group"]:
            break
    if p["rank"] and not p["group"]:
        p["group"] = "medicine"
    if len(p["meds"]) > 1 and not p["group"] and re.search(r"compare|vs|versus|and", text):
        p["group"] = "medicine"
    p["trend"] = bool(re.search(r"trend|by month|monthly|month by month|over time|per month|each month", text))
    p["quarterly"] = bool(re.search(r"by quarter|quarterly|per quarter|each quarter", text))
    p["growth"] = bool(re.search(r"growth|grow|change|increase|decrease|compared to (the )?(previous|last)|vs (the )?(previous|last)|up or down", text))
    if p["measure"] in ("requested", "consumed", "forecast", "unfulfilled", "unfulfilled_value", "stockout_days") and p["group"] in ("city", "state", "region", "pharmacy", "pharmacy_type", "channel"):
        p["group"] = "hospital"
    return p


def _build(p, start, end):
    table, expr, label, money = MEASURES[p["measure"]]
    where, params, joins = [], [], {}
    if table == SALES:
        src = "sdi.agg_sales_month f"
        where.append("f.month_start_date >= %s AND f.month_start_date < %s")
        params += [start, end]
    else:
        src = "sdi.fact_demand f"
        where.append("f.date_key >= %s AND f.date_key < %s")
        params += [int(start.strftime("%Y%m%d")), int(end.strftime("%Y%m%d"))]
    joins["m"] = "JOIN sdi.dim_medicine m ON m.med_key = f.med_key"
    if p["meds"]:
        where.append("m.med_name = ANY(%s)"); params.append(p["meds"])
    elif p["classes"]:
        where.append("m.med_class = ANY(%s)"); params.append(p["classes"])
    elif p["med_like"]:
        where.append("m.med_name ILIKE %s"); params.append(f"%{p['med_like']}%")
    if table == SALES:
        for key, col, vals in (("l", "l.city", p["cities"]), ("l", "l.state", p["states"]), ("l", "l.region", p["regions"])):
            if vals:
                joins["l"] = GROUPS["city"][1]; where.append(f"{col} = ANY(%s)"); params.append(vals)
        if p["channels"]:
            where.append("f.sales_channel = ANY(%s)"); params.append(p["channels"])
        if p["ptypes"]:
            joins["p"] = GROUPS["pharmacy"][1]; where.append("p.pharm_type = ANY(%s)"); params.append(p["ptypes"])
    measures = [(expr, label, money)]
    if p.get("both") and table == SALES:
        measures = [("sum(f.net_sales_usd)", "net sales", True), ("sum(f.qty_sold)", "packs sold", False)]
    sel_m = ", ".join(f"round({e}::numeric, 0) AS \"{lab}\"" for e, lab, _ in measures)
    group_col = None
    if p["trend"] or p["quarterly"]:
        d = "f.month_start_date" if table == SALES else "to_date(f.date_key::text, 'YYYYMMDD')"
        group_col = (f"to_char(date_trunc('quarter', {d}), 'YYYY') || ' Q' || extract(quarter FROM {d})" if p["quarterly"]
                     else f"to_char(date_trunc('month', {d}), 'YYYY-MM')")
        glabel, order = ("quarter" if p["quarterly"] else "month"), "1"
    elif p["group"]:
        col, join, glabel = GROUPS[p["group"]]
        if join:
            joins[col.split(".")[0]] = join
        group_col, order = col, f"2 {p['rank'] or 'DESC'}"
    sql = f"SELECT {group_col + ' AS ' + chr(34) + glabel + chr(34) + ', ' if group_col else ''}{sel_m}\nFROM {src}\n" + \
          "\n".join(joins.values()) + "\nWHERE " + "\n  AND ".join(where)
    if group_col:
        sql += f"\nGROUP BY 1 HAVING {measures[0][0]} IS NOT NULL ORDER BY {order}"
        if p["rank"] or (p["group"] and not (p["trend"] or p["quarterly"])):
            sql += f" LIMIT {p.get('limit') or 10}"
    return sql, params, measures, (glabel if group_col else None)


def _plural(word, n):
    if n == 1:
        return word
    return word[:-1] + "ies" if word.endswith("y") else word + ("es" if word.endswith("s") else "s")


def _fmt(v, money):
    if v is None:
        return "0"
    v = float(v)
    return (f"${v:,.0f}" if money else f"{v:,.0f}")


def answer(question):
    t0 = time.perf_counter()
    q = (question or "").strip()
    if not q or re.fullmatch(r"(hi|hello|hey|salam|assalam\w*|help|\?)[ !.]*", q.lower()):
        return {"answer": "Hi! I answer questions about medicine sales and hospital demand. Try one of the examples below.",
                "examples": EXAMPLES}
    p = parse(q)
    if not (p["known"] or p["meds"] or p["classes"] or p["med_like"] or p["cities"] or p["regions"] or p["group"] or p["trend"]):
        return {"answer": "I only know about medicine sales and hospital demand (the SDI data mart). Try one of these:",
                "examples": EXAMPLES}
    sql, params, measures, glabel = _build(p, p["start"], p["end"])
    try:
        cols, rows = _q(sql, params)
    except Exception as exc:  # noqa: BLE001
        return {"answer": f"Sorry, I could not run that question ({type(exc).__name__}). Try rephrasing it, for example: {EXAMPLES[0]}",
                "sql": sql}
    subject = ", ".join(p["meds"]) or ", ".join(p["classes"]) or (f"medicines containing '{p['med_like']}'" if p["med_like"] else "all medicines")
    where = ", ".join(p["cities"] + p["states"] + p["regions"] + p["channels"] + p["ptypes"])
    scope = f"{subject}{' in ' + where if where else ''}, {p['period']}"
    understood = {"measure": " and ".join(m[1] for m in measures), "medicine": subject, "place / channel": where or "all",
                  "period": p["period"], "grouped by": glabel or "-"}
    out = {"columns": cols, "rows": [[(float(x) if isinstance(x, (int, float)) or hasattr(x, "as_integer_ratio") else x) for x in r] for r in rows],
           "money": [False] * (1 if glabel else 0) + [m[2] for m in measures], "sql": sql, "understood": understood}
    if not rows or all(r[-1] is None for r in rows):
        out["answer"] = f"I found no data for {scope}."
    elif glabel:
        top = rows[0]
        if p["trend"] or p["quarterly"]:
            vals = [r[1] or 0 for r in rows]
            best = rows[max(range(len(rows)), key=lambda i: vals[i])]
            out["answer"] = (f"{measures[0][1].capitalize()} of {scope}, by {glabel}: {len(rows)} {_plural(glabel, len(rows))}, total "
                             f"{_fmt(sum(vals), measures[0][2])}; the highest was {best[0]} ({_fmt(best[1], measures[0][2])}).")
        else:
            word = "lowest" if p.get("rank") == "ASC" else "highest"
            out["answer"] = (f"{measures[0][1].capitalize()} by {glabel} for {scope}: {top[0]} is {word} with "
                             f"{_fmt(top[1], measures[0][2])}" + (f" ({_fmt(top[2], measures[1][2])} {measures[1][1]})" if len(measures) > 1 else "")
                             + f". Showing {len(rows)} {_plural(glabel, len(rows))}.")
        out["chart"] = {"labels": [str(r[0]) for r in rows], "values": [float(r[1] or 0) for r in rows], "money": measures[0][2]}
    else:
        r = rows[0]
        parts = [f"{_fmt(r[i], measures[i][2])} {measures[i][1]}" for i in range(len(measures))]
        out["answer"] = f"For {scope}: " + " and ".join(parts) + "."
        if p["growth"]:
            months = (p["end"].year - p["start"].year) * 12 + p["end"].month - p["start"].month
            ps, pe = _add_months(p["start"], -months), p["start"]
            psql, pparams, _, _ = _build(p, ps, pe)
            prev = _q(psql, pparams)[1]
            if prev and prev[0][0]:
                ch = (float(r[0] or 0) - float(prev[0][0])) / float(prev[0][0]) * 100
                out["answer"] += (f" That is {'up' if ch >= 0 else 'down'} {abs(ch):.1f}% on the previous {months} month"
                                  f"{'s' if months > 1 else ''} ({_fmt(prev[0][0], measures[0][2])}, {ps:%b %Y} - {_add_months(pe, -1):%b %Y}).")
    out["answer"] += f" Data through {_lookups()['last_sales']:%B %Y}."
    ms = round((time.perf_counter() - t0) * 1000, 1)
    out["ms"] = ms
    try:
        with db.pg_conn() as c, c.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS meta.assistant_log (ask_id bigserial PRIMARY KEY, asked_at timestamptz DEFAULT now(),
                           question text, measure text, period text, grouped_by text, rows_returned int, duration_ms numeric)""")
            cur.execute("INSERT INTO meta.assistant_log (question, measure, period, grouped_by, rows_returned, duration_ms) VALUES (%s,%s,%s,%s,%s,%s)",
                        (q[:500], understood["measure"], p["period"], glabel, len(rows), ms))
    except Exception:  # noqa: BLE001
        pass
    return out


EXAMPLES = ["Net sales of Metformin this quarter", "Top 5 medicines by quantity sold this year",
            "Insulin sales by month this year", "Sales by region last quarter",
            "Unfulfilled hospital demand last quarter by medicine", "Compare Metformin and Sitagliptin revenue in Q2 2026",
            "Sales growth of Atorvastatin this quarter", "Which pharmacy type sells the most online?"]


LOG_DDL = """CREATE TABLE IF NOT EXISTS meta.assistant_log (ask_id bigserial PRIMARY KEY, asked_at timestamptz DEFAULT now(),
             question text, measure text, period text, grouped_by text, rows_returned int, duration_ms numeric)"""


def ensure_log():
    """Create meta.assistant_log up front so the Grafana panels work before the first question."""
    try:
        with db.pg_conn() as conn, conn.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS meta")
            cur.execute(LOG_DDL)
    except Exception:  # noqa: BLE001
        pass
