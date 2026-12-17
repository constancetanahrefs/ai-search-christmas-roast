"""AI Search Score — scoring pipeline (fetch → LLM → 7 pillars → overall).

Implements the Stage 2 spec as calibrated in Stage 4 (v4) plus the decisions up to round 22:
  P1 share of AI mentions (ChatGPT; AI Overviews = tracker + keyword index), relative
  P2 Recommended 100 / Mixed 50 / Mentioned 30 / Negative 0, shrink + damp x min(1, n/15), relative
  P3 key-question agreement (plain average), platforms with >= 15 subject answers, relative; dropped for the set
     when the brand has none
  P4 branded search demand: CURRENT monthly volume of the brand-name keywords (Brand Radar search_demand_results, 16 Dec; was 3-month timeline average), fixed log scale 1M, 0.8 level + 0.2 trend (trend still from the timeline)
  P5 Site Audit (health + AI discoverability) / 2, brand only, absolute
  P6 AI + direct visits (12 months, fixed log 10M/month) 0.5 + AI share 0.3 (relative) + AI trend 0.2
  P7 Brand Radar web pages 1M (0.5), Reddit 100k (0.25), YouTube 1k (0.25); Content Explorer dropped (12 Dec);
     counts scaled by the share of a 100-item sample per source judged 'really this brand' by an LLM (15 Dec, _ai_search_score_p7sample)
Every Ahrefs call is cached in ass_api_calls (identical args on the same UTC day are reused across reports).

Run:  python3 -m applications.cli score <submission_id>   (from the repo root)
"""
from __future__ import annotations

import collections
import difflib
import concurrent.futures as cf
import hashlib
import json
import math
import os
import re
import sys
import traceback
from datetime import date, datetime, timedelta

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.db import Base, session_scope
from src.connectors import invoke, ConnectorError
from src.llm import console_openai_client

from applications._ai_search_score_models import AssCustomPrompts, AssSubmission

import config  # noqa: E402
SECRET = config.AHREFS_SECRET   # only used by the connector backend; api_v3 uses AHREFS_API_KEY
APP_SLUG = "applications:ai_search_score"
LLM_MODEL = config.LLM_MODEL
LLM_BUDGET = config.LLM_BUDGET_USD   # USD per report (decided 11 Dec)
POOL = int(__import__("os").environ.get("ANSWER_POOL", "200"))   # DECIDED: 200 answers per site x platform (round 8); lower it to test cheaply
P3_CAP = 50                # answers per site x platform used for P3 (Stage 4 v4)
WEIGHTS = {"P1": 25, "P2": 20, "P3": 15, "P4": 10, "P5": 10, "P6": 10, "P7": 10}
CEIL = {"P4": 1_000_000, "P6": 10_000_000}
P7_SRC = {"web": ("web_pages_results", 1_000_000, 0.5), "reddit": ("reddit_results", 100_000, 0.25),
          "youtube": ("youtube_videos_results", 1_000, 0.25)}
P6_W = (0.5, 0.3, 0.2)
# 17 Dec (owner): P2 labels recommended 100 / mixed 50 / mentioned 30 / negative 0. Mixed = recommended or top pick BUT the answer names any
# negative point about the brand or its products (q4_worst_things not 'not stated', pricing and plan limits included); Negative = listed/mentioned
# with a negative point, or an explicit steer-away. Deterministic from the stored reading.
PTS = {"recommended": 100, "mixed": 50, "mentioned": 30, "negative": 0}
LABEL3 = {"top_pick": "recommended", "recommended": "recommended", "listed": "mentioned", "mentioned": "mentioned",
          "discouraged": "negative"}     # base label (before the negative-point rule); see p2_label
_NOSTATE = ("not stated", "none stated", "not specified", "none", "n/a", "na", "unknown", "no drawbacks stated")


def real_drawbacks(x):
    """Real drawback texts from an answer's q4_worst_things (list or scalar); 'not stated' variants dropped."""
    v = (x or {}).get("q4_worst_things")
    if v is None:
        return []
    vals = v if isinstance(v, list) else [v]
    out = []
    for t in vals:
        t = (t if isinstance(t, str) else str(t or "")).strip()
        if t and t.lower().strip(" .") not in _NOSTATE and not t.lower().startswith("not stated"):
            out.append(t)
    return out


def p2_label(x):
    """P2 label of one stored reading: recommended | mixed | mentioned | negative | None."""
    base = LABEL3.get((x or {}).get("label"))
    if base is None or base == "negative":
        return base
    if real_drawbacks(x):
        return "mixed" if base == "recommended" else "negative"
    return base


def p2_block(subj, N, gA):
    """P2 score per site and the per-site detail dict, from subject answers (each with r['extract'])."""
    labs_of = {i: [(r, p2_label(r["extract"])) for r in subj[i]] for i in range(N)}
    pts = {i: [PTS[l] for _, l in labs_of[i] if l] for i in range(N)}
    allp = [x for v in pts.values() for x in v]
    avg = sum(allp) / len(allp) if allp else 0
    raw2 = {i: (((sum(v) + 3 * avg) / (len(v) + 3)) * min(1, len(v) / 15) if v else 0) for i, v in pts.items()}
    mx2 = max(raw2.values()) or 0
    P2 = {i: (raw2[i] / mx2 * 100 * gA[i] if mx2 else 0.0) for i in range(N)}
    det = {}
    for i in range(N):
        labs = collections.Counter(l for _, l in labs_of[i] if l)
        n = sum(labs.values())
        quotes = [{"label": l, "quote": r["extract"].get("quote", ""), "question": r["question"], "platform": r["platform"]}
                  for r, l in sorted(labs_of[i], key=lambda t: -t[0]["search_volume"]) if l and r["extract"].get("quote")][:6]
        det[i] = {"n": n, "recommended": labs["recommended"], "mixed": labs["mixed"], "mentioned": labs["mentioned"],
                  "negative": labs["negative"], "pct_recommended": (labs["recommended"] / n) if n else None, "quotes": quotes}
    return P2, det
PLATFORMS = {"chatgpt": ["chatgpt"], "aio": ["google_ai_overviews", "google_ai_overviews_keywords"]}
PLATFORM_LABEL = {"chatgpt": "ChatGPT", "aio": "AI Overviews"}
QS = [("q1_what_it_does", "single", "What it does"), ("q2_products", "list", "Products"),
      ("q3_best_things", "list", "Best things"), ("q4_worst_things", "list", "Worst things"),
      ("q5_ideal_customer", "single", "Who it is for"), ("q6_pricing", "single", "Pricing")]
GRADES = [(80, "Leader"), (65, "Strong"), (45, "Average"), (25, "Weak"), (0, "Invisible")]


# ---------- tables ------------------------------------------------------------
class AssSnapshot(Base):
    """One scoring run of a submission."""
    __tablename__ = "ass_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("ass_submissions.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(12), default="running")  # running | done | error
    step: Mapped[str] = mapped_column(String(200), default="")
    country: Mapped[str] = mapped_column(String(2), default="")
    country_note: Mapped[str] = mapped_column(String(300), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    started_by: Mapped[str] = mapped_column(String(200), default="")
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    ahrefs_calls: Mapped[int] = mapped_column(Integer, default=0)
    ahrefs_cached: Mapped[int] = mapped_column(Integer, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    llm_cost: Mapped[float] = mapped_column(Float, default=0.0)


class AssApiCall(Base):
    """Every Ahrefs call made for scoring (raw response kept; reused for identical args on the same day)."""
    __tablename__ = "ass_api_calls"
    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(Integer, index=True)
    cap: Mapped[str] = mapped_column(String(120))
    args: Mapped[dict] = mapped_column(JSON, default=dict)
    args_hash: Mapped[str] = mapped_column(String(64), index=True)
    day: Mapped[str] = mapped_column(String(10), index=True)
    status: Mapped[str] = mapped_column(String(10), default="ok")
    response: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AssAnswer(Base):
    """One AI answer in a site's pool, with the LLM reading of it."""
    __tablename__ = "ass_answers"
    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(Integer, index=True)
    site_idx: Mapped[int] = mapped_column(Integer)
    platform: Mapped[str] = mapped_column(String(10))      # chatgpt | aio
    source: Mapped[str] = mapped_column(String(40))        # model id or "custom"
    question: Mapped[str] = mapped_column(Text, default="")
    response: Mapped[str] = mapped_column(Text, default="")
    search_volume: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[str] = mapped_column(String(30), default="")
    extract: Mapped[dict] = mapped_column(JSON, default=dict)
    # sha256 of the answer text; kept when old runs' text is pruned (15 Dec) so re-scores can still reuse readings
    resp_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


def resp_hash(text: str | None) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()


# ---------- helpers -----------------------------------------------------------
class Run:
    def __init__(self, snap_id: int):
        self.snap_id = snap_id
        self.calls = self.cached = self.llm_calls = 0
        self.llm_cost = 0.0
        self.notes: list[str] = []

    def step(self, txt: str):
        with session_scope() as s:
            sn = s.get(AssSnapshot, self.snap_id)
            sn.step = txt
            sn.ahrefs_calls, sn.ahrefs_cached, sn.llm_calls, sn.llm_cost = self.calls, self.cached, self.llm_calls, round(self.llm_cost, 4)
        print(f"[{datetime.utcnow():%H:%M:%S}] {txt}", flush=True)

    # Ahrefs with day cache + 3 retries (stop on auth/quota)
    def ah(self, cap: str, args: dict, timeout: int = 150, fresh: bool = False) -> dict:
        """fresh=True: only a same-day cached response is reused. ASS_REUSE_STORED=1 (re-score mode, 16 Dec): any earlier day's
        stored response with identical args is reused too (identical args = unchanged names/filters), so only new args hit Ahrefs."""
        h = hashlib.sha256((cap + json.dumps(args, sort_keys=True)).encode()).hexdigest()
        day = date.today().isoformat()
        with session_scope() as s:
            q = s.query(AssApiCall).filter_by(args_hash=h, status="ok")
            if fresh or not os.environ.get("ASS_REUSE_STORED"):
                q = q.filter_by(day=day)
            hit = q.order_by(AssApiCall.id.desc()).first()
            if hit:
                self.cached += 1
                return hit.response
        err = ""
        for attempt in range(3):
            try:
                res = invoke(cap, args, secret=SECRET, timeout=timeout)
                with session_scope() as s:
                    s.add(AssApiCall(snapshot_id=self.snap_id, cap=cap, args=args, args_hash=h, day=day, response=res))
                self.calls += 1
                return res
            except ConnectorError as e:
                err = str(e)
                if any(x in err.lower() for x in ("auth", "quota", "not approved", "args_invalid", "forbidden")):
                    break
        with session_scope() as s:
            s.add(AssApiCall(snapshot_id=self.snap_id, cap=cap, args=args, args_hash=h, day=day, status="error", error=err[:1000]))
        self.calls += 1
        raise ConnectorError(f"{cap}: {err[:300]}")

    def llm_json(self, system: str, user: str, max_tokens: int = 900) -> dict:
        if self.llm_cost > LLM_BUDGET:
            raise RuntimeError(f"LLM budget of ${LLM_BUDGET} per report reached")
        client = console_openai_client(APP_SLUG)
        last = ""
        for model in (LLM_MODEL, LLM_MODEL, config.LLM_FALLBACK_MODEL):
            try:
                r = client.chat.completions.create(model=model, temperature=0, max_tokens=max_tokens,
                                                   response_format={"type": "json_object"},
                                                   messages=[{"role": "system", "content": system},
                                                             {"role": "user", "content": user}])
                self.llm_calls += 1
                u = r.usage.model_dump() if r.usage else {}
                self.llm_cost += float(u.get("cost") or 0) or 0.0002
                j = json.loads(r.choices[0].message.content)
                if isinstance(j, list):  # wrapper-array gotcha
                    j = next((x for x in j if isinstance(x, dict)), {})
                return j
            except Exception as e:  # noqa: BLE001
                last = str(e)
        return {"_error": last[:200]}


def fl(v: float, ceil: float) -> float:
    return min(100.0, 100 * math.log10(1 + max(0.0, v)) / math.log10(1 + ceil))


def grade(x):
    if x is None:
        return None
    r = round(x)
    return next(g for t, g in GRADES if r >= t)


def clean_text(t: str) -> str:
    return re.sub(r"!\[\]\([^)]*\)|\[\]\(#\w+\)", "", t or "")


def entity(site: dict, shape: str = "report") -> dict:
    if shape == "report":   # ai_responses_results / brand_sentiment report entries
        return {"keywords": site["keywords"], "urls": [site["domain"]], "mode": "subdomains"}
    if shape == "groups":   # search demand / get_report style
        return {"keywords": site["keywords"], "urls_groups": [{"mode": "subdomains", "urls": [site["domain"]]}]}
    return {"keywords": site["keywords"]}  # tracking group, keyword-based (P7)


def mention_filter(site: dict) -> dict:
    """Answer must name the brand (any search name); ambiguous names also need the context word."""
    f = {"location": "response", "op": "contains_phrase", "terms": site["keywords"], "terms_match_type": "any"}
    if site.get("ambiguous") and site.get("category"):
        return {"match_type": "all", "rules": [f, {"location": "response", "op": "contains_phrase",
                                                   "terms": [site["category"]], "terms_match_type": "any"}]}
    return f


# ---------- setup -------------------------------------------------------------
PREFLIGHT_COUNTRY = config.PREFLIGHT_COUNTRY_FILE


def load_sites(sid: int) -> tuple[dict, list[dict]]:
    with session_scope() as s:
        sub = s.get(AssSubmission, sid)
        if not sub:
            raise RuntimeError(f"submission {sid} not found")
        def names(n, fallback):
            n = [x.strip() for x in (n or []) if x and x.strip()]
            return n or [fallback.strip()]
        sites = [{"idx": 0, "role": "brand", "name": (sub.search_names or [sub.brand_name])[0] if sub.search_names else sub.brand_name,
                  "domain": sub.domain, "keywords": names(sub.search_names, sub.brand_name),
                  "ambiguous": bool(sub.ambiguous), "category": sub.category or ""}]
        for c in sorted(sub.competitors, key=lambda c: c.position):
            if c.is_alternative or not c.domain:
                continue
            sites.append({"idx": len(sites), "role": "competitor", "name": c.name, "domain": c.domain,
                          "keywords": names(c.search_names, c.name), "ambiguous": bool(c.ambiguous),
                          "category": c.category or ""})
        cp = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
        meta = {"sid": sid, "brand": sub.brand_name, "domain": sub.domain, "country": (sub.country or "").lower(),
                "country_detected": (sub.country_detected or "").lower(), "worldwide": bool(sub.worldwide),
                "sa_project": sub.site_audit_project_id or "",
                "cp_report": cp.report_id if cp and cp.status in ("done", "no_aio", "chatgpt_done", "running") else "",
                "cp_country": cp.country if cp else ""}
    return meta, sites


def pick_country(meta: dict) -> tuple[str, str]:
    if meta["worldwide"]:
        return "", "Worldwide (set at cleanup)"
    if meta["country"]:
        return meta["country"], "Set at cleanup"
    if meta["country_detected"]:
        return meta["country_detected"], "Auto-detected: main site's top organic-traffic country"
    try:
        pf = json.load(open(PREFLIGHT_COUNTRY))
        c = pf.get(meta["domain"])
        if c:
            return c, "Auto-detected at pre-flight: main site's top organic-traffic country (not yet confirmed at cleanup)"
    except Exception:  # noqa: BLE001
        pass
    return "us", "No country set or detected: defaulted to the US"


# ---------- step 1: mention counts (P1) ---------------------------------------
def p1_counts(run: Run, sites, country):
    out = {}
    jobs = [(st, plat, m) for st in sites for plat, models in PLATFORMS.items() for m in models]

    def one(job):
        st, plat, m = job
        args = {"pagination": {"limit": 0, "offset": 0},
                "filters": {"country": [country] if country else [], "models": [m], "date": "latest",
                            "text_filter": mention_filter(st)},
                "report": {"brands": [entity(st)], "competitors": [], "niche": []}}
        try:
            return job, int(run.ah("ahrefs_brand_radar.ai_responses_results", args).get("total_results") or 0)
        except ConnectorError as e:
            run.notes.append(f"P1 count failed for {st['name']} {m}: {str(e)[:120]}")
            return job, None
    with cf.ThreadPoolExecutor(4) as ex:
        for (st, plat, m), n in ex.map(one, jobs):
            out.setdefault((st["idx"], plat), 0)
            if n is not None:
                out[(st["idx"], plat)] += n
    return out


# ---------- step 2: answer pools ----------------------------------------------
def fetch_pools(run: Run, sites, country, meta):
    rows = []
    jobs = [(st, plat, m) for st in sites for plat, models in PLATFORMS.items() for m in models]

    def one(job):
        st, plat, m = job
        args = {"pagination": {"limit": POOL, "offset": 0},
                "filters": {"country": [country] if country else [], "models": [m], "date": "latest",
                            "text_filter": mention_filter(st)},
                "sort_by": "search_volume",
                "report": {"brands": [entity(st)], "competitors": [], "niche": []}}
        try:
            return job, run.ah("ahrefs_brand_radar.ai_responses_results", args, timeout=180).get("records") or []
        except ConnectorError as e:
            run.notes.append(f"Answer pool failed for {st['name']} {m}: {str(e)[:120]}")
            return job, []
    with cf.ThreadPoolExecutor(4) as ex:
        res = list(ex.map(one, jobs))
    for st in sites:
        for plat in PLATFORMS:
            seen, keep = set(), []
            recs = [(m, r) for (s2, p2, m), rr in res if s2["idx"] == st["idx"] and p2 == plat for r in rr]
            recs.sort(key=lambda x: -float(x[1].get("search_volume") or 0))
            for m, r in recs:
                q = (r.get("question") or "").strip().lower()
                if q in seen:
                    continue
                seen.add(q)
                keep.append((m, r))
            for m, r in keep[:POOL]:
                rows.append(dict(site_idx=st["idx"], platform=plat, source=m, question=r.get("question") or "",
                                 response=r.get("response") or "", search_volume=int(float(r.get("search_volume") or 0)),
                                 updated_at=str(r.get("updated_at") or "")))
    # custom prompts for the brand (round 12) — kept apart, used for P3 facts only
    if meta.get("cp_report"):
        for plat, m in (("chatgpt", "chatgpt"), ("aio", "google_ai_overviews")):
            st = sites[0]
            args = {"report_id": meta["cp_report"], "queries_dataset_filter": "only_custom_queries",
                    "pagination": {"limit": 100, "offset": 0},
                    "filters": {"country": [meta["cp_country"] or country or "us"], "models": [m], "date": None},
                    "report": {"brands": [entity(st)], "competitors": [], "niche": []}}
            try:
                for r in run.ah("ahrefs_brand_radar.ai_responses_results", args).get("records") or []:
                    rows.append(dict(site_idx=0, platform=plat, source="custom", question=r.get("question") or "",
                                     response=r.get("response") or "", search_volume=0,
                                     updated_at=str(r.get("updated_at") or "")))
            except ConnectorError as e:
                run.notes.append(f"Custom-prompt answers failed ({m}): {str(e)[:120]}")
        # Brand Radar stops returning custom answers once the report's platforms are disabled (after the first
        # days): reuse the answers stored with the latest earlier snapshot, or the saved pilot file (14 Dec fix)
        if not any(r["source"] == "custom" for r in rows):
            saved = []
            try:
                with session_scope() as s:
                    prev = [x.id for x in s.query(AssSnapshot).filter(AssSnapshot.submission_id == meta["sid"], AssSnapshot.id != run.snap_id).order_by(AssSnapshot.id.desc()).all()]
                    for sn in prev:
                        saved = [dict(platform=a.platform, question=a.question, response=a.response, updated_at=a.updated_at or "")
                                 for a in s.query(AssAnswer).filter_by(snapshot_id=sn, source="custom").all()]
                        if saved:
                            break
                if not saved:
                    saved = json.load(open(str(config.DATA_DIR / f"custom_answers_{meta['sid']}.json")))
            except Exception:  # noqa: BLE001
                saved = []
            for r in saved:
                rows.append(dict(site_idx=0, platform=r["platform"], source="custom", question=r["question"], response=r["response"],
                                 search_volume=0, updated_at=r.get("updated_at", "")))
            if saved:
                run.notes.append(f"Custom-prompt answers reused from stored data ({len(saved)}): the report's platforms are disabled")
    return rows


# ---------- step 3: LLM reading of each answer --------------------------------
EXTRACT_SYS = """You read ONE AI-generated answer and report what it says about ONE named brand. Use only the answer text; never your own knowledge. If the answer does not say it, write "not stated". Output JSON only:
{"mentioned":bool,"is_target":bool,"subject":bool,
"q1_what_it_does":"short sentence or not stated","q2_products":["..."],"q3_best_things":["..."],"q4_worst_things":["..."],"q5_ideal_customer":"short or not stated","q6_pricing":"short or not stated",
"label":"top_pick|recommended|listed|mentioned|discouraged|none","quote":"<=25 words copied from the answer justifying the label"}
mentioned = the brand name appears in the answer.
is_target = false if the name clearly refers to something other than the described brand (another company, a common word, a person).
subject = the answer describes the brand, compares it, lists it as an option or recommends it. false if the brand is only a cited data source, statistic provider, quoted report or an incidental name drop that is not described.
label: top_pick = named best or first choice; recommended = in a recommended shortlist with positive framing, OR described as popular, widely used, well established or trusted by many users; listed = named neutrally among options; mentioned = in passing, as an example or a comparison target; discouraged = the answer steers the reader away from the brand: warned against, called worse than alternatives, said to be not for a specific audience or use case, or said to be unable to do something the reader needs. Merely stating a factual limit of a plan or offer (e.g. a limited free trial, a free tier with branding, paid plans after a trial) is NOT discouraged; label it listed or mentioned unless the answer explicitly advises against the brand because of it; none = brand not in the answer."""


DISC_CHECK_SYS = """An AI answer was labelled "discouraged" for a brand. Decide whether the answer really steers the reader AWAY from this brand. It does if it: warns against the brand; says it is worse than named alternatives; says it is not for a specific audience or use case; says it cannot do something the reader needs; or recommends an alternative instead of it. Factual limits of a plan or offer (limited free trial, free tier with branding or a watermark, paid plans after a trial, a price stated) are NOT steering away, unless the answer explicitly advises against the brand because of it. Judge only from the text given.
Examples:
- Brand ResumeCo, quote "ResumeCo: Free access has limitations and branding." -> {"discouraged":false,"relabel":"listed"}
- Brand ResumeCo, quote "Platforms like ResumeCo offer free trials or limited free tiers before moving to paid plans." -> {"discouraged":false,"relabel":"mentioned"}
- Brand ResumeCo, quote "Wenn du nur einen professionellen Lebenslauf erstellen und kostenlos als PDF herunterladen moechtest, wuerde ich dir eher eine dauerhaft kostenlose Alternative empfehlen." -> {"discouraged":true,"relabel":"listed"}
- Brand SofaShop, quote "I wouldn't choose it over a reputable competitor simply to save a few dollars." -> {"discouraged":true,"relabel":"mentioned"}
Output JSON only: {"discouraged":true|false,"relabel":"listed|mentioned"}. relabel is the label to use if the answer does not steer away: listed = named neutrally among options, mentioned = in passing or as an example."""


def disc_check(run, st, a, e):
    """Second pass for one answer labelled discouraged (14 Dec). Returns the reading, relabelled when it does not steer away."""
    resp = clean_text(a["response"])
    q = (e.get("quote") or "")[:200]
    i = resp.find(q[:40]) if q else -1
    ctx = resp[max(0, (i if i >= 0 else 0) - 250):(i if i >= 0 else 0) + 350] if i >= 0 else resp[:600]
    r = run.llm_json(DISC_CHECK_SYS, f"BRAND: {st['name']} ({', '.join(st['keywords'])})\nQUESTION ASKED: {a['question'][:200]}\nQUOTE: {q}\nCONTEXT: \"\"\"{ctx}\"\"\"", max_tokens=100)
    e = dict(e)
    if isinstance(r, dict) and r.get("discouraged") is False and not r.get("_error"):
        e["_label_before"] = "discouraged"
        e["label"] = r.get("relabel") if r.get("relabel") in ("listed", "mentioned") else "mentioned"
        e["_disc_check"] = True
    elif isinstance(r, dict) and "discouraged" in r:
        e["_disc_check"] = True
    return e


def _reading_key(st, a):
    """Site + question + answer-text fingerprint. Uses the stored hash when the text itself was pruned."""
    h = a.get("resp_hash") or resp_hash(a.get("response"))
    return hashlib.sha256(json.dumps([st["domain"], st["keywords"], st.get("category", ""), a["question"],
                                      h]).encode()).hexdigest()


def _previous_readings(sid: int, sites) -> dict:
    """AI readings from earlier runs of this submission, keyed by site + answer text (re-scores don't re-read)."""
    by_idx = {s["idx"]: s for s in sites}
    out = {}
    with session_scope() as s:
        snaps = [x.id for x in s.query(AssSnapshot).filter_by(submission_id=sid).all()]
        for a in s.query(AssAnswer).filter(AssAnswer.snapshot_id.in_(snaps or [0])).all():
            e = a.extract or {}
            if not e or "_error" in e or a.site_idx not in by_idx:
                continue
            out[_reading_key(by_idx[a.site_idx], {"question": a.question, "response": a.response,
                                                         "resp_hash": a.resp_hash})] = e
    return out


def extract_all(run: Run, sites, answers: list[AssAnswer], cache: dict | None = None):
    by_idx = {s["idx"]: s for s in sites}
    cache = cache or {}

    def one(a):
        st = by_idx[a["site_idx"]]
        hit = cache.get(_reading_key(st, a))
        if hit:
            if hit.get("label") == "discouraged" and not hit.get("_disc_check"):
                return disc_check(run, st, a, hit)
            return hit
        desc = st["name"] + (f" ({st['category']})" if st.get("category") else "")
        user = (f"BRAND: {st['name']}   ALSO CALLED: {', '.join(st['keywords'])}   DESCRIPTION: {desc}   DOMAIN: {st['domain']}\n"
                f"QUESTION ASKED: {a['question'][:300]}\nANSWER: \"\"\"{clean_text(a['response'])[:6000]}\"\"\"")
        r = run.llm_json(EXTRACT_SYS, user)
        if isinstance(r, dict):
            r["_disc_v2"] = True
            if r.get("label") == "discouraged":
                r = disc_check(run, st, a, r)
        return r
    out = [None] * len(answers)
    with cf.ThreadPoolExecutor(10) as ex:
        futs = {ex.submit(one, a): k for k, a in enumerate(answers)}
        for n, f in enumerate(cf.as_completed(futs), 1):
            out[futs[f]] = f.result()
            if n % 100 == 0:
                run.step(f"Reading AI answers: {n} of {len(answers)}")
    return out


# ---------- step 4: P3 grouping ----------------------------------------------
GROUP_SYS = """You group short answer strings by MEANING. Items with the same meaning (synonyms, paraphrases, same product type) get the same group number. Return JSON: {"groups":{"<id>":<group int>,...},"labels":{"<group int>":"<neutral 2-8 word wording>"}}. Every id must be assigned."""
NS = lambda v: v is None or (isinstance(v, str) and v.strip().lower().rstrip(".") in ("", "not stated", "none", "n/a", "unknown"))  # noqa: E731


def p3_cells(rows):
    """rows: subject answers for one site; returns {platform: [rows sorted by volume][:P3_CAP]}"""
    cells = collections.defaultdict(list)
    for r in sorted(rows, key=lambda r: -r["search_volume"]):
        cells[r["platform"]].append(r)
    return {p: v[:P3_CAP] for p, v in cells.items()}


GROUP_SYS = """You group short answer strings by MEANING. Items with the same meaning (synonyms, paraphrases, same product type) get the same group number. Return JSON: {"groups":{"<id>":<group int>,...},"labels":{"<group int>":"<neutral 2-8 word wording>"}}. Every id must be assigned."""  # still used by the 6-month drift module (enrich)
from applications._ai_search_score_tags import (TAG_VERSION, CATEGORIES, CAT_MAP, BEST_TAGS, WORST_TAGS, AUDIENCES, PRICE_MODELS, prof_group)  # noqa: E402

TAG_BATCH = 25
_TAG_HEAD = ("You tag short text items taken from AI answers about a brand. Tag EACH item on its own, using only that item's text: "
             "never let other items in the batch influence a tag, and the same text must always get the same tag. "
             "Use ONLY the tags in the fixed list given; never invent a tag. Pick the tag that names the MAIN point of the item; "
             "if it fits two, take the more specific one, and use 'other' only if none fits. ")
TAG_SYS = {
    "q1_what_it_does": _TAG_HEAD + "Each item says what the brand/site is or does. Tag it with ONE product category from this fixed list: " + " | ".join(CATEGORIES) + ". Judge the TYPE of business or product (e.g. a site that sells things is an online store / retailer or the product-family category if the item names the family; a site that lets people get quotes is a quote/price comparison platform; a site that only offers an estimator is a calculator). Different kinds of offering must get different tags. Output JSON only: {\"tags\":{\"<id>\":\"<category>\"}}",
    "q2_products": _TAG_HEAD.split(" Use ONLY")[0] + " Each item is a named product, plan or tier. Output its normalized name: lowercase, without the brand's generic words like 'plan' or 'tier' where that leaves a clear name, without punctuation or version noise (\"Pro Plan\" and \"pro\" -> \"pro\"). Output JSON only: {\"tags\":{\"<id>\":\"<name>\"}}",
    "q3_best_things": _TAG_HEAD + "Each item is a strength of the brand. Tag it with exactly one of: " + "; ".join(BEST_TAGS) + ". Examples: 'free delivery' -> delivery/shipping; 'free engraving' -> personalisation/customisation; 'hallmarked sterling silver' -> quality/materials; 'wide range of lockets' -> product range/selection; 'cheap prices' -> price/value; 'listed as a top option' -> trust/reputation/authenticity. Output JSON only: {\"tags\":{\"<id>\":\"<tag>\"}}",
    "q4_worst_things": _TAG_HEAD + "Each item is a weakness of the brand. Tag it with exactly one of: " + "; ".join(WORST_TAGS) + " (use 'free plan / trial limits' for any limit of a free plan, free tier or trial). Output JSON only: {\"tags\":{\"<id>\":\"<tag>\"}}",
    "q5_ideal_customer": _TAG_HEAD + "Each item says who the brand is for. Give the audience type, exactly one of: " + "; ".join(AUDIENCES) + ". 'consumers (general)' is only for private buyers with no more specific group; use 'gift buyers' for people buying presents, 'homeowners/households' for home-related jobs/purchases, 'job seekers/students' for career/study use. If the type is 'specific profession', also give the profession as a short lowercase noun. Output JSON only: {\"tags\":{\"<id>\":{\"type\":\"<type>\",\"profession\":\"<profession or empty>\"}}}",
    "q6_pricing": _TAG_HEAD + "Each item describes the brand's pricing. Give the price model, exactly one of: " + "; ".join(PRICE_MODELS) + ". 'one-off purchase (fixed prices)' = items with listed prices that are bought once; 'price estimates/ranges only' = the answer only gives indicative ranges/estimates/market rates, not prices the brand charges; 'quote-based/custom' = prices only after requesting a quote. Ignore exact amounts. Output JSON only: {\"tags\":{\"<id>\":\"<model>\"}}",
}
NSTAG = "not stated"


class AssCategory(Base):
    """Shared table of q1 product-category tags: reused across sites and runs so tags stay stable."""
    __tablename__ = "ass_categories"
    id: Mapped[int] = mapped_column(primary_key=True)
    tag: Mapped[str] = mapped_column(String(80), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AssTagMap(Base):
    """Old (v5) q1 tag -> consolidated v6 category (15 Dec). Kept for audit; the live mapping is CAT_MAP in _ai_search_score_tags.py."""
    __tablename__ = "ass_tag_map"
    id: Mapped[int] = mapped_column(primary_key=True)
    old_tag: Mapped[str] = mapped_column(String(80), unique=True)
    new_tag: Mapped[str] = mapped_column(String(80))


class AssTagCache(Base):
    """Tag per (question, value hash): an unchanged value is never re-tagged, in any snapshot or site."""
    __tablename__ = "ass_tag_cache"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    tag: Mapped[str] = mapped_column(String(120))


def _tkey_v5(st, q, h):
    return hashlib.sha1(f"{st['domain']}|{q}|{h}".encode()).hexdigest()


def _tkey(st, q, h):
    if q == "q2_products":   # q2 name normalisation is unchanged in v6: keep its cache
        return _tkey_v5(st, q, h)
    return hashlib.sha1(f"{TAG_VERSION}|{st['domain']}|{q}|{h}".encode()).hexdigest()


def _vhash(q, v):
    return hashlib.sha1(f"{q}|{str(v).strip().lower()[:200]}".encode()).hexdigest()[:16]


def _clean_tag(q, t):
    if q == "q1_what_it_does":
        t = re.sub(r"\s+", " ", str(t or "").strip().lower())
        return CAT_MAP.get(t) or next((c for c in CATEGORIES if c.lower() == t), "other")
    if q == "q2_products":
        return re.sub(r"\s+", " ", re.sub(r"[^\w\s+/&.-]", "", str(t or "").lower())).strip()[:60] or None
    if q == "q5_ideal_customer":
        typ = str((t or {}).get("type") if isinstance(t, dict) else t or "").strip().lower()
        if typ == "consumers":
            typ = "consumers (general)"
        if typ not in AUDIENCES:
            typ = next((a for a in AUDIENCES if a in typ), "consumers (general)" if not typ else "specific profession")
        prof = str((t or {}).get("profession") or "").strip().lower()[:40] if isinstance(t, dict) else ""
        return typ + (f"|{prof_group(prof)}" if typ == "specific profession" else "")
    allowed = {"q3_best_things": BEST_TAGS, "q4_worst_things": WORST_TAGS, "q6_pricing": PRICE_MODELS}[q]
    t = str(t or "").strip().lower()
    return t if t in allowed else ("other" if q != "q6_pricing" else NSTAG)


def tag_values(run: Run, st, q: str, values: dict) -> dict:
    """values: {hash: text}; returns {hash: tag}. Items are tagged individually (batched calls, temperature 0)."""
    out = {}
    hs = sorted(values)  # stable batch composition whatever the answer order
    for b in range(0, len(hs), TAG_BATCH):
        chunk = hs[b:b + TAG_BATCH]
        user = f"BRAND: {st['name']}\n"
        user += "ITEMS:\n" + "\n".join(f"{n}: {str(values[h])[:200]}" for n, h in enumerate(chunk))
        j = run.llm_json(TAG_SYS[q], user, max_tokens=1500)
        tg = j.get("tags") if isinstance(j, dict) else None
        tg = tg if isinstance(tg, dict) else {}
        for n, h in enumerate(chunk):
            if str(n) not in tg:
                continue  # left untagged: retried on the next run (nothing cached)
            t = _clean_tag(q, tg[str(n)])
            if t is None:
                continue
            out[h] = t
    return out


def _tag_label(q, t):
    return t.replace("|", " – ") if q == "q5_ideal_customer" else t


def p3_site(run: Run, st, cells):
    """Tag each key-question answer value with fixed criteria (15 Dec v6: consolidated lists) and compute agreement per platform x question."""
    out = {"cells": {}, "consensus": {}}
    known = {}  # value hash -> tag, from every reading in this run (cached readings keep their tags)
    for rows in cells.values():
        for r in rows:
            for q, hh in (r["extract"].get("_tags6") or {}).items():
                known.update({(q, h): t for h, t in hh.items()})
    for q, kind, qlabel in QS:
        vals_by_row = {}
        need = {}
        for p, rows in cells.items():
            for i, r in enumerate(rows):
                v = r["extract"].get(q)
                vals = [v] if isinstance(v, str) or v is None else (v or [])
                vs = [str(x)[:200] for x in vals if not NS(x)]
                if kind == "single":
                    vs = vs[:1]
                vals_by_row[(p, i)] = [(_vhash(q, x), x) for x in vs]
                for h, x in vals_by_row[(p, i)]:
                    if (q, h) not in known:
                        need[h] = x
        if need:
            with session_scope() as s_:
                for row in s_.query(AssTagCache).filter(AssTagCache.key.in_([_tkey(st, q, h) for h in need])).all():
                    for h in list(need):
                        if _tkey(st, q, h) == row.key:
                            known[(q, h)] = row.tag
                            need.pop(h)
                if need and q == "q1_what_it_does":  # v5 free-form category tags: map to the consolidated list, no new LLM call
                    for row in s_.query(AssTagCache).filter(AssTagCache.key.in_([_tkey_v5(st, q, h) for h in need])).all():
                        for h in list(need):
                            if _tkey_v5(st, q, h) == row.key:
                                known[(q, h)] = _clean_tag(q, row.tag)
                                s_.add(AssTagCache(key=_tkey(st, q, h), tag=known[(q, h)]))
                                need.pop(h)
        if need:
            new_tags = tag_values(run, st, q, need)
            with session_scope() as s_:
                for h, t in new_tags.items():
                    known[(q, h)] = t
                    if not s_.query(AssTagCache).filter_by(key=_tkey(st, q, h)).first():
                        s_.add(AssTagCache(key=_tkey(st, q, h), tag=t))
        # persist tags on each reading (keyed by value hash) so unchanged values are never re-tagged
        changed = []
        for (p, i), hv in vals_by_row.items():
            r = cells[p][i]
            tg = dict((r["extract"].get("_tags6") or {}).get(q, {}))
            new = {h: known[(q, h)] for h, _ in hv if (q, h) in known and h not in tg}
            if new:
                tg.update(new)
                ex = dict(r["extract"])
                ex["_tags6"] = {**(ex.get("_tags6") or {}), q: tg}
                r["extract"] = ex
                if r.get("_aid"):
                    changed.append((r["_aid"], ex))
        if changed:
            with session_scope() as s:
                for aid, ex in changed:
                    s.get(AssAnswer, aid).extract = ex
        # q2: fuzzy-merge near-identical normalized names within the site
        canon = {}
        if q == "q2_products":
            names = collections.Counter(known[(q, h)] for hv in vals_by_row.values() for h, _ in hv if (q, h) in known)
            reps = []
            for nme, _ in names.most_common():
                m = next((r_ for r_ in reps if difflib.SequenceMatcher(None, nme, r_).ratio() >= 0.85 or (len(nme) > 3 and (nme in r_ or r_ in nme) and abs(len(nme) - len(r_)) <= 4)), None)
                canon[nme] = m or nme
                if not m:
                    reps.append(nme)
        for p, rows in cells.items():
            ans = []
            for i, r in enumerate(rows):
                tags = []
                for h, _ in vals_by_row[(p, i)]:
                    t = known.get((q, h))
                    if t is None or t == NSTAG:
                        continue
                    if q == "q2_products":
                        t = canon.get(t, t)
                    if q == "q5_ideal_customer":
                        t = t  # type|profession; agreement uses the type only (below)
                    tags.append(t)
                tags = list(dict.fromkeys(tags))
                ans.append(tags)
            key = (lambda t: t.split("|")[0]) if q == "q5_ideal_customer" else (lambda t: t)
            stating = [[key(t) for t in dict.fromkeys(key(t) for t in a)] for a in ans if a]
            n = len(stating)
            if n == 0:
                out["cells"][f"{p}|{q}"] = {"n": 0, "total": len(rows), "agree": None}
                continue
            if kind == "single":
                c = collections.Counter(a[0] for a in stating)
                top = c.most_common(3)
                agree = top[0][1] / n
                cons = [top[0][0]]
            else:
                appear = collections.Counter(x for a in stating for x in set(a))
                consset = {x for x, cn in appear.items() if cn / n >= 0.2}
                agree = sum(sum(1 for x in a if x in consset) / len(a) for a in stating) / n
                cons = [x for x, _ in appear.most_common(3)]
            if q == "q5_ideal_customer" and cons and cons[0] == "specific profession":
                profs = collections.Counter(t.split("|")[1] for a in ans for t in a if t.startswith("specific profession|"))
                if profs:
                    cons = [f"specific profession ({profs.most_common(1)[0][0]})"]
            out["cells"][f"{p}|{q}"] = {"n": n, "total": len(rows), "agree": agree, "consensus": cons}
    return out


# ---------- pillars -----------------------------------------------------------
def last_complete_months(timeline, n=3, offset=0):
    today = date.today().replace(day=1)
    vals = {t["date"][:7]: float(t["value"]) for t in timeline}
    months = []
    d = today
    for _ in range(n + offset):
        d = (d - timedelta(days=1)).replace(day=1)
        months.append(d.strftime("%Y-%m"))
    sel = months[offset:offset + n]
    got = [vals[m] for m in sel if m in vals]
    return (sum(got) / len(got)) if len(got) == n else None


def pillar_p4(run: Run, sites, country):
    args = {"brands": [entity(sites[0], "groups")], "competitors": [entity(s, "groups") for s in sites[1:]],
            "niche": [], "query_scope": "brand_name_only"}
    from src import connectors as _cx
    if _cx.BACKEND == "api_v3":   # v3 has no all-countries timeline: tell the translation which country to fetch
        args["_v3_country"] = country or "all"
    res = run.ah("ahrefs_brand_radar.search_demand_volume_timelines_by_country", args, timeout=180)
    ents = res.get("entities") or []
    out = {}
    cur_vol = current_volumes(run, sites, country)
    for st in sites:
        e = ents[st["idx"]] if st["idx"] < len(ents) else {}
        rows = e.get("countries") or []
        if country:
            rows = [r for r in rows if (r.get("country") or "").lower() == country]
        tl = collections.defaultdict(float)
        for r in rows:
            for t in r.get("timeline") or []:
                tl[t["date"]] += float(t["value"] or 0)
        tline = [{"date": k, "value": v} for k, v in tl.items()]
        now = last_complete_months(tline, 3, 0)
        ago = last_complete_months(tline, 3, 12)
        vol = now or 0.0
        vol_tl = vol
        cur = cur_vol.get(st["idx"])
        if cur is not None:
            vol = float(cur)          # 16 Dec (owner): report figure = CURRENT monthly volume of the brand-name keywords (same as the keyword export)
        trend = None
        if now is not None and ago:
            trend = max(-0.5, min(0.5, now / ago - 1))
        level = fl(vol, CEIL["P4"])
        score = level if trend is None else 0.8 * level + 0.2 * max(0, min(100, 50 + 50 * (trend / 0.5)))
        out[st["idx"]] = {"volume": round(vol), "trend": trend, "level": level, "score": score,
                          "volume_basis": "current" if cur is not None else "timeline_3m_avg", "timeline_3m_avg": round(vol_tl)}
    return out


def current_volumes(run: Run, sites, country):
    """{idx: current monthly volume} = sum of Ahrefs' current volume of the keywords equal to a brand search name
    (Brand Radar search_demand_results, same args as the enrich keyword export, so report figure == export sum). None if the call failed."""
    out = {}
    for st in sites:
        args = {"country": country or "us", "limit": 100, "sort_by": "volume", "brands": [entity(st, "groups")]}
        try:
            r = run.ah("ahrefs_brand_radar.search_demand_results", args, 120, fresh=True)
        except ConnectorError as e:
            run.notes.append(f"P4 current volume failed for {st['name']}: {str(e)[:100]}; 3-month timeline average used")
            out[st["idx"]] = None
            continue
        names = {k.strip().lower() for k in st["keywords"]}
        tot = 0.0
        for x in r.get("records") or []:
            if (x.get("keyword") or "").strip().lower() in names:
                tot += float((x.get("global_volume") if not country else x.get("volume")) or 0)
        out[st["idx"]] = tot
    return out


def pillar_p5(run: Run, meta):
    pid = meta["sa_project"]
    if not pid:
        return {"score": None, "note": "No Site Audit project"}
    try:
        h = run.ah("ahrefs_site_audit.health_score", {"project_id": str(pid), "target": meta["domain"]})
    except ConnectorError as e:
        return {"score": None, "note": f"Site Audit read failed: {str(e)[:120]}"}
    st = (h.get("status") or "").lower()
    m = h.get("metrics") or {}
    if st != "completed" or m.get("health_score") is None:
        return {"score": None, "note": f"Crawl not finished (status {h.get('status')})", "status": h.get("status")}
    hs, ai = m.get("health_score"), m.get("ai_score")
    if ai is None:
        return {"score": hs, "health": hs, "ai": None, "note": "Health only (no AI Discoverability score)", "date": h.get("date")}
    return {"score": (hs + ai) / 2, "health": hs, "ai": ai, "date": h.get("date"), "note": ""}


def pillar_p6(run: Run, sites, country):
    end = date.today().replace(day=1) - timedelta(days=1)            # last complete month
    start = (end.replace(day=1) - timedelta(days=330)).replace(day=1)  # 12 months
    cend = start - timedelta(days=1)
    cstart = (cend.replace(day=1) - timedelta(days=330)).replace(day=1)
    # growth window (decided 14 Dec): last 3 full months vs the same 3 months 6 months earlier
    def _mshift(d, k):
        m = d.year * 12 + d.month - 1 + k
        return date(m // 12, m % 12 + 1, 1)
    g_from = _mshift(date.today().replace(day=1), -3)
    g_to = date.today().replace(day=1) - timedelta(days=1)
    gc_from = _mshift(g_from, -6)
    gc_to = _mshift(g_to.replace(day=1), -6 + 1) - timedelta(days=1)
    raw = {}

    def one(st):
        args = {"target": st["domain"], "mode": "subdomains", "breakdown": "channels", "limit": 100,
                "date_from": start.isoformat(), "date_to": end.isoformat(),
                "compare_from": cstart.isoformat(), "compare_to": cend.isoformat()}
        try:
            r = run.ah("ahrefs_site_explorer.traffic_breakdown", args)
        except ConnectorError as e:
            return st, {"_error": str(e)[:200]}
        try:
            g = run.ah("ahrefs_site_explorer.traffic_breakdown", {**args, "date_from": g_from.isoformat(), "date_to": g_to.isoformat(),
                                                                   "compare_from": gc_from.isoformat(), "compare_to": gc_to.isoformat()})
            gr = {x["key"]: x for x in g.get("rows") or []}
            vals = [(gr.get(k) or {}) for k in ("llm", "direct")]
            now3 = sum(float(v.get("est_visits") or 0) for v in vals)
            prev_raw = [v.get("compare_est_visits") for v in vals]
            prev3 = sum(float(x or 0) for x in prev_raw) if any(x is not None for x in prev_raw) else None
            r["_g3"] = {"now": now3, "prev": prev3, "ai_now": float(vals[0].get("est_visits") or 0),
                        "ai_prev": float(vals[0].get("compare_est_visits")) if vals[0].get("compare_est_visits") is not None else None,
                        "window": f"{g_from} to {g_to}", "compare_window": f"{gc_from} to {gc_to}"}
        except ConnectorError as e:
            r["_g3"] = {"error": str(e)[:150]}
        return st, r
    with cf.ThreadPoolExecutor(4) as ex:
        for st, r in ex.map(one, sites):
            if "_error" in r:
                raw[st["idx"]] = None
                run.notes.append(f"P6 traffic failed for {st['name']}: {r['_error'][:100]}")
                continue
            rows = {x["key"]: x for x in r.get("rows") or []}
            if r.get("period_first_day") and r.get("period_last_day"):
                days = (date.fromisoformat(r["period_last_day"]) - date.fromisoformat(r["period_first_day"])).days + 1
            else:   # no traffic estimates for this site: real zeros over the 12-month window
                r["period_first_day"], r["period_last_day"] = start.isoformat(), end.isoformat()
                days = (end - start).days + 1
            months = max(1.0, days / 30.4)
            ai = float((rows.get("llm") or {}).get("est_visits") or 0)
            direct = float((rows.get("direct") or {}).get("est_visits") or 0)
            total = float((r.get("summary") or {}).get("est_visits") or 0)
            ai_prev = (rows.get("llm") or {}).get("compare_est_visits")
            raw[st["idx"]] = {"ai": ai, "direct": direct, "total": total, "months": months,
                              "ai_prev": float(ai_prev) if ai_prev is not None else None, "g3": r.get("_g3"),
                              "window": f"{r['period_first_day']} to {r['period_last_day']}"}
    shares = [v["ai"] / v["total"] for v in raw.values() if v and v["total"]]
    mx = max(shares) if shares else 0
    out = {}
    for st in sites:
        v = raw.get(st["idx"])
        if v is None:
            out[st["idx"]] = {"score": None}
            continue
        monthly = (v["ai"] + v["direct"]) / v["months"]
        vs = fl(monthly, CEIL["P6"])
        share = v["ai"] / v["total"] if v["total"] else 0
        ss = min(100, share / mx * 100) if mx else 0
        trend = None
        g3 = v.get("g3") or {}
        if g3.get("prev"):   # AI + direct, last 3 full months vs same 3 months 6 months earlier
            trend = max(-1, min(1, g3["now"] / g3["prev"] - 1))
        if v["ai"] == 0 and v["direct"] == 0:
            score = 0.0
        elif trend is None:
            score = 0.6 * vs + 0.4 * ss
        else:
            score = P6_W[0] * vs + P6_W[1] * ss + P6_W[2] * max(0, min(100, 50 + 50 * trend))
        out[st["idx"]] = {"score": score, "monthly_ai_direct": round(monthly), "ai_12m": round(v["ai"]),
                          "direct_12m": round(v["direct"]), "ai_share": share, "ai_trend": trend, "window": v["window"], "g3": g3}
    return out


def pillar_p7(run: Run, sites, country, adjust: dict | None = None):
    """adjust: {site_idx: precision} for ambiguous names; counts are scaled by it (an estimate, flagged)."""
    adjust = adjust or {}
    counts = {}

    def one(job):
        st, key = job
        cap, _, _ = P7_SRC[key]
        args = {"brands": [entity(st, "kw")], "limit": 1}
        if key == "reddit" and country:
            args["country"] = [country]
        try:
            r = run.ah("ahrefs_brand_radar." + cap, args)
            return job, int(r.get("count", r.get("total_results")) or 0)
        except ConnectorError as e:
            run.notes.append(f"P7 {key} failed for {st['name']}: {str(e)[:100]}")
            return job, None
    with cf.ThreadPoolExecutor(4) as ex:
        for (st, key), n in ex.map(one, [(st, k) for st in sites for k in P7_SRC]):
            counts[(st["idx"], key)] = n
    raw_counts = dict(counts)
    for (i, key), n in list(counts.items()):
        if n is not None and i in adjust:
            counts[(i, key)] = round(n * adjust[i])
    keep = [k for k in P7_SRC if max((counts.get((s["idx"], k)) or 0) for s in sites) >= 20]
    tw = sum(P7_SRC[k][2] for k in keep)
    out = {}
    for st in sites:
        c = {k: counts.get((st["idx"], k)) for k in P7_SRC}
        score = sum(P7_SRC[k][2] * fl(c[k] or 0, P7_SRC[k][1]) for k in keep) / tw if keep else None
        out[st["idx"]] = {"score": score, "counts": c, "sources_used": keep,
                          "raw_counts": {k: raw_counts.get((st["idx"], k)) for k in P7_SRC},
                          "adjusted_by": adjust.get(st["idx"])}
    return out


# ---------- main --------------------------------------------------------------
def score_submission(sid: int, who: str = "system", snap_id: int | None = None) -> int:
    meta, sites = load_sites(sid)
    country, cnote = pick_country(meta)
    with session_scope() as s:
        if snap_id:
            sn = s.get(AssSnapshot, snap_id)
        else:
            sn = AssSnapshot(submission_id=sid, started_by=who)
            s.add(sn)
            s.flush()
        sn.country, sn.country_note, sn.status = country, cnote, "running"
        snap_id = sn.id
    run = Run(snap_id)
    try:
        result = _score(run, meta, sites, country, cnote)
        with session_scope() as s:
            sn = s.get(AssSnapshot, snap_id)
            sn.status, sn.result, sn.finished_at, sn.step = "done", result, datetime.utcnow(), "Done"
            sn.ahrefs_calls, sn.ahrefs_cached, sn.llm_calls, sn.llm_cost = run.calls, run.cached, run.llm_calls, round(run.llm_cost, 4)
    except Exception as e:  # noqa: BLE001
        with session_scope() as s:
            sn = s.get(AssSnapshot, snap_id)
            sn.status, sn.error, sn.finished_at = "error", (str(e) + "\n" + traceback.format_exc())[-3000:], datetime.utcnow()
            sn.ahrefs_calls, sn.ahrefs_cached, sn.llm_calls, sn.llm_cost = run.calls, run.cached, run.llm_calls, round(run.llm_cost, 4)
        raise
    return snap_id


def _score(run: Run, meta, sites, country, cnote):
    N = len(sites)
    run.step(f"P1: counting AI mentions for {N} sites")
    cnt = p1_counts(run, sites, country)

    run.step("Fetching answer pools (200 per site and platform)")
    pool = fetch_pools(run, sites, country, meta)
    with session_scope() as s:
        objs = [AssAnswer(snapshot_id=run.snap_id, resp_hash=resp_hash(r.get("response")), **r) for r in pool]
        s.add_all(objs)
        s.flush()
        ids = [o.id for o in objs]
    run.step(f"Reading {len(pool)} AI answers with the LLM")
    ext = extract_all(run, sites, pool, _previous_readings(meta["sid"], sites))
    with session_scope() as s:
        for i, e in zip(ids, ext):
            s.get(AssAnswer, i).extract = e
    for r, e, aid in zip(pool, ext, ids):
        r["extract"] = e
        r["_aid"] = aid

    # subject answers per site
    subj = collections.defaultdict(list)
    for r in pool:
        e = r["extract"]
        if r["source"] != "custom" and e.get("mentioned") and e.get("is_target") is not False and e.get("subject") is not False:
            subj[r["site_idx"]].append(r)
    sub_n = {(i, p): sum(1 for r in subj[i] if r["platform"] == p) for i in range(N) for p in PLATFORMS}
    # precision: share of a site's pool answers that are really about it (name match can hit other things)
    prec, prec_flag = {}, {}
    for i in range(N):
        for p in PLATFORMS:
            pr = [r for r in pool if r["site_idx"] == i and r["platform"] == p and r["source"] != "custom"]
            ok = sum(1 for r in pr if r["extract"].get("mentioned") and r["extract"].get("is_target") is not False)
            prec[(i, p)] = (ok / len(pr)) if len(pr) >= 20 else None
        vals = [v for v in (prec[(i, p)] for p in PLATFORMS) if v is not None]
        prec_flag[i] = (sum(vals) / len(vals)) if vals and min(vals) < 0.7 else None
    raw_cnt = dict(cnt)
    cnt = {k: (v * prec[k] if prec.get(k) is not None else v) for k, v in cnt.items()}

    # ---- P1
    tot = {p: sum(cnt.get((i, p), 0) for i in range(N)) for p in PLATFORMS}
    use = [p for p in PLATFORMS if tot[p] >= 30] or [p for p in PLATFORMS if tot[p] > 0]
    p1_flag = ""
    if not use:
        use = list(PLATFORMS)   # no mentions anywhere: every share is 0
    elif len(use) == 1:
        p1_flag = f"Based on {PLATFORM_LABEL[use[0]]} only (the other platform has too few mentions for the set)"
    sov = {i: sum(cnt.get((i, p), 0) / tot[p] for p in use if tot[p]) / len(use) for i in range(N)}
    mx = max(sov.values()) or 0
    # small-sample guard (14 Dec, owner decision): fewer than 15 subject answers scales P1 and P2 down, for every brand in the set
    gA = {i: min(1.0, sum(sub_n[(i, p)] for p in PLATFORMS) / 15) for i in range(N)}
    P1 = {i: (min(100, sov[i] / mx * 100) * gA[i] if mx else 0.0) for i in range(N)}

    # ---- P2
    P2, p2_detail = p2_block(subj, N, gA)

    # ---- P3
    run.step("P3: tagging key-question answers")
    p3 = {}
    for st in sites:
        cells = {p: rows for p, rows in p3_cells(subj[st["idx"]]).items() if len(rows) >= 15}
        if not cells:
            p3[st["idx"]] = {"raw": None, "platforms": [], "cells": {}}
            continue
        g = p3_site(run, st, cells)
        counted = [(k, c["agree"]) for k, c in g["cells"].items() if c.get("agree") is not None and c["n"] >= 10]
        qs = {k.split("|")[1] for k, _ in counted}
        p3[st["idx"]] = {"raw": (sum(a for _, a in counted) / len(counted)) if counted and len(qs) >= 2 else None,
                         "platforms": list(cells), "cells": g["cells"]}
    zero_ans = {i: sum(sub_n[(i, p)] for p in PLATFORMS) == 0 for i in range(N)}
    p3_drop = p3[0]["raw"] is None and not zero_ans[0]
    ok3 = [v["raw"] for v in p3.values() if v["raw"] is not None]
    mx3 = max(ok3) if ok3 else 0
    P3 = {}
    for i in range(N):
        if p3_drop:
            P3[i] = None
        elif zero_ans[i]:
            P3[i] = 0.0     # no subject answers at all: a real zero (custom-prompt answers are not scored)
        elif p3[i]["raw"] is None or not mx3:
            P3[i] = None
        else:
            P3[i] = p3[i]["raw"] / mx3 * 100
    # custom-prompt facts for a thin brand (shown, not scored — round 12)
    cp_facts = None
    cprows = [r for r in pool if r["source"] == "custom" and r["site_idx"] == 0]
    if cprows:
        cp_facts = [{"platform": r["platform"], "question": r["question"],
                     "what_it_does": r["extract"].get("q1_what_it_does"), "pricing": r["extract"].get("q6_pricing")}
                    for r in cprows[:10]]

    run.step("P4: branded search demand")
    try:
        p4 = pillar_p4(run, sites, country)
    except ConnectorError as e:
        run.notes.append(f"P4 failed: {str(e)[:150]}")
        p4 = {i: {"score": None} for i in range(N)}
    lead4 = max((v.get("volume") or 0) for v in p4.values())
    if lead4 < 100:
        p4 = {i: {**v, "score": None} for i, v in p4.items()}
        run.notes.append("P4 low data: the leader has fewer than 100 branded searches a month in this country")
    run.step("P5: Site Audit")
    p5 = pillar_p5(run, meta)
    run.step("P6: AI + direct traffic")
    p6 = pillar_p6(run, sites, country)
    run.step("P7: web, Reddit and YouTube mentions")
    from applications import _ai_search_score_p7sample as p7s   # sample-precision P7 (15 Dec); lazy import (module imports this one)
    p7 = p7s.p7_block(run, meta["sid"], sites, country, {i: v for i, v in prec_flag.items() if v is not None})

    # ---- overall
    run.step("Scoring")
    sites_out = []
    for st in sites:
        i = st["idx"]
        P = {"P1": P1[i], "P2": P2[i], "P3": P3[i], "P4": p4[i].get("score"),
             "P5": p5.get("score") if i == 0 else None, "P6": p6[i].get("score"), "P7": p7[i].get("score")}
        avail = {k: v for k, v in P.items() if v is not None}
        wsum = sum(WEIGHTS[k] for k in avail)
        overall = sum(v * WEIGHTS[k] for k, v in avail.items()) / wsum if wsum else None
        base_w = sum(w for k, w in WEIGHTS.items() if i == 0 or k != "P5")
        cov = wsum / base_w if base_w else 0
        flags = []
        n_sub = sub_n[(i, "chatgpt")] + sub_n[(i, "aio")]
        if n_sub == 0:
            flags.append("Low data: no AI answers describe this brand, so the AI-answer pillars (share of voice, recommended, consistency) score 0")
        elif sub_n[(i, "chatgpt")] < 5 and sub_n[(i, "aio")] < 5:
            flags.append(f"Low data: only {n_sub} AI answer{'s' if n_sub != 1 else ''} describe this brand, so treat the score with care")
        if (sub_n[(i, "chatgpt")] == 0) != (sub_n[(i, "aio")] == 0):
            flags.append("Single platform: AI answers on only one of ChatGPT / AI Overviews")
        if prec_flag[i] is not None:
            flags.append(f"Ambiguous name: only {round(prec_flag[i]*100)}% of the AI answers matching '{', '.join(st['keywords'])}' are about this site. "
                         "Mention counts (P1) were scaled down by that share; add a specific search name or a context word at cleanup")
        if p2_detail[i]["n"] < 10:
            flags.append(f"P2 thin ({p2_detail[i]['n']} labelled answers)")
        if p6[i].get("ai_12m") == 0:
            flags.append("0 AI-channel visits in the last 12 months")
        publishable = overall is not None
        sites_out.append({
            "idx": i, "role": st["role"], "name": st["name"], "domain": st["domain"], "keywords": st["keywords"],
            "pillars": P, "overall": overall if publishable else None, "overall_raw": overall,
            "grade": grade(overall) if publishable else None, "coverage": cov, "flags": flags,
            "mentions": {p: round(cnt.get((i, p), 0)) for p in PLATFORMS},
            "mentions_raw": {p: raw_cnt.get((i, p), 0) for p in PLATFORMS},
            "precision": {p: prec[(i, p)] for p in PLATFORMS}, "ambiguous_auto": prec_flag[i],
            "subject_answers": {p: sub_n[(i, p)] for p in PLATFORMS},
            "pool": {p: sum(1 for r in pool if r["site_idx"] == i and r["platform"] == p and r["source"] != "custom") for p in PLATFORMS},
            "p1": {"share": sov[i]}, "p2": p2_detail[i],
            "p3": {"raw": p3[i]["raw"], "platforms": p3[i]["platforms"], "cells": p3[i]["cells"]},
            "p4": p4[i], "p6": p6[i], "p7": p7[i], "p5": p5 if i == 0 else None,
        })
    set_msgs = []
    for k in ("P1", "P4", "P6", "P7"):
        vals = [s["pillars"][k] for s in sites_out if s["pillars"][k] is not None]
        if vals and max(vals) < 40:
            set_msgs.append(f"{k} is low for every brand in this set (all under 40)")
    ovs = [s["overall"] for s in sites_out if s["overall"] is not None]
    if ovs and max(ovs) < 40:
        set_msgs.append("Visibility is low for every brand in this set")
    if all((s["p6"].get("ai_12m") or 0) == 0 for s in sites_out):
        set_msgs.append("No AI-channel visits for any brand in this set: P6 measures direct visits only")
    if p3_drop:
        set_msgs.append("P3 left out for the whole set: the brand has fewer than 15 subject answers on both platforms")
    if p1_flag:
        set_msgs.append(p1_flag)
    return {"country": country, "country_note": cnote, "weights": WEIGHTS, "sites": sites_out,
            "set_messages": set_msgs, "notes": run.notes, "custom_prompt_facts": cp_facts,
            "p1_totals": tot, "p1_platforms_used": use, "generated_at": datetime.utcnow().isoformat(timespec="seconds"),
            "method": "Stage 2 spec + Stage 4 v4 calibration + rounds 14–22 (13 Dec build)"}



if __name__ == "__main__":
    # Do NOT run this file directly (`python -m applications._ai_search_score_scoring`): it would be loaded twice (as __main__
    # and again by a lazy import elsewhere) and every table would be declared twice on the shared Base:
    # "Table 'ass_snapshots' is already defined". Use the CLI: python -m applications.cli score ...
    raise SystemExit("Use: python -m applications.cli score ...")
