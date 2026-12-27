"""A person's own query over the AWR views, drawn and stored like a CSV file."""
from __future__ import annotations

from datetime import date, datetime

import pandas as pd

from ..awr.history import parse_time
from ..awr.oracle import check_sql, connect, used_binds
from ..awr.transfer import DataUnavailable, query_ledger_sql
from .base import Context, Result, num
from .csvchart import draw

STEPS = 2
MAX_ROWS = 100_000


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.replace(tzinfo=None).isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return value.hex().upper()
    return str(value)[:4000]


def analyze(files: list, ctx: Context) -> Result:
    res = Result()
    try:
        sql = check_sql(str(ctx.params.get("sql") or ""))
    except ValueError as exc:
        raise DataUnavailable(str(exc)) from None
    if not str(ctx.params.get("dbid") or "").strip().isdigit():
        raise DataUnavailable("Choose a database first.")
    binds = {"dbid": int(ctx.params["dbid"]), "from_ts": parse_time(ctx.params.get("start")), "to_ts": parse_time(ctx.params.get("end"))}
    binds = {k: v for k, v in binds.items() if k in used_binds(sql)}
    with connect(ctx.login) as conn, conn.cursor() as cur:
        cur.arraysize = 2000
        cur.execute(sql, binds)
        columns, seen = [], {}
        for c in cur.description:
            seen[c[0]] = seen.get(c[0], 0) + 1
            columns.append(c[0] if seen[c[0]] == 1 else f"{c[0]}_{seen[c[0]]}")
        ctx.progress(1, "rows")
        rows = []
        while len(rows) <= MAX_ROWS and (batch := cur.fetchmany(2000)):
            rows += [[_text(x) for x in r] for r in batch]
    if len(rows) > MAX_ROWS:
        rows = rows[:MAX_ROWS]
        res.warn(f"The query returns more than {num(MAX_ROWS)} rows. Only the first {num(MAX_ROWS)} are here; group or filter them in the query.")
    if ":from_ts" not in sql.lower() and ":to_ts" not in sql.lower():
        res.warn("The query does not use :from_ts and :to_ts, so it covers everything that is kept, not the chosen period.")
    if rows:
        draw(res, ctx, "Result", "Result", pd.DataFrame(rows, columns=columns, dtype=str), 1)
    else:
        res.warn("The query returned no rows.")
    ctx.progress(2, "chart")
    res.extras["sql"] = {"text": query_ledger_sql([{"label": "Your query", "sql": sql, "binds": binds}])}
    res.card("code", "The query", "With the values it ran with.", extra="sql", file="query.sql")
    return res
