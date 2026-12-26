from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from music_assistant.helpers.database import DatabaseConnection

from .coverage import PAGE_SIZE, coverage, unmapped_tracks

STYLE = """
:root{color-scheme:light dark;--paper:#f6f8f5;--surface:white;--ink:#192e2b;--muted:#506864;--line:#dbe5e1;--accent:#116856}
@media(prefers-color-scheme:dark){:root{--paper:#10201f;--surface:#192b29;--ink:#effbf7;--muted:#a5beb7;--line:#34514b;--accent:#86e4c2}}
*{box-sizing:border-box}
body{background:var(--paper);color:var(--ink);font:15px/1.5 system-ui,sans-serif;margin:0}
main{max-width:1020px;margin:auto;padding:clamp(16px,5vw,55px)}
header{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px}
h1{letter-spacing:-.04em;font-size:clamp(26px,5vw,40px);line-height:1.1;margin:6px 0}
nav{margin-top:15px}h2{font-size:19px;margin:0 0 10px}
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
td:nth-child(2),th:nth-child(2){width:26%}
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


async def dashboard(
    db: DatabaseConnection, page: int = 1, status: str = "", indexed: bool = False
) -> str:
    counts = await coverage(db)
    tracks = next(c for c in counts if c.kind == "track")
    missing = tracks.total - tracks.mapped
    pages = max(1, (missing + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, page), pages)
    review = await unmapped_tracks(db, page) if missing else []
    percentage = f"{tracks.mapped / tracks.total:.1%}" if tracks.total else "—"
    rows = [(c.kind.title(), f"{c.total:,}", f"{c.mapped:,}") for c in counts]
    navigation = " · ".join(
        part
        for part in [
            f'<a href="?page={page - 1}">Previous</a>' if page > 1 else "",
            f"Page {page} of {pages}" if pages > 1 else "",
            f'<a href="?page={page + 1}">Next</a>' if page < pages else "",
        ]
        if part
    )
    empty = "Every library track has a genre mapping." if tracks.total else "No library tracks yet."
    if missing:
        empty = "The library changed. Reload the report to update the list."
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Library enrichment</title><style>{STYLE}</style><main>
<header><div><small>MUSIC ASSISTANT</small><h1>Library enrichment</h1></div>
<b>Local report · Offline</b></header>
<p>{escape(status)} MusicBrainz index {"present" if indexed else "not installed"}.</p>
<section><h2>Track genre coverage · {percentage}</h2>
<div class="grid"><div>Track mapping<strong>{tracks.mapped:,}</strong></div>
<div>Album only<strong>{tracks.album_only:,}</strong></div>
<div>Neither<strong>{missing - tracks.album_only:,}</strong></div></div>
<progress aria-label="Tracks with a genre mapping" value="{tracks.mapped}" max="{max(1, tracks.total)}"></progress>
<p>Coverage counts tracks with their own genre mapping. Album genres can also help when filtering a playlist.</p></section>
<section><h2>Tracks without a track mapping · {missing:,}</h2>
<p>Review these tracks in Music Assistant’s genre editor. Album genres are shown for reference. Existing exclusions stay in place.</p>
{table(("Artist and track", "Album genres", "Status"), review, empty)}
<nav>{navigation}</nav></section>
<section><h2>Library overview</h2>
{table(("Media type", "In library", "With genre mapping"), rows, "")}
<p>Each imported item counts once across all sources. Music Assistant handles metadata updates at its own pace. Reload to see changes.</p>
</section></main></html>"""
