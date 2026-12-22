"""Network: who connects to whom, drawn with Cytoscape the way the EA and DSA explorers are.

nodes.csv and edges.csv use the EA explorer's column names (id,label,kind,magnitude
and source,target,relation,label), so the explorer's loader reads them as is.

Cytoscape is the copy the site already serves from assets/js/. Inside this repo
it is read from there and inlined, so the page works from disk; a page built
anywhere else loads it from the site instead. It is never copied into datawork:
tests/test_vendored_libs.spec.js fails on a second copy.
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from ..connectors.base import q
from .common import CATEGORICAL, as_json, e, fmt, page

CYTOSCAPE_URL = "https://datarepublican.com/assets/js/cytoscape.min.js"
REPO_COPY = Path(__file__).resolve().parents[3] / "assets" / "js" / "cytoscape.min.js"


def cytoscape_tag() -> str:
    if REPO_COPY.exists():
        return "<script>" + REPO_COPY.read_text() + "</script>"
    return f'<script src="{CYTOSCAPE_URL}"></script>'


def graph(con, cfg: dict) -> tuple[list[dict], list[dict], dict]:
    src, tgt, val = cfg["source"], cfg["target"], cfg.get("value")
    cap = int(cfg.get("max_nodes") or 300)
    v = f"sum({q(val)})::DOUBLE" if val else "count(*)::DOUBLE"
    edges = con.execute(
        f"SELECT {q(src)}::VARCHAR AS s, {q(tgt)}::VARCHAR AS t, {v} AS w, count(*) AS n FROM enriched "
        f"WHERE {q(src)} IS NOT NULL AND {q(tgt)} IS NOT NULL AND {q(src)}::VARCHAR <> {q(tgt)}::VARCHAR "
        f"GROUP BY 1, 2").fetchall()
    weight: dict[str, float] = {}
    role: dict[str, set] = {}
    for s, t, w, _ in edges:
        weight[s] = weight.get(s, 0) + (w or 0)
        weight[t] = weight.get(t, 0) + (w or 0)
        role.setdefault(s, set()).add("from")
        role.setdefault(t, set()).add("to")
    keep = set(sorted(weight, key=lambda n: -weight[n])[:cap])
    kinds = {"from": f"{src} only", "to": f"{tgt} only", "both": "both"}
    nodes = [{"id": n, "label": n, "kind": kinds["both" if len(role[n]) == 2 else next(iter(role[n]))],
              "magnitude": weight[n]} for n in keep]
    kept = [{"source": s, "target": t, "relation": val or "rows", "weight": w, "rows": r}
            for s, t, w, r in edges if s in keep and t in keep]
    meta = {"nodes_total": len(weight), "edges_total": len(edges), "nodes": len(nodes), "edges": len(kept),
            "kinds": [k for k in kinds.values() if any(n["kind"] == k for n in nodes)]}
    return nodes, kept, meta


def render(con, spec: dict, cfg: dict, out: Path) -> dict[str, Any]:
    nodes, edges, meta = graph(con, cfg)
    if not edges:
        raise ValueError("no links between the chosen columns")
    with open(out / "nodes.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "label", "kind", "magnitude"])
        w.writerows([n["id"], n["label"], n["kind"], round(n["magnitude"], 2)] for n in nodes)
    with open(out / "edges.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["source", "target", "relation", "label"])
        w.writerows([x["source"], x["target"], x["relation"], f"{fmt(x['weight'])}"] for x in edges)
    colors = {k: CATEGORICAL[i] for i, k in enumerate(meta["kinds"])}
    mx = max(n["magnitude"] for n in nodes) or 1
    # Names on the 30 largest only; the rest show on search or click, or the graph is a wall of text.
    labeled = {n["id"] for n in sorted(nodes, key=lambda n: -n["magnitude"])[:30]}
    els = [{"data": {"id": n["id"], "label": n["label"], "kind": n["kind"], "m": n["magnitude"],
                     "lab": n["label"] if n["id"] in labeled else "",
                     "size": 10 + 40 * (n["magnitude"] / mx) ** 0.5, "color": colors[n["kind"]]}} for n in nodes]
    wmax = max(x["weight"] for x in edges) or 1
    els += [{"data": {"id": f"e{i}", "source": x["source"], "target": x["target"], "w": x["weight"],
                      "width": 0.8 + 5 * (x["weight"] / wmax) ** 0.5}} for i, x in enumerate(edges)]
    legend = "".join(f"<span><i style='background:{c}'></i>{e(k)}</span>" for k, c in colors.items())
    body = f"""
<div class='dw-toolbar'><input class='dw-input' id='q' placeholder='Find a name' aria-label='Find a name'>
<div class='dw-legend'>{legend}<span>size and line width: {e(cfg.get('value') or 'rows')}; the 30 largest are named</span></div></div>
<div class='dw-panel' style='padding:0;display:grid;grid-template-columns:minmax(0,1fr);position:relative'>
<div id='cy' style='height:68vh;min-height:420px'></div>
<div id='info' class='dw-note' style='padding:10px 14px;border-top:1px solid var(--line);margin:0'>
Click a node to see its links. Drag to move, scroll to zoom.</div></div>
<p class='dw-note'>The {meta['nodes']:,} largest of {meta['nodes_total']:,} names by total {e(cfg.get('value') or 'rows')},
and the {meta['edges']:,} links among them. nodes.csv and edges.csv use the EA explorer's columns.
<a href='nodes.csv' download>nodes.csv</a> · <a href='edges.csv' download>edges.csv</a></p>"""
    script = cytoscape_tag() + f"""<script>
var fmt=function(v){{return Number(v).toLocaleString('en-US',{{maximumFractionDigits:0}})}};
var cy=cytoscape({{container:document.getElementById('cy'),elements:{as_json(els)},
 style:[{{selector:'node',style:{{'background-color':'data(color)',width:'data(size)',height:'data(size)',
   label:'data(lab)','font-size':10,'text-valign':'bottom','text-margin-y':3,color:'#111','min-zoomed-font-size':7,
   'text-wrap':'ellipsis','text-max-width':120,'border-width':1,'border-color':'#fff'}}}},
  {{selector:'edge',style:{{width:'data(width)','line-color':'#878D99','opacity':.45,'curve-style':'bezier',
   'target-arrow-shape':'triangle','target-arrow-color':'#878D99','arrow-scale':.6}}}},
  {{selector:'.dim',style:{{opacity:.12}}}},{{selector:'.hit,.near',style:{{label:'data(label)'}}}},
  {{selector:'.hit',style:{{'border-width':3,'border-color':'#252739'}}}}],
 layout:{{name:'cose',animate:false,randomize:true,nodeRepulsion:8000,idealEdgeLength:70,numIter:1500}}}});
var info=document.getElementById('info');
cy.on('tap','node',function(ev){{var n=ev.target,nb=n.closedNeighborhood();cy.elements().addClass('dim').removeClass('near');nb.removeClass('dim');nb.nodes().addClass('near');
 var out=n.outgoers('edge').map(function(x){{return x.target().data('label')+' ('+fmt(x.data('w'))+')'}}),
     inc=n.incomers('edge').map(function(x){{return x.source().data('label')+' ('+fmt(x.data('w'))+')'}});
 info.textContent=n.data('label')+' — total '+fmt(n.data('m'))+'. To: '+(out.join(', ')||'none')+'. From: '+(inc.join(', ')||'none')+'.';}});
cy.on('tap',function(ev){{if(ev.target===cy){{cy.elements().removeClass('dim near');info.textContent='Click a node to see its links.';}}}});
document.getElementById('q').addEventListener('input',function(){{var s=this.value.trim().toLowerCase();cy.nodes().removeClass('hit');
 if(!s)return;var m=cy.nodes().filter(function(n){{return n.data('label').toLowerCase().indexOf(s)>=0}});m.addClass('hit');
 if(m.length&&m.length<20)cy.animate({{fit:{{eles:m.closedNeighborhood(),padding:60}}}},{{duration:300}});}});
</script>"""
    sub = (f"{e(cfg['source'])} → {e(cfg['target'])}, laid out like the EA and DSA explorers' network view.")
    (out / "network.html").write_text(page(f"{spec['name']}: network", sub, body,
                                           count=f"{meta['nodes']:,} names, {meta['edges']:,} links", script=script))
    return {"files": ["network.html", "nodes.csv", "edges.csv"], **meta}
