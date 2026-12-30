"""Read-only queries against the InfluxDB v1 database that Home Assistant records to.

Home Assistant keeps detailed history for about 10 days; InfluxDB keeps it for as long as
it's configured to. This lets an administrator (or Claude, through Home Assistant) read that
long history with InfluxQL, using the connection the InfluxDB integration already has.
Only SELECT and SHOW statements are sent, one at a time, and never SELECT ... INTO.

No Home Assistant imports, so it is easy to test.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from typing import Any

import aiohttp

MAX_ROWS_DEFAULT = 2000
MAX_ROWS_LIMIT = 20000
# Read at most this much of InfluxDB's answer: rows past max_rows are only cut after parsing, and
# parsing costs several times the size in memory. 20000 rows of a few numbers fit well inside.
MAX_RESPONSE_BYTES = 5_000_000
TIMEOUT_SECONDS = 60

# Writes, schema changes and admin statements. Checked outside quoted text, as whole words.
_FORBIDDEN = {
    "INTO", "DROP", "DELETE", "CREATE", "ALTER", "GRANT", "REVOKE", "KILL", "INSERT", "SET",
}
_QUOTED = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")


class HistoryError(Exception):
    """The query was refused or failed."""


def check_query(query: str) -> str:
    """Return the query, cleaned, if it is one read-only statement; else raise HistoryError."""
    text = str(query or "").strip().rstrip(";").strip()
    if not text:
        raise HistoryError("The query is empty")
    bare = _QUOTED.sub("''", text)  # so words and semicolons inside quotes don't count
    if ";" in bare:
        raise HistoryError("Send one statement at a time")
    first = bare.split(None, 1)[0].upper()
    if first not in ("SELECT", "SHOW"):
        raise HistoryError("Only SELECT and SHOW queries are allowed")
    words = {w.upper() for w in re.findall(r"[A-Za-z_]+", bare)}
    bad = sorted(words & _FORBIDDEN)
    if bad:
        raise HistoryError(f"Read-only queries only ({', '.join(bad)} is not allowed)")
    return text


def flatten(body: dict[str, Any], max_rows: int) -> dict[str, Any]:
    """InfluxDB's JSON answer -> {"series": [{"name", "tags", "columns", "values"}], "rows", "truncated"}."""
    results = body.get("results") or []
    if not results:
        if body.get("error"):
            raise HistoryError(str(body["error"]))
        return {"series": [], "rows": 0, "truncated": False}
    result = results[0]
    if result.get("error"):
        raise HistoryError(str(result["error"]))
    out: list[dict[str, Any]] = []
    left = max_rows
    total = 0
    partial = bool(result.get("partial"))
    for s in result.get("series") or []:
        partial = partial or bool(s.get("partial"))
        values = s.get("values") or []
        total += len(values)
        if left <= 0:
            continue
        kept = values[:left]
        left -= len(kept)
        item: dict[str, Any] = {"name": s.get("name"), "columns": s.get("columns") or [], "values": kept}
        if s.get("tags"):
            item["tags"] = s["tags"]
        out.append(item)
    rows = sum(len(s["values"]) for s in out)
    # InfluxDB marks a series (or result) "partial" when it cut the answer short itself.
    answer: dict[str, Any] = {"series": out, "rows": rows, "truncated": total > rows or partial}
    if partial:
        answer["partial"] = True
    if answer["truncated"]:
        answer["total_rows"] = total
        answer["hint"] = "Narrow the time range, add a WHERE, or aggregate with GROUP BY time(...)"
    return answer


def base_url(conn: dict[str, Any]) -> str:
    """The InfluxDB integration's stored v1 connection -> 'http://host:8086/path'."""
    host = conn.get("host") or "localhost"
    port = conn.get("port") or 8086
    scheme = "https" if conn.get("ssl") else "http"
    path = str(conn.get("path") or "").rstrip("/")
    return f"{scheme}://{host}:{port}{path}"


def auth_headers(conn: dict[str, Any]) -> dict[str, str]:
    """The login the InfluxDB integration was set up with, if any."""
    if not conn.get("username"):
        return {}
    token = base64.b64encode(f"{conn['username']}:{conn.get('password') or ''}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


async def run_query(
    session: aiohttp.ClientSession,
    conn: dict[str, Any],
    query: str,
    database: str | None = None,
    max_rows: int = MAX_ROWS_DEFAULT,
) -> dict[str, Any]:
    """Send one checked read-only query and return the flattened answer."""
    text = check_query(query)
    db = database or conn.get("database")
    params = {"q": text}
    if db:
        params["db"] = db
    headers = auth_headers(conn)
    ssl: Any = None if conn.get("verify_ssl", True) else False
    try:
        async with session.get(
            f"{base_url(conn)}/query",
            params=params,
            headers=headers,
            ssl=ssl,
            timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
        ) as resp:
            buf = bytearray()
            while len(buf) <= MAX_RESPONSE_BYTES and (chunk := await resp.content.read(65536)):
                buf += chunk
            raw = bytes(buf)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise HistoryError(
                    f"InfluxDB's answer is over {MAX_RESPONSE_BYTES // 1_000_000} MB; "
                    "narrow the query (a shorter time range, GROUP BY time(), or LIMIT)"
                )
            try:
                # Parsed in a worker thread, so a large answer doesn't stall Home Assistant.
                body = await asyncio.to_thread(json.loads, raw)
            except ValueError:
                body = {"error": raw[:300].decode(errors="replace") or f"HTTP {resp.status}"}
            if resp.status >= 400:
                raise HistoryError(str((body or {}).get("error") or f"HTTP {resp.status}"))
    except (aiohttp.ClientError, TimeoutError) as err:
        raise HistoryError(f"Couldn't reach InfluxDB: {err}") from err
    answer = await asyncio.to_thread(flatten, body or {}, max(1, min(int(max_rows), MAX_ROWS_LIMIT)))
    answer["database"] = db
    answer["query"] = text
    return answer
