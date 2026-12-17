"""AI Search Score — report pages: data layer (everything is derived from a stored snapshot; no Ahrefs calls here)."""
from __future__ import annotations

import collections
import csv
import io
import json
import re
from datetime import date, datetime
from html import escape as _e
from urllib.parse import urlparse

from markupsafe import Markup
from sqlalchemy import JSON, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from src.db import Base, db_session, session_scope

from applications import _ai_search_score_scoring as sc
from applications._ai_search_score_countries import COUNTRIES
from applications._ai_search_score_models import AssSubmission

BLUE = "#3A57FC"
ORANGE = "#FF8B00"       # UI accent only
COMP = ["#6A3D9A", "#17BECF", "#D81B8A", "#7A5C00", "#5B6B7F"]   # purple, teal, magenta, brown, slate
POS, MEN, NEG, MIX = "#2E8B3E", "#9A9A9A", "#C0392B", "#E0A100"
SLUGS = ["share-of-voice", "recommended", "consistency", "branded-search", "technical", "ai-traffic", "web-mentions"]
PILLARS = {  # key: (n, title, slug, short label)
    "P1": (1, "Share of voice", "share-of-voice", "Share of voice"),
    "P2": (2, "Recommended", "recommended", "Recommended"),
    "P3": (3, "Consistency", "consistency", "Consistency"),
    "P4": (4, "Branded search", "branded-search", "Search"),
    "P5": (5, "Technical readiness", "technical", "Technical"),
    "P6": (6, "AI & direct visits", "ai-traffic", "AI & direct visits"),
    "P7": (7, "Web mentions", "web-mentions", "Web mentions"),
}
SLUG2P = {v[2]: k for k, v in PILLARS.items()}
PLAT = {"chatgpt": "ChatGPT", "aio": "AI Overviews"}
SUB_POOL = "Based on the 200 most-searched answers per brand and platform"
LOWVIS = "Not enough AI answers to make a reliable grade."
CACHE_VER = 3
Q_SHORT = {"q1_what_it_does": "What it does", "q2_products": "Products", "q3_best_things": "Best things",
           "q4_worst_things": "Worst things", "q5_ideal_customer": "Who it is for", "q6_pricing": "Pricing"}


class AssReportCache(Base):
    """Derived, immutable-per-snapshot report data (quote clusters, cited pages)."""
    __tablename__ = "ass_report_cache"
    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(Integer, index=True)
    key: Mapped[str] = mapped_column(String(40))
    ver: Mapped[int] = mapped_column(Integer, default=CACHE_VER)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


def e(x) -> str:
    return _e("" if x is None else str(x), quote=True)


def num(v, d=0):
    if v is None:
        return "—"
    return f"{v:,.{d}f}"


def compact(v):
    if v is None:
        return "—"
    v = float(v)
    for lim, div, suf in ((1e9, 1e9, "B"), (1e6, 1e6, "M"), (1e4, 1e3, "k")):
        if abs(v) >= lim:
            return f"{v / div:.1f}".rstrip("0").rstrip(".") + suf
    return f"{v:,.0f}"


def pct(v, d=0, sign=False):
    if v is None:
        return "—"
    return f"{v * 100:{'+' if sign else ''}.{d}f}%"


# ------------------------------------------------------------------ context
class Ctx:
    def __init__(self, snap, sub):
        self.snap, self.sub = snap, sub
        self.r = snap.result or {}
        self.sites = []
        for s in self.r.get("sites", []):
            s = dict(s)
            i = s["idx"]
            s["color"] = BLUE if i == 0 else COMP[(i - 1) % len(COMP)]
            self.sites.append(s)
        self.brand = self.sites[0]
        self.country = (self.r.get("country") or "").lower()
        self.country_name = COUNTRIES.get(self.country, "all countries") if self.country else "all countries"
        self.country_label = COUNTRIES.get(self.country, "Worldwide") if self.country else "Worldwide"
        self.weights = self.r.get("weights") or sc.WEIGHTS
        self.gaps: list[tuple[str, str, str]] = []
        self.override = False
        self._answers = None
        self._calls = None
        self._extras = None
        self.low_vis = self.brand.get("grade") is None and any(
            str(f).startswith("Not enough AI answers") for f in self.brand.get("flags", []))
        d = snap.finished_at or snap.started_at
        self.when = d
        self.today = d.date() if d else date.today()

    @property
    def extras(self):
        """Enrichment data (ass_snapshot_extras) for this snapshot; {} when not enriched yet."""
        if self._extras is None:
            try:
                from applications import _ai_search_score_enrich as en
                self._extras = en.load_extras(self.snap.id)
            except Exception:  # noqa: BLE001  (table missing / DB error: the report still renders without extras)
                self._extras = {}
        return self._extras

    def extra(self, module):
        d = self.extras.get(module)
        return d if isinstance(d, dict) and d else None

    # URL helpers
    def q(self, **extra):
        p = dict(extra)
        if self.override:
            p["snap"] = self.snap.id
        return ("?" + "&".join(f"{k}={v}" for k, v in p.items())) if p else ""

    def site_html(self, s, bold=False):
        n = e(s["name"]) + (' <span class="r-you">you</span>' if s["idx"] == 0 else "")
        return f'<span class="r-dot" style="background:{s["color"]}"></span>{n}'

    # active pillars + weights (brand view)
    def active(self):
        return {k: w for k, w in self.weights.items() if self.brand["pillars"].get(k) is not None}

    def gap(self, pillar, module, missing):
        self.gaps.append((pillar, module, missing))

    # answers (lightweight: no response text)
    @property
    def answers(self):
        if self._answers is None:
            rows = (db_session.query(sc.AssAnswer.id, sc.AssAnswer.site_idx, sc.AssAnswer.platform, sc.AssAnswer.source,
                                     sc.AssAnswer.question, sc.AssAnswer.search_volume, sc.AssAnswer.updated_at,
                                     sc.AssAnswer.extract).filter(sc.AssAnswer.snapshot_id == self.snap.id)
                    .order_by(sc.AssAnswer.search_volume.desc(), sc.AssAnswer.id).all())
            self._answers = []
            for r in rows:
                x = r.extract or {}
                subj = bool(x.get("mentioned")) and x.get("is_target") is not False and x.get("subject") is not False \
                    and r.source != "custom"
                self._answers.append({"id": r.id, "site": r.site_idx, "platform": r.platform, "source": r.source,
                                      "question": r.question, "vol": r.search_volume, "date": (r.updated_at or "")[:10],
                                      "x": x, "subject": subj,
                                      "label": sc.p2_label(x) if subj else None})
        return self._answers

    def subject(self, site, platform=None, label=None):
        out = []
        for a in self.answers:
            if a["site"] != site or not a["subject"]:
                continue
            if platform and a["platform"] != platform:
                continue
            if label and a["label"] != label:
                continue
            if label is None and a["label"] is None and False:
                continue
            out.append(a)
        return out

    # stored Ahrefs responses for this submission (any snapshot of it; identical-args calls are reused across runs)
    def calls(self, cap):
        if self._calls is None:
            self._calls = {}
        if cap not in self._calls:
            ids = [x.id for x in db_session.query(sc.AssSnapshot.id).filter_by(submission_id=self.sub.id).all()]
            rows = (db_session.query(sc.AssApiCall).filter(sc.AssApiCall.snapshot_id.in_(ids or [0]),
                                                           sc.AssApiCall.cap == cap, sc.AssApiCall.status == "ok")
                    .order_by(sc.AssApiCall.id.desc()).all())
            self._calls[cap] = rows
        return self._calls[cap]

    def call_for(self, cap, match):
        for c in self.calls(cap):
            try:
                if match(c.args or {}):
                    return c
            except Exception:  # noqa: BLE001
                continue
        return None

    # --- search demand timelines, per site: [(YYYY-MM, value)] for the last 12 complete months
    def timelines(self):
        if getattr(self, "_tl", None) is not None:
            return self._tl
        doms = [s["domain"] for s in self.sites]

        def match(a):
            ents = [(x.get("urls_groups") or [{}])[0].get("urls", [""])[0] for x in (a.get("brands") or []) + (a.get("competitors") or [])]
            return ents == doms
        c = self.call_for("ahrefs_brand_radar.search_demand_volume_timelines_by_country", match)
        out = {}
        if c:
            ents = c.response.get("entities") or []
            first = self.today.replace(day=1)
            months, d = [], first
            for _ in range(12):
                d = (d.replace(day=1) - __import__("datetime").timedelta(days=1)).replace(day=1)
                months.append(d.strftime("%Y-%m"))
            months.reverse()
            for s in self.sites:
                i = s["idx"]
                if i >= len(ents):
                    continue
                rows = ents[i].get("countries") or []
                if self.country:
                    rows = [x for x in rows if (x.get("country") or "").lower() == self.country]
                agg = collections.defaultdict(float)
                for x in rows:
                    for t in x.get("timeline") or []:
                        agg[t["date"][:7]] += float(t["value"] or 0)
                out[i] = [(m, agg.get(m)) for m in months]
        self._tl = out
        return out

    def traffic(self, site):
        """Stored Site Explorer channel breakdown for a site (or None)."""
        if getattr(self, "_tr", None) is None:
            self._tr = {}
        i = site["idx"]
        if i not in self._tr:
            c = self.call_for("ahrefs_site_explorer.traffic_breakdown", lambda a: a.get("target") == site["domain"])
            resp = c.response if c else None
            if resp:
                rows = {r["key"]: r for r in resp.get("rows") or []}
                self._tr[i] = {"rows": resp.get("rows") or [], "summary": resp.get("summary") or {},
                               "period": (resp.get("period_first_day"), resp.get("period_last_day")),
                               "cmp": (resp.get("comparison") or {}),
                               "ai": (rows.get("llm") or {}).get("est_visits") or 0,
                               "ai_prev": (rows.get("llm") or {}).get("compare_est_visits"),
                               "direct": (rows.get("direct") or {}).get("est_visits") or 0}
            else:
                self._tr[i] = None
        return self._tr[i]

    def health(self):
        c = self.call_for("ahrefs_site_audit.health_score", lambda a: a.get("target") == self.brand["domain"])
        return c.response if c else None


def build_ctx(sid: int, snap_id: int | None = None):
    sub = db_session.get(AssSubmission, sid)
    if not sub:
        return None
    q = db_session.query(sc.AssSnapshot).filter_by(submission_id=sid, status="done")
    if snap_id:
        snap = q.filter(sc.AssSnapshot.id == snap_id).first()
    else:
        snap = q.order_by(sc.AssSnapshot.id.desc()).first()
    if not snap or not (snap.result or {}).get("sites"):
        return None
    c = Ctx(snap, sub)
    c.override = bool(snap_id)
    return c


# ------------------------------------------------------------------ derived numbers
def p1_shares(c: Ctx):
    """Share of mentions per platform per site (from stored mention counts, full-index)."""
    out = {}
    for p in sc.PLATFORMS:
        tot = sum((s["mentions"].get(p) or 0) for s in c.sites)
        out[p] = {s["idx"]: ((s["mentions"].get(p) or 0) / tot if tot else None) for s in c.sites}
        out[p]["_tot"] = tot
    return out


def leader(c: Ctx, key_fn):
    vals = [(key_fn(s), s) for s in c.sites if key_fn(s) is not None]
    return max(vals, key=lambda t: t[0]) if vals else (None, None)


def p2_by_platform(c: Ctx, site=0):
    out = {}
    for p in sc.PLATFORMS:
        cnt = collections.Counter(a["label"] for a in c.subject(site, p) if a["label"])
        n = sum(cnt.values())
        out[p] = {"n": n, "recommended": cnt["recommended"], "mixed": cnt["mixed"], "mentioned": cnt["mentioned"], "negative": cnt["negative"]}
    return out


real_drawbacks = sc.real_drawbacks   # moved to scoring (17 Dec): the Mixed / Negative rule needs it


def p2_counts(c: Ctx, site, platform=None):
    cnt_ = collections.Counter(a["label"] for a in c.subject(site, platform) if a["label"])
    return {"recommended": cnt_["recommended"], "mixed": cnt_["mixed"], "mentioned": cnt_["mentioned"], "negative": cnt_["negative"],
            "n": cnt_["recommended"] + cnt_["mixed"] + cnt_["mentioned"] + cnt_["negative"]}


def p2_drawbacks(c: Ctx, max_ex=5):
    """{site_idx: {"all","chatgpt","aio": count of subject (pool) answers listing a real drawback, "examples": [{id, platform, text}]}}.
    Same answer set as P2 (pool answers where the brand is the subject; custom-prompt answers excluded). Stored data only."""
    out = {}
    for s in c.sites:
        d = {"all": 0, "chatgpt": 0, "aio": 0, "examples": []}
        cands, seen = [], set()
        for a in c.subject(s["idx"]):
            db = real_drawbacks(a["x"])
            if not db:
                continue
            d["all"] += 1
            d[a["platform"]] = d.get(a["platform"], 0) + 1
            cands.append((-(a["vol"] or 0), a["id"], a, db[0]))
        for _, _, a, t in sorted(cands, key=lambda t: t[:2]):
            k = t.lower()[:60]
            if k in seen:
                continue
            seen.add(k)
            d["examples"].append({"id": a["id"], "platform": a["platform"], "text": t})
            if len(d["examples"]) >= max_ex:
                break
        out[s["idx"]] = d
    return out


def agreement_pct(s):
    v = (s.get("p3") or {}).get("raw")
    return None if v is None else v * 100


def p3_cell(s, plat, q):
    return ((s.get("p3") or {}).get("cells") or {}).get(f"{plat}|{q}")


def fact_sheet(c: Ctx):
    b = c.brand
    cells = (b.get("p3") or {}).get("cells") or {}
    if not cells:
        return None

    def best(q):
        opts = [(cell["n"], cell) for k, cell in cells.items() if k.endswith("|" + q) and cell.get("consensus")]
        if not opts:
            return None
        return max(opts, key=lambda t: t[0])[1]
    fs = []
    for label, q in (("Category", "q1_what_it_does"), ("Audience", "q5_ideal_customer"), ("Key features", "q2_products"),
                     ("Pricing", "q6_pricing")):
        cell = best(q)
        if cell:
            fs.append((label, " · ".join(cell["consensus"][:2]), cell.get("agree")))
    return fs


# ------------------------------------------------------------------ quote clusters (cached)
def _cache_get(snap_id, key):
    row = db_session.query(AssReportCache).filter_by(snapshot_id=snap_id, key=key, ver=CACHE_VER).first()
    return row.data if row else None


def _cache_put(snap_id, key, data):
    with session_scope() as s:
        s.query(AssReportCache).filter_by(snapshot_id=snap_id, key=key).delete()
        s.add(AssReportCache(snapshot_id=snap_id, key=key, ver=CACHE_VER, data=data))


def _tok(t):
    return set(re.findall(r"[a-z0-9]{3,}", (t or "").lower()))


def _embed(texts):
    try:
        import numpy as np
        from src.llm import console_openai_client
        cl = console_openai_client(sc.APP_SLUG)
        vs = []
        for i in range(0, len(texts), 300):
            r = cl.embeddings.create(model=__import__("config").EMBED_MODEL, input=[t[:300] for t in texts[i:i + 300]])
            vs += [d.embedding for d in r.data]
        m = np.array(vs, dtype="float32")
        return m / (np.linalg.norm(m, axis=1, keepdims=True) + 1e-9)
    except Exception:  # noqa: BLE001
        return None


def _cluster(quotes, vecs=None):
    """Greedy centroid clustering on embeddings (cosine >= .80); token-Jaccard fallback. Returns [(representative, [idx])]."""
    n = len(quotes)
    if not n:
        return []
    clusters, cents = [], []
    for i in range(n):
        best, bs = None, 0.0
        if vecs is not None:
            for k, cen in enumerate(cents):
                s = float(vecs[i] @ cen)
                if s > bs:
                    best, bs = k, s
            thr = 0.80
        else:
            ti = _tok(quotes[i]["quote"])
            for k, cl_ in enumerate(clusters):
                tj = _tok(quotes[cl_[0]]["quote"])
                s = len(ti & tj) / (len(ti | tj) or 1)
                if s > bs:
                    best, bs = k, s
            thr = 0.5
        if best is not None and bs >= thr:
            clusters[best].append(i)
            if vecs is not None:
                v = vecs[clusters[best]].mean(axis=0)
                cents[best] = v / (float((v @ v) ** 0.5) + 1e-9)
        else:
            clusters.append([i])
            if vecs is not None:
                cents.append(vecs[i])
    out = []
    for k, cl_ in enumerate(clusters):
        rep = cl_[0]
        if vecs is not None and len(cl_) > 2:
            rep = max(cl_, key=lambda i: float(vecs[i] @ cents[k]))
        out.append((rep, cl_))
    return out


def quote_clusters(c: Ctx):
    """{site_idx: {label: [ {quote, n, chatgpt, aio, ids[]} sorted by n ]}} + per-site platform totals."""
    got = _cache_get(c.snap.id, "quotes_v3")
    if got is not None:
        return {int(k): v for k, v in got.items()}
    res = {}
    groups_in = {}
    allq = []
    for s in c.sites:
        for label in ("recommended", "mixed", "mentioned", "negative"):
            qs = [{"quote": (a["x"].get("quote") or "").strip(), "platform": a["platform"], "id": a["id"]}
                  for a in dedupe_answers([a for a in c.subject(s["idx"], None, label) if (a["x"].get("quote") or "").strip()])][:150]
            groups_in[(s["idx"], label)] = (len(allq), qs)
            allq += qs
    vecs = _embed([q["quote"] for q in allq]) if allq else None
    for (i, label), (off, qs) in groups_in.items():
        res.setdefault(i, {})
        groups = []
        sub = vecs[off:off + len(qs)] if vecs is not None else None
        for rep, idxs in _cluster(qs, sub):
            groups.append({"quote": qs[rep]["quote"], "n": len(idxs),
                           "chatgpt": sum(1 for j in idxs if qs[j]["platform"] == "chatgpt"),
                           "aio": sum(1 for j in idxs if qs[j]["platform"] == "aio"),
                           "ids": [qs[j]["id"] for j in idxs][:80]})
        groups.sort(key=lambda g: -g["n"])
        res[i][label] = {"clusters": groups[:5], "total": len(qs),
                         "chatgpt": sum(g["chatgpt"] for g in groups), "aio": sum(g["aio"] for g in groups)}
    _cache_put(c.snap.id, "quotes_v3", res)
    return res


# ------------------------------------------------------------------ cited pages (competitor cited, brand not) — cached
def clean_answer(t, flat=False):
    """Readable answer text: drop Brand Radar markers (highlight tags, empty citation links), markdown noise and escapes."""
    t = t or ""
    t = re.sub(r"\*?\\?\[Highlight (?:start|end)\\?\]\*?", "", t)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)|\[\]\([^)]*\)|#####/?AHREFS-HIGHLIGHT#####", "", t)
    t = re.sub(r"\[([^\]]+)\]\((?:https?://[^)]*|#[^)]*)\)", r"\1", t)
    t = re.sub(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$", "", t, flags=re.M)
    t = re.sub(r"^\s*\|(.+)\|\s*$", lambda m: " · ".join(x.strip() for x in m.group(1).split("|")), t, flags=re.M)
    t = re.sub(r"^#{1,6}\s*", "", t, flags=re.M)
    t = re.sub(r"\*\*|__", "", t)
    t = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)\*(?![\w*])", r"\1", t)
    t = re.sub(r"^\s*[*+-]\s+", "• ", t, flags=re.M)
    t = re.sub(r"\\([\\`*_{}\[\]()#+\-.!$|<>~])", r"\1", t)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    if flat:
        t = re.sub(r"\s+", " ", t)
    return t


def _clean(t):
    return clean_answer(t, flat=True)


def _dom(u):
    try:
        return urlparse(u).netloc.lower().removeprefix("www.")
    except Exception:  # noqa: BLE001
        return ""


def cited_pages(c: Ctx):
    """Pages cited in answers that name a competitor and not the brand. None if raw responses are not stored."""
    got = _cache_get(c.snap.id, "cited")
    if got is not None:
        return got if got.get("pages") is not None else None
    kw2idx = {tuple(s["keywords"]): s["idx"] for s in c.sites}
    own = {s["domain"].lower().removeprefix("www.") for s in c.sites}
    bkw = [k.lower() for k in c.brand["keywords"]]
    seen, pages, n_calls = set(), {}, 0
    ids = [x.id for x in db_session.query(sc.AssSnapshot.id).filter_by(submission_id=c.sub.id).all()]
    q = (db_session.query(sc.AssApiCall.id).filter(sc.AssApiCall.snapshot_id.in_(ids or [0]),
                                                     sc.AssApiCall.cap == "ahrefs_brand_radar.ai_responses_results",
                                                     sc.AssApiCall.status == "ok").order_by(sc.AssApiCall.id.desc()))
    for (cid,) in q.all():
        call = db_session.get(sc.AssApiCall, cid)
        a = call.args or {}
        try:
            kws = tuple(a["report"]["brands"][0]["keywords"])
        except Exception:  # noqa: BLE001
            continue
        idx = kw2idx.get(kws)
        if not idx:      # brand itself (0) or unknown
            continue
        model = ((a.get("filters") or {}).get("models") or [""])[0]
        plat = "chatgpt" if model == "chatgpt" else "aio"
        n_calls += 1
        for r in call.response.get("records") or []:
            txt = (r.get("response") or "")
            low = txt.lower()
            if any(k in low for k in bkw):
                continue
            key = (idx, r.get("question"), plat)
            if key in seen:
                continue
            seen.add(key)
            ans_key = (r.get("question"), plat)
            for sl in r.get("sitelinks") or []:
                u = sl.get("url") or ""
                if not u or not sl.get("cited", True) or _dom(u) in own:
                    continue
                p = pages.setdefault(u, {"url": u, "domain": _dom(u), "title": sl.get("title") or "", "answers": {}})
                p["answers"].setdefault(ans_key, {"question": r.get("question"), "platform": plat,
                                                  "excerpt": _clean(txt)[:300], "competitor": c.sites[idx]["name"],
                                                  "date": (r.get("updated_at") or "")[:10]})
    if not n_calls:
        _cache_put(c.snap.id, "cited", {"pages": None})
        return None
    rows = sorted(pages.values(), key=lambda p: -len(p["answers"]))[:10]
    data = {"pages": [{"url": p["url"], "domain": p["domain"], "title": p["title"], "n": len(p["answers"]),
                       "answers": list(p["answers"].values())[:200]} for p in rows]}
    _cache_put(c.snap.id, "cited", data)
    return data


# ------------------------------------------------------------------ drawer rows + raw tables
def excerpt(response, kws, width=300):
    t = _clean(response)
    low = t.lower()
    pos = min([p for p in (low.find(k.lower()) for k in kws) if p >= 0] or [0])
    s = max(0, pos - 80)
    return ("…" if s else "") + t[s:s + width] + ("…" if s + width < len(t) else "")


def norm_q(t):
    return re.sub(r"\s+", " ", (t or "").strip().lower())


def dedupe_answers(ans):
    """One answer per (platform, normalised prompt); keep the most recent (then highest id). Input order preserved."""
    best = {}
    for a in ans:
        k = (a["platform"], norm_q(a["question"]))
        if k not in best or (a["date"] or "", a["id"]) > (best[k]["date"] or "", best[k]["id"]):
            best[k] = a
    keep = {id(v) for v in best.values()}
    return [a for a in ans if id(a) in keep]


def answer_html(text, quote, kws):
    """Full cleaned answer as safe HTML with the brand-mentioning part(s) in <mark>. Line breaks kept by CSS (pre-wrap)."""
    t = clean_answer(text or "")
    if not t:
        return ""
    spans = []
    q = clean_answer(quote or "", True).strip(" …\"“”")
    if len(q) >= 8:
        m = re.search(r"\s+".join(re.escape(w) for w in q.split()), t, re.I)
        if m:
            spans.append(m.span())
    if not spans:
        kk = [k for k in (kws or []) if k]
        if kk:
            rx = re.compile("|".join(re.escape(k) for k in kk), re.I)
            for m in re.finditer(r"[^.!?\n]+[.!?]*", t):
                if rx.search(m.group(0)):
                    spans.append(m.span())
    out, pos = "", 0
    for a, b in sorted(spans):
        if a < pos:
            continue
        out += e(t[pos:a]) + "<mark>" + e(t[a:b]) + "</mark>"
        pos = b
    return out + e(t[pos:])


def drawer_rows(c: Ctx, site, platform, label, subject_only=True):
    ans = [a for a in c.answers if a["site"] == site and (a["subject"] or not subject_only)
           and (not platform or a["platform"] == platform) and (not label or a["label"] == label)]
    ans = dedupe_answers(ans)
    return answer_rows(c, ans, site)


def answer_rows(c: Ctx, ans, site=None):
    """Drawer rows (deduped by caller) with the full answer, highlighted."""
    ids = [a["id"] for a in ans]
    resp = {}
    for i in range(0, len(ids), 500):
        for r in db_session.query(sc.AssAnswer.id, sc.AssAnswer.response).filter(sc.AssAnswer.id.in_(ids[i:i + 500])).all():
            resp[r.id] = r.response
    rows = []
    for a in ans:
        kws = c.sites[a["site"]]["keywords"] if a["site"] < len(c.sites) else []
        q = a["x"].get("quote") or ""
        neg = real_drawbacks(a["x"]) if a["label"] in ("mixed", "negative") else []
        exc = _clean(q) or excerpt(resp.get(a["id"], ""), kws)
        if neg:
            exc += " — Negative point: " + "; ".join(_clean(t) for t in neg[:3])
        rows.append({"question": a["question"], "platform": PLAT[a["platform"]], "label": (a["label"] or "").title() or "—",
                     "excerpt": exc,
                     "html": answer_html(resp.get(a["id"], ""), q, kws), "date": a["date"]})
    return rows


def p3_readings(c: Ctx, site):
    """Per (platform, question) -> [(answer, [tags])] for the answers P3 actually read (same rule as scoring: subject answers,
    highest search volume first, first P3_CAP per platform). Tags are the stored per-answer tags (x['_tags6']); q2 names get the same
    near-duplicate merge as scoring; q5 is reduced to its type. Cached on the ctx."""
    cache = c.__dict__.setdefault("_p3_rd", {})
    if site in cache:
        return cache[site]
    by_p = collections.OrderedDict()
    for a in sorted(c.subject(site), key=lambda a: -(a["vol"] or 0)):
        by_p.setdefault(a["platform"], []).append(a)
    by_p = {p: v[:sc.P3_CAP] for p, v in by_p.items()}
    raw, need = {}, {}
    st = c.sites[site]
    for q, kind, _lab in sc.QS:
        for p, rows in by_p.items():
            for a in rows:
                v = a["x"].get(q)
                vals = [v] if isinstance(v, str) or v is None else (v or [])
                vs = [str(x)[:200] for x in vals if not sc.NS(x)]
                if kind == "single":
                    vs = vs[:1]
                tg = {**((a["x"].get("_tags") or {}).get(q) or {}), **((a["x"].get("_tags6") or {}).get(q) or {})}
                hs = [sc._vhash(q, x) for x in vs]
                raw[(p, q, a["id"])] = [tg.get(h) for h in hs]
                for h in hs:
                    if h not in tg:
                        need[(q, h)] = sc._tkey(st, q, h)
    if need:   # tags not yet stored on the answer: same shared per-value cache the scorer reads (ass_tag_cache), v5 q1 tags via CAT_MAP
        keys = list(set(need.values()))
        got = {}
        for i in range(0, len(keys), 500):
            got.update({r.key: r.tag for r in db_session.query(sc.AssTagCache.key, sc.AssTagCache.tag).filter(sc.AssTagCache.key.in_(keys[i:i + 500])).all()})
        v5 = {(q, h): sc._tkey_v5(st, q, h) for (q, h) in need if q == "q1_what_it_does" and need[(q, h)] not in got}
        g5 = {}
        for i in range(0, len(v5), 500):
            ks = list(v5.values())[i:i + 500]
            g5.update({r.key: r.tag for r in db_session.query(sc.AssTagCache.key, sc.AssTagCache.tag).filter(sc.AssTagCache.key.in_(ks)).all()})
        look = {qh: (got.get(k) or (sc._clean_tag(qh[0], g5[v5[qh]]) if qh in v5 and v5[qh] in g5 else None)) for qh, k in need.items()}
        for a in [a for rows in by_p.values() for a in rows]:
            for q, kind, _lab in sc.QS:
                v = a["x"].get(q)
                vals = [v] if isinstance(v, str) or v is None else (v or [])
                vs = [str(x)[:200] for x in vals if not sc.NS(x)]
                if kind == "single":
                    vs = vs[:1]
                tg = {**((a["x"].get("_tags") or {}).get(q) or {}), **((a["x"].get("_tags6") or {}).get(q) or {})}
                raw[(a["platform"], q, a["id"])] = [tg.get(sc._vhash(q, x)) or look.get((q, sc._vhash(q, x))) for x in vs]
    canon = {}
    names = collections.Counter(t for (p, q, i), ts in raw.items() if q == "q2_products" for t in ts if t)
    reps = []
    import difflib
    for nme, _ in names.most_common():
        m = next((r_ for r_ in reps if difflib.SequenceMatcher(None, nme, r_).ratio() >= 0.85 or (len(nme) > 3 and (nme in r_ or r_ in nme) and abs(len(nme) - len(r_)) <= 4)), None)
        canon[nme] = m or nme
        if not m:
            reps.append(nme)
    out = {}
    for q, kind, _lab in sc.QS:
        for p, rows in by_p.items():
            lst = []
            for a in rows:
                tags = []
                for t in raw[(p, q, a["id"])]:
                    if t is None or t == sc.NSTAG:
                        continue
                    if q == "q2_products":
                        t = canon.get(t, t)
                    if q == "q5_ideal_customer":
                        t = t.split("|")[0]
                    tags.append(t)
                lst.append((a, list(dict.fromkeys(tags))))
            out[(p, q)] = lst
    cache[site] = out
    return out


def p3_cell_answers(c: Ctx, site, platform, q, tag=None, mode="stating"):
    """Answers behind one fact-sheet cell. mode 'read' = all answers read; 'stating' = those with a tag for the question;
    with tag = those whose tag list contains it (q5 'specific profession (x)' matches the type)."""
    lst = (p3_readings(c, site) or {}).get((platform, q)) or []
    if mode == "read":
        return [(a, t) for a, t in lst]
    lst = [(a, t) for a, t in lst if t]
    if tag:
        tg = tag.split(" (")[0] if q == "q5_ideal_customer" else tag
        lst = [(a, t) for a, t in lst if tg in t]
    return lst


def p3_drawer_rows(c: Ctx, site, platform, q, tag, mode):
    pairs = p3_cell_answers(c, site, platform, q, tag, mode)
    rows = answer_rows(c, [a for a, _ in pairs], site)
    for r, (_a, t) in zip(rows, pairs):
        r["label"] = ", ".join(t) if t else "—"
    return rows


def lowdata_answers(c: Ctx, site, platform):
    """Brand-subject answers on one platform (deduped, newest per prompt), grouped by the key question they state a value for
    (Q1-Q6, from the stored extraction), else 'other'. Returns [(code, label, [answer])]."""
    ans = dedupe_answers(c.subject(site, platform))
    groups = []
    used = set()
    for n, (q, kind, lab) in enumerate(sc.QS, 1):
        g = []
        for a in ans:
            v = a["x"].get(q)
            vals = [v] if isinstance(v, str) or v is None else (v or [])
            if any(not sc.NS(x) for x in vals):
                g.append(a)
                used.add(a["id"])
        groups.append((f"Q{n}", lab, g))
    groups.append(("Other", "Other (no key question stated)", [a for a in ans if a["id"] not in used]))
    return groups


def _raw_tables_build(c: Ctx, full=True):
    T = collections.OrderedDict()
    c.rowmeta = {}   # tab -> per-row dict(id=answer id) or dict(topic=, site=) for the on-page viewers
    sh = p1_shares(c)
    rows = []
    for p in sc.PLATFORMS:
        for s in c.sites:
            v = sh[p][s["idx"]]
            rows.append([PLAT[p], s["name"], s["mentions"].get(p) or 0, None if v is None else round(v * 100, 1)])
    T["Share of voice"] = (["Platform", "Brand", "Mentions (full index)", "Share %"], rows)
    tmap = ((c.extras.get("p1_answer_topics") or {}).get("topics") or {})
    ids = [a["id"] for a in c.answers if a["source"] != "custom"]
    resp = {}
    for i in range(0, len(ids), 500):
        resp.update({r.id: r.response for r in db_session.query(sc.AssAnswer.id, sc.AssAnswer.response)
                     .filter(sc.AssAnswer.id.in_(ids[i:i + 500])).all()})
    base = [a for a in c.answers if a["source"] != "custom"]
    rows = [[c.sites[a["site"]]["name"], PLAT[a["platform"]], tmap.get(str(a["id"]), ""), a["question"], "Yes" if a["subject"] else "No",
             a["vol"], a["date"], clean_answer(resp.get(a["id"]) or "")]
            for a in base]
    c.rowmeta["AI responses"] = [{"id": a["id"]} for a in base]
    T["AI responses"] = (["Brand", "Platform", "Topic", "Question", "Brand is subject", "Search volume", "Answer date", "Answer"], rows)
    lab = [a for a in c.answers if a["label"]]
    rows = [[c.sites[a["site"]]["name"], PLAT[a["platform"]], tmap.get(str(a["id"]), ""), a["question"], (a["label"] or "").title(),
             clean_answer(a["x"].get("quote") or "", True), clean_answer(resp.get(a["id"]) or "")] for a in lab]
    c.rowmeta["Recommendation labels"] = [{"id": a["id"]} for a in lab]
    T["Recommendation labels"] = (["Brand", "Platform", "Topic", "Question", "Label", "Quote", "Answer"], rows)
    tp = c.extra("p1_topics") or {}
    rows, tmeta = [], []
    for t in tp.get("topics") or []:
        weak_all = t["name"] in (tp.get("weak") or [])
        wbp = tp.get("weak_by_platform") or {}
        for lab, x, wk in [("All", t, weak_all)] + [(PLAT[p], (t.get("plat") or {}).get(p), t["name"] in (wbp.get(p) or [])) for p in ("chatgpt", "aio")]:
            if not x:
                continue
            for s in c.sites:
                v = (x.get("shares") or {}).get(str(s["idx"]), 0)
                rows.append([t["name"], s["name"], lab, (x.get("by_site") or {}).get(str(s["idx"]), 0), x.get("total", 0), round(v * 100, 1),
                             "Yes" if (wk and s["idx"] == 0) else ("No" if s["idx"] == 0 else ""), "Yes" if x.get("thin") else "No"])
                tmeta.append({"topic": t["name"], "site": s["idx"]})
    c.rowmeta["Topics"] = tmeta
    if rows:
        T["Topics"] = (["Topic", "Brand", "Platform", "Brand answers in topic", "All answers in topic", "Share %", "Weak?", "Thin?"], rows)
    rows, fsm = [], []
    for s in c.sites:
        for k, cell in ((s.get("p3") or {}).get("cells") or {}).items():
            p, q = k.split("|")
            rows.append([s["name"], PLAT[p], Q_SHORT.get(q, q), cell.get("n"), cell.get("total"),
                         None if cell.get("agree") is None else round(cell["agree"] * 100), " · ".join(cell.get("consensus") or [])])
            fsm.append({"site": s["idx"], "platform": p, "q": q, "cons": list(cell.get("consensus") or [])})
    c.rowmeta["Fact sheets"] = fsm
    T["Fact sheets"] = (["Brand", "Platform", "Question", "Answers stating", "Answers read", "Agreement %", "Consensus"], rows)
    # P4: one row per brand (decided 15 Dec): report figure, the 12 monthly values as columns, keyword check
    tls = c.timelines()
    months = next((([m for m, _ in tl]) for tl in tls.values() if tl), [])
    kf = (c.extra("p4_keywords_full") or {}).get("sites") or {}
    kfx = c.extra("p4_keywords_full") or {}
    krows, rows = [], []
    c.recon_rows = []
    for s_ in c.sites:
        tl = dict(tls.get(s_["idx"]) or [])
        rep = (s_.get("p4") or {}).get("volume")
        last3 = months[-3:]
        d = kf.get(str(s_["idx"])) or {}
        kws = d.get("keywords") or []
        ins = sum(k.get("volume") or 0 for k in kws if k.get("in_p4_scope")) if kws else None
        allk = sum(k.get("volume") or 0 for k in kws) if kws else None
        dif = None if (ins is None or not rep) else (ins - rep) / rep
        ok = "n/a" if dif is None else ("Matches" if abs(dif) <= 0.15 else "Differs")
        note = ("" if not d.get("truncated") else f"Keyword list capped at {len(kws)} of {d.get('count')}. ") + \
               ("Report figure is the current volume; it differs from the keyword sum only if this snapshot was scored before the 16 Dec change." if ok == "Differs" else "")
        tr = (s_.get("p4") or {}).get("trend")
        rows.append([s_["name"], c.country_label, rep, (s_.get("p4") or {}).get("timeline_3m_avg", round(sum(tl.get(m) or 0 for m in last3) / len(last3)) if last3 else None),
                     None if tr is None else round(tr * 100, 1)] +
                    [None if tl.get(m) is None else round(tl.get(m)) for m in months] +
                    [ins, allk, None if dif is None else round(dif * 100, 1), ok, note])
        asof = kfx.get("fetched") or ""
        for k in kws:
            krows.append([s_["name"], c.country_label, k.get("keyword"), k.get("volume"), f"Current (Ahrefs, fetched {asof})",
                          "Yes" if k.get("in_p4_scope") else "No"])
    T["Search demand"] = (["Brand", "Country", "Report figure (current monthly search volume)", "3-month timeline average (for reference)", "Year-on-year trend % from timeline (last 3 months vs same 3 a year earlier, capped ±50)"] + months +
                          ["Brand-name keyword volume (current)", "All listed keywords volume (current)", "Keyword vs report figure %", "Check", "Note"], rows)
    if krows:
        T["Search demand by keyword"] = (["Brand", "Country", "Keyword", "Volume", "Volume as of", "Counted in report figure?"], krows)
    h = c.health()
    rows = []
    if h and h.get("metrics"):
        m = h["metrics"]
        rows = [["Health score", round(m.get("health_score") or 0, 1), (h.get("date") or "")[:10]],
                ["AI Discoverability", round(m.get("ai_score") or 0, 1) if m.get("ai_score") is not None else None, (h.get("date") or "")[:10]]]
    T["Site Audit"] = (["Metric", "Value", "Crawl date"], rows)
    rows = []
    for s in c.sites:
        t = c.traffic(s)
        if not t:
            continue
        for r in t["rows"]:
            rows.append([s["name"], r["label"], round(r["est_visits"]), round(r["share"] * 100, 1),
                         None if r.get("compare_est_visits") is None else round(r["compare_est_visits"])])
    T["AI traffic"] = (["Brand", "Channel", "Visits (12 mo)", "Share of visits %", "Visits (previous 12 mo)"], rows)
    rows = []
    for s in c.sites:
        cn = (s.get("p7") or {}).get("raw_counts") or {}
        for k, lab in (("web", "Web pages"), ("reddit", "Reddit threads"), ("youtube", "YouTube videos")):
            sp_ = ((s.get("p7") or {}).get("sample_precision") or {}).get(k) or {}
            pr = sp_.get("precision")
            rows.append([s["name"], lab, cn.get(k), ((s.get("p7") or {}).get("counts") or {}).get(k) if sp_ else None,
                         None if pr is None else round(pr * 100), sp_.get("judged"), sp_.get("yes"),
                         "Yes" if k in ((s.get("p7") or {}).get("sources_used") or []) else "No"])
    T["Web mentions"] = (["Brand", "Source", "Mentions (full index, raw)", "Adjusted mentions (scored)", "Precision % (sample judged yes)",
                          "Sample items judged", "Judged yes", "Counted in score"], rows)
    from applications import _ai_search_score_p7sample as _p7s
    try:
        _items = _p7s.sample_rows(c.sub.id, c.sites)
    except Exception:  # noqa: BLE001
        _items = []
    for key, tab, ch in (("web", "Web pages judged", "Domain"), ("reddit", "Reddit threads judged", "Subreddit"), ("youtube", "YouTube videos judged", "Channel")):
        its = [x for x in _items if x["source"] == key]
        if its:
            T[tab] = (["Brand", "Really this brand?", "Reason", "Title", "URL", "Snippet", ch] + (["Traffic", "DR"] if key == "web" else ["Views" if key == "youtube" else "Keyword volume"]),
                      [[x["name"] if False else x["site"], x["label"] or "not judged", x["reason"], x["title"], x["url"], x["snippet"], x["channel"]] +
                       ([None if x["traffic"] is None else round(x["traffic"]), x["dr"]] if key == "web" else [x["traffic"]]) for x in its])
    # ---- extra tabs (stored snapshot result + ass_snapshot_extras only) ----
    nm = lambda i: c.sites[int(i)]["name"] if int(i) < len(c.sites) else str(i)  # noqa: E731
    sent = c.extra("p2_sentiment") or {}
    rows = []
    for p in sc.PLATFORMS:
        for i, v in (sent.get(p) or {}).items():
            n = v.get("mentioned") or 0
            rows.append([PLAT[p], nm(i), n, v.get("positive"), v.get("neutral"), v.get("negative"),
                         round(100 * (v.get("positive") or 0) / n, 1) if n else None,
                         round(100 * (v.get("negative") or 0) / n, 1) if n else None])
    if rows:
        T["Sentiment"] = (["Platform", "Brand", "Answers mentioning", "Positive", "Neutral", "Negative", "Positive %", "Negative %"], rows)
    cp = cited_pages(c)
    rows = []
    for pg in (cp or {}).get("pages") or []:
        for a in pg["answers"]:
            rows.append([pg["url"], pg["domain"], pg["title"], a["competitor"], PLAT[a["platform"]], a["question"], a["date"], a["excerpt"]])
    if rows:
        T["Cited pages"] = (["Page URL", "Domain", "Title", "Competitor named", "Platform", "Question", "Answer date", "Answer excerpt"], rows)
    dr = c.extra("p3_drift") or {}
    rows = []
    for p, pv in (dr.get("platforms") or {}).items():
        for q, v in (pv.get("questions") or {}).items():
            rows.append([PLAT.get(p, p), Q_SHORT.get(q, q), dr.get("old_date"), v.get("n_old"), v.get("n_now"),
                         None if v.get("agree_old") is None else round(v["agree_old"] * 100),
                         None if v.get("agree_now") is None else round(v["agree_now"] * 100),
                         "Yes" if v.get("changed") else "No", " · ".join(v.get("old") or []), " · ".join(v.get("now") or [])])
    if rows:
        T["Drift"] = (["Platform", "Question", "Older answers from", "Older answers read", "Current answers read", "Agreement before %",
                       "Agreement now %", "Changed", "Before (consensus)", "Now (consensus)"], rows)
    cu = [a for a in c.answers if a["source"] == "custom"]
    if cu:
        ids = [a["id"] for a in cu]
        rsp = {r.id: r.response for r in db_session.query(sc.AssAnswer.id, sc.AssAnswer.response).filter(sc.AssAnswer.id.in_(ids)).all()}
        T["Custom-prompt answers"] = (["Brand", "Platform", "Source", "Question", "Answer date", "Answer"],
                                      [[c.sites[a["site"]]["name"], PLAT[a["platform"]], "Custom prompt", a["question"], a["date"], clean_answer(rsp.get(a["id"]) or "")] for a in cu])
        c.rowmeta["Custom-prompt answers"] = [{"id": a["id"]} for a in cu]
    kw = (c.extra("p4_keywords") or {}).get("keywords") or []
    if kw:
        T["Top branded keywords"] = (["Keyword", "Monthly volume", "Global volume", "Keyword difficulty"],
                                     [[k.get("keyword"), k.get("volume"), k.get("global_volume"), k.get("difficulty")] for k in kw])
    iss = (c.extra("p5_issues") or {}).get("issues") or []
    if iss:
        T["Site Audit issues"] = (["Issue", "Severity", "Pages affected", "Change", "How to fix", "Example URLs"],
                                  [[x.get("name"), x.get("level"), x.get("count"), x.get("change"), x.get("fix"), " ; ".join(x.get("examples") or [])] for x in iss])
    p5f = c.extra("p5_full") or {}
    if p5f.get("issues"):
        T["Site Audit all issues"] = (["Issue", "Level", "Type", "AI discoverability", "Pages affected", "Change vs previous crawl", "Crawl date", "Affected URLs in table"],
                                      [[x["name"], x["level"], x["type"], "Yes" if x.get("ai") else "No", x["count"],
                                        x["change"] if x.get("compared") else "no previous crawl", (x.get("crawl_date") or "")[:10], x["urls_status"]] for x in p5f["issues"]])
    if p5f.get("urls"):
        T["Site Audit affected URLs"] = (["Issue", "Level", "Type", "URL", "Crawl date"],
                                         [[u["issue"], u["level"], u["type"], u["url"], (u.get("crawl_date") or "")[:10]] for u in p5f["urls"]])
    tr = c.extra("p6_traffic") or {}
    rows = []
    for i, v in tr.items():
        for m in v.get("series") or []:
            ai, tot = m.get("ai") or 0, m.get("total") or 0
            rows.append([nm(i), m["month"], round(ai), round(max(tot - ai, 0)), round(tot), round(100 * ai / tot, 2) if tot else None])
    if rows:
        T["Monthly visits"] = (["Brand", "Month", "AI visits", "Other visits (Direct + other)", "Total visits", "AI share %"], rows)
    rows, rows2, rows3 = [], [], []
    for i, v in tr.items():
        for r in v.get("top_referrers") or []:
            rows.append([nm(i), r.get("label"), round(r.get("visits") or 0), round((r.get("share") or 0) * 100, 1)])
        for r in v.get("landing") or []:
            rows2.append([nm(i), r.get("label"), round(r.get("visits") or 0), round((r.get("share") or 0) * 100, 1)])
        g = v.get("g3") or {}
        if g:
            for lab, a, b in (("AI visits", g.get("ai_last"), g.get("ai_prev")), ("Direct visits", g.get("direct_last"), g.get("direct_prev"))):
                ch = None if not b or a is None else round(100 * (a - b) / b, 1)
                rows3.append([nm(i), lab, ", ".join(g.get("last") or []), None if a is None else round(a),
                              ", ".join(g.get("prev") or []), None if b is None else round(b), ch])
    if rows:
        T["AI referrers"] = (["Brand", "AI referrer", "AI visits (12 mo)", "Share of AI visits %"], rows)
    if rows2:
        T["AI landing pages"] = (["Brand", "Landing page URL", "AI visits (12 mo)", "Share of AI visits %"], rows2)
    if rows3:
        T["3 vs 3 months"] = (["Brand", "Channel", "Last 3 months", "Visits (last 3)", "Same 3 months 6 mo earlier", "Visits (earlier 3)", "Change %"], rows3)
    p7 = c.extra("p7_mentions") or {}
    rows = [[d["domain"], d.get("pages"), round(d.get("traffic") or 0), d.get("dr"), d.get("example")] for d in (p7.get("web") or {}).get("domains") or []]
    if rows:
        T["Web pages (sample)"] = (["Domain", "Pages in sample", "Est. monthly traffic", "DR", "Example URL"], rows)
    rows = [[d["name"], d.get("threads")] for d in (p7.get("reddit") or {}).get("subreddits") or []]
    if rows:
        T["Reddit threads (sample)"] = (["Subreddit", "Threads in sample"], rows)
    rows = [[d["name"], d.get("videos")] for d in (p7.get("youtube") or {}).get("channels") or []]
    if rows:
        T["YouTube videos (sample)"] = (["Channel", "Videos in sample"], rows)
    try:
        from applications import _ai_search_score_rawx as _rx
        _rx.extend(c, T)
    except Exception:  # noqa: BLE001  (raw companions must never break the report)
        import logging
        logging.getLogger(__name__).exception('rawx extend failed')
    return T


# tab -> (platform badge, where the data comes from)
TAB_META = {
    "Share of voice": ("All", "Full Brand Radar index (all mentions), not the stored answers."),
    "Topics": ("All", SUB_POOL + "; topics grouped by an LLM."),
    "AI responses": ("All", "Stored pool of up to 200 most-searched answers per brand and platform; topic is an LLM assignment."),
    "Recommendation labels": ("All", "LLM reading of the stored 200-answer pool (answers where the brand is the subject)."),
    "Sentiment": ("All", "LLM reading of the stored answers that mention each brand."),
    "Cited pages": ("All", "Pages cited in stored answers that name a competitor and not your brand (top 10 pages)."),
    "Fact sheets": ("All", "Consistency is scored for the submitting brand only; competitor rows are shown for comparison. LLM fact-sheet questions asked of the stored answers."),
    "Drift": ("All", "Older vs. current consensus per question, from stored answers."),
    "Custom-prompt answers": ("All", "Answers from your custom prompts (source = custom prompt); used on the 'now' side of drift only."),
    "Search demand": ("All", "One row per brand. Report figure = CURRENT monthly search volume of the exact brand-name keyword(s) (Brand Radar search demand results; the same sum as the keyword-level table, so report and export match). The 12 monthly timeline values are shown for context; the year-on-year trend still comes from the timeline (last 3 complete months vs the same 3 a year earlier). Check = report figure vs the keyword sum (Matches = within 15%)."),
    "Search demand by keyword": ("All", "Brand Radar search_demand_results per brand (same brand entity and country as the P4 timelines). Volume = Ahrefs' current rounded monthly volume per keyword (no per-month keyword history exists). P4 counts only keywords equal to the brand name (query_scope brand_name_only); other branded keywords are listed for context (flag column)."),
    "Search demand reconciliation": ("All", "Per brand: report figure (current monthly volume) and latest timeline month from the timelines vs the sum of the keyword rows. Result = Matches when within 15% of the latest month; Differs rows are explained in the Note column."),
    "Top branded keywords": ("All", "Brand keywords of the main brand with the highest search volume (sample, top rows)."),
    "Site Audit": ("n/a", "Latest Ahrefs Site Audit crawl."),
    "Site Audit issues": ("n/a", "Latest Ahrefs Site Audit crawl; examples are a sample of affected URLs."),
    "Site Audit all issues": ("n/a", "Every issue with affected pages from the latest Ahrefs Site Audit crawl (get_project_issues), none left out. Ahrefs 'Critical' is shown as Error. Change is blank when there was no previous crawl to compare."),
    "Site Audit affected URLs": ("n/a", "One row per affected URL for every Error, Warning and AI-discoverability issue (Site Audit export), up to 500 URLs per issue; the 'Affected URLs in table' column of the all-issues table says when an issue was capped. Notice-level issues outside AI discoverability are not listed."),
    "AI traffic": ("All", "Ahrefs Site Explorer traffic estimate by channel, last 12 months."),
    "Monthly visits": ("All", "Ahrefs Site Explorer estimated visits per month (AI vs. everything else)."),
    "3 vs 3 months": ("All", "Last 3 complete months vs the same 3 months 6 months earlier (the P6 growth comparison), AI and Direct visits."),
    "AI referrers": ("All", "Ahrefs Site Explorer: AI chatbots sending visits, last 12 months (top referrers)."),
    "AI landing pages": ("All", "Ahrefs Site Explorer: pages receiving AI visits, last 12 months (top pages)."),
    "Web mentions": ("All", "Brand Radar full-index counts per source (raw), scaled by the share of a sample judged to be really this brand (adjusted; the adjusted count is scored)."),
    "Web pages judged": ("All", "Sample of up to 100 web pages matching each brand's name, with an AI model's 'Really this brand?' label (precision = share Yes)."),
    "Reddit threads judged": ("All", "Sample of up to 100 Reddit results (report country) matching each brand's name, with the 'Really this brand?' label."),
    "YouTube videos judged": ("All", "Sample of up to 100 YouTube videos matching each brand's name, with the 'Really this brand?' label."),
    "Web pages (sample)": ("All", "Sample of the first ~100 web pages mentioning the brand, grouped by domain (not the full index)."),
    "Reddit threads (sample)": ("All", "Sample of Reddit threads mentioning the brand, grouped by subreddit (not the full index)."),
    "YouTube videos (sample)": ("All", "Sample of YouTube videos mentioning the brand, grouped by channel (not the full index)."),
}
PILLAR_TABS = {
    "P1": ["Share of voice", "Topics", "AI responses"],
    "P2": ["Recommendation labels", "Sentiment", "Cited pages"],
    "P3": ["Fact sheets", "Drift", "Custom-prompt answers"],
    "P4": ["Search demand", "Search demand by keyword", "Top branded keywords"],
    "P5": ["Site Audit", "Site Audit issues", "Site Audit all issues", "Site Audit affected URLs"],
    "P6": ["AI traffic", "Monthly visits", "3 vs 3 months", "AI referrers", "AI landing pages"],
    "P7": ["Web mentions", "Web pages judged", "Reddit threads judged", "YouTube videos judged", "Web pages (sample)", "Reddit threads (sample)", "YouTube videos (sample)"],
}

# raw companion tabs (15 Dec, owner decision: always show raw data) -- see _ai_search_score_rawx.py
from applications import _ai_search_score_rawx as _rawx  # noqa: E402
for _k, _tabs in _rawx.NEW_TABS.items():
    PILLAR_TABS[_k] = PILLAR_TABS[_k] + [t for t in _tabs if t not in PILLAR_TABS[_k]]
TAB_META.update(_rawx.NEW_META)


def _raw_fp(c: Ctx):
    import hashlib
    return hashlib.md5((json.dumps(c.extras, default=str, sort_keys=True) + f"|{len(c.answers)}|{c.snap.id}").encode()).hexdigest()[:10]


def raw_tables(c: Ctx, full=True):
    """Cached wrapper (per snapshot + fingerprint of extras/answers). Restores c.rowmeta. ~3s uncached, ~0.1s cached."""
    key = "rawt_" + _raw_fp(c)
    got = _cache_get(c.snap.id, key)
    if got:
        c.rowmeta = got["meta"]
        return collections.OrderedDict((n, (h, rows)) for n, h, rows in got["t"])
    T = _raw_tables_build(c, full)
    try:
        _cache_put(c.snap.id, key, {"t": [[n, h, r] for n, (h, r) in T.items()], "meta": c.rowmeta})
        _cache_put(c.snap.id, "rawc_" + _raw_fp(c), {"n": {n: len(r) for n, (h, r) in T.items()}})
    except Exception:  # noqa: BLE001
        db_session.rollback()
    return T


def raw_counts(c: Ctx):
    got = _cache_get(c.snap.id, "rawc_" + _raw_fp(c))
    if got:
        return got["n"]
    raw_tables(c)
    return {n: len(r) for n, (h, r) in raw_tables(c).items()}


def csv_bytes(headers, rows):
    b = io.StringIO()
    w = csv.writer(b)
    w.writerow(headers)
    w.writerows(rows)
    return b.getvalue().encode("utf-8-sig")


# ------------------------------------------------------------------ tips (rules + numbers, "Tool: endpoint" tags)
def tips(c: Ctx, key):
    b, T = c.brand, []
    S = c.sites
    comp = S[1:]
    if key == "P1":
        sh = p1_shares(c)
        for p in sc.PLATFORMS:
            lv, ls = leader(c, lambda s: sh[p][s["idx"]])
            mine = sh[p][0]
            if lv and mine is not None and ls["idx"] != 0 and lv - mine > 0.03:
                T.append((f"Close the {PLAT[p]} gap: find the topics where {ls['name']} is named and you are not, and publish original content on them ({pct(mine)} vs {pct(lv)} of named mentions).",
                          "Brand Radar: Share of voice"))
        T.append(("Identify content gaps where competitors outperform you (the topics and prompts where they are named and you are not), and create quality content with original information to improve your authority on those topics.", "Brand Radar: Share of voice"))
        if b["pillars"].get("P1") is not None and b["pillars"]["P1"] >= 99:
            T.insert(0, ("You hold the largest share of AI mentions in this set. Protect it by keeping key pages current.", "Brand Radar: Share of voice"))
    elif key == "P2":
        p2 = b.get("p2") or {}
        if p2.get("n"):
            T.append((f"Make your positioning explicit on the pages AI reads: who you are best for and what you do better than named alternatives, backed by proof such as data, customer results and reviews (recommended in {pct(p2['pct_recommended'])} of {p2['n']} answers).", "Brand Radar: AI responses"))
            neg_n = (p2.get("negative") or 0) + (p2.get("mixed") or 0)
            if neg_n:
                T.append((f"Read the negative points in the quotes above (pricing, plan limits, missing features) and fix the underlying point on your site, or publish evidence that answers the objection ({neg_n} answers name a negative point about you, {p2.get('mixed') or 0} of them still recommend you).", "Brand Radar: AI responses"))
        lv, ls = leader(c, lambda s: (s.get("p2") or {}).get("pct_recommended"))
        if ls and ls["idx"] != 0:
            T.append((f"Study the pages AI cites for {ls['name']} and close the gap with content that makes a clearer, better-evidenced case ({ls['name']} is recommended in {pct(lv)} of its answers).", "Brand Radar: AI responses"))
    elif key == "P3":
        cells = (b.get("p3") or {}).get("cells") or {}
        ok = [(k, v) for k, v in cells.items() if v.get("agree") is not None and v["n"] >= 10]
        if ok:
            k, v = min(ok, key=lambda t: t[1]["agree"])
            T.append((f"Write one clear, factual sentence for '{Q_SHORT[k.split('|')[1]]}' and use it on your homepage, About page, LinkedIn and review profiles so AI finds the same fact everywhere (lowest agreement, {pct(v['agree'])}).", "Brand Radar: AI responses"))
        low = [Q_SHORT[k.split('|')[1]] for k, v in cells.items() if v.get("total") and v["n"] / v["total"] < 0.3]
        if low:
            T.append((f"Publish a plain-text fact page that answers each directly: {', '.join(sorted(set(low)))}.", "Brand Radar: AI responses"))
        if not cells:
            T.append(("Grow mentions first, so AI has enough to say about you to check for consistency (see Share of voice).", "Brand Radar: AI responses"))
    elif key == "P4":
        p4 = b.get("p4") or {}
        lv, ls = leader(c, lambda s: (s.get("p4") or {}).get("volume"))
        if ls and ls["idx"] != 0 and lv:
            T.append((f"Build brand-name demand with digital PR, partnerships, original research and community presence that make people search for you by name ({num(p4.get('volume'))} brand searches a month (current volume) vs {num(lv)} for {ls['name']}).", "Brand Radar: Search demand"))
        if p4.get("trend") is not None:
            T.append(((" Find what drove the drop in branded search and respond." if p4["trend"] < 0 else " Keep feeding the branded-search momentum.").strip()
                      + f" ({pct(p4['trend'], 0, True)} vs a year earlier)", "Brand Radar: Search demand"))
    elif key == "P5":
        p5 = b.get("p5") or {}
        if p5.get("score") is not None:
            if p5.get("ai") is not None and p5["ai"] < 80:
                T.append((f"Open the Site Audit AI Discoverability issues and fix the critical ones first: crawler access in robots.txt, indexability, schema, llms.txt (score {p5['ai']:.0f}).", "Site Audit: Health score"))
            if p5.get("health") is not None and p5["health"] < 80:
                T.append((f"Fix crawl errors, broken links and redirect chains so AI crawlers can reach every key page (health score {p5['health']:.0f}).", "Site Audit: Health score"))
            if not T:
                T.append(("Re-crawl after big site changes to keep technical readiness solid.", "Site Audit: Health score"))
        T.append(("Technical readiness is measured for your site only; competitors are not crawled.", "Site Audit: Health score"))
    elif key == "P6":
        p6 = b.get("p6") or {}
        lv, ls = leader(c, lambda s: (s.get("p6") or {}).get("ai_share"))
        if p6.get("ai_share") is not None and ls and ls["idx"] != 0:
            T.append((f"Identify content gaps where competitors outperform you, and create quality content with information to improve authority (AI sends {pct(p6['ai_share'], 2)} of your visits vs {pct(lv, 2)} for {ls['name']}).", "Traffic Explorer: Traffic breakdown"))
        if p6.get("ai_trend") is not None:
            T.append((f"Refresh and extend the pages that earn AI and direct visits (AI + direct visits {pct(p6['ai_trend'], 0, True)}, last 3 full months vs the same 3 months 6 months earlier).", "Traffic Explorer: Traffic breakdown"))
        T.append(("Note: much AI-assistant traffic arrives as 'direct', so this pillar counts AI plus direct visits.", "Traffic Explorer: Traffic breakdown"))
    elif key == "P7":
        _p = lambda s_: (s_.get("p7") or {}).get("counts") or (s_.get("p7") or {}).get("raw_counts") or {}  # noqa: E731  adjusted counts
        cn = _p(b)
        for k, lab in (("web", "web pages"), ("reddit", "Reddit threads"), ("youtube", "YouTube videos")):
            lv, ls = leader(c, lambda s, k=k: _p(s).get(k))
            if ls and ls["idx"] != 0 and lv and (cn.get(k) or 0) < lv / 2:
                T.append((f"Earn coverage on third-party sites that cover your category, in discussion forums and in videos, so AI has more places to learn about you ({ls['name']} has {compact(lv)} {lab.replace('Reddit threads', 'forum threads')} naming it vs your {compact(cn.get(k) or 0)}).", f"Brand Radar: {'Web pages' if k == 'web' else 'Reddit' if k == 'reddit' else 'YouTube'}"))
    return T[:4]


def low_visibility(c: Ctx) -> bool:
    """<15 subject AI answers (both platforms) OR grade Weak/Invisible OR P1 < 25."""
    b = c.brand
    n = (b.get("p2") or {}).get("n") or 0
    p1 = b["pillars"].get("P1")
    return n < 15 or b.get("grade") in ("Weak", "Invisible") or (p1 is not None and p1 < 25)


OFFSITE_TIP = ("Build off-site mentions across the web: get your brand named on third-party sites, publications, review and listing sites, discussion forums and video, "
               "because AI learns about brands from what others say about them.", "Brand Radar: Web pages")


def priorities(c: Ctx):
    act = c.active()
    tot = sum(act.values()) or 1
    rank = sorted(act, key=lambda k: -(act[k] / tot * (100 - c.brand["pillars"][k])))
    out = []
    if low_visibility(c):
        out.append((PILLARS["P7"][1], OFFSITE_TIP[0], OFFSITE_TIP[1], PILLARS["P7"][2], "P7"))
        rank = [k for k in rank if k != "P7"]
    for k in rank:
        if len(out) >= 4:
            break
        t = tips(c, k)
        if t:
            out.append((PILLARS[k][1], t[0][0], t[0][1], PILLARS[k][2], k))
    return out
