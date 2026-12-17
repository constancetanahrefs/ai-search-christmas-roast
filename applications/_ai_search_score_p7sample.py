"""AI Search Score — P7 sample precision (15 Dec).

Brand Radar's P7 counts are keyword term matches over the whole index, so common-word names are hugely inflated.
For every brand/competitor we fetch up to 100 sample items per source (web pages, Reddit threads, YouTube videos) with the
same keyword filter P7 uses, store them (ass_p7_items, keyed by submission + brand domain + source + url, so they survive
re-scoring), let a budget LLM judge each "really this brand?" (cached by item URL + brand domain in ass_p7_judge),
and scale the raw count by the share judged yes (precision). Adjusted = round(raw * precision).
"""
from __future__ import annotations

import concurrent.futures as cf
import json
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.connectors import ConnectorError
from src.db import Base, engine, session_scope

from applications import _ai_search_score_scoring as sc

SRC_CAP = {k: v[0] for k, v in sc.P7_SRC.items()}
N_SAMPLE = 100
BATCH = 25
JUDGE_MODEL = sc.LLM_MODEL


class AssP7Item(Base):
    __tablename__ = "ass_p7_items"
    __table_args__ = (UniqueConstraint("submission_id", "brand_domain", "source", "url", name="uq_ass_p7_item"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(Integer, index=True)
    brand_domain: Mapped[str] = mapped_column(String(300), index=True)
    brand_name: Mapped[str] = mapped_column(String(200), default="")
    source: Mapped[str] = mapped_column(String(10))            # web | reddit | youtube
    url: Mapped[str] = mapped_column(String(1000))
    title: Mapped[str] = mapped_column(Text, default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    channel: Mapped[str | None] = mapped_column(String(300), nullable=True)   # subreddit / YouTube channel / web domain
    traffic: Mapped[float | None] = mapped_column(Float, nullable=True)
    dr: Mapped[float | None] = mapped_column(Float, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AssP7Sample(Base):
    """One row per submission + brand + source: the raw count and sample size at fetch time."""
    __tablename__ = "ass_p7_samples"
    __table_args__ = (UniqueConstraint("submission_id", "brand_domain", "source", name="uq_ass_p7_sample"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(Integer, index=True)
    brand_domain: Mapped[str] = mapped_column(String(300))
    source: Mapped[str] = mapped_column(String(10))
    country: Mapped[str] = mapped_column(String(2), default="")
    raw_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_items: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[bool] = mapped_column(Boolean, default=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AssP7Judge(Base):
    __tablename__ = "ass_p7_judge"
    __table_args__ = (UniqueConstraint("brand_domain", "url", name="uq_ass_p7_judge"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    brand_domain: Mapped[str] = mapped_column(String(300), index=True)
    url: Mapped[str] = mapped_column(String(1000))
    verdict: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(60), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


def ensure_tables():
    Base.metadata.create_all(bind=engine, tables=[AssP7Item.__table__, AssP7Sample.__table__, AssP7Judge.__table__])


def _clean(t, n=400):
    return (t or "").replace("#####AHREFS-HIGHLIGHT#####", "[").replace("#####/AHREFS-HIGHLIGHT#####", "]").strip()[:n]


def _dom(u):
    from urllib.parse import urlparse
    try:
        return urlparse(u).netloc.lower().removeprefix("www.")
    except Exception:  # noqa: BLE001
        return ""


def _items(key, r):
    out, seen = [], set()
    for x in (r or {}).get("records") or []:
        if key == "web":
            rows = [{"url": x.get("url"), "title": x.get("title"), "snippet": x.get("content"), "channel": _dom(x.get("url") or ""),
                     "traffic": x.get("traffic"), "dr": x.get("domain_rating")}]
        elif key == "youtube":
            rows = [{"url": x.get("url"), "title": x.get("title"), "snippet": x.get("description") or " ".join(
                s.get("text", "") for s in (x.get("transcript_segments") or [])[:3]), "channel": x.get("channel_name"),
                "traffic": x.get("views"), "dr": None}]
        else:
            rows = [{"url": t.get("url"), "title": t.get("title"), "snippet": t.get("description"), "channel": "r/" + str(t.get("subreddit")),
                     "traffic": x.get("search_volume"), "dr": None} for t in (x.get("reddit_threads") or [])]
        for it in rows:
            if it["url"] and it["url"] not in seen and len(out) < N_SAMPLE:
                seen.add(it["url"])
                out.append(it)
    return out


def fetch_samples(run: sc.Run, sid: int, sites, country: str):
    """Up to 100 items per brand x source, same filters as P7 (reddit with the report country). Returns {(idx, key): raw_count or None}."""
    ensure_tables()
    counts = {}

    def one(job):
        st, key = job
        args = {"brands": [sc.entity(st, "kw")], "limit": N_SAMPLE}
        if key == "reddit" and country:
            args["country"] = [country]
        try:
            r = run.ah("ahrefs_brand_radar." + SRC_CAP[key], args)
        except ConnectorError as e:
            run.notes.append(f"P7 sample {key} failed for {st['name']}: {str(e)[:100]}")
            return job, None, [], True
        n = int(r.get("count", r.get("total_results")) or 0)
        return job, n, _items(key, r), False

    with cf.ThreadPoolExecutor(4) as ex:
        res = list(ex.map(one, [(st, k) for st in sites for k in sc.P7_SRC]))
    with session_scope() as s:
        for (st, key), n, items, failed in res:
            counts[(st["idx"], key)] = n
            if failed:
                continue
            d = st["domain"]
            s.query(AssP7Item).filter_by(submission_id=sid, brand_domain=d, source=key).delete()
            s.query(AssP7Sample).filter_by(submission_id=sid, brand_domain=d, source=key).delete()
            s.flush()
            for it in items:
                s.add(AssP7Item(submission_id=sid, brand_domain=d, brand_name=st["name"], source=key, url=it["url"][:1000],
                                title=_clean(it["title"], 300), snippet=_clean(it["snippet"], 500), channel=(it["channel"] or "")[:300],
                                traffic=it["traffic"], dr=it["dr"]))
            s.add(AssP7Sample(submission_id=sid, brand_domain=d, source=key, country=country or "", raw_count=n, n_items=len(items)))
    return counts


JSYS = """You check whether web items are really about a specific brand, or only contain the same word by coincidence (a common word, another language, a different company or person).
You get the brand (name, search names, website, category, country) and numbered items (title, URL, snippet). The search name matched the item as text; a match in an unrelated sense does NOT count.
yes = the item is about, or clearly mentions, THIS brand/company (its site, products, reviews, news, people talking about it). Evidence: its domain, a matching product or category, same country/market.
no = the word is used in another meaning (e.g. a dictionary word, a song, another business with the same name), or you cannot tell it is this brand and context points elsewhere.
Return JSON only: {"j":{"<n>":["yes"|"no","reason of at most 12 words"],...}}"""


def judge_items(run: sc.Run, sid: int, sites, country: str):
    """LLM-judge every stored item without a cached judgment (cache key: brand domain + url)."""
    ensure_tables()
    todo = []
    with session_scope() as s:
        for st in sites:
            have = {u for (u,) in s.query(AssP7Judge.url).filter_by(brand_domain=st["domain"]).all()}
            rows = s.query(AssP7Item).filter_by(submission_id=sid, brand_domain=st["domain"]).order_by(AssP7Item.source, AssP7Item.id).all()
            seen = set()
            for r in rows:
                if r.url not in have and r.url not in seen:
                    seen.add(r.url)
                    todo.append((st, r.url, r.title, r.snippet, r.source))
    by = {}
    for t in todo:
        by.setdefault(t[0]["domain"], []).append(t)
    jobs = []
    for d, lst in by.items():
        for i in range(0, len(lst), BATCH):
            jobs.append(lst[i:i + BATCH])

    def go(batch):
        st = batch[0][0]
        head = (f"Brand: {st['name']}\nSearch names: {', '.join(st['keywords'])}\nWebsite: {st['domain']}\n"
                f"Category: {st.get('category') or 'unknown'}\nReport country: {country.upper() or 'worldwide'}\n\nItems:\n")
        body = "\n".join(f"{i}. [{b[4]}] {b[2][:150]} | {b[1][:140]} | {b[3][:260].replace(chr(10), ' ')}" for i, b in enumerate(batch))
        j = run.llm_json(JSYS, head + body, max_tokens=2500)
        return batch, (j.get("j") or {}) if isinstance(j, dict) else {}

    with cf.ThreadPoolExecutor(4) as ex:
        results = list(ex.map(go, jobs))
    n = 0
    with session_scope() as s:
        for batch, j in results:
            for i, b in enumerate(batch):
                v = j.get(str(i))
                if not (isinstance(v, list) and v and str(v[0]).lower() in ("yes", "no")):
                    continue
                s.add(AssP7Judge(brand_domain=b[0]["domain"], url=b[1][:1000], verdict=str(v[0]).lower() == "yes",
                                 reason=str(v[1] if len(v) > 1 else "")[:200], model=JUDGE_MODEL))
                n += 1
    return n


def precision(sid: int, sites):
    """{(idx, key): {"n": sample size judged, "yes": n, "precision": share or None}}"""
    out = {}
    with session_scope() as s:
        for st in sites:
            judged = {u: v for u, v in s.query(AssP7Judge.url, AssP7Judge.verdict).filter_by(brand_domain=st["domain"]).all()}
            for key in sc.P7_SRC:
                urls = [u for (u,) in s.query(AssP7Item.url).filter_by(submission_id=sid, brand_domain=st["domain"], source=key).all()]
                js = [judged[u] for u in urls if u in judged]
                out[(st["idx"], key)] = {"n": len(js), "yes": sum(js), "sample": len(urls), "precision": (sum(js) / len(js)) if js else None}
    return out


def sample_rows(sid: int, sites):
    """Rows for raw-data tables: one per stored item with its judgment."""
    with session_scope() as s:
        out = []
        for st in sites:
            judged = {u: (v, r) for u, v, r in s.query(AssP7Judge.url, AssP7Judge.verdict, AssP7Judge.reason).filter_by(brand_domain=st["domain"]).all()}
            for it in s.query(AssP7Item).filter_by(submission_id=sid, brand_domain=st["domain"]).order_by(AssP7Item.source, AssP7Item.id).all():
                v, r = judged.get(it.url, (None, ""))
                out.append({"site": st["name"], "idx": st["idx"], "source": it.source, "url": it.url, "title": it.title, "snippet": it.snippet,
                            "channel": it.channel, "traffic": it.traffic, "dr": it.dr,
                            "label": None if v is None else ("Yes" if v else "No"), "reason": r})
        return out


def p7_block(run: sc.Run, sid: int, sites, country: str, fallback_adjust: dict | None = None):
    """Full P7: sample fetch + judge + precision-adjusted scoring. Returns {idx: p7 dict} (same shape as pillar_p7 + sample info)."""
    raw = fetch_samples(run, sid, sites, country)
    judge_items(run, sid, sites, country)
    prec = precision(sid, sites)
    # 16 Dec fallback: when the NAME matches only unrelated things (every source with >=10 judged items under 10% precision, e.g. Italian
    # "muovi" = "you move"), sample and count on the DOMAIN string instead (a domain/URL mention is brand-specific), judged the same way.
    fb = [st for st in sites if any(prec[(st["idx"], k)]["n"] >= 10 for k in sc.P7_SRC)
          and all((prec[(st["idx"], k)]["precision"] or 0) < 0.10 for k in sc.P7_SRC if prec[(st["idx"], k)]["n"] >= 10)]
    used = {}
    if fb:
        fsites = [{**st, "keywords": [st["domain"]]} for st in fb]
        fraw = fetch_samples(run, sid, fsites, country)
        judge_items(run, sid, fsites, country)
        fprec = precision(sid, fsites)
        for st in fb:
            for k in sc.P7_SRC:
                if fraw.get((st["idx"], k)) is not None:
                    raw[(st["idx"], k)] = fraw[(st["idx"], k)]
                    prec[(st["idx"], k)] = fprec[(st["idx"], k)]
            used[st["idx"]] = st["domain"]
    out = score_from(sites, raw, prec, fallback_adjust)
    for i, d in used.items():
        out[i]["adjusted_by"] = "domain-keyword fallback (name matched only unrelated items): " + d
    return out


def score_from(sites, raw, prec, fallback_adjust=None):
    fallback_adjust = fallback_adjust or {}
    counts, info = {}, {}
    for st in sites:
        i = st["idx"]
        for k in sc.P7_SRC:
            n = raw.get((i, k))
            p = prec.get((i, k)) or {}
            pr = p.get("precision")
            if n is None:
                counts[(i, k)] = None
            elif pr is not None:
                counts[(i, k)] = round(n * pr)
            elif n == 0:
                counts[(i, k)] = 0
            else:   # no usable sample: keep the P1-based ambiguity scaling if any, flag it
                counts[(i, k)] = round(n * fallback_adjust[i]) if i in fallback_adjust else n
            info[(i, k)] = {"sample": p.get("sample", 0), "judged": p.get("n", 0), "yes": p.get("yes", 0), "precision": pr}
    keep = [k for k in sc.P7_SRC if max((counts.get((s["idx"], k)) or 0) for s in sites) >= 20]
    tw = sum(sc.P7_SRC[k][2] for k in keep)
    out = {}
    for st in sites:
        i = st["idx"]
        c = {k: counts.get((i, k)) for k in sc.P7_SRC}
        score = sum(sc.P7_SRC[k][2] * sc.fl(c[k] or 0, sc.P7_SRC[k][1]) for k in keep) / tw if keep else None
        out[i] = {"score": score, "counts": c, "sources_used": keep, "raw_counts": {k: raw.get((i, k)) for k in sc.P7_SRC},
                  "adjusted_by": None, "sample_precision": {k: info[(i, k)] for k in sc.P7_SRC}, "method": "sample-precision 15 Dec"}
    return out
