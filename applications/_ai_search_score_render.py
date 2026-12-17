"""AI Search Score — report rendering helpers (HTML strings). Charts are inline SVG / CSS; no Ahrefs calls."""
from __future__ import annotations

import math

from markupsafe import Markup

from applications import _ai_search_score_scoring as sc
from applications._ai_search_score_report import (BLUE, MEN, MIX, NEG, ORANGE, PILLARS, PLAT, POS, SUB_POOL, Ctx, agreement_pct,
                                                  compact, e, fact_sheet, leader, num, p1_shares, p2_by_platform, pct,
                                                  quote_clusters, cited_pages, Q_SHORT, tips)

GRADE_CLS = {"Leader": "g-top", "Strong": "g-top", "Average": "g-mid", "Weak": "g-low", "Invisible": "g-low"}
TIPS = {"P1": "Brand Radar: Share of voice", "P2": "Brand Radar: AI responses", "P3": "Brand Radar: AI responses",
        "P4": "Brand Radar: Search demand", "P5": "Site Audit: Health score", "P6": "Traffic Explorer: Traffic breakdown",
        "P7": "Brand Radar: Web pages"}
PBADGE = {"P1": "All", "P2": "All", "P3": "All", "P4": "n/a", "P5": "n/a", "P6": "n/a", "P7": "n/a"}


def pbd(p):
    cls = {"All": "p-all", "ChatGPT": "p-gpt", "AI Overviews": "p-aio"}.get(p, "p-na")
    title = "Which AI platform(s) this data comes from. n/a: not AI-answer data."
    return f'<span class="r-pbd {cls}" title="{title}">{e(p)}</span>'


def tag(t):
    return f'<span class="r-tag">{e(t)}</span>'


def mod(title, src, body, plat="n/a", sub="", cls="", extra_head="", tkey=None):
    from applications._ai_search_score_tooltips import key_for, tip
    i = tip(tkey or key_for(title, src))
    return (f'<section class="r-mod {cls}"><div class="r-mh"><span class="r-mt">{title}{i}</span>'
            f'<span class="r-rt">{pbd(plat)}{tag(src) if src else ""}{extra_head}</span></div>'
            f'{f"<div class=r-src>{sub}</div>" if sub else ""}<div class="r-mb">{body}</div></section>')


def nir(c: Ctx, pillar, module, missing, why=""):
    """'Not in this run' placeholder; registers the gap."""
    c.gap(pillar, module, missing)
    return (f'<div class="r-nir"><b>Not in this run</b><span>{e(why or missing)}</span></div>')


def grid(cls, items):
    return f'<div class="r-g {cls}">' + "".join(items) + "</div>"


def kpi(items):
    return '<div class="r-kpi">' + "".join(f'<div><b>{v}</b><span>{l}</span></div>' for v, l in items) + "</div>"


def kv(items):
    return '<div class="r-kv">' + "".join(f"<span>{l}</span><b>{v}</b>" for l, v in items) + "</div>"


def table(head, rows, me=None, cls=""):
    h = '<div class="r-tw"><table class="r-t ' + cls + '"><thead><tr>' + "".join(f"<th>{x}</th>" for x in head) + "</tr></thead><tbody>"
    for i, r in enumerate(rows):
        h += f'<tr{" class=me" if me == i else ""}>' + "".join(f"<td>{x}</td>" for x in r) + "</tr>"
    return h + "</tbody></table></div>"


def cnt(n, title, kind, **params):
    """Clickable count → opens drawer with the stored answers behind it."""
    if not n:
        return "0"
    q = " ".join(f'data-{k}="{e(v)}"' for k, v in params.items())
    return f'<a class="r-cnt" href="#" data-kind="{kind}" {q} data-title="{e(title)}" data-n="{n}">{n:,}</a>'


def tabs(group, items, active=0):
    """items: [(label_html, content_html, color or None)]"""
    h = f'<div class="r-tabs" data-tabs="{group}">'
    for i, (lab, _, col) in enumerate(items):
        st = f' style="border-top-color:{col}"' if col else ""
        h += f'<button type="button" class="{"a" if i == active else ""}" data-i="{i}"{st}>{lab}</button>'
    h += "</div>"
    for i, (_, body, _) in enumerate(items):
        h += f'<div class="r-pane{" a" if i == active else ""}" data-pane="{group}" data-i="{i}">{body}</div>'
    return h


# -------------------------------------------------------------------- charts
def hbars(c: Ctx, rows, fmt=lambda v: f"{v:.0f}", maxv=None, unit=""):
    """rows: [(site, value)] — one horizontal bar per site, brand coloured, your bar emphasised."""
    vals = [v for _, v in rows if v is not None]
    mx = maxv or (max(vals) if vals else 1) or 1
    h = '<div class="r-hb">'
    for s, v in rows:
        w = 0 if v is None else max(1.5, v / mx * 100)
        h += (f'<div class="r-hbr{" you" if s["idx"] == 0 else ""}"><span class="l">{c.site_html(s)}</span>'
              f'<span class="b"><i style="width:{w:.1f}%;background:{s["color"]}"></i></span>'
              f'<span class="v">{fmt(v) + unit if v is not None else "—"}</span></div>')
    return h + "</div>"


def rawbars(c: Ctx, rows):
    """rows: [(label_html, recommended, mixed, mentioned, negative)] RAW answer counts, no percentages.
    Stacked horizontal bar Negative | Mentioned | Mixed | Recommended; bar length = total answers on ONE shared scale across rows."""
    mx = max([r + x + m + d for _, r, x, m, d in rows] or [0]) or 1
    h = '<div class="r-rb">'
    for lab, r, x, m, d in rows:
        n = r + x + m + d
        if not n:
            h += f'<div class="r-rbr"><div class="rbh"><span>{lab}</span><span class="r-m">no labelled answers</span></div></div>'
            continue
        segs = "".join(f'<i style="width:{v / mx * 100:.3f}%;background:{col}" title="{t} {v:,} (of {n:,} answers)"></i>'
                       for v, col, t in ((d, NEG, "Negative"), (m, MEN, "Mentioned"), (x, MIX, "Mixed"), (r, POS, "Recommended")) if v)
        h += (f'<div class="r-rbr"><div class="rbh"><span>{lab}</span><b>{n:,} answers</b></div>'
              f'<div class="rbb">{segs}</div>'
              f'<div class="rbl"><span style="--c:{POS}">{r:,} recommended</span> · <span style="--c:{MIX}">{x:,} mixed</span> · '
              f'<span style="--c:{MEN}">{m:,} mentioned</span> · <span style="--c:{NEG}">{d:,} negative</span></div></div>')
    h += ('<div class="r-leg"><span style="--c:%s">Negative</span><span style="--c:%s">Mentioned</span><span style="--c:%s">Mixed</span><span style="--c:%s">Recommended</span></div>'
          '<div class="r-m">Raw answer counts; bar length = number of answers, same scale for every brand.</div></div>') % (NEG, MEN, MIX, POS)
    return RB_CSS + h


RB_CSS = ("<style>.r-rbr{margin:0 0 10px}.r-rbh,.rbh{display:flex;justify-content:space-between;gap:8px;font-size:13px}"
          ".rbb{display:flex;height:14px;margin:3px 0;background:transparent}.rbb i{display:block;height:100%}"
          ".rbl{font-size:12px;color:#555}.rbl span:before{content:'';display:inline-block;width:8px;height:8px;border-radius:2px;background:var(--c);margin-right:4px}</style>")


def stack(c: Ctx, rows, colors, labels):
    """rows: [(site, [shares %])]"""
    h = '<div class="r-stack">'
    for s, vals in rows:
        h += f'<div class="r-hbr"><span class="l">{c.site_html(s)}</span><span class="b st">'
        for v, col, lab in zip(vals, colors, labels):
            if v:
                h += f'<i style="width:{v:.2f}%;background:{col}" title="{e(lab)} {v:.0f}%"></i>'
        h += "</span></div>"
    h += '<div class="r-leg">' + "".join(f'<span style="--c:{col}">{e(l)}</span>' for col, l in zip(colors, labels)) + "</div></div>"
    return h


def lines(c: Ctx, series, months):
    """series: {idx: [v or None]*12}; indexed to each site's own 12-month mean = 100. Solid lines, you thick."""
    W, H, PL, PR, PT, PB = 640, 250, 34, 150, 12, 26
    idxd = {}
    for i, vals in series.items():
        got = [v for v in vals if v is not None]
        mean = (sum(got) / len(got)) if got else 0
        idxd[i] = [None if (v is None or not mean) else v / mean * 100 for v in vals]
    allv = [v for vals in idxd.values() for v in vals if v is not None]
    if not allv:
        return None
    lo, hi = min(allv), max(allv)
    lo, hi = max(0, lo - (hi - lo) * 0.08), hi + (hi - lo) * 0.08 + 1
    X = lambda k: PL + k * (W - PL - PR) / (len(months) - 1)  # noqa: E731
    Y = lambda v: PT + (1 - (v - lo) / (hi - lo)) * (H - PT - PB)  # noqa: E731
    svg = f'<svg class="r-line" viewBox="0 0 {W} {H}" role="img" aria-label="12-month branded search trend, indexed">'
    for g in range(5):
        v = lo + (hi - lo) * g / 4
        svg += f'<line x1="{PL}" x2="{W - PR}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#e5e7eb" stroke-width="1"/><text x="{PL - 5}" y="{Y(v) + 3:.1f}" text-anchor="end" font-size="9" fill="#6b7280">{v:.0f}</text>'
    for k, m in enumerate(months):
        if k % 2 == 0 or k == len(months) - 1:
            svg += f'<text x="{X(k):.1f}" y="{H - 8}" text-anchor="middle" font-size="9" fill="#6b7280">{m[2:4]}-{m[5:]}</text>'
    ends = []
    order = sorted(idxd, key=lambda i: (i == 0, i))   # you drawn last, on top
    for i in order:
        s = c.sites[i]
        pts = [(X(k), Y(v)) for k, v in enumerate(idxd[i]) if v is not None]
        if len(pts) < 2:
            continue
        w = 4 if i == 0 else 1.8
        svg += (f'<polyline fill="none" stroke="{s["color"]}" stroke-width="{w}" stroke-linejoin="round" stroke-linecap="round"'
                f' points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}"><title>{e(s["name"])}</title></polyline>')
        ends.append([i, pts[-1][1]])
    ends.sort(key=lambda t: t[1])
    for j in range(1, len(ends)):
        if ends[j][1] - ends[j - 1][1] < 12:
            ends[j][1] = ends[j - 1][1] + 12
    for i, y in ends:
        s = c.sites[i]
        svg += (f'<text x="{W - PR + 8}" y="{y + 3:.1f}" font-size="11" font-weight="{800 if i == 0 else 600}" fill="{s["color"]}">'
                f'{e(s["name"][:18])}</text>')
    return svg + "</svg>"


def gauge(v, label, color=BLUE):
    if v is None:
        return f'<div class="r-gauge na"><b>—</b><span>{e(label)}</span></div>'
    return (f'<div class="r-gauge"><svg viewBox="0 0 100 100"><circle cx="50" cy="50" r="42" fill="none" stroke="#e5e7eb" stroke-width="10"/>'
            f'<circle cx="50" cy="50" r="42" fill="none" stroke="{color}" stroke-width="10" stroke-linecap="round" '
            f'stroke-dasharray="{v / 100 * 264:.1f} 264" transform="rotate(-90 50 50)"/></svg><b>{v:.0f}</b><span>{e(label)}</span></div>')


def tips_box(c: Ctx, key, title="Improve this pillar"):
    t = tips(c, key)
    if not t:
        return ""
    return (f'<div class="r-tips"><h4>{title}</h4><ol>' + "".join(f"<li>{e(x)} {tag(s)}</li>" for x, s in t) + "</ol></div>")


def grade_pill(c: Ctx, s):
    if s.get("grade"):
        return f'<span class="r-grade {GRADE_CLS[s["grade"]]}">{e(s["grade"])}</span>'
    return ""
