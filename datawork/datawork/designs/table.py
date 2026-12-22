"""Search: every row in a filterable, sortable table, like officer search and grant search."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..connectors.base import q
from .common import as_json, e, fmt, page

NUMERIC = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "FLOAT", "DOUBLE", "REAL")


def render(con, spec: dict, cfg: dict, out: Path) -> dict[str, Any]:
    cap = int(cfg.get("max_rows") or 50_000)
    desc = [(c, t) for c, t, *_ in con.execute("DESCRIBE enriched").fetchall() if not c.startswith("_")]
    if cfg.get("columns"):
        desc = [(c, t) for c, t in desc if c in cfg["columns"]]
    cols = [c for c, _ in desc]
    numeric = [i for i, (_, t) in enumerate(desc) if t.upper() in NUMERIC or t.upper().startswith("DECIMAL")]
    total = con.execute("SELECT count(*) FROM enriched").fetchall()[0][0]
    rows = con.execute(f"SELECT {', '.join(q(c) + '::VARCHAR' if i not in numeric else q(c) for i, c in enumerate(cols))} "
                       f"FROM enriched LIMIT {cap}").fetchall()
    head = "".join(f"<th class='{'n' if i in numeric else ''}' data-i='{i}' style='cursor:pointer' "
                   f"aria-sort='none'>{e(c)}</th>" for i, c in enumerate(cols))
    body = f"""
<div class='dw-toolbar'><input class='dw-input' id='q' placeholder='Search every column' aria-label='Search'>
<span><span class='dw-label' id='n'></span> <button class='dw-btn' id='dl'>Download these rows</button></span></div>
<div class='dw-panel' style='padding:0;overflow:auto;max-height:72vh'><table><thead><tr>{head}</tr></thead>
<tbody id='tb'></tbody></table></div>
<p class='dw-note'><button class='dw-btn' id='more'>Show more</button>
{'' if total <= cap else f' This page holds the first {cap:,} of {total:,} rows; the full set is in the exported TSV and Parquet.'}</p>"""
    script = f"""<script>
var C={as_json(cols)},N={as_json(numeric)},R={as_json([list(r) for r in rows])},show=100,sortI=-1,dir=1,view=R;
var tb=document.getElementById('tb'),q=document.getElementById('q'),cnt=document.getElementById('n');
var f=function(v,i){{if(v===null)return'';return N.indexOf(i)>=0?Number(v).toLocaleString('en-US',{{maximumFractionDigits:2}}):String(v)}};
var esc=function(s){{return s.replace(/[&<>"]/g,function(c){{return{{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]}})}};
function apply(){{var s=q.value.trim().toLowerCase();view=s?R.filter(function(r){{return r.some(function(v){{return v!==null&&String(v).toLowerCase().indexOf(s)>=0}})}}):R.slice();
 if(sortI>=0)view.sort(function(a,b){{var x=a[sortI],y=b[sortI];if(x===null)return 1;if(y===null)return -1;return(x<y?-1:x>y?1:0)*dir}});draw()}}
function draw(){{tb.innerHTML=view.slice(0,show).map(function(r){{return'<tr>'+r.map(function(v,i){{return'<td class="'+(N.indexOf(i)>=0?'n':'')+'">'+esc(f(v,i))+'</td>'}}).join('')+'</tr>'}}).join('');
 cnt.textContent=view.length.toLocaleString()+' rows';document.getElementById('more').hidden=view.length<=show}}
q.addEventListener('input',function(){{show=100;apply()}});
document.getElementById('more').onclick=function(){{show+=500;draw()}};
document.querySelectorAll('th[data-i]').forEach(function(th){{th.onclick=function(){{var i=+th.dataset.i;dir=sortI===i?-dir:(N.indexOf(i)>=0?-1:1);sortI=i;
 document.querySelectorAll('th[data-i]').forEach(function(h){{h.setAttribute('aria-sort','none')}});th.setAttribute('aria-sort',dir>0?'ascending':'descending');apply()}}}});
document.getElementById('dl').onclick=function(){{var t=[C.join('\\t')].concat(view.map(function(r){{return r.map(function(v){{return v===null?'':String(v).replace(/[\\t\\n]/g,' ')}}).join('\\t')}})).join('\\n');
 var a=document.createElement('a');a.href=URL.createObjectURL(new Blob([t],{{type:'text/tab-separated-values'}}));a.download='rows.tsv';a.click()}};
apply();</script>"""
    sub = f"{total:,} rows after cleaning and matching. Click a column to sort; search matches any column."
    (out / "table.html").write_text(page(f"{spec['name']}: search", sub, body, count=f"{total:,} rows", script=script))
    return {"files": ["table.html"], "rows": min(total, cap), "total": total}
