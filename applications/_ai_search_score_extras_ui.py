"""AI Search Score — report modules that read enrichment data (ass_snapshot_extras). HTML builders; no Ahrefs calls.
Each builder returns None when its module was not enriched, so the caller keeps the 'Not in this run' placeholder."""
from __future__ import annotations

from applications import _ai_search_score_scoring as sc
from applications._ai_search_score_render import cnt, hbars, kpi, kv, lines, nir, stack, table, tabs, pbd
from applications._ai_search_score_report import BLUE, Ctx, MEN, NEG, PLAT, POS, Q_SHORT, compact, e, num, pct

Q3 = ("q1_what_it_does", "q2_products", "q6_pricing")
M = lambda t: f'<span class="r-m">{t}</span>'  # noqa: E731


def err(c: Ctx, module):
    r = (c.extras.get("_run") or {}).get("errors") or {}
    return r.get(module)


# ---- P1 -----------------------------------------------------------------------
def _topic_table(c: Ctx, d, get, weak_names):
    rows = []
    for t in d["topics"]:
        x = get(t)
        if not x["total"]:
            continue
        cells = []
        for s in c.sites:
            v = x["shares"].get(str(s["idx"]), 0)
            n = x["by_site"].get(str(s["idx"]), 0)
            a = min(0.85, 0.08 + v * 1.4)
            cells.append(f'<td class="h" style="background:rgba(58,87,252,{a:.2f});{"color:#fff" if a > 0.5 else ""}">{v * 100:.0f}% <span style="opacity:.7;font-size:11px">({n})</span></td>')
        weak = t["name"] in weak_names
        rows.append(f'<tr{" class=me" if weak else ""}><td>{e(t["name"])}{" " + M("thin") if x["thin"] else ""}{" <span class=r-flag>weak</span>" if weak else ""}</td>'
                    f'<td class="c">{x["total"]:,}</td>{"".join(cells)}</tr>')
    head = "".join(f'<th>{c.site_html(s)}</th>' for s in c.sites)
    return ('<div class="r-tw"><table class="r-t heat"><thead><tr><th>Topic</th><th>Answers</th>' + head + "</tr></thead><tbody>" + "".join(rows) +
            "</tbody></table></div>")


def topics_block(c: Ctx):
    d = c.extra("p1_topics")
    if not d:
        return None
    if not d.get("topics"):
        return M(e(d.get("note") or "No topics could be built for this set."))
    if not d.get("pool_based"):
        return M("Topic table is from an older run (full Brand Radar index); re-enrich this snapshot to rebuild it from the stored answers.")
    wp = d.get("weak_by_platform") or {}
    items = [("All", _topic_table(c, d, lambda t: t, set(d.get("weak") or [])), None)]
    for p in ("chatgpt", "aio"):
        items.append((PLAT[p], _topic_table(c, d, lambda t, p=p: t["plat"][p], set(wp.get(p) or [])), None))
    from applications._ai_search_score_report import SUB_POOL
    note = M(f'{e(SUB_POOL)}. Each cell: the brand\'s share of the answers in the topic that name a brand as their subject, and in brackets how many answers that is. '
             f'Topics are derived from the stored answers and grouped by an LLM; the same assignment is used for the Topic column in the raw data. '
             f'Under {d.get("thin_min", 10)} answers in a topic = thin. "weak" = your share is under half of the leader\'s.')
    return tabs("p1topic", items) + note


def weak_block(c: Ctx):
    d = c.extra("p1_topics")
    if not d:
        return None
    rows = []
    for t in d.get("topics", []):
        if t["name"] in (d.get("weak") or []):
            sh = t["shares"]
            lead_i = max(sh, key=sh.get)
            rows.append([e(t["name"]), f'{sh["0"] * 100:.0f}%', f'{e(c.sites[int(lead_i)]["name"])} {sh[lead_i] * 100:.0f}%', f'{t["total"]:,}'])
    if not rows:
        return M("No weak topics: your share is at least half of the leader's in every topic with enough answers.")
    return table(["Topic", "Your share", "Leader", "Answers"], rows)


def domains_block(c: Ctx):
    d = c.extra("p1_cited_domains")
    if not d:
        return None
    bt = d.get("by_topic") or {}
    if not bt:
        w = c.extra("p1_topics")
        return M("No weak topics, so no domains to target." if w and not w.get("weak") else "Cited-domain data not available.")
    out = ""
    for t, rows in bt.items():
        out += f'<div class="r-m" style="margin:6px 0 2px"><b>{e(t)}</b></div>' + table(
            ["Domain", "Answers citing it", "Pages", "DR"], [[e(r["domain"]), num(r["responses"]), num(r["pages"]), num(r["dr"])] for r in rows])
    return out + M("Third-party domains most cited in answers to the topic's most-searched stored questions (your and competitors' own domains left out). Both platforms combined; the Google AI Overviews source is Ahrefs' AI Overviews tracker.")


# ---- P2 -----------------------------------------------------------------------
def sentiment_block(c: Ctx):
    d = c.extra("p2_sentiment")
    if not d:
        return None
    rows = []
    for s in c.sites:
        tot = {k: sum(((d.get(p) or {}).get(str(s["idx"])) or {}).get(k) or 0 for p in d) for k in ("mentioned", "positive", "negative", "neutral")}
        m = tot["mentioned"]
        if not m:
            rows.append((s, None))
            continue
        rows.append((s, [tot["positive"] / m * 100, tot["neutral"] / m * 100, tot["negative"] / m * 100, m]))
    body = ""
    ok = [(s, v) for s, v in rows if v]
    if ok:
        body = stack(c, [(s, v[:3]) for s, v in ok], [POS, MEN, NEG], ["Positive", "Neutral", "Negative"])
    tb = table(["Brand", "Mentioned", "Positive", "Neutral", "Negative"],
               [[c.site_html(s), "—" if v is None else num(v[3]), "—" if v is None else f"{v[0]:.0f}%", "—" if v is None else f"{v[1]:.0f}%", "—" if v is None else f"{v[2]:.0f}%"] for s, v in rows], me=0)
    return body + tb + M("Ahrefs sentiment of AI answers that name each brand, ChatGPT + AI Overviews summed (full index). One answer can count as both positive and negative, so shares can add to more than 100%.")


def recfor_block(c: Ctx):
    d = c.extra("p2_recfor")
    if not d:
        return None
    cols = ""
    for s in c.sites:
        x = d.get(str(s["idx"])) or {}
        top = x.get("top") or []
        li = "".join(f'<li>{e(t["label"])} <span class="r-m">{t["n"]}</span></li>' for t in top) or f'<li class="r-m">{e(x.get("note") or "not enough recommended answers to say")}</li>'
        cols += f'<div style="border:1px solid var(--line);border-radius:8px;padding:8px"><div>{c.site_html(s)}</div><ol style="margin:6px 0 0 16px;padding:0;font-size:12.5px">{li}</ol></div>'
    return (f'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:8px">{cols}</div>'
            + M("Read by an LLM from the answers labelled Recommended (up to 40 per brand); the number is how many answers say it."))


def page_cols(c: Ctx, url):
    d = c.extra("p2_pages")
    if not d:
        return None, None
    x = (d.get("pages") or {}).get(url) or {}
    return x.get("type"), x.get("topic")


# ---- P3 drift -----------------------------------------------------------------
def drift(c: Ctx):
    return c.extra("p3_drift")


def drift_cell(c: Ctx, plat, q):
    """-> (html for '6 mo ago → now' cell, state) ; state in ok/changed/na"""
    d = drift(c)
    cell = (c.brand.get("p3") or {}).get("cells", {}).get(f"{plat}|{q}")
    now = " · ".join(cell["consensus"][:2]) if cell and cell.get("consensus") else None
    pl = ((d or {}).get("platforms") or {}).get(plat) or {}
    qd = (pl.get("questions") or {}).get(q)
    if not d:
        return None, "none"
    if pl.get("status") != "ok" or not qd:
        return f'{M("6 mo ago: not enough data")}<br>now: {e(now) if now else M("not stated")}', "na"
    if qd["status"] == "not_stated":
        return M("not stated"), "na"
    if qd["status"] == "low_data":
        return f'{M("low data")}<br>now: {e(now) if now else M("not stated")}', "na"
    if qd["changed"]:
        return f'{e(" · ".join(qd["old"][:2]))} <b>→</b> {e(" · ".join(qd["now"][:2]))}', "changed"
    return f'{M("no change")}<br>{e(" · ".join(qd["now"][:2]))}', "ok"


def drift_module_body(c: Ctx):
    d = drift(c)
    if not d:
        return None
    pls = d.get("platforms") or {}
    any_ok = any(p.get("status") == "ok" for p in pls.values())
    rows, changed_rows = [], []
    for q in Q3:
        cells, ch = [], False
        for p in sc.PLATFORMS:
            h, st = drift_cell(c, p, q)
            cells.append(h)
            ch = ch or st == "changed"
        r = [Q_SHORT[q], cells[0], cells[1]]
        rows.append(r)
        if ch:
            changed_rows.append(r)
    head = ["Question", "ChatGPT (6 mo → now)", "AI Overviews (6 mo → now)"]
    if not any_ok:
        reasons = " ".join(f'{PLAT[p]}: {e(v.get("reason") or "")}.' for p, v in pls.items())
        return (f'<div class="r-na"><b>Not enough data to compare.</b> {reasons}</div>' + table(head, rows) +
                M("The drift check only compares questions asked in both periods (semantic similarity of the questions), and needs 15 answers about the brand in each period. Today's consensus answers are shown."))
    out = ""
    if changed_rows:
        out += "<b>Facts that changed</b>" + table(head, changed_rows)
    else:
        out += '<div class="r-info" style="margin:0 0 8px"><b>No fact drift</b> — the consensus answers have the same meaning as 6 months ago.</div>'
    out += table(head, rows)
    out += M(f'Answers from {e(d.get("old_date"))} vs now, for the same questions only (matched by question similarity). A meaning-change judge decides; similar wording is not drift. '
             'Platforms with too little older data show "not enough data".')
    return out


def drift_row_cells(c: Ctx, plat, q):
    """for the key-questions table: ('6 months ago', 'Drifted?') html, or None when not enriched"""
    d = drift(c)
    if not d:
        return None
    pl = (d.get("platforms") or {}).get(plat) or {}
    if q not in Q3:
        return M("not tracked"), M("—")
    if pl.get("status") != "ok":
        return M("not enough data"), M("—")
    qd = (pl.get("questions") or {}).get(q) or {}
    if qd.get("status") != "ok":
        return M("low data" if qd.get("status") == "low_data" else "not stated"), M("—")
    return e(" · ".join(qd["old"][:2])) or "—", ("<b>Yes</b>" if qd["changed"] else "No")


def pool_old(c: Ctx, plat):
    d = drift(c)
    if not d:
        return None
    pl = (d.get("platforms") or {}).get(plat) or {}
    return pl.get("older_n")


# ---- P4 -----------------------------------------------------------------------
def keywords_block(c: Ctx):
    d = c.extra("p4_keywords")
    if not d:
        return None
    ks = d.get("keywords") or []
    if not ks:
        return M("No branded keywords returned for this name and country.")
    rows = [[e(k["keyword"]), num(k["volume"]), num(k.get("difficulty"))] for k in ks]
    return table(["Keyword", "Searches / mo", "KD"], rows) + M(f'{e(d.get("country", "").upper())}{" · " + e(d["worldwide_note"]) if d.get("worldwide_note") else ""}{" · " + e(d["ambiguous_note"]) if d.get("ambiguous_note") else ""}')


# ---- P5 -----------------------------------------------------------------------
LVC = {"Critical": "#C0392B", "Warning": "#B7791F", "Notice": "#5B6B7F", "Info": "#9A9A9A"}


def issues_block(c: Ctx):
    d = c.extra("p5_issues")
    if not d:
        return None
    if not d.get("issues"):
        return M(e(d.get("note") or "No AI-discoverability issues found in the crawl."))
    rows = []
    for x in d["issues"]:
        ex = "<br>".join(f'<span class="mono">{e((u or "")[:70])}</span>' for u in x["examples"]) or M("—")
        rows.append([f'<b>{e(x["name"])}</b>', f'<span style="color:{LVC.get(x["level"], "#555")};font-weight:700">{e(x["level"])}</span>', num(x["count"]), e(x["fix"]), ex])
    return table(["Issue", "Severity", "Pages", "How to fix", "Example pages"], rows) + M(
        f'Top 5 of {d.get("n_ai_issues")} AI-discoverability issues, Critical first, then by pages affected. Fix text shortened by an LLM from the Site Audit guidance.')


def crawl_kpis(c: Ctx):
    d = c.extra("p5_issues")
    if not d or d.get("crawled") is None:
        return None
    er = d.get("errors") or {}
    return kpi([(num(d["crawled"]), "pages crawled"), (num(er.get("critical")), "critical issues"), (num(er.get("warning")), "warnings"),
                (num(d.get("broken")), "broken pages")])


# ---- P6 -----------------------------------------------------------------------
def traffic_x(c: Ctx):
    return c.extra("p6_traffic")


def six_vs_six(c: Ctx):
    """Last 3 full months vs the same 3 months 6 months earlier (AI + Direct). Name kept for callers."""
    d = traffic_x(c)
    if not d:
        return None
    rows, have, lab = [], False, ""
    for s in c.sites:
        x = (d.get(str(s["idx"])) or {}).get("g3")
        if not x:
            rows.append([c.site_html(s), "—", "—", "—", "—"])
            continue
        have = True
        lab = f'{x["last"][0]} to {x["last"][-1]} vs {x["prev"][0]} to {x["prev"][-1]}'
        a, p = x["ai_last"] + x["direct_last"], x["ai_prev"] + x["direct_prev"]
        ch = (a - p) / p if p else None
        rows.append([c.site_html(s), num(a), num(p), pct(ch, 0, True) if ch is not None else "—", num(x["ai_last"])])
    return table(["Brand", "AI + direct visits (last 3 mo)", "Same 3 mo, 6 months earlier", "Change", "of which AI (last 3 mo)"], rows, me=0) + M(
        f'Last 3 full months vs same 3 months 6 months earlier ({lab or "history too short"}), AI (LLM) + Direct, from the monthly Site Explorer series. "—" when the history is too short. Panel estimates.')


def referrer_block(c: Ctx):
    d = traffic_x(c)
    if not d:
        return None
    pal = ["#3A57FC", "#6A3D9A", "#17BECF", "#D81B8A", "#9A9A9A"]
    rows, names = [], []
    for s in c.sites:
        x = d.get(str(s["idx"])) or {}
        tr = x.get("top_referrers") or []
        tot = sum(r["visits"] or 0 for r in tr) or 0
        if not tot:
            continue
        for r in tr[:4]:
            if r["label"] not in names:
                names.append(r["label"])
    names = names[:4]
    for s in c.sites:
        x = d.get(str(s["idx"])) or {}
        tr = x.get("top_referrers") or []
        tot = sum(r["visits"] or 0 for r in tr)
        if not tot:
            continue
        vals = [sum(r["visits"] for r in tr if r["label"] == n) / tot * 100 for n in names]
        rows.append((s, vals + [max(0, 100 - sum(vals))]))
    if not rows:
        return M("No AI-referrer visits found for any of the sites (no AI-channel estimates).")
    top = [f'{s["name"]}: {((d.get(str(s["idx"])) or {}).get("top_referrers") or [{"label": "—"}])[0]["label"]}' for s in c.sites if (d.get(str(s["idx"])) or {}).get("top_referrers")]
    return stack(c, rows, pal[:len(names)] + ["#d4d4d8"], names + ["Other"]) + M("Share of each site's AI-assistant visits by referrer. Top referrer: " + e("; ".join(top)))


def share_series(c: Ctx):
    d = traffic_x(c)
    if not d:
        return None
    series, months = {}, None
    for s in c.sites:
        sr = (d.get(str(s["idx"])) or {}).get("series")
        if not sr or len(sr) < 3:
            continue
        series[s["idx"]] = sr
    if 0 not in series:
        return M("The monthly series is not available for your site (no Traffic Analytics estimates).")
    months = [m["month"] for m in series[0]]
    data = {}
    for i, sr in series.items():
        mp = {m["month"]: (m["ai"] / m["total"] * 100 if m["total"] else None) for m in sr}
        data[i] = [mp.get(m) for m in months]
    svg = lines(c, data, months)
    if not svg:
        return M("AI share is zero in every month for these sites.")
    return f'<div class="r-ch">{svg}<div class="r-m">AI share of total visits per month, each brand indexed to its own average (100). Months from the stored Site Explorer series.</div></div>'


def landing_block(c: Ctx, s):
    d = traffic_x(c)
    if not d:
        return None
    x = d.get(str(s["idx"])) or {}
    rows = x.get("landing")
    if rows is None:
        return M("Landing-page estimates could not be fetched for this site.")
    if not rows:
        return M("No AI-assistant visits to any landing page (low data).")
    tot = x.get("landing_total") or sum(r["visits"] or 0 for r in rows)
    return table(["Page", "AI visits", "Share of AI visits"], [[f'<span class="mono">{e((r["label"] or "")[:90])}</span>', num(r["visits"]), pct((r["visits"] or 0) / tot if tot else None, 0)] for r in rows[:10]]) + M("Estimates from Ahrefs' traffic panel (Traffic Analytics), AI-assistant visits only.")


# ---- P7 -----------------------------------------------------------------------
def mentions_block(c: Ctx):
    d = c.extra("p7_mentions")
    if not d or not d.get("web"):
        return None
    w = d["web"]
    out = ""
    if w["domains"]:
        out += "<b>Web</b>" + table(["Domain", "Pages", "Example"], [[e(x["domain"]), num(x["pages"]), f'<span class="mono">{e(x["example"][:60])}</span>'] for x in w["domains"][:8]])
    rd = (d.get("reddit") or {}).get("subreddits") or []
    if rd:
        out += '<div style="margin-top:8px"><b>Reddit</b></div>' + table(["Subreddit", "Threads"], [[e(x["name"]), num(x["threads"])] for x in rd[:5]])
    yt = (d.get("youtube") or {}).get("channels") or []
    if yt:
        out += '<div style="margin-top:8px"><b>YouTube</b></div>' + table(["Channel", "Videos"], [[e(x["name"]), num(x["videos"])] for x in yt[:5]])
    return (out or M("Nothing found.")) + M(f'Pages naming at least one competitor but not you (web: top {w["n_pages"]} by relevance; "not you" = the page text does not name your brand or domain). Counts are of the sampled rows, not the full index.')


def types_block(c: Ctx):
    d = c.extra("p7_mentions")
    if not d or not d.get("types"):
        return None
    ty = d["types"]
    tot = sum(ty.values()) or 1
    return table(["Content type", "Pages", "Share"], [[e(k), num(v), pct(v / tot, 0)] for k, v in ty.items()]) + M(e(d.get("types_note", "")))
