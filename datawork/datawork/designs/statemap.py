"""State map: one tile per state, shaded by total, like the site's early-vote maps.

A tile grid instead of state outlines: every state gets the same area, so
Rhode Island is as readable as Texas, and the page needs no geometry files.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..connectors.base import q
from . import STATE_LOOKUP, STATES
from .common import SEQUENTIAL, compact, e, fmt, page, ramp

GRID = {
    "AK": (0, 0), "ME": (0, 10), "WI": (1, 5), "VT": (1, 9), "NH": (1, 10),
    "WA": (2, 0), "ID": (2, 1), "MT": (2, 2), "ND": (2, 3), "MN": (2, 4), "IL": (2, 5), "MI": (2, 6),
    "NY": (2, 8), "MA": (2, 9),
    "OR": (3, 0), "NV": (3, 1), "WY": (3, 2), "SD": (3, 3), "IA": (3, 4), "IN": (3, 5), "OH": (3, 6),
    "PA": (3, 7), "NJ": (3, 8), "CT": (3, 9), "RI": (3, 10),
    "CA": (4, 0), "UT": (4, 1), "CO": (4, 2), "NE": (4, 3), "MO": (4, 4), "KY": (4, 5), "WV": (4, 6),
    "VA": (4, 7), "MD": (4, 8), "DE": (4, 9),
    "AZ": (5, 1), "NM": (5, 2), "KS": (5, 3), "AR": (5, 4), "TN": (5, 5), "NC": (5, 6), "SC": (5, 7), "DC": (5, 8),
    "OK": (6, 3), "LA": (6, 4), "MS": (6, 5), "AL": (6, 6), "GA": (6, 7),
    "HI": (7, 0), "TX": (7, 3), "FL": (7, 8), "PR": (7, 10),
}


def render(con, spec: dict, cfg: dict, out: Path) -> dict[str, Any]:
    col, val = cfg["column"], cfg.get("value")
    v = f"sum({q(val)})::DOUBLE" if val else "count(*)::DOUBLE"
    rows = con.execute(f"SELECT lower(trim({q(col)}::VARCHAR)), {v}, count(*) FROM enriched "
                       f"WHERE {q(col)} IS NOT NULL GROUP BY 1").fetchall()
    by: dict[str, list[float]] = {}
    unknown = 0
    for k, x, n in rows:
        code = STATE_LOOKUP.get(k)
        if not code:
            unknown += n
            continue
        cur = by.setdefault(code, [0.0, 0])
        cur[0] += x or 0
        cur[1] += n
    if not by:
        raise ValueError(f"no US states in {col}")
    # From zero: a ramp stretched over 1.5B..1.6B would paint a 6% difference as light against dark.
    lo, hi = min(0.0, min(x for x, _ in by.values())), max(x for x, _ in by.values())
    s, gap = 60, 4
    w, h = 11 * (s + gap), 8 * (s + gap)
    tiles = []
    for code, (r, c) in GRID.items():
        x, y = c * (s + gap), r * (s + gap)
        if code in by:
            val_, n = by[code]
            fill = ramp(val_, lo, hi)
            dark = SEQUENTIAL.index(fill) >= 4
            tip = f"{STATES[code]}: {fmt(val_)} {val or 'rows'} ({n:,} rows)"
            tiles.append(f'<g data-tip="{e(tip)}"><rect x="{x}" y="{y}" width="{s}" height="{s}" rx="6" fill="{fill}"/>'
                         f'<text x="{x + s / 2}" y="{y + 25}" text-anchor="middle" style="fill:{"#fff" if dark else "#111"};'
                         f'font-weight:600">{code}</text><text x="{x + s / 2}" y="{y + 42}" text-anchor="middle" '
                         f'style="fill:{"#fff" if dark else "#5A5A5A"}">{e(compact(val_))}</text></g>')
        else:
            tiles.append(f'<g data-tip="{e(STATES[code])}: no rows"><rect x="{x}" y="{y}" width="{s}" height="{s}" rx="6" '
                         f'fill="#F7F8FA" stroke="#D3D7DE"/><text x="{x + s / 2}" y="{y + 34}" text-anchor="middle">{code}</text></g>')
    legend = "".join(f"<i style='background:{c};width:28px;margin:0'></i>" for c in SEQUENTIAL)
    table = "".join(f"<tr><td>{e(STATES[k])}</td><td class='n'>{fmt(x)}</td><td class='n'>{n:,}</td></tr>"
                    for k, (x, n) in sorted(by.items(), key=lambda kv: -kv[1][0]))
    body = (f"<div class='dw-toolbar'><div class='dw-legend'><span>{e(compact(lo))}</span><span style='display:flex'>"
            f"{legend}</span><span>{e(compact(hi))}</span><span>total {e(val or 'rows')}</span></div></div>"
            f"<div class='dw-panel'><svg viewBox='0 0 {w} {h}' width='100%' style='max-width:900px;display:block;margin:auto' "
            f"role='img' aria-label='{e(val or 'rows')} by state'>{''.join(tiles)}</svg></div>"
            f"<details class='dw-note'><summary>Table</summary><div class='dw-panel' style='margin-top:8px'><table>"
            f"<thead><tr><th>state</th><th class='n'>{e(val or 'rows')}</th><th class='n'>rows</th></tr></thead>"
            f"<tbody>{table}</tbody></table></div></details>"
            + (f"<p class='dw-note'>{unknown:,} rows have a {e(col)} that is not a US state and are not on the map.</p>"
               if unknown else ""))
    sub = f"Total {e(val or 'rows')} by {e(col)}, one equal tile per state, like the site's early-vote maps."
    (out / "map.html").write_text(page(f"{spec['name']}: by state", sub, body, count=f"{len(by)} states"))
    return {"files": ["map.html"], "states": len(by), "unmapped_rows": unknown}
