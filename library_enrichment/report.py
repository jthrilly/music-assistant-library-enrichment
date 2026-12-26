from __future__ import annotations

import time
from datetime import UTC, datetime
from html import escape
from typing import TYPE_CHECKING

from .queue import KINDS

if TYPE_CHECKING:
    import aiosqlite

STYLE = """
:root{color-scheme:light dark;--paper:#f6f8f5;--surface:white;--ink:#192e2b;--muted:#506864;--line:#dbe5e1;--accent:#116856}
@media(prefers-color-scheme:dark){:root{--paper:#10201f;--surface:#192b29;--ink:#effbf7;--muted:#a5beb7;--line:#34514b;--accent:#86e4c2}}
*{box-sizing:border-box}
body{background:var(--paper);color:var(--ink);font:15px/1.5 system-ui,sans-serif;margin:0}
main{max-width:1020px;margin:auto;padding:clamp(16px,5vw,55px)}
header{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px}
h1{letter-spacing:-.04em;font-size:clamp(26px,5vw,40px);line-height:1.1;margin:6px 0}
h2{font-size:19px;margin:0 0 10px}
p,small{color:var(--muted);margin:5px 0}
small{font-weight:650;letter-spacing:.09em}
b,a{color:var(--accent)}
section{background:var(--surface);border:1px solid var(--line);border-radius:16px;margin:20px 0;padding:clamp(14px,3vw,26px)}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
strong{display:block;font-size:clamp(21px,4vw,34px);letter-spacing:-.03em}
progress{width:100%;accent-color:var(--accent);height:12px;margin-top:14px}
table{border-collapse:collapse;width:100%;table-layout:fixed}
td,th{text-align:left;padding:10px 4px;vertical-align:top;overflow-wrap:anywhere;border-bottom:1px solid var(--line)}
th{color:var(--muted);font-size:13px}tr:last-child td{border:0}
td:nth-child(2),th:nth-child(2){width:23%}
@media(max-width:540px){table{font-size:13px}.grid{font-size:12px}}
"""


def table(headers: tuple[str, str, str], rows: list[tuple[str, str, str]], empty: str) -> str:
    if not rows:
        return f"<p>{empty}</p>"
    head = "".join(f"<th>{h}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def utc_time(stamp: int) -> str:
    return datetime.fromtimestamp(stamp, UTC).strftime("%d %b %Y · %H:%M UTC")


async def dashboard(
    db: aiosqlite.Connection, running: bool, lastfm: bool, apply: bool, page: int = 1
) -> str:
    counts = await db.execute_fetchall(
        """SELECT kind,count(*),sum(checked>0),sum(state IN ('review','suggested','retry','waiting')),max(checked) FROM items GROUP BY kind"""
    )
    totals = {r[0]: r[1:] for r in counts}
    total = sum(r[1] for r in counts)
    checked = sum(r[2] for r in counts)
    review = sum(r[3] for r in counts)
    stamp = max((r[4] for r in counts), default=0)
    updated = utc_time(stamp) if stamp else "Awaiting the first batch"
    types = [
        (k.value.capitalize(), f"{n:,}", f"{done:,}")
        for k in KINDS
        for n, done, _, _ in [totals.get(k.value, (0, 0, 0, 0))]
    ]
    pages = max(1, (review + 99) // 100)
    page = min(max(1, page), pages)
    navigation = " · ".join(
        part
        for part in [
            f'<a href="?page={page - 1}">Previous</a>' if page > 1 else "",
            f"Page {page} of {pages}" if pages > 1 else "",
            f'<a href="?page={page + 1}">Next</a>' if page < pages else "",
        ]
        if part
    )
    pending = await db.execute_fetchall(
        """SELECT label,state,note,due FROM items WHERE state IN ('review','suggested','retry','waiting') ORDER BY checked DESC,kind,id LIMIT 100 OFFSET ?""",
        ((page - 1) * 100,),
    )
    pauses = await db.execute_fetchall(
        """SELECT substr(key,7),CAST(value AS INTEGER) FROM options
        WHERE key LIKE 'pause:%' AND CAST(value AS INTEGER)>? ORDER BY key""",
        (int(time.time()),),
    )
    notices = "".join(
        f"<p>{escape('Last.fm' if scope == 'lastfm' else scope.capitalize())} checks paused until {utc_time(until)}.</p>"
        for scope, until in pauses
    )
    review_rows = [
        (
            label,
            status,
            f"{note} · Eligible from {utc_time(due)}" if status in ("retry", "waiting") else note,
        )
        for label, status, note, due in pending
    ]
    added = await db.execute_fetchall(
        """SELECT i.label,a.genre,a.evidence FROM audit a JOIN items i ON i.kind='track' AND i.id=a.id AND i.identity=a.identity ORDER BY a.stamp DESC LIMIT 30"""
    )
    mode = ("Auto-apply" if apply else "Suggestions only") if lastfm else "Off"
    state = "Running" if running else "Idle"
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Library enrichment</title><style>{STYLE}</style><main>
<header><div><small>MUSIC ASSISTANT</small><h1>Library enrichment</h1><p>{updated}</p></div>
<div><b>{state}</b><p>Last.fm · {mode}</p></div></header>
<section><div class="grid"><div>Library items<strong>{total:,}</strong></div>
<div>Checked<strong>{checked:,}</strong></div><div>Review or retry<strong>{review:,}</strong></div></div>
<progress value="{checked}" max="{max(total, 1)}"></progress>
<p>Checked counts items visited, including incomplete matches. Reload to see progress.</p>{notices}</section>
<section><h2>By media type</h2>{table(("Media type", "In library", "Checked"), types, "")}</section>
<section><h2>Review and retries</h2><p>Edit genres in Music Assistant, then use Recheck unresolved genres in the plugin settings.</p>
{table(("Item", "Status", "Reason"), review_rows, "Nothing waiting for review.")}<p>{navigation}</p></section>
<section><h2>Recent genre additions</h2>{table(("Track", "Genre", "Evidence"), [tuple(r) for r in added], "No Last.fm genre links saved yet.")}</section></main></html>"""
