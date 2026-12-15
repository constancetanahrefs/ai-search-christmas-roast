"""AI Search Score — curated Ahrefs blog library (table ass_blog_articles) + per-report advice picker (Gemini, library-only).
Library is built by scripts/ass_blog_library.py (every URL fetched: HTTP 200, title read, quotes substring-checked)."""
from __future__ import annotations

import json
import re
from datetime import datetime

from sqlalchemy import JSON, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.db import Base, engine, session_scope
import config

SITUATIONS = ["share_of_voice", "recommendation", "brand_facts", "branded_search", "site_audit", "ai_traffic", "web_mentions", "reddit",
              "youtube", "content_gaps", "authority", "digital_pr", "llms_txt", "schema", "internal_links", "ai_visibility_basics",
              "ai_citations", "brand_awareness", "measurement"]


class AssBlogArticle(Base):
    __tablename__ = "ass_blog_articles"
    id: Mapped[int] = mapped_column(primary_key=True)
    url: Mapped[str] = mapped_column(String(300), unique=True)
    title: Mapped[str] = mapped_column(String(300))
    situations: Mapped[list] = mapped_column(JSON, default=list)
    quotes: Mapped[list] = mapped_column(JSON, default=list)
    actions: Mapped[list] = mapped_column(JSON, default=list)  # [{header, snippet, anchor}] verbatim from the page
    verified_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


def ensure_table():
    Base.metadata.create_all(bind=engine, tables=[AssBlogArticle.__table__])


def upsert(url, title, situations, quotes):
    with session_scope() as s:
        a = s.query(AssBlogArticle).filter_by(url=url).first() or AssBlogArticle(url=url)
        a.title, a.situations, a.quotes, a.verified_at = title, situations, quotes, datetime.utcnow()
        s.add(a)


def library() -> list[dict]:
    with session_scope() as s:
        return [{"url": a.url, "title": a.title, "situations": a.situations or [], "quotes": a.quotes or [], "actions": a.actions or []}
                for a in s.query(AssBlogArticle).order_by(AssBlogArticle.id).all()]


# ---------------------------------------------------------------- per-report advice (cached in ass_snapshot_extras, module "top_advice")
PILLAR_SITUATIONS = {
    "P1": ["share_of_voice", "content_gaps", "authority", "ai_visibility_basics", "measurement"],
    "P2": ["recommendation", "ai_citations", "authority", "content_gaps", "ai_visibility_basics"],
    "P3": ["brand_facts", "schema", "web_mentions", "ai_citations"],
    "P4": ["branded_search", "brand_awareness", "digital_pr", "authority"],
    "P5": ["site_audit", "llms_txt", "schema", "internal_links"],
    "P6": ["ai_traffic", "content_gaps", "authority", "ai_citations", "measurement"],
    "P7": ["web_mentions", "reddit", "youtube", "digital_pr", "brand_awareness"],
}
ADV_SYS = """You write ONE specific, doable action for a brand's AI Search Score report priority. You get the brand's numbers and a numbered list of candidate actions, each a header from a real Ahrefs blog article plus the first sentence under it.
Audition the candidates against the numbers and pick the ONE that is most specific and doable for this brand now (prefer concrete steps over general principles).
Each candidate shows its header and the numbered sentences under it. Also choose the QUOTE: the single most actionable sentence (or 2 ADJACENT sentences) from the picked candidate. The quote must state a concrete step or tactic; never a lead-in, anecdote, personal opinion, statistic or scene-setting sentence (e.g. "This has been my go-to strategy").
Return JSON only: {"pick":<candidate number>,"quote_sentences":[<sentence number>] or [<n>,<n+1>],"advice":"1-2 sentences"}
"advice": at most ONE number in total (a figure, percentage or count), only after the action, else none; max 2 short sentences (max 40 words), plain text. Start DIRECTLY with the action as an imperative verb (e.g. "Audit...", "Publish...", "Pitch..."): never open with the brand's numbers, scores or a description of the situation. Add a supporting number only if essential, after the action, as one short clause. Use the given brand/competitor names only; no invented facts or numbers; do not just repeat the header. Never write "Reddit" or "subreddit": say "discussion forums" instead."""
FORBID = re.compile(r"reddit|subreddit", re.I)
NUM = re.compile(r"\d[\d.,]*\s?(?:%|[kKmM]\b)?")


def _norm(s):
    return re.sub(r"\s+", " ", (s or "").replace("\u2019", "'").replace("\u00a0", " ")).strip()


def validate(item: dict, lib_by_url: dict) -> dict | None:
    """URL must be in the library and header + snippet must be exact (whitespace-normalised) entries of that article's stored actions."""
    art = lib_by_url.get(item.get("url"))
    if not art:
        return None
    act = next((a for a in art["actions"] if _norm(a["header"]) == _norm(item.get("header"))), None)
    txt = (item.get("advice") or "").strip()
    q = _norm(item.get("snippet"))
    if not act or not txt or len(txt) > 500 or FORBID.search(txt) or not q or len(q.split()) > 45:
        return None
    if q not in _norm(" ".join(act.get("sentences") or [act["snippet"]])):  # exact substring of the stored verbatim sentences
        return None
    nums = NUM.findall(txt)
    if len(nums) > 1 or (nums and NUM.search(" ".join(txt.split()[:5]))):  # max one number, never in the opening words
        return None
    url = art["url"] + ("#" + act["anchor"] if act.get("anchor") else "")
    return {"advice": txt, "header": act["header"], "quote": q, "url": url, "title": art["title"]}


def shortlist(lib, sits, used_urls, n=5):
    """Simple scoring: articles tagged for the pillar's situations (earlier situation = higher weight); skip articles already used in this report."""
    cands = []
    for x in lib:
        ov = [sits.index(s) for s in x["situations"] if s in sits]
        if not ov or not x["actions"]:
            continue
        w = sum(1.0 / (1 + i) for i in ov) - (5 if x["url"] in used_urls else 0)
        for a in x["actions"]:
            if FORBID.search(a["header"] + " " + a["snippet"]):  # copy rule: no Reddit/subreddit wording in advice or quotes
                continue
            cands.append((w, x, a))
    cands.sort(key=lambda t: -t[0])
    out, per = [], {}
    for w, x, a in cands:  # max 2 actions per article so the audition spans several articles
        if per.get(x["url"], 0) >= 2:
            continue
        per[x["url"]] = per.get(x["url"], 0) + 1
        out.append((x, a))
        if len(out) >= n * 2:
            break
    return out[:n * 2]


def generate_for_ctx(c, run=None) -> dict:
    """c = report Ctx. {"items": {pillar_key: {advice, header, quote, url, title}}, ...}. Items missing = fall back to fixed tip, no quote."""
    from applications._ai_search_score_report import priorities, tips, PILLARS
    from src.llm import console_openai_client
    lib = library()
    if not lib:   # empty library = nothing to pick from; don't spend LLM calls (load data/blog_library.json first)
        return {"items": {}, "model": config.BLOG_MODEL, "cost": 0.0, "errors": {"all": "blog library is empty"}, "v": 3}
    by_url = {x["url"]: x for x in lib}
    cl = console_openai_client("ai_search_score")
    items, cost, errs, used = {}, 0.0, {}, set()
    for (_t, _txt, _src, _slug, key) in priorities(c):
        low_offsite = key == "P7" and _txt.startswith("Build off-site mentions")
        sits = PILLAR_SITUATIONS.get(key, [])
        cand = shortlist(lib, (['web_mentions', 'digital_pr', 'brand_awareness'] if low_offsite else sits), used)  # ~10 candidates (2 per article max), Gemini auditions them
        tp = tips(c, key)
        facts = {"brand": c.brand["name"], "pillar": PILLARS[key][1], "pillar_score_0_100": c.brand["pillars"].get(key),
                 "competitors": [s["name"] for s in c.sites[1:]], "findings": ([_txt] if low_offsite else [t[0] for t in tp[:3]])}
        user = ("NUMBERS:\n" + json.dumps(facts, default=str) + "\n\nCANDIDATES:\n" +
                "\n".join(f"{i + 1}. [{x['title'][:60]}] HEADER: {a['header']}\n" + "\n".join(f"   s{j + 1}: {t[:230]}" for j, t in enumerate(a.get('sentences') or [a['snippet']]))
                          for i, (x, a) in enumerate(cand)))
        res = None
        for attempt in range(3):
            try:
                msgs = [{"role": "system", "content": ADV_SYS}, {"role": "user", "content": user}]
                if attempt:
                    msgs[1]["content"] += "\n\nPREVIOUS ANSWER REJECTED: advice must have at most one number, none in its first words, no 'Reddit'; the quote must be exact sentences from the candidate."
                r = cl.chat.completions.create(model=config.BLOG_MODEL, temperature=0, max_tokens=6000,
                                               response_format={"type": "json_object"}, messages=msgs)
                u = r.usage.model_dump() if r.usage else {}
                cost += float(u.get("cost") or 0)
                j = json.loads(r.choices[0].message.content)
                if isinstance(j, list):
                    j = next((x for x in j if isinstance(x, dict)), {})
                k = int(j.get("pick") or 0)
                if 1 <= k <= len(cand):
                    x, a = cand[k - 1]
                    ss = a.get("sentences") or [a["snippet"]]
                    qi = [int(i) - 1 for i in (j.get("quote_sentences") or []) if str(i).isdigit() and 1 <= int(i) <= len(ss)][:2]
                    if len(qi) == 2 and qi[1] != qi[0] + 1:
                        qi = qi[:1]
                    quote = " ".join(ss[i] for i in sorted(qi))
                    res = validate({"url": x["url"], "header": a["header"], "snippet": quote, "advice": j.get("advice")}, by_url)
                    if res:
                        used.add(x["url"])
                        break
            except Exception as e:  # noqa: BLE001
                errs[key] = str(e)[:150]
        if res:
            items[key] = res
        else:
            errs.setdefault(key, "no valid output")
    if run is not None:
        run.llm_calls += len(items)
        run.llm_cost += cost
    return {"items": items, "model": config.BLOG_MODEL, "cost": round(cost, 4), "errors": errs, "v": 3,
            "generated_at": datetime.utcnow().isoformat(timespec="seconds")}


def build_ctx(snap_id: int):
    from applications._ai_search_score_report import Ctx
    from applications._ai_search_score_scoring import AssSnapshot, AssSubmission
    with session_scope() as s:
        sn = s.get(AssSnapshot, snap_id)
        sub = s.get(AssSubmission, sn.submission_id)
        s.expunge_all()
    return Ctx(sn, sub)


def backfill(snap_ids=None) -> dict:
    """Generate+cache top_advice for done snapshots (writes only its own extras row; safe beside scoring/enrichment)."""
    from applications import _ai_search_score_enrich as en
    from applications._ai_search_score_scoring import AssSnapshot
    en.ensure_table()
    if snap_ids is None:
        with session_scope() as s:
            snap_ids = [r.id for r in s.query(AssSnapshot).filter_by(status="done").order_by(AssSnapshot.id).all()]
    out = {}
    for i in snap_ids:
        try:
            d = generate_for_ctx(build_ctx(i))
            en.put(i, "top_advice", d, f"LLM ({config.BLOG_MODEL}) over verified Ahrefs blog library")
            out[i] = {"n": len(d["items"]), "cost": d["cost"], "errors": d["errors"]}
        except Exception as e:  # noqa: BLE001
            out[i] = {"error": str(e)[:200]}
        print(i, out[i], flush=True)
    return out


if __name__ == "__main__":
    import sys
    backfill([int(x) for x in sys.argv[1:]] or None)
