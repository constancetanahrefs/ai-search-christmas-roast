"""AI Search Score — enrichment step (14 Dec). Fills the report's "Not in this run" modules for an existing DONE snapshot.

Separate from the scoring module (which is untouched; scores never change here). Reuses scoring's cached Ahrefs helper
(`Run.ah`: identical args on the same UTC day are reused) with a NEGATIVE snapshot id, so the raw responses stay out of
the report's per-snapshot lookups. Results go to `ass_snapshot_extras` (snapshot_id, module, data, source_call).

Run:  python3 -m applications.cli enrich <snapshot_id> [module ...]   (from the repo root)
"""
from __future__ import annotations

import collections
import concurrent.futures as cf
import json
import re
import sys
import traceback
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

from sqlalchemy import JSON, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.connectors import ConnectorError
from src.db import Base, engine, session_scope
from src.llm import console_openai_client

from applications import _ai_search_score_scoring as sc

MODULES = ["p1_topics", "p1_cited_domains", "p2_sentiment", "p2_recfor", "p2_pages", "p3_drift", "p4_keywords", "p4_keywords_full",
           "p5_issues", "p5_full", "p6_traffic", "p7_mentions", "p1_answer_topics"]
RUN_KEY = "_run"
TAXONOMY = ["Article", "Landing page", "Listing", "Tool", "Site page", "Document", "Video", "User content", "Other"]


class AssSnapshotExtra(Base):
    """Enrichment data per snapshot and report module."""
    __tablename__ = "ass_snapshot_extras"
    __table_args__ = (UniqueConstraint("snapshot_id", "module", name="uq_ass_extra"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(Integer, index=True)
    module: Mapped[str] = mapped_column(String(40))
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    source_call: Mapped[str] = mapped_column(String(400), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


def ensure_table():
    Base.metadata.create_all(bind=engine, tables=[AssSnapshotExtra.__table__])


def load_extras(snap_id: int) -> dict:
    with session_scope() as s:
        return {r.module: r.data for r in s.query(AssSnapshotExtra).filter_by(snapshot_id=snap_id).all()}


def put(snap_id: int, module: str, data: dict, source: str = ""):
    with session_scope() as s:
        s.query(AssSnapshotExtra).filter_by(snapshot_id=snap_id, module=module).delete()
        s.add(AssSnapshotExtra(snapshot_id=snap_id, module=module, data=data, source_call=source[:400]))


def run_status(snap_id: int) -> dict:
    return load_extras(snap_id).get(RUN_KEY) or {}


# ---------- helpers -----------------------------------------------------------
class ERun(sc.Run):
    """Scoring's Run with a negative snapshot id: shared day cache, raw responses kept apart from the scoring rows."""

    def __init__(self, snap_id):
        super().__init__(-snap_id)
        self.real = snap_id
        self.state = {"status": "running", "step": "Starting", "started": datetime.utcnow().isoformat(timespec="seconds"), "errors": {}}

    def step(self, txt):
        self.state.update(step=txt, calls=self.calls, cached=self.cached, llm_calls=self.llm_calls, llm_cost=round(self.llm_cost, 4))
        put(self.real, RUN_KEY, self.state)
        print(f"[{datetime.utcnow():%H:%M:%S}] {txt}", flush=True)

    def try_ah(self, cap, args, timeout=150):
        try:
            return self.ah(cap, args, timeout)
        except ConnectorError as e:
            self.notes.append(str(e)[:200])
            return None


def dom(u):
    try:
        u = u if "//" in u else "//" + u
        return urlparse(u).netloc.lower().removeprefix("www.")
    except Exception:  # noqa: BLE001
        return ""


def embed(texts):
    import numpy as np
    cl = console_openai_client(sc.APP_SLUG)
    vs = []
    for i in range(0, len(texts), 300):
        r = cl.embeddings.create(model=__import__("config").EMBED_MODEL, input=[t[:300] for t in texts[i:i + 300]])
        vs += [d.embedding for d in r.data]
    m = np.array(vs, dtype="float32")
    return m / (np.linalg.norm(m, axis=1, keepdims=True) + 1e-9)


def ent_groups(st):
    return {"keywords": st["keywords"], "urls_groups": [{"mode": "subdomains", "urls": [st["domain"]]}]}


def ent_urls(st):
    return {"keywords": st["keywords"], "urls": [st["domain"]]}


def ctx_for(snap_id: int):
    with session_scope() as s:
        sn = s.get(sc.AssSnapshot, snap_id)
        if not sn or sn.status != "done" or not (sn.result or {}).get("sites"):
            raise RuntimeError(f"snapshot {snap_id} is not a done snapshot")
        sid, country, res = sn.submission_id, sn.country or "", sn.result
    meta, cur = sc.load_sites(sid)
    by_dom = {x["domain"]: x for x in cur}
    sites = []
    for r in res["sites"]:
        x = by_dom.get(r["domain"], {})
        sites.append({"idx": r["idx"], "role": r["role"], "name": r["name"], "domain": r["domain"], "keywords": r["keywords"],
                      "ambiguous": bool(x.get("ambiguous")), "category": x.get("category", "")})
    return sid, meta, sites, country, res


def jclean(t):
    return re.sub(r"#####/?AHREFS-HIGHLIGHT#####|\*\*|!\[\]\([^)]*\)|\[\]\(#\w+\)", "", t or "").strip()


# ---------- P1 topics + cited domains ----------------------------------------
TOPIC_SYS = """You group Brand Radar topics (search keywords) for one industry into 8-12 INDUSTRY TOPICS. Topics are short (1-3 words), specific to the industry (e.g. "pricing", "email automation", "integrations"), and merge near-duplicates and brand-name topics of competitors into the topic they are about. Return JSON only: {"topics":[{"name":"...","members":[<index>,...]}]}. Every listed index must be in exactly one topic; use a topic named "other" for anything that fits nowhere."""


def _entity_idx(me, sites):
    kw = [str(k).lower() for k in me.get("keywords") or []]
    urls = [u.lower() for g in me.get("urls_groups") or [] for u in g.get("urls") or []]
    for st in sites:
        if [k.lower() for k in st["keywords"]] == kw and (not urls or st["domain"].lower() in urls):
            return st["idx"]
    for st in sites:
        if st["domain"].lower() in urls:
            return st["idx"]
    return None


POOL_TOPIC_SYS = """You group the questions people ask AI assistants about ONE industry into 8-12 INDUSTRY TOPICS (e.g. "pricing", "how to choose a provider", "safety", "alternatives"). Topics are short (1-3 words), specific to the industry, mutually distinct, and cover most of the questions. Look at the questions and the answer snippets. Return JSON only: {"topics":["name",...]}. Do not include "other"."""
POOL_ASSIGN_SYS = """Assign each numbered AI question (with the start of one answer) to exactly ONE of the given industry topics, by what the QUESTION is about. If none fits, use "other". Return JSON only: {"items":{"<n>":"<exact topic name or other>",...}}."""
THIN_MIN = 10  # a topic with fewer answers than this (all brands) is "thin"


def _subject(x):
    return bool(x.get("mentioned")) and x.get("is_target") is not False and x.get("subject") is not False


def m_p1_topics(run: ERun, ctx):
    """Topics from the STORED answer pool (same 200-per-brand-and-platform sample as the rest of the report), not the full index."""
    sid, meta, sites, country, res = ctx
    import random
    with session_scope() as s:
        rows = [(a.id, a.site_idx, a.platform, a.question or "", jclean(a.response)[:260], a.extract or {}, a.search_volume or 0)
                for a in s.query(sc.AssAnswer).filter(sc.AssAnswer.snapshot_id == run.real, sc.AssAnswer.source != "custom").all()]
    if not rows:
        return {"topics": [], "note": "No stored answers for this snapshot"}
    subj = [r for r in rows if _subject(r[5])]
    if len(subj) < 10:
        return {"topics": [], "note": f"Only {len(subj)} stored answers name a brand as subject; not enough to build topics"}
    # unique questions (volume-weighted order), one answer snippet each
    uq = {}
    for r in sorted(rows, key=lambda r: -r[6]):
        k = r[3].strip().lower()
        if k and k not in uq:
            uq[k] = (r[3].strip()[:110], r[4][:160])
    keys = list(uq)
    rnd = random.Random(sid)
    samp = keys if len(keys) <= 220 else rnd.sample(keys, 220)
    user = "QUESTIONS:\n" + "\n".join(f"- {uq[k][0]} || {uq[k][1][:110]}" for k in samp)
    j = run.llm_json(POOL_TOPIC_SYS, user, max_tokens=800)
    names = []
    for t in j.get("topics") or []:
        t = (t.get("name") if isinstance(t, dict) else str(t)).strip()[:40]
        if t and t.lower() != "other" and t.lower() not in [n.lower() for n in names]:
            names.append(t)
    if len(names) < 3:
        raise RuntimeError("topic derivation returned too few topics: " + str(j.get("_error", ""))[:150])
    names = names[:12]
    lower = {n.lower(): n for n in names}
    head = "TOPICS:\n" + "\n".join(f"- {n}" for n in names) + "\n- other\n\n"
    qa = {}

    def batch(chunk):
        u = head + "\n".join(f"[{i}] QUESTION: {uq[k][0]}\nANSWER: {uq[k][1]}" for i, k in enumerate(chunk))
        return chunk, run.llm_json(POOL_ASSIGN_SYS, u, max_tokens=1500).get("items") or {}
    chunks = [keys[i:i + 60] for i in range(0, len(keys), 60)]
    with cf.ThreadPoolExecutor(4) as ex:
        for chunk, items in ex.map(batch, chunks):
            for i, k in enumerate(chunk):
                v = str(items.get(str(i)) or "").strip()
                qa[k] = lower.get(v.lower(), "other")
    assign = {str(r[0]): qa.get(r[3].strip().lower(), "other") for r in rows}
    n_all = len(sites)
    out = []
    for nm in names:
        def cnt(plats):
            by = {k: 0 for k in range(n_all)}
            for r in subj:
                if r[2] in plats and qa.get(r[3].strip().lower()) == nm and r[1] in by:
                    by[r[1]] += 1
            tot = sum(by.values())
            return {"total": tot, "by_site": {str(k): v for k, v in by.items()},
                    "shares": {str(k): (v / tot if tot else 0.0) for k, v in by.items()}, "thin": tot < THIN_MIN}
        allp = cnt({"chatgpt", "aio"})
        if not allp["total"]:
            continue
        allp["name"] = nm
        allp["plat"] = {p: cnt({p}) for p in ("chatgpt", "aio")}
        allp["examples"] = [uq[k][0] for k in keys if qa.get(k) == nm][:5]
        out.append(allp)
    out.sort(key=lambda t: -t["total"])

    def weak_of(get):
        w = []
        for t in out:
            d = get(t)
            if d["thin"] or not d["total"]:
                continue
            lead = max(d["shares"].values())
            if lead > 0 and d["shares"]["0"] < 0.5 * lead:
                w.append(t["name"])
        return w
    weak_plat = {p: weak_of(lambda t, p=p: t["plat"][p]) for p in ("chatgpt", "aio")}
    put(run.real, "p1_answer_topics", {"topics": {k: v for k, v in assign.items()}, "n": len(rows), "names": [t["name"] for t in out],
                                       "pool_based": True}, "LLM over stored answer pool (same assignment as p1_topics)")
    return {"topics": out, "weak": weak_of(lambda t: t)[:6], "weak_by_platform": weak_plat, "pool_based": True,
            "n_answers": len(subj), "n_questions": len(keys), "thin_min": THIN_MIN, "country": country}


def m_p1_cited_domains(run: ERun, ctx, extras):
    sid, meta, sites, country, res = ctx
    tp = (extras.get("p1_topics") or {})
    weak = [t for t in tp.get("topics", []) if t["name"] in (tp.get("weak") or [])]
    own = {s["domain"].lower().removeprefix("www.") for s in sites}
    tmap = (extras.get("p1_answer_topics") or {}).get("topics") or {}
    out, covered = {}, []
    if weak and tmap:
        with session_scope() as s:
            qrows = [(a.question, a.search_volume or 0, str(a.id)) for a in
                     s.query(sc.AssAnswer).filter(sc.AssAnswer.snapshot_id == run.real, sc.AssAnswer.source != "custom").all()]
    for t in weak[:2]:
        qs, seen = [], set()
        for q, v, i in sorted((x for x in qrows if tmap.get(x[2]) == t["name"]), key=lambda x: -x[1]) if weak and tmap else []:
            k = q.strip().lower()
            if k and k not in seen and len(q) <= 160:
                seen.add(k)
                qs.append(q.strip())
            if len(qs) >= 10:
                break
        if not qs:
            continue
        args = {"models": ["chatgpt", "google_aio"], "country": [country] if country else [], "limit": 30,
                "brands": [ent_urls(sites[0])], "competitors": [ent_urls(s) for s in sites[1:]],
                "filters": {"text_filter": [{"where": "query", "op": "contains", "terms": qs, "terms_match": "any"}]}}
        r = run.try_ah("ahrefs_brand_radar.cited_domains", args, 150)
        rows = []
        for x in (r or {}).get("records") or []:
            d = dom(x.get("url") or x.get("domain") or "")
            if not d or d in own:
                continue
            rows.append({"domain": d, "responses": x.get("responses"), "pages": x.get("pages"), "dr": x.get("domain_rating")})
        out[t["name"]] = rows[:5]
        covered.append(t["name"])
    return {"by_topic": out, "weak_covered": covered, "based_on": "the topic's most-searched stored questions"}


# ---------- P2 sentiment, recommended-for, page type/topic --------------------
def m_p2_sentiment(run: ERun, ctx):
    sid, meta, sites, country, res = ctx
    out = {}
    for plat, model in (("chatgpt", "chatgpt"), ("aio", "google_ai_overviews")):
        args = {"report": {"brands": [sc.entity(sites[0])], "competitors": [sc.entity(s) for s in sites[1:]]},
                "filters": {"country": [country] if country else [], "models": [model], "date": "latest"}}
        r = run.ah("ahrefs_brand_radar.brand_sentiment_by_brand", args)
        rows = (r.get("brands") or []) + (r.get("competitors") or [])
        out[plat] = {str(i): {k: row.get(k) for k in ("mentioned", "positive", "negative", "neutral")} for i, row in enumerate(rows)}
    return out


REC_SYS = """For each numbered AI answer, say in 2-5 words what the named brand is RECOMMENDED FOR (e.g. "small business call centers", "AI-powered dialing", "low-cost VoIP plans"), using only the answer text. If it does not say, use "not stated". Return JSON only: {"items":{"<n>":"<phrase>",...}}."""
REC_GRP = """Group these short "recommended for" phrases by meaning and return the 3 biggest groups: {"top":[{"label":"<neutral 2-6 words>","ids":[<phrase id>,...]},...]}. Ignore "not stated"."""


def m_p2_recfor(run: ERun, ctx):
    sid, meta, sites, country, res = ctx
    out = {}
    for st in sites:
        rows = []
        with session_scope() as s:
            q = (s.query(sc.AssAnswer).filter(sc.AssAnswer.snapshot_id == run.real, sc.AssAnswer.site_idx == st["idx"],
                                              sc.AssAnswer.source != "custom").order_by(sc.AssAnswer.search_volume.desc()))
            for a in q.all():
                e = a.extract or {}
                if e.get("mentioned") and e.get("is_target") is not False and e.get("subject") is not False and sc.LABEL3.get(e.get("label")) == "recommended":
                    t = jclean(a.response)
                    low = t.lower()
                    pos = min([p for p in (low.find(k.lower()) for k in st["keywords"]) if p >= 0] or [0])
                    rows.append((a.question[:150], t[max(0, pos - 150):pos + 450], a.platform))
                if len(rows) >= 40:
                    break
        if len(rows) < 5:
            out[str(st["idx"])] = {"n": len(rows), "top": [], "note": "fewer than 5 recommended answers"}
            continue
        phrases = {}

        def batch(chunk):
            user = f"BRAND: {st['name']}\n" + "\n".join(f"[{i}] QUESTION: {q}\nANSWER: {t}" for i, (q, t, _) in chunk)
            return run.llm_json(REC_SYS, user, max_tokens=1200).get("items") or {}
        chunks = [list(enumerate(rows))[i:i + 20] for i in range(0, len(rows), 20)]
        with cf.ThreadPoolExecutor(4) as ex:
            for r in ex.map(batch, chunks):
                phrases.update({k: v for k, v in r.items() if isinstance(v, str)})
        phrases = {k: v for k, v in phrases.items() if v.strip().lower() not in ("not stated", "")}
        if len(phrases) < 3:
            out[str(st["idx"])] = {"n": len(rows), "top": [], "note": "answers do not say what it is recommended for"}
            continue
        top = []
        for _try in range(3):   # the model sometimes returns an empty / malformed group list: retry
            j = run.llm_json(REC_GRP, "\n".join(f"{k}: {v}" for k, v in phrases.items()), max_tokens=800)
            for g in (j.get("top") or [])[:3]:
                ids = [i for i in (g.get("ids") or []) if str(i) in phrases]
                if ids and g.get("label"):
                    top.append({"label": str(g.get("label", ""))[:60], "n": len(ids)})
            if top:
                break
        out[str(st["idx"])] = {"n": len(rows), "labelled": len(phrases), "top": top}
    return out

# ---------- per-answer industry topic (for the CSV export) --------------------
ANS_TOPIC_SYS = """Assign each numbered AI answer (question + start of the answer) to ONE of the given industry topics, by what the QUESTION is about. If none fits, use "other". Return JSON only: {"items":{"<n>":"<exact topic name or other>",...}}."""


def m_p1_answer_topics(run: ERun, ctx, extras=None):
    """{answer_id: topic} for every stored non-custom answer, using the snapshot's p1_topics names. LLM assignment of the stored pool."""
    extras = extras if extras is not None else load_extras(run.real)
    if (extras.get("p1_topics") or {}).get("pool_based") and (extras.get("p1_answer_topics") or {}).get("pool_based"):
        return extras["p1_answer_topics"]   # same assignment as the topic table (written by m_p1_topics)
    names = [t["name"] for t in ((extras.get("p1_topics") or {}).get("topics") or [])]
    if not names:
        return {"topics": {}, "note": "no p1_topics for this snapshot"}
    with session_scope() as s:
        rows = [(a.id, a.question[:160], jclean(a.response)[:300]) for a in
                s.query(sc.AssAnswer).filter(sc.AssAnswer.snapshot_id == run.real, sc.AssAnswer.source != "custom").all()]
    lower = {n.lower(): n for n in names}
    out = {}
    head = "TOPICS:\n" + "\n".join(f"- {n}" for n in names) + "\n- other\n\n"

    def batch(chunk):
        user = head + "\n".join(f"[{i}] QUESTION: {q}\nANSWER: {t}" for i, (_, q, t) in enumerate(chunk))
        return chunk, run.llm_json(ANS_TOPIC_SYS, user, max_tokens=1500).get("items") or {}
    chunks = [rows[i:i + 50] for i in range(0, len(rows), 50)]
    with cf.ThreadPoolExecutor(4) as ex:
        for chunk, items in ex.map(batch, chunks):
            for i, (aid, _, _) in enumerate(chunk):
                v = str(items.get(str(i)) or "").strip()
                out[str(aid)] = lower.get(v.lower(), "other") if v else ""
    return {"topics": {k: v for k, v in out.items() if v}, "n": len(rows), "names": names}


def run_answer_topics(snap_id: int) -> dict:
    """Only this module; does not touch the shared _run status row (safe next to other enrichment)."""
    ensure_table()
    ctx = ctx_for(snap_id)
    run = ERun(snap_id)
    d = m_p1_answer_topics(run, ctx)
    put(snap_id, "p1_answer_topics", d, "LLM over stored answers + p1_topics")
    return {"snap": snap_id, "n": len(d.get("topics", {})), "llm_calls": run.llm_calls, "cost": round(run.llm_cost, 4)}


PAGE_SYS = """Give each cited web page a short topic (1-3 words, about what the page covers, in English). Return JSON only: {"topics":{"<n>":"<topic>",...}}."""


def top_type(pt):
    try:
        d = json.loads(pt) if isinstance(pt, str) else (pt or {})
    except Exception:  # noqa: BLE001
        return None
    if not d:
        return None
    k = max(d, key=lambda x: (d[x], x.count("/")))
    deep = [x for x in d if d[x] == d[k]]
    return max(deep, key=lambda x: x.count("/")).strip("/").replace("_", " ")


def m_p2_pages(run: ERun, ctx, snap_id):
    from applications import _ai_search_score_report as rr
    sid, meta, sites, country, res = ctx
    from src.db import db_session
    c = rr.build_ctx(sid, snap_id)
    cp = rr.cited_pages(c) if c else None
    pages = (cp or {}).get("pages") or []
    if not pages:
        return {"pages": {}, "note": "no cited pages in the stored answers"}
    urls = [p["url"] for p in pages]
    types = {}

    def ptype(u):   # multi-URL url_is returns nothing upstream: one call per page, both platforms at once
        args = {"models": ["chatgpt", "google_aio"], "country": [country] if country else [], "limit": 5,
                "competitors": [{"keywords": s["keywords"], "urls_groups": [{"mode": "subdomains", "urls": [s["domain"]]}]} for s in sites[1:]],
                "filters": {"url_match": "exact", "url_is": [u]}}
        r = run.try_ah("ahrefs_brand_radar.cited_pages", args)
        for x in (r or {}).get("records") or []:
            t = top_type(x.get("page_types"))
            if t:
                return u, t
        return u, None
    with cf.ThreadPoolExecutor(3) as ex:
        for u, t in ex.map(ptype, urls):
            if t:
                types[u] = t
    user = "\n".join(f"{i}: {p['title'][:90]} | {p['url'][:100]} | e.g. {p['answers'][0]['question'][:80] if p['answers'] else ''}" for i, p in enumerate(pages))
    tj = (run.llm_json(PAGE_SYS, user, max_tokens=700).get("topics") or {})
    out = {}
    for i, p in enumerate(pages):
        u = urlparse(p["url"])
        out[p["url"]] = {"type": types.get(p["url"]), "topic": tj.get(str(i))}
    return {"pages": out}


# ---------- P3 drift ----------------------------------------------------------
JUDGE_SYS = """Two consensus answers to the same question about a brand, from AI answers 6 months ago and now. Say whether the MEANING changed (different facts), not the wording. Return JSON only: {"changed":true|false}."""
Q3 = [("q1_what_it_does", "single"), ("q2_products", "list"), ("q6_pricing", "single")]


def _vals(e, q, kind):
    v = e.get(q)
    if kind == "single":
        return [] if sc.NS(v) else [str(v)[:200]]
    return [str(x)[:120] for x in (v or []) if not sc.NS(x)] if isinstance(v, list) else []


def _consensus(groups_per_answer, kind):
    ans = [a for a in groups_per_answer if a]
    n = len(ans)
    if not n:
        return None
    if kind == "single":
        c = collections.Counter(a[0] for a in ans)
        return {"n": n, "agree": c.most_common(1)[0][1] / n, "top": [g for g, _ in c.most_common(1)]}
    appear = collections.Counter(x for a in ans for x in set(a))
    cons = {x for x, cn in appear.items() if cn / n >= 0.2}
    return {"n": n, "agree": sum(sum(1 for x in a if x in cons) / len(a) for a in ans) / n,
            "top": [g for g, _ in appear.most_common(3)]}


def m_p3_drift(run: ERun, ctx):
    import numpy as np
    sid, meta, sites, country, res = ctx
    st = sites[0]
    old_day = (date.today() - timedelta(days=183)).isoformat()
    out = {"old_date": old_day, "platforms": {}}
    b = res["sites"][0]
    for plat, models in sc.PLATFORMS.items():
        info = {"status": "ok"}
        out["platforms"][plat] = info
        if (b.get("subject_answers") or {}).get(plat, 0) < 15:
            info.update(status="not_enough_data", reason="Fewer than 15 current answers describe the brand on this platform")
            continue
        rows = []
        for m in models:
            args = {"pagination": {"limit": 50, "offset": 0},
                    "filters": {"country": [country] if country else [], "models": [m], "date": old_day, "text_filter": sc.mention_filter(st)},
                    "sort_by": "search_volume", "report": {"brands": [sc.entity(st)], "competitors": [], "niche": []}}
            r = run.try_ah("ahrefs_brand_radar.ai_responses_results", args, 180)
            for x in (r or {}).get("records") or []:
                rows.append(dict(site_idx=0, platform=plat, source=m, question=x.get("question") or "", response=x.get("response") or "",
                                 search_volume=int(float(x.get("search_volume") or 0))))
        seen, old = set(), []
        for r in sorted(rows, key=lambda r: -r["search_volume"]):
            k = r["question"].strip().lower()
            if k not in seen:
                seen.add(k)
                old.append(r)
        old = old[:50]
        ext = sc.extract_all(run, sites, old)
        for r, e in zip(old, ext):
            r["extract"] = e
        old = [r for r in old if r["extract"].get("mentioned") and r["extract"].get("is_target") is not False and r["extract"].get("subject") is not False]
        with session_scope() as s:
            now = [(a.question, a.extract) for a in s.query(sc.AssAnswer).filter(sc.AssAnswer.snapshot_id == run.real, sc.AssAnswer.site_idx == 0,
                                                                                 sc.AssAnswer.platform == plat).order_by(sc.AssAnswer.search_volume.desc()).all()
                   if (a.extract or {}).get("mentioned") and a.extract.get("is_target") is not False and a.extract.get("subject") is not False][:50]
        info.update(older_n=len(old), now_n=len(now), custom_in_now=True)  # 14 Dec: custom-prompt answers count on the "now" side only
        if len(old) < 15:
            info.update(status="not_enough_data", reason=f"Only {len(old)} answers about the brand from 6 months ago (need 15)")
            continue
        # semantic similarity of questions across periods: keep only questions asked in both periods
        vo, vn = embed([r["question"] for r in old]), embed([q for q, _ in now])
        sim = vo @ vn.T
        pairs, used = [], set()
        for i in np.argsort(-sim.max(axis=1)):
            j = int(sim[i].argmax())
            if sim[i, j] >= 0.80 and j not in used:
                pairs.append((int(i), j))
                used.add(j)
        info["matched_questions"] = len(pairs)
        if len(pairs) < 10:
            info.update(status="not_enough_data", reason=f"Only {len(pairs)} questions are similar across the two periods (need 10): no like-for-like comparison")
            continue
        info["questions"] = {}
        for q, kind in Q3:
            items = {}
            for k, (i, j) in enumerate(pairs):
                for n_, v in enumerate(_vals(old[i]["extract"], q, kind)):
                    items[f"o|{k}|{n_}"] = v
                for n_, v in enumerate(_vals(now[j][1], q, kind)):
                    items[f"n|{k}|{n_}"] = v
            if not items:
                info["questions"][q] = {"status": "not_stated"}
                continue
            keys = list(items)[:600]
            g = run.llm_json(sc.GROUP_SYS, f"BRAND: {st['name']}\nQUESTION: {q}\n" + "\n".join(f"{k}: {items[k]}" for k in keys), max_tokens=12000)
            gr = {k: str(v) for k, v in (g.get("groups") or {}).items()}
            lab = {str(k): v for k, v in (g.get("labels") or {}).items()}
            nxt = 100000
            for k in keys:
                if k not in gr:
                    gr[k], lab[str(nxt)] = str(nxt), items[k][:60]
                    nxt += 1

            def side(p):
                per = []
                for k in range(len(pairs)):
                    per.append([gr[x] for x in (f"{p}|{k}|{n_}" for n_ in range(12)) if x in gr])
                return _consensus(per, kind)
            co, cn = side("o"), side("n")
            if not co or not cn or co["n"] < 10 or cn["n"] < 10:
                info["questions"][q] = {"status": "low_data", "n_old": co["n"] if co else 0, "n_now": cn["n"] if cn else 0}
                continue
            lo, ln = [lab.get(x, x) for x in co["top"]], [lab.get(x, x) for x in cn["top"]]
            changed = set(co["top"][:1]) != set(cn["top"][:1]) if kind == "single" else not (set(co["top"]) & set(cn["top"]))
            if changed:  # the judge decides: similar wording is not drift
                changed = bool(run.llm_json(JUDGE_SYS, f"QUESTION: {q}\n6 MONTHS AGO: {'; '.join(lo)}\nNOW: {'; '.join(ln)}", max_tokens=100).get("changed"))
            info["questions"][q] = {"status": "ok", "old": lo, "now": ln, "n_old": co["n"], "n_now": cn["n"],
                                    "agree_old": co["agree"], "agree_now": cn["agree"], "changed": changed}
    out["any_drift"] = any(q.get("changed") for p in out["platforms"].values() for q in (p.get("questions") or {}).values())
    return out


# ---------- P4 branded keywords ----------------------------------------------
def m_p4_keywords(run: ERun, ctx):
    sid, meta, sites, country, res = ctx
    st = sites[0]
    rows = {}
    for name in st["keywords"][:3]:
        args = {"country": country or "us", "limit": 20, "sort_by": "volume", "query_text": name, "brands": [{"keywords": st["keywords"], "urls_groups": [{"mode": "subdomains", "urls": [st["domain"]]}]}]}
        r = run.try_ah("ahrefs_brand_radar.search_demand_results", args, 120)
        for x in (r or {}).get("records") or []:
            if (x.get("attrs") or {}).get("branded") is False:
                continue
            rows.setdefault(x["keyword"], x)
    top = sorted(rows.values(), key=lambda x: -(x.get("volume") if country else x.get("global_volume") or 0))[:5]
    return {"keywords": [{"keyword": x["keyword"], "volume": x.get("volume") if country else x.get("global_volume"),
                          "global_volume": x.get("global_volume"), "difficulty": x.get("difficulty")} for x in top],
            "country": country or "us", "worldwide_note": "" if country else "Worldwide report: global volume shown",
            "ambiguous_note": "Ambiguous brand name: keyword list may include other meanings" if st.get("ambiguous") else ""}


# ---------- P4 keyword-level rows behind the monthly volumes ------------------
def m_p4_keywords_full(run: ERun, ctx):
    """Keyword rows (Brand Radar search_demand_results, same brand entity + country as the P4 timelines call) for every brand.
    P4 itself uses search_demand_volume_timelines_by_country with query_scope=brand_name_only, i.e. the exact brand-name keyword(s).
    One call per brand; `in_p4_scope` marks keywords equal to a search name (the ones the P4 monthly figure counts)."""
    sid, meta, sites, country, res = ctx
    out = {"country": country or "", "worldwide": not country, "fetched": datetime.utcnow().date().isoformat(), "sites": {}}
    for st in sites:
        args = {"country": country or "us", "limit": 100, "sort_by": "volume", "brands": [sc.entity(st, "groups")]}
        r = run.try_ah("ahrefs_brand_radar.search_demand_results", args, 120)
        if r is None:
            out["sites"][str(st["idx"])] = {"name": st["name"], "error": "call failed", "keywords": []}
            continue
        names = {k.strip().lower() for k in st["keywords"]}
        rows = []
        for x in r.get("records") or []:
            kw = x.get("keyword") or ""
            rows.append({"keyword": kw, "volume": x.get("global_volume") if not country else x.get("volume"), "global_volume": x.get("global_volume"),
                         "branded": (x.get("attrs") or {}).get("branded"), "in_p4_scope": kw.strip().lower() in names})
        out["sites"][str(st["idx"])] = {"name": st["name"], "keywords": rows, "count": r.get("count"), "truncated": (r.get("count") or 0) > len(rows)}
    return out


# ---------- P5 issues ---------------------------------------------------------
FIX_SYS = """Shorten each Site Audit remediation text to 1-2 plain sentences telling the site owner what to do. Return JSON only: {"fixes":{"<n>":"<text>",...}}."""
LV = {"Critical": 0, "Warning": 1, "Notice": 2, "Info": 3}


def m_p5_issues(run: ERun, ctx):
    sid, meta, sites, country, res = ctx
    pid = meta["sa_project"]
    if not pid:
        return {"issues": [], "note": "No Site Audit project"}
    h = run.ah("ahrefs_site_audit.health_score", {"project_id": str(pid), "target": meta["domain"]}) or {}
    if (h.get("status") or "").lower() != "completed":
        return {"issues": [], "note": f"Crawl not finished (status {h.get('status')})"}
    prev = (h.get("previous_crawl") or {}).get("date")
    base = {"project_id": str(pid), "limit": 2000, "filters": {"only_with_count": True}}
    if prev:
        base["compare_with"] = prev
    allr = run.ah("ahrefs_site_audit.get_project_issues", base, 180)
    recs = allr.get("records") or []
    errs = collections.Counter()
    for x in recs:
        if x.get("is_active", True):
            errs[x.get("level")] += 1
    ai = [x for x in recs if x.get("typ") == "AiDiscoverability"]
    ai.sort(key=lambda x: (LV.get(x.get("level"), 9), -(x.get("count") or 0)))
    top = ai[:5]
    ex = {}

    def pages(x):
        r = run.try_ah("ahrefs_site_audit.export_many", {"project_id": str(pid), "filter_id": x["pages_filter_id"], "limit": 3, "fields": ["url"]}) if x.get("pages_filter_id") else None
        return x["issue_id"], [p.get("url") for p in (((r or {}).get("records") or {}).get("pages") or {}).get("records", [])][:3]
    with cf.ThreadPoolExecutor(3) as exr:
        ex = dict(exr.map(pages, top))
    fx = {}
    if top:
        fx = run.llm_json(FIX_SYS, "\n".join(f"{i}: {x['name']} - {(x.get('how_to_fix') or x.get('description') or '')[:900]}" for i, x in enumerate(top)), max_tokens=900).get("fixes") or {}
    m = h.get("metrics") or {}
    return {"issues": [{"name": x["name"], "level": x.get("level"), "count": x.get("count"), "fix": fx.get(str(i)) or (x.get("how_to_fix") or "")[:200],
                        "examples": ex.get(x["issue_id"], []), "change": x.get("count_change", x.get("diff"))} for i, x in enumerate(top)],
            "n_ai_issues": len(ai), "crawled": m.get("crawled"), "redirect": m.get("redirect"), "broken": m.get("broken"), "blocked": m.get("blocked"),
            "errors": {"critical": errs["Critical"], "warning": errs["Warning"], "notice": errs["Notice"]}, "date": h.get("date"),
            "compared": bool(prev)}


# ---------- P5 full issue list + affected URLs (15 Dec, approved by the project owner) ----------------------------------------
P5_URL_CAP = 500
P5_LEVEL = {"Critical": "Error", "Warning": "Warning", "Notice": "Notice", "Info": "Info"}
P5_TYPE = {"AiDiscoverability": "AI discoverability", "HtmlTags": "HTML tags", "SocialTags": "Social tags", "InternalUrls": "Internal URLs",
           "ExternalUrls": "External URLs", "ContentQuality": "Content quality"}


def _stored_issues_call(snap_id, args):
    """Latest stored get_project_issues response for this snapshot's enrichment (no new Ahrefs call)."""
    from sqlalchemy import desc
    with session_scope() as s:
        r = (s.query(sc.AssApiCall).filter_by(snapshot_id=-snap_id, cap="ahrefs_site_audit.get_project_issues", status="ok")
             .filter(sc.AssApiCall.args["project_id"].as_string() == args["project_id"]).order_by(desc(sc.AssApiCall.id)).first())
        return r.response if r else None


def m_p5_full(run: ERun, ctx):
    """ALL issues from get_project_issues (no truncation) + every affected URL (cap 500/issue) for Error, Warning and AI-discoverability issues."""
    sid, meta, sites, country, res = ctx
    pid = meta["sa_project"]
    if not pid:
        return {"issues": [], "urls": [], "note": "No Site Audit project"}
    h = run.ah("ahrefs_site_audit.health_score", {"project_id": str(pid), "target": meta["domain"]}) or {}
    if (h.get("status") or "").lower() != "completed":
        return {"issues": [], "urls": [], "note": f"Crawl not finished (status {h.get('status')})"}
    prev = (h.get("previous_crawl") or {}).get("date")
    base = {"project_id": str(pid), "limit": 2000, "filters": {"only_with_count": True}}
    if prev:
        base["compare_with"] = prev
    allr = _stored_issues_call(run.real, base) or run.ah("ahrefs_site_audit.get_project_issues", base, 180)
    recs = sorted(allr.get("records") or [], key=lambda x: (LV.get(x.get("level"), 9), -(x.get("count") or 0)))
    date_ = h.get("date")
    sel = [x for x in recs if x.get("pages_filter_id") and (x.get("level") in ("Critical", "Warning") or x.get("typ") == "AiDiscoverability")]

    def pages(x):
        r = run.try_ah("ahrefs_site_audit.export_many", {"project_id": str(pid), "filter_id": x["pages_filter_id"], "limit": P5_URL_CAP, "fields": ["url"]}, 180)
        if r is None:
            return x["issue_id"], None
        pg = ((r.get("records") or {}).get("pages") or {}).get("records", [])
        return x["issue_id"], [p.get("url") for p in pg if p.get("url")]
    with cf.ThreadPoolExecutor(4) as exr:
        got = dict(exr.map(pages, sel))
    issues, urls = [], []
    for x in recs:
        u = got.get(x["issue_id"]) if x in sel else None
        fetched = x in sel
        row = {"name": x["name"], "level": P5_LEVEL.get(x.get("level"), x.get("level")), "ahrefs_level": x.get("level"), "type": P5_TYPE.get(x.get("typ"), x.get("typ")),
               "typ": x.get("typ"), "ai": x.get("typ") == "AiDiscoverability", "count": x.get("count"), "change": x.get("count_change", x.get("diff")) if prev else None,
               "compared": bool(prev), "crawl_date": date_, "active": x.get("is_active", True), "urls_fetched": (len(u) if u is not None else None) if fetched else None,
               "urls_status": ("not collected (Notice)" if not fetched else "fetch failed" if u is None else
                               f"capped at {P5_URL_CAP} of {x.get('count')}" if (x.get("count") or 0) > len(u) and len(u) >= P5_URL_CAP else
                               "complete" if len(u) == (x.get("count") or 0) else f"{len(u)} of {x.get('count')} returned")}
        issues.append(row)
        for url in u or []:
            urls.append({"issue": x["name"], "level": row["level"], "type": row["type"], "url": url, "crawl_date": date_})
    return {"issues": issues, "urls": urls, "cap": P5_URL_CAP, "crawl_date": date_, "compared": bool(prev),
            "n_issues": len(issues), "n_url_issues": len(sel)}


# ---------- P6 traffic --------------------------------------------------------
def m_p6_traffic(run: ERun, ctx):
    sid, meta, sites, country, res = ctx
    w = (res["sites"][0].get("p6") or {}).get("window") or ""
    if " to " in w:
        d_from, d_to = w.split(" to ")
    else:
        end = date.today().replace(day=1) - timedelta(days=1)
        d_from, d_to = (end.replace(day=1) - timedelta(days=330)).replace(day=1).isoformat(), end.isoformat()
    base = {"mode": "subdomains", "date_from": d_from, "date_to": d_to}

    def one(st):
        o = {"window": f"{d_from} to {d_to}"}
        f = {"channel": {"values": ["llm"]}}
        a = run.try_ah("ahrefs_site_explorer.traffic_summary", {**base, "target": st["domain"], "include_series": True, "filters": f})
        t = run.try_ah("ahrefs_site_explorer.traffic_summary", {**base, "target": st["domain"], "include_series": True})
        dr = run.try_ah("ahrefs_site_explorer.traffic_summary", {**base, "target": st["domain"], "include_series": True,
                                                                 "filters": {"channel": {"values": ["direct"]}}})
        if a is not None and t is not None and a.get("series") and t.get("series"):
            am = {x["month"][:7]: x["est_visits"] for x in a["series"] if not x.get("partial")}
            tm = {x["month"][:7]: x["est_visits"] for x in t["series"] if not x.get("partial")}
            months = sorted(tm)
            o["series"] = [{"month": m, "ai": am.get(m, 0.0), "total": tm[m]} for m in months]
            # decided 14 Dec: last 3 full months vs the same 3 months 6 months earlier, AI (llm) + Direct
            dm = {x["month"][:7]: x["est_visits"] for x in ((dr or {}).get("series") or []) if not x.get("partial")}
            tdy = date.today().replace(day=1)

            def _ms(k):
                m = tdy.year * 12 + tdy.month - 1 + k
                return f"{m // 12}-{m % 12 + 1:02d}"
            last3, prev3 = [_ms(-3), _ms(-2), _ms(-1)], [_ms(-9), _ms(-8), _ms(-7)]
            if dr is not None and all(m in tm for m in last3 + prev3):
                o["g3"] = {"last": [m for m in last3], "prev": prev3,
                           "ai_last": sum(am.get(m, 0.0) for m in last3), "ai_prev": sum(am.get(m, 0.0) for m in prev3),
                           "direct_last": sum(dm.get(m, 0.0) for m in last3), "direct_prev": sum(dm.get(m, 0.0) for m in prev3)}
            if len(months) >= 12:
                o["ai_prev6"] = sum(am.get(m, 0.0) for m in months[-12:-6])
                o["ai_last6"] = sum(am.get(m, 0.0) for m in months[-6:])
                o["total_prev6"] = sum(tm[m] for m in months[-12:-6])
                o["total_last6"] = sum(tm[m] for m in months[-6:])
        else:
            o["series_error"] = "monthly series not returned (no Traffic Analytics estimates for this site)"
        for key, bd in (("top_referrers", "sources"), ("landing", "landing_pages")):
            r = run.try_ah("ahrefs_site_explorer.traffic_breakdown", {**base, "target": st["domain"], "breakdown": bd, "limit": 10, "filters": f})
            if r is None:
                o[key + "_error"] = "call failed"
                continue
            tot = (r.get("summary") or {}).get("est_visits") or 0
            o[key] = [{"label": x.get("label"), "key": x.get("key"), "visits": x.get("est_visits"), "share": x.get("share")} for x in (r.get("rows") or [])[:10]]
            o[key + "_total"] = tot
        return str(st["idx"]), o
    with cf.ThreadPoolExecutor(3) as ex:
        return dict(ex.map(one, sites))


# ---------- P7 mentioned, but not you ----------------------------------------
TYPE_SYS = f"""Classify each web page into one content type: {', '.join(TAXONOMY)}. Use the title and URL only. Return JSON only: {{"types":{{"<n>":"<type>",...}}}}."""


def m_p7_mentions(run: ERun, ctx):
    sid, meta, sites, country, res = ctx
    b = sites[0]
    comps = [ent_urls(s) for s in sites[1:]]
    if not comps:
        return {"note": "no competitors"}
    kws = b["keywords"]
    own = {s["domain"].lower().removeprefix("www.") for s in sites}
    out = {}
    w = run.try_ah("ahrefs_brand_radar.web_pages_results", {"competitors": comps, "limit": 100, "sort_by": "relevance",
                   "filters": {"text_rules": [{"location": "content", "op": "not_contains_phrase", "terms": kws, "match": "all"}, {"location": "url", "op": "not_contains_phrase", "terms": [b["domain"]], "match": "all"}]}}, 180)
    pages = []
    for x in (w or {}).get("records") or []:
        d = dom(x.get("url") or "")
        if d and d not in own:
            pages.append({"url": x["url"], "title": x.get("title") or "", "domain": d, "traffic": x.get("traffic") or 0, "dr": x.get("domain_rating")})
    doms = collections.OrderedDict()
    for p in pages:
        e = doms.setdefault(p["domain"], {"domain": p["domain"], "pages": 0, "traffic": 0, "example": p["url"], "dr": p["dr"]})
        e["pages"] += 1
        e["traffic"] += p["traffic"]
    out["web"] = {"domains": sorted(doms.values(), key=lambda d: (-d["pages"], -d["traffic"]))[:10], "n_pages": len(pages),
                  "total": (w or {}).get("count")}
    # content type: LLM into the Ahrefs-style taxonomy (web_pages_results has no page-type field; cited_pages joins need one call per URL)
    if pages:
        tj = run.llm_json(TYPE_SYS, "\n".join(f"{i}: {p['title'][:80]} | {p['url'][:110]}" for i, p in enumerate(pages)), max_tokens=1500).get("types") or {}
        cnt = collections.Counter(tj.get(str(i)) if tj.get(str(i)) in TAXONOMY else "Other" for i in range(len(pages)))
        out["types"] = dict(cnt.most_common())
        out["types_note"] = f"LLM-classified from title and URL ({len(pages)} pages), Ahrefs-style taxonomy"
    rd = run.try_ah("ahrefs_brand_radar.reddit_results", {"competitors": comps, "limit": 100, "country": [country] if country else [], "sort_by": "volume",
                    "filters": {"text_rules": [{"location": "snippet", "op": "not_contains_phrase", "terms": kws, "match": "all"}, {"location": "title", "op": "not_contains_phrase", "terms": kws, "match": "all"}]}}, 150)
    subs = collections.Counter()
    for row in (rd or {}).get("records") or []:
        for t in row.get("reddit_threads") or []:
            subs["r/" + str(t.get("subreddit"))] += 1
    out["reddit"] = {"subreddits": [{"name": k, "threads": v} for k, v in subs.most_common(8)], "total": (rd or {}).get("count")}
    yt = run.try_ah("ahrefs_brand_radar.youtube_videos_results", {"competitors": comps, "limit": 50, "sort_by": "views",
                    "text_filter": {"match": "all", "rules": [{"location": "title", "op": "not_contains_phrase", "terms": kws, "match": "all"}, {"location": "description", "op": "not_contains_phrase", "terms": kws, "match": "all"}]}}, 150)
    ch = collections.Counter()
    for v in (yt or {}).get("records") or []:
        ch[v.get("channel_name") or (v.get("channel") or {}).get("name") or "?"] += 1
    out["youtube"] = {"channels": [{"name": k, "videos": v} for k, v in ch.most_common(8)], "total": (yt or {}).get("count")}
    return out


# ---------- main --------------------------------------------------------------
SRC = {"p1_topics": "LLM over stored answer pool", "p1_cited_domains": "brand_radar.cited_domains (query filter)", "p2_sentiment": "brand_radar.brand_sentiment_by_brand",
       "p2_recfor": "LLM over stored answers", "p2_pages": "brand_radar.cited_pages + LLM", "p3_drift": "brand_radar.ai_responses_results (6 mo ago) + LLM",
       "p4_keywords": "brand_radar.search_demand_results", "p4_keywords_full": "brand_radar.search_demand_results (per brand, same entity/country as P4 timelines)", "p5_issues": "site_audit.get_project_issues + export_many", "p5_full": "site_audit.get_project_issues (all) + export_many (cap 500 URLs/issue)",
       "p6_traffic": "site_explorer.traffic_summary/traffic_breakdown", "p1_answer_topics": "LLM over stored answers", "p7_mentions": "brand_radar.web_pages/reddit/youtube_results + cited_pages"}


def enrich_snapshot(snap_id: int, modules: list[str] | None = None) -> dict:
    ensure_table()
    ctx = ctx_for(snap_id)
    run = ERun(snap_id)
    run.real = snap_id
    run.snap_id = -snap_id
    mods = modules or MODULES
    extras = load_extras(snap_id)
    prev = (extras.get(RUN_KEY) or {}).get("total") or {}
    run.state["total_prev"] = {k: prev.get(k, 0) for k in ("calls", "cached", "llm_calls", "llm_cost")}
    run.step(f"Enrichment: starting ({len(mods)} modules)")
    for m in mods:
        run.step(f"Enrichment: {m}")
        try:
            if m == "p1_cited_domains":
                d = m_p1_cited_domains(run, ctx, extras)
            elif m == "p1_answer_topics":
                d = m_p1_answer_topics(run, ctx, extras)
            elif m == "p2_pages":
                d = m_p2_pages(run, ctx, snap_id)
            else:
                d = globals()["m_" + m](run, ctx)
            put(snap_id, m, d, SRC.get(m, ""))
            extras[m] = d
            if m == "p1_topics":   # m_p1_topics also stores the per-answer assignment
                extras["p1_answer_topics"] = load_extras(snap_id).get("p1_answer_topics") or {}
            run.state["errors"].pop(m, None)
        except Exception as e:  # noqa: BLE001
            run.state["errors"][m] = (str(e) + " | " + traceback.format_exc()[-300:])[:500]
            print(traceback.format_exc(), flush=True)
    if modules is None or "top_advice" in modules:  # Ahrefs-blog advice per top priority (library-only, validated, cached)
        run.step("Enrichment: top_advice")
        try:
            from applications import _ai_search_score_blog as bl
            d = bl.generate_for_ctx(bl.build_ctx(snap_id), run)
            put(snap_id, "top_advice", d, f"LLM ({__import__('config').BLOG_MODEL}) over verified Ahrefs blog library")
            run.state["errors"].pop("top_advice", None)
        except Exception as e:  # noqa: BLE001
            run.state["errors"]["top_advice"] = (str(e) + " | " + traceback.format_exc()[-300:])[:500]
    run.state.update(status="done", step="Done", finished=datetime.utcnow().isoformat(timespec="seconds"))
    run.step("Done")
    tp = run.state["total_prev"]
    run.state["total"] = {"calls": tp["calls"] + run.calls, "cached": tp["cached"] + run.cached, "llm_calls": tp["llm_calls"] + run.llm_calls,
                          "llm_cost": round(tp["llm_cost"] + run.llm_cost, 4)}
    put(snap_id, RUN_KEY, run.state)
    return run.state



if __name__ == "__main__":
    # Do NOT run this file directly (`python -m applications._ai_search_score_enrich`): it would be loaded twice (as __main__
    # and again by a lazy import elsewhere) and every table would be declared twice on the shared Base:
    # "Table 'ass_snapshots' is already defined". Use the CLI: python -m applications.cli enrich ...
    raise SystemExit("Use: python -m applications.cli enrich ...")
