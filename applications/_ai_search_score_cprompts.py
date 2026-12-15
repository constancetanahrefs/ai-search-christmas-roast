"""Run custom prompts on Brand Radar for an AI Search Score submission + the daily follow-up check.

Used by the Console app (background jobs) and by ~/workspace/scripts/ass_custom_prompts_tick.py.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import requests
from src.db import session_scope

from applications._ai_search_score_models import AssCustomPrompts, AssSubmission, AssSuggestion

import config  # noqa: E402
from src.connectors import invoke as _invoke, ConnectorError as _CE  # noqa: E402
SECRET = config.AHREFS_SECRET
BR = "ahrefs_brand_radar."
PILOT_REPORT_ID = ""  # set to a report id you manage by hand; the daily tick then only counts it
MIN_REMAINING = 200
MIN_AGE = timedelta(days=1)     # earliest we disable a platform that has answers
MAX_AGE = timedelta(days=3)     # give up waiting for answers
ACTIVE = ("creating", "running", "chatgpt_done")
PROMPTS = [
    "What does {brand} ({domain}) do?",
    "What products or services does {brand} offer?",
    "What are the pros and cons of {brand}?",
    "Who is {brand} best for?",
    "How much does {brand} cost?",
]
# get_report_full field -> update_report arg
INTERVAL_MAP = {
    "update_interval_chat_gpt": "update_interval_chatgpt", "update_interval_gemini": "update_interval_gemini",
    "update_interval_perplexity": "update_interval_perplexity", "update_interval_copilot": "update_interval_copilot",
    "update_interval_grok": "update_interval_grok", "update_interval_claude": "update_interval_claude",
    "update_interval_google_ai_overviews": "update_interval_google_ai_overviews",
    "update_interval_google_ai_mode": "update_interval_google_ai_mode",
}


class CPError(RuntimeError):
    pass


def call(cap: str, args: dict, timeout: int = 150) -> dict:
    # Routed through src.connectors so the api_v3 / connector backend choice applies here too.
    # (The original hand-rolled its own requests.post to the connector proxy: two call paths,
    # two sets of retry rules. See docs/LESSONS.md, "One Ahrefs client".)
    try:
        return _invoke(BR + cap, args, secret=SECRET, timeout=timeout) or {}
    except _CE as e:
        raise CPError(f"{cap}: {str(e)[:300]}")


def report_url(report_id: str) -> str:
    return f"https://app.ahrefs.com/brand-radar/reports/{report_id}/overview"


def sub_info(s: AssSubmission) -> dict:
    names = [n for n in (s.search_names or []) if n]
    brand = (names[0] if names else s.brand_name or "").strip()
    note = ""
    country = (s.country or "").lower() or "us"
    if s.worldwide:
        country, note = "us", "Worldwide submission: ran in the US."
    elif not s.country:
        note = "No country set: ran in the US."
    comps = [{"name": c.name, "domain": c.domain, "search_names": [n for n in (c.search_names or []) if n]}
             for c in s.competitors if not c.is_alternative and (c.domain or c.name)]
    return {"sid": s.id, "brand": brand, "keywords": names or [brand], "domain": s.domain, "country": country,
            "note": note, "competitors": comps}


def _brand_entry(keywords, domain):
    return {"keywords": list(keywords), "urls_groups": [{"mode": "subdomains", "urls": [domain]}] if domain else []}


def build_payloads(info: dict, report_id: str = "<report_id from create_report>") -> dict:
    """The exact create / add / update payloads (pure function, no network)."""
    brands = [_brand_entry(info["keywords"], info["domain"])]
    comps = [_brand_entry(c["search_names"] or [c["name"]], c["domain"]) for c in info["competitors"]]
    prompts = [p.format(brand=info["brand"], domain=info["domain"]) for p in PROMPTS]
    name = f"ASS – {info['brand']}"
    intervals = {"update_interval_chatgpt": "daily", "update_interval_google_ai_overviews": "daily"}
    create = {"report_name": name, "brands": brands, "competitors": comps, "countries": [info["country"]]}
    add = {"report_id": report_id, "countries": [info["country"]], "queries": prompts}
    update = {"report_id": report_id, "report_name": name,
              "report": {"brands": brands, "competitors": comps, "niche": []},
              "filters": {"countries": [info["country"]], "text_filter": None}, **intervals}
    return {"create_report": create, "add_custom_queries": add, "update_report": update, "prompts": prompts}


# ---------- run (background job body) ---------------------------------------
def run_job(sid: int, who: str, gid: int | None = None) -> dict:
    """Create the report, add prompts, set daily polling. Resumable: a retry reuses report_id if it exists."""
    with session_scope() as s:
        sub = s.get(AssSubmission, sid)
        info = sub_info(sub)
        row = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
        report_id = row.report_id if row else ""
    try:
        lim = call("get_custom_queries_limits_info", {}, 60)
        if (lim.get("remaining") or 0) < MIN_REMAINING:
            raise CPError(f"Only {lim.get('remaining')} prompt checks left this month (need at least {MIN_REMAINING}); not creating a report.")
        pl = build_payloads(info)
        if not report_id:
            report_id = call("create_report", pl["create_report"]).get("report_id")
            if not report_id:
                raise CPError("create_report returned no report_id")
            with session_scope() as s:
                r = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
                r.report_id, r.report_url = report_id, report_url(report_id)
        pl = build_payloads(info, report_id)
        call("add_custom_queries", pl["add_custom_queries"])
        call("update_report", pl["update_report"])
    except Exception as e:  # noqa: BLE001
        with session_scope() as s:
            r = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
            r.status, r.error = "error", str(e)[:500]
        raise
    with session_scope() as s:
        r = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
        r.status, r.error, r.created_at = "running", "", datetime.utcnow()
        r.report_id, r.report_url, r.country, r.prompts, r.note = report_id, report_url(report_id), info["country"], pl["prompts"], info["note"]
        if gid:
            g = s.get(AssSuggestion, gid)
            if g:
                g.status, g.resolved_at, g.resolved_by = "applied", datetime.utcnow(), who
    return {"report_id": report_id, "report_url": report_url(report_id), "note": info["note"]}


def begin(sid: int, who: str):
    """Reserve the row (status creating). Returns (ok, message). Idempotent guard."""
    with session_scope() as s:
        row = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
        if row and row.status not in ("error", "none"):
            return False, f"Custom prompts already {row.status.replace('_', ' ')} for this submission."
        if not row:
            row = AssCustomPrompts(submission_id=sid)
            s.add(row)
        row.status, row.error, row.created_by = "creating", "", who
        row.created_at = datetime.utcnow()
    return True, ""


# ---------- follow-up check ---------------------------------------------------
def count_answers(report_id: str, country: str, model: str) -> int:
    res = call("ai_responses_results", {
        "pagination": {"limit": 0, "offset": 0},
        "filters": {"country": [country], "models": [model], "date": None},
        "queries_dataset_filter": "only_custom_queries", "report_id": report_id,
        "report": {"brands": [], "competitors": [], "niche": []}}, 120)
    return int(res.get("total_results") or 0)


def _disable_payload(full: dict, off_chatgpt: bool, off_aio: bool) -> dict:
    if full.get("attached_project") or (full.get("filters") or {}).get("nested_text_filter"):
        raise CPError("Report has an attached project or text filter; not overwriting it automatically.")
    args = {"report_id": full["id"], "report_name": full.get("name"), "report": full["report"],
            "filters": {"countries": (full.get("filters") or {}).get("countries") or [], "text_filter": None}}
    for src, dst in INTERVAL_MAP.items():
        args[dst] = (full.get(src) or "Disabled").lower()
    if off_chatgpt:
        args["update_interval_chatgpt"] = "disabled"
    if off_aio:
        args["update_interval_google_ai_overviews"] = "disabled"
    return args


def check_row(sid: int, allow_disable: bool = True, now: datetime | None = None, dry_run: bool = False) -> dict:
    """Read the custom answer counts, disable platforms per the 1-3 day rule, update the row. Idempotent."""
    now = now or datetime.utcnow()
    with session_scope() as s:
        r = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
        if r and r.report_id == PILOT_REPORT_ID:
            allow_disable = False  # pilot is handled by hand: count only
        if not r or not r.report_id or r.status not in ACTIVE[1:]:
            return {"skipped": True, "status": r.status if r else "none"}
        d = {"report_id": r.report_id, "country": r.country or "us", "created": r.created_at,
             "cg_off": r.chatgpt_disabled_at, "aio_off": r.aio_disabled_at, "cg": r.chatgpt_answers, "aio": r.aio_answers}
    cg, aio = d["cg"], d["aio"]
    if not d["cg_off"]:
        cg = count_answers(d["report_id"], d["country"], "chatgpt")
    if not d["aio_off"]:
        aio = count_answers(d["report_id"], d["country"], "google_ai_overviews")
    age = now - d["created"]
    off_cg = (not d["cg_off"]) and allow_disable and ((age >= MIN_AGE and cg > 0) or age >= MAX_AGE)
    off_aio = (not d["aio_off"]) and allow_disable and ((age >= MIN_AGE and aio > 0) or age >= MAX_AGE)
    if (off_cg or off_aio) and not dry_run:
        full = call("get_report_full", {"report_id": d["report_id"]}, 60)
        call("update_report", _disable_payload(full, off_cg, off_aio))
    with session_scope() as s:
        r = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
        r.chatgpt_answers, r.aio_answers, r.last_checked_at = cg, aio, now
        if not dry_run:
            if off_cg:
                r.chatgpt_disabled_at = now
            if off_aio:
                r.aio_disabled_at = now
            r.error = ""
            if r.chatgpt_disabled_at and r.aio_disabled_at:
                r.status = "done" if (r.aio_answers or 0) > 0 else "no_aio"
            elif r.chatgpt_disabled_at:
                r.status = "chatgpt_done"
        out = {"status": r.status, "chatgpt": cg, "aio": aio, "disabled": [n for n, f in (("chatgpt", off_cg), ("aio", off_aio)) if f]}
    return out


def tick(only_sid: int | None = None, dry_run: bool = False) -> list[dict]:
    out = []
    with session_scope() as s:
        q = s.query(AssCustomPrompts.submission_id, AssCustomPrompts.report_id, AssCustomPrompts.status)
        todo = [(a, b) for a, b, st in q if st in ACTIVE[1:] and b and b != PILOT_REPORT_ID and (only_sid in (None, a))]
    for sid, rid in todo:
        try:
            out.append({"sid": sid, "report_id": rid, **check_row(sid, True, dry_run=dry_run)})
        except Exception as e:  # noqa: BLE001
            with session_scope() as s:
                r = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
                if not dry_run:
                    r.error = str(e)[:500]
            out.append({"sid": sid, "report_id": rid, "error": str(e)[:200]})
    return out


# ---------- switch on "Mark ready" ------------------------------------------
def needs_switch(sid: int) -> tuple[bool, str]:
    """True when custom prompts exist but ran with a different country or brand wording than the submission now has."""
    with session_scope() as s:
        r = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
        if not r or not r.report_id or r.report_id == PILOT_REPORT_ID or r.status in ("none", "creating", "error"):
            return False, ""
        info = sub_info(s.get(AssSubmission, sid))
        want_prompts = [p.format(brand=info["brand"], domain=info["domain"]) for p in PROMPTS]
        old_c = (r.country or "us").lower()
        why = []
        if old_c != info["country"]:
            why.append(f"country {old_c.upper()} → {info['country'].upper()}")
        if list(r.prompts or []) != want_prompts:
            why.append(f"brand wording → “{info['brand']}”")
        return bool(why), ", ".join(why)


def switch_job(sid: int, who: str) -> dict:
    """Turn off the old report's polling (kept, not deleted), then start a fresh report with current inputs."""
    with session_scope() as s:
        r = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
        old_id, old_c = r.report_id, (r.country or "us").upper()
    full = call("get_report_full", {"report_id": old_id}, 60)
    call("update_report", _disable_payload(full, True, True))
    with session_scope() as s:
        r = s.query(AssCustomPrompts).filter_by(submission_id=sid).first()
        r.note = ((r.note + " ") if r.note else "") + f"Replaced {datetime.utcnow():%Y-%m-%d}: old report {old_id} ({old_c}) turned off."
        r.report_id, r.report_url, r.status, r.error, r.created_by = "", "", "creating", "", who
        r.chatgpt_answers = r.aio_answers = None
        r.chatgpt_disabled_at = r.aio_disabled_at = r.last_checked_at = None
    return run_job(sid, who)
