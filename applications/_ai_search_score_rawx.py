"""Raw-data companions for the AI Search Score report/exports (15 Dec 2026, owner decision: always show the raw data).

Everything here reads STORED data only (ass_answers, ass_api_calls, ass_snapshot_extras): 0 Ahrefs calls.
`extend(c, T)` is called by report.raw_tables() and adds/extends tabs; it never touches the P7 tabs.
Excluded by rule: consent values, submitter free-text/context answers, attachment links.
"""
from __future__ import annotations

import collections
import datetime as _dt

from src.db import db_session

from applications import _ai_search_score_scoring as sc

PLAT = {"chatgpt": "ChatGPT", "aio": "AI Overviews"}
NSTAG = sc.NSTAG

# Where raw records were never stored (shown in the ZIP README and in the app notes)
GAPS = [
    ("P1 Share of voice", "Only full-index mention COUNTS are stored. Individual mentions beyond the stored pool of up to 200 answers per brand and platform were never fetched.",
     "Fetch more ai_responses_results pages (200 rows each, ~1 MB per page): ~25 calls per brand and platform for 5,000 mentions; ~5 MB storage per brand."),
    ("P2 Sentiment", "Ahrefs returns only counts (positive / neutral / negative per brand). Per-answer sentiment was never computed.",
     "Run an LLM over the stored answers: about $0.01-0.03 per report, no Ahrefs calls."),
    ("P2 Recommended-for", "Top 'recommended for' labels are stored as counts, not per answer.", "One LLM pass over stored answers, ~$0.01 per report."),
    ("P3 Drift", "Older-period answers are stored raw, but the LLM reading of each (values, groups, labels) was not persisted; grouping labels per answer are not stored.",
     "Persist the extraction JSON in the drift module: no extra cost on the next run (re-reading now costs ~$0.02 per report)."),
    ("P3 Fact sheets", "Only the top 50 subject answers per brand and platform were read; q2 'Products' fuzzy-merge names are computed at scoring time and not stored per answer.",
     "Raising the cap multiplies the tagging LLM cost (about $0.02 per 50 answers)."),
    ("P5 Site Audit", "Only 3 example URLs for each of the top 5 AI-discoverability issues are stored. The full affected-page lists and per-page data (status, links, titles) were never fetched.",
     "One export_many call per issue (Ahrefs rows ~ pages affected); ~10-50 calls per report to store all issue pages."),
    ("P6 AI referrers / landing pages", "Only the top 10 rows are stored for each.", "One traffic_breakdown call each with limit 100 (same call count as now)."),
    ("P6 Monthly traffic", "Monthly AI / Direct / total visits are stored; other channels per month (organic, social...) are not.", "One extra traffic_summary call per channel and brand."),
    ("P4 Search demand", "Report figure = current monthly volume (Brand Radar search demand results); monthly values and the trend come from Brand Radar timelines (stored per country). Underlying search queries are only stored as the keyword lists in P4.", "None needed."),
    ("P7 Web mentions", "See the P7 sample tables: only the first ~100 web pages, Reddit threads and YouTube videos are stored (not the full index counts).", "Raise the page limits on the P7 calls (1 call per 100 rows)."),
]


def _resp(c, ids):
    cache = getattr(c, "_rawx_resp", None)
    if cache is None:
        cache = c._rawx_resp = {}
    need = [i for i in ids if i not in cache]
    for i in range(0, len(need), 400):
        for r in db_session.query(sc.AssAnswer.id, sc.AssAnswer.response).filter(sc.AssAnswer.id.in_(need[i:i + 400])).all():
            cache[r.id] = r.response or ""
    return cache


def _clean(c, t):
    from applications._ai_search_score_report import clean_answer
    return clean_answer(t or "")


def _sub_snaps(c):
    ids = [x.id for x in db_session.query(sc.AssSnapshot.id).filter_by(submission_id=c.sub.id).all()]
    return ids + [-i for i in ids]


def _calls(c, cap, match=None, first=False):
    """Stored OK calls for this submission (scoring snapshot ids and the enrichment runs' negative ids), newest first."""
    key = ("_rawx_calls", cap)
    cache = c.__dict__.setdefault("_rawx_cc", {})
    if key not in cache:
        cache[key] = (db_session.query(sc.AssApiCall).filter(sc.AssApiCall.snapshot_id.in_(_sub_snaps(c) or [0]), sc.AssApiCall.cap == cap,
                                                              sc.AssApiCall.status == "ok").order_by(sc.AssApiCall.id.desc()).all())
    out = []
    for x in cache[key]:
        try:
            if match is None or match(x.args or {}):
                if first:
                    return x
                out.append(x)
        except Exception:  # noqa: BLE001
            continue
    return None if first else out


def _r(v, d=1):
    return None if v is None else round(v, d)


# ---------------------------------------------------------------- P3
def _p3_rows(c):
    """One row per (stored answer x fact question). Answers = the P3 reading set (top 50 subject answers per brand and platform,
    pool only) plus the brand's custom-prompt answers (shown, not scored)."""
    plat_n = collections.Counter()
    by = collections.defaultdict(list)
    for a in c.answers:
        if a["source"] != "custom" and a["subject"]:
            plat_n[(a["site"], a["platform"])] += 1
            if len(by[(a["site"], a["platform"])]) < sc.P3_CAP:
                by[(a["site"], a["platform"])].append(a)
    cust = [a for a in c.answers if a["source"] == "custom"]
    allr = [(a, False) for v in by.values() for a in v] + [(a, True) for a in cust]
    allr.sort(key=lambda t: (t[0]["site"], t[0]["platform"], t[1], -(t[0]["vol"] or 0), t[0]["id"]))
    resp = _resp(c, [a["id"] for a, _ in allr])
    rows, meta = [], []
    for a, is_cust in allr:
        s = c.sites[a["site"]]
        cell_ok = plat_n[(a["site"], a["platform"])] >= 15
        x = a["x"] or {}
        txt = _clean(c, resp.get(a["id"]))
        for n, (q, kind, ql) in enumerate(sc.QS, 1):
            v = x.get(q)
            vals = [v] if isinstance(v, str) or v is None else (v or [])
            vs = [str(t)[:200] for t in vals if not sc.NS(t)]
            if kind == "single":
                vs = vs[:1]
            tg = (x.get("_tags") or {}).get(q) or {}
            tags = [tg.get(sc._vhash(q, t)) for t in vs]
            tags_ok = [t for t in tags if t and t != NSTAG]
            if is_cust:
                counted, why = "No", "Custom-prompt answer: shown, not scored in P3"
            elif not cell_ok:
                counted, why = "No", "Fewer than 15 subject answers on this platform: not read for P3"
            elif not vs:
                counted, why = "No", "Not stated in this answer"
            elif not tags_ok:
                counted, why = "No", "Value could not be tagged / tag = not stated"
            else:
                counted, why = "Yes", ""
            rows.append([s["name"], PLAT[a["platform"]], f"Q{n} {ql}", " | ".join(t for t in tags if t) , " | ".join(vs), counted, why,
                         "Custom prompt" if is_cust else "Pool (" + str(a["source"]) + ")", a["question"], a["vol"], a["date"], txt])
            meta.append({"id": a["id"]})
    return rows, meta


FS_HEAD = ["Brand", "Platform", "Question", "Assigned tag", "Extracted value (from the answer)", "Counted in consensus", "Why not counted",
           "Source", "Prompt / query", "Search volume", "Answer date", "Answer"]


def _drift_rows(c):
    dr = c.extra("p3_drift")
    if not dr:
        return None
    rows, meta = [], []
    old_date = dr.get("old_date")
    # ---- now side: replicate the module's "now" list (site 0, subject-like, volume desc, first 50 per platform; custom included)
    ids_all = [a for a in c.answers if a["site"] == 0]
    for p in sc.PLATFORMS:
        st = (dr.get("platforms") or {}).get(p, {}).get("status", "")
        now = []
        for a in ids_all:
            x = a["x"] or {}
            if a["platform"] == p and x.get("mentioned") and x.get("is_target") is not False and x.get("subject") is not False:
                now.append(a)
        now.sort(key=lambda a: -(a["vol"] or 0))
        resp = _resp(c, [a["id"] for a in now[:50]])
        for i, a in enumerate(now):
            x = a["x"] or {}
            vals = []
            for q, kind, ql in sc.QS[:6]:
                v = x.get(q)
                vv = [v] if isinstance(v, str) or v is None else (v or [])
                vals.append(" | ".join(str(t)[:200] for t in vv if not sc.NS(t)))
            rows.append(["Now", PLAT[p], st, "Custom prompt" if a["source"] == "custom" else "Pool (" + str(a["source"]) + ")", a["question"], a["vol"], a["date"],
                         "Yes" if i < 50 else "No", *vals, _clean(c, resp.get(a["id"])) if i < 50 else "(beyond the 50-answer sample: see AI responses table)"])
            meta.append({"id": a["id"]} if i < 50 else {})
    # ---- older side: the raw responses stored by the drift module (no new calls)
    calls = _calls(c, "ahrefs_brand_radar.ai_responses_results", lambda a: (a.get("filters") or {}).get("date") == old_date and old_date)
    seen_calls = set()
    byp = collections.defaultdict(list)
    for call in calls:
        if call.args_hash in seen_calls:
            continue
        seen_calls.add(call.args_hash)
        m = ((call.args.get("filters") or {}).get("models") or [""])[0]
        p = "chatgpt" if m == "chatgpt" else "aio"
        for r in (call.response or {}).get("records") or []:
            byp[p].append((m, r))
    for p, recs in byp.items():
        recs.sort(key=lambda t: -float(t[1].get("search_volume") or 0))
        seen, k = set(), 0
        for m, r in recs:
            qk = (r.get("question") or "").strip().lower()
            dup = qk in seen
            seen.add(qk)
            in_s = (not dup) and k < 50
            if in_s:
                k += 1
            st = (dr.get("platforms") or {}).get(p, {}).get("status", "")
            rows.append([f"Older ({old_date})", PLAT[p], st, "Pool (" + m + ")", r.get("question") or "", int(float(r.get("search_volume") or 0)),
                         (r.get("updated_at") or "")[:10], "Yes" if in_s else "No (duplicate question or beyond top 50)", "", "", "", "", "", "",
                         _clean(c, r.get("response"))])
            meta.append({"text": _clean(c, r.get("response"))})
    return rows, meta


DR_HEAD = ["Period", "Platform", "Drift status", "Source", "Prompt / query", "Search volume", "Answer date", "In drift sample (top 50 unique questions)",
           "What it does", "Products", "Best things", "Worst things", "Who it is for", "Pricing", "Answer"]


# ---------------------------------------------------------------- P1
def _topic_rows(c):
    tmap = ((c.extras.get("p1_answer_topics") or {}).get("topics") or {})
    base = [a for a in c.answers if a["source"] != "custom"]
    resp = _resp(c, [a["id"] for a in base])
    kws = [(s["name"], [k.lower() for k in s["keywords"] if k]) for s in c.sites]
    rows, meta = [], []
    for a in sorted(base, key=lambda a: (tmap.get(str(a["id"]), "~"), a["site"], a["platform"], -(a["vol"] or 0))):
        raw = resp.get(a["id"]) or ""
        low = raw.lower()
        named = [n for n, ks in kws if any(k in low for k in ks)]
        rows.append([tmap.get(str(a["id"]), "(not assigned)"), c.sites[a["site"]]["name"], ", ".join(named), PLAT[a["platform"]], a["question"],
                     "Yes" if a["subject"] else "No", a["vol"], a["date"], _clean(c, raw)])
        meta.append({"id": a["id"]})
    return rows, meta


TOP_HEAD = ["Topic", "Pool brand (the answer is in this brand's pool)", "Brands named in the answer (name match, all brands in the set)", "Platform",
            "Prompt / query", "Pool brand is subject", "Search volume", "Answer date", "Answer"]


# ---------------------------------------------------------------- P2 drawbacks
DRAW_HEAD = ["Brand", "Platform", "Label", "Prompt / query", "Search volume", "Answer date", "Negative point(s) named in the answer", "Answer"]


def _drawback_rows(c):
    """One row per P2 subject answer (pool only; custom-prompt answers excluded, like P2) that lists a real negative point (q4_worst_things): the Mixed and Negative answers (plus explicit steer-aways, which may name none)."""
    from applications._ai_search_score_report import real_drawbacks
    sel = [(a, real_drawbacks(a["x"])) for a in c.answers if a["subject"]]
    sel = [(a, d) for a, d in sel if d or a["label"] == "negative"]
    sel.sort(key=lambda t: (t[0]["site"], t[0]["platform"], -(t[0]["vol"] or 0), t[0]["id"]))
    resp = _resp(c, [a["id"] for a, _ in sel])
    rows, meta = [], []
    for a, d in sel:
        rows.append([c.sites[a["site"]]["name"], PLAT[a["platform"]], a["label"] or "", a["question"], a["vol"], a["date"],
                     " | ".join(d), _clean(c, resp.get(a["id"]) or "")])
        meta.append({"id": a["id"]})
    return rows, meta


# ---------------------------------------------------------------- P2 cited pages
def _cited_all(c):
    from applications._ai_search_score_report import _cache_get, _cache_put, _dom
    got = _cache_get(c.snap.id, "cited_all")
    if got is not None:
        return got.get("pages")
    kw2idx = {tuple(s["keywords"]): s["idx"] for s in c.sites}
    own = {s["domain"].lower().removeprefix("www.") for s in c.sites}
    bkw = [k.lower() for k in c.brand["keywords"]]
    seen, pages, n = set(), {}, 0
    for call in _calls(c, "ahrefs_brand_radar.ai_responses_results"):
        a = call.args or {}
        try:
            idx = kw2idx.get(tuple(a["report"]["brands"][0]["keywords"]))
        except Exception:  # noqa: BLE001
            continue
        if not idx or (a.get("filters") or {}).get("date") not in ("latest", None):
            continue
        model = ((a.get("filters") or {}).get("models") or [""])[0]
        plat = "chatgpt" if model == "chatgpt" else "aio"
        n += 1
        for r in (call.response or {}).get("records") or []:
            low = (r.get("response") or "").lower()
            if any(k in low for k in bkw):
                continue
            key = (idx, r.get("question"), plat)
            if key in seen:
                continue
            seen.add(key)
            for sl in r.get("sitelinks") or []:
                u = sl.get("url") or ""
                if not u or not sl.get("cited", True) or _dom(u) in own:
                    continue
                p = pages.setdefault(u, {"url": u, "domain": _dom(u), "title": sl.get("title") or "", "answers": []})
                p["answers"].append([r.get("question"), plat, idx, (r.get("updated_at") or "")[:10], sl.get("position")])
    out = sorted(pages.values(), key=lambda p: -len(p["answers"])) if n else None
    _cache_put(c.snap.id, "cited_all", {"pages": out})
    return out


def _cited_rows(c):
    pages = _cited_all(c)
    if not pages:
        return None
    look = {}
    for a in c.answers:
        if a["source"] != "custom":
            look.setdefault((a["site"], a["platform"], (a["question"] or "").strip().lower()), a["id"])
    rows, meta, need = [], [], []
    for p in pages:
        for q, plat, idx, d, pos in p["answers"]:
            aid = look.get((idx, plat, (q or "").strip().lower()))
            rows.append([p["url"], p["domain"], p["title"], c.sites[idx]["name"], PLAT[plat], q, d, pos, len(p["answers"]), aid])
            need.append(aid)
    resp = _resp(c, [i for i in need if i])
    out, meta = [], []
    for r in rows:
        aid = r.pop()
        out.append(r + [_clean(c, resp.get(aid)) if aid else "(answer not in stored pool)"])
        meta.append({"id": aid} if aid else {})
    return out, meta


CP_HEAD = ["Page URL", "Domain", "Title", "Competitor named", "Platform", "Prompt / query", "Answer date", "Position in sources", "Answers citing this page (all stored)", "Answer"]


# ---------------------------------------------------------------- P5 / P6
def _issue_rows(c):
    call = _calls(c, "ahrefs_site_audit.get_project_issues", lambda a: str(a.get("project_id")) == str(c.sub.site_audit_project_id), first=True) \
        or _calls(c, "ahrefs_site_audit.get_project_issues", first=True)
    if not call:
        return None
    ex = {}
    for e in _calls(c, "ahrefs_site_audit.export_many"):
        recs = (((e.response or {}).get("records") or {}).get("pages") or {}).get("records") or []
        ex.setdefault((e.args or {}).get("filter_id"), [p.get("url") for p in recs])
    rows = []
    for x in (call.response or {}).get("records") or []:
        rows.append([x.get("name"), x.get("level"), x.get("typ"), x.get("kind"), x.get("count"), x.get("count_change", x.get("diff")),
                     "Yes" if x.get("typ") == "AiDiscoverability" else "No", x.get("description"), x.get("how_to_fix"),
                     " ; ".join(ex.get(x.get("pages_filter_id")) or [])])
    return rows


ISS_HEAD = ["Issue", "Severity", "Type", "Kind", "Pages affected", "Change vs previous crawl", "AI discoverability issue", "Ahrefs description", "Ahrefs how to fix",
            "Example URLs (stored)"]


def _bd_call(c, site, bd):
    return _calls(c, "ahrefs_site_explorer.traffic_breakdown",
                  lambda a: a.get("target") == site["domain"] and a.get("breakdown") == bd and (bd == "channels" or True), first=True) if True else None


def _tr_calls(c, site, bd):
    def m(a):
        if a.get("target") != site["domain"] or a.get("breakdown") != bd:
            return False
        ch = ((a.get("filters") or {}).get("channel") or {}).get("values")
        return (ch == ["llm"]) if bd != "channels" else not ch
    return _calls(c, "ahrefs_site_explorer.traffic_breakdown", m, first=True)


def _traffic_tables(c, T):
    ch_rows, ref_rows, lp_rows, mv_rows = [], [], [], []
    for s in c.sites:
        k = _tr_calls(c, s, "channels")
        for r in ((k.response if k else None) or {}).get("rows") or []:
            ch_rows.append([s["name"], r["label"], round(r["est_visits"]), _r(r["share"] * 100), None if r.get("compare_est_visits") is None else round(r["compare_est_visits"]),
                            _r(r.get("est_unique_visitors"), 0), _r(r.get("est_pageviews"), 0), _r(r.get("pages_per_visit"), 2), _r(r.get("avg_visit_duration"), 0),
                            _r((r.get("bounce_rate") or 0) * 100) if r.get("bounce_rate") is not None else None,
                            _r(r.get("compare_est_unique_visitors"), 0), _r(r.get("compare_est_pageviews"), 0)])
        k = _tr_calls(c, s, "sources")
        for r in ((k.response if k else None) or {}).get("rows") or []:
            ref_rows.append([s["name"], r.get("label"), round(r.get("est_visits") or 0), _r((r.get("share") or 0) * 100), _r(r.get("est_unique_visitors"), 0),
                             _r(r.get("est_pageviews"), 0), _r(r.get("pages_per_visit"), 2), _r(r.get("avg_visit_duration"), 0),
                             _r((r.get("bounce_rate") or 0) * 100) if r.get("bounce_rate") is not None else None])
        k = _tr_calls(c, s, "landing_pages")
        for r in ((k.response if k else None) or {}).get("rows") or []:
            lp_rows.append([s["name"], r.get("label"), round(r.get("est_visits") or 0), _r((r.get("share") or 0) * 100), _r(r.get("est_unique_visitors"), 0),
                            _r(r.get("est_pageviews"), 0), _r(r.get("pages_per_visit"), 2), _r(r.get("avg_visit_duration"), 0),
                            _r((r.get("bounce_rate") or 0) * 100) if r.get("bounce_rate") is not None else None, r.get("ur"), _r(r.get("organic_traffic"), 0)])
        # monthly detail (stored traffic_summary series): all / AI / Direct
        for lab, ch in (("All channels", None), ("AI (llm)", "llm"), ("Direct", "direct")):
            def m(a, ch=ch):
                if a.get("target") != s["domain"] or not a.get("include_series"):
                    return False
                v = ((a.get("filters") or {}).get("channel") or {}).get("values")
                return (v == [ch]) if ch else not v
            k = _calls(c, "ahrefs_site_explorer.traffic_summary", m, first=True)
            for x in ((k.response if k else None) or {}).get("series") or []:
                mv_rows.append([s["name"], lab, (x.get("month") or "")[:7], "Yes" if x.get("partial") else "No", _r(x.get("est_visits"), 0),
                                _r(x.get("est_unique_visitors"), 0), _r(x.get("est_pageviews"), 0), _r(x.get("pages_per_visit"), 2),
                                _r(x.get("avg_visit_duration"), 0), _r((x.get("bounce_rate") or 0) * 100) if x.get("bounce_rate") is not None else None])
    if ch_rows:
        T["AI traffic"] = (["Brand", "Channel", "Visits (12 mo)", "Share of visits %", "Visits (previous 12 mo)", "Unique visitors", "Pageviews", "Pages per visit",
                            "Avg visit duration (s)", "Bounce rate %", "Unique visitors (previous)", "Pageviews (previous)"], ch_rows)
    if ref_rows:
        T["AI referrers"] = (["Brand", "AI referrer", "AI visits (12 mo)", "Share of AI visits %", "Unique visitors", "Pageviews", "Pages per visit",
                              "Avg visit duration (s)", "Bounce rate %"], ref_rows)
    if lp_rows:
        T["AI landing pages"] = (["Brand", "Landing page URL", "AI visits (12 mo)", "Share of AI visits %", "Unique visitors", "Pageviews", "Pages per visit",
                                  "Avg visit duration (s)", "Bounce rate %", "URL rating", "Page organic traffic"], lp_rows)
    if mv_rows:
        T["Monthly traffic by channel"] = (["Brand", "Channel", "Month", "Partial month", "Visits", "Unique visitors", "Pageviews", "Pages per visit",
                                            "Avg visit duration (s)", "Bounce rate %"], mv_rows)


def _demand_by_country(c):
    if c.country:
        return None
    from applications._ai_search_score_report import Ctx  # noqa: F401
    rows = []
    tl = c.timelines()
    if not tl:
        return None
    doms = [s["domain"] for s in c.sites]

    def match(a):
        ents = [(x.get("urls_groups") or [{}])[0].get("urls", [""])[0] for x in (a.get("brands") or []) + (a.get("competitors") or [])]
        return ents == doms
    call = c.call_for("ahrefs_brand_radar.search_demand_volume_timelines_by_country", match)
    if not call:
        return None
    months = [m for m, _ in next(iter(tl.values()))]
    for i, ent in enumerate(call.response.get("entities") or []):
        if i >= len(c.sites):
            break
        for cn in ent.get("countries") or []:
            agg = collections.defaultdict(float)
            for t in cn.get("timeline") or []:
                agg[t["date"][:7]] += float(t["value"] or 0)
            for m in months:
                if agg.get(m):
                    rows.append([c.sites[i]["name"], (cn.get("country") or "").upper(), m, round(agg[m])])
    return rows


def extend(c, T):
    """Add/extend raw tabs. Each block is isolated: a failure in one never breaks the others."""
    def put(name, head, got):
        if got and got[0]:
            T[name] = (head, got[0])
            if len(got) > 1:
                c.rowmeta[name] = got[1]
    steps = [
        lambda: put("Fact sheet answers", FS_HEAD, _p3_rows(c)),
        lambda: put("Drift answers", DR_HEAD, _drift_rows(c)),
        lambda: put("Topic answers", TOP_HEAD, _topic_rows(c)),
        lambda: put("Cited pages (all)", CP_HEAD, _cited_rows(c)),
        lambda: put("Mixed & negative answers", DRAW_HEAD, _drawback_rows(c)),
        lambda: _traffic_tables(c, T),
        lambda: _demand(c, T),
    ]
    for f in steps:
        try:
            f()
        except Exception as ex:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).exception("rawx step failed: %s", ex)
    return T


def _issues(c, T):
    rows = _issue_rows(c)
    if rows:
        T["Site Audit issues (all)"] = (ISS_HEAD, rows)


def _demand(c, T):
    rows = _demand_by_country(c)
    if rows:
        T["Search demand by country"] = (["Brand", "Country", "Month", "Volume"], rows)


NEW_TABS = {
    "P1": ["Topic answers"], "P2": ["Cited pages (all)", "Mixed & negative answers"], "P3": ["Fact sheet answers", "Drift answers"],
    "P4": ["Search demand by country"], "P6": ["Monthly traffic by channel"],
}
NEW_META = {
    "Topic answers": ("All", "One row per stored pool answer: its topic (LLM assignment), the brands named in the text, platform, prompt and the full cleaned answer."),
    "Cited pages (all)": ("All", "Every page cited in stored answers that name a competitor and not your brand (not only the top 10), one row per page x answer, with the full answer."),
    "Mixed & negative answers": ("All", "One row per stored subject answer (pool only; custom-prompt answers excluded, as in the Recommended score) labelled Mixed or Negative: it names a negative point about the brand or its products ('worst things' reading, 'not stated' ignored; pricing and plan limits count), or steers the reader away. Brand, platform, label, prompt, the negative point(s) and the full answer."),
    "Fact sheet answers": ("All", "One row per stored answer x fact question (Q1-Q6): value read from the answer, assigned tag, whether it counted, prompt, source (pool or custom prompt) and full answer. Top 50 subject answers per brand and platform, plus custom prompts."),
    "Drift answers": ("All", "The individual answers behind the drift comparison: current answers (readings shown) and the older-period answers as stored (the LLM reading of older answers was not stored)."),
    "Search demand by country": ("All", "Worldwide reports only: the stored Brand Radar timeline per country, last 12 complete months."),
    "_unused": ("n/a", "Every issue with pages affected from the stored Site Audit response, with Ahrefs' description and fix. Affected-page lists are stored only as 3 examples per top AI issue."),
    "Monthly traffic by channel": ("All", "Stored Site Explorer monthly series per brand: all channels, AI and Direct, with unique visitors, pageviews and bounce rate."),
}
