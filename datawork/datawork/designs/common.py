"""The page shell every output design shares, in DataRepublican's look.

Values are copied from tailwind.config.js / the dr-design-system tokens:
a cool fog ground, white data surfaces, near-black chrome with no hue, so
the only saturated color is the data. Outputs are standalone files that
leave the repo, so they cannot read the site's `--dr-*` variables and carry
their own copy; keep them in step with tailwind.config.js.
"""
from __future__ import annotations

import html
import json
from typing import Any

TOKENS = {
    "surface": "#E5E7EB", "panel": "#FFFFFF", "ink": "#111111", "ink_muted": "#5A5A5A",
    "ink_faint": "#6B7280", "accent": "#252739", "accent_tint": "#DEE0E8", "line": "#D3D7DE",
    "line_strong": "#878D99", "fill": "#EFF1F4", "fill_quiet": "#F7F8FA",
    "blue": "#349CE2", "red": "#EF3E28", "green": "#19B270", "yellow": "#E2D134",
}
# Categorical data hues in fixed order (dataviz reference palette, validated for CVD);
# a ninth category folds into "Other" rather than getting a generated color.
CATEGORICAL = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
OTHER = "#9ca3af"
# One-hue sequential ramp for magnitude (light -> dark), the site's data blue.
SEQUENTIAL = ["#e3f0fb", "#b9daf4", "#86bfec", "#4ea2e0", "#2a7fc0", "#1c5c8f", "#123d60"]

CSS = """
.dw{--surface:#E5E7EB;--panel:#FFF;--ink:#111;--ink-muted:#5A5A5A;--ink-faint:#6B7280;--accent:#252739;
--accent-tint:#DEE0E8;--line:#D3D7DE;--line-strong:#878D99;--fill:#EFF1F4;--fill-quiet:#F7F8FA;--data:#349CE2;
margin:0;background:var(--surface);color:var(--ink);
font:16px/1.5 "Libre Franklin",ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;letter-spacing:-.01em}
.dw *{box-sizing:border-box}
.dw-col{max-width:1600px;margin:0 auto;padding:20px 24px 48px}
.dw-mast{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;margin:0 0 4px}
.dw-mast h1{font-size:24px;line-height:1.15;letter-spacing:-.02em;margin:0}
.dw-count{font:12px/1.4 "Helvetica Neue",Helvetica,Arial,sans-serif;color:var(--ink-faint)}
.dw-sub{color:var(--ink-muted);font-size:13px;margin:0 0 16px;word-break:break-word}
.dw-sub a,.dw a{color:var(--accent)}
.dw-panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px}
.dw-toolbar{display:flex;flex-direction:column;gap:8px;margin:0 0 12px}
@media(min-width:768px){.dw-toolbar{flex-direction:row;align-items:center;justify-content:space-between}}
.dw-input{font:inherit;font-size:16px;padding:7px 10px;border:1px solid var(--line-strong);border-radius:8px;
background:var(--panel);color:var(--ink);min-width:0;width:100%;max-width:360px}
.dw-btn{font:13px/1.4 "Helvetica Neue",Helvetica,Arial,sans-serif;padding:7px 12px;border:1px solid var(--line-strong);
border-radius:999px;background:var(--panel);color:var(--ink);cursor:pointer;text-decoration:none;display:inline-block}
.dw-btn[aria-pressed="true"],.dw-btn.is-primary{background:var(--accent);color:#fff;border-color:var(--accent)}
.dw-label{font:12px/1.4 "Helvetica Neue",Helvetica,Arial,sans-serif;color:var(--ink-muted)}
.dw-legend{display:flex;flex-wrap:wrap;gap:6px 14px;font:12px/1.4 "Helvetica Neue",Helvetica,Arial,sans-serif;color:var(--ink-muted)}
.dw-legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:5px;vertical-align:-1px}
.dw-note{font-size:13px;color:var(--ink-muted);margin:10px 0 0}
.dw table{border-collapse:collapse;width:100%;font-size:14px}
.dw th,.dw td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
.dw th{font:12px/1.4 "Helvetica Neue",Helvetica,Arial,sans-serif;color:var(--ink-muted);font-weight:600;
position:sticky;top:0;background:var(--panel)}
.dw td.n,.dw th.n{text-align:right;font-variant-numeric:tabular-nums}
.dw svg text{font:12px "Helvetica Neue",Helvetica,Arial,sans-serif;fill:var(--ink-muted)}
.dw svg .lbl{fill:var(--ink)}
.dw-tip{position:fixed;pointer-events:none;background:var(--accent);color:#fff;font:12px/1.4 "Helvetica Neue",Helvetica,Arial,sans-serif;
padding:6px 8px;border-radius:6px;max-width:320px;z-index:10;display:none}
.dw-foot{margin-top:16px;font-size:12px;color:var(--ink-faint)}
"""

TIP_JS = """
(function(){var t=document.querySelector('.dw-tip');if(!t)return;
document.addEventListener('mousemove',function(e){var el=e.target.closest('[data-tip]');
if(!el){t.style.display='none';return}t.textContent=el.getAttribute('data-tip');t.style.display='block';
var x=e.clientX+14,y=e.clientY+14;if(x+t.offsetWidth>innerWidth-8)x=e.clientX-t.offsetWidth-14;
if(y+t.offsetHeight>innerHeight-8)y=e.clientY-t.offsetHeight-14;t.style.left=x+'px';t.style.top=y+'px'});})();
"""


def e(x: Any) -> str:
    return html.escape("" if x is None else str(x))


def fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        if v != v:
            return ""
        if abs(v) >= 1000 or v.is_integer():
            return f"{v:,.0f}"
        return f"{v:,.2f}" if abs(v) >= 1 else f"{v:.3g}"
    return str(v)


def compact(v: Any) -> str:
    if not isinstance(v, (int, float)) or v != v:
        return fmt(v)
    a = abs(v)
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e4, "K")):
        if a >= div:
            x = v / div
            return f"{x:.1f}{suf}" if abs(x) < 100 else f"{x:.0f}{suf}"
    return fmt(v)


def page(title: str, subtitle: str, body: str, *, count: str = "", head: str = "", script: str = "",
         back: str | None = "index.html") -> str:
    nav = f'<a class="dw-btn" href="{e(back)}">All outputs</a>' if back else ""
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'><title>{e(title)}</title>"
            f"<style>{CSS}</style>{head}</head><body class='dw'><div class='dw-col'>"
            f"<div class='dw-mast'><h1>{e(title)}</h1><span class='dw-count'>{e(count)}</span>"
            f"<span style='flex:1'></span>{nav}</div><p class='dw-sub'>{subtitle}</p>{body}"
            f"<p class='dw-foot'>Made with datawork from the run's own tables.</p></div>"
            f"<div class='dw-tip' role='tooltip'></div><script>{TIP_JS}</script>{script}</body></html>")


def as_json(obj: Any) -> str:
    """JSON safe to drop inside a <script> element."""
    return json.dumps(obj, default=str, separators=(",", ":")).replace("</", "<\\/")


def ramp(value: float, lo: float, hi: float) -> str:
    if value is None or hi <= lo:
        return SEQUENTIAL[len(SEQUENTIAL) // 2]
    t = max(0.0, min(1.0, (value - lo) / (hi - lo)))
    return SEQUENTIAL[min(len(SEQUENTIAL) - 1, int(t * len(SEQUENTIAL)))]
