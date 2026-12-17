"""AI Search Score — internal app, part 1: submission queue, CSV import, cleanup."""
from __future__ import annotations

import collections
import sys
import threading
from datetime import datetime, timedelta

import requests
from flask import Blueprint, abort, jsonify, render_template, request, url_for
from sqlalchemy import func, or_
from src.db import db_session, session_scope
from src.schemas import validate_json

from applications._ai_search_score_countries import COUNTRIES
from applications._ai_search_score_models import (AssCompetitor, AssImport, AssJob, AssMappingProfile,
                                     AssSubmission, AssSuggestion, AssVerdict, AssCustomPrompts)
from applications import _ai_search_score_cprompts as cp
from applications import _ai_search_score_checks as ck
from applications import _ai_search_score_scoring as sc
from applications._ai_search_score_parse import (automap, brand_from_domain, build_rows, extract_competitors,
                                    parse_rows, portal_password, read_table, split_url, is_valid_domain)
from applications._ai_search_score_schemas import CommitReq, ParseReq, SubmissionCreate, SubmissionSave

NAME = "AI Search Score"
blueprint = Blueprint("ai_search_score", __name__)


@blueprint.app_context_processor
def _portal_ctx():
    return {"portal_url": config.PORTAL_URL}

import config  # noqa: E402
from src.connectors import invoke as _invoke, ConnectorError  # noqa: E402
SECRET = config.AHREFS_SECRET
CONNECTOR = "ahrefs_site_explorer.metrics_by_country"
MAX_COMP = 5
CP_LABEL = {"none": "Not run", "creating": "Creating…", "running": "Running", "chatgpt_done": "ChatGPT done, AIO pending",
            "done": "Done", "no_aio": "No AIO answers", "error": "Error"}
CP_FILTER = {"none": "Not run", "running": "Running", "done": "Done", "no_aio": "No AIO answers"}
STATUS_LABEL = {"new": "New", "cleaned": "Cleaned", "ready": "Ready"}
VERDICT = {"safe": "Safe to run", "caveats": "Run with caveats", "weak": "Expect weak report", "fix": "Fix input first"}
KIND_LABEL = {"domain": "Main site", "competitor": "Competitor", "country": "Country", "ambiguity": "Ambiguous name",
              "name": "Brand name", "ai_answers": "AI answers", "size": "Competitor size", "path": "URL path",
              "mashed": "Squashed name", "strength": "Competitor strength"}
SEV_ORDER = {"high": 0, "medium": 1, "low": 2}


# ---------- helpers ---------------------------------------------------------
def _clean_names(names):
    out = []
    for n in names or []:
        n = (n or "").strip()
        if n and n.lower() not in [o.lower() for o in out]:
            out.append(n[:80])
    return out[:3]


def _flags(s: AssSubmission, dup_domains: set[str]) -> list[str]:
    f = []
    active = [c for c in s.competitors if not c.is_alternative]
    if len(active) < 3:
        f.append("fewer than 3 competitors")
    if s.domain and s.domain in dup_domains:
        f.append("duplicate")
    if not s.domain:
        f.append("needs URL fix")
    if s.ambiguous or any(c.ambiguous for c in active):
        f.append("ambiguous name")
    return f


def _dup_domains() -> set[str]:
    rows = (db_session.query(AssSubmission.domain).filter(AssSubmission.domain != "")
            .group_by(AssSubmission.domain).having(func.count() > 1).all())
    return {r[0] for r in rows}


def _ser(s: AssSubmission, full=False) -> dict:
    d = {
        "id": s.id, "status": s.status, "source": s.source, "brand_name": s.brand_name,
        "domain": s.domain, "scope": s.scope, "path_note": s.path_note, "raw_url": s.raw_url,
        "search_names": s.search_names or [], "ambiguous": s.ambiguous, "category": s.category,
        "country": s.country, "country_detected": s.country_detected, "country_share": s.country_share,
        "worldwide": s.worldwide, "site_audit_project_id": s.site_audit_project_id, "notes": s.notes,
        "portal_password": portal_password(s.domain),
        "raw_comp": s.competitors_raw if full else "",
        "competitors": [{
            "id": c.id, "name": c.name, "domain": c.domain, "search_names": c.search_names or [],
            "ambiguous": c.ambiguous, "category": c.category, "source": c.source,
            "raw_fragment": c.raw_fragment, "is_alternative": c.is_alternative,
        } for c in s.competitors],
    }
    return d


def _fmt_dt(d):
    return d.strftime("%-d %b %H:%M") if d else ""


# ---------- queue -----------------------------------------------------------
@blueprint.route("/")
def index():
    q = (request.args.get("q") or "").strip()
    status = request.args.get("status") or ""
    flag = request.args.get("flag") or ""
    query = db_session.query(AssSubmission)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(AssSubmission.brand_name.ilike(like), AssSubmission.domain.ilike(like),
                                 AssSubmission.source.ilike(like)))
    if status in STATUS_LABEL:
        query = query.filter(AssSubmission.status == status)
    all_rows = query.order_by(func.coalesce(AssSubmission.submitted_at, AssSubmission.created_at).desc(),
                              AssSubmission.id.desc()).all()
    dups = _dup_domains()
    rows = []
    for s in all_rows:
        fl = _flags(s, dups)
        if flag and flag not in fl:
            continue
        rows.append({"s": s, "flags": fl, "ncomp": len([c for c in s.competitors if not c.is_alternative]),
                     "when": _fmt_dt(s.submitted_at or s.created_at)})
    verdicts = {v.submission_id: v.verdict for v in db_session.query(AssVerdict).all()}
    open_n = dict(db_session.query(AssSuggestion.submission_id, func.count())
                  .filter(AssSuggestion.status == "open", AssSuggestion.severity != "low")
                  .group_by(AssSuggestion.submission_id).all())
    verdict = request.args.get("verdict") or ""
    if verdict in VERDICT:
        rows = [r for r in rows if verdicts.get(r["s"].id) == verdict]
    for r in rows:
        r["verdict"] = verdicts.get(r["s"].id, "")
        r["open"] = open_n.get(r["s"].id, 0)
    cps = {c.submission_id: c.status for c in db_session.query(AssCustomPrompts).all()}
    def _cpk(st):  # queue filter bucket
        return "running" if st in ("creating", "running", "chatgpt_done") else (st or "none")
    cpf = request.args.get("cp") or ""
    ccounts = collections.Counter(_cpk(cps.get(r["s"].id, "none")) for r in rows)
    if cpf in CP_FILTER:
        rows = [r for r in rows if _cpk(cps.get(r["s"].id, "none")) == cpf]
    _done = {x[0] for x in db_session.query(sc.AssSnapshot.submission_id).filter_by(status="done").all()}
    for r in rows:
        r["has_report"] = r["s"].id in _done
        r["cp"] = cps.get(r["s"].id, "none")
    vcounts = collections.Counter(verdicts.values())
    counts = dict(db_session.query(AssSubmission.status, func.count()).group_by(AssSubmission.status).all())
    total = sum(counts.values())
    return render_template("ai_search_score/index.html", name=NAME, rows=rows, q=q, status=status,
                           flag=flag, counts=counts, total=total, labels=STATUS_LABEL,
                           password=portal_password, verdict=verdict, vlabels=VERDICT, vcounts=vcounts,
                           cpf=cpf, cp_filter=CP_FILTER, cp_label=CP_LABEL, ccounts=ccounts)


@blueprint.route("/api/submissions", methods=["POST"])
def create_submission():
    body = validate_json(SubmissionCreate)
    domain, path = split_url(body.site_url)
    s = AssSubmission(source="Manual", raw_url=body.site_url[:600], domain=domain, path_note=path,
                      brand_name=body.brand_name.strip() or (brand_from_domain(domain) if domain else ""),
                      competitors_raw=body.competitors_text, submitted_at=datetime.utcnow())
    if body.competitors_text.strip():
        found = extract_competitors(body.competitors_text, domain)
        for i, c in enumerate(found):
            s.competitors.append(AssCompetitor(position=i, name=c["name"], domain=c["domain"],
                                               source="url", raw_fragment=c["raw_fragment"],
                                               is_alternative=i >= MAX_COMP))
    db_session.add(s)
    db_session.commit()
    if s.brand_name and s.domain:
        _auto_checks([s.id])
    return jsonify({"id": s.id, "url": url_for("ai_search_score.cleanup", sid=s.id)}), 201


@blueprint.route("/api/submissions/<int:sid>/delete", methods=["POST"])
def delete_submission(sid):
    s = db_session.get(AssSubmission, sid) or abort(404)
    db_session.delete(s)
    db_session.commit()
    return jsonify({"ok": True})


# ---------- cleanup ---------------------------------------------------------
@blueprint.route("/s/<int:sid>")
def cleanup(sid):
    s = db_session.get(AssSubmission, sid) or abort(404)
    dups = _dup_domains()
    others = []
    if s.domain in dups:
        others = [{"id": o.id, "source": o.source} for o in
                  db_session.query(AssSubmission).filter(AssSubmission.domain == s.domain, AssSubmission.id != s.id).all()]
    return render_template("ai_search_score/cleanup.html", name=NAME, s=_ser(s, True), flags=_flags(s, dups),
                           others=others, countries=COUNTRIES, ahrefs_ok=True, sugs=_sugs(sid),
                           verdict=(db_session.get(AssVerdict, sid).verdict if db_session.get(AssVerdict, sid) else ""),
                           vlabels=VERDICT, cp=_cp_ser(sid), cp_label=CP_LABEL,
                           checks=ck.last_run(sid), check_est=ck.estimate(sid))


def _cp_ser(sid):
    r = db_session.query(AssCustomPrompts).filter_by(submission_id=sid).first()
    if not r or r.status == "none":
        return None
    return {"status": r.status, "label": CP_LABEL.get(r.status, r.status), "report_id": r.report_id, "report_url": r.report_url,
            "country": r.country, "prompts": r.prompts or [], "created": _fmt_dt(r.created_at), "created_by": r.created_by,
            "chatgpt": r.chatgpt_answers, "aio": r.aio_answers, "checked": _fmt_dt(r.last_checked_at), "error": r.error,
            "note": r.note, "cg_off": _fmt_dt(r.chatgpt_disabled_at), "aio_off": _fmt_dt(r.aio_disabled_at),
            "pilot": r.report_id == cp.PILOT_REPORT_ID}


def _sugs(sid):
    rows = db_session.query(AssSuggestion).filter_by(submission_id=sid).all()
    rows.sort(key=lambda r: (r.status != "open", SEV_ORDER.get(r.severity, 9), r.id))
    return [{"id": r.id, "kind": r.kind, "kind_label": KIND_LABEL.get(r.kind, r.kind), "severity": r.severity,
             "title": r.title, "evidence": r.evidence, "fix": r.fix, "action": r.action or {}, "status": r.status,
             "source": r.source, "resolved_by": r.resolved_by,
             "resolved_at": _fmt_dt(r.resolved_at)} for r in rows]


def _who():
    from urllib.parse import unquote
    return unquote(request.headers.get("X-Auth-User-Name") or request.headers.get("X-Auth-User-Email") or "")


@blueprint.route("/api/suggestion/<int:gid>/<op>", methods=["POST"])
def suggestion_op(gid, op):
    g = db_session.get(AssSuggestion, gid) or abort(404)
    s = db_session.get(AssSubmission, g.submission_id) or abort(404)
    if op not in ("apply", "dismiss", "reopen"):
        abort(404)
    if op == "apply" and (g.action or {}).get("type") == "run_custom_prompts":
        return _start_custom_prompts(g, s)
    if op == "apply":
        a = g.action or {}
        t = a.get("type")
        if t == "set_domain":
            d, _ = split_url(a["domain"])
            if not d:
                return jsonify({"ok": False, "error": "Suggested domain is invalid"}), 200
            s.domain = d
        elif t == "remove_competitor":
            for c in list(s.competitors):
                if c.domain == a["domain"]:
                    s.competitors.remove(c)
        elif t == "set_country":
            s.country = a["country"]
            s.worldwide = False
        elif t == "set_worldwide":
            s.worldwide = True
        elif t == "rename_competitor":
            for c in s.competitors:
                if c.domain == a["domain"]:
                    c.name = a["name"]
                    c.search_names = _clean_names(a.get("search_names") or [a["name"]])
                    if a.get("category"):
                        c.category = a["category"]
                    c.ambiguous = False
        elif t == "set_names":
            s.brand_name = a.get("brand_name") or s.brand_name
            s.search_names = _clean_names(a.get("search_names") or [])
            if a.get("category"):
                s.category = a["category"]
            s.ambiguous = bool(a.get("ambiguous"))
        # 'todo' and advice-only: just mark handled
        if s.status == "ready":
            s.status = "cleaned"
        s.updated_at = datetime.utcnow()
        g.status = "applied"
    elif op == "dismiss":
        g.status = "dismissed"
    else:
        g.status = "open"
    g.resolved_at = None if op == "reopen" else datetime.utcnow()
    g.resolved_by = "" if op == "reopen" else _who()
    db_session.commit()
    return jsonify({"ok": True, "s": _ser(s), "sugs": _sugs(s.id), "status": s.status})


def _cp_job(job_id: int, sid: int, gid: int, who: str):
    try:
        res = cp.run_job(sid, who, gid)
        with session_scope() as s:
            j = s.get(AssJob, job_id)
            j.status, j.result = "done", res
    except Exception as e:  # noqa: BLE001
        with session_scope() as s:
            j = s.get(AssJob, job_id)
            j.status, j.error = "error", str(e)[:500]


def _cp_switch_job(job_id: int, sid: int, who: str):
    try:
        res = cp.switch_job(sid, who)
        with session_scope() as s:
            j = s.get(AssJob, job_id)
            j.status, j.result = "done", res
    except Exception as e:  # noqa: BLE001
        with session_scope() as s:
            j = s.get(AssJob, job_id)
            j.status, j.error = "error", str(e)[:500]
            r = s.query(cp.AssCustomPrompts).filter_by(submission_id=sid).first()
            if r and r.status == "creating":
                r.status, r.error = "error", ("Switch failed: " + str(e))[:500]


def _start_custom_prompts(g, s):
    if not s.domain:
        return jsonify({"ok": False, "error": "Set a valid main domain first"}), 200
    who = _who()
    ok, msg = cp.begin(s.id, who)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 200
    j = AssJob(submission_id=s.id, kind="custom_prompts")
    db_session.add(j)
    db_session.commit()
    threading.Thread(target=_cp_job, args=(j.id, s.id, g.id, who), daemon=True).start()
    return jsonify({"ok": True, "job_id": j.id, "started": True})


@blueprint.route("/api/s/<int:sid>/cp/refresh", methods=["POST"])
def cp_refresh(sid):
    db_session.get(AssSubmission, sid) or abort(404)
    j = AssJob(submission_id=sid, kind="cp_refresh")
    db_session.add(j)
    db_session.commit()

    def run(job_id):
        try:
            res = cp.check_row(sid)
            with session_scope() as s2:
                x = s2.get(AssJob, job_id)
                x.status, x.result = "done", {k: (v if not hasattr(v, "isoformat") else v.isoformat()) for k, v in res.items()}
        except Exception as e:  # noqa: BLE001
            with session_scope() as s2:
                x = s2.get(AssJob, job_id)
                x.status, x.error = "error", str(e)[:500]
    threading.Thread(target=run, args=(j.id,), daemon=True).start()
    return jsonify({"job_id": j.id})


@blueprint.route("/log")
def cleanup_log():
    rows = (db_session.query(AssSuggestion, AssSubmission)
            .join(AssSubmission, AssSubmission.id == AssSuggestion.submission_id).all())
    by_kind = collections.defaultdict(lambda: collections.Counter())
    for g, _s in rows:
        by_kind[g.kind][g.status] += 1
    done = [(g, s) for g, s in rows if g.status != "open"]
    done.sort(key=lambda x: x[0].resolved_at or datetime.min, reverse=True)
    verdicts = collections.Counter(v.verdict for v in db_session.query(AssVerdict).all())
    return render_template("ai_search_score/log.html", name=NAME, by_kind=by_kind, kinds=KIND_LABEL,
                           done=done, total=len(rows), verdicts=verdicts, vlabels=VERDICT, fmt=_fmt_dt)


def _validate_site(name, domain, label):
    errs = []
    if not name.strip():
        errs.append(f"{label}: name is missing")
    if not domain or not is_valid_domain(domain):
        errs.append(f"{label}: domain is missing or invalid")
    return errs


def _name_state(s):
    """Snapshot of what the name/domain/country/competitor suggestions look at, to detect a manual fix on Save."""
    return {"main": (s.brand_name, tuple(s.search_names or []), bool(s.ambiguous), s.category or "", s.domain, s.country, bool(s.worldwide)),
            "comps": {c.domain: (c.name, tuple(c.search_names or []), bool(c.ambiguous), c.category or "") for c in s.competitors}}


def _resolve_after_manual_save(s, before):
    """16 Dec: a manual edit + Save that changes the entity a suggestion is about marks that suggestion applied
    (resolved_by '<user> (manual edit + Save)'). Before this, Save persisted the edit but left the suggestion open."""
    after = _name_state(s)
    n = 0
    who = (_who() or "someone") + " (manual edit + Save)"
    for g in db_session.query(AssSuggestion).filter_by(submission_id=s.id, status="open").all():
        a = g.action or {}
        t = a.get("type")
        hit = False
        if t == "set_names":
            hit = after["main"][:4] != before["main"][:4]
        elif t == "set_domain":
            hit = after["main"][4] != before["main"][4]
        elif t == "set_country":
            hit = after["main"][5:] != before["main"][5:]
        elif t == "set_worldwide":
            hit = after["main"][6] and not before["main"][6]
        elif t == "rename_competitor":
            d = a.get("domain")
            hit = d in before["comps"] and after["comps"].get(d) != before["comps"].get(d)
        elif t == "remove_competitor":
            hit = a.get("domain") in before["comps"] and a.get("domain") not in after["comps"]
        elif t == "todo" and a.get("competitor_domain"):
            d = a["competitor_domain"]
            hit = d in before["comps"] and after["comps"].get(d) != before["comps"].get(d)
        if hit:
            g.status, g.resolved_at, g.resolved_by = "applied", datetime.utcnow(), who
            n += 1
    return n


@blueprint.route("/api/s/<int:sid>", methods=["POST"])
def save(sid):
    s = db_session.get(AssSubmission, sid) or abort(404)
    b = validate_json(SubmissionSave)
    errs, warns = [], []
    main_domain, path = split_url(b.domain) if b.domain.strip() else ("", "")
    if path and not b.path_note:
        b.path_note = path
    comps = []
    seen = set()
    for i, c in enumerate(b.competitors):
        d, _p = split_url(c.domain) if c.domain.strip() else ("", "")
        if not (c.name.strip() or c.domain.strip()):
            continue
        if d in seen and d:
            errs.append(f"Competitor {i + 1}: duplicate of another competitor ({d})")
        seen.add(d)
        comps.append((c, d))
    active = [(c, d) for c, d in comps if not c.is_alternative]
    if len(active) > MAX_COMP:
        errs.append(f"At most {MAX_COMP} competitors (move the extras to alternatives)")
    if b.country and b.country.lower() not in COUNTRIES:
        errs.append("Unknown country code")
    if b.scope == "path" and not b.path_note:
        errs.append("Path scope needs a path")
    if main_domain and main_domain in seen:
        errs.append("A competitor has the same domain as the main site")
    if b.mark_ready:
        errs += _validate_site(b.brand_name, main_domain, "Main site")
        if not active:
            errs.append("Add at least 1 competitor")
        for i, (c, d) in enumerate(active, 1):
            errs += _validate_site(c.name, d, f"Competitor {i}")
        if 0 < len(active) < 3 and not b.confirm_few:
            return jsonify({"ok": False, "needs_confirm": True,
                            "warning": f"Only {len(active)} competitor(s); the report works best with 3 to 5. Mark ready anyway?"}), 200
    elif b.domain.strip() and not main_domain:
        errs.append("Main site: the domain could not be read")
    if errs:
        return jsonify({"ok": False, "errors": errs}), 200
    before_state = _name_state(s)
    s.brand_name = b.brand_name.strip()
    if b.domain.strip():
        s.domain = main_domain
    s.path_note = b.path_note.strip()
    s.scope = b.scope
    s.search_names = _clean_names(b.search_names)
    s.ambiguous = b.ambiguous
    s.category = b.category.strip()
    s.country = b.country.lower()
    s.worldwide = b.worldwide
    s.site_audit_project_id = b.site_audit_project_id
    s.notes = b.notes
    s.updated_at = datetime.utcnow()
    s.competitors.clear()
    db_session.flush()
    pos = 0
    for c, d in comps:
        s.competitors.append(AssCompetitor(
            position=pos, name=c.name.strip(), domain=d or c.domain.strip(),
            search_names=_clean_names(c.search_names), ambiguous=c.ambiguous,
            category=c.category.strip(), source=c.source, raw_fragment=c.raw_fragment,
            is_alternative=c.is_alternative))
        pos += 1
    resolved_n = _resolve_after_manual_save(s, before_state)
    switch_why = ""
    if b.mark_ready:
        s.status = "ready"
    elif s.status == "new" and s.brand_name and s.domain:
        s.status = "cleaned"
    elif s.status == "ready":
        s.status = "cleaned"  # edited after ready: back to cleaned until re-marked
    db_session.commit()
    if b.mark_ready:
        need, switch_why = cp.needs_switch(s.id)
        if need:
            j = AssJob(submission_id=s.id, kind="cp_switch")
            db_session.add(j)
            db_session.commit()
            threading.Thread(target=_cp_switch_job, args=(j.id, s.id, _who()), daemon=True).start()
            warns.append(f"Custom prompts are being switched ({switch_why}). The old report is turned off and a new one starts now.")
    active_n = len([c for c, _ in active])
    if 0 < active_n < 3:
        warns.append(f"Only {active_n} competitor(s); 3 to 5 recommended")
    return jsonify({"ok": True, "status": s.status, "warnings": warns, "s": _ser(s), "sugs": _sugs(s.id), "resolved_suggestions": resolved_n,
                    "portal_password": portal_password(s.domain)})


# ---------- cleanup checks (17 Dec): mashed names, name precision, competitor strength, country fit -----------
@blueprint.route("/api/s/<int:sid>/checks", methods=["POST"])
def run_checks_one(sid):
    db_session.get(AssSubmission, sid) or abort(404)
    force = bool((request.get_json(silent=True) or {}).get("force"))
    return jsonify({"job_ids": ck.enqueue([sid], "manual", force), "estimate": ck.estimate(sid)})


@blueprint.route("/api/checks/bulk", methods=["POST"])
def run_checks_bulk():
    ids = [int(x) for x in ((request.get_json(silent=True) or {}).get("ids") or []) if str(x).isdigit()][:60]
    ids = [i for (i,) in db_session.query(AssSubmission.id).filter(AssSubmission.id.in_(ids)).all()] if ids else []
    if not ids:
        return jsonify({"error": "No submissions selected"}), 400
    est = {"calls": 0, "llm": 0.0}
    for i in ids:
        e = ck.estimate(i)
        est["calls"] += e["calls"]
        est["llm"] = round(est["llm"] + e["llm"], 3)
    return jsonify({"job_ids": ck.enqueue(ids, "bulk"), "estimate": est, "n": len(ids)})


@blueprint.route("/api/checks/estimate")
def checks_estimate():
    ids = [int(x) for x in (request.args.get("ids") or "").split(",") if x.isdigit()][:60]
    calls, llm = 0, 0.0
    for i in ids:
        e = ck.estimate(i)
        calls += e["calls"]
        llm += e["llm"]
    return jsonify({"n": len(ids), "calls": calls, "llm": round(llm, 3)})


@blueprint.route("/api/s/<int:sid>/checks/status")
def checks_status(sid):
    return jsonify({"run": ck.last_run(sid), "sugs": _sugs(sid)})


def _auto_checks(sids: list[int]):
    if not config.AUTO_CHECKS:   # AUTO_CHECKS=0 in tests / when you don't want Ahrefs spend on import
        return
    try:
        ck.enqueue(sids, "auto after import")
    except Exception:  # noqa: BLE001
        pass


# ---------- country detection (background job) ------------------------------
def _detect_job(job_id: int, domain: str):
    try:
        res = _invoke(CONNECTOR, {"target": domain, "mode": "subdomains"}, secret=SECRET, timeout=150)
        recs = res.get("records") or []
        recs = [x for x in recs if (x.get("organic") or {}).get("traffic")]
        total = sum(x["organic"]["traffic"] for x in recs)
        result = {"none": True}
        if recs and total:
            top = max(recs, key=lambda x: x["organic"]["traffic"])
            result = {"country": top["country"], "share": round(100 * top["organic"]["traffic"] / total)}
        with session_scope() as s:
            j = s.get(AssJob, job_id)
            j.status, j.result = "done", result
    except Exception as e:  # noqa: BLE001
        with session_scope() as s:
            j = s.get(AssJob, job_id)
            j.status, j.error = "error", str(e)[:500]


@blueprint.route("/api/s/<int:sid>/detect", methods=["POST"])
def detect(sid):
    s = db_session.get(AssSubmission, sid) or abort(404)
    if not s.domain:
        return jsonify({"error": "Set a valid main domain first"}), 400
    j = AssJob(submission_id=sid, kind="detect_country")
    db_session.add(j)
    db_session.commit()
    threading.Thread(target=_detect_job, args=(j.id, s.domain), daemon=True).start()
    return jsonify({"job_id": j.id})


@blueprint.route("/api/job/<int:jid>")
def job(jid):
    j = db_session.get(AssJob, jid) or abort(404)
    if j.status == "running" and datetime.utcnow() - j.created_at > timedelta(minutes=30 if j.kind == "checks" else 4):
        j.status, j.error = "error", "Timed out (the app restarted or the call hung)"
        if j.kind == "custom_prompts":
            r = db_session.query(AssCustomPrompts).filter_by(submission_id=j.submission_id).first()
            if r and r.status == "creating":
                r.status, r.error = "error", ("Timed out. Check Brand Radar for a half-created report" + (f" ({r.report_id})" if r.report_id else "") + " before retrying.")
        db_session.commit()
    out = {"status": j.status, "result": j.result, "error": j.error}
    if j.status == "done" and j.result.get("country"):
        s = db_session.get(AssSubmission, j.submission_id)
        if s and s.country_detected != j.result["country"]:
            s.country_detected = j.result["country"]
            s.country_share = j.result.get("share")
            if not s.country:
                s.country = j.result["country"]
            db_session.commit()
        out["country_name"] = COUNTRIES.get(j.result["country"], j.result["country"].upper())
    return jsonify(out)


# ---------- CSV import ------------------------------------------------------
@blueprint.route("/import")
def import_page():
    profiles = [{"id": p.id, "name": p.name} for p in db_session.query(AssMappingProfile).order_by(AssMappingProfile.name)]
    recent = db_session.query(AssImport).order_by(AssImport.id.desc()).limit(5).all()
    return render_template("ai_search_score/import.html", name=NAME, imp=None, profiles=profiles, recent=recent)


@blueprint.route("/api/import/upload", methods=["POST"])
def import_upload():
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "Choose a file"}), 400
    data = f.read(5_000_001)
    if len(data) > 5_000_000:
        return jsonify({"error": "File too large (5 MB max)"}), 400
    headers, rows = read_table(data)
    if not headers or not rows:
        return jsonify({"error": "No header row or no data rows found"}), 400
    if len(rows) > 500:
        return jsonify({"error": f"{len(rows)} rows; the limit is 500 per file"}), 400
    mapping, profile_name = automap(headers), ""
    hs = {h.lower() for h in headers}
    best = 0.0
    for p in db_session.query(AssMappingProfile).all():
        ph = {h.lower() for h in p.headers}
        ov = len(ph & hs) / max(1, len(ph))
        if ov >= 0.8 and ov > best:
            best, mapping, profile_name = ov, {k: p.mapping.get(k) for k in mapping}, p.name
    imp = AssImport(filename=(f.filename or "upload.csv")[:200], data=data, headers=headers, mapping=mapping,
                    profile_name=profile_name, created_by=request.headers.get("X-Auth-User-Email", ""))
    db_session.add(imp)
    db_session.commit()
    return jsonify({"id": imp.id, "url": url_for("ai_search_score.import_view", iid=imp.id)})


@blueprint.route("/import/<int:iid>")
def import_view(iid):
    imp = db_session.get(AssImport, iid) or abort(404)
    _, rows = read_table(imp.data)
    profiles = [{"id": p.id, "name": p.name} for p in db_session.query(AssMappingProfile).order_by(AssMappingProfile.name)]
    ignored = [h for h in imp.headers if h not in imp.mapping.values()]
    return render_template("ai_search_score/import.html", name=NAME, imp=imp, nrows=len(rows),
                           profiles=profiles, recent=[], ignored=ignored)


def _parse_import(imp: AssImport) -> list[dict]:
    headers, data = read_table(imp.data)
    raw = build_rows(headers, data, imp.mapping)
    cutoff = datetime.utcnow() - timedelta(days=90)
    existing = {}
    for s in db_session.query(AssSubmission).filter(AssSubmission.domain != "", AssSubmission.created_at >= cutoff).all():
        existing[s.domain] = s.id
    return parse_rows(raw, existing)


@blueprint.route("/api/import/<int:iid>/parse", methods=["POST"])
def import_parse(iid):
    imp = db_session.get(AssImport, iid) or abort(404)
    b = validate_json(ParseReq)
    m = b.mapping.model_dump()
    for v in m.values():
        if v is not None and v not in imp.headers:
            return jsonify({"error": f"Unknown column: {v}"}), 422
    if not m.get("site_url"):
        return jsonify({"error": "Site URL column is required"}), 422
    imp.mapping = m
    pn = b.profile_name.strip()
    if pn:
        p = db_session.query(AssMappingProfile).filter_by(name=pn).first() or AssMappingProfile(name=pn)
        p.headers, p.mapping = imp.headers, m
        db_session.add(p)
        imp.profile_name = pn
    db_session.commit()
    rows = _parse_import(imp)
    summary = {
        "total": len(rows),
        "duplicates": sum(1 for r in rows if r["duplicate_of_row"]),
        "needs_competitors": sum(1 for r in rows if r["needs_competitors"] and not r["duplicate_of_row"] and not r["needs_url_fix"]),
        "needs_url_fix": sum(1 for r in rows if r["needs_url_fix"]),
        "already_in_queue": sum(1 for r in rows if r["already_in_queue_id"] and not r["duplicate_of_row"]),
    }
    summary["importable"] = summary["total"] - summary["duplicates"]
    return jsonify({"summary": summary, "rows": rows})


@blueprint.route("/api/import/<int:iid>/commit", methods=["POST"])
def import_commit(iid):
    imp = db_session.get(AssImport, iid) or abort(404)
    if imp.committed:
        return jsonify({"error": "This file was already added to the queue"}), 409
    b = validate_json(CommitReq)
    rows = {r["row_no"]: r for r in _parse_import(imp)}
    inc = set(b.include_rows)
    added = 0
    new_ids = []
    for n in sorted(inc):
        r = rows.get(n)
        if not r:
            continue
        s = AssSubmission(
            status="new", source=f"CSV: {imp.filename}, row {n}", source_id=r["source_id"],
            submitted_at=datetime.fromisoformat(r["ts"]) if r["ts"] else None,
            brand_name=r["brand_suggested"], domain=r["domain"], raw_url=r["site_url"][:600],
            path_note=r["path_note"], scope="domain",
            already_in_queue_id=r["already_in_queue_id"] if r["already_in_queue_id"] else None,
            competitors_raw=r["competitors"])
        allc = r["competitors_list"] + r["alternatives"]
        for i, c in enumerate(allc):
            s.competitors.append(AssCompetitor(position=i, name=c["name"], domain=c["domain"], source="url",
                                               raw_fragment=c["raw_fragment"], is_alternative=i >= MAX_COMP))
        db_session.add(s)
        new_ids.append(s)
        added += 1
    imp.committed = True
    db_session.commit()
    _auto_checks([x.id for x in new_ids if x.brand_name and x.domain])
    return jsonify({"added": added, "url": url_for("ai_search_score.index")})


# ---------- scoring (13 Dec) --------------------------------------------------
PILLAR_LABEL = {"P1": "Share of voice", "P2": "Recommended", "P3": "Consistency", "P4": "Branded search",
                "P5": "Technical", "P6": "AI + direct traffic", "P7": "Web mentions"}
PILLAR_TIP = {
    "P1": "Of all AI answers (ChatGPT, AI Overviews) that name any site in this set, the share that name this one. Relative: the leader gets 100. Weight 25%.",
    "P2": "How the brand is positioned when named: Recommended (named best, in a recommended shortlist, or called popular / widely used / well established, with no negative point) 100 points, Mixed (would be Recommended but the answer names a negative point, pricing and plan limits included) 50, Mentioned (named neutrally or in passing, no negative point) 30, Negative (a negative point with only a mention, or warned against) 0. Averaged, damped below 15 answers, relative to the leader. Weight 20%.",
    "P3": "Do AI answers agree on 6 key facts (what it does, products, best and worst things, who it is for, pricing)? Plain average of the agreement, relative to the leader. Needs 15+ answers on a platform; left out for the whole set if the brand has none. Weight 15%.",
    "P4": "Current monthly search volume of the brand name in the report country (Brand Radar search demand; trend from the last 3 complete months of the timeline), fixed log scale where 1M searches = 100; 20% is the 12-month trend. Weight 10%.",
    "P5": "Brand site only: average of the Site Audit Health score and AI Discoverability score. Absolute. Weight 10%.",
    "P6": "AI-assistant + direct visits per month (fixed log scale, 10M = 100) 50%, AI share of all visits (relative) 30%, AI-visit trend vs the previous 12 months 20%. Weight 10%.",
    "P7": "Pages naming the brand in Brand Radar: web pages 50% (1M = 100), Reddit threads 25% (100k = 100), YouTube videos 25% (1k = 100), fixed log scale. Weight 10%.",
}


def _spawn_score(sid: int, snap_id: int):
    import subprocess
    log = str(config.DATA_DIR / "logs" / f"score_{sid}.log")
    __import__("os").makedirs(config.DATA_DIR / "logs", exist_ok=True)
    # scoring, then (only if it succeeded) the separate enrichment step as a background job (14 Dec)
    subprocess.Popen(["sh", "-c", f"{sys.executable} -m applications.cli score {sid} {snap_id} && "
                                   f"{sys.executable} -m applications.cli enrich {snap_id}"],
                     cwd=str(config.ROOT), stdout=open(log, "w"), stderr=subprocess.STDOUT,
                     start_new_session=True, env={**__import__("os").environ, "PYTHONPATH": str(config.ROOT)})


def _spawn_enrich(snap_id: int, modules: list[str] | None = None):
    import subprocess
    log = str(config.DATA_DIR / "logs" / f"enrich_{snap_id}.log")
    __import__("os").makedirs(config.DATA_DIR / "logs", exist_ok=True)
    subprocess.Popen([sys.executable, "-m", "applications.cli", "enrich", str(snap_id), *(modules or [])],
                     cwd=str(config.ROOT), stdout=open(log, "w"), stderr=subprocess.STDOUT,
                     start_new_session=True, env={**__import__("os").environ, "PYTHONPATH": str(config.ROOT)})


@blueprint.route("/api/snapshot/<int:snap_id>/enrich", methods=["POST"])
def start_enrich(snap_id):
    from applications import _ai_search_score_enrich as en
    sn = db_session.get(sc.AssSnapshot, snap_id) or abort(404)
    if sn.status != "done":
        return jsonify({"ok": False, "error": "Only a finished scoring run can be enriched."}), 200
    en.ensure_table()
    st = en.run_status(snap_id)
    if st.get("status") == "running" and st.get("started", "") > (datetime.utcnow() - timedelta(minutes=40)).isoformat(timespec="seconds"):
        return jsonify({"ok": False, "error": "Enrichment is already running for this snapshot."}), 200
    en.put(snap_id, en.RUN_KEY, {**st, "status": "running", "step": "Starting", "started": datetime.utcnow().isoformat(timespec="seconds"), "errors": {}})
    _spawn_enrich(snap_id)
    return jsonify({"ok": True})


@blueprint.route("/api/snapshot/<int:snap_id>/enrich_status")
def enrich_status(snap_id):
    from applications import _ai_search_score_enrich as en
    st = en.run_status(snap_id)
    return jsonify({"status": st.get("status", "none"), "step": st.get("step", ""), "errors": st.get("errors") or {},
                    "calls": st.get("calls"), "llm_cost": st.get("llm_cost"), "total": st.get("total")})


@blueprint.route("/api/s/<int:sid>/score", methods=["POST"])
def start_score(sid):
    s = db_session.get(AssSubmission, sid) or abort(404)
    if not s.domain:
        return jsonify({"ok": False, "error": "Set a valid main domain first"}), 200
    running = db_session.query(sc.AssSnapshot).filter_by(submission_id=sid, status="running").first()
    if running and running.started_at > datetime.utcnow() - timedelta(hours=2):
        return jsonify({"ok": False, "error": "A scoring run is already in progress for this submission."}), 200
    snap = sc.AssSnapshot(submission_id=sid, started_by=_who(), status="running", step="Starting")
    db_session.add(snap)
    db_session.commit()
    _spawn_score(sid, snap.id)
    return jsonify({"ok": True, "snapshot_id": snap.id})


@blueprint.route("/api/snapshot/<int:snap_id>")
def snapshot_status(snap_id):
    sn = db_session.get(sc.AssSnapshot, snap_id) or abort(404)
    return jsonify({"status": sn.status, "step": sn.step, "error": (sn.error or "")[:400], "calls": sn.ahrefs_calls,
                    "cached": sn.ahrefs_cached, "llm_calls": sn.llm_calls, "llm_cost": sn.llm_cost})


@blueprint.route("/s/<int:sid>/score")
def score_view(sid):
    s = db_session.get(AssSubmission, sid) or abort(404)
    snaps = db_session.query(sc.AssSnapshot).filter_by(submission_id=sid).order_by(sc.AssSnapshot.id.desc()).all()
    want = request.args.get("snap", type=int)
    cur = next((x for x in snaps if x.id == want), None) if want else None
    if not cur:
        cur = next((x for x in snaps if x.status == "done"), snaps[0] if snaps else None)
    try:
        from applications import _ai_search_score_enrich as en
        en.ensure_table()
        enr = en.run_status(cur.id) if cur and cur.status == "done" else {}
        enr_n = len([k for k in en.load_extras(cur.id) if k != en.RUN_KEY]) if cur and cur.status == "done" else 0
    except Exception:  # noqa: BLE001
        enr, enr_n = {}, 0
    return render_template("ai_search_score/score.html", name=NAME, s=s, snaps=snaps, cur=cur, enr=enr, enr_n=enr_n,
                           r=(cur.result if cur and cur.status == "done" else None), PL=PILLAR_LABEL, PT=PILLAR_TIP,
                           fmt=_fmt_dt, plat={"chatgpt": "ChatGPT", "aio": "AI Overviews"}, qs=sc.QS)


@blueprint.route("/scores")
def scores_list():
    snaps = db_session.query(sc.AssSnapshot).order_by(sc.AssSnapshot.id.desc()).all()
    latest = {}
    done_ids = {x.submission_id for x in snaps if x.status == "done"}
    for x in snaps:
        latest.setdefault(x.submission_id, x)
    subs = {s.id: s for s in db_session.query(AssSubmission).filter(AssSubmission.id.in_(list(latest) or [0])).all()}
    rows = []
    for sid, x in latest.items():
        brand = None
        if x.status == "done":
            brand = next((st for st in (x.result or {}).get("sites", []) if st["role"] == "brand"), None)
        rows.append({"sid": sid, "s": subs.get(sid), "snap": x, "brand": brand, "has_done": sid in done_ids})
    return render_template("ai_search_score/scores.html", name=NAME, rows=rows, fmt=_fmt_dt, PL=PILLAR_LABEL)


# ---------- report pages (14 Dec): internal preview, rendered from stored snapshots only ----------
from applications import _ai_search_score_pages as rp  # noqa: E402
from applications import _ai_search_score_report as rr  # noqa: E402
import io as _io  # noqa: E402
import zipfile as _zip  # noqa: E402
from flask import Response  # noqa: E402


def _report_ctx(sid):
    snap_id = request.args.get("snap", type=int)
    c = rr.build_ctx(sid, snap_id)
    if not c:
        return None
    return c


def _nav():
    return [(k, v[2], v[0], v[1]) for k, v in rr.PILLARS.items()]


def _no_report(sid):
    s = db_session.get(AssSubmission, sid) or abort(404)
    return render_template("ai_search_score/report_none.html", name=NAME, s=s), 404


@blueprint.route("/report/<int:sid>")
def report_overview(sid):
    c = _report_ctx(sid)
    if not c:
        return _no_report(sid)
    kw = {"snap": c.snap.id} if c.override else {}
    html = rp.overview(c, rp.raw_section(c, url_for("ai_search_score.report_csv", sid=sid, tab="Share of voice", **kw),
                                         url_for("ai_search_score.report_csv_all", sid=sid, **kw),
                                         url_for("ai_search_score.report_rawdata", sid=sid, **kw),
                                         inline=bool(request.args.get("inline")) or "python-requests" in (request.headers.get("User-Agent") or "")))
    return render_template("ai_search_score/report.html", name=NAME, c=c, body=html, sub=None, mode="overview", portal_pw=portal_password(c.sub.domain), gaps=c.gaps, nav=_nav())


@blueprint.route("/report/<int:sid>/rawdata.json")
def report_rawdata(sid):
    """Raw-data tab preview (first 150 rows per tab) — lazy-loaded by the overview instead of inlined."""
    c = _report_ctx(sid) or abort(404)
    T = rr.raw_tables(c)
    LIM = 150
    resp = jsonify({k: {"h": h, "r": rows[:LIM], "n": len(rows)} for k, (h, rows) in T.items()})
    resp.headers["Cache-Control"] = "private, max-age=300"
    return resp


@blueprint.route("/report/<int:sid>/<slug>")
def report_pillar(sid, slug):
    k = rr.SLUG2P.get(slug) or abort(404)
    c = _report_ctx(sid)
    if not c:
        return _no_report(sid)
    html = rp.PAGES[k](c)
    kw = {"snap": c.snap.id} if c.override else {}
    html += rp.raw_pillar(c, k, lambda t: url_for("ai_search_score.report_csv", sid=sid, tab=t, **kw),
                          url_for("ai_search_score.report_pillar_zip", sid=sid, slug=slug, **kw))
    return render_template("ai_search_score/report.html", name=NAME, c=c, body=html, sub=k, mode="pillar", portal_pw=portal_password(c.sub.domain), gaps=c.gaps, nav=_nav())


def _drawer_payload(c, args):
    kind = args.get("kind", "")
    site = args.get("site", type=int, default=0)
    plat = args.get("platform") or None
    if plat not in (None, "chatgpt", "aio"):
        plat = None
    if kind in ("pool", "subject", "label"):
        label = args.get("label") if kind == "label" else None
        rows = rr.drawer_rows(c, site, plat, label, subject_only=(kind != "pool"))
        return rows
    if kind == "p3":
        q = args.get("q") or ""
        if q not in {x[0] for x in sc.QS} or plat is None:
            return []
        return rr.p3_drawer_rows(c, site, plat, q, args.get("tag") or None, "read" if args.get("mode") == "read" else "stating")
    if kind == "ids":
        ids = [int(x) for x in (args.get("ids") or "").split(",") if x.strip().isdigit()][:100]
        by = {a["id"]: a for a in c.answers}
        resp = {r.id: r.response for r in db_session.query(sc.AssAnswer.id, sc.AssAnswer.response)
                .filter(sc.AssAnswer.id.in_(ids or [0]), sc.AssAnswer.snapshot_id == c.snap.id).all()}
        return rr.answer_rows(c, rr.dedupe_answers([by[i] for i in ids if i in by]))
    if kind == "page":
        cp = rr.cited_pages(c)
        i = args.get("i", type=int, default=0)
        if not cp or i >= len(cp["pages"]):
            return []
        pg = cp["pages"][i]
        seen, out = set(), []
        for a in pg["answers"]:
            k = (a["platform"], rr.norm_q(a["question"]))
            if k in seen:
                continue
            seen.add(k)
            out.append({"question": a["question"], "platform": rr.PLAT[a["platform"]], "label": a["competitor"], "excerpt": a["excerpt"], "date": a["date"]})
        return out
    return []


@blueprint.route("/report/<int:sid>/drawer")
def report_drawer(sid):
    c = _report_ctx(sid) or abort(404)
    rows = _drawer_payload(c, request.args)
    return jsonify({"rows": rows[:500], "n": len(rows)})


@blueprint.route("/report/<int:sid>/answers")
def report_answers(sid):
    """Full cleaned answers for the raw-data viewer: ?ids=1,2 or ?topic=NAME&site=IDX."""
    c = _report_ctx(sid) or abort(404)
    by = {a["id"]: a for a in c.answers}
    ids = [int(x) for x in (request.args.get("ids") or "").split(",") if x.strip().isdigit()]
    topic = request.args.get("topic")
    if topic is not None:
        site = request.args.get("site", type=int, default=0)
        tmap = (c.extras.get("p1_answer_topics") or {}).get("topics") or {}
        ids = [a["id"] for a in c.answers if a["source"] != "custom" and a["site"] == site and tmap.get(str(a["id"])) == topic]
    ids = [i for i in ids if i in by][:200]
    resp = {r.id: r.response for r in db_session.query(sc.AssAnswer.id, sc.AssAnswer.response).filter(sc.AssAnswer.id.in_(ids or [0])).all()}
    return jsonify({"n": len(ids), "rows": [{"id": i, "brand": c.sites[by[i]["site"]]["name"], "platform": rr.PLAT[by[i]["platform"]],
                                              "question": by[i]["question"], "date": by[i]["date"], "label": (by[i]["label"] or "").title(),
                                              "text": rr.clean_answer(resp.get(i, ""))} for i in ids]})


@blueprint.route("/report/<int:sid>/export.csv")
def report_csv(sid):
    c = _report_ctx(sid) or abort(404)
    tab = request.args.get("tab") or "Share of voice"
    T = rr.raw_tables(c)
    if tab not in T:
        abort(404)
    h, rows = T[tab]
    fn = f'ai-search-score-{c.sub.domain or sid}-{tab.lower().replace(" ", "-")}.csv'
    return Response(rr.csv_bytes(h, rows), mimetype="text/csv", headers={"Content-Disposition": f'attachment; filename="{fn}"'})


@blueprint.route("/report/<int:sid>/<slug>/export.zip")
def report_pillar_zip(sid, slug):
    k = rr.SLUG2P.get(slug) or abort(404)
    c = _report_ctx(sid) or abort(404)
    T = rr.raw_tables(c)
    buf = _io.BytesIO()
    with _zip.ZipFile(buf, "w", _zip.ZIP_DEFLATED) as z:
        for tab in rr.PILLAR_TABS.get(k, []):
            if tab in T:
                z.writestr(f'{tab.lower().replace(" ", "-")}.csv', rr.csv_bytes(*T[tab]))
    return Response(buf.getvalue(), mimetype="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="ai-search-score-{c.sub.domain or sid}-{slug}-raw-data.zip"'})


@blueprint.route("/report/<int:sid>/export-all.zip")
def report_csv_all(sid):
    c = _report_ctx(sid) or abort(404)
    buf = _io.BytesIO()
    with _zip.ZipFile(buf, "w", _zip.ZIP_DEFLATED) as z:
        for tab, (h, rows) in rr.raw_tables(c).items():
            z.writestr(f'{tab.lower().replace(" ", "-")}.csv', rr.csv_bytes(h, rows))
        from applications import _ai_search_score_rawx as _rx
        z.writestr("README-raw-data-gaps.csv", rr.csv_bytes(["Area", "Raw records NOT stored (only aggregates)", "Rough cost to store in future"], [list(g) for g in _rx.GAPS]))
    return Response(buf.getvalue(), mimetype="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="ai-search-score-{c.sub.domain or sid}-raw-data.zip"'})
