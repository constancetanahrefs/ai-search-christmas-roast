"""AI Search Score: cleanup-stage checks (17 Dec).

Four informational checks that write suggestions into the cleanup page (same accept/dismiss UI). They never block
Ready and never touch scoring (own cache table, own connector calls, no AssSnapshot / AssApiCall rows).

1. Mashed names   (no Ahrefs): brand/competitor name is the squashed domain stem ("Judithstoop").
2. Name precision (Brand Radar AI-answer count + Keywords Explorer branded volume + LLM judge of ~10 sample answers).
3. Competitor strength (organic traffic, branded volume, AI mentions; reuses the probe of #2).
4. Country fit    (top traffic country of each brand vs the report country; reuses the probe of #2).
Per brand: 4 Ahrefs calls (Site Explorer metrics_by_country, Keywords Explorer keywords_overview, Brand Radar
ai_responses_results x ChatGPT/AIO; +2 worldwide if the report country has no AI answers; +1 count call per platform on api_v3). Probes are cached 7 days by domain + names + country.
"""
from __future__ import annotations

import json
import queue
import re
import threading
from datetime import datetime, timedelta

import requests
from sqlalchemy import JSON, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from src.connectors import ConnectorError, invoke
from src.db import Base, engine, session_scope
from src.llm import console_openai_client

from applications import _ai_search_score_scoring as sc
from applications._ai_search_score_countries import COUNTRIES
from applications._ai_search_score_models import AssCompetitor, AssJob, AssSubmission, AssSuggestion

import config  # noqa: E402
SECRET = config.AHREFS_SECRET
SOURCE = "cleanup checks 17 Dec"
APP_SLUG = sc.APP_SLUG
CACHE_DAYS = 7
CALLS_PER_BRAND = 4
LLM_PER_BRAND = 0.002   # rough $ per brand for the precision judge
# thresholds
MIN_TRAFFIC_DATA = 300      # "domain has data": organic visits a month
NEAR_ZERO = {"traffic": 100, "volume": 30, "ai": 5}
PRECISION_MIN = 0.85
COUNTRY_MIN_TRAFFIC = 10
COUNTRY_MIN_SHARE = 50


class CheckRun(Base):
    __tablename__ = "ass_check_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(12), default="running")   # running | done | error
    trigger: Mapped[str] = mapped_column(String(30), default="manual")
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    cached: Mapped[int] = mapped_column(Integer, default=0)
    llm_cost: Mapped[float] = mapped_column(Float, default=0.0)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")


class CheckProbe(Base):
    """Cached per-brand probe (shared across submissions that use the same competitor)."""
    __tablename__ = "ass_check_probes"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(500), unique=True, index=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


def ensure_tables():
    Base.metadata.create_all(bind=engine, tables=[CheckRun.__table__, CheckProbe.__table__])


ensure_tables()


# ---------- helpers -----------------------------------------------------------
def squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def stem_of(domain: str) -> str:
    parts = (domain or "").lower().removeprefix("www.").split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac", "gov", "edu") and len(parts[-1]) == 2:
        label = parts[-3]
    elif len(parts) >= 2:
        label = parts[-2]
    else:
        label = parts[0]
    return label.replace("-", "").replace("_", "")


def _llm_json(system: str, user: str, max_tokens: int = 900) -> tuple[dict, float]:
    client = console_openai_client(APP_SLUG)
    last = ""
    for model in (sc.LLM_MODEL, "anthropic/claude-haiku-5.5"):
        try:
            r = client.chat.completions.create(model=model, temperature=0, max_tokens=max_tokens,
                                               response_format={"type": "json_object"},
                                               messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
            u = r.usage.model_dump() if r.usage else {}
            cost = float(u.get("cost") or 0) or 0.0003
            j = json.loads(r.choices[0].message.content)
            if isinstance(j, list):
                j = next((x for x in j if isinstance(x, dict)), {})
            return j, cost
        except Exception as e:  # noqa: BLE001
            last = str(e)
    return {"_error": last[:200]}, 0.0


class Meter:
    def __init__(self):
        self.calls = self.cached = 0
        self.llm = 0.0
        self.notes: list[str] = []


# ---------- site data ---------------------------------------------------------
def sites_of(sid: int) -> tuple[dict, list[dict]]:
    with session_scope() as s:
        sub = s.get(AssSubmission, sid)
        if not sub:
            raise RuntimeError("submission not found")
        country = "" if sub.worldwide else (sub.country or sub.country_detected or "").lower()
        meta = {"sid": sid, "country": country, "worldwide": bool(sub.worldwide),
                "country_set": bool(sub.country or sub.worldwide)}

        def kws(names, name):
            n = [x.strip() for x in (names or []) if x and x.strip()]
            return n or [name.strip()]
        out = [{"role": "brand", "name": sub.brand_name, "domain": sub.domain, "keywords": kws(sub.search_names, sub.brand_name),
                "category": sub.category or "", "ambiguous": bool(sub.ambiguous)}]
        for c in sorted(sub.competitors, key=lambda c: c.position):
            if c.is_alternative or not c.domain:
                continue
            out.append({"role": "competitor", "name": c.name, "domain": c.domain, "keywords": kws(c.search_names, c.name),
                        "category": c.category or "", "ambiguous": bool(c.ambiguous)})
        return meta, [x for x in out if x["domain"] and x["name"]]


# ---------- check 1: mashed names ---------------------------------------------
def fetch_titles(domain: str) -> dict:
    """Homepage <title>, og:site_name, h1. The Console firewall blocks most domains: then returns {} (heuristic only)."""
    try:
        r = requests.get(f"https://{domain}", timeout=6, headers={"User-Agent": "Mozilla/5.0 (AISearchScore name check)"})
        if r.status_code != 200 or r.text.lstrip().startswith('{"error"'):
            return {}
        h = r.text[:200000]
        title = re.search(r"<title[^>]*>(.*?)</title>", h, re.S | re.I)
        og = re.search(r'<meta[^>]+property=["\']og:site_name["\'][^>]+content=["\']([^"\']+)', h, re.I)
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", h, re.S | re.I)
        clean = lambda m: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m.group(1))).strip()[:120] if m else ""  # noqa: E731
        return {k: v for k, v in {"title": clean(title), "og_site_name": clean(og), "h1": clean(h1)}.items() if v}
    except Exception:  # noqa: BLE001
        return {}


MASH_SYS = """You fix brand names that are just a website domain squashed together (no spaces), e.g. "Judithstoop" for judithstoop.com.
For each item, given the current name, the domain and (maybe) the site's own title text, return the brand name as the owner writes it,
with correct spacing and capitals (e.g. "Judith Stoop", "Emes Weddings", "Tetyana Pirker"). If the site title text contains the proper form, copy it exactly
(the name only, drop taglines like "| Photography"). If the name is really a single word brand, return it unchanged.
Return JSON only: {"items":[{"i":0,"name":"...","confidence":"high|medium|low","source":"site title|og:site_name|domain words|unchanged"}]}"""


def mashed_check(sites: list[dict], meter: Meter) -> list[dict]:
    cand = []
    for i, st in enumerate(sites):
        n = st["name"].strip()
        stem = stem_of(st["domain"])
        sq = squash(n)
        if len(stem) < 7 or re.search(r"[\s\-_]", n):
            continue
        if re.search(r"[a-z][A-Z]", n) or (n.isupper() and len(n) <= 5):
            continue    # already CamelCase / an acronym
        if sq == stem or (len(sq) >= 7 and (sq in stem or stem in sq)):
            cand.append(i)
    if not cand:
        return []
    info = {i: fetch_titles(sites[i]["domain"]) for i in cand}
    user = json.dumps([{"i": k, "name": sites[i]["name"], "domain": sites[i]["domain"], "site_text": info[i]} for k, i in enumerate(cand)])
    j, cost = _llm_json(MASH_SYS, user)
    meter.llm += cost
    out = []
    for it in j.get("items") or []:
        try:
            i = cand[int(it["i"])]
        except (KeyError, ValueError, IndexError, TypeError):
            continue
        prop = (it.get("name") or "").strip()
        st = sites[i]
        # keep only a re-spacing / re-casing of the same letters, and only if it actually differs
        if not prop or prop == st["name"] or squash(prop) != squash(st["name"]):
            continue
        out.append({"idx": i, "domain": st["domain"], "role": st["role"], "current": st["name"], "proposed": prop,
                    "confidence": it.get("confidence") or "medium", "source": it.get("source") or "domain words",
                    "site_text": info[i]})
    return out


# ---------- probe (Ahrefs + LLM judge) -----------------------------------------
def _ah(cap: str, args: dict, meter: Meter, timeout: int = 120):
    try:
        res = invoke(cap, args, secret=SECRET, timeout=timeout)
        meter.calls += 1
        return res
    except ConnectorError as e:
        meter.calls += 1
        meter.notes.append(str(e)[:200])
        return None


JUDGE_SYS = """You judge whether AI answers are about a specific brand. You get the brand name, its website domain and up to 10 answers.
An answer is "about" the brand only if it is really about the business at that website (not another business, place, person, product or a common word with the same name).
Also say if the brand name alone is a generic word, place, person or other well known brand ("generic"), and if so propose a clearer name
(the brand name plus what it is, e.g. "Resident Advisor" for Ra at ra.co, "EMES Weddings" for Emes) and a short category (1-3 words, e.g. "electronic music").
Return JSON only: {"answers":[{"i":0,"about":true}],"generic":false,"meaning":"what the plain name usually means","proposed_name":"","category":""}"""


def probe_key(st: dict, country: str) -> str:
    return "|".join([st["domain"].lower(), country or "ww", ",".join(sorted(k.lower() for k in st["keywords"])), "v2"])


def probe(st: dict, country: str, meter: Meter, force: bool = False) -> dict:
    key = probe_key(st, country)
    with session_scope() as s:
        row = s.query(CheckProbe).filter_by(key=key).first()
        if row and not force and datetime.utcnow() - row.created_at < timedelta(days=CACHE_DAYS):
            meter.cached += CALLS_PER_BRAND
            d = dict(row.data)
            d["cached"] = True
            return d
    out = {"name": st["name"], "domain": st["domain"], "keywords": st["keywords"], "country": country}
    # Site Explorer: organic traffic by country
    se = _ah("ahrefs_site_explorer.metrics_by_country", {"target": st["domain"], "mode": "subdomains"}, meter)
    recs = [r for r in ((se or {}).get("records") or []) if (r.get("organic") or {}).get("traffic")]
    total = sum(r["organic"]["traffic"] for r in recs)
    out["traffic"] = total if se is not None else None
    if recs and total:
        top = max(recs, key=lambda r: r["organic"]["traffic"])
        out["top_country"], out["top_share"] = top["country"], round(100 * top["organic"]["traffic"] / total)
        out["country_traffic"] = next((r["organic"]["traffic"] for r in recs if r["country"] == country), 0) if country else total
        out["top3"] = [[r["country"], round(100 * r["organic"]["traffic"] / total)] for r in sorted(recs, key=lambda r: -r["organic"]["traffic"])[:3]]
    # Keywords Explorer: branded volume
    ke = _ah("ahrefs_keywords_explorer.keywords_overview", {"keywords": st["keywords"][:3], "country": country or "us"}, meter)
    vol = None
    if ke is not None:
        vol = 0
        for r in ke.get("records") or []:
            vol += int((r.get("volume") if country else r.get("global_volume")) or 0)
    out["branded_volume"] = vol
    # Brand Radar: AI answers naming the plain name (ChatGPT + AIO), 10 samples
    ent = {"keywords": st["keywords"], "urls": [st["domain"]], "mode": "subdomains"}
    flt = {"location": "response", "op": "contains_phrase", "terms": st["keywords"], "terms_match_type": "any"}
    def ai_counts(ctry):
        counts, smp = {}, []
        for plat, model in (("chatgpt", "chatgpt"), ("aio", "google_ai_overviews")):
            args = {"pagination": {"limit": 10, "offset": 0},
                    "filters": {"country": [ctry] if ctry else [], "models": [model], "date": "latest", "text_filter": flt},
                    "sort_by": "search_volume", "report": {"brands": [ent], "competitors": [], "niche": []}}
            r = _ah("ahrefs_brand_radar.ai_responses_results", args, meter, 150)
            counts[plat] = int((r or {}).get("total_results") or 0) if r is not None else None
            if r is not None and counts[plat] == len(r.get("records") or []) == 10:
                # the public API v3 backend returns at most `limit` rows and reports that as the total: get the real count
                c0 = _ah("ahrefs_brand_radar.ai_responses_results", {**args, "pagination": {"limit": 0, "offset": 0}}, meter, 150)
                if c0 is not None:
                    counts[plat] = int(c0.get("total_results") or counts[plat])
            for x in ((r or {}).get("records") or [])[:5]:
                smp.append({"platform": plat, "question": (x.get("question") or "")[:200], "response": sc.clean_text(x.get("response") or "")[:700]})
        return counts, smp
    ai, samples = ai_counts(country)
    out["ai"] = ai
    out["ai_total"] = None if any(v is None for v in ai.values()) else sum(ai.values())
    if country and out["ai_total"] == 0:
        # nothing in the report country: also look worldwide (shows whether the name is empty or just the country is thin)
        ww, samples = ai_counts("")
        out["ai_ww"] = ww
        out["ai_ww_total"] = None if any(v is None for v in ww.values()) else sum(ww.values())
        out["judged_scope"] = "worldwide"
    # LLM judge
    if samples:
        user = json.dumps({"brand": st["name"], "domain": st["domain"], "answers": [
            {"i": i, "question": x["question"], "answer": x["response"]} for i, x in enumerate(samples)]})
        j, cost = _llm_json(JUDGE_SYS, user, 900)
        meter.llm += cost
        about = {int(a["i"]): bool(a.get("about")) for a in (j.get("answers") or []) if isinstance(a, dict) and "i" in a}
        if about:
            out["judged"] = len(about)
            out["about"] = sum(1 for v in about.values() if v)
            out["precision"] = round(out["about"] / out["judged"], 2)
        out["generic"] = bool(j.get("generic"))
        out["meaning"] = (j.get("meaning") or "")[:200]
        out["proposed_name"] = (j.get("proposed_name") or "").strip()[:80]
        out["category"] = (j.get("category") or "").strip()[:60]
    out["fetched"] = datetime.utcnow().isoformat(timespec="seconds")
    with session_scope() as s:
        s.query(CheckProbe).filter_by(key=key).delete()
        s.add(CheckProbe(key=key, data=out))
    return out


def estimate(sid: int) -> dict:
    """Cost estimate for 'Run checks': uncached brands x 4 Ahrefs calls + a small LLM spend."""
    meta, sites = sites_of(sid)
    fresh = 0
    with session_scope() as s:
        for st in sites:
            row = s.query(CheckProbe).filter_by(key=probe_key(st, meta["country"])).first()
            if not row or datetime.utcnow() - row.created_at >= timedelta(days=CACHE_DAYS):
                fresh += 1
    return {"brands": len(sites), "fresh": fresh, "calls": fresh * CALLS_PER_BRAND, "max_calls": fresh * (CALLS_PER_BRAND + 2), "llm": round(fresh * LLM_PER_BRAND + 0.002, 3)}


# ---------- flags from probes --------------------------------------------------
def _cn(c):
    return COUNTRIES.get((c or "").lower(), (c or "").upper())


def analyse(meta: dict, sites: list[dict], probes: list[dict], mashed: list[dict]) -> list[dict]:
    """Returns suggestion dicts: key, kind, severity, title, evidence, fix, action."""
    sugs = []
    mashed_idx = {m["idx"] for m in mashed}
    for m in mashed:
        main = m["role"] == "brand"
        act = ({"type": "set_names", "brand_name": m["proposed"], "search_names": [m["proposed"]], "ambiguous": False,
                "label": f"Rename to “{m['proposed']}”"} if main else
               {"type": "rename_competitor", "domain": m["domain"], "name": m["proposed"], "search_names": [m["proposed"]],
                "label": f"Rename to “{m['proposed']}”"})
        src = {"site title": "the site's title text", "og:site_name": "the site's og:site_name"}.get(m["source"], "the domain words")
        sugs.append({"key": f"mashed:{m['domain']}", "kind": "mashed", "severity": "medium" if main and m["source"] in ("site title", "og:site_name") else "low",
                     "title": f"{'Brand' if main else 'Competitor'} name looks squashed: “{m['current']}” ({m['domain']})",
                     "evidence": f"The name is the domain with no spaces. AI answers and Brand Radar searches use the name, and people write it with spaces. Proposed from {src} (confidence {m['confidence']}).",
                     "fix": f"Rename to “{m['proposed']}”.", "action": act})
    for i, (st, p) in enumerate(zip(sites, probes)):
        who = "Brand" if st["role"] == "brand" else "Competitor"
        if p.get("error"):
            continue
        ai, prec, traffic, vol = p.get("ai_total"), p.get("precision"), p.get("traffic"), p.get("branded_volume")
        ww = p.get("ai_ww_total")
        if ai == 0 and ww:     # nothing in the report country, plenty worldwide: judge the name on the worldwide sample
            ai = ww
        prop = p.get("proposed_name") or ""
        cat = p.get("category") or ""
        can_fix = bool(prop) and squash(prop) != squash(st["name"]) and i not in mashed_idx
        act = {}
        if can_fix:
            act = ({"type": "set_names", "brand_name": prop, "search_names": [prop], "category": cat, "ambiguous": False}
                   if st["role"] == "brand" else
                   {"type": "rename_competitor", "domain": st["domain"], "name": prop, "search_names": [prop], "category": cat})
            act["label"] = f"Use “{prop}”" + (f" + category “{cat}”" if cat else "")
        broad = ai is not None and ((prec is not None and p.get("judged", 0) >= 4 and prec < PRECISION_MIN) or
                                    (p.get("generic") and ai >= 1000 and (prec is None or prec < 0.95)))
        if broad:
            bits = [f"{p['about']} of {p['judged']} sampled AI answers are about {st['domain']} ({round(prec * 100)}% precision{', worldwide sample' if p.get('judged_scope') else ''})" if prec is not None else "",
                    (f"{ai:,} AI answers worldwide (ChatGPT {p['ai_ww'].get('chatgpt')}, AI Overviews {p['ai_ww'].get('aio')}; none in {_cn(meta['country'])}) name “{st['name']}”" if p.get("ai_ww_total") else f"{ai:,} AI answers (ChatGPT {p['ai'].get('chatgpt')}, AI Overviews {p['ai'].get('aio')}) name “{st['name']}”"),
                    f"branded search volume {vol:,}" if vol is not None else "",
                    f"the plain name usually means: {p['meaning']}" if p.get("meaning") else ""]
            sugs.append({"key": f"broad:{st['domain']}", "kind": "name", "severity": "high" if st["role"] == "brand" and prec is not None and prec < 0.6 else "medium",
                         "title": f"{who} name “{st['name']}” is too broad ({st['domain']})",
                         "evidence": "; ".join(b for b in bits if b) + ". The report would count answers about something else.",
                         "fix": (f"Use “{prop}”" + (f" with category “{cat}”" if cat else "") + ".") if can_fix else "Pick a more specific name (brand + what it is) or set a category.",
                         "action": act})
        elif ai == 0 and traffic and traffic >= MIN_TRAFFIC_DATA and not ww:
            sugs.append({"key": f"narrow:{st['domain']}", "kind": "name", "severity": "medium",
                         "title": f"{who} name “{st['name']}” finds no AI answers ({st['domain']})",
                         "evidence": f"0 AI answers (ChatGPT + AI Overviews, {'worldwide' if not meta['country'] else _cn(meta['country'])}) name “{st['name']}”, but {st['domain']} gets about {traffic:,} organic visits a month"
                                     + (f" and the name has {vol:,} searches a month" if vol else "") + ". The name may be too narrow or spelled differently from how people and AI write it.",
                         "fix": (f"Try “{prop}”." if can_fix else "Check the spelling and try the short form of the name or the name AI answers use."), "action": act})
    # competitor strength
    comps = [(st, p) for st, p in zip(sites, probes) if st["role"] == "competitor" and not p.get("error")]
    weak = []
    for st, p in comps:
        if all(p.get(k) is not None for k in ("traffic", "branded_volume", "ai_total")) and \
           p["traffic"] < NEAR_ZERO["traffic"] and p["branded_volume"] < NEAR_ZERO["volume"] and p["ai_total"] < NEAR_ZERO["ai"]:
            weak.append((st, p))
    if comps and len(weak) == len(comps):
        sugs.append({"key": "strength:set", "kind": "strength", "severity": "high",
                     "title": "This set will likely produce an empty report",
                     "evidence": "Every competitor is close to zero: " + "; ".join(
                         f"{st['name']} ({p['traffic']} visits/month, {p['branded_volume']} name searches, {p['ai_total']} AI answers)" for st, p in weak) + ".",
                     "fix": "Replace them with larger competitors people really compare this brand with.", "action": {}})
    else:
        for st, p in weak:
            sugs.append({"key": f"strength:{st['domain']}", "kind": "strength", "severity": "low",
                         "title": f"Competitor {st['name']} ({st['domain']}) is close to zero",
                         "evidence": f"{p['traffic']} organic visits a month, {p['branded_volume']} searches for the name, {p['ai_total']} AI answers name it.",
                         "fix": "Consider swapping it for a competitor with some visibility; it will add little to the comparison.", "action": {}})
    # country with no AI answers for any brand (the report would be empty there)
    rc = meta["country"]
    pr = [p for p in probes if not p.get("error") and p.get("ai_total") is not None]
    if rc and pr and all(p["ai_total"] == 0 for p in pr) and any(p.get("ai_ww_total") for p in pr):
        ww_n = sum(p.get("ai_ww_total") or 0 for p in pr)
        sugs.append({"key": "country:empty", "kind": "country", "severity": "medium",
                     "title": f"No AI answers in {_cn(rc)} for any brand in this set",
                     "evidence": f"ChatGPT and AI Overviews have 0 answers naming any of the {len(pr)} brands in {_cn(rc)}, but {ww_n:,} worldwide (the worldwide figure includes other things with the same names, so it is only a hint). A {_cn(rc)} report would likely be empty.",
                     "fix": "Set the report to Worldwide (or pick the country where most AI answers and traffic are).",
                     "action": {"type": "set_worldwide", "label": "Set Worldwide"}})
    # country fit
    rows = [(st, p) for st, p in zip(sites, probes) if p.get("top_country") and (p.get("traffic") or 0) >= COUNTRY_MIN_TRAFFIC
            and (p.get("top_share") or 0) >= COUNTRY_MIN_SHARE]
    if rows:
        off = [(st, p) for st, p in rows if p["top_country"] != rc]
        main = next(((st, p) for st, p in rows if st["role"] == "brand"), None)
        tops = {}
        for st, p in off:
            tops.setdefault(p["top_country"], []).append(st["name"])
        label = _cn(rc) if rc else "Worldwide"
        if rc and off and len(off) * 2 >= len(rows) and len(rows) >= 2:
            n_comp = len([1 for st, _ in off if st["role"] == "competitor"])
            tc, names = max(tops.items(), key=lambda kv: len(kv[1]))
            main_top = main[1]["top_country"] if main else None
            if main_top == tc and len(tops[tc]) == len(off):
                act = {"type": "set_country", "country": tc, "label": f"Set country to {_cn(tc)}"}
                fix = f"Set the report country to {_cn(tc)}."
            else:
                act = {"type": "set_worldwide", "label": "Set Worldwide"}
                fix = "Consider Worldwide, or move the outliers."
            desc = ", ".join(f"{st['name']} → {_cn(p['top_country'])} ({p['top_share']}%)" for st, p in off)
            sugs.append({"key": "country:fit", "kind": "country", "severity": "medium",
                         "title": f"Country fit: {len(off)} of {len(rows)} brands get most traffic outside {label}" + (f" ({n_comp} competitors from {_cn(tc)})" if n_comp else ""),
                         "evidence": f"Report country is {label}. Top traffic country per brand: {desc}.", "fix": fix, "action": act})
        elif not rc:   # Worldwide report: only flag a strong single-country concentration
            c = {}
            for st, p in rows:
                if p["top_share"] >= 70:
                    c.setdefault(p["top_country"], []).append((st, p))
            if c:
                tc, grp = max(c.items(), key=lambda kv: len(kv[1]))
                if len(grp) >= 2 and len(grp) * 2 >= len(rows):
                    desc = ", ".join(f"{st['name']} ({p['top_share']}%)" for st, p in grp)
                    sugs.append({"key": "country:ww", "kind": "country", "severity": "low",
                                 "title": f"Worldwide report, but {len(grp)} of {len(rows)} brands get most traffic from {_cn(tc)}",
                                 "evidence": f"Share of organic traffic from {_cn(tc)}: {desc}.",
                                 "fix": f"Consider a {_cn(tc)} report instead of Worldwide.",
                                 "action": {"type": "set_country", "country": tc, "label": f"Set country to {_cn(tc)}"}})
    return sugs


def write_suggestions(sid: int, sugs: list[dict]) -> int:
    with session_scope() as s:
        old = s.query(AssSuggestion).filter_by(submission_id=sid, source=SOURCE).all()
        done_keys = {(g.action or {}).get("key") for g in old if g.status != "open"}
        for g in old:
            if g.status == "open":
                s.delete(g)
        n = 0
        for g in sugs:
            if g["key"] in done_keys:
                continue
            act = dict(g["action"] or {})
            act["key"] = g["key"]
            s.add(AssSuggestion(submission_id=sid, kind=g["kind"], severity=g["severity"], title=g["title"][:300],
                                evidence=g["evidence"], fix=g["fix"], action=act, source=SOURCE))
            n += 1
        return n


# ---------- orchestration --------------------------------------------------------
def run_checks(sid: int, trigger: str = "manual", force: bool = False) -> dict:
    meter = Meter()
    with session_scope() as s:
        row = s.query(CheckRun).filter_by(submission_id=sid).first()
        if not row:
            row = CheckRun(submission_id=sid)
            s.add(row)
        row.status, row.trigger, row.started_at, row.finished_at, row.error = "running", trigger, datetime.utcnow(), None, ""
    try:
        meta, sites = sites_of(sid)
        if not sites:
            raise RuntimeError("Add a brand name and domain first")
        mashed = mashed_check(sites, meter)
        probes = []
        for st in sites:
            try:
                probes.append(probe(st, meta["country"], meter, force))
            except Exception as e:  # noqa: BLE001
                probes.append({"name": st["name"], "domain": st["domain"], "error": str(e)[:200]})
        sugs = analyse(meta, sites, probes, mashed)
        n = write_suggestions(sid, sugs)
        data = {"country": meta["country"], "worldwide": meta["worldwide"], "mashed": mashed, "notes": meter.notes[:5], "new_suggestions": n,
                "sites": [{"role": st["role"], "name": st["name"], "domain": st["domain"], **{k: v for k, v in p.items() if k not in ("name", "domain", "keywords")}}
                          for st, p in zip(sites, probes)]}
        with session_scope() as s:
            row = s.query(CheckRun).filter_by(submission_id=sid).first()
            row.status, row.finished_at, row.data = "done", datetime.utcnow(), data
            row.calls, row.cached, row.llm_cost = meter.calls, meter.cached, round(meter.llm, 4)
        return {"suggestions": n, "calls": meter.calls, "cached": meter.cached}
    except Exception as e:  # noqa: BLE001
        with session_scope() as s:
            row = s.query(CheckRun).filter_by(submission_id=sid).first()
            row.status, row.finished_at, row.error = "error", datetime.utcnow(), str(e)[:500]
        raise


_Q: "queue.Queue[tuple[int, int, str, bool]]" = queue.Queue()
_worker_lock = threading.Lock()
_worker = None


def _work():
    while True:
        try:
            job_id, sid, trigger, force = _Q.get(timeout=30)
        except queue.Empty:
            return
        try:
            res = run_checks(sid, trigger, force)
            with session_scope() as s:
                j = s.get(AssJob, job_id)
                j.status, j.result = "done", res
        except Exception as e:  # noqa: BLE001
            with session_scope() as s:
                j = s.get(AssJob, job_id)
                j.status, j.error = "error", str(e)[:500]


def enqueue(sids: list[int], trigger: str = "manual", force: bool = False) -> list[int]:
    """Create one AssJob per submission and run them one after another in a background thread (30s request limit)."""
    global _worker
    ids = []
    with session_scope() as s:
        for sid in sids:
            j = AssJob(submission_id=sid, kind="checks")
            s.add(j)
            s.flush()
            ids.append(j.id)
            r = s.query(CheckRun).filter_by(submission_id=sid).first()
            if r:
                r.status = "running"
            else:
                s.add(CheckRun(submission_id=sid, status="running", trigger=trigger))
    for jid, sid in zip(ids, sids):
        _Q.put((jid, sid, trigger, force))
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_work, daemon=True)
            _worker.start()
    return ids


def last_run(sid: int) -> dict | None:
    with session_scope() as s:
        r = s.query(CheckRun).filter_by(submission_id=sid).first()
        if not r:
            return None
        if r.status == "running" and datetime.utcnow() - r.started_at > timedelta(minutes=10):
            r.status, r.error = "error", "Timed out (the app restarted)"
        return {"status": r.status, "trigger": r.trigger, "started": r.started_at.strftime("%-d %b %H:%M"),
                "finished": r.finished_at.strftime("%-d %b %H:%M") if r.finished_at else "", "calls": r.calls, "cached": r.cached,
                "llm_cost": r.llm_cost, "error": r.error, "data": r.data or {}}
