"""Year over year: running totals by day of year, each year its own line, the latest
one in ink, like the early-vote trackers' "against the same point in 2022 and 2024"."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from ..connectors.base import q
from .common import compact, e, fmt, page

GREYS = ["#878D99", "#A9AEBF", "#C3C7D1", "#D3D7DE"]


def render(con, spec: dict, cfg: dict, out: Path) -> dict[str, Any]:
    col, val = cfg["column"], cfg.get("value")
    v = f"sum({q(val)})::DOUBLE" if val else "count(*)::DOUBLE"
    rows = con.execute(
        f"SELECT year({q(col)}::DATE) AS y, dayofyear({q(col)}::DATE) AS d, {v} FROM enriched "
        f"WHERE {q(col)} IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
    series: dict[int, list[tuple[int, float]]] = {}
    for y, d, x in rows:
        series.setdefault(y, []).append((d, x or 0))
    years = sorted(series)[-5:]
    if len(years) < 2:
        raise ValueError("needs at least two years of dates")
    cum = {}
    for y in years:
        tot, pts = 0.0, []
        for d, x in series[y]:
            tot += x
            pts.append((d, tot))
        cum[y] = pts
    latest = years[-1]
    cutoff = cum[latest][-1][0]
    at_cut = {y: max([t for d, t in cum[y] if d <= cutoff] or [0]) for y in years}
    full = {y: cum[y][-1][1] for y in years}

    W, H, L, B, T, R = 1000, 420, 70, 28, 10, 70
    ymax = max(full.values()) or 1

    def xy(d, t):
        return L + (d - 1) / 365 * (W - L - R), T + (1 - t / ymax) * (H - T - B)

    lines = []
    # End labels, pushed apart so years that finish close together stay readable.
    ends = sorted(((xy(*cum[y][-1])[1], y) for y in years))
    placed, last = {}, -1e9
    for ey, y in ends:
        ey = max(ey, last + 14)
        placed[y] = ey
        last = ey
    for i, y in enumerate(years):
        latest_line = y == latest
        color = "#252739" if latest_line else GREYS[min(len(years) - 2 - i, len(GREYS) - 1)]
        pts = " ".join(f"{xy(d, t)[0]:.1f},{xy(d, t)[1]:.1f}" for d, t in cum[y])
        lines.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="{2.5 if latest_line else 1.5}"/>')
        ex = xy(*cum[y][-1])[0]
        ey = placed[y]
        lines.append(f'<text x="{ex + 6:.1f}" y="{ey + 4:.1f}" class="{"lbl" if latest_line else ""}" '
                     f'style="font-weight:{600 if latest_line else 400}">{y}</text>')
        for d, t in cum[y][:: max(1, len(cum[y]) // 60)] + [cum[y][-1]]:
            px, py = xy(d, t)
            day = (dt.date(y, 1, 1) + dt.timedelta(days=d - 1)).strftime("%b %d")
            lines.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="6" fill="transparent" '
                         f'data-tip="{y}, {day}: {fmt(t)} {e(val or "rows")} so far"/>')
    cx = xy(cutoff, 0)[0]
    ticks = "".join(f'<text x="{xy(dt.date(2001, m, 1).timetuple().tm_yday, 0)[0]:.1f}" y="{H - 8}" '
                    f'text-anchor="middle">{dt.date(2001, m, 1):%b}</text>' for m in (1, 3, 5, 7, 9, 11))
    grid = "".join(f'<line x1="{L}" x2="{W - R}" y1="{xy(1, f * ymax)[1]:.1f}" y2="{xy(1, f * ymax)[1]:.1f}" '
                   f'stroke="#D3D7DE"/><text x="{L - 8}" y="{xy(1, f * ymax)[1] + 4:.1f}" text-anchor="end">'
                   f'{compact(f * ymax)}</text>' for f in (0, .5, 1))
    cut_day = (dt.date(latest, 1, 1) + dt.timedelta(days=cutoff - 1)).strftime("%b %d")
    svg = (f"<svg viewBox='0 0 {W} {H}' width='100%' role='img' aria-label='running {e(val or 'rows')} by year'>"
           f"{grid}<line x1='{cx:.1f}' x2='{cx:.1f}' y1='{T}' y2='{H - B}' stroke='#252739' stroke-dasharray='3 3'/>"
           f"<text x='{cx - 4:.1f}' y='{H - B - 6}' text-anchor='end' class='lbl'>{cut_day}</text>{ticks}{''.join(lines)}</svg>")
    rowsh = []
    for y in reversed(years):
        ch = "" if y == latest or not at_cut[y] else f"{(at_cut[latest] / at_cut[y] - 1):+.1%}"
        rowsh.append(f"<tr><td>{y}</td><td class='n'>{fmt(at_cut[y])}</td><td class='n'>{e(ch)}</td>"
                     f"<td class='n'>{fmt(full[y])}</td></tr>")
    table = (f"<table><thead><tr><th>year</th><th class='n'>by {cut_day}</th><th class='n'>{latest} vs that year</th>"
             f"<th class='n'>full year</th></tr></thead><tbody>{''.join(rowsh)}</tbody></table>")
    body = (f"<div class='dw-panel'>{svg}</div><div class='dw-panel' style='margin-top:12px'>{table}</div>"
            f"<p class='dw-note'>The dashed line is the latest date in {latest}; each earlier year is read at the same "
            f"day of the year.</p>")
    sub = (f"Running total of {e(val or 'rows')} by {e(col)}, {latest} against the same point in "
           f"{', '.join(map(str, years[:-1]))}.")
    (out / "trend.html").write_text(page(f"{spec['name']}: year over year", sub, body,
                                         count=f"{fmt(at_cut[latest])} by {cut_day} {latest}"))
    return {"files": ["trend.html"], "years": years, "cutoff": cut_day}
