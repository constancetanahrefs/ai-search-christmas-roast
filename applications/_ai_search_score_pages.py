"""AI Search Score — report pages: overview + 7 pillar sub-reports (HTML builders)."""
from __future__ import annotations

import collections
import re

from applications import _ai_search_score_scoring as sc
from applications._ai_search_score_render import (GRADE_CLS, PBADGE, TIPS, cnt, gauge, grade_pill, grid, hbars,
                                                  kpi, kv, lines, mod, nir, pbd, stack, table, tabs, tag, tips_box)
from applications import _ai_search_score_extras_ui as xu  # noqa: E402
from applications._ai_search_score_tooltips import tip  # noqa: E402
from applications._ai_search_score_report import (BLUE, MEN, NEG, PILLARS, PLAT, POS, SUB_POOL, LOWVIS, Q_SHORT, Ctx,
                                                  agreement_pct, cited_pages, p3_readings, lowdata_answers, dedupe_answers, compact, e, fact_sheet, leader, num, p1_shares,
                                                  p2_by_platform, p2_counts, p2_drawbacks, pct, quote_clusters, tips)
from applications._ai_search_score_render import rawbars  # noqa: E402


# ================================================================== shared pieces
def pill_url(url_for, c, slug=None):
    from flask import url_for as uf
    if slug:
        return uf("ai_search_score.report_pillar", sid=c.sub.id, slug=slug, **({"snap": c.snap.id} if c.override else {}))
    return uf("ai_search_score.report_overview", sid=c.sub.id, **({"snap": c.snap.id} if c.override else {}))


SUB_FULL = lambda c: f"Across all Brand Radar answers in {c.country_name}"  # noqa: E731


def na_block(msg="Not enough data for a fair comparison."):
    return f'<div class="r-na">{e(msg)}</div>'


def site_row_you_first(c):
    return c.sites


def pillar_val(c, s, k):
    v = s["pillars"].get(k)
    return None if v is None else v


def score_cell(v):
    return "—" if v is None else f"{v:.0f}"


def hero(c: Ctx):
    b = c.brand
    ov = b.get("overall")
    low = c.low_vis
    when = c.when.strftime("%-d %b %Y") if c.when else ""
    if ov is not None:
        ring = (f'<div class="r-ring"><svg viewBox="0 0 120 120"><circle cx="60" cy="60" r="52" fill="none" stroke="#e5e7eb" stroke-width="10"/>'
                f'<circle cx="60" cy="60" r="52" fill="none" stroke="{BLUE}" stroke-width="10" stroke-linecap="round" '
                f'stroke-dasharray="{ov / 100 * 326.7:.1f} 326.7" transform="rotate(-90 60 60)"/></svg><b>{ov:.0f}</b><span>of 100</span></div>')
    else:
        ring = '<div class="r-ring none"><b>—</b><span>no grade</span></div>'
    out = f'<div class="r-hero">{ring}<div class="r-hero-t"><div class="r-eyebrow">AI SEARCH SCORE</div><h1>{e(b["name"])}</h1>'
    if b.get("grade"):
        out += f'<span class="r-grade {GRADE_CLS[b["grade"]]}">{e(b["grade"])}</span>'
    out += f'<div class="r-m">Country: {e(c.country_label)} · {when}</div>'
    if low:
        out += f'<div class="r-low"><b>{LOWVIS}</b><span>AI answers rarely name this brand, so the AI-answer pillars cannot be compared fairly.</span></div>'
    elif any(str(f).startswith("Low data") for f in b.get("flags") or []):
        out += '<div class="r-low"><b>Low data</b><span>' + e(next(str(f) for f in b["flags"] if str(f).startswith("Low data")).replace("Low data: ", "", 1).capitalize()) + "</span></div>"
    elif ov is None:
        out += '<div class="r-low"><b>Score not available</b><span>' + e(" · ".join(b.get("flags") or ["Too few pillars have enough data."])) + "</span></div>"
    out += "</div>"
    if low and (b.get("p5") or {}).get("score") is not None:
        out += (f'<div class="r-sep"><div class="r-m">Shown separately</div>{gauge(b["p5"]["score"], "Technical readiness")}'
                f'<div class="r-m">Site Audit · your site only</div></div>')
    return out + "</div>"


def tiles(c: Ctx):
    b = c.brand
    h = '<div class="r-tiles">'
    for k, (n, title, slug, _) in PILLARS.items():
        v = b["pillars"].get(k)
        w = c.weights.get(k)
        sep = low = ""
        if c.low_vis and k == "P5":
            sep = " (shown separately)"
        h += (f'<a class="r-tile{" na" if v is None else ""}" href="{pill_url(None, c, slug)}"><div class="t">{n} · {e(title)}</div>'
              f'<div class="n">{score_cell(v)}</div><div class="bar"><i style="width:{v or 0:.0f}%"></i></div>'
              f'<div class="w">{"low data" if v is None else f"{w}% weight"}{sep}</div><div class="dl">Details →</div></a>')
    ov = b.get("overall")
    h += (f'<div class="r-tile total"><div class="t">Total</div><div class="n">{score_cell(ov)}</div>'
          f'<div class="w">{e(b["grade"]) if b.get("grade") else ("no grade" if c.low_vis else "not issued")}</div></div></div>')
    return h


def compare_table(c: Ctx):
    head = ["Brand", "Score", "Share of voice", "Recommended", "Consistency", "Search", "AI & direct visits/mo", "Web mentions"]
    rows = []
    for s in c.sites:
        p = s["pillars"]
        ov = s.get("overall")
        sc_ = "—" if ov is None else f'<b>{ov:.0f}</b> <span class="r-m">{e(s["grade"] or "")}</span>'
        if ov is None and s["idx"] != 0:
            sc_ = '<span class="r-m" title="Not enough AI answers to make a reliable grade.">no grade</span>'
        rows.append([c.site_html(s), sc_, score_cell(p["P1"]), score_cell(p["P2"]), score_cell(p["P3"]), score_cell(p["P4"]),
                     compact((s.get("p6") or {}).get("monthly_ai_direct")), score_cell(p["P7"])])
    return table(head, rows, me=0) + '<div class="r-m mt">Competitors: six pillars. Technical readiness is measured for your site only. Pillar columns are scores out of 100.</div>'


def pil_block(c: Ctx, k, body, extra="", subtitle="", plat=None):
    n, title, slug, _ = PILLARS[k]
    v = c.brand["pillars"].get(k)
    src = TIPS[k]
    sub = f'<div class="r-src">{subtitle}</div>' if subtitle else ""
    return (f'<section class="r-pil" id="p{n}"><div class="r-ph"><span class="r-mt">{n} · {e(title)}{tip(k + ".pillar", "How this score is calculated")}</span>'
            f'<span class="r-rt">{pbd(plat or PBADGE[k])}{tag(src)}<a class="r-more" href="{pill_url(None, c, slug)}">Details →</a></span></div>{sub}'
            f'<div class="r-pb"><div class="r-sc"><div class="big">{score_cell(v)}</div><div class="r-m">{c.weights.get(k)}% weight</div></div>{body}</div>{extra}</section>')


def mentions_p(c, s):
    m = s["mentions"]
    return f'{m["chatgpt"]:,} / {m["aio"]:,}'


def drift_module(c: Ctx, full=True):
    """P3 drift: Q1, Q2, Q6 only; ChatGPT and AIO before/now. The snapshot has no older-period answers."""
    b = c.brand
    xb = xu.drift_module_body(c)
    if xb is not None:
        return mod("What changed in 6 months (Q1 · Q2 · Q6)", "Brand Radar: AI responses", xb, "All", SUB_POOL)
    rows = []
    for q in ("q1_what_it_does", "q2_products", "q6_pricing"):
        cells = []
        for p in sc.PLATFORMS:
            cell = (b.get("p3") or {}).get("cells", {}).get(f"{p}|{q}")
            now = " · ".join(cell["consensus"][:2]) if cell and cell.get("consensus") else '<span class="r-m">not stated</span>'
            if cell and cell.get("n", 0) < 10:
                now += ' <span class="r-flag">low data</span>'
            cells.append(f'<span class="r-m">6 mo ago: not in this run</span><br>now: {e(now) if cell and cell.get("consensus") else now}')
        rows.append([Q_SHORT[q], cells[0], cells[1]])
    body = (table(["Question", "ChatGPT (6 mo → now)", "AI Overviews (6 mo → now)"], rows) +
            nir(c, "P3", "Fact drift (6 months ago vs now, Q1/Q2/Q6)",
                "Answers from 6 months ago (older-period pool and the drift judge) are not stored in the scoring snapshot.",
                "6-month comparison not available for this run. Only today's consensus answers are shown; no 'No fact drift' verdict can be made."))
    return mod("What changed in 6 months (Q1 · Q2 · Q6)", "Brand Radar: AI responses", body, "All", SUB_POOL)


def quote_section(c: Ctx, short=True):
    """Quotes clustered by meaning, ranked by count, grouped Recommended / Mixed / Mentioned / Negative; brand tabs + platform chips."""
    import json
    qc = quote_clusters(c)
    data = {}
    for s in c.sites:
        data[s["idx"]] = {lab: qc[s["idx"]][lab] for lab in ("recommended", "mixed", "mentioned", "negative")}
    tabs_h = '<div class="r-tabs" id="qtabs">' + "".join(
        f'<button type="button" class="{"a" if s["idx"] == 0 else ""}" data-site="{s["idx"]}" style="border-top-color:{s["color"]}">{c.site_html(s)}</button>'
        for s in (c.sites[:2] if short else c.sites)) + "</div>"
    chips = ('<div class="r-chips" id="qplat">Platform: <button type="button" class="a" data-p="all">All</button>'
             '<button type="button" data-p="chatgpt">ChatGPT</button><button type="button" data-p="aio">AI Overviews</button>'
             '<span class="r-m">Quotes are clustered by meaning; the most typical wording of each cluster is shown, ranked by how many answers say it. The platform view splits the same clusters.</span></div>')
    body = (tabs_h + chips + '<div id="qbody"></div>'
            f'<script type="application/json" id="qdata">{json.dumps(data)}</script>'
            f'<script type="application/json" id="qsites">{json.dumps({s["idx"]: {"name": s["name"], "color": s["color"]} for s in c.sites})}</script>')
    more = ""
    if short:
        more = f'<a class="r-more" href="{pill_url(None, c, "recommended")}#quotes">All quotes →</a>'
    return (f'<section class="r-mod" id="quotes"><div class="r-mh"><span class="r-mt">{"What AI says about you · top quotes" if short else "Quotes: what AI says about each brand"}{tip("P2.quotes")}</span>'
            f'<span class="r-rt" id="qbadge">{pbd("All")}{tag("Brand Radar: AI responses")}{more}</span></div>'
            f'<div class="r-src">{SUB_POOL}</div><div class="r-mb">{body}</div></section>')


def p2_chart(c: Ctx, group):
    """P2 raw-count chart + summary, tabs All / ChatGPT / AI Overviews (counts only, no percentages)."""
    items = []
    for key, lab, col in (("all", "All", None), ("chatgpt", "ChatGPT", "#10a37f"), ("aio", "AI Overviews", "#4285f4")):
        pl = None if key == "all" else key
        pc = {s["idx"]: p2_counts(c, s["idx"], pl) for s in c.sites}
        rows = [(c.site_html(s), pc[s["idx"]]["recommended"], pc[s["idx"]]["mixed"], pc[s["idx"]]["mentioned"], pc[s["idx"]]["negative"]) for s in c.sites]
        me = pc[0]
        best = max(c.sites, key=lambda s: pc[s["idx"]]["recommended"])
        lead = f'{e(best["name"])} {pc[best["idx"]]["recommended"]:,}' if pc[best["idx"]]["recommended"] else "—"
        body = (f'<div class="r-ch">{rawbars(c, rows)}</div>' +
                kv([("Recommended", f'{me["recommended"]:,}'), ("Mixed", f'{me["mixed"]:,}'), ("Mentioned only", f'{me["mentioned"]:,}'),
                    ("Negative", f'{me["negative"]:,}'), ("Leader (most recommended answers)", lead)]))
        items.append((f'{lab} <span class="r-m">({me["n"]:,})</span>', body, col))
    return tabs(group, items)


def drawbacks_module(c: Ctx, short=False):
    """Negative points named in Mixed / Negative answers: example quotes that open the full answer. Counts live in the P2 chart (17 Dec fold-in)."""
    d = p2_drawbacks(c)
    ex = ""
    for s in (c.sites[:1] if short else c.sites):
        L = d[s["idx"]]["examples"]
        if not L:
            continue
        ex += (f'<div class="r-m" style="margin-top:8px"><b>{c.site_html(s)}</b> · negative points named in answers ({d[s["idx"]]["all"]:,}; click to open the full answer)</div><ul class="r-ql">' +
               "".join(f'<li><a class="r-cnt" href="#" data-kind="ids" data-ids="{x["id"]}" data-title="{e(s["name"])}: answer naming a negative point" data-n="1">'
                       f'“{e(x["text"][:220])}”</a> <span class="r-m">{PLAT[x["platform"]]}</span></li>' for x in L) + "</ul>")
    if not ex:
        ex = '<div class="r-m">No answer names a negative point.</div>'
    note = ('<div class="r-m">Every answer that names any negative point about the brand or its products (pricing and plan limits included) is Mixed (if it still recommends the brand) or Negative. '
            'Same answer set as the Recommended score: pool answers only, custom-prompt answers excluded.</div>')
    if short:
        return '<div class="r-m" style="margin-top:10px"><b>Negative points AI names</b></div>' + ex
    return mod("Negative points AI names", "Brand Radar: AI responses", ex + note, "All", SUB_POOL, tkey="P2.quotes")


# ================================================================== overview
def overview(c: Ctx, raw_html: str):
    b = c.brand
    sh = p1_shares(c)
    out = hero(c)
    out += '<div class="r-note">Compared with the competitors you named.</div>'
    for f in b.get("flags", []):
        if not str(f).startswith(("Not enough AI answers", "Low data")):
            out += f'<div class="r-warn">⚑ {e(f)}</div>'
    for m in c.r.get("set_messages") or []:
        out += f'<div class="r-info">ℹ {e(m)}</div>'
    out += "<h2>Overview</h2>" + tiles(c)
    out += "<h2>How you compare</h2>" + compare_table(c)
    out += "<h2>Breakdown</h2>"

    # P1
    if b["pillars"]["P1"] is not None:
        rows = [(s, (s.get("p1") or {}).get("share", 0) * 100) for s in c.sites]
        lv, ls = leader(c, lambda s: (s.get("p1") or {}).get("share"))
        per = {p: sh[p][0] for p in sc.PLATFORMS if sh[p][0] is not None}
        best = max(per, key=per.get) if per else None
        weak = min(per, key=per.get) if per else None
        body = (f'<div class="r-ch">{hbars(c, rows, lambda v: f"{v:.0f}%")}</div>' +
                kv([("Mentions (ChatGPT / AIO)", mentions_p(c, b)), ("Leader", f'{e(ls["name"])} {pct(lv)}' if ls else "—"),
                    ("Best platform", PLAT[best] if best else "—"), ("Weakest", PLAT[weak] if weak else "—")]))
    else:
        body = na_block() + kv([("Mentions (ChatGPT / AIO)", mentions_p(c, b)), ("Leader", "—")])
    out += pil_block(c, "P1", body, subtitle=SUB_FULL(c))

    # P2
    p2 = b.get("p2") or {}
    if b["pillars"]["P2"] is not None and p2.get("n"):
        body = '<div style="flex:1;min-width:0;width:100%;grid-column:2/-1">' + p2_chart(c, "p2ov") + "</div>"
        p2extra = '<div style="padding:0 14px 12px">' + drawbacks_module(c, short=True) + "</div>"
    else:
        body = na_block("Not enough answers about this brand to show how AI positions it.")
        p2extra = ""
    out += pil_block(c, "P2", body, extra=p2extra, subtitle=SUB_POOL)

    # P3
    p3rows = [(s, agreement_pct(s)) for s in c.sites]
    extra = ""
    if b["pillars"]["P3"] is not None:
        fs = fact_sheet(c) or []
        lv, ls = leader(c, lambda s: agreement_pct(s))
        body = (f'<div class="r-ch">{hbars(c, p3rows, lambda v: f"{v:.0f}%", maxv=100)}</div>' +
                kv([("Agreement", f'{(agreement_pct(b) or 0):.0f}%'), ("Platforms read", " + ".join(PLAT[p] for p in (b["p3"] or {}).get("platforms", []))),
                    ("Leader", f'{e(ls["name"])} {lv:.0f}%' if ls else "—"), ("Brand answers read", f'{sum(b["subject_answers"].values()):,}')]))
        extra = ('<div class="r-fs">' + "".join(f'<div class="box"><b>{e(a)}</b>{e(v)}' + (f' <span class="r-m">{(g or 0) * 100:.0f}%</span>' if g is not None else "") + "</div>" for a, v, g in fs) + "</div>")
        extra += '<div class="r-sub3">' + drift_module(c) + "</div>"
    else:
        body = na_block(f"Fewer than 15 AI answers on a platform describe {b['name']}, so its consistency cannot be measured.")
    out += pil_block(c, "P3", body, extra, subtitle=SUB_POOL)

    # P4
    p4 = b.get("p4") or {}
    tl = c.timelines()
    svg = lines(c, {i: [v for _, v in t] for i, t in tl.items()}, [m for m, _ in tl[0]]) if tl.get(0) else None
    lv, ls = leader(c, lambda s: (s.get("p4") or {}).get("volume"))
    if svg:
        chart = f'<div class="r-ch">{svg}<div class="r-m">12-month trend, each brand indexed to its own average · you thick</div></div>'
    else:
        chart = f'<div class="r-ch">{hbars(c, [(s, (s.get("p4") or {}).get("volume")) for s in c.sites], lambda v: compact(v))}</div>'
        c.gap("P4", "12-month trend line (overview)", "Search-demand timeline response not stored; bars of current volume shown instead")
    out += pil_block(c, "P4", chart + kv([("Searches/mo (current)", num(p4.get("volume"))), ("12-mo trend", pct(p4.get("trend"), 0, True)),
                                            ("Leader", f'{e(ls["name"])} {compact(lv)}' if ls else "—"), ("Country", e(c.country_label))]))

    # P5
    p5 = b.get("p5") or {}
    if p5.get("score") is not None:
        hl = c.health() or {}
        body = (f'<div class="r-gauges">{gauge(p5.get("health"), "Health")}{gauge(p5.get("ai"), "AI Discoverability")}</div>' +
                kv([("Combined", f'{p5["score"]:.0f}'), ("Crawl date", (p5.get("date") or "")[:10]), ("Previous crawl", "none yet" if not hl.get("previous_crawl") else "compared"),
                    ("Scope", "your site only")]))
    else:
        body = na_block(p5.get("note") or "Technical readiness not available.")
    out += pil_block(c, "P5", body)

    # P6
    p6 = b.get("p6") or {}
    lv, ls = leader(c, lambda s: (s.get("p6") or {}).get("ai_share"))
    out += pil_block(c, "P6", f'<div class="r-ch">{hbars(c, [(s, (s.get("p6") or {}).get("monthly_ai_direct")) for s in c.sites], lambda v: compact(v))}<div class="r-m">AI & direct visits per month</div></div>' +
                     kv([("AI visits (12 mo)", num(p6.get("ai_12m"))), ("AI share of visits", pct(p6.get("ai_share"), 2)),
                         ("Leader share", f'{e(ls["name"])} {pct(lv, 2)}' if ls else "—"), ("AI + direct, last 3 mo vs same 3 mo 6 months earlier", pct(p6.get("ai_trend"), 0, True))]))

    # P7
    p7 = b.get("p7") or {}
    cn = p7.get("raw_counts") or {}
    ac = p7.get("counts") if p7.get("sample_precision") else cn
    out += pil_block(c, "P7", f'<div class="r-ch">{p7bars(c)}</div>' +                     kv([("Web pages", compact(ac.get("web"))), ("Reddit threads", compact(ac.get("reddit"))), ("YouTube videos", compact(ac.get("youtube"))),
                         ("Counted in score", ", ".join(p7.get("sources_used") or []) or "—")]))

    out += "<h2>What AI says about you</h2>" + (quote_section(c, short=True) if (b.get("p2") or {}).get("n") else
                                                 mod("What AI says about you · top quotes", "Brand Radar: AI responses",
                                                     nir(c, "P2", "Quotes (overview)", "No answers describe this brand, so there are no quotes to show.", "Not enough AI answers to quote."), "All", SUB_POOL))
    pr = priorities(c)
    out += "<h2>Top priorities</h2>"
    if pr:
        adv = (c.extra("top_advice") or {}).get("items") or {}
        out += '<div class="r-tipsg">' + "".join(tip_html(i, t, txt, src, slug, k, adv.get(k), c) for i, (t, txt, src, slug, k) in enumerate(pr, 1)) + "</div>"
    else:
        out += na_block("Not enough data to suggest priorities.")
    out += "<h2>About this report</h2>" + about(c)
    out += ('<h2>Raw data <span class="r-m">platform badge per dataset: All = ChatGPT + AI Overviews; traffic, audit and search demand: n/a</span></h2>' + raw_html)
    out += foot(c)
    return out


def tip_html(i, t, txt, src, slug, k, a, c):
    """Gemini action advice (when valid) replaces the fixed tip text as the main copy; the fixed tip is the fallback. Quote sits in a separate box."""
    ok = bool(a and a.get("url") and a.get("v") != 1 and a.get("advice"))
    main = e(a["advice"]) if ok else e(txt)
    return (f'<div class="r-tip"><span class="n">{i}</span><div><b>{e(t)}</b>{main} {tag(src)} '
            f'<a class="r-more" href="{pill_url(None, c, slug)}">Details →</a>{blog_advice(a) if ok else ""}</div></div>')


BOOK_SVG = ('<svg class="r-bk" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="#FF8B00" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
            '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5z"/><path d="M4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5"/></svg>')


def blog_advice(a):
    """Cached Gemini quote box (one action from one Ahrefs article, validated at generation time). No LLM call on page load."""
    if not a or not a.get("url") or a.get("v") == 1:
        return ""
    return (f'<aside class="r-adm">{BOOK_SVG}<div><div class="r-adl">From the Ahrefs blog</div>'
            f'<div>“{e(a.get("quote", ""))}”</div>'
            f'<div class="r-ads"><a href="{e(a["url"])}" target="_blank" rel="noopener">{e(a.get("header", ""))}</a> · {e(a.get("title", ""))}</div></div></aside>')


def priorities(c):
    from applications._ai_search_score_report import priorities as _p
    return _p(c)


def about(c: Ctx):
    b = c.brand
    p6 = b.get("p6") or {}
    pool = b.get("pool") or {}
    flags = []
    for k in c.weights:
        if c.brand["pillars"].get(k) is None:
            flags.append(f"{PILLARS[k][1]} left out")
    flags += [f for f in c.brand.get("flags", []) if not str(f).startswith("Not enough")]
    flags += c.r.get("set_messages") or []
    used = [PLAT[p] for p in c.r.get("p1_platforms_used", [])] or list(PLAT.values())
    items = [("Country", e(c.country_label) + (f' <span title="{e(c.r.get("country_note", ""))}">ⓘ</span>' if c.r.get("country_note") else "")),
             ("Date range (traffic)", e(p6.get("window") or "—")), ("Data pulled", e((c.r.get("generated_at") or "")[:10])),
             ("Competitors", str(len(c.sites) - 1)),
             ("Answers: ChatGPT", f'now {pool.get("chatgpt", 0)} · 6 mo ago ' + (str(xu.pool_old(c, "chatgpt")) if xu.pool_old(c, "chatgpt") is not None else '<span class="r-m">not in this run</span>')),
             ("Answers: AI Overviews", f'now {pool.get("aio", 0)} · 6 mo ago ' + (str(xu.pool_old(c, "aio")) if xu.pool_old(c, "aio") is not None else '<span class="r-m">not in this run</span>')),
             ("AI platforms checked", e(", ".join(PLAT.values())) + " (AI visits count all AI assistants)"),
             ("Low-data flags", e("; ".join(flags)) if flags else "None"),
             ("Scoring", "Relative to the leader for share of voice, recommended and consistency; fixed scales for search, visits and web mentions; technical absolute")]
    return '<div class="r-about">' + "".join(f"<div><b>{k}</b>{v}</div>" for k, v in items) + "</div>"


def foot(c: Ctx):
    wt = ", ".join(f"{PILLARS[k][1]} {w}%" for k, w in c.weights.items())
    return (f'<div class="r-foot"><b>How this score is made.</b> 7 weighted pillars: {e(wt)}. Grades: Leader 80–100 · Strong 65–79 · Average 45–64 · Weak 25–44 · Invisible 0–24. '
            f'A pillar with too little data is left out and the rest re-weighted.<br><br>Data provided by Ahrefs. Internal preview: rendered from stored snapshot #{c.snap.id}; no live Ahrefs calls.</div>')


# ================================================================== raw data
def raw_section(c: Ctx, url_csv, url_all, url_data="", inline=False):
    import json
    from applications._ai_search_score_report import raw_counts
    N = raw_counts(c)
    dp = [("Share of voice", "Share of voice"), ("Recommended", "Recommendation labels"), ("Consistency", "Fact sheets"),
          ("Search demand", "Search demand"), ("Technical", "Site Audit"), ("AI traffic", "AI traffic"), ("Web mentions", "Web mentions")]
    h = '<div class="r-dp">' + "".join(f'<div><b>{N.get(t, 0):,}</b><span>{e(n)}<br>datapoints</span></div>' for n, t in dp) + "</div>"
    badges = {"Share of voice": "All", "AI responses": "All", "Recommendation labels": "All", "Fact sheets": "All"}
    names = list(N)
    h += ('<div class="r-xl" id="xl" data-src="' + e(url_data) + '"><div class="r-tabs">' + "".join(
        f'<button type="button" class="{"a" if i == 0 else ""}" data-t="{e(n)}">{e(n)}</button>' for i, n in enumerate(names)) + "</div>"
        '<div class="r-tool"><input type="text" placeholder="Search this tab…" id="xlq"><span id="xlb"></span><span class="sp"></span>'
        f'<a class="r-btn" id="xlcsv" href="{url_csv}">Export tab (CSV)</a></div><div class="r-tw" id="xltb"><div class="r-m" style="padding:8px">Loading…</div></div>'
        '<div class="r-m" id="xlnote" style="padding:6px 8px"></div></div>'
        f'<div class="mt"><a class="r-btn p" href="{url_all}">Export all raw data (CSV, one file per tab, zipped)</a></div>'
        f'<script type="application/json" id="xlbadges">{json.dumps(badges)}</script>')
    if inline:   # portal publisher (static copy) needs the data in the page
        from applications._ai_search_score_report import raw_tables
        data = {k: {"h": hh, "r": rows[:150], "n": len(rows)} for k, (hh, rows) in raw_tables(c).items()}
        h += f'<script type="application/json" id="xldata">{json.dumps(data, default=str)}</script>'
    return h


def _fmt_cell(v):
    if v is None or v == "":
        return "—" if v is None else ""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        return f"{v:,.1f}" if v != int(v) else f"{int(v):,}"
    t = str(v)
    return e(t if len(t) <= 220 else t[:220] + "…")


RAW_JS = r"""<script>(function(){
var PS=10;
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(m){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m]})}
document.querySelectorAll('.r-rawt').forEach(function(box){
  var rows=[].slice.call(box.querySelectorAll('tbody tr[data-r]')),pg=1,n=rows.length,tot=Math.max(1,Math.ceil(n/PS));
  var pr=box.querySelector('.pg-prev'),nx=box.querySelector('.pg-next'),lb=box.querySelector('.pg-l');
  function show(){rows.forEach(function(r,i){r.style.display=(i>=(pg-1)*PS&&i<pg*PS)?'':'none'});
    if(lb)lb.textContent='Page '+pg+' of '+tot;if(pr)pr.disabled=pg<=1;if(nx)nx.disabled=pg>=tot}
  if(pr)pr.onclick=function(){if(pg>1){pg--;show()}};if(nx)nx.onclick=function(){if(pg<tot){pg++;show()}};show();
});
var V=document.getElementById('rawv');
function open_(title,html){V.querySelector('h3').textContent=title;V.querySelector('.bd').innerHTML=html;V.style.display='block'}
V.addEventListener('click',function(e){if(e.target===V||e.target.classList.contains('x'))V.style.display='none'});
document.addEventListener('keydown',function(e){if(e.key=='Escape')V.style.display='none'});
function show(rows,empty){return rows.length?rows.map(function(r){return '<div class="ans"><div class="r-m"><b>'+esc(r.brand)+'</b> · '+esc(r.platform)+(r.label?' · '+esc(r.label):'')+' · '+esc(r.date)+'</div><div><b>Q: '+esc(r.question)+'</b></div><div class="tx">'+esc(r.text)+'</div></div>'}).join(''):'<div class="r-m">'+empty+'</div>'}
function load(q,title,empty){open_(title,'<div class="r-m">Loading…</div>');
  fetch(V.getAttribute('data-url')+'?'+q+(V.getAttribute('data-snap')?'&snap='+V.getAttribute('data-snap'):'')).then(function(r){return r.json()}).then(function(j){
    open_(title,'<div class="r-m">'+j.n+' answer'+(j.n==1?'':'s')+'</div>'+show(j.rows,empty))}).catch(function(){open_(title,'Could not load.')})}
document.addEventListener('click',function(e){
  var b=e.target.closest('.rawans');if(b){e.preventDefault();if(b.hasAttribute('data-text')){open_('Full answer','<div class="ans"><div class="tx">'+esc(b.getAttribute('data-text'))+'</div></div>');return}load('ids='+b.getAttribute('data-id'),'Full answer','No stored answer.');return}
  var t=e.target.closest('tr.rawtopic');if(t&&!e.target.closest('a,button')){load('topic='+encodeURIComponent(t.getAttribute('data-topic'))+'&site='+t.getAttribute('data-site'),t.getAttribute('data-topic')+' · '+t.getAttribute('data-brand'),'No stored answers assigned to this topic for this brand.')}
});
})();</script>"""


def _prev(txt, n=200):
    t = re.sub(r"\s+", " ", txt or "").strip()
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


FS_TIPS = {
    "Answers read": ("Answers about this brand (sampled)",
                     "Answers where the brand is the subject on this platform, highest search volume first, capped at 50. These are the answers that were read for the fact sheet."),
    "Answers stating": ("Answers that answer this question",
                        "Of the sampled answers, those that actually state something for this question (at least one value was found and tagged). Answers that say nothing on it are left out."),
    "Agreement %": ("Share giving the most common answer",
                    "One-answer questions (what it does, who it is for, pricing): share of answering answers that give the most common tag. List questions (products, best, worst things): an item counts if 20%+ of answering answers name it; each answer scores the share of its items that count; the figure is the average. It is 0% when no item reaches 20%."),
    "Consensus": ("Most common answers",
                  "The most common tags for this question (top 1 for one-answer questions, top 3 for lists), most frequent first. For lists these are shown even when they are below the 20% line that counts towards agreement."),
}


def cnt_tag(t, ttl, base):
    return (f'<a class="r-cnt" href="#" data-kind="p3" data-mode="stating" data-site="{base["site"]}" data-platform="{base["platform"]}" '
            f'data-q="{base["q"]}" data-tag="{e(t)}" data-title="{e(ttl + " · tagged: " + t)}" data-n="">{e(t)}</a>')


def raw_pillar(c: Ctx, k, url_csv, url_zip):
    """'Raw data' section at the bottom of a pillar page: the tables behind this pillar, 10 rows per page, CSV per table + pillar ZIP."""
    from flask import url_for
    from applications._ai_search_score_report import raw_tables, PILLAR_TABS, TAB_META
    T = raw_tables(c)
    meta = getattr(c, "rowmeta", {})
    names = [n for n in PILLAR_TABS.get(k, []) if n in T]
    LIM = 2000
    ans_url = url_for("ai_search_score.report_answers", sid=c.sub.id)
    out = ['<style>.r-raw{margin-top:28px}.r-raw h2{margin:0 0 4px}.r-rawt{border:1px solid var(--line);border-radius:10px;margin:12px 0;overflow:hidden}'
           '.r-rawt .th{display:flex;gap:8px;align-items:center;padding:8px 10px;background:#f3f4f6;border-bottom:1px solid var(--line);flex-wrap:wrap}'
           '.r-rawt .th b{font-size:14px}.r-rawt .th .sp{flex:1}.r-rawt .bd{font-size:11px;background:#e0e7ff;color:#3730a3;border-radius:9px;padding:1px 7px}'
           '.r-rawt .sc{overflow-x:auto}.r-rawt td.n{text-align:right;font-variant-numeric:tabular-nums}.r-rawt .nt{padding:6px 10px}'
           '.r-rawt td{vertical-align:top}.r-rawt td.a{min-width:320px;max-width:520px;white-space:normal}.r-rawt tr.rawtopic{cursor:pointer}.r-rawt tr.rawtopic:hover td{background:#eef2ff}'
           '.r-rawt .pgb{display:flex;gap:8px;align-items:center;padding:6px 10px;border-top:1px solid var(--line)}.r-rawt .pgb button:disabled{opacity:.4;cursor:default}'
           '#rawv{display:none;position:fixed;inset:0;background:rgba(17,24,39,.4);z-index:99}#rawv .p{position:absolute;right:0;top:0;bottom:0;width:min(680px,100%);background:#fff;color:#111;padding:14px 16px;overflow:auto;border-left:2px solid var(--blue);font:13px/1.5 Inter,sans-serif}'
           '#rawv .x{float:right;border:1px solid #6b7280;background:#f3f4f6;padding:2px 10px;cursor:pointer;font-weight:700;border-radius:6px}#rawv .ans{border-bottom:1px solid #e5e7eb;padding:10px 0}'
           '#rawv .tx{white-space:pre-wrap;margin-top:6px;color:#1f2937}</style>',
           '<div class="r-raw"><h2>Raw data</h2><div class="r-m">The tables behind this pillar, 10 rows per page. Export each as CSV (all rows), or download all of them together.</div>']
    for n in names:
        h, rows = T[n]
        badge, note = TAB_META.get(n, ("All", ""))
        rm = meta.get(n) or []
        tid = "rw" + re.sub(r"\W", "", n)
        ai = h.index("Answer") if "Answer" in h else -1
        head = "".join(f"<th>{e(x)}</th>" for x in h)
        if n == "Fact sheets":   # display-only plain-language headers (CSV headers unchanged)
            head = "".join(f'<th title="{e(FS_TIPS[x][1])}">{e(FS_TIPS[x][0])}</th>' if x in FS_TIPS else f"<th>{e(x)}</th>" for x in h)
        body = []
        for i, r in enumerate(rows[:LIM]):
            tds = []
            for ci, v in enumerate(r):
                if ci == ai and i < len(rm) and "id" in rm[i]:
                    tds.append(f'<td class="a">{e(_prev(v))}<br><a href="#" class="rawans r-btn" data-id="{rm[i]["id"]}">Read full answer</a></td>')
                elif ci == ai and i < len(rm) and rm[i].get("text"):
                    tds.append(f'<td class="a">{e(_prev(v))}<br><a href="#" class="rawans r-btn" data-text="{e(rm[i]["text"])}">Read full answer</a></td>')
                else:
                    tds.append(f'<td class="{"n" if isinstance(v, (int, float)) and not isinstance(v, bool) else ""}">{_fmt_cell(v)}</td>')
            if n == "Fact sheets" and i < len(rm) and len(r) >= 7:
                m_ = rm[i]
                base = dict(site=m_["site"], platform=m_["platform"], q=m_["q"])
                ttl = f'{r[0]} · {r[1]} · {r[2]}'
                tds[3] = f'<td class="n">{cnt(r[3] or 0, ttl + " · answers that answer this question", "p3", mode="stating", **base)}</td>'
                tds[4] = f'<td class="n">{cnt(r[4] or 0, ttl + " · answers about this brand (sampled)", "p3", mode="read", **base)}</td>'
                tds[6] = "<td>" + (" · ".join(cnt_tag(t, ttl, base) for t in m_["cons"]) or "—") + "</td>"
            attrs = ""
            if n == "Topics" and i < len(rm):
                attrs = f' class="rawtopic" data-topic="{e(rm[i]["topic"])}" data-site="{rm[i]["site"]}" data-brand="{e(r[1])}" title="Click to see the stored answers for this topic and brand"'
            body.append(f'<tr data-r="1"{attrs}>{"".join(tds)}</tr>')
        if not rows:
            body.append(f'<tr><td colspan="{len(h)}"><span class="r-m">No data stored for this table.</span></td></tr>')
        pgb = ('<div class="pgb"><button type="button" class="r-btn pg-prev">‹ Prev</button><span class="pg-l r-m"></span>'
               '<button type="button" class="r-btn pg-next">Next ›</button></div>') if len(rows) > 10 else ""
        cap = f" (first {LIM:,} shown; the CSV has all)" if len(rows) > LIM else ""
        extra = " Click a row to read the stored answers assigned to that topic for that brand." if n == "Topics" else ""
        out.append(f'<div class="r-rawt" id="{tid}"><div class="th"><b>{e(n)}</b><span class="bd">{e(badge)}</span>'
                   f'<span class="r-m">{len(rows):,} rows</span><span class="sp"></span>'
                   f'<a class="r-btn" href="{url_csv(n)}">Export CSV</a></div>'
                   f'<div class="sc"><table class="r-t"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>{pgb}'
                   f'<div class="nt r-m">{e(note)}{extra}{cap}</div></div>')
    out.append(f'<div class="mt"><a class="r-btn p" href="{url_zip}">Download all for this pillar (ZIP)</a></div></div>')
    out.append(f'<div id="rawv" data-url="{ans_url}" data-snap="{c.snap.id if c.override else ""}"><div class="p"><span class="x">Close ✕</span><h3></h3><div class="bd"></div></div></div>')
    out.append(RAW_JS)
    return "".join(out)


# ================================================================== sub-reports
def head(c: Ctx, k):
    n, title, slug, _ = PILLARS[k]
    v = c.brand["pillars"].get(k)
    w = c.weights.get(k)
    when = c.when.strftime("%-d %b %Y") if c.when else ""
    sepn = ""
    if c.low_vis and k == "P5":
        sepn = " · shown separately from the grade"
    return (f'<a class="r-bc" href="{pill_url(None, c)}">← Overview</a><div class="r-head">'
            f'<div class="r-hs"><b>{score_cell(v)}</b><span>{"of 100" if v is not None else "low data"}</span></div>'
            f'<div><h1>{n} · {e(title)} {tip(k + ".pillar", "How this score is calculated")}</h1><div class="r-m">{w}% of total score{sepn} · {e(c.brand["name"])} · Country: {e(c.country_label)} · {when}</div></div></div>')


def sov_page(c: Ctx):
    sh = p1_shares(c)
    b = c.brand
    # heatmap
    def shade(v):
        if v is None:
            return ""
        a = min(0.85, 0.08 + v * 1.6)
        return f"background:rgba(58,87,252,{a:.2f});" + ("color:#fff" if a > 0.5 else "")
    rows = []
    for s in c.sites:
        cells = []
        for p in sc.PLATFORMS:
            v = sh[p][s["idx"]]
            cells.append(f'<td class="h" style="{shade(v)}">{"—" if v is None else pct(v)}<span class="sub">{s["mentions"].get(p) or 0:,} named</span></td>')
        pool = " / ".join(cnt((s["pool"] or {}).get(p, 0), f'{s["name"]}: {PLAT[p]} answers in the pool', "pool", site=s["idx"], platform=p) for p in sc.PLATFORMS)
        subj = " / ".join(cnt((s["subject_answers"] or {}).get(p, 0), f'{s["name"]}: {PLAT[p]} answers about the brand', "subject", site=s["idx"], platform=p) for p in sc.PLATFORMS)
        rows.append(f'<tr{" class=me" if s["idx"] == 0 else ""}><td>{c.site_html(s)}</td>{cells[0]}{cells[1]}<td class="c">{pool}</td><td class="c">{subj}</td></tr>')
    t = ('<div class="r-tw"><table class="r-t heat"><thead><tr><th>Brand</th><th>ChatGPT</th><th>AI Overviews</th>'
         '<th title="Answers in the stored pool that name the brand: ChatGPT / AI Overviews">Pool answers</th><th title="Pool answers where the brand is the subject">About the brand</th></tr></thead><tbody>'
         + "".join(rows) + "</tbody></table></div>"
         '<div class="r-m mt">Shares = each brand\'s named mentions ÷ all named mentions of the brands compared (full index). The last two columns count answers in the stored pool (clickable).</div>')
    gaprows = []
    for p in sc.PLATFORMS:
        lv, ls = leader(c, lambda s, p=p: sh[p][s["idx"]])
        mine = sh[p][0]
        gaprows.append([PLAT[p], pct(mine), f'{e(ls["name"])} {pct(lv)}' if ls else "—",
                        "—" if mine is None or lv is None else f"{(mine - lv) * 100:+.0f} pts"])
    gap = table(["Platform", "You", "Leader", "Gap"], gaprows)
    ppl = [sh[p][0] for p in sc.PLATFORMS]
    if all(v is not None for v in ppl):
        gap += f'<div class="r-m mt">ChatGPT vs AI Overviews for you: {abs(ppl[0] - ppl[1]) * 100:.0f} pts ({"ChatGPT" if ppl[0] > ppl[1] else "AI Overviews"} stronger).</div>'
    topic = xu.topics_block(c) or nir(c, "P1", "Share of voice by topic (10 industry topics)",
                "Brand Radar topics_results (per-topic mention counts) and the LLM topic clustering were not run/stored in the scoring snapshot.",
                "Topic-level share of voice is not in this run.")
    dom = xu.domains_block(c) or nir(c, "P1", "Where to get mentioned for your weak topics (cited domains)", "Brand Radar cited_domains per weak topic was not fetched; depends on the topic module.")
    weak = xu.weak_block(c) or nir(c, "P1", "Weak spots (low-visibility topics)", "Needs the topic shares (not stored).")
    out = head(c, "P1")
    if c.brand["pillars"]["P1"] is None:
        out += '<div class="r-info">Low data: fewer than 30 named mentions for the set, so Share of voice is left out of the score.</div>'
    out += grid("g21", [mod("Share of voice: brand × platform", "Brand Radar: Share of voice", t, "All", SUB_FULL(c)),
                        mod("Gap to the leader", "Brand Radar: Share of voice", gap, "All", SUB_FULL(c))])
    out += grid("", [mod("Share of voice by topic (industry topics)", "Brand Radar: AI responses", topic, "All", SUB_POOL)])
    out += grid("g2", [mod("Where to get mentioned for your weak topics", "Brand Radar: Cited domains", dom, "All"),
                       mod("Weak spots", "Brand Radar: AI responses", weak, "All", SUB_POOL)])
    return out + tips_box(c, "P1")


def rec_page(c: Ctx):
    b = c.brand
    out = head(c, "P2")
    p2 = b.get("p2") or {}
    if not p2.get("n"):
        out += mod("Positioning per site", "Brand Radar: AI responses", na_block("Not enough AI answers describe this brand to show how it is positioned."), "All", SUB_POOL)
    bp = p2_by_platform(c)
    prow = [(PLAT[p], v["recommended"], v["mixed"], v["mentioned"], v["negative"]) for p, v in bp.items()]
    cnts = table(["Brand", "Recommended", "Mixed", "Mentioned", "Negative", "Answers"],
                 [[c.site_html(s), cnt((s["p2"] or {}).get("recommended", 0), f'{s["name"]}: recommended answers', "label", site=s["idx"], label="recommended"),
                   cnt((s["p2"] or {}).get("mixed", 0), f'{s["name"]}: mixed answers', "label", site=s["idx"], label="mixed"),
                   cnt((s["p2"] or {}).get("mentioned", 0), f'{s["name"]}: mentioned answers', "label", site=s["idx"], label="mentioned"),
                   cnt((s["p2"] or {}).get("negative", 0), f'{s["name"]}: negative answers', "label", site=s["idx"], label="negative"),
                   (s["p2"] or {}).get("n", 0)] for s in c.sites], me=0)
    tt = ('<div class="r-m">What counts: <b>Recommended</b> = named best or first choice, in a recommended shortlist with positive framing, or described as popular, widely used, well established or trusted. '
          '<b>Mixed</b> = would be Recommended, but the answer also names a negative point about the brand or its products (pricing and plan limits count). '
          '<b>Mentioned</b> = named neutrally among options, in passing or as an example, with no negative point. <b>Negative</b> = named in passing or among options but with a negative point, or warned against, called worse or a poor fit.</div>')
    out += grid("g2", [mod("Positioning per site", "Brand Radar: AI responses", p2_chart(c, "p2rec") + tt, "All", SUB_POOL),
                       mod(f"Positioning by platform — {e(b['name'])}", "Brand Radar: AI responses", rawbars(c, prow) if p2.get("n") else na_block(), "All", SUB_POOL)])
    out += grid("", [mod("Answer counts behind the bars", "Brand Radar: AI responses", cnts + '<div class="r-m mt">Click a count to open the answers behind it.</div>', "All", SUB_POOL)])
    out += grid("", [drawbacks_module(c)])
    out += quote_section(c, short=False) if p2.get("n") else mod("Quotes: what AI says about each brand", "Brand Radar: AI responses",
                                                                nir(c, "P2", "Quotes", "No stored answers describe this brand.", "Not enough AI answers to quote."), "All", SUB_POOL)
    # sentiment, rec share
    lv, ls = leader(c, lambda s: (s.get("p2") or {}).get("pct_recommended"))
    sent = xu.sentiment_block(c) or nir(c, "P2", "Sentiment share (Ahrefs positive / neutral / negative / mixed)", "Brand Radar brand_sentiment_by_brand was not fetched; sentiment labels are not in the snapshot.")
    share = kpi([(pct(p2.get("pct_recommended")), "you"), (pct(lv), f'leader{(" · " + e(ls["name"])) if ls else ""}'),
                 ("—" if lv is None or p2.get("pct_recommended") is None else f'{(p2["pct_recommended"] - lv) * 100:+.0f}', "gap (pts)")]) if p2.get("n") else na_block()
    wts = '<div class="r-m">Recommended 100 · Mixed 50 · Mentioned 30 · Negative 0 points. Averaged over answers where the brand is the subject, damped below 15 answers, then compared with the leader.</div>'
    out += grid("g3", [mod("Sentiment share", "Brand Radar: Sentiment", sent, "All"), mod("Recommended-answer share", "Brand Radar: AI responses", share, "All", SUB_POOL),
                       mod("Score weights (4 labels)", "", wts, "All")])
    rf = xu.recfor_block(c) or nir(c, "P2", "Recommended for what — top 3 per brand", "The LLM 'recommended for' extraction was not run in the scoring pipeline.")
    out += grid("", [mod("Recommended for what — top 3 per brand, side by side", "Brand Radar: AI responses", rf, "All", SUB_POOL)])
    cp = cited_pages(c)
    if cp and cp.get("pages"):
        rows = []
        typed = c.extra("p2_pages") is not None
        for i, p in enumerate(cp["pages"]):
            ty, tp_ = xu.page_cols(c, p["url"])
            rows.append([f'<span class="mono">{e(p["url"][:90])}</span>', e(p["domain"]),
                         e(ty) if ty else '<span class="r-m">Untyped</span>', e(tp_) if tp_ else '<span class="r-m">—</span>',
                         cnt(p["n"], f'Answers citing {p["domain"]} where you are not named', "page", i=i)])
        body = table(["Page", "Domain", "Type", "Topic", "Answers"], rows) + (
            '<div class="r-m mt">Counted from the stored answers: answers that name a competitor but not you, grouped by cited page. Click a count to see them.</div>')
        if not typed:
            c.gap("P2", "Pages where competitors are cited, you are not: Ahrefs page type and topic columns",
                  "Page type (Brand Radar cited_pages) and topic clustering were not fetched; shown as Untyped / —. Counts are pool-based, not the full index.")
    else:
        body = nir(c, "P2", "Pages where competitors are cited, you are not", "Raw ai_responses_results rows (with cited sitelinks) are not stored for this snapshot.")
    out += grid("", [mod("Pages where competitors are cited, you are not", "Brand Radar: AI responses", body, "All", SUB_POOL)])
    return out + tips_box(c, "P2")


ANS_CSS = ('<style>.r-ap{margin:6px 0}.r-ap summary{cursor:pointer;font-weight:600;padding:4px 0}.r-ap .it{border:1px solid #e5e7eb;border-radius:8px;padding:8px 10px;margin:6px 0;background:#fff}'
           '.r-ap .it .qq{font-weight:600;font-size:12.5px;margin-bottom:4px}.r-ap .it .ans{white-space:pre-wrap;word-break:break-word;font-size:12px;line-height:1.5;max-height:260px;overflow:auto}'
           '.r-ap mark{background:#fde68a;color:#111;padding:0 1px;border-radius:2px}.r-ap .tg{font-size:11px;color:#3730a3;background:#e0e7ff;border-radius:9px;padding:1px 7px;margin-left:6px;font-weight:500}</style>')


def _ans_cards(rows, tags=None):
    h = ""
    for i, r in enumerate(rows):
        tg = f'<span class="tg">{e(tags[i])}</span>' if tags and tags[i] else ""
        h += (f'<div class="it"><div class="qq">{e(r["question"])}{tg}</div>'
              f'<div class="ans">{r["html"] or e(r["excerpt"])}</div></div>')
    return h


def answers_tabs(c: Ctx, group, per_plat, note=""):
    """per_plat: {platform: [(code, label, [answer], [tags or None])]} -> ChatGPT / AI Overviews tabs with answers grouped by question."""
    items = []
    for p, col in (("chatgpt", "#10a37f"), ("aio", "#4285f4")):
        groups = per_plat.get(p) or []
        tot = len({a["id"] for _, _, g, _ in groups for a in g})
        body = ""
        for code, lab, g, tg in groups:
            if not g:
                continue
            rows = rr_answer_rows(c, g)
            body += (f'<details class="r-ap" open><summary>{e(code)} · {e(lab)} <span class="r-m">({len(g)} answer{"s" if len(g) != 1 else ""})</span></summary>'
                     f'{_ans_cards(rows, tg)}</details>')
        if not body:
            body = '<div class="r-m">No stored answers about this brand on this platform.</div>'
        items.append((f'{PLAT[p]} <span class="r-m">({tot})</span>', body, col, tot))
    if items and items[0][3] == 0 and any(it[3] for it in items[1:]):   # open the platform that has answers first
        items.sort(key=lambda it: -it[3])
    items = [it[:3] for it in items]
    return ANS_CSS + (f'<div class="r-m">{note}</div>' if note else "") + tabs(group, items)


def rr_answer_rows(c, g):
    from applications._ai_search_score_report import answer_rows
    return answer_rows(c, g, g[0]["site"] if g else None)


def con_page(c: Ctx):
    b = c.brand
    out = head(c, "P3")
    cells = (b.get("p3") or {}).get("cells") or {}
    if b["pillars"]["P3"] is None or not cells:
        n = sum((b.get("subject_answers") or {}).values())
        out += mod("Key questions", "Brand Radar: AI responses", na_block(f"Only {n} AI answer{'s' if n != 1 else ''} describe {b['name']} (15 needed on a platform), so {b['name']}'s consistency cannot be measured. Competitor rows in the raw data are shown for comparison only."), "All", SUB_POOL)
        out += mod("What AI says about the brand", "Brand Radar: AI responses",
                   answers_tabs(c, "p3low", {pl: [(cd, lb, g, None) for cd, lb, g in lowdata_answers(c, 0, pl)] for pl in ("chatgpt", "aio")},
                                "Every stored answer where the brand is the subject, one per prompt, grouped by the key question (Q1–Q6) it answers, else Other. The brand is highlighted. Too few answers to measure consistency, but this is what AI says."), "All", SUB_POOL)
        out += mod("What changed in 6 months", "Brand Radar: AI responses", nir(c, "P3", "Fact drift", "No consistency data for this brand."), "All", SUB_POOL)
        return out + tips_box(c, "P3")
    out += grid("", [drift_module(c)])
    # key questions table, per platform
    qrows = []
    for q, kind, lab in sc.QS:
        for p in b["p3"]["platforms"]:
            cell = cells.get(f"{p}|{q}")
            if not cell:
                continue
            ag = cell.get("agree")
            dr = xu.drift_row_cells(c, p, q)
            qrows.append([lab, pbd(PLAT[p]), dr[0] if dr else '<span class="r-m">not in this run</span>',
                          e(" · ".join(cell.get("consensus") or [])) or "—",
                          "—" if ag is None else f"{ag * 100:.0f}%", f'{cell["n"]} / {cell["total"]}',
                          dr[1] if dr else '<span class="r-m">—</span>'])
    out += grid("", [mod("Key questions: 6 months ago vs now (consensus answers)", "Brand Radar: AI responses",
                         table(["Question", "Platform", "6 months ago", "Now (consensus)", "Agreement now", "Answers stating / read", "Drifted?"], qrows) +
                         '<div class="r-m mt">Score = average agreement across the questions with enough answers. Per platform. "6 months ago" and "Drifted?" need the older-period answers, which this run did not store.</div>', "All", SUB_POOL)])
    rd = p3_readings(c, 0)
    per = {}
    for pl in ("chatgpt", "aio"):
        gl = []
        for n_, (q, kind, lab) in enumerate(sc.QS, 1):
            pr = [(a, t) for a, t in (rd.get((pl, q)) or []) if t]
            gl.append((f"Q{n_}", lab, dedupe_answers([a for a, _ in pr]), None))
        per[pl] = gl
    out += grid("", [mod("Key questions: the answers behind them", "Brand Radar: AI responses",
                         answers_tabs(c, "p3ans", per, "The sampled answers that state something for each key question, per platform (one per prompt). The brand is highlighted."), "All", SUB_POOL)])
    ag = hbars(c, [(s, agreement_pct(s)) for s in c.sites], lambda v: f"{v:.0f}%", maxv=100)
    cov = table(["Question", "Platform", "Coverage", "Agreement"], [[lab, pbd(PLAT[p]), f'{cells[f"{p}|{q}"]["n"] / cells[f"{p}|{q}"]["total"] * 100:.0f}%' if cells[f"{p}|{q}"]["total"] else "—",
                                                                       "—" if cells[f"{p}|{q}"].get("agree") is None else f'{cells[f"{p}|{q}"]["agree"] * 100:.0f}%']
                                                                      for q, k, lab in sc.QS for p in b["p3"]["platforms"] if f"{p}|{q}" in cells])
    got = [(k, v) for k, v in cells.items() if v.get("agree") is not None]
    low = min(got, key=lambda t: t[1]["agree"]) if got else None
    dd = xu.drift(c)
    nd = "n/a" if not dd else str(sum(1 for pl in dd["platforms"].values() for qd in (pl.get("questions") or {}).values() if qd.get("changed")))
    summ = kpi([(f'{(agreement_pct(b) or 0):.0f}%', "avg agreement"), (nd, "facts drifted" + ("" if dd else " (no older data)")),
                (Q_SHORT[low[0].split("|")[1]] if low else "—", "lowest agreement")])
    out += grid("g3", [mod("Average agreement by brand", "Brand Radar: AI responses", ag, "All", SUB_POOL),
                       mod("Coverage per question", "Brand Radar: AI responses", cov, "All", SUB_POOL),
                       mod("Summary", "", summ, "All")])
    return out + tips_box(c, "P3")


def bs_page(c: Ctx):
    b = c.brand
    out = head(c, "P4")
    tl = c.timelines()
    svg = lines(c, {i: [v for _, v in t] for i, t in tl.items()}, [m for m, _ in tl[0]]) if tl.get(0) else None
    if svg:
        trend = f'<div class="r-ch">{svg}<div class="r-m">Monthly branded-search volume, each brand indexed to its own 12-month average (100)</div></div>'
    else:
        trend = nir(c, "P4", "12-month trend, you vs competitors", "The stored search-demand timeline response is not available for this snapshot.")
    p4 = b.get("p4") or {}
    tot = sum(((s.get("p4") or {}).get("volume") or 0) for s in c.sites)
    key = kpi([(num(p4.get("volume")), "searches / mo (current)"), (pct(p4.get("trend"), 0, True), "vs a year ago"),
               (pct((p4.get("volume") or 0) / tot) if tot else "—", "of branded demand compared")])
    gr = table(["Brand", "Current monthly search volume", "Trend vs a year ago (timeline)", "Share of branded demand"],
               [[c.site_html(s), num((s.get("p4") or {}).get("volume")), pct((s.get("p4") or {}).get("trend"), 0, True),
                 pct(((s.get("p4") or {}).get("volume") or 0) / tot) if tot else "—"] for s in c.sites], me=0) + '<div class="r-m mt">Volume = current monthly search volume of the brand-name keywords (same as the keyword export). Share is of the sites compared. Trend (from the monthly timeline) = last 3 complete months vs the same months a year earlier (capped at ±50%).</div>'
    kw = xu.keywords_block(c) or nir(c, "P4", "Top 5 branded keywords", "Brand Radar search_demand_results (keyword list) was not fetched in the scoring run.")
    out += grid("g21", [mod("12-month trend, you vs competitors (indexed)", "Brand Radar: Search demand", trend, "n/a"),
                        mod("Key numbers", "Brand Radar: Search demand", key, "n/a")])
    out += grid("g2", [mod("Growth and share by brand", "Brand Radar: Search demand", gr, "n/a"),
                       mod("Top 5 branded keywords", "Brand Radar: Search demand results", kw, "n/a")])
    return out + tips_box(c, "P4")


def tech_page(c: Ctx):
    b = c.brand
    out = head(c, "P5")
    p5 = b.get("p5") or {}
    h = c.health() or {}
    if p5.get("score") is None:
        out += mod("Health and AI Discoverability", "Site Audit: Health score", na_block(p5.get("note") or "Technical readiness not available for this run."), "n/a")
        out += mod("Top 5 issues hurting AI discoverability", "Site Audit: Issues", nir(c, "P5", "Top 5 issues", "Site Audit issues were not fetched (and no finished crawl)."), "n/a")
        return out + tips_box(c, "P5")
    prev = h.get("previous_crawl")
    chg = "no previous crawl to compare" if not prev else "vs previous crawl"
    if p5.get("partial"):
        out += f'<div class="r-note"><b>Partial crawl.</b> {e(p5.get("caveat") or "The Site Audit crawl was stopped before it finished; scores and issues use the pages collected.")}</div>'
    out += grid("g3", [mod("Health score", "Site Audit: Health score", f'<div class="r-gc">{gauge(p5.get("health"), "Health")}<div class="r-m">{chg}</div></div>', "n/a"),
                       mod("AI Discoverability", "Site Audit: Health score", f'<div class="r-gc">{gauge(p5.get("ai"), "AI Discoverability")}<div class="r-m">{chg}</div></div>' if p5.get("ai") is not None else na_block("No AI Discoverability score."), "n/a"),
                       mod("Crawl", "Site Audit: Crawls", kpi([((p5.get("date") or "")[:10], "crawl date"), (e(h.get("status") or "—"), "status"), (f'{p5["score"]:.0f}', "combined score")]) +
                           '<div class="r-m mt">Combined = average of the two scores (50% / 50%).' + ("" if xu.crawl_kpis(c) else " Pages crawled and error counts are not in this run.") + "</div>" + (xu.crawl_kpis(c) or ""), "n/a")])
    out += grid("", [mod("Top 5 issues hurting AI discoverability", "Site Audit: Issues",
                         xu.issues_block(c) or nir(c, "P5", "Top 5 AI-discoverability issues (severity, pages, fix, example pages)", "Site Audit get_project_issues / export_many were not called in the scoring run."), "n/a")])
    return out + tips_box(c, "P5")


CH_COL = {"direct": "#334155", "referral": "#64748b", "search": "#94a3b8", "search/paid": "#cbd5e1", "paid": "#e2e8f0",
          "social": "#a5b4fc", "social/paid": "#c7d2fe", "email": "#d4d4d8", "llm": BLUE}


def ai_page(c: Ctx):
    b = c.brand
    out = head(c, "P6")
    out += '<div class="r-m" style="margin-bottom:8px">AI & direct visits: this pillar counts visits from <b>all AI assistants</b> plus direct visits (much AI traffic arrives without a referrer). Direct also includes bookmarks and typed visits.</div>'
    rows = []
    for s in c.sites:
        t = c.traffic(s)
        p6 = s.get("p6") or {}
        if not t:
            rows.append([c.site_html(s), "—", "—", "—", "—"])
            continue
        ch = (t["ai"] - t["ai_prev"]) / t["ai_prev"] if t.get("ai_prev") else None
        rows.append([c.site_html(s), num(t["ai"]), num(t["ai_prev"]) if t.get("ai_prev") is not None else "—", pct(ch, 0, True), num(t["direct"])])
    now = table(["Brand", "AI visits (12 mo)", "Previous 12 mo", "Change", "Direct visits (12 mo)"], rows, me=0) + '<div class="r-m mt">Period: ' + e(" to ".join(x or "?" for x in (c.traffic(b) or {}).get("period", ("", "")))) + ". Competitor rows are Ahrefs panel estimates.</div>"
    six = xu.six_vs_six(c)
    if six:
        now = six
    else:
        c.gap("P6", "AI visits: now vs 6 months ago", "History too short for the 3-month vs 3-months-6-months-earlier comparison; the module shows 12 months vs the previous 12 instead")
    lv, ls = leader(c, lambda s: (s.get("p6") or {}).get("ai_share"))
    p6 = b.get("p6") or {}
    key = kpi([(compact(p6.get("monthly_ai_direct")), "AI + direct visits / mo"), (pct(p6.get("ai_share"), 2), "AI share of visits"),
               (pct(lv, 2), f'leader share{(" · " + e(ls["name"])) if ls else ""}')])
    out += grid("g2", [mod("Last 3 full months vs same 3 months 6 months earlier" if six else "AI visits: now vs previous 12 months", "Traffic Explorer", now, "n/a"), mod("Key numbers", "Traffic Explorer", key, "n/a")])
    # stacked: share of AI+direct
    srows = []
    for s in c.sites:
        t = c.traffic(s)
        if not t:
            continue
        tot = sum(r["est_visits"] for r in t["rows"]) or 1
        srows.append((s, [t["direct"] / tot * 100, t["ai"] / tot * 100, max(0, 100 - (t["direct"] + t["ai"]) / tot * 100)]))
    chart = stack(c, srows, ["#334155", BLUE, "#d4d4d8"], ["Direct", "AI assistants", "All other channels"]) if srows else nir(c, "P6", "Traffic mix", "No stored traffic responses.")
    ref = xu.referrer_block(c) or nir(c, "P6", "Top AI referrer per site (stacked bar)", "Traffic Explorer breakdown by source (filters.channel = llm) was not fetched; only the channel totals are stored.")
    trend = xu.share_series(c) or nir(c, "P6", "AI share of total traffic, 12 months (indexed)", "Traffic Explorer traffic_summary monthly series was not fetched.")
    out += grid("g2", [mod("Traffic mix: direct, AI and other (12 months)", "Traffic Explorer", chart, "n/a"), mod("Top AI referrer per site", "Traffic Explorer", ref, "n/a")])
    out += grid("", [mod("AI share of total traffic, 12 months (indexed)", "Traffic Explorer", trend, "n/a")])
    # per-site tabs
    panes = []
    for s in c.sites:
        t = c.traffic(s)
        if not t:
            panes.append((("You · " if s["idx"] == 0 else "") + c.site_html(s), '<div class="r-na">No stored traffic data for this site.</div>', s["color"]))
            continue
        trs = [[e(r["label"]), num(r["est_visits"]), pct(r["share"], 1), num(r.get("compare_est_visits"))] for r in t["rows"]]
        body = table(["Channel", "Visits (12 mo)", "Share", "Previous 12 mo"], trs, me=None) + '<div style="margin-top:10px"><b>Top pages by AI visits</b></div>' + (xu.landing_block(c, s) or nir(
            c, "P6", f"Top pages by AI visits — {s['name']}", "Traffic Explorer landing_pages (filters.channel = llm) was not fetched per site; only channel totals are stored."))
        panes.append((("You · " if s["idx"] == 0 else "") + c.site_html(s), body, s["color"]))
    out += grid("", [mod("Per-site detail — one tab per site", "Traffic Explorer", tabs("pt", panes), "n/a")])
    return out + tips_box(c, "P6")


P7_COLS = (("web", "Web pages", "#334155"), ("reddit", "Reddit threads", "#FF8B00"), ("youtube", "YouTube videos", "#C0392B"))


def p7_counts(s):
    """Counts shown for P7 (adjusted when sample-judged, else raw)."""
    p = s.get("p7") or {}
    src = p.get("counts") if p.get("sample_precision") else p.get("raw_counts")
    return {k: (src or {}).get(k) or 0 for k, _, _ in P7_COLS}


def p7bars(c: Ctx):
    """P7 stacked RAW-count bars (web | Reddit | YouTube), one shared scale across brands; counts only, no %."""
    from applications._ai_search_score_render import RB_CSS
    data = [(s, p7_counts(s)) for s in c.sites]
    mx = max([sum(d.values()) for _, d in data] or [0]) or 1
    h = '<div class="r-rb">'
    for s, d in data:
        n = sum(d.values())
        lab = c.site_html(s)
        if not n:
            h += f'<div class="r-rbr"><div class="rbh"><span>{lab}</span><span class="r-m">no mentions</span></div></div>'
            continue
        segs = "".join(f'<i style="width:{d[k] / mx * 100:.3f}%;background:{col}" title="{t} {d[k]:,}"></i>' for k, t, col in P7_COLS if d[k])
        h += (f'<div class="r-rbr"><div class="rbh"><span>{lab}</span><b>{compact(n)} mentions</b></div><div class="rbb">{segs}</div>'
              f'<div class="rbl">' + " · ".join(f'<span style="--c:{col}">{d[k]:,} {t.lower().replace("web pages", "web pages")}</span>' for k, t, col in P7_COLS) + '</div></div>')
    h += '<div class="r-leg">' + "".join(f'<span style="--c:{col}">{t}</span>' for _, t, col in P7_COLS) + '</div>'
    h += '<div class="r-m">Raw mention counts (sample-adjusted); bar length = number of mentions, same scale for every brand.</div></div>'
    return RB_CSS + h


def web_page(c: Ctx):
    b = c.brand
    out = head(c, "P7")
    if b["pillars"]["P7"] is None:
        out += '<div class="r-m" style="margin-bottom:8px"><span class="r-flag">low data on the main report: this page shows the figures we have</span></div>'
    rows = []
    srows = []
    any_adj = False
    for s in c.sites:
        p7s = s.get("p7") or {}
        cn = p7s.get("raw_counts") or {}
        adj = p7s.get("counts") or {}
        sp_ = p7s.get("sample_precision") or {}

        def cell(k, cn=cn, adj=adj, sp_=sp_):
            nonlocal any_adj
            raw, a, info = cn.get(k), adj.get(k), sp_.get(k)
            if not info:
                return compact(raw)
            any_adj = True
            pr = info.get("precision")
            if pr is None:
                return f'{compact(raw)} <span class="r-m">(no sample: not adjusted)</span>' if raw else compact(raw)
            return (f'{compact(raw)} &rarr; <b>{compact(a)}</b><div class="r-m">{info.get("yes")} of {info.get("judged")} sampled judged real</div>')
        rows.append([c.site_html(s), cell("web"), cell("reddit"), cell("youtube"),
                     ", ".join(p7s.get("sources_used") or []) or "—"])
    sp = p7bars(c) if any(sum(p7_counts(s).values()) for s in c.sites) else na_block()
    note = ('Full Brand Radar index counts of pages containing each brand name (raw) &rarr; adjusted count, which is the raw count multiplied by the share of a sample '
            '(up to 100 items per source) that an AI model judged to be really this brand. Common-word names match many unrelated pages, so the adjusted count is the one scored. '
            'The sample size is the denominator shown under each count; the judged items are listed in the raw data below.') if any_adj else \
        "Full Brand Radar index counts of pages naming each brand."
    nm = table(["Brand", "Web pages", "Reddit threads", "YouTube videos", "Counted in score"], rows, me=0) + f'<div class="r-m mt">{note}</div>'
    men = xu.mentions_block(c) or nir(c, "P7", "Mentioned, but not you: top domains", "Brand Radar web/Reddit/YouTube results for the competitors (with 'not you' subtraction) were not fetched; only 1 sample row per source is stored.")
    mt = xu.types_block(c) or nir(c, "P7", "By content type", "Page-type classification of mentioned pages was not run.")
    out += grid("g2", [mod("Web / Reddit / YouTube split", "Brand Radar: Web pages", sp, "n/a"), mod("Mentions: you vs competitors", "Brand Radar: Reddit", nm, "n/a")])
    out += grid("g21", [mod("Mentioned, but not you: top domains", "Brand Radar: Web pages results", men, "n/a"), mod("By content type", "Brand Radar: Web pages results", mt, "n/a")])
    return out + tips_box(c, "P7")


PAGES = {"P1": sov_page, "P2": rec_page, "P3": con_page, "P4": bs_page, "P5": tech_page, "P6": ai_page, "P7": web_page}
