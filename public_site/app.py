"""AI Search Score: public report portal.

One password field (the submitted website with dots replaced by dashes) opens that report. Reports are pre-rendered
copies stored in the public DB by scripts/publish_static.py; this app never reads the internal app's DB
and makes no external calls per visitor.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import secrets
import zlib
from urllib.parse import urlencode

from flask import Flask, Response, abort, jsonify, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFProtect, CSRFError
from pydantic import BaseModel, ValidationError, field_validator
from sqlalchemy import text

from src.db import db_session, init_db_app

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("PUBLIC_DATA_DIR", os.path.join(HERE, "data"))
os.makedirs(DATA, exist_ok=True)
RATE_LIMIT, RATE_WINDOW = 10, 60
GENERIC_ERR = "We couldn't find a report for that password"


def _secret() -> str:
    p = os.path.join(DATA, ".secret_key")
    try:
        return open(p).read().strip()
    except OSError:
        k = secrets.token_hex(32)
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(k)
            return k
        except OSError:
            try:
                return open(p).read().strip()
            except OSError:
                return k


app = Flask(__name__)
app.config.update(SECRET_KEY=_secret(), SESSION_COOKIE_NAME="site_session", SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "1") == "1",
                  PERMANENT_SESSION_LIFETIME=60 * 60 * 12, WTF_CSRF_TIME_LIMIT=None)
csrf = CSRFProtect(app)
init_db_app(app)


def norm_password(raw: str) -> str:
    d = (raw or "").strip().lower()
    d = re.sub(r"^[a-z][a-z0-9+.\-]*://", "", d)
    d = re.split(r"[/?#]", d, maxsplit=1)[0]
    d = re.sub(r"^www\.", "", d).rstrip("/")
    return d.replace(".", "-")


class PortalForm(BaseModel):
    password: str

    @field_validator("password")
    @classmethod
    def _v(cls, v: str) -> str:
        v = (v or "").strip()
        if not v or len(v) > 300:
            raise ValueError("bad")
        return v


def client_ip() -> str:
    return (request.headers.get("X-Real-IP") or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            or request.remote_addr or "unknown")[:80]


def rate_limited() -> bool:
    """Records this attempt; True when the IP already made RATE_LIMIT attempts in the last RATE_WINDOW seconds."""
    ih = hashlib.sha256((app.config["SECRET_KEY"] + client_ip()).encode()).hexdigest()
    db_session.execute(text("DELETE FROM pub_rate WHERE ts < now() - interval '10 minutes'"))
    n = db_session.execute(text("SELECT count(*) FROM pub_rate WHERE ip_hash=:h AND ts > now() - make_interval(secs => :w)"),
                           {"h": ih, "w": RATE_WINDOW}).scalar()
    if n >= RATE_LIMIT:
        db_session.commit()
        return True
    db_session.execute(text("INSERT INTO pub_rate(ip_hash) VALUES(:h)"), {"h": ih})
    db_session.commit()
    return False


def find_report(pw: str):
    pw = norm_password(pw)
    rows = db_session.execute(text("SELECT id, pw_salt, pw_hash FROM pub_reports WHERE published")).all()
    found = None
    for rid, salt, h in rows:   # check all rows: constant work, no early exit
        if hmac.compare_digest(hashlib.sha256((salt + ":" + pw).encode()).hexdigest(), h):
            found = rid
    return found


@app.after_request
def headers(resp):
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/robots.txt")
def robots():
    return Response("User-agent: *\nDisallow: /\n", mimetype="text/plain")


def portal(error: str | None = None, status: int = 200):
    return render_template("portal.html", error=error), status


@app.route("/", methods=["GET", "POST"])
def home():
    if request.method == "GET":
        return portal()
    try:
        form = PortalForm(password=request.form.get("password", ""))
    except ValidationError:
        form = None
    if rate_limited():
        return portal("Too many attempts. Please wait a minute and try again.", 429)
    rid = find_report(form.password) if form else None
    if rid is None:
        return portal(GENERIC_ERR, 200)
    session.clear()
    session["rid"] = int(rid)
    session.permanent = True
    return redirect(url_for("overview", rid=rid))


@app.errorhandler(CSRFError)
def csrf_err(e):
    return portal("Your session expired. Please try again.", 400)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("home"))


def need(rid: int):
    """Session must belong to this report and the report must still be published; otherwise back to the portal."""
    if session.get("rid") != rid:
        return redirect(url_for("home"))
    ok = db_session.execute(text("SELECT 1 FROM pub_reports WHERE id=:i AND published"), {"i": rid}).first()
    if not ok:
        session.clear()
        return redirect(url_for("home"))
    return None


def not_found():
    return Response("Not found", 404, mimetype="text/plain")


def page(rid: int, slug: str):
    r = need(rid)
    if r:
        return r
    row = db_session.execute(text("SELECT html_z FROM pub_pages WHERE report_id=:i AND slug=:s"), {"i": rid, "s": slug}).first()
    if not row:
        return not_found()
    meta = db_session.execute(text("SELECT brand, domain FROM pub_reports WHERE id=:i"), {"i": rid}).first()
    body = zlib.decompress(bytes(row[0])).decode()
    return render_template("report.html", body=body, brand=meta[0], domain=meta[1])


@app.route("/report/<int:rid>")
def overview(rid):
    return page(rid, "overview")


SLUGS = {"share-of-voice", "recommended", "consistency", "branded-search", "technical", "ai-traffic", "web-mentions"}


@app.route("/report/<int:rid>/<slug>")
def pillar(rid, slug):
    if slug not in SLUGS:
        return not_found()
    return page(rid, slug)


def send_file_row(rid: int, key: str):
    row = db_session.execute(text("SELECT filename, mimetype, content FROM pub_files WHERE report_id=:i AND key=:k"),
                             {"i": rid, "k": key}).first()
    if not row:
        return not_found()
    fn = re.sub(r"[^A-Za-z0-9._-]", "_", row[0])
    return Response(bytes(row[2]), mimetype=row[1], headers={"Content-Disposition": f'attachment; filename="{fn}"'})


@app.route("/report/<int:rid>/export.csv")
def export_csv(rid):
    r = need(rid)
    if r:
        return r
    return send_file_row(rid, "export.csv?tab=" + (request.args.get("tab") or "Share of voice"))


@app.route("/report/<int:rid>/export-all.zip")
def export_all(rid):
    r = need(rid)
    if r:
        return r
    return send_file_row(rid, "export-all.zip")


@app.route("/report/<int:rid>/<slug>/export.zip")
def export_zip(rid, slug):
    if slug not in SLUGS:
        return not_found()
    r = need(rid)
    if r:
        return r
    return send_file_row(rid, f"{slug}/export.zip")


DRAWER_KEYS = ["kind", "site", "platform", "label", "i", "ids", "q", "tag", "mode"]


@app.route("/report/<int:rid>/drawer")
def drawer(rid):
    if session.get("rid") != rid:
        return jsonify({"rows": [], "n": 0}), 401
    pairs = sorted((k, request.args[k]) for k in DRAWER_KEYS if k in request.args)
    row = db_session.execute(text("SELECT payload_z FROM pub_kv WHERE report_id=:i AND kind='drawer' AND key=:k"),
                             {"i": rid, "k": urlencode(pairs)}).first()
    if not row:
        return jsonify({"rows": [], "n": 0})
    return Response(zlib.decompress(bytes(row[0])), mimetype="application/json")


@app.route("/report/<int:rid>/answers")
def answers(rid):
    if session.get("rid") != rid:
        return jsonify({"rows": [], "n": 0}), 401
    ids = []
    topic = request.args.get("topic")
    if topic is not None:
        site = request.args.get("site", type=int, default=0)
        row = db_session.execute(text("SELECT payload_z FROM pub_kv WHERE report_id=:i AND kind='topic' AND key=:k"),
                                 {"i": rid, "k": urlencode(sorted([("site", site), ("topic", topic)]))}).first()
        ids = json.loads(zlib.decompress(bytes(row[0]))) if row else []
    else:
        ids = [int(x) for x in (request.args.get("ids") or "").split(",") if x.strip().isdigit()]
    ids = ids[:200]
    rows = []
    if ids:
        got = {a: p for a, p in db_session.execute(text("SELECT aid, payload FROM pub_answers WHERE report_id=:i AND aid = ANY(:ids)"),
                                                   {"i": rid, "ids": ids}).all()}
        rows = [json.loads(got[i]) for i in ids if i in got]
    return jsonify({"n": len(rows), "rows": rows})


@app.errorhandler(404)
def e404(e):
    return not_found()
