"""Translate the app's connector-style Ahrefs calls into Ahrefs API v3 requests.

WHY THIS FILE EXISTS
  The app modules call Ahrefs as `invoke("<capability id>", {args})` (see src/connectors.py).
  Those capability ids come from the Letaido connector layer the app was built on. Outside that
  host there is only the public REST API: https://api.ahrefs.com/v3 (OpenAPI spec:
  https://docs.ahrefs.com/openapi.json). This module maps each capability the app uses to the
  v3 endpoint(s) that give the same data, and reshapes the v3 response into the shape the
  app code expects, so the scoring/report modules stay unchanged.

AUTH:   Authorization: Bearer <AHREFS_API_KEY>  (Account settings -> API keys; owner/admin only).
COST:   Most endpoints spend API units (min 50 per request). Management endpoints are free.
        Brand Radar requests that return ONLY custom-prompt data are free.
LIMITS: 60 requests/minute by default; 429 on overload. call() retries 429/5xx with backoff.

WHAT IS NOT AVAILABLE ON v3 (raises ConnectorError "unsupported: ..."; the section shows
"not available" and the overall score re-weights over the pillars that exist):
  - Brand Radar Reddit and YouTube counts (P7 Reddit/YouTube sources) and web-page TOTAL counts
    (v3 /brand-radar/web-pages returns pages but no total). => P7 is not available on v3.
  - Brand Radar sentiment-by-brand aggregate (P2 sentiment context module).
  - Site Audit "AI Discoverability" score (P5 falls back to Health score only).
  - Brand Radar search-demand timelines: replaced by Keywords Explorer volume history for the
    brand's exact search names (documented difference in docs/AHREFS_API.md).
Every translation below names the original capability, the v3 endpoint, and known differences.
"""
from __future__ import annotations

import os
import time
from datetime import date, timedelta

import requests

API = os.environ.get("AHREFS_API_BASE", "https://api.ahrefs.com/v3")
KEY = os.environ.get("AHREFS_API_KEY", "")
# Brand Radar custom-prompt checks are NOT reported by v3. The app refuses to create a custom
# prompt report when fewer than 200 checks remain; on v3 we can only use a budget you set.
CUSTOM_PROMPT_BUDGET = int(os.environ.get("CUSTOM_PROMPT_BUDGET", "5000"))


def _err():
    from src.connectors import ConnectorError
    return ConnectorError


# --------------------------------------------------------------------------- HTTP
def _req(method: str, path: str, *, params=None, body=None, timeout=90) -> dict:
    if not KEY:
        raise _err()("unauthorized: AHREFS_API_KEY is not set")
    headers = {"Authorization": f"Bearer {KEY}", "Accept": "application/json"}
    last = ""
    for attempt in range(4):
        try:
            r = requests.request(method, API + path, params=params, json=body, headers=headers, timeout=timeout)
        except requests.RequestException as e:
            last = f"request failed: {e}"
            time.sleep(2 ** attempt)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            last = f"HTTP {r.status_code} {r.text[:200]}"
            time.sleep(2 ** attempt * 2)
            continue
        try:
            d = r.json()
        except ValueError:
            raise _err()(f"{path}: non-JSON response (HTTP {r.status_code})")
        if r.status_code == 401:
            raise _err()(f"unauthorized: {d}")
        if r.status_code == 403:
            raise _err()(f"forbidden (plan/add-on or units): {d}")
        if r.status_code >= 400 or (isinstance(d, dict) and d.get("error")):
            # v3 errors name the bad field and list valid ones, e.g.
            # "bad 'select': no such field 'updated_at'. Available fields: ..." -> args_invalid
            raise _err()(f"args_invalid: {path}: {d.get('error') if isinstance(d, dict) else d}")
        return d
    raise _err()(f"{path}: {last}")


def _get(path, **params):
    return _req("GET", path, params={k: v for k, v in params.items() if v not in (None, "", [])})


def _post(path, body):
    return _req("POST", path, body={k: v for k, v in body.items() if v not in (None, "", [])})


# --------------------------------------------------------------------------- shape helpers
def _br_entity(e: dict) -> dict:
    """Connector entity -> v3 brand object.
    Connector shapes seen in the app: {keywords, urls, mode} | {keywords, urls_groups:[{mode, urls}]} | {keywords}.
    v3 shape: {names: [...], url_groups: [{target, scope}]} (scope: url|path|domain|subdomains)."""
    out = {"names": [k for k in (e.get("keywords") or []) if k]}
    groups = []
    for u in e.get("urls") or []:
        groups.append({"target": u, "scope": e.get("mode") or "subdomains"})
    for g in e.get("urls_groups") or []:
        for u in g.get("urls") or []:
            groups.append({"target": u, "scope": g.get("mode") or "subdomains"})
    if groups:
        out["url_groups"] = groups
    return out


_OP = {"contains_phrase": "iphrase_match", "contains": "isubstring", "not_contains_phrase": "iphrase_match",
       "equals": "eq"}
_LOC = {"response": "response", "query": "question", "question": "question", "topic": "topic",
        "search_query": "search_queries"}


def _rule_to_where(rule: dict) -> dict:
    """Connector text-filter rule/group -> v3 `where` expression.
    Connector rule: {"location":"response","op":"contains_phrase","terms":[...],"terms_match_type":"any"}
    Connector group: {"match_type":"all"|"any","rules":[...]}
    v3: {"or":[{"field":"response","is":["iphrase_match","x"]}, ...]} / {"and":[...]} / {"not": ...}
    NOTE: v3 no longer supports substring/isubstring on `topic` and `search_queries` (changelog Aug 2026);
    use phrase matching there."""
    if "rules" in rule:
        key = "and" if rule.get("match_type", "all") == "all" else "or"
        return {key: [_rule_to_where(r) for r in rule["rules"]]}
    field = _LOC.get(rule.get("location") or rule.get("where") or "response", "response")
    op = _OP.get(rule.get("op") or "contains_phrase", "iphrase_match")
    conds = [{"field": field, "is": [op, t]} for t in (rule.get("terms") or [])]
    match_all = (rule.get("terms_match_type") or rule.get("terms_match") or rule.get("match") or "any") == "all"
    expr = conds[0] if len(conds) == 1 else {("and" if match_all else "or"): conds}
    if (rule.get("op") or "").startswith("not_"):
        expr = {"not": expr}
    return expr


def _where(tf):
    if not tf:
        return None
    if isinstance(tf, list):
        return _rule_to_where({"match_type": "all", "rules": tf}) if len(tf) > 1 else _rule_to_where(tf[0])
    return _rule_to_where(tf)


_MODEL = {"google_aio": "google_ai_overviews"}


def _models(ms):
    return [_MODEL.get(m, m) for m in (ms or ["chatgpt"])]


# --------------------------------------------------------------------------- Brand Radar
def ai_responses_results(a: dict) -> dict:
    """ahrefs_brand_radar.ai_responses_results -> POST /brand-radar/ai-responses
    (limit 0 = count only -> POST /brand-radar/mentions-overview `total`).
    Differences vs the connector:
      - no `offset` on v3: you get the top `limit` rows (max 1000) only.
      - v3 field names: volume (not search_volume), last_updated (not updated_at),
        data_source (not model), links (not sitelinks). Reshaped below.
      - date: v3 takes one YYYY-MM-DD snapshot; omitted = latest. The connector's date=None
        ("all history") has no v3 equivalent; we send no date (latest).
      - report_id + prompts="custom" reads your custom prompts (free)."""
    f = a.get("filters") or {}
    rep = a.get("report") or {}
    body = {"data_source": _models(f.get("models")), "country": f.get("country") or None,
            "brands": [_br_entity(e) for e in rep.get("brands") or []] or None,
            "competitors": [_br_entity(e) for e in rep.get("competitors") or []] or None,
            "where": _where(f.get("text_filter")), "report_id": a.get("report_id")}
    if a.get("queries_dataset_filter") == "only_custom_queries":
        body["prompts"] = "custom"
    elif a.get("queries_dataset_filter") == "only_public_queries":
        body["prompts"] = "ahrefs"
    d = f.get("date")
    if d and d != "latest":
        body["date"] = d
    limit = int((a.get("pagination") or {}).get("limit", 20))
    if limit == 0:
        if not body.get("brands") and not body.get("report_id"):
            raise _err()("args_invalid: count needs a brand")
        r = _post("/brand-radar/mentions-overview", {**{k: v for k, v in body.items() if k != "competitors"},
                                                     "select": ["brand", "total"]})
        total = sum(int(m.get("total") or 0) for m in r.get("metrics") or [])
        return {"records": [], "total_results": total}
    body["limit"] = max(1, min(limit, 1000))
    body["order_by"] = "volume" if a.get("sort_by") == "search_volume" else None
    body["select"] = ["question", "response", "data_source", "country", "volume", "last_updated", "links", "brand_sentiment"]
    r = _post("/brand-radar/ai-responses", body)
    recs = [{"question": x.get("question"), "response": x.get("response"), "model": x.get("data_source"),
             "serp_country": x.get("country"), "search_volume": x.get("volume") or 0, "updated_at": x.get("last_updated"),
             "sitelinks": x.get("links") or [], "brand_sentiment": x.get("brand_sentiment") or []}
            for x in r.get("ai_responses") or []]
    return {"records": recs, "total_results": len(recs)}


def cited_domains(a: dict) -> dict:
    """ahrefs_brand_radar.cited_domains -> GET /brand-radar/cited-domains
    v3 takes brand/competitors as comma-separated NAMES (no URL groups on GET); text filters go in `where`."""
    brands = [n for e in a.get("brands") or [] for n in (e.get("keywords") or [])[:1]]
    comps = [n for e in a.get("competitors") or [] for n in (e.get("keywords") or [])[:1]]
    where = _where((a.get("filters") or {}).get("text_filter"))
    import json as _j
    r = _get("/brand-radar/cited-domains", select="domain,responses,pages,volume", brand=",".join(brands),
             competitors=",".join(comps), data_source=",".join(_models(a.get("models"))),
             country=",".join(a.get("country") or []), limit=a.get("limit") or 30,
             where=_j.dumps(where) if where else None)
    return {"records": [{"url": x.get("domain"), "domain": x.get("domain"), "responses": x.get("responses"),
                         "pages": x.get("pages"), "domain_rating": None} for x in r.get("domains") or []]}


def get_custom_queries_limits_info(a: dict) -> dict:
    """No v3 equivalent. Returns CUSTOM_PROMPT_BUDGET so the app's ">= 200 checks left" guard can run.
    Track your real Brand Radar prompt-check allowance in the Ahrefs UI."""
    return {"remaining": CUSTOM_PROMPT_BUDGET, "_note": "v3 has no prompt-check counter; CUSTOM_PROMPT_BUDGET env used"}


_FREQ_KEYS = {"chatgpt": "update_interval_chat_gpt", "gemini": "update_interval_gemini", "perplexity": "update_interval_perplexity",
              "copilot": "update_interval_copilot", "grok": "update_interval_grok", "claude": "update_interval_claude",
              "google_ai_overviews": "update_interval_google_ai_overviews", "google_ai_mode": "update_interval_google_ai_mode"}


def _v3_brand_from_conn(b):
    return [{"names": e.get("keywords") or [], **({"url_groups": [{"target": u, "scope": g.get("mode", "subdomains")}
                                                                   for g in e.get("urls_groups") or [] for u in g.get("urls") or []]}
                                                    if e.get("urls_groups") else {})} for e in b or []]


def create_report(a: dict) -> dict:
    """ahrefs_brand_radar.create_report -> POST /management/brand-radar-reports (free).
    Created with all platforms OFF; the app turns ChatGPT + AI Overviews to daily in update_report
    right after adding the prompts (so no check is spent before prompts exist)."""
    body = {"name": a.get("report_name"), "brand": _v3_brand_from_conn(a.get("brands")),
            "competitors": _v3_brand_from_conn(a.get("competitors")), "country": a.get("countries"),
            "prompts_frequency": [{"data_source": "chatgpt", "frequency": "off"}]}
    r = _post("/management/brand-radar-reports", body)
    rep = (r.get("reports") or [{}])[0]
    return {"report_id": rep.get("report_id"), "report_name": rep.get("report_name")}


def add_custom_queries(a: dict) -> dict:
    """ahrefs_brand_radar.add_custom_queries -> POST /management/brand-radar-prompts?report_id=... (free)."""
    return _req("POST", "/management/brand-radar-prompts", params={"report_id": a["report_id"]},
                body={"prompts": a.get("queries") or [], "countries": a.get("countries") or []})


def update_report(a: dict) -> dict:
    """ahrefs_brand_radar.update_report -> PATCH /management/brand-radar-reports (free).
    Connector `update_interval_<platform>` values (daily/weekly/monthly/disabled) -> v3 prompts_frequency
    (daily/weekly/biweekly/monthly/off). Only the platforms present in the args are sent."""
    pf = []
    for src, key in _FREQ_KEYS.items():
        k2 = key.replace("chat_gpt", "chatgpt")
        v = a.get(k2) or a.get(key)
        if v:
            v = str(v).lower()
            pf.append({"data_source": src, "frequency": "off" if v == "disabled" else v})
    rep = a.get("report") or {}
    body = {"report_id": a["report_id"], "prompts_frequency": pf or None}
    if rep.get("brands"):
        body["brand"] = _v3_brand_from_conn(rep.get("brands"))
    if rep.get("competitors"):
        body["competitors"] = _v3_brand_from_conn(rep.get("competitors"))
    countries = (a.get("filters") or {}).get("countries")
    if countries:
        body["country"] = countries
    return _req("PATCH", "/management/brand-radar-reports", body={k: v for k, v in body.items() if v})


def get_report_full(a: dict) -> dict:
    """ahrefs_brand_radar.get_report_full -> GET /management/brand-radar-reports (lists all; we pick one).
    Reshaped to the connector shape the app reads (id, name, report, filters, update_interval_*)."""
    r = _get("/management/brand-radar-reports")
    rep = next((x for x in r.get("reports") or [] if x.get("report_id") == a["report_id"]), None)
    if not rep:
        raise _err()(f"not_found: Report not found {a['report_id']}")
    s = rep.get("settings") or {}

    def back(lst):
        return [{"keywords": e.get("names") or [], "urls_groups": [{"mode": g.get("scope", "subdomains"), "urls": [g.get("target")]}
                                                                   for g in e.get("url_groups") or []]} for e in lst or []]
    out = {"id": rep["report_id"], "name": rep.get("report_name"), "attached_project": rep.get("project_id"),
           "report": {"brands": back(s.get("brands")), "competitors": back(s.get("competitors")), "niche": []},
           "filters": {"countries": s.get("country") or []}}
    freq = {x["data_source"]: x["frequency"] for x in rep.get("prompts_frequency") or []}
    for src, key in _FREQ_KEYS.items():
        v = freq.get(src, "off")
        out[key] = "Disabled" if v == "off" else v.capitalize()
    return out


def search_demand_results(a: dict) -> dict:
    """ahrefs_brand_radar.search_demand_results -> GET /keywords-explorer/matching-terms
    (keywords = the brand's search names). Brand Radar's 'branded' attribute is not available,
    so attrs.branded is None (the app then keeps every row)."""
    names = [k for e in a.get("brands") or [] for k in e.get("keywords") or []]
    if a.get("query_text"):
        names = [a["query_text"]]
    r = _get("/keywords-explorer/matching-terms", select="keyword,volume,global_volume,difficulty",
             keywords=",".join(names[:10]), country=a.get("country") or "us", limit=a.get("limit") or 100,
             order_by="volume:desc")
    recs = [{"keyword": x.get("keyword"), "volume": x.get("volume"), "global_volume": x.get("global_volume"),
             "difficulty": x.get("difficulty"), "attrs": {"branded": None}} for x in r.get("keywords") or []]
    return {"records": recs, "count": len(recs)}


def search_demand_volume_timelines_by_country(a: dict) -> dict:
    """ahrefs_brand_radar.search_demand_volume_timelines_by_country (query_scope=brand_name_only)
    -> GET /keywords-explorer/volume-history per search name, country=all (one series, labelled 'all').
    DIFFERENCE: Brand Radar sums search demand over brand-name queries per country; Keywords Explorer
    gives the exact-keyword volume. Close for distinctive names; lower for names people search in
    many variants. The scoring code passes `_v3_country` (the report country, or "all" for worldwide)
    and filters rows by country, so the one series is labelled with that country."""
    want = (a.get("_v3_country") or "all").lower()
    ents = []
    start = (date.today().replace(day=1) - timedelta(days=500)).replace(day=1).isoformat()
    for e in (a.get("brands") or []) + (a.get("competitors") or []):
        tl = {}
        for name in (e.get("keywords") or [])[:3]:
            r = _get("/keywords-explorer/volume-history", keyword=name, country=want, date_from=start)
            for m in r.get("metrics") or []:
                tl[m["date"]] = tl.get(m["date"], 0.0) + float(m.get("volume") or 0)
        ents.append({"entity": e, "countries": [{"country": want,
                                                 "timeline": [{"date": k, "value": v} for k, v in sorted(tl.items())]}]})
    return {"entities": ents, "entity_count": len(ents)}


def _unsupported(cap):
    def f(a):
        raise _err()(f"unsupported: {cap} has no Ahrefs API v3 equivalent (see docs/AHREFS_API.md)")
    return f


# --------------------------------------------------------------------------- Site Audit
def health_score(a: dict) -> dict:
    """ahrefs_site_audit.health_score -> GET /site-audit/projects?project_id=
    v3 returns health_score + status + date. NOT returned: AI Discoverability score, previous_crawl.
    So P5 = Health score only on v3."""
    r = _get("/site-audit/projects", project_id=a["project_id"])
    h = (r.get("healthscores") or [{}])[0]
    if not h:
        return {"status": None, "metrics": None, "previous_crawl": None, "date": None}
    return {"status": h.get("status"), "date": h.get("date"), "previous_crawl": None,
            "metrics": {"health_score": h.get("health_score"), "ai_score": None, "crawled": h.get("total"),
                        "broken": None, "redirect": None, "blocked": None}}


_LEVEL = {"Error": "Critical", "Warning": "Warning", "Notice": "Notice"}


def get_project_issues(a: dict) -> dict:
    """ahrefs_site_audit.get_project_issues -> GET /site-audit/issues?project_id=[&date_compared=]
    v3 `importance` Error/Warning/Notice maps to the connector's Critical/Warning/Notice; `category`
    'AI Discoverability' -> typ 'AiDiscoverability'. No description/how_to_fix text on v3.
    pages_filter_id is set to the issue_id so export_many (below) can list the affected URLs."""
    r = _get("/site-audit/issues", project_id=a["project_id"], date_compared=a.get("compare_with"))
    recs = []
    for x in r.get("issues") or []:
        cat = x.get("category") or ""
        recs.append({"issue_id": x["issue_id"], "name": x.get("name"), "level": _LEVEL.get(x.get("importance"), x.get("importance")),
                     "typ": "AiDiscoverability" if cat == "AI Discoverability" else cat.replace(" ", ""),
                     "kind": "System", "is_active": True, "count": x.get("crawled") or 0, "count_change": x.get("change"),
                     "description": None, "how_to_fix": None, "pages_filter_id": x["issue_id"]})
    return {"records": recs}


def export_many(a: dict) -> dict:
    """ahrefs_site_audit.export_many (pages for an issue filter) -> GET /site-audit/page-explorer?issue_id=..."""
    r = _get("/site-audit/page-explorer", project_id=a["project_id"], issue_id=a.get("filter_id"),
             select="url", limit=a.get("limit") or 100)
    return {"records": {"pages": {"records": [{"url": p.get("url")} for p in r.get("pages") or []]}}}


# --------------------------------------------------------------------------- Site Explorer (traffic)
def _chan_where(filters):
    vals = ((filters or {}).get("channel") or {}).get("values")
    if not vals:
        return None
    return {"field": "channel", "is": ["eq", vals[0]]} if len(vals) == 1 else {"or": [{"field": "channel", "is": ["eq", v]} for v in vals]}


def _period(a, f="date_from", t="date_to"):
    if a.get(f) and a.get(t):
        return a[f], a[t]
    end = date.today() - timedelta(days=1)
    return (end - timedelta(days=29)).isoformat(), end.isoformat()


def traffic_breakdown(a: dict) -> dict:
    """ahrefs_site_explorer.traffic_breakdown -> POST /site-explorer/traffic-channels | traffic-sources |
    traffic-landing-pages (one call per period; the connector's compare_* is a second call).
    All-channel visit ESTIMATES (Traffic Analytics), not organic-search traffic. Some sizes/rows need
    the Traffic Analytics add-on (403 otherwise).
    Row shape returned: {key, label, est_visits, compare_est_visits, share}."""
    bd = a.get("breakdown")
    path, rows_key, key_field = {"channels": ("/site-explorer/traffic-channels", "channels", "channel"),
                                 "sources": ("/site-explorer/traffic-sources", "sources", "source"),
                                 "landing_pages": ("/site-explorer/traffic-landing-pages", "landing_pages", "url")}.get(bd, (None, None, None))
    if not path:
        raise _err()(f"unsupported: traffic_breakdown breakdown={bd}")
    d_from, d_to = _period(a)
    base = {"select": [key_field, "visits", "share"], "target": a["target"], "mode": a.get("mode", "subdomains"),
            "where": _chan_where(a.get("filters")), "limit": a.get("limit") or 100}

    def get(f, t):
        return {x.get(key_field): x for x in _post(path, {**base, "date_from": f, "date_to": t}).get(rows_key) or []}
    now = get(d_from, d_to)
    prev = get(a["compare_from"], a["compare_to"]) if a.get("compare_from") else {}
    rows = [{"key": k, "label": k, "est_visits": v.get("visits") or 0, "share": (v.get("share") or 0) / 100,
             "compare_est_visits": (prev.get(k) or {}).get("visits") if a.get("compare_from") else None} for k, v in now.items()]
    has = bool(now)
    return {"rows": rows, "summary": {"est_visits": sum(r["est_visits"] for r in rows)},
            "period_first_day": d_from if has else None, "period_last_day": d_to if has else None}


def traffic_summary(a: dict) -> dict:
    """ahrefs_site_explorer.traffic_summary (include_series) -> POST /site-explorer/traffic-chart granularity=monthly.
    `partial` marks the current, incomplete month: always drop it before comparing months."""
    d_from, d_to = _period(a)
    r = _post("/site-explorer/traffic-chart", {"select": ["date", "visits", "partial"], "target": a["target"],
                                               "mode": a.get("mode", "subdomains"), "date_from": d_from, "date_to": d_to,
                                               "granularity": "monthly", "where": _chan_where(a.get("filters"))})
    series = [{"month": p["date"][:10], "est_visits": p.get("visits") or 0, "partial": p.get("partial")} for p in r.get("points") or []]
    return {"series": series, "summary": {"est_visits": sum(s["est_visits"] for s in series if not s["partial"])},
            "period_first_day": d_from if series else None, "period_last_day": d_to if series else None}


def metrics_by_country(a: dict) -> dict:
    """ahrefs_site_explorer.metrics_by_country -> GET /site-explorer/metrics-by-country (organic traffic per country).
    Used by country detection: the country with the most organic traffic."""
    d = (date.today().replace(day=1) - timedelta(days=1)).isoformat()   # last complete month
    r = _get("/site-explorer/metrics-by-country", select="country,org_traffic", target=a["target"],
             mode=a.get("mode", "subdomains"), date=d, limit=300)
    return {"records": [{"country": (x.get("country") or "").lower(), "organic": {"traffic": x.get("org_traffic") or 0}}
                        for x in r.get("metrics") or []]}


def keywords_overview(a: dict) -> dict:
    """ahrefs_keywords_explorer.keywords_overview -> GET /keywords-explorer/overview (volume in `country`, global_volume).
    Used by the cleanup name check (branded volume of the brand name)."""
    r = _get("/keywords-explorer/overview", select="keyword,volume,global_volume", keywords=",".join((a.get("keywords") or [])[:10]),
             country=a.get("country") or "us")
    return {"records": [{"keyword": x.get("keyword"), "country": a.get("country") or "us", "volume": x.get("volume"),
                         "global_volume": x.get("global_volume")} for x in r.get("keywords") or []]}


# --------------------------------------------------------------------------- dispatch
MAP = {
    "ahrefs_brand_radar.ai_responses_results": ai_responses_results,
    "ahrefs_brand_radar.cited_domains": cited_domains,
    "ahrefs_brand_radar.cited_pages": _unsupported("ahrefs_brand_radar.cited_pages (page types)"),
    "ahrefs_brand_radar.brand_sentiment_by_brand": _unsupported("ahrefs_brand_radar.brand_sentiment_by_brand"),
    "ahrefs_brand_radar.web_pages_results": _unsupported("ahrefs_brand_radar.web_pages_results (total counts)"),
    "ahrefs_brand_radar.reddit_results": _unsupported("ahrefs_brand_radar.reddit_results"),
    "ahrefs_brand_radar.youtube_videos_results": _unsupported("ahrefs_brand_radar.youtube_videos_results"),
    "ahrefs_brand_radar.search_demand_results": search_demand_results,
    "ahrefs_brand_radar.search_demand_volume_timelines_by_country": search_demand_volume_timelines_by_country,
    "ahrefs_brand_radar.get_custom_queries_limits_info": get_custom_queries_limits_info,
    "ahrefs_brand_radar.create_report": create_report,
    "ahrefs_brand_radar.add_custom_queries": add_custom_queries,
    "ahrefs_brand_radar.update_report": update_report,
    "ahrefs_brand_radar.get_report_full": get_report_full,
    "ahrefs_site_audit.health_score": health_score,
    "ahrefs_site_audit.get_project_issues": get_project_issues,
    "ahrefs_site_audit.export_many": export_many,
    "ahrefs_site_explorer.traffic_breakdown": traffic_breakdown,
    "ahrefs_site_explorer.traffic_summary": traffic_summary,
    "ahrefs_site_explorer.metrics_by_country": metrics_by_country,
    "ahrefs_keywords_explorer.keywords_overview": keywords_overview,
}


def call(cap: str, args: dict, timeout: int = 90) -> dict:
    fn = MAP.get(cap)
    if not fn:
        raise _err()(f"unsupported: no v3 translation for {cap}")
    return fn(dict(args or {}))
