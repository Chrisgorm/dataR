"""Money flow: a Sankey drawn in SVG, plus the same flows as a Show Don't Tell document.

sankey.json follows sankeybuilder/schema.js (version 1: nodes with id/name/kind,
edges with from/to/kind/amount), so it opens in the site's own builder; when
the encoded document fits the builder's 24,000-character URL fragment, the
page links straight to it.
"""
from __future__ import annotations

import base64
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..connectors.base import q
from .common import CATEGORICAL, OTHER, compact, e, fmt, page

SITE = "https://datarepublican.com/sankeybuilder/"
FRAGMENT_MAX = 24000  # sankeybuilder/share.js


def slugify(name: str) -> str:
    """sankeybuilder/schema.js slugify(), so ids match what the builder would make."""
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:80]
    return s or "node"


def flows(con, cfg: dict) -> tuple[list[tuple[str, str, float]], dict[str, Any]]:
    src, tgt, val = cfg["source"], cfg["target"], cfg.get("value")
    top = int(cfg.get("top_n") or 12)
    v = f"sum({q(val)})::DOUBLE" if val else "count(*)::DOUBLE"
    rows = con.execute(
        f"SELECT {q(src)}::VARCHAR, {q(tgt)}::VARCHAR, {v} FROM enriched "
        f"WHERE {q(src)} IS NOT NULL AND {q(tgt)} IS NOT NULL GROUP BY 1, 2 HAVING {v} > 0").fetchall()
    out_tot: dict[str, float] = defaultdict(float)
    in_tot: dict[str, float] = defaultdict(float)
    for s, t, x in rows:
        out_tot[s] += x
        in_tot[t] += x
    keep_s = set(sorted(out_tot, key=lambda k: -out_tot[k])[:top])
    keep_t = set(sorted(in_tot, key=lambda k: -in_tot[k])[:top])
    other_s, other_t = f"Other {src} ({max(0, len(out_tot) - top):,})", f"Other {tgt} ({max(0, len(in_tot) - top):,})"
    agg: dict[tuple[str, str], float] = defaultdict(float)
    for s, t, x in rows:
        s2 = s if s in keep_s else other_s
        t2 = t if t in keep_t else other_t
        if s2 == t2:
            continue
        agg[(s2, t2)] += x
    total = sum(x for _, _, x in rows)
    meta = {"sources": len(out_tot), "targets": len(in_tot), "pairs": len(rows), "total": total,
            "value": val or "rows"}
    return [(s, t, x) for (s, t), x in agg.items()], meta


MIN_H = 13  # a node shorter than its label overlaps the next label


def layout(links: list[tuple[str, str, float]], width=1100, height=640, node_w=14, gap=10):
    """Columns by longest path from a source; a link that would run backwards is dropped and counted."""
    nodes = sorted({n for s, t, _ in links for n in (s, t)})
    level = {n: 0 for n in nodes}
    for _ in range(len(nodes)):
        changed = False
        for s, t, _ in links:
            if level[t] < level[s] + 1 and level[s] + 1 < 6:
                level[t] = level[s] + 1
                changed = True
        if not changed:
            break
    forward = [(s, t, x) for s, t, x in links if level[t] > level[s]]
    dropped = len(links) - len(forward)
    vin: dict[str, float] = defaultdict(float)
    vout: dict[str, float] = defaultdict(float)
    for s, t, x in forward:
        vout[s] += x
        vin[t] += x
    size = {n: max(vin[n], vout[n]) for n in nodes if vin[n] or vout[n]}
    cols: dict[int, list[str]] = defaultdict(list)
    for n in size:
        cols[level[n]].append(n)
    ncol = max(cols) + 1 if cols else 1
    # Reserve the minimum height for small nodes first, then scale the rest into what is left.
    def fit(c):
        s = (height - gap * (len(c) - 1)) / max(sum(size[n] for n in c), 1e-9)
        for _ in range(5):
            small = [n for n in c if size[n] * s < MIN_H]
            room = height - gap * (len(c) - 1) - MIN_H * len(small)
            big = sum(size[n] for n in c if n not in small)
            s = room / big if big and room > 0 else s
        return s
    scale = min(fit(c) for c in cols.values())
    pos = {}
    label_w = 230
    span = width - label_w * 2 - node_w
    for li, c in cols.items():
        c.sort(key=lambda n: (n.startswith("Other "), -size[n]))
        used = sum(size[n] * scale for n in c) + gap * (len(c) - 1)
        y = (height - used) / 2
        x = label_w + (span * li / max(ncol - 1, 1))
        for n in c:
            h = max(size[n] * scale, MIN_H)
            pos[n] = {"x": x, "y": y, "h": h, "level": li}
            y += h + gap
    out_off = defaultdict(float)
    in_off = defaultdict(float)
    paths = []
    for s, t, x in sorted(forward, key=lambda r: (pos[r[0]]["y"], pos[r[1]]["y"])):
        w = x * scale
        y0 = pos[s]["y"] + out_off[s] + w / 2
        y1 = pos[t]["y"] + in_off[t] + w / 2
        out_off[s] += w
        in_off[t] += w
        paths.append((s, t, x, max(w, 1), pos[s]["x"] + node_w, y0, pos[t]["x"], y1))
    return pos, paths, ncol, dropped, size


def svg(links, meta, width=1100, height=640) -> tuple[str, int]:
    node_w = 14
    pos, paths, ncol, dropped, size = layout(links, width, height, node_w)
    roots = [n for n, p in pos.items() if p["level"] == 0]
    roots.sort(key=lambda n: (n.startswith("Other "), -size[n]))
    color = {n: (OTHER if n.startswith("Other ") or i >= len(CATEGORICAL) else CATEGORICAL[i])
             for i, n in enumerate(roots)}
    # A link takes the color of the first-column node it descends from.
    origin = {n: n for n in roots}
    for s, t, *_ in sorted(paths, key=lambda p: pos[p[0]]["level"]):
        origin.setdefault(t, origin.get(s, s))
    parts = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="flows from {e(meta["value"])}">']
    for s, t, x, w, x0, y0, x1, y1 in paths:
        mx = (x0 + x1) / 2
        c = color.get(origin.get(s, s), OTHER)
        parts.append(f'<path d="M{x0:.1f},{y0:.1f} C{mx:.1f},{y0:.1f} {mx:.1f},{y1:.1f} {x1:.1f},{y1:.1f}" '
                     f'fill="none" stroke="{c}" stroke-opacity=".38" stroke-width="{w:.1f}" '
                     f'data-tip="{e(s)} → {e(t)}: {e(fmt(x))}" class="lk"/>')
    for n, p in pos.items():
        c = color.get(origin.get(n, n), OTHER) if p["level"] == 0 else "#252739"
        parts.append(f'<rect x="{p["x"]:.1f}" y="{p["y"]:.1f}" width="{node_w}" height="{p["h"]:.1f}" rx="2" '
                     f'fill="{c}" data-tip="{e(n)}: {e(fmt(size[n]))}"/>')
        left = p["level"] == 0
        tx = p["x"] - 6 if left else p["x"] + node_w + 6
        name = n if len(n) <= 34 else n[:33] + "…"
        parts.append(f'<text x="{tx:.1f}" y="{p["y"] + p["h"] / 2 + 4:.1f}" text-anchor="{"end" if left else "start"}" '
                     f'class="lbl">{e(name)} <tspan>{e(compact(size[n]))}</tspan></text>')
    parts.append("</svg>")
    return "".join(parts), dropped


def builder_doc(links, meta, title: str) -> dict:
    nodes, seen = [], {}
    targets = {t for _, t, _ in links}
    for s, t, _ in links:
        for n in (s, t):
            if n not in seen:
                seen[n] = slugify(n)
                nodes.append({"name": n, "kind": "org", "id": seen[n], "starting": n not in targets})
    money = meta["value"] != "rows"
    edges = [{"from": seen[s], "to": seen[t], "kind": "grant" if money else "partner",
              **({"amount": round(x, 2)} if money else {}), "label": f"{fmt(x)} {meta['value']}"}
             for s, t, x in links]
    return {"version": 1, "title": title, "source": {"note": f"Exported by datawork from {meta['value']} flows"},
            "nodes": nodes, "edges": edges}


def render(con, spec: dict, cfg: dict, out: Path) -> dict[str, Any]:
    links, meta = flows(con, cfg)
    if not links:
        raise ValueError("no flows between the chosen columns")
    drawing, dropped = svg(links, meta)
    named = [(s, t, x) for s, t, x in links if not s.startswith("Other ") and not t.startswith("Other ")]
    drawing_named = svg(named, meta)[0] if named and len(named) < len(links) else ""
    title = f"{spec['name']}: {cfg['source']} to {cfg['target']}"
    doc = builder_doc(links, meta, title)
    (out / "sankey.json").write_text(json.dumps(doc, indent=1))
    token = base64.urlsafe_b64encode(json.dumps(doc, separators=(",", ":")).encode()).decode().rstrip("=")
    link = f"{SITE}#d={token}" if len(token) <= FRAGMENT_MAX and meta["value"] != "rows" else None
    actions = [f'<a class="dw-btn" href="sankey.json" download>sankey.json</a>']
    if drawing_named:
        actions.insert(0, '<button class="dw-btn" id="oth" aria-pressed="false">Hide Other</button>')
    if link:
        actions.insert(0, f'<a class="dw-btn is-primary" href="{e(link)}" target="_blank" rel="noopener">'
                          f'Open in Show Don\'t Tell</a>')
    note = (f"Top {cfg.get('top_n') or 12} on each side by total; the rest fold into Other. "
            f"{meta['pairs']:,} {cfg['source']}→{cfg['target']} pairs, {fmt(meta['total'])} {meta['value']} in all.")
    if dropped:
        note += f" {dropped} flows that ran back toward an earlier column are not drawn."
    body = (f"<div class='dw-toolbar'><span class='dw-label'>Width is {e(meta['value'])}. Hover a band for the "
            f"exact figure.</span><span>{' '.join(actions)}</span></div>"
            f"<div class='dw-panel' id='all'>{drawing}</div>"
            + (f"<div class='dw-panel' id='named' hidden>{drawing_named}</div>" if drawing_named else "")
            + f"<p class='dw-note'>{e(note)}</p>")
    script = ("<script>var b=document.getElementById('oth');if(b)b.onclick=function(){var on=b.getAttribute('aria-pressed')"
              "!=='true';b.setAttribute('aria-pressed',on);document.getElementById('all').hidden=on;"
              "document.getElementById('named').hidden=!on;b.textContent=on?'Show Other':'Hide Other'};</script>")
    sub = (f"{meta['sources']:,} {e(cfg['source'])} → {meta['targets']:,} {e(cfg['target'])}. "
           "Laid out like the site's Charity explorer; the JSON opens in Show Don't Tell.")
    (out / "sankey.html").write_text(page(f"{spec['name']}: money flow", sub, body,
                                          count=f"{fmt(meta['total'])} {meta['value']}", script=script))
    return {"files": ["sankey.html", "sankey.json"], "builder_link": bool(link), "links": len(links), **meta}
